"""Tests for the sync. No network and no real credentials: Spotify is faked throughout.

The file has two parts.

Part 1 tests send_with_retries, the retry loop. Those tests fail until it is written.

Part 2 tests everything around it. There the retry loop is swapped for a stand-in that
sends once and never retries, so each piece is tested on its own.
"""

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
import requests

from ingestion import fake_api
from ingestion import sync_recently_played as sync
from ingestion.raw_zone import raw_path
from ingestion.sync_recently_played import SyncError

SECRETS = {
    "client_secret": "fake-client-secret",
    "refresh_token": "fake-refresh-token",
    "access_token": "fake-access-token",
}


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


# Part 1: send_with_retries. Yours to make pass.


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
        assert "503" in str(stopped.value)
        assert "4" in str(stopped.value)
        assert "body-text" not in str(stopped.value)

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

    def test_a_429_asking_for_too_long_a_wait_gives_up_at_once(self, waits):
        send = sender(FakeResponse(429, {}, headers={"Retry-After": "3600"}))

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
        assert "fake-access-token" not in str(stopped.value)

    def test_it_never_waits_after_the_last_attempt(self, waits):
        send = sender(*[FakeResponse(500, {}) for _ in range(4)])

        with pytest.raises(SyncError):
            sync.send_with_retries(send, waits.sleep)

        # Three waits for four attempts: nothing is gained by sleeping before giving up.
        assert len(waits) == 3


# Part 2: everything around the retry loop.


@pytest.fixture
def send_once(monkeypatch):
    """Swap the retry loop for one that sends exactly once."""
    monkeypatch.setattr(sync, "send_with_retries", lambda send, sleep=None: send())


@pytest.fixture
def spotify(monkeypatch):
    """Fake both Spotify endpoints. Tests set .token and .plays to choose the answers."""

    class Spotify:
        token = FakeResponse(200, {"access_token": SECRETS["access_token"]})
        plays = FakeResponse(200, {"items": [], "cursors": None, "next": None})
        posts: list = []
        gets: list = []

    fake = Spotify()
    fake.posts, fake.gets = [], []

    def post(url, **kwargs):
        fake.posts.append((url, kwargs))
        return fake.token

    def get(url, **kwargs):
        fake.gets.append((url, kwargs))
        return fake.plays

    monkeypatch.setattr(sync.requests, "post", post)
    monkeypatch.setattr(sync.requests, "get", get)
    return fake


def a_real_shaped_body() -> bytes:
    """One full fake response, 50 plays, as the bytes Spotify would send."""
    _, response = fake_api.build_responses(seed=1, days=7)[100]
    assert len(response["items"]) == 50
    return json.dumps(response).encode()


@pytest.mark.usefixtures("send_once")
class TestGetAccessToken:
    def test_sends_the_refresh_token_and_returns_the_access_token(self, spotify):
        token = sync.get_access_token("fake-client-id", SECRETS["client_secret"], "the-refresh")

        assert token == SECRETS["access_token"]
        url, sent = spotify.posts[0]
        assert url == "https://accounts.spotify.com/api/token"
        assert sent["data"] == {"grant_type": "refresh_token", "refresh_token": "the-refresh"}
        assert sent["auth"] == ("fake-client-id", SECRETS["client_secret"])
        assert sent["timeout"] > 0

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

    @pytest.mark.parametrize("body", [{}, {"access_token": ""}, ["not", "an", "object"]])
    def test_a_200_without_a_token_is_a_failure(self, spotify, body):
        spotify.token = FakeResponse(200, body)

        with pytest.raises(SyncError, match="no access token"):
            sync.get_access_token("id", "secret", "refresh")


@pytest.mark.usefixtures("send_once")
class TestFetchRecentlyPlayed:
    def test_asks_for_50_plays_with_the_access_token(self, spotify):
        sync.fetch_recently_played("the-access-token")

        url, sent = spotify.gets[0]
        assert url == "https://api.spotify.com/v1/me/player/recently-played"
        assert sent["params"] == {"limit": 50}
        assert sent["headers"] == {"Authorization": "Bearer the-access-token"}
        assert sent["timeout"] > 0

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

    @pytest.mark.parametrize(
        ("body", "reason"),
        [
            (b"<html>gateway error</html>", "not JSON"),
            (b'["a", "list"]', "no list of plays"),
            (b'{"error": "odd"}', "no list of plays"),
            (b'{"items": "not a list"}', "no list of plays"),
        ],
    )
    def test_a_200_that_is_not_a_list_of_plays_is_not_saved(self, spotify, body, reason):
        spotify.plays = FakeResponse(200, body)

        with pytest.raises(SyncError, match=reason):
            sync.fetch_recently_played("token")

    def test_a_response_over_the_size_limit_is_not_saved(self, spotify, monkeypatch):
        monkeypatch.setattr(sync, "MAX_BYTES", 10)
        spotify.plays = FakeResponse(200, b'{"items": []}')

        with pytest.raises(SyncError, match="MB"):
            sync.fetch_recently_played("token")

    def test_the_size_limit_is_five_megabytes(self):
        assert sync.MAX_BYTES == 5 * 1024 * 1024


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


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A complete set of settings, with the raw zone in a temporary folder."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "fake-client-id")
    monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", SECRETS["client_secret"])
    monkeypatch.setenv("SPOTIFY_REFRESH_TOKEN", SECRETS["refresh_token"])
    monkeypatch.setenv("RAW_ROOT", "data/raw")
    return tmp_path


def saved_files(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file()]


@pytest.mark.usefixtures("send_once")
class TestMain:
    def test_a_good_run_saves_the_response_unchanged(self, env, spotify):
        body = a_real_shaped_body()
        spotify.plays = FakeResponse(200, body)

        sync.main()

        files = saved_files(env)
        assert len(files) == 1
        assert files[0].read_bytes() == body
        assert files[0].relative_to(env).parts[:4] == (
            "data",
            "raw",
            "spotify_api",
            "recently_played",
        )
        # Named for the moment of the fetch, in UTC.
        fetched_at = datetime.strptime(files[0].stem, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        assert abs((datetime.now(UTC) - fetched_at).total_seconds()) < 60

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

    @pytest.mark.parametrize("raw_root", ["data/fake", "data/fake/raw", "./data/fake/raw/"])
    def test_real_plays_are_refused_a_place_in_the_fake_raw_zone(
        self, env, spotify, capsys, monkeypatch, raw_root
    ):
        monkeypatch.setenv("RAW_ROOT", raw_root)

        with pytest.raises(SystemExit) as stopped:
            sync.main()

        assert stopped.value.code == 1
        assert "data/fake" in capsys.readouterr().err
        assert spotify.posts == [] and spotify.gets == []
        assert saved_files(env) == []


def test_short_keeps_plain_characters_and_caps_the_length():
    assert sync.short("invalid_grant") == "invalid_grant"
    assert sync.short("Bad token.") == "Bad token."
    assert sync.short("\x1b[31mred\x1b[0m\nnext line") == "31mred0mnext line"
    assert len(sync.short("x" * 500)) == 80
    assert sync.short("") == "unknown"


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

    assert result.stdout.strip() == "python -m ingestion.sync_recently_played"
