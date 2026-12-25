"""Tests for the sync. No network and no real credentials: Spotify is faked throughout.

The file has three parts.

Part 1 tests send_with_retries, the retry loop, with a fake send() and a fake sleep().

Part 2 tests everything around it. There the retry loop is swapped for a stand-in that
sends once and never retries, so each piece is tested on its own.

Part 3 tests the S3 target (SYNC_TARGET=s3). AWS is never reached: the S3 client is a
real boto3 client whose calls are answered by botocore's Stubber.
"""

import ast
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import boto3
import pytest
import requests
from botocore.awsrequest import AWSResponse
from botocore.exceptions import EndpointConnectionError, NoCredentialsError
from botocore.stub import Stubber

from ingestion import raw_zone
from ingestion.api import fake_api
from ingestion.api import sync_recently_played as sync
from ingestion.api.sync_recently_played import SyncError
from ingestion.raw_zone import raw_path

SECRETS = {
    "client_secret": "fake-client-secret",
    "refresh_token": "fake-refresh-token",
    "access_token": "fake-access-token",
}

WHERE = "Where it happened (most recent call last):"


@pytest.fixture(autouse=True)
def on_ci(monkeypatch):
    """Every test runs as if on GitHub Actions, as it does in CI, unless it asks for `laptop`."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")


@pytest.fixture
def laptop(monkeypatch):
    """No CI or Lambda variables set: the sync is running on my laptop."""
    for name in sync.NOT_MY_LAPTOP:
        monkeypatch.delenv(name, raising=False)


class FakeResponse:
    """Just enough of requests.Response for the sync: a status, headers and a body."""

    def __init__(self, status_code: int, body=None, headers: dict | None = None):
        self.status_code = status_code
        self.headers = headers or {}
        self.content = body if isinstance(body, bytes) else json.dumps(body).encode()

    def json(self):
        return json.loads(self.content)


def sender(*outcomes):
    """A fake send(): each call gives the next outcome. An exception is raised, not returned."""
    remaining = list(outcomes)
    calls = []

    def send():
        calls.append(1)
        outcome = remaining.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    send.calls = calls
    return send


class Waits(list):
    """Stands in for time.sleep: a list of the waits asked for, each returning at once."""

    def sleep(self, seconds: float) -> None:
        self.append(seconds)


@pytest.fixture
def waits():
    return Waits()


GAVE_UP = "Gave up after 4 attempts. Last result: "


# Part 1: send_with_retries.


class TestSendWithRetries:
    def test_a_200_is_returned_at_once(self, waits):
        ok = FakeResponse(200, {})
        send = sender(ok)

        assert sync.send_with_retries(send, waits.sleep) is ok
        assert len(send.calls) == 1
        assert waits == []

    @pytest.mark.parametrize("status", [400, 401, 403, 404])
    def test_an_error_that_cannot_fix_itself_is_returned_not_retried(self, waits, status):
        refused = FakeResponse(status, {"error": "invalid_grant"})
        send = sender(refused)

        assert sync.send_with_retries(send, waits.sleep) is refused
        assert len(send.calls) == 1
        assert waits == []

    def test_a_503_is_retried_and_the_next_answer_returned(self, waits):
        ok = FakeResponse(200, {})
        send = sender(FakeResponse(503, {}), ok)

        assert sync.send_with_retries(send, waits.sleep) is ok
        assert len(send.calls) == 2
        assert waits == [2]

    def test_the_wait_grows_with_each_retry(self, waits):
        ok = FakeResponse(200, {})
        send = sender(FakeResponse(500, {}), FakeResponse(502, {}), FakeResponse(504, {}), ok)

        assert sync.send_with_retries(send, waits.sleep) is ok
        assert waits == [2, 4, 8]

    def test_it_gives_up_after_three_retries(self, waits):
        send = sender(*[FakeResponse(503, {"secret": "body-text"}) for _ in range(4)])

        with pytest.raises(SyncError) as stopped:
            sync.send_with_retries(send, waits.sleep)

        assert len(send.calls) == 4
        assert waits == [2, 4, 8]
        # The whole message, so nothing from the response body can be in it.
        assert str(stopped.value) == "Gave up after 4 attempts. Last result: HTTP 503."

    def test_a_429_waits_as_long_as_retry_after_says(self, waits):
        ok = FakeResponse(200, {})
        send = sender(FakeResponse(429, {}, headers={"Retry-After": "7"}), ok)

        assert sync.send_with_retries(send, waits.sleep) is ok
        assert waits == [7]

    def test_a_429_without_retry_after_uses_the_usual_wait(self, waits):
        ok = FakeResponse(200, {})
        send = sender(FakeResponse(429, {}), ok)

        assert sync.send_with_retries(send, waits.sleep) is ok
        assert waits == [2]

    def test_a_429_with_an_unreadable_retry_after_uses_the_usual_wait(self, waits):
        ok = FakeResponse(200, {})
        # The header may also be a date. Don't parse it: fall back to the usual wait.
        late = FakeResponse(429, {}, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"})
        send = sender(late, ok)

        assert sync.send_with_retries(send, waits.sleep) is ok
        assert waits == [2]

    @pytest.mark.parametrize("asked", ["61", "3600"])
    def test_a_429_asking_for_too_long_a_wait_gives_up_at_once(self, waits, asked):
        send = sender(FakeResponse(429, {}, headers={"Retry-After": asked}))

        with pytest.raises(SyncError) as stopped:
            sync.send_with_retries(send, waits.sleep)

        assert len(send.calls) == 1
        assert waits == []
        assert "429" in str(stopped.value)

    def test_a_retry_after_of_exactly_the_limit_is_still_waited_for(self, waits):
        ok = FakeResponse(200, {})
        send = sender(FakeResponse(429, {}, headers={"Retry-After": "60"}), ok)

        assert sync.send_with_retries(send, waits.sleep) is ok
        assert waits == [60]

    @pytest.mark.parametrize("problem", [requests.ConnectionError(), requests.Timeout()])
    def test_no_answer_is_retried(self, waits, problem):
        ok = FakeResponse(200, {})
        send = sender(problem, ok)

        assert sync.send_with_retries(send, waits.sleep) is ok
        assert len(send.calls) == 2
        assert waits == [2]

    def test_no_answer_four_times_gives_up(self, waits):
        send = sender(*[requests.ConnectionError("fake-access-token in a url") for _ in range(4)])

        with pytest.raises(SyncError) as stopped:
            sync.send_with_retries(send, waits.sleep)

        assert len(send.calls) == 4
        assert str(stopped.value) == GAVE_UP + "no answer from Spotify."

    def test_it_never_waits_after_the_last_attempt(self, waits):
        send = sender(*[FakeResponse(500, {}) for _ in range(4)])

        with pytest.raises(SyncError):
            sync.send_with_retries(send, waits.sleep)

        # Three waits for four attempts: nothing is gained by sleeping before giving up.
        assert len(waits) == 3

    @pytest.mark.parametrize(
        ("outcomes", "last"),
        [
            ([503, requests.Timeout(), 503, requests.Timeout()], "no answer from Spotify"),
            ([429, requests.Timeout(), 429, 502], "HTTP 502"),
            ([500, 500, 500, 429], "HTTP 429"),
        ],
    )
    def test_the_give_up_message_names_what_happened_last(self, waits, outcomes, last):
        send = sender(*[FakeResponse(o, {}) if isinstance(o, int) else o for o in outcomes])

        with pytest.raises(SyncError) as stopped:
            sync.send_with_retries(send, waits.sleep)

        assert str(stopped.value) == f"{GAVE_UP}{last}."

    def test_every_429_is_waited_for_as_long_as_it_asks(self, waits):
        send = sender(*[FakeResponse(429, {}, headers={"Retry-After": "7"}) for _ in range(4)])

        with pytest.raises(SyncError):
            sync.send_with_retries(send, waits.sleep)

        assert waits == [7, 7, 7]

    def test_retry_after_on_a_503_is_not_followed(self, waits):
        # The rule is for 429 only. A 503 could ask for an hour and tie the run up.
        ok = FakeResponse(200, {})
        send = sender(FakeResponse(503, {}, headers={"Retry-After": "45"}), ok)

        assert sync.send_with_retries(send, waits.sleep) is ok
        assert waits == [2]

    def test_a_retry_after_of_zero_retries_without_a_pause(self, waits):
        ok = FakeResponse(200, {})
        send = sender(FakeResponse(429, {}, headers={"Retry-After": "0"}), ok)

        assert sync.send_with_retries(send, waits.sleep) is ok
        assert waits == [0]

    @pytest.mark.parametrize("asked", ["²", "-5", "1.5", "", "  "])
    def test_a_retry_after_that_is_not_a_plain_whole_number_uses_the_usual_wait(self, waits, asked):
        # "²" counts as a digit to str.isdigit() and then int() refuses it.
        ok = FakeResponse(200, {})
        send = sender(FakeResponse(429, {}, headers={"Retry-After": asked}), ok)

        assert sync.send_with_retries(send, waits.sleep) is ok
        assert waits == [2]

    def test_an_absurdly_long_retry_after_gives_up_at_once(self, waits):
        # Python refuses to turn a number this long into an int. Don't try.
        send = sender(FakeResponse(429, {}, headers={"Retry-After": "9" * 5000}))

        with pytest.raises(SyncError, match="429"):
            sync.send_with_retries(send, waits.sleep)

        assert waits == []

    def test_the_header_is_found_on_a_real_response_whatever_its_case(self, waits):
        # A real requests.Response, not the stand-in: its headers ignore case.
        late = requests.Response()
        late.status_code = 429
        late.headers["retry-after"] = "9"
        ok = FakeResponse(200, {})

        assert sync.send_with_retries(sender(late, ok), waits.sleep) is ok
        assert waits == [9]

    def test_an_answer_that_stops_half_way_is_retried(self, waits):
        ok = FakeResponse(200, {})
        send = sender(requests.exceptions.ChunkedEncodingError(), ok)

        assert sync.send_with_retries(send, waits.sleep) is ok
        assert waits == [2]

    def test_a_request_that_cannot_be_sent_fails_at_once_without_quoting_it(self, waits):
        # InvalidHeader's text quotes the header value, which would be the access token.
        send = sender(requests.exceptions.InvalidHeader("Bearer fake-access-token"))

        with pytest.raises(SyncError) as stopped:
            sync.send_with_retries(send, waits.sleep)

        assert len(send.calls) == 1
        assert waits == []
        assert str(stopped.value) == "The request could not be sent (InvalidHeader)."

    def test_without_a_sleep_argument_it_really_waits(self, monkeypatch):
        # What production does. Swap time.sleep itself, so the test doesn't take 14 seconds.
        slept = Waits()
        monkeypatch.setattr(sync.time, "sleep", slept.sleep)
        ok = FakeResponse(200, {})
        send = sender(FakeResponse(503, {}), FakeResponse(503, {}), ok)

        assert sync.send_with_retries(send) is ok
        assert slept == [2, 4]


# Part 2: everything around the retry loop.


@pytest.fixture
def send_once(monkeypatch):
    """Swap the retry loop for one that sends exactly once."""
    monkeypatch.setattr(sync, "send_with_retries", lambda send, sleep=None: send())


@pytest.fixture
def slept(monkeypatch):
    """Swap time.sleep for a list of the waits, for tests that use the real retry loop."""
    waits = Waits()
    monkeypatch.setattr(sync.time, "sleep", waits.sleep)
    return waits


@pytest.fixture
def spotify(monkeypatch):
    """Fake Spotify's endpoints. Tests set .token, .plays and .playlists to choose the answers.

    An answer can be one response, given every time, a list, given one per request, or a
    function, called for each request. .playlists maps a playlist ID to its answer. A
    playlist that isn't in it answers 404, as one the app can't read does.
    """

    class Spotify:
        token = FakeResponse(200, {"access_token": SECRETS["access_token"]})
        plays = FakeResponse(200, {"items": [], "cursors": None, "next": None})
        playlists: dict = {}
        posts: list = []
        gets: list = []

        def playlists_asked_for(self) -> list[str]:
            """The playlist IDs requested, in order."""
            return [
                url.removeprefix(sync.PLAYLIST_URL)
                for url, _ in self.gets
                if url.startswith(sync.PLAYLIST_URL)
            ]

    fake = Spotify()
    fake.posts, fake.gets, fake.playlists = [], [], {}

    def answer(chosen):
        if callable(chosen):
            return chosen()
        return chosen.pop(0) if isinstance(chosen, list) else chosen

    def post(url, **kwargs):
        fake.posts.append((url, kwargs))
        return answer(fake.token)

    def get(url, **kwargs):
        fake.gets.append((url, kwargs))
        if url.startswith(sync.PLAYLIST_URL):
            return answer(fake.playlists.get(url.removeprefix(sync.PLAYLIST_URL), NOT_FOUND))
        return answer(fake.plays)

    monkeypatch.setattr(sync.requests, "post", post)
    monkeypatch.setattr(sync.requests, "get", get)
    return fake


def a_real_shaped_body() -> bytes:
    """One full fake response, 50 plays, as the bytes Spotify would send."""
    _, response = fake_api.build_responses(seed=1, days=7)[100]
    assert len(response["items"]) == 50
    return json.dumps(response).encode()


# Three playlist IDs shaped like Spotify's: 22 letters and digits.
MIX, GYM, ROAD = "Mix0000000000000000001", "Gym0000000000000000002", "Road000000000000000003"
NOT_FOUND = FakeResponse(404, {"error": {"status": 404, "message": "Resource not found"}})


def from_playlist(playlist_id: str) -> dict:
    return {"type": "playlist", "uri": f"spotify:playlist:{playlist_id}"}


def plays_from(*contexts) -> bytes:
    """A plays response with one play per context given, newest first."""
    items = [
        {
            "played_at": f"2026-11-29T23:{59 - number:02d}:00.000Z",
            "track": {"id": f"track{number}", "name": f"Fake Track {number}"},
            "context": context,
        }
        for number, context in enumerate(contexts)
    ]
    return json.dumps({"items": items}).encode()


def playlist_details(playlist_id: str, name: str = "Fake Playlist") -> bytes:
    """A playlist answer as the bytes Spotify would send, with spacing a re-encode would lose."""
    details = {"id": playlist_id, "name": name, "public": True, "owner": {"id": "fake-owner"}}
    return json.dumps(details, indent=1).encode() + b"\n"


@pytest.mark.usefixtures("send_once")
class TestGetAccessToken:
    def test_sends_the_refresh_token_and_returns_the_access_token(self, spotify):
        token = sync.get_access_token("fake-client-id", SECRETS["client_secret"], "the-refresh")

        assert token == SECRETS["access_token"]
        url, sent = spotify.posts[0]
        assert url == "https://accounts.spotify.com/api/token"
        assert sent["data"] == {"grant_type": "refresh_token", "refresh_token": "the-refresh"}
        assert sent["auth"] == ("fake-client-id", SECRETS["client_secret"])
        assert 0 < sent["timeout"] <= 60

    def test_an_expired_refresh_token_says_to_run_make_auth(self, spotify):
        spotify.token = FakeResponse(400, {"error": "invalid_grant", "error_description": "x"})

        with pytest.raises(SyncError, match="invalid_grant") as stopped:
            sync.get_access_token("id", SECRETS["client_secret"], SECRETS["refresh_token"])

        assert "make auth" in str(stopped.value)

    def test_any_other_refusal_gives_the_status_and_the_short_error_name(self, spotify):
        spotify.token = FakeResponse(401, {"error": "invalid_client", "error_description": "x"})

        with pytest.raises(SyncError, match=r"HTTP 401 \(invalid_client\)"):
            sync.get_access_token("id", "secret", "refresh")

    def test_an_error_name_is_stripped_to_plain_characters_before_it_is_printed(self, spotify):
        # Whatever the server sends ends up in a terminal or a public log.
        spotify.token = FakeResponse(400, {"error": "odd\x1b[31m\nname"})

        with pytest.raises(SyncError) as stopped:
            sync.get_access_token("id", "secret", "refresh")

        assert "\x1b" not in str(stopped.value)
        assert "\n" not in str(stopped.value)
        assert "odd31mname" in str(stopped.value)

    @pytest.mark.parametrize(
        "body",
        [{}, {"access_token": ""}, {"access_token": 123}, ["not", "an", "object"], b"<html>"],
    )
    def test_a_200_without_a_token_is_a_failure(self, spotify, body):
        spotify.token = FakeResponse(200, body)

        with pytest.raises(SyncError) as stopped:
            sync.get_access_token("id", "secret", "refresh")

        assert str(stopped.value) == "Token refresh returned no access token."


@pytest.mark.usefixtures("send_once")
class TestFetchRecentlyPlayed:
    def test_asks_for_50_plays_with_the_access_token(self, spotify):
        sync.fetch_recently_played("the-access-token")

        url, sent = spotify.gets[0]
        assert url == "https://api.spotify.com/v1/me/player/recently-played"
        assert sent["params"] == {"limit": 50}
        assert sent["headers"] == {"Authorization": "Bearer the-access-token"}
        assert 0 < sent["timeout"] <= 60

    def test_returns_the_body_byte_for_byte(self, spotify):
        # Odd spacing and key order on purpose: nothing may re-encode the response.
        body = b'{ "next":null,"items" : [ ],\n  "cursors":null }'
        spotify.plays = FakeResponse(200, body)

        assert sync.fetch_recently_played("token") == body

    def test_a_refusal_gives_the_status_and_spotifys_short_message(self, spotify):
        spotify.plays = FakeResponse(401, {"error": {"status": 401, "message": "Bad token"}})

        with pytest.raises(SyncError, match=r"HTTP 401 \(Bad token\)"):
            sync.fetch_recently_played("token")

    def test_a_refusal_message_is_stripped_to_plain_characters(self, spotify):
        spotify.plays = FakeResponse(403, {"error": {"status": 403, "message": "no\x1b[0m\nway"}})

        with pytest.raises(SyncError) as stopped:
            sync.fetch_recently_played("token")

        assert "\x1b" not in str(stopped.value)
        assert "\n" not in str(stopped.value)

    NOT_JSON = "The response is not JSON. Not saving it."
    NO_PLAYS = "The response has no list of plays. Not saving it."

    @pytest.mark.parametrize(
        ("body", "reason"),
        [
            (b"<html>gateway error</html>", NOT_JSON),
            (b"", NOT_JSON),
            (b"\xff\xfe not utf-8", NOT_JSON),
            (b"[" * 100_000, NOT_JSON),  # nested too deep for the JSON reader
            (b"null", NO_PLAYS),
            (b'"Fake Track Name"', NO_PLAYS),
            (b'["Fake Track Name", "2026-11-29T05:00:00.000Z"]', NO_PLAYS),
            (b'{"error": "Fake Track Name"}', NO_PLAYS),
            (b'{"items": "Fake Track Name"}', NO_PLAYS),
        ],
    )
    def test_a_200_that_is_not_a_list_of_plays_is_not_saved(self, spotify, body, reason):
        spotify.plays = FakeResponse(200, body)

        with pytest.raises(SyncError) as stopped:
            sync.fetch_recently_played("token")

        # The whole message: nothing from the body, which may hold plays, is quoted.
        assert str(stopped.value) == reason

    def test_an_empty_list_of_plays_is_a_good_answer(self, spotify):
        spotify.plays = FakeResponse(200, b'{"items": []}')

        assert sync.fetch_recently_played("token") == b'{"items": []}'

    @pytest.mark.parametrize("status", [201, 204, 206])
    def test_only_a_200_is_a_good_answer(self, spotify, status):
        spotify.plays = FakeResponse(status, b'{"items": []}')

        with pytest.raises(SyncError, match=f"HTTP {status}"):
            sync.fetch_recently_played("token")

    def test_a_response_of_exactly_five_megabytes_is_kept_and_one_byte_more_is_not(self, spotify):
        five_mb = 5 * 1024 * 1024
        start, end = b'{"items": [], "pad": "', b'"}'
        at_the_limit = start + b"x" * (five_mb - len(start) - len(end)) + end
        assert len(at_the_limit) == five_mb

        spotify.plays = FakeResponse(200, at_the_limit)
        assert sync.fetch_recently_played("token") == at_the_limit

        spotify.plays = FakeResponse(200, start + b"x" + at_the_limit[len(start) :])
        with pytest.raises(SyncError) as stopped:
            sync.fetch_recently_played("token")
        assert str(stopped.value) == "The response is over 5 MB. Not saving it."


class TestThroughTheRealRetryLoop:
    """No stand-in here: the callers, the retry loop and the waits together."""

    def test_an_expired_refresh_token_is_asked_about_once_and_never_retried(self, spotify, slept):
        spotify.token = FakeResponse(400, {"error": "invalid_grant"})

        with pytest.raises(SyncError, match="make auth"):
            sync.get_access_token("id", SECRETS["client_secret"], SECRETS["refresh_token"])

        assert len(spotify.posts) == 1
        assert slept == []

    def test_the_token_request_is_retried_then_given_up_on(self, spotify, slept):
        spotify.token = FakeResponse(503, {})

        with pytest.raises(SyncError) as stopped:
            sync.get_access_token("id", SECRETS["client_secret"], SECRETS["refresh_token"])

        assert len(spotify.posts) == 4
        assert slept == [2, 4, 8]
        assert str(stopped.value) == "Gave up after 4 attempts. Last result: HTTP 503."

    def test_the_fetch_is_sent_again_unchanged_after_a_429(self, spotify, slept):
        good = FakeResponse(200, b'{"items": []}')
        spotify.plays = [FakeResponse(429, {}, headers={"Retry-After": "3"}), good]

        assert sync.fetch_recently_played("the-access-token") == b'{"items": []}'

        assert slept == [3]
        assert len(spotify.gets) == 2
        assert spotify.gets[0] == spotify.gets[1]
        assert spotify.gets[1][1]["headers"] == {"Authorization": "Bearer the-access-token"}

    def test_a_run_that_needs_a_retry_still_saves_one_file(self, env, spotify, slept):
        body = a_real_shaped_body()
        spotify.plays = [FakeResponse(503, {}), FakeResponse(200, body)]

        sync.main()

        assert slept == [2]
        assert len(spotify.posts) == 1  # the token is fetched once, not once per attempt
        assert [path.read_bytes() for path in saved_files(env)] == [body]


class TestLand:
    FETCHED_AT = datetime(2026, 11, 29, 5, 0, 0, tzinfo=UTC)

    def test_saves_the_bytes_at_the_raw_zone_path(self, tmp_path):
        path = sync.land(tmp_path, self.FETCHED_AT, b'{"items": []}')

        assert path == raw_path(tmp_path, self.FETCHED_AT)
        assert path.name == "20261129T050000Z.json"
        assert path.parent.name == "dt=2026-11-29"
        assert path.read_bytes() == b'{"items": []}'

    def test_never_overwrites_a_saved_response(self, tmp_path):
        sync.land(tmp_path, self.FETCHED_AT, b"first")

        with pytest.raises(SyncError, match="already saved"):
            sync.land(tmp_path, self.FETCHED_AT, b"second")

        assert raw_path(tmp_path, self.FETCHED_AT).read_bytes() == b"first"

    def test_leaves_no_partial_file_behind(self, tmp_path):
        sync.land(tmp_path, self.FETCHED_AT, b"{}")

        assert [path.name for path in tmp_path.rglob("*") if path.is_file()] == [
            "20261129T050000Z.json"
        ]

    def test_a_write_that_fails_half_way_leaves_nothing_behind(self, tmp_path, monkeypatch):
        def half_a_write(self, data):
            with open(self, "wb") as file:
                file.write(data[: len(data) // 2])
            raise OSError(28, "No space left on device", str(self))

        monkeypatch.setattr(Path, "write_bytes", half_a_write)

        with pytest.raises(SyncError) as stopped:
            sync.land(tmp_path, self.FETCHED_AT, b'{"items": []}')

        # The kind of failure only: the error's own text holds the full local path.
        assert str(stopped.value) == "Could not save the response (OSError)."
        assert saved_files(tmp_path) == []

    def test_a_file_that_appears_at_the_last_moment_is_not_overwritten(self, tmp_path, monkeypatch):
        # Two runs in the same second: the other one's file lands after our first check.
        path = raw_path(tmp_path, self.FETCHED_AT)
        real_write = Path.write_bytes

        def write_then_lose_the_race(self, data):
            real_write(self, data)
            real_write(path, b"the other run")

        monkeypatch.setattr(Path, "write_bytes", write_then_lose_the_race)

        with pytest.raises(SyncError, match="already saved"):
            sync.land(tmp_path, self.FETCHED_AT, b"this run")

        assert path.read_bytes() == b"the other run"
        assert saved_files(tmp_path) == [path]


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A complete set of settings, with the raw zone in a temporary folder."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "fake-client-id")
    monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", SECRETS["client_secret"])
    monkeypatch.setenv("SPOTIFY_REFRESH_TOKEN", SECRETS["refresh_token"])
    monkeypatch.setenv("RAW_ROOT", "data/raw")
    # `make test` passes on whatever .env holds. The local target is the default.
    monkeypatch.delenv("SYNC_TARGET", raising=False)
    return tmp_path


def saved_files(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file()]


# 23:30 on the 29th in UTC is 12:30 on the 30th in Auckland: the dates differ.
FETCH_INSTANT = datetime(2026, 11, 29, 23, 30, 5, 987654, tzinfo=UTC)
AUCKLAND = ZoneInfo("Pacific/Auckland")


@pytest.fixture
def clock(monkeypatch):
    """Stop the clock at FETCH_INSTANT, on a machine whose local time is Auckland's."""

    class StoppedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return FETCH_INSTANT.astimezone(AUCKLAND).replace(tzinfo=None)
            return FETCH_INSTANT.astimezone(tz)

    monkeypatch.setattr(sync, "datetime", StoppedClock)


@pytest.mark.usefixtures("send_once")
class TestMain:
    def test_a_good_run_saves_the_response_unchanged(self, env, spotify, clock):
        body = a_real_shaped_body()
        spotify.plays = FakeResponse(200, body)

        sync.main()

        files = saved_files(env)
        assert len(files) == 1
        assert files[0].read_bytes() == body
        # Named for the moment of the fetch, in UTC whatever the machine's own time zone.
        assert files[0].relative_to(env) == Path(
            "data/raw/spotify_api/recently_played/dt=2026-11-29/20261129T233005Z.json"
        )

    def test_each_credential_goes_to_the_request_it_belongs_in(self, env, spotify):
        sync.main()

        (_, token_request), (_, plays_request) = spotify.posts[0], spotify.gets[0]
        assert token_request["auth"] == ("fake-client-id", SECRETS["client_secret"])
        assert token_request["data"]["refresh_token"] == SECRETS["refresh_token"]
        assert plays_request["headers"] == {"Authorization": f"Bearer {SECRETS['access_token']}"}

    def test_the_file_is_named_for_when_spotify_answered_not_when_the_run_began(
        self, env, spotify, monkeypatch
    ):
        # A slow fetch: the clock moves on while it waits and retries.
        clock = {"now": datetime(2026, 11, 29, 23, 59, 30, tzinfo=UTC)}

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock["now"]

        def slow_fetch(access_token):
            clock["now"] = datetime(2026, 11, 30, 0, 0, 40, tzinfo=UTC)
            return b'{"items": []}'

        monkeypatch.setattr(sync, "datetime", Clock)
        monkeypatch.setattr(sync, "fetch_recently_played", slow_fetch)

        sync.main()

        assert [path.name for path in saved_files(env)] == ["20261130T000040Z.json"]

    def test_an_error_nobody_planned_for_is_one_short_line_not_a_traceback(
        self, env, spotify, capsys, monkeypatch
    ):
        def broken(*args):
            raise RuntimeError(f"something with {SECRETS['access_token']} in it")

        monkeypatch.setattr(sync, "land", broken)

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        printed = capsys.readouterr()
        assert printed.out == ""
        assert printed.err == "Sync failed: unexpected RuntimeError.\n"

    def test_a_bug_on_my_laptop_also_shows_where_it_happened(
        self, env, spotify, capsys, monkeypatch, laptop
    ):
        def broken(*args):
            raise RuntimeError(f"something with {SECRETS['access_token']} in it")

        monkeypatch.setattr(sync, "land", broken)

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        printed = capsys.readouterr()
        assert printed.out == ""
        lines = printed.err.splitlines()
        assert lines[0] == WHERE
        assert printed.err.count(WHERE) == 1
        # Every frame from main() down to the bug, in that order, each with its line of code.
        found = [printed.err.index(f", in {function}\n") for function in ("main", "run", "broken")]
        assert found == sorted(found)
        assert 'raise RuntimeError(f"something with' in printed.err
        assert lines[-1] == "Sync failed: unexpected RuntimeError."
        # Never the message: it's made at run time, and here it holds the access token.
        assert SECRETS["access_token"] not in printed.err
        assert "something with fake" not in printed.err

    @pytest.mark.parametrize("variable", ["CI", "GITHUB_ACTIONS", "AWS_LAMBDA_FUNCTION_NAME"])
    def test_on_any_ci_or_in_lambda_a_bug_is_still_one_short_line(
        self, env, spotify, capsys, monkeypatch, laptop, variable
    ):
        # Any value counts, even an empty one: a CI log may be public, and the function's
        # log is no place for my file paths either.
        monkeypatch.setenv(variable, "")

        def broken(*args):
            raise ZeroDivisionError("division by zero")

        monkeypatch.setattr(sync, "land", broken)

        with pytest.raises(SystemExit):
            sync.main()

        assert capsys.readouterr().err == "Sync failed: unexpected ZeroDivisionError.\n"

    def test_a_planned_failure_on_my_laptop_is_still_one_line(
        self, env, capsys, monkeypatch, laptop
    ):
        monkeypatch.delenv("SPOTIFY_REFRESH_TOKEN")

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        assert capsys.readouterr().err == (
            "Sync failed: SPOTIFY_REFRESH_TOKEN is not set. "
            "Fill it in .env and run this with `make sync`.\n"
        )

    def test_a_raw_zone_that_cannot_be_written_to_is_one_short_line(
        self, env, spotify, capsys, monkeypatch
    ):
        (env / "data").mkdir()
        (env / "data" / "blocked").write_text("a file where the raw zone's folder should be")
        monkeypatch.setenv("RAW_ROOT", "data/blocked")

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        printed = capsys.readouterr()
        assert printed.err.startswith("Sync failed: Could not save the response (")
        assert str(env) not in printed.err

    def test_a_good_run_prints_nothing_about_plays_or_credentials(self, env, spotify, capsys):
        body = a_real_shaped_body()
        spotify.plays = FakeResponse(200, body)

        sync.main()

        printed = capsys.readouterr()
        path = saved_files(env)[0].relative_to(env)
        # The whole output is this one line, so no count, track or play time can be in it.
        assert printed.out == f"Sync ok: saved 1 response to {path}\n"
        assert printed.err == ""
        for item in json.loads(body)["items"]:
            assert item["track"]["name"] not in printed.out
            assert item["played_at"] not in printed.out
        for secret in SECRETS.values():
            assert secret not in printed.out

    def test_a_failed_run_exits_non_zero_saves_nothing_and_names_the_reason(
        self, env, spotify, capsys
    ):
        spotify.token = FakeResponse(400, {"error": "invalid_grant"})

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        assert saved_files(env) == []
        printed = capsys.readouterr()
        assert printed.out == ""
        assert printed.err.startswith("Sync failed: ")
        assert "invalid_grant" in printed.err
        for secret in SECRETS.values():
            assert secret not in printed.err

    def test_a_failed_fetch_saves_nothing(self, env, spotify, capsys):
        spotify.plays = FakeResponse(500, {"error": {"status": 500, "message": "Server error"}})

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        assert saved_files(env) == []
        assert "HTTP 500" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "name",
        ["SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REFRESH_TOKEN", "RAW_ROOT"],
    )
    def test_a_missing_setting_is_named_and_spotify_is_never_called(
        self, env, spotify, capsys, monkeypatch, name
    ):
        monkeypatch.delenv(name)

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        assert name in capsys.readouterr().err
        assert spotify.posts == [] and spotify.gets == []

    def test_a_setting_that_is_only_spaces_counts_as_missing(
        self, env, spotify, capsys, monkeypatch
    ):
        monkeypatch.setenv("SPOTIFY_REFRESH_TOKEN", "   ")

        with pytest.raises(SystemExit):
            sync.main()

        assert "SPOTIFY_REFRESH_TOKEN is not set" in capsys.readouterr().err
        assert spotify.posts == []

    def test_spaces_around_a_setting_are_dropped_before_it_is_used(self, env, spotify, monkeypatch):
        monkeypatch.setenv("SPOTIFY_REFRESH_TOKEN", f" {SECRETS['refresh_token']}\n")

        sync.main()

        assert spotify.posts[0][1]["data"]["refresh_token"] == SECRETS["refresh_token"]

    @pytest.mark.parametrize(
        "raw_root",
        [
            "data/fake",
            "data/fake/raw",
            "./data/fake/raw/",
            "data/raw/../fake/raw",
            "{cwd}/data/fake",
        ],
    )
    def test_real_plays_are_refused_a_place_in_the_fake_raw_zone(
        self, env, spotify, capsys, monkeypatch, raw_root
    ):
        monkeypatch.setenv("RAW_ROOT", raw_root.format(cwd=env))

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        assert "data/fake" in capsys.readouterr().err
        assert spotify.posts == [] and spotify.gets == []
        assert saved_files(env) == []

    def test_this_repos_fake_raw_zone_is_refused_from_any_folder(self, env, spotify, capsys):
        # The run's folder is a temporary one, so "data/fake" there is somewhere else.
        repo_fake_zone = Path(__file__).resolve().parents[1] / "data" / "fake" / "raw"

        with pytest.raises(SyncError, match="data/fake"):
            sync.check_raw_root(str(repo_fake_zone))

    def test_a_folder_that_only_starts_with_the_same_name_is_allowed(
        self, env, spotify, monkeypatch
    ):
        monkeypatch.setenv("RAW_ROOT", "data/fakeish")

        sync.main()

        assert len(saved_files(env / "data" / "fakeish")) == 1

    @pytest.mark.parametrize(
        "raw_root",
        [
            # What happened on 2026-12-09: a bucket's name pasted into the wrong setting.
            "fake-raw-bucket-000000000000-ap-southeast-2-an%",
            "raw",
            "./somewhere/else",
            "data/../elsewhere",
            "../data/raw",
            "database/raw",
            "{cwd}",
            "{cwd}/../outside/data/raw",
        ],
    )
    def test_real_plays_are_refused_a_place_outside_the_data_folder(
        self, env, spotify, capsys, monkeypatch, raw_root
    ):
        monkeypatch.setenv("RAW_ROOT", raw_root.format(cwd=env))
        before = sorted(env.parent.rglob("*"))

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        printed = capsys.readouterr()
        # The reason, and never the value: it can be a name that holds the account ID.
        assert printed.err == (
            "Sync failed: RAW_ROOT must be a folder inside data/. "
            "Git ignores data/, so real plays saved there can't be committed.\n"
        )
        assert printed.out == ""
        assert spotify.posts == [] and spotify.gets == []
        assert sorted(env.parent.rglob("*")) == before  # no folder made, here or beside it

    @pytest.mark.parametrize("raw_root", ["data/raw", "./data/raw/", "data", "{cwd}/data/mine"])
    def test_any_place_inside_the_data_folder_is_allowed(self, env, spotify, monkeypatch, raw_root):
        monkeypatch.setenv("RAW_ROOT", raw_root.format(cwd=env))

        sync.main()

        assert len(saved_files(env / "data")) == 1
        assert saved_files(env) == saved_files(env / "data")  # and nowhere else

    def test_this_repos_fake_raw_zone_is_refused_for_its_own_reason(
        self, env, spotify, capsys, monkeypatch
    ):
        # From a temporary folder this repo's fake raw zone is outside data/ as well. The
        # reason given is the one that says what went wrong.
        repo_fake_zone = Path(__file__).resolve().parents[1] / "data" / "fake" / "raw"
        monkeypatch.setenv("RAW_ROOT", str(repo_fake_zone))

        with pytest.raises(SystemExit):
            sync.main()

        assert "Real plays can't go in the fake raw zone." in capsys.readouterr().err

    def test_a_link_inside_the_data_folder_that_leads_out_of_it_is_refused(
        self, env, spotify, capsys, monkeypatch
    ):
        (env / "outside").mkdir()
        (env / "data").mkdir()
        (env / "data" / "link").symlink_to(env / "outside", target_is_directory=True)
        monkeypatch.setenv("RAW_ROOT", "data/link/raw")

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        assert "RAW_ROOT must be a folder inside data/." in capsys.readouterr().err
        assert saved_files(env) == []


# Part 3: the details of the playlists the plays were started from.

OK_LINE = "Sync ok: saved 1 response to data/raw/spotify_api/recently_played/"
PLAYLIST_WARNING = "Playlists: not all details were saved. {} The next run tries again.\n"


def playlist_files(root: Path) -> dict[str, bytes]:
    """Each saved playlist file, as its path under the raw zone and its bytes."""
    folder = root / "data" / "raw" / "spotify_api" / "playlists"
    return {str(path.relative_to(folder)): path.read_bytes() for path in saved_files(folder)}


class TestPlaylistIds:
    def test_each_playlist_is_listed_once_in_the_order_first_seen(self):
        body = plays_from(from_playlist(GYM), from_playlist(MIX), from_playlist(GYM))

        assert sync.playlist_ids(body) == [GYM, MIX]

    def test_plays_from_anywhere_else_are_left_out(self):
        body = plays_from(
            {"type": "album", "uri": "spotify:album:Album00000000000000001"},
            {"type": "artist", "uri": "spotify:artist:Artist0000000000000001"},
            None,
            from_playlist(MIX),
        )

        assert sync.playlist_ids(body) == [MIX]

    def test_the_older_uri_with_a_user_in_it_is_read_too(self):
        body = plays_from({"type": "playlist", "uri": f"spotify:user:someone:playlist:{ROAD}"})

        assert sync.playlist_ids(body) == [ROAD]

    @pytest.mark.parametrize(
        "uri",
        [
            "spotify:playlist:../../../etc/passwd",
            "spotify:playlist:" + "A" * 21,
            "spotify:playlist:" + "A" * 23,
            "spotify:playlist:" + "A" * 21 + "/",
            "spotify:playlist:" + "A" * 21 + "²",
            "spotify:playlist:" + "A" * 22 + "?fields=tracks",
            "spotify:playlist:" + "A" * 22 + "\n",
            "spotify:playlist:",
            "https://evil.example/" + "A" * 22,
            "A" * 22,
            None,
            22,
        ],
    )
    def test_an_id_that_is_not_shaped_like_spotifys_is_never_let_through(self, uri):
        body = plays_from({"type": "playlist", "uri": uri}, from_playlist(MIX))

        assert sync.playlist_ids(body) == [MIX]

    def test_plays_with_an_odd_shape_are_skipped_not_a_crash(self):
        items = [
            "not a play",
            {"played_at": "2026-11-29T23:00:00.000Z"},
            {"context": "not a context"},
            {"context": {"type": "playlist"}},
            {"context": from_playlist(MIX)},
        ]

        assert sync.playlist_ids(json.dumps({"items": items}).encode()) == [MIX]


@pytest.mark.usefixtures("send_once")
class TestFetchPlaylist:
    def test_it_asks_for_the_details_and_never_the_track_list(self, spotify):
        spotify.playlists[MIX] = FakeResponse(200, playlist_details(MIX))

        sync.fetch_playlist("the-access-token", MIX)

        ((url, request),) = spotify.gets
        assert url == f"https://api.spotify.com/v1/playlists/{MIX}"
        assert request["headers"] == {"Authorization": "Bearer the-access-token"}
        assert request["timeout"] == 20
        # Spelled out: without this filter one answer was 218 KB, with it 700 bytes.
        assert request["params"] == {
            "fields": "id,name,description,owner,images,public,collaborative,"
            "snapshot_id,uri,external_urls"
        }

    def test_it_returns_the_body_byte_for_byte(self, spotify):
        body = playlist_details(MIX)
        spotify.playlists[MIX] = FakeResponse(200, body)

        assert sync.fetch_playlist("the-access-token", MIX) == body

    @pytest.mark.parametrize("status", [403, 404])
    def test_a_playlist_that_cannot_be_read_is_none_not_an_error(self, spotify, status):
        spotify.playlists[MIX] = FakeResponse(status, {"error": {"status": status}})

        assert sync.fetch_playlist("the-access-token", MIX) is None

    @pytest.mark.parametrize("status", [201, 204, 400, 401, 500])
    def test_any_other_answer_is_an_error_that_names_only_the_status(self, spotify, status):
        spotify.playlists[MIX] = FakeResponse(status, {"error": {"message": "Secret Mixtape"}})

        # PlaylistProblem, not a plain SyncError: it is this playlist's problem only.
        with pytest.raises(sync.PlaylistProblem) as stopped:
            sync.fetch_playlist("the-access-token", MIX)

        assert str(stopped.value) == f"Playlist request failed: HTTP {status}."

    @pytest.mark.parametrize("body", [b"<html>", b"[]", b'"a name"', b"null"])
    def test_a_200_that_is_not_a_json_object_is_not_saved(self, spotify, body):
        spotify.playlists[MIX] = FakeResponse(200, body)

        with pytest.raises(sync.PlaylistProblem) as stopped:
            sync.fetch_playlist("the-access-token", MIX)

        assert str(stopped.value) == "A playlist answer is not a JSON object. Not saving it."

    def test_an_answer_of_exactly_the_size_limit_is_kept_and_one_byte_more_is_not(self, spotify):
        # If Spotify ever ignored the filter, the track list would come back: 218 KB a time.
        assert sync.MAX_PLAYLIST_BYTES == 64 * 1024
        padding = sync.MAX_PLAYLIST_BYTES - len(b'{"name": ""}')
        at_the_limit = b'{"name": "' + b"x" * padding + b'"}'
        spotify.playlists[MIX] = FakeResponse(200, at_the_limit)
        spotify.playlists[GYM] = FakeResponse(200, at_the_limit + b" ")

        assert sync.fetch_playlist("the-access-token", MIX) == at_the_limit
        with pytest.raises(sync.PlaylistProblem) as stopped:
            sync.fetch_playlist("the-access-token", GYM)
        assert str(stopped.value) == "A playlist answer is over 64 KB. Not saving it."


@pytest.mark.usefixtures("send_once")
class TestMainSavesPlaylists:
    def test_each_playlist_in_the_response_is_asked_for_once_and_saved_unchanged(
        self, env, spotify, clock, capsys
    ):
        spotify.plays = FakeResponse(
            200, plays_from(from_playlist(GYM), from_playlist(MIX), None, from_playlist(GYM))
        )
        spotify.playlists[GYM] = FakeResponse(200, playlist_details(GYM, "Secret Gym Mix"))
        spotify.playlists[MIX] = FakeResponse(200, playlist_details(MIX, "Secret Mixtape"))

        sync.main()

        assert spotify.playlists_asked_for() == [GYM, MIX]
        assert playlist_files(env) == {
            f"dt=2026-11-29/20261129T233005Z_{GYM}.json": playlist_details(GYM, "Secret Gym Mix"),
            f"dt=2026-11-29/20261129T233005Z_{MIX}.json": playlist_details(MIX, "Secret Mixtape"),
        }
        assert len(saved_files(env)) == 3  # the plays file and the two playlists, no leftovers
        # The output is the same one line as before: no playlist name, ID or count.
        printed = capsys.readouterr()
        assert printed.out == OK_LINE + "dt=2026-11-29/20261129T233005Z.json\n"
        assert printed.err == ""

    def test_the_plays_are_on_disk_before_the_first_playlist_is_asked_for(self, env, spotify):
        body = plays_from(from_playlist(MIX))
        spotify.plays = FakeResponse(200, body)
        on_disk = []

        def answer_and_look():
            on_disk.append([path.read_bytes() for path in saved_files(env)])
            return FakeResponse(200, playlist_details(MIX))

        spotify.playlists[MIX] = answer_and_look

        sync.main()

        assert on_disk == [[body]]

    def test_a_playlist_that_cannot_be_read_is_skipped_without_a_word(
        self, env, spotify, clock, capsys
    ):
        spotify.plays = FakeResponse(
            200, plays_from(from_playlist(GYM), from_playlist(MIX), from_playlist(ROAD))
        )
        # GYM isn't listed, so it answers 404, as a playlist made by Spotify does.
        spotify.playlists[MIX] = FakeResponse(403, {"error": {"status": 403}})
        spotify.playlists[ROAD] = FakeResponse(200, playlist_details(ROAD))

        sync.main()

        assert spotify.playlists_asked_for() == [GYM, MIX, ROAD]
        assert list(playlist_files(env)) == [f"dt=2026-11-29/20261129T233005Z_{ROAD}.json"]
        printed = capsys.readouterr()
        assert printed.out == OK_LINE + "dt=2026-11-29/20261129T233005Z.json\n"
        assert printed.err == ""

    def test_a_bad_answer_for_one_playlist_warns_and_the_rest_are_still_saved(
        self, env, spotify, clock, capsys
    ):
        body = plays_from(from_playlist(GYM), from_playlist(MIX), from_playlist(ROAD))
        spotify.plays = FakeResponse(200, body)
        spotify.playlists[GYM] = FakeResponse(200, playlist_details(GYM, "Secret Gym Mix"))
        spotify.playlists[MIX] = FakeResponse(400, {"error": {"message": "Secret Mixtape"}})
        spotify.playlists[ROAD] = FakeResponse(200, playlist_details(ROAD))

        sync.main()  # no SystemExit: the plays were saved, so the run did its job

        assert spotify.playlists_asked_for() == [GYM, MIX, ROAD]
        assert sorted(playlist_files(env)) == [
            f"dt=2026-11-29/20261129T233005Z_{GYM}.json",
            f"dt=2026-11-29/20261129T233005Z_{ROAD}.json",
        ]
        plays_folder = env / "data/raw/spotify_api/recently_played"
        assert (plays_folder / "dt=2026-11-29/20261129T233005Z.json").read_bytes() == body
        printed = capsys.readouterr()
        assert printed.out == OK_LINE + "dt=2026-11-29/20261129T233005Z.json\n"
        assert printed.err == PLAYLIST_WARNING.format("Playlist request failed: HTTP 400.")

    def test_several_bad_answers_are_still_one_warning_line_with_the_first_reason(
        self, env, spotify, capsys
    ):
        spotify.plays = FakeResponse(200, plays_from(from_playlist(GYM), from_playlist(MIX)))
        spotify.playlists[GYM] = FakeResponse(200, b"[]")
        spotify.playlists[MIX] = FakeResponse(400, {})

        sync.main()

        assert playlist_files(env) == {}
        assert capsys.readouterr().err == PLAYLIST_WARNING.format(
            "A playlist answer is not a JSON object. Not saving it."
        )

    def test_an_error_nobody_planned_for_in_a_lookup_cannot_fail_the_run(
        self, env, spotify, clock, capsys, monkeypatch
    ):
        def broken(access_token, playlist_id):
            raise RuntimeError(f"something with {access_token} and {playlist_id} in it")

        spotify.plays = FakeResponse(200, plays_from(from_playlist(MIX), from_playlist(GYM)))
        monkeypatch.setattr(sync, "fetch_playlist", broken)

        sync.main()

        assert len(saved_files(env)) == 1
        printed = capsys.readouterr()
        assert printed.out == OK_LINE + "dt=2026-11-29/20261129T233005Z.json\n"
        assert printed.err == PLAYLIST_WARNING.format("Unexpected RuntimeError.")

    def test_a_bug_in_a_lookup_on_my_laptop_shows_where_and_the_plays_stay_saved(
        self, env, spotify, clock, capsys, monkeypatch, laptop
    ):
        def broken(access_token, playlist_id):
            raise RuntimeError(f"something with {access_token} and {playlist_id} in it")

        spotify.plays = FakeResponse(200, plays_from(from_playlist(MIX)))
        monkeypatch.setattr(sync, "fetch_playlist", broken)

        sync.main()  # no SystemExit: the plays were saved

        assert len(saved_files(env)) == 1
        printed = capsys.readouterr()
        assert printed.out == OK_LINE + "dt=2026-11-29/20261129T233005Z.json\n"
        assert printed.err.splitlines()[0] == WHERE
        assert printed.err.count(WHERE) == 1
        found = [printed.err.index(f", in {name}\n") for name in ("save_playlists", "broken")]
        assert found == sorted(found)
        assert printed.err.endswith(PLAYLIST_WARNING.format("Unexpected RuntimeError."))
        # Never the message: here it holds the access token and the playlist's ID.
        assert SECRETS["access_token"] not in printed.err
        assert MIX not in printed.err

    @pytest.mark.parametrize("case", ["bad answer", "out of time"])
    def test_a_planned_playlist_problem_on_my_laptop_is_still_only_the_warning(
        self, env, spotify, capsys, monkeypatch, laptop, case
    ):
        spotify.plays = FakeResponse(200, plays_from(from_playlist(MIX)))
        if case == "bad answer":
            spotify.playlists[MIX] = FakeResponse(400, {})
            reason = "Playlist request failed: HTTP 400."
        else:
            ticks = [0, 120.5]  # already past the two minutes at the first lookup
            monkeypatch.setattr(sync, "monotonic", lambda: ticks.pop(0))
            reason = "The lookups ran out of time."

        sync.main()

        assert capsys.readouterr().err == PLAYLIST_WARNING.format(reason)

    def test_a_playlist_file_that_cannot_be_written_warns_and_the_plays_stay_saved(
        self, env, spotify, clock, capsys
    ):
        spotify.plays = FakeResponse(200, plays_from(from_playlist(MIX), from_playlist(GYM)))
        spotify.playlists[MIX] = FakeResponse(200, playlist_details(MIX, "Secret Mixtape"))
        spotify.playlists[GYM] = FakeResponse(200, playlist_details(GYM))
        blocked = env / "data" / "raw" / "spotify_api" / "playlists"
        blocked.parent.mkdir(parents=True)
        blocked.write_text("a file where the playlists folder should be")

        sync.main()

        # A disk that won't take one file won't take the next, so the lookups end there.
        assert spotify.playlists_asked_for() == [MIX]
        assert sorted(path.name for path in saved_files(env / "data/raw/spotify_api")) == [
            "20261129T233005Z.json",
            "playlists",
        ]
        printed = capsys.readouterr()
        assert printed.out == OK_LINE + "dt=2026-11-29/20261129T233005Z.json\n"
        # Only the kind of failure. Its text holds the file's path, and so the playlist's ID.
        assert printed.err == PLAYLIST_WARNING.format(
            "Could not save the response (NotADirectoryError)."
        )

    def test_a_playlist_file_is_named_for_when_its_own_answer_arrived(
        self, env, spotify, monkeypatch
    ):
        moment = {"now": datetime(2026, 11, 29, 23, 59, 30, tzinfo=UTC)}

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return moment["now"]

        def a_slow_answer():
            # Midnight passes while Spotify answers about the playlist.
            moment["now"] = datetime(2026, 11, 30, 0, 0, 40, tzinfo=UTC)
            return FakeResponse(200, playlist_details(MIX))

        monkeypatch.setattr(sync, "datetime", Clock)
        spotify.plays = FakeResponse(200, plays_from(from_playlist(MIX)))
        spotify.playlists[MIX] = a_slow_answer

        sync.main()

        assert list(playlist_files(env)) == [f"dt=2026-11-30/20261130T000040Z_{MIX}.json"]
        plays_folder = env / "data/raw/spotify_api/recently_played"
        assert (plays_folder / "dt=2026-11-29/20261129T235930Z.json").exists()

    def test_the_lookups_share_two_minutes_and_the_rest_wait_for_the_next_run(
        self, env, spotify, capsys, monkeypatch
    ):
        assert sync.PLAYLIST_SECONDS == 120
        # The step starts at 0. GYM is asked about at exactly the limit, MIX just past it.
        ticks = [0, 120, 120.5]
        monkeypatch.setattr(sync, "monotonic", lambda: ticks.pop(0))
        spotify.plays = FakeResponse(
            200, plays_from(from_playlist(GYM), from_playlist(MIX), from_playlist(ROAD))
        )
        for playlist_id in (GYM, MIX, ROAD):
            spotify.playlists[playlist_id] = FakeResponse(200, playlist_details(playlist_id))

        sync.main()

        assert spotify.playlists_asked_for() == [GYM]
        assert len(playlist_files(env)) == 1
        assert capsys.readouterr().err == PLAYLIST_WARNING.format("The lookups ran out of time.")

    def test_a_full_real_shaped_response_gets_a_file_for_each_of_its_playlists(
        self, env, spotify, capsys
    ):
        body = a_real_shaped_body()
        expected = sync.playlist_ids(body)
        assert expected  # the fake listening does include plays from a playlist
        spotify.plays = FakeResponse(200, body)
        for playlist_id in expected:
            spotify.playlists[playlist_id] = FakeResponse(200, playlist_details(playlist_id))

        sync.main()

        assert spotify.playlists_asked_for() == expected
        assert len(playlist_files(env)) == len(expected)
        assert capsys.readouterr().err == ""

    def test_nothing_about_a_playlist_is_printed_when_a_lookup_fails(self, env, spotify, capsys):
        spotify.plays = FakeResponse(200, plays_from(from_playlist(GYM), from_playlist(MIX)))
        spotify.playlists[GYM] = FakeResponse(200, playlist_details(GYM, "Secret Gym Mix"))
        spotify.playlists[MIX] = FakeResponse(500, {"error": {"message": "Secret Mixtape"}})

        sync.main()

        printed = capsys.readouterr()
        everything = printed.out + printed.err
        for private in (GYM, MIX, "Secret", SECRETS["access_token"]):
            assert private not in everything
        # No count either: the only digits are the file's name and the status code.
        assert printed.err == PLAYLIST_WARNING.format("Playlist request failed: HTTP 500.")

    @pytest.mark.parametrize(
        "contexts",
        [
            (),
            (None,),
            ({"type": "album", "uri": "spotify:album:Album00000000000000001"}, None),
        ],
    )
    def test_a_response_with_no_playlist_plays_makes_no_playlist_request(
        self, env, spotify, clock, capsys, contexts
    ):
        spotify.plays = FakeResponse(200, plays_from(*contexts))

        sync.main()

        assert len(spotify.gets) == 1  # the plays request and nothing else
        assert len(saved_files(env)) == 1
        printed = capsys.readouterr()
        assert printed.out == OK_LINE + "dt=2026-11-29/20261129T233005Z.json\n"
        assert printed.err == ""

    def test_a_failed_plays_fetch_never_asks_about_playlists(self, env, spotify):
        spotify.plays = FakeResponse(500, {})

        with pytest.raises(SystemExit):
            sync.main()

        assert spotify.playlists_asked_for() == []


class TestPlaylistsThroughTheRealRetryLoop:
    def test_a_lookup_that_needs_a_retry_is_still_saved(self, env, spotify, slept):
        spotify.plays = FakeResponse(200, plays_from(from_playlist(MIX)))
        spotify.playlists[MIX] = [FakeResponse(503, {}), FakeResponse(200, playlist_details(MIX))]

        sync.main()

        assert slept == [2]
        assert list(playlist_files(env).values()) == [playlist_details(MIX)]

    def test_a_lookup_that_keeps_failing_is_given_up_on_and_the_rest_are_left(
        self, env, spotify, slept, capsys
    ):
        spotify.plays = FakeResponse(200, plays_from(from_playlist(MIX), from_playlist(GYM)))
        spotify.playlists[MIX] = FakeResponse(429, {})
        spotify.playlists[GYM] = FakeResponse(200, playlist_details(GYM))

        sync.main()

        assert slept == [2, 4, 8]
        assert spotify.playlists_asked_for() == [MIX] * 4
        assert playlist_files(env) == {}
        assert len(saved_files(env)) == 1
        assert capsys.readouterr().err == PLAYLIST_WARNING.format(
            "Gave up after 4 attempts. Last result: HTTP 429."
        )

    def test_a_429_asking_for_a_long_wait_stops_the_lookups_at_once(
        self, env, spotify, slept, capsys
    ):
        spotify.plays = FakeResponse(200, plays_from(from_playlist(MIX), from_playlist(GYM)))
        spotify.playlists[MIX] = FakeResponse(429, {}, headers={"Retry-After": "3600"})

        sync.main()

        assert slept == []
        assert spotify.playlists_asked_for() == [MIX]
        assert "Leaving it for the next run." in capsys.readouterr().err


def test_playlist_files_get_their_place_from_the_shared_layout():
    assert sync.playlist_path is raw_zone.playlist_path


def test_short_keeps_plain_characters_and_caps_the_length():
    assert sync.short("invalid_grant") == "invalid_grant"
    assert sync.short("Bad token.") == "Bad token."
    assert sync.short("\x1b[31mred\x1b[0m\nnext line") == "31mred0mnext line"
    assert len(sync.short("x" * 500)) == 80
    assert sync.short("") == "unknown"
    # Letters from other alphabets count as letters to str.isalnum(). Plain means ASCII.
    assert sync.short("naïve ошибка ok") == "nave  ok"


def test_the_sync_and_the_fake_generator_share_one_path_function():
    assert sync.raw_path is raw_zone.raw_path
    assert fake_api.raw_path is raw_zone.raw_path

    # And they use it: the same fetch time gives the same place under each root.
    fetched_at = datetime(2026, 11, 29, 5, 0, 0, tzinfo=UTC)
    with tempfile.TemporaryDirectory() as real, tempfile.TemporaryDirectory() as fake:
        saved = sync.land(Path(real), fetched_at, b"{}")
        fake_api.write_responses(Path(fake), [(fetched_at, {})])
        (generated,) = saved_files(Path(fake))

        assert saved.relative_to(real) == generated.relative_to(fake)


def test_run_as_a_program_it_does_the_sync_not_nothing():
    # No settings and no network: it must get as far as asking for the first setting.
    root = Path(__file__).resolve().parents[1]

    result = subprocess.run(
        [sys.executable, "-m", "ingestion.api.sync_recently_played"],
        cwd=root,
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.startswith("Sync failed: SPOTIFY_CLIENT_ID is not set.")


def test_the_make_target_runs_the_sync(tmp_path):
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "Makefile").write_text((root / "Makefile").read_text())

    result = subprocess.run(
        ["make", "--no-print-directory", "-n", "sync", "PY=python"],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == "python -m ingestion.api.sync_recently_played"


# Part 3: the S3 target.

BUCKET = "fake-raw-bucket"
REGION = "ap-southeast-2"
# The kind of text AWS puts in an error message. None of it may reach the log.
AWS_MESSAGE = (
    "User: arn:aws:sts::000000000000:assumed-role/fake-sync/run is not authorized to "
    f"perform: s3:PutObject on resource: arn:aws:s3:::{BUCKET}/raw/spotify_api"
)
NEVER_PRINTED = (BUCKET, "arn:aws", "000000000000", "raw/", "spotify_api", "dt=", "not authorized")
PLAYS_KEY = "raw/spotify_api/recently_played/dt=2026-11-29/20261129T233005Z.json"
S3_OK_LINE = "Sync ok: saved 1 response.\n"
ALREADY_SAVED = "A response is already saved for this second. Not overwriting it."


class StubbedS3:
    """A real boto3 S3 client that can't reach AWS. Tests queue the answers it gives.

    .puts holds the parameters of every put_object call, in order. .regions holds the
    region each time the sync asked for a client.
    """

    def __init__(self):
        self.client = boto3.client(
            "s3", region_name=REGION, aws_access_key_id="fake", aws_secret_access_key="fake"
        )
        self.puts: list[dict] = []
        self.regions: list[str] = []
        self.client.meta.events.register_first(
            "provide-client-params.s3.PutObject",
            lambda params, **_: self.puts.append(dict(params)),
        )
        self.stubber = Stubber(self.client)
        self.stubber.activate()

    def saves(self, times: int = 1) -> None:
        for _ in range(times):
            self.stubber.add_response("put_object", {"ETag": '"fake-etag"'})

    def refuses(self, code: str, status: int, retries: int = 0, message: str = AWS_MESSAGE) -> None:
        self.stubber.add_client_error(
            "put_object",
            service_error_code=code,
            service_message=message,
            http_status_code=status,
            response_meta={"RetryAttempts": retries},
        )

    def keys(self) -> list[str]:
        return [put["Key"] for put in self.puts]


@pytest.fixture
def no_aws_sign_in(monkeypatch):
    """Nothing of this machine's AWS setup reaches a client a test builds.

    `make test` passes on what .env holds, AWS_PROFILE included, and boto3 reads the
    profile when a client is built. Fake keys in the environment end its search there.
    """
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "fake")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fake")


@pytest.fixture
def s3(monkeypatch, no_aws_sign_in):
    """Swap the sync's S3 client for a stubbed one."""
    stubbed = StubbedS3()

    def s3_client(region):
        stubbed.regions.append(region)
        return stubbed.client

    monkeypatch.setattr(sync, "s3_client", s3_client)
    yield stubbed
    stubbed.stubber.deactivate()
    # An answer a test queued and the sync never asked for is an upload that didn't happen.
    stubbed.stubber.assert_no_pending_responses()


@pytest.fixture
def s3_env(env, monkeypatch):
    """The settings the sync's function runs with: the S3 target and no local raw zone."""
    monkeypatch.setenv("SYNC_TARGET", "s3")
    monkeypatch.setenv("RAW_BUCKET", BUCKET)
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.delenv("RAW_ROOT")
    return env


def raising_client(problem: Exception):
    """A stand-in S3 client whose upload fails before AWS answers."""

    class Client:
        def put_object(self, **kwargs):
            raise problem

    return Client()


class TestUpload:
    def test_it_is_one_write_once_put_of_the_bytes_unchanged(self, s3):
        body = a_real_shaped_body()
        s3.saves()

        sync.upload(s3.client, BUCKET, PLAYS_KEY, body)

        assert s3.puts == [
            {
                "Bucket": BUCKET,
                "Key": PLAYS_KEY,
                "Body": body,
                "ContentType": "application/json",
                # Without this header the function's role is refused. With it, S3 refuses
                # a name that is taken, so an upload can add but never overwrite.
                "IfNoneMatch": "*",
            }
        ]
        s3.stubber.assert_no_pending_responses()

    def test_a_name_that_is_taken_is_never_overwritten(self, s3):
        s3.refuses("PreconditionFailed", 412)

        with pytest.raises(SyncError) as failure:
            sync.upload(s3.client, BUCKET, PLAYS_KEY, b"{}")

        assert str(failure.value) == ALREADY_SAVED
        assert len(s3.puts) == 1  # no second try of its own

    def test_a_412_after_a_retry_means_the_first_try_landed(self, s3):
        # S3 saved the object, the answer was lost, and boto3 sent the same upload again.
        s3.refuses("PreconditionFailed", 412, retries=1)

        sync.upload(s3.client, BUCKET, PLAYS_KEY, b"{}")

    @pytest.mark.parametrize(
        ("code", "status"),
        [("AccessDenied", 403), ("SlowDown", 503), ("InternalError", 500), ("ExpiredToken", 400)],
    )
    def test_a_refused_upload_names_the_error_code_and_never_aws_own_words(self, s3, code, status):
        s3.refuses(code, status, retries=2)

        with pytest.raises(SyncError) as failure:
            sync.upload(s3.client, BUCKET, PLAYS_KEY, b"{}")

        assert str(failure.value) == f"Could not upload the response ({code})."
        # AWS's own error isn't kept on ours, so nothing can print it by accident.
        assert failure.value.__suppress_context__ is True

    def test_an_error_code_is_trimmed_like_any_other_text_from_outside(self, s3):
        s3.refuses("Odd\ncode: arn:aws" + "x" * 200, 400)

        with pytest.raises(SyncError) as failure:
            sync.upload(s3.client, BUCKET, PLAYS_KEY, b"{}")

        assert "\n" not in str(failure.value)
        assert ":" not in str(failure.value)
        assert len(str(failure.value)) < 120

    def test_an_error_with_no_code_is_still_a_short_safe_line(self, s3):
        s3.refuses("", 400)

        with pytest.raises(SyncError) as failure:
            sync.upload(s3.client, BUCKET, PLAYS_KEY, b"{}")

        assert str(failure.value) == "Could not upload the response (unknown)."

    @pytest.mark.parametrize(
        "problem",
        [
            # Its text holds the address, and the address holds the bucket's name.
            EndpointConnectionError(
                endpoint_url=f"https://{BUCKET}.s3.{REGION}.amazonaws.com/raw/"
            ),
            NoCredentialsError(),
        ],
    )
    def test_no_answer_from_aws_names_only_the_kind_of_failure(self, problem):
        with pytest.raises(SyncError) as failure:
            sync.upload(raising_client(problem), BUCKET, PLAYS_KEY, b"{}")

        assert str(failure.value) == f"Could not upload the response ({type(problem).__name__})."
        assert failure.value.__suppress_context__ is True


@pytest.mark.usefixtures("send_once", "clock")
class TestMainUploadsToS3:
    def test_a_good_run_uploads_the_response_unchanged_and_says_nothing_of_where(
        self, s3_env, spotify, s3, capsys
    ):
        body = a_real_shaped_body()
        spotify.plays = FakeResponse(200, body)
        s3.saves()

        sync.main()

        assert [(put["Bucket"], put["Key"], put["Body"]) for put in s3.puts] == [
            (BUCKET, PLAYS_KEY, body)
        ]
        assert s3.puts[0]["IfNoneMatch"] == "*"
        assert s3.regions == [REGION]
        assert saved_files(s3_env) == []  # nothing is left on the runner's disk
        printed = capsys.readouterr()
        assert printed.out == S3_OK_LINE
        assert printed.err == ""

    def test_playlist_answers_are_uploaded_after_the_plays_each_as_its_own_object(
        self, s3_env, spotify, s3, capsys
    ):
        spotify.plays = FakeResponse(200, plays_from(from_playlist(GYM), from_playlist(MIX)))
        spotify.playlists[GYM] = FakeResponse(200, playlist_details(GYM, "Secret Gym Mix"))
        spotify.playlists[MIX] = FakeResponse(200, playlist_details(MIX, "Secret Mixtape"))
        s3.saves(3)

        sync.main()

        assert s3.keys() == [
            PLAYS_KEY,
            f"raw/spotify_api/playlists/dt=2026-11-29/20261129T233005Z_{GYM}.json",
            f"raw/spotify_api/playlists/dt=2026-11-29/20261129T233005Z_{MIX}.json",
        ]
        assert s3.puts[1]["Body"] == playlist_details(GYM, "Secret Gym Mix")
        assert all(put["IfNoneMatch"] == "*" for put in s3.puts)
        printed = capsys.readouterr()
        assert printed.out == S3_OK_LINE
        assert printed.err == ""

    def test_the_plays_are_uploaded_before_the_first_playlist_is_asked_for(
        self, s3_env, spotify, s3
    ):
        spotify.plays = FakeResponse(200, plays_from(from_playlist(MIX)))
        uploaded = []

        def answer_and_look():
            uploaded.append(s3.keys())
            return FakeResponse(200, playlist_details(MIX))

        spotify.playlists[MIX] = answer_and_look
        s3.saves(2)

        sync.main()

        assert uploaded == [[PLAYS_KEY]]
        assert len(s3.puts) == 2

    def test_a_playlist_upload_that_fails_is_a_warning_and_the_run_still_succeeds(
        self, s3_env, spotify, s3, capsys
    ):
        spotify.plays = FakeResponse(200, plays_from(from_playlist(GYM)))
        spotify.playlists[GYM] = FakeResponse(200, playlist_details(GYM))
        s3.saves()
        s3.refuses("AccessDenied", 403)

        sync.main()  # exits 0: no SystemExit

        printed = capsys.readouterr()
        assert printed.out == S3_OK_LINE
        assert printed.err == PLAYLIST_WARNING.format(
            "Could not upload the response (AccessDenied)."
        )
        for text in NEVER_PRINTED:
            assert text not in printed.out + printed.err

    def test_a_plays_upload_that_fails_exits_non_zero_and_asks_for_no_playlists(
        self, s3_env, spotify, s3, capsys
    ):
        spotify.plays = FakeResponse(200, plays_from(from_playlist(GYM)))
        spotify.playlists[GYM] = FakeResponse(200, playlist_details(GYM))
        s3.refuses("AccessDenied", 403)

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        assert spotify.playlists_asked_for() == []
        printed = capsys.readouterr()
        assert printed.out == ""
        assert printed.err == "Sync failed: Could not upload the response (AccessDenied).\n"
        for text in NEVER_PRINTED:
            assert text not in printed.err

    def test_a_response_already_saved_for_this_second_fails_the_run(
        self, s3_env, spotify, s3, capsys
    ):
        s3.refuses("PreconditionFailed", 412)

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        assert capsys.readouterr().err == f"Sync failed: {ALREADY_SAVED}\n"

    def test_an_upload_that_landed_on_a_lost_first_try_is_a_good_run(
        self, s3_env, spotify, s3, capsys
    ):
        s3.refuses("PreconditionFailed", 412, retries=1)

        sync.main()

        printed = capsys.readouterr()
        assert printed.out == S3_OK_LINE
        assert printed.err == ""

    def test_no_sign_in_to_aws_is_one_short_line_without_the_bucket(
        self, s3_env, spotify, capsys, monkeypatch
    ):
        problem = EndpointConnectionError(endpoint_url=f"https://{BUCKET}.s3.amazonaws.com/")
        monkeypatch.setattr(sync, "s3_client", lambda region: raising_client(problem))

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        printed = capsys.readouterr()
        assert printed.err == (
            "Sync failed: Could not upload the response (EndpointConnectionError).\n"
        )
        assert BUCKET not in printed.out + printed.err

    @pytest.mark.parametrize("missing", ["RAW_BUCKET", "AWS_REGION"])
    def test_a_missing_s3_setting_fails_before_anything_is_asked_of_spotify(
        self, s3_env, spotify, s3, capsys, monkeypatch, missing
    ):
        monkeypatch.delenv(missing)

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        assert capsys.readouterr().err.startswith(f"Sync failed: {missing} is not set.")
        assert spotify.posts == [] and spotify.gets == []
        assert s3.puts == []

    def test_the_spotify_settings_are_still_asked_for_first(
        self, s3_env, spotify, capsys, monkeypatch
    ):
        monkeypatch.delenv("SPOTIFY_CLIENT_ID")
        monkeypatch.delenv("RAW_BUCKET")

        with pytest.raises(SystemExit):
            sync.main()

        assert capsys.readouterr().err.startswith("Sync failed: SPOTIFY_CLIENT_ID is not set.")

    def test_a_local_raw_zone_in_the_settings_changes_nothing_about_an_upload(
        self, s3_env, spotify, s3, capsys, monkeypatch
    ):
        # My laptop's .env has RAW_ROOT. The switch decides, and spaces around it don't matter.
        monkeypatch.setenv("RAW_ROOT", "data/raw")
        monkeypatch.setenv("SYNC_TARGET", " s3 ")
        s3.saves()

        sync.main()

        assert s3.keys() == [PLAYS_KEY]
        assert saved_files(s3_env) == []
        assert capsys.readouterr().out == S3_OK_LINE

    def test_an_upload_never_looks_at_the_local_raw_zone_setting(
        self, s3_env, spotify, s3, capsys, monkeypatch
    ):
        # A value the local target refuses. An upload has no use for it, so it is not checked.
        monkeypatch.setenv("RAW_ROOT", str(s3_env / "outside-data"))
        s3.saves()

        sync.main()

        assert s3.keys() == [PLAYS_KEY]
        assert saved_files(s3_env) == []
        assert capsys.readouterr().out == S3_OK_LINE

    def test_a_client_that_cannot_be_built_fails_before_anything_is_asked_of_spotify(
        self, s3_env, spotify, capsys, monkeypatch
    ):
        def no_client(region):
            raise ValueError(f"no such region, and by the way the bucket is {BUCKET}")

        monkeypatch.setattr(sync, "s3_client", no_client)

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        assert capsys.readouterr().err == "Sync failed: unexpected ValueError.\n"
        assert spotify.posts == [] and spotify.gets == []

    @pytest.mark.parametrize("target", ["S3", "s3-bucket-typo", f"s3://{BUCKET}", "true"])
    def test_a_target_it_does_not_know_fails_before_any_request_and_is_not_echoed(
        self, s3_env, spotify, s3, capsys, monkeypatch, target
    ):
        monkeypatch.setenv("SYNC_TARGET", target)

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        printed = capsys.readouterr()
        assert printed.err == "Sync failed: SYNC_TARGET must be `local` or `s3`.\n"
        assert spotify.posts == [] and spotify.gets == []
        assert s3.puts == [] and s3.regions == []


@pytest.mark.usefixtures("send_once", "clock")
class TestTheLocalTargetIsTheDefault:
    @pytest.mark.parametrize("target", [None, "", "local", " local "])
    def test_without_the_switch_the_sync_lands_on_disk_and_builds_no_s3_client(
        self, env, spotify, capsys, monkeypatch, target
    ):
        if target is not None:
            monkeypatch.setenv("SYNC_TARGET", target)
        # Set on my laptop for `make load`. On their own they must not turn the upload on.
        monkeypatch.setenv("RAW_BUCKET", BUCKET)
        monkeypatch.setenv("AWS_REGION", REGION)
        built = []
        monkeypatch.setattr(sync, "s3_client", built.append)

        sync.main()

        assert built == []
        assert [path.relative_to(env) for path in saved_files(env)] == [
            Path("data/raw/spotify_api/recently_played/dt=2026-11-29/20261129T233005Z.json")
        ]
        assert capsys.readouterr().out == OK_LINE + "dt=2026-11-29/20261129T233005Z.json\n"


def test_s3_keys_use_the_shared_layout_under_the_prefix_the_role_may_write_to():
    fetched_at = datetime(2026, 11, 29, 5, 0, 0, tzinfo=UTC)

    assert raw_path(raw_zone.S3_ROOT, fetched_at).as_posix() == (
        "raw/spotify_api/recently_played/dt=2026-11-29/20261129T050000Z.json"
    )
    assert raw_zone.playlist_path(raw_zone.S3_ROOT, fetched_at, GYM).as_posix() == (
        f"raw/spotify_api/playlists/dt=2026-11-29/20261129T050000Z_{GYM}.json"
    )
    # The same place under its root as a file `make fake` writes.
    with tempfile.TemporaryDirectory() as fake:
        fake_api.write_responses(Path(fake), [(fetched_at, {})])
        (generated,) = saved_files(Path(fake))
        assert raw_path(raw_zone.S3_ROOT, fetched_at).relative_to(raw_zone.S3_ROOT) == (
            generated.relative_to(fake)
        )


def test_the_s3_prefix_is_the_one_the_function_role_allows():
    root = Path(__file__).resolve().parents[1]
    role = (root / "infra" / "modules" / "sync" / "sync_function.tf").read_text()

    # The one statement that allows an upload, and the only place it may go.
    allowed = re.search(
        r'effect\s*=\s*"Allow"\s*actions\s*=\s*\["s3:PutObject"\]\s*resources\s*=\s*\[(.+?)\]', role
    )
    assert allowed
    # The bucket's ARN reaches the sync module as a variable (infra/main.tf passes it in).
    assert allowed.group(1) == f'"${{var.raw_bucket_arn}}/{raw_zone.S3_ROOT.as_posix()}/*"'


def _what_the_code_does(source: str) -> str:
    """A fingerprint of a Python file with its comments and docstrings left out.

    The file is parsed, which drops the comments, each docstring is taken off, and what
    is left is written back out as code and hashed. Two files that differ only in comments,
    docstrings or layout get the same fingerprint.
    """
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                node.body = node.body[1:] or [ast.Pass()]
    return hashlib.sha256(ast.unparse(tree).encode("utf-8")).hexdigest()


def _raw_zone_without_the_export(source: str) -> str:
    """raw_zone.py's code with what the export's layout added taken out again.

    ADR 0027 added three things, which the sync never uses: the `EXPORT_DIR` constant, the
    `export_path` function, and `date` beside `datetime` in an import. ADR 0031 added four
    more for the track lookups' answers, which the sync never uses either: the constants
    `TRACK_DIR`, `TRACK_FOUND` and `TRACK_NOT_FOUND`, and the `track_path` function. Each
    must be there to be taken out, so this fails if one is renamed or goes missing.
    Anything else that changed stays in, and the fingerprint then shows it.
    """
    tree = ast.parse(source)
    taken_out = []
    kept = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in ("export_path", "track_path"):
            taken_out.append(node.name)
            continue
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and ast.unparse(node.targets[0])
            in ("EXPORT_DIR", "TRACK_DIR", "TRACK_FOUND", "TRACK_NOT_FOUND")
        ):
            taken_out.append(ast.unparse(node.targets[0]))
            continue
        if isinstance(node, ast.ImportFrom) and node.module == "datetime":
            taken_out += [alias.name for alias in node.names if alias.name == "date"]
            node.names = [alias for alias in node.names if alias.name != "date"]
        kept.append(node)
    assert sorted(taken_out) == [
        "EXPORT_DIR",
        "TRACK_DIR",
        "TRACK_FOUND",
        "TRACK_NOT_FOUND",
        "date",
        "export_path",
        "track_path",
    ]
    tree.body = kept
    return ast.unparse(tree)


def test_the_clean_up_changed_only_comments_and_docstrings_under_ingestion():
    # The clean-up removed the sync's workflow (ADR 0016) and reworded the comments here
    # that described it. It changed nothing the sync does, and the function was not
    # redeployed. Each fingerprint is of the file on `main` before the clean-up, taken on
    # Python 3.12. A later change to what a file does changes its fingerprint on purpose.
    # The sync's three files are in ingestion/api/ since ADR 0034: a move, with the
    # fingerprints kept.
    before_the_clean_up = {
        "__init__.py": "d74ff0ee8da3b9806b18c877dbf29bbde50b5bd8e4dad7a3a725000feb82e8f1",
        "api/auth.py": "f282cc9ddf734f91b0fb42f9325cef3b7aa4bf3aebe07c55178564195066e7e6",
        "api/lambda_handler.py": (
            "2488a012ae3e5a696d2380dfe1d10f1841f8b67813184a756d8fa115b6970042"
        ),
        "raw_zone.py": "f691d932bcbc39d2136ae214bbe6330f767482559fea776de6fb3aeae147814b",
        "api/sync_recently_played.py": (
            "4fbcd70c42b1d9375dd4245372dfc6f40ad2c23f06fe7d6d1f0c5485eb81e88e"
        ),
    }
    # What the move changed in those files, and nothing else: where an import finds a
    # module, and how many folders up from the sync's file the repo is. Each line is
    # put back as it was before a file is fingerprinted, so a pin that still holds
    # says the move changed only these lines.
    changed_by_the_move = {
        "api/lambda_handler.py": ["from ingestion.api import sync_recently_played as sync"],
        "api/sync_recently_played.py": [
            "from ingestion.api.auth import PLAYLIST_URL,",
            'REPO_FAKE_ZONE = Path(__file__).resolve().parents[2] / "data" / "fake"',
        ],
    }
    # Files added since, which the clean-up didn't touch: `make load` (phase 2, step 2),
    # the path printer dbt's build uses (phase 2, step 1), the fake export (phase 3,
    # step 1), the export's uploader (phase 3, step 3), the export's part of the load
    # (phase 3, step 5), the track lookups, their part of the load and their fake
    # answers (phase 3, step 7), and the comparison of the two sources (phase 3, step 8).
    # None is in the function's zip, but for the sync's folder's own `__init__.py` (ADR
    # 0034): one docstring and no code, as each source's folder has. `make load` is five
    # files since it was split (ADR 0034): the runner, the three modules every loader
    # shares, and the API's own part.
    added_since = [
        "load.py",
        "zones.py",
        "raw_bucket.py",
        "raw_files.py",
        "api/load_api.py",
        "warehouse_path.py",
        "export/fake_export.py",
        "export/upload_export.py",
        "export/load_export.py",
        "lookups/enrich_tracks.py",
        "lookups/load_tracks.py",
        "lookups/fake_tracks.py",
        "compare_sources.py",
        "api/__init__.py",
        "export/__init__.py",
        "lookups/__init__.py",
    ]
    # Files changed on purpose since, so their pins are gone. The fake generator: its albums
    # gained the fields a real one carries (phase 2, step 4), and it was split into the
    # runner of `make fake` and the API's own part (ADR 0034). Neither is in the function's
    # zip, and their own tests pin what they write.
    changed_since = ["fake.py", "api/fake_api.py"]
    folder = Path(__file__).resolve().parents[1] / "ingestion"
    assert sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*.py")) == (
        sorted([*before_the_clean_up, *added_since, *changed_since])
    )
    for source in ("api", "export", "lookups"):
        assert (folder / source / "__init__.py").read_text(encoding="utf-8").count("\n") == 1
    for name, fingerprint in before_the_clean_up.items():
        source = (folder / name).read_text(encoding="utf-8")
        for line in changed_by_the_move.get(name, []):
            assert source.count(line) == 1, (name, line)
            # As it read in the flat folder: no `api` in the import's path, and one
            # folder fewer between the file and the repo.
            before = line.replace("ingestion.api", "ingestion").replace("parents[2]", "parents[1]")
            assert before != line
            source = source.replace(line, before)
        if name == "raw_zone.py":
            # It gained the export's place in a raw zone (ADR 0027) and the track lookups'
            # (ADR 0031), on purpose. With both taken out again, it is still the file the
            # sync was deployed with.
            source = _raw_zone_without_the_export(source)
        now = _what_the_code_does(source)
        assert now == fingerprint, (
            f"{name}: the clean-up set this pin to show it changed only comments: the next "
            "change to the sync's code should update it or delete it on purpose. "
            f"The fingerprint is now {now}. Compute it on Python 3.12: another version "
            "can write the same code out differently."
        )

    # The fingerprint sees code and nothing else.
    code = "def add(a, b):\n    return a + b\n"
    reworded = (
        '"""Sums."""\n\n\ndef add(a, b):\n'
        '    """Add two numbers."""\n    # plainly\n    return a + b\n'
    )
    assert _what_the_code_does(reworded) == _what_the_code_does(code)
    assert _what_the_code_does(code.replace("a + b", "a - b")) != _what_the_code_does(code)
    # A string that is not a docstring is code: the sync's messages are what it prints.
    assert _what_the_code_does('x = "one"\n') != _what_the_code_does('x = "two"\n')

    # And the comments it reworded no longer describe the workflow as something that runs.
    for name in before_the_clean_up:
        text = (folder / name).read_text(encoding="utf-8").lower()
        for stale in ("workflow", "oidc", "public log"):
            assert stale not in text, f"{name}: {stale}"


@pytest.mark.usefixtures("no_aws_sign_in")
def test_the_s3_client_retries_three_times_in_all_and_never_waits_long():
    client = sync.s3_client(REGION)

    config = client.meta.config
    assert client.meta.service_model.service_name == "s3"
    assert client.meta.region_name == REGION
    assert config.retries["mode"] == "standard"
    assert config.retries["total_max_attempts"] == 3
    assert config.connect_timeout == 5
    assert config.read_timeout == 20


# The tests above tell the stub how many retries there were. These go through boto3's own
# retry code: only the HTTP send is replaced, so each attempt gets the next canned answer.


class Body(io.BytesIO):
    """An HTTP body the way botocore reads one."""

    def stream(self, **kwargs):
        yield self.read()


def s3_error(status: int, code: str) -> tuple[int, bytes]:
    xml = f"<Error><Code>{code}</Code><Message>{AWS_MESSAGE}</Message></Error>"
    return status, xml.encode()


@pytest.fixture
def s3_over_fake_http(monkeypatch, no_aws_sign_in):
    """The sync's own S3 client, retries and all. Returns a function that queues answers."""
    monkeypatch.setattr(time, "sleep", lambda seconds: None)  # boto3 waits between attempts
    client = sync.s3_client(REGION)
    answers: list[tuple[int, bytes]] = []
    sent: list[str] = []

    def send(request, **kwargs):
        header = request.headers["If-None-Match"]
        sent.append(header.decode() if isinstance(header, bytes) else header)
        status, body = answers.pop(0)
        return AWSResponse(request.url, status, {}, Body(body))

    client.meta.events.register_first("before-send.s3.PutObject", send)

    def queue(*queued):
        answers.extend(queued)
        return client, sent

    return queue


class TestUploadThroughBoto3sOwnRetries:
    def test_a_412_after_a_failed_attempt_counts_as_saved(self, s3_over_fake_http):
        client, sent = s3_over_fake_http(
            s3_error(500, "InternalError"), s3_error(412, "PreconditionFailed")
        )

        sync.upload(client, BUCKET, PLAYS_KEY, b"{}")

        assert sent == ["*", "*"]  # the retry is write-once too

    def test_a_412_on_the_first_attempt_is_not_retried_and_fails(self, s3_over_fake_http):
        client, sent = s3_over_fake_http(s3_error(412, "PreconditionFailed"), (200, b""))

        with pytest.raises(SyncError) as failure:
            sync.upload(client, BUCKET, PLAYS_KEY, b"{}")

        assert str(failure.value) == ALREADY_SAVED
        assert len(sent) == 1

    def test_an_error_that_keeps_coming_is_given_three_attempts_in_all(self, s3_over_fake_http):
        client, sent = s3_over_fake_http(*[s3_error(503, "SlowDown")] * 4)

        with pytest.raises(SyncError) as failure:
            sync.upload(client, BUCKET, PLAYS_KEY, b"{}")

        assert str(failure.value) == "Could not upload the response (SlowDown)."
        assert len(sent) == sync.S3_ATTEMPTS == 3

    def test_an_upload_that_works_on_the_second_attempt_is_saved(self, s3_over_fake_http):
        client, sent = s3_over_fake_http(s3_error(500, "InternalError"), (200, b""))

        sync.upload(client, BUCKET, PLAYS_KEY, b"{}")

        assert len(sent) == 2

    def test_a_refusal_is_not_retried(self, s3_over_fake_http):
        client, sent = s3_over_fake_http(s3_error(403, "AccessDenied"), (200, b""))

        with pytest.raises(SyncError) as failure:
            sync.upload(client, BUCKET, PLAYS_KEY, b"{}")

        assert str(failure.value) == "Could not upload the response (AccessDenied)."
        assert len(sent) == 1
