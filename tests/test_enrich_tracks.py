"""Tests for the track lookups: `make enrich`.

No network, no AWS and no real credentials. Spotify is faked throughout: `requests.get`
and `requests.post` are swapped for stand-ins, and a test that sends a request any other
way fails. No test waits either: `time.sleep` is a list of the waits asked for.

Invented data only. Each test builds a raw zone in a temporary folder, from plays and
export records it writes itself, and loads it with the real loader, so the lookups read a
warehouse `make load` built. A "real" zone here is real in its settings and nothing else.
"""

import ast
import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import boto3
import botocore.session
import duckdb
import pytest
import requests

from ingestion import fake as make_fake
from ingestion import load as make_load
from ingestion.api import fake_api
from ingestion.api import sync_recently_played as sync
from ingestion.export import fake_export, upload_export
from ingestion.lookups import enrich_tracks as enrich
from ingestion.lookups import fake_tracks, load_tracks
from ingestion.raw_zone import TRACK_DIR, export_path, raw_path, track_path

ROOT = Path(__file__).resolve().parents[1]
REAL_RAW_ROOT = Path("data/raw")
REAL_WAREHOUSE = Path("data/listening.duckdb")
FAKE_WAREHOUSE = Path("data/fake/listening.duckdb")
DELIVERED = date(2031, 2, 3)  # an invented delivery
FETCHED = datetime(2031, 2, 1, 9, tzinfo=UTC)  # an invented fetch

TRACK_URL = "https://api.spotify.com/v1/tracks/"
SECRETS = {
    "client_id": "fake-client-id",
    "client_secret": "fake-client-secret",
    "refresh_token": "fake-refresh-token",
    "access_token": "fake-access-token",
    "second_token": "fake-second-access-token",
}
# What must never be printed: a credential, and anything about a track.
NAME, ARTIST, ALBUM, ISRC = "Invénted Name", "Invénted Ärtist", "Invénted Album", "ZZINV0000001"
BODY_TEXT = "text-only-a-response-body-holds"
NEVER_PRINTED = (
    *SECRETS.values(),
    "Invented",
    "Invénted",
    ISRC,
    BODY_TEXT,
    "Bearer",
    "spotify:track",
)

NOT_AN_OBJECT = "A track answer is not one JSON object in UTF-8. Not saving it."
DRY = "Dry run: no request was made. `make enrich CONFIRM=1` looks them up."
NOTHING = "Nothing to look up."
RESUME = "Run `make enrich CONFIRM=1` again to carry on: a saved answer is not asked for again."


def invented(number: int) -> str:
    """A track ID shaped like Spotify's, 22 letters and digits, and plainly made up."""
    return f"InventedTrack{number:09d}"


def uri(track_id: str) -> str:
    return f"spotify:track:{track_id}"


A, B, C, D, IN_API = (invented(number) for number in (1, 2, 3, 4, 900_000_099))


def a_track(track_id: str) -> dict:
    """A small answer shaped like a track object, holding what must never be printed."""
    return {
        "id": track_id,
        "name": NAME,
        "external_ids": {"isrc": ISRC},
        "artists": [{"id": "InventedArtist00000001", "name": ARTIST}],
        "album": {"id": "InventedAlbum000000001", "name": ALBUM},
    }


def as_delivered(body) -> bytes:
    """A body's bytes with spacing a re-encode would lose, and text kept as text."""
    return json.dumps(body, ensure_ascii=False, indent=1).encode("utf-8") + b"\n"


class FakeResponse:
    """Just enough of requests.Response: a status, headers and a body."""

    def __init__(self, status_code: int, body=None, headers: dict | None = None):
        self.status_code = status_code
        self.headers = headers or {}
        self.content = body if isinstance(body, bytes) else as_delivered(body)

    def json(self):
        return json.loads(self.content)


def found(track_id: str) -> FakeResponse:
    return FakeResponse(200, a_track(track_id))


NOT_FOUND_BODY = {"error": {"status": 404, "message": f"Resource not found {BODY_TEXT}"}}


def not_found() -> FakeResponse:
    return FakeResponse(404, NOT_FOUND_BODY)


def rate_limited(retry_after: str | None = "7") -> FakeResponse:
    """A 429 as a rate limit sends it: no `reason` in the body."""
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    return FakeResponse(429, {"error": {"status": 429, "message": BODY_TEXT}}, headers)


def quota_exceeded(nested: bool = False, retry_after: str | None = "86400") -> FakeResponse:
    """A 429 as a used-up quota sends it: the body says QUOTA_EXCEEDED."""
    error = {"status": 429, "message": BODY_TEXT}
    body = {"error": {**error, "reason": "QUOTA_EXCEEDED"}} if nested else {
        "error": error,
        "reason": "QUOTA_EXCEEDED",
    }
    return FakeResponse(429, body, {} if retry_after is None else {"Retry-After": retry_after})


class Waits(list):
    """Stands in for time.sleep: a list of the waits asked for, each returning at once."""

    def sleep(self, seconds: float) -> None:
        self.append(seconds)


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """An empty folder to run in, with none of .env's settings: `make test` passes them on."""
    monkeypatch.chdir(tmp_path)
    for name in (
        "FAKE",
        "CONFIRM",
        "RAW_ROOT",
        "WAREHOUSE",
        "USER_ID",
        "RAW_BUCKET",
        "AWS_REGION",
        "AWS_PROFILE",
        "OFFLINE",
        "SPOTIFY_CLIENT_ID",
        "SPOTIFY_CLIENT_SECRET",
        "SPOTIFY_REFRESH_TOKEN",
        "SYNC_TARGET",
    ):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture(autouse=True)
def no_real_aws(monkeypatch):
    """No test here can reach AWS: making an AWS client, by any route, fails the test."""
    asked: list[str] = []

    def refuse(route: str):
        def refused(*args, **kwargs):
            asked.append(route)
            raise AssertionError(f"a test made an AWS client ({route})")

        return refused

    monkeypatch.setattr(make_load, "s3_client", refuse("make_load.s3_client"))
    monkeypatch.setattr(sync, "s3_client", refuse("sync.s3_client"))
    monkeypatch.setattr(upload_export, "s3_for", refuse("upload_export.s3_for"))
    monkeypatch.setattr(boto3, "client", refuse("boto3.client"))
    monkeypatch.setattr(boto3, "resource", refuse("boto3.resource"))
    monkeypatch.setattr(boto3, "Session", refuse("boto3.Session"))
    monkeypatch.setattr(
        botocore.session.Session, "create_client", refuse("botocore's create_client")
    )
    yield asked
    assert asked == [], "a test made an AWS client"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No test here can reach Spotify, or anything: a request sent for real fails the test."""
    sent: list[str] = []

    def refuse(route: str):
        def refused(*args, **kwargs):
            sent.append(route)
            raise AssertionError(f"a test sent a real request ({route})")

        return refused

    monkeypatch.setattr(requests, "get", refuse("requests.get"))
    monkeypatch.setattr(requests, "post", refuse("requests.post"))
    monkeypatch.setattr(requests, "request", refuse("requests.request"))
    monkeypatch.setattr(requests.Session, "request", refuse("a requests session"))
    monkeypatch.setattr(requests.Session, "send", refuse("a requests session"))
    yield sent
    assert sent == [], "a test sent a real request"


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    """No test here waits: time.sleep is a list of the waits asked for."""
    slept = Waits()
    monkeypatch.setattr(enrich.time, "sleep", slept.sleep)
    return slept


@pytest.fixture
def spotify(monkeypatch):
    """Fake Spotify. Tests set .answers to choose what a track's request gets.

    .answers maps a track ID to one response, given every time, or to a list, given one
    per request. An exception in either place is raised, not returned. A track that isn't
    in it is found. .asked holds the track IDs requested, in order, and .tokens the access
    token each request carried. .token is what the token endpoint answers, one response
    or a list.
    """

    class Spotify:
        def __init__(self):
            self.answers: dict = {}
            self.token = FakeResponse(200, {"access_token": SECRETS["access_token"]})
            self.asked: list[str] = []
            self.tokens: list[str] = []
            self.gets: list[tuple[str, dict]] = []
            self.posts: list[tuple[str, dict]] = []

    fake = Spotify()

    def give(chosen):
        outcome = chosen.pop(0) if isinstance(chosen, list) else chosen
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def post(url, **kwargs):
        fake.posts.append((url, kwargs))
        return give(fake.token)

    def get(url, **kwargs):
        fake.gets.append((url, kwargs))
        assert url.startswith(TRACK_URL), "a request to another endpoint than Get Track"
        track_id = url.removeprefix(TRACK_URL)
        fake.asked.append(track_id)
        fake.tokens.append(kwargs["headers"]["Authorization"].removeprefix("Bearer "))
        return give(fake.answers.get(track_id, found(track_id)))

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(requests, "post", post)
    return fake


@pytest.fixture
def credentials(monkeypatch):
    """The three settings the sync's token path reads, as .env would give them."""
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", SECRETS["client_id"])
    monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", SECRETS["client_secret"])
    monkeypatch.setenv("SPOTIFY_REFRESH_TOKEN", SECRETS["refresh_token"])


def record(track_uri: str | None, minute: int, **more) -> dict:
    """One invented export record, with the fields the loader and the lookups read."""
    moment = datetime(2020, 5, 1, 10, tzinfo=UTC) + timedelta(minutes=minute)
    return {
        "ts": moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ms_played": 200_000,
        "master_metadata_track_name": NAME if track_uri else None,
        "master_metadata_album_artist_name": ARTIST if track_uri else None,
        "master_metadata_album_album_name": ALBUM if track_uri else None,
        "spotify_track_uri": track_uri,
        "spotify_episode_uri": None,
        "audiobook_uri": None,
        "audiobook_chapter_uri": None,
        **more,
    }


def build_zone(monkeypatch, capsys, plays: dict[str, int], in_api=(IN_API,), records=()) -> None:
    """A real zone's settings over invented files, loaded into its warehouse.

    `plays` maps a track ID to how many times the export plays it. `in_api` are the track
    IDs the API's plays carried. `records` are more export records, as they are.
    """
    items = [
        {
            "played_at": f"2031-02-01T08:{number:02d}:00.000Z",
            "track": {"id": track_id, "name": NAME},
            "context": None,
        }
        for number, track_id in enumerate(in_api)
    ]
    fake_api.write_json(raw_path(REAL_RAW_ROOT, FETCHED), {"items": items})
    made = [
        record(uri(track_id), minute)
        for minute, track_id in enumerate(
            track_id for track_id, count in plays.items() for _ in range(count)
        )
    ]
    made += list(records)
    path = export_path(REAL_RAW_ROOT, DELIVERED, "Streaming_History_Audio_2020.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(made, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("RAW_ROOT", str(REAL_RAW_ROOT))
    monkeypatch.setenv("WAREHOUSE", str(REAL_WAREHOUSE))
    make_load.main()
    capsys.readouterr()


@pytest.fixture
def zone(folder, monkeypatch, capsys):
    """Three tracks only the export has, A played most and C least, and one the API has too."""
    build_zone(monkeypatch, capsys, {A: 3, B: 2, C: 1, IN_API: 4})
    return folder


def run(capsys) -> tuple[int, str, str]:
    """Run the lookups as `make enrich` does. Returns the exit code, stdout and stderr."""
    try:
        enrich.main()
        code = 0
    except SystemExit as stop:
        code = stop.code
    out, err = capsys.readouterr()
    return code, out, err


def confirmed(monkeypatch, capsys) -> tuple[int, str, str]:
    """`make enrich CONFIRM=1`."""
    monkeypatch.setenv("CONFIRM", "1")
    return run(capsys)


def answers_here(root: Path = REAL_RAW_ROOT) -> dict[str, bool]:
    """Every answer in a raw zone: the ID its file is named for, and whether it was found."""
    return {answer.track_id: answer.found for answer in load_tracks.find(root)}


def files_under(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def stopped(code: int, err: str) -> str:
    """The one line a stopped run prints on stderr. Fails the test if it printed more."""
    assert code == 1
    assert err.count("\n") == 1, err
    assert err.startswith("Enrich stopped: ") or err.startswith("Enrich failed: ")
    assert "Traceback" not in err
    return err.rstrip("\n").split(": ", 1)[1]


def nothing_about_tracks_or_credentials(*texts: str) -> None:
    for text in texts:
        for secret in (*NEVER_PRINTED, A, B, C, D, IN_API):
            assert secret not in text, secret


# AC1: dry by default.


def test_with_no_flag_it_looks_nothing_up_and_prints_the_count_and_an_estimate(
    zone, spotify, waits, capsys
):
    before = files_under(Path("data"))

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "Tracks only the export has: 3",
        "Already answered: 0 (0 found, 0 not found)",
        "Still to look up: 3",
        "Estimated time: at least 1 min, at one request every 2 seconds.",
        DRY,
    ]
    # No request of any kind, not even for a token, no wait, and nothing written.
    assert (spotify.gets, spotify.posts, waits) == ([], [], [])
    assert files_under(Path("data")) == before


def test_a_dry_run_needs_no_credentials(zone, spotify, capsys):
    # None of the three is set: `folder` took them out.
    assert "SPOTIFY_REFRESH_TOKEN" not in os.environ

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[-1] == DRY


@pytest.mark.parametrize(
    ("tracks", "said"),
    [
        (1, "at least 1 min"),
        (30, "at least 1 min"),
        (31, "at least 2 min"),
        (1800, "at least 1 h 0 min"),
        (4000, "at least 2 h 14 min"),
    ],
)
def test_the_estimate_is_the_pauses_alone_rounded_up_to_a_minute(tracks, said):
    assert enrich.PAUSE_SECONDS == 2
    assert enrich.estimate(tracks) == (
        f"Estimated time: {said}, at one request every 2 seconds."
    )


def test_confirm_1_does_the_lookups(zone, spotify, credentials, monkeypatch, capsys):
    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert spotify.asked == [A, B, C]
    assert answers_here() == {A: True, B: True, C: True}
    assert out.splitlines() == [
        "Tracks only the export has: 3",
        "Already answered: 0 (0 found, 0 not found)",
        "Still to look up: 3",
        "Estimated time: at least 1 min, at one request every 2 seconds.",
        "Looked up 3 of 3: 3 found, 0 not found.",
    ]


def test_each_lookup_is_one_get_track_request_with_the_syncs_token(
    zone, spotify, credentials, monkeypatch, capsys
):
    assert confirmed(monkeypatch, capsys)[0] == 0

    # One token, by the sync's own path: the refresh token swapped at the token endpoint.
    ((token_url, sent),) = spotify.posts
    assert token_url == "https://accounts.spotify.com/api/token"
    assert sent["data"] == {
        "grant_type": "refresh_token",
        "refresh_token": SECRETS["refresh_token"],
    }
    assert sent["auth"] == (SECRETS["client_id"], SECRETS["client_secret"])
    # One request a track, to Get Track, with that token and a timeout, and nothing else.
    assert [url for url, _ in spotify.gets] == [TRACK_URL + track_id for track_id in (A, B, C)]
    for _, kwargs in spotify.gets:
        assert kwargs["headers"] == {"Authorization": f"Bearer {SECRETS['access_token']}"}
        assert 0 < kwargs["timeout"] <= 60
        assert set(kwargs) == {"headers", "timeout"}


@pytest.mark.parametrize("value", ["yes", "true", "0", "2"])
def test_confirm_must_be_1_or_empty(zone, spotify, credentials, monkeypatch, capsys, value):
    monkeypatch.setenv("CONFIRM", value)

    code, out, err = run(capsys)

    assert stopped(code, err) == "CONFIRM must be 1 or left empty."
    assert (out, spotify.gets, spotify.posts) == ("", [], [])


@pytest.mark.parametrize("confirm", ["", "1"])
def test_with_nothing_to_look_up_it_says_so_and_exits_0(
    folder, spotify, credentials, monkeypatch, capsys, confirm
):
    # Every track the export plays is one the API's plays carried.
    build_zone(monkeypatch, capsys, {IN_API: 2})
    monkeypatch.setenv("CONFIRM", confirm)

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "Tracks only the export has: 0",
        "Already answered: 0 (0 found, 0 not found)",
        "Still to look up: 0",
        NOTHING,
    ]
    assert (spotify.gets, spotify.posts) == ([], [])


# AC2: exactly the tracks only the export has, that have no answer yet.


def test_a_track_the_apis_plays_carried_is_never_asked_for(
    zone, spotify, credentials, monkeypatch, capsys
):
    assert confirmed(monkeypatch, capsys)[0] == 0

    assert IN_API not in spotify.asked
    assert IN_API not in answers_here()


def test_a_track_is_asked_for_once_however_often_it_was_played_and_most_played_first(
    folder, spotify, credentials, monkeypatch, capsys
):
    # C is played most, then A and B as often as each other, then D.
    build_zone(monkeypatch, capsys, {D: 1, B: 2, A: 2, C: 5})

    assert confirmed(monkeypatch, capsys)[0] == 0

    assert spotify.asked == [C, A, B, D]


def test_a_track_already_answered_found_or_not_is_never_asked_for(
    zone, spotify, credentials, monkeypatch, capsys
):
    for track_id, was_found in ((A, True), (B, False)):
        path = track_path(REAL_RAW_ROOT, track_id, was_found)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(as_delivered(a_track(track_id) if was_found else NOT_FOUND_BODY))
    before = files_under(REAL_RAW_ROOT / TRACK_DIR)

    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert spotify.asked == [C]
    assert out.splitlines() == [
        "Tracks only the export has: 3",
        "Already answered: 2 (1 found, 1 not found)",
        "Still to look up: 1",
        "Estimated time: at least 1 min, at one request every 2 seconds.",
        "Looked up 1 of 1: 1 found, 0 not found.",
    ]
    # The two answers already there are as they were.
    after = files_under(REAL_RAW_ROOT / TRACK_DIR)
    assert {name: after[name] for name in before} == before


def test_running_it_twice_asks_for_nothing_the_second_time(
    zone, spotify, credentials, monkeypatch, capsys
):
    spotify.answers[B] = not_found()
    assert confirmed(monkeypatch, capsys)[0] == 0
    assert spotify.asked == [A, B, C]
    saved = files_under(REAL_RAW_ROOT / TRACK_DIR)

    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert spotify.asked == [A, B, C]  # nothing more
    assert len(spotify.posts) == 1  # and no second token
    assert out.splitlines() == [
        "Tracks only the export has: 3",
        "Already answered: 3 (2 found, 1 not found)",
        "Still to look up: 0",
        NOTHING,
    ]
    assert files_under(REAL_RAW_ROOT / TRACK_DIR) == saved


def test_a_run_that_stopped_part_way_picks_up_where_it_left_off(
    zone, spotify, credentials, monkeypatch, capsys
):
    spotify.answers[B] = [FakeResponse(500, {"error": BODY_TEXT}), found(B)]
    code, out, err = confirmed(monkeypatch, capsys)
    assert code == 1
    assert spotify.asked == [A, B]
    assert answers_here() == {A: True}
    first = files_under(REAL_RAW_ROOT / TRACK_DIR)
    assert out.splitlines()[-1] == "Looked up 1 of 3: 1 found, 0 not found."

    # The second run: A is saved and is not asked for again. B, which failed, and C are.
    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert spotify.asked == [A, B, B, C]
    assert answers_here() == {A: True, B: True, C: True}
    assert out.splitlines()[1:3] == [
        "Already answered: 1 (1 found, 0 not found)",
        "Still to look up: 2",
    ]
    after = files_under(REAL_RAW_ROOT / TRACK_DIR)
    assert {name: after[name] for name in first} == first


def test_a_podcast_episode_or_an_audiobook_chapter_is_never_asked_for(
    folder, spotify, credentials, monkeypatch, capsys
):
    episode = record(None, 50, spotify_episode_uri="spotify:episode:InventedEpisode0000001")
    chapter = record(
        None,
        51,
        audiobook_uri="spotify:show:InventedAudiobook00001",
        audiobook_chapter_uri="spotify:episode:InventedChapter0000001",
    )
    build_zone(monkeypatch, capsys, {A: 1}, records=[episode, chapter])

    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert spotify.asked == [A]
    assert out.splitlines()[0] == "Tracks only the export has: 1"
    assert not any("passed over" in line for line in out.splitlines())


@pytest.mark.parametrize(
    "odd_uri",
    [
        "spotify:track:TooShort",
        "spotify:track:InventedTrack000000001X",  # 23 characters
        "spotify:track:Invented/../Track00001",
        "spotify:local:Invented:Local:File:200",
        "spotify:episode:InventedEpisode0000001",
        " spotify:track:InventedTrack000000007",
    ],
)
def test_a_track_uri_that_is_not_a_tracks_id_is_passed_over_and_counted(
    folder, spotify, credentials, monkeypatch, capsys, odd_uri
):
    # The ID goes into a URL and a file's name, so only Spotify's own shape is taken.
    build_zone(monkeypatch, capsys, {A: 1}, records=[record(odd_uri, 40), record(odd_uri, 41)])

    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert spotify.asked == [A]
    assert out.splitlines()[:4] == [
        "Tracks only the export has: 1",
        "Track URIs that are not a track's ID, passed over: 1",
        "Already answered: 0 (0 found, 0 not found)",
        "Still to look up: 1",
    ]
    assert [path.name for path in (REAL_RAW_ROOT / TRACK_DIR).rglob("*.json")] == [f"{A}.json"]


# AC3: each answer as delivered, one file per track, in the local raw zone only.


def test_each_answer_lands_as_delivered_in_a_file_named_for_the_id_asked_for(
    zone, spotify, credentials, monkeypatch, capsys
):
    # Bytes a re-encode would change: odd spacing, an escape, a trailing newline.
    body = b'{ "id":"' + A.encode() + b'",\n\t"name" : "Inv\\u00e9nted",  "n": 1.50 }\n\n'
    spotify.answers[A] = FakeResponse(200, body)
    before = set(files_under(Path("data")))

    assert confirmed(monkeypatch, capsys)[0] == 0

    assert track_path(REAL_RAW_ROOT, A, found=True).read_bytes() == body
    assert track_path(REAL_RAW_ROOT, B, found=True).read_bytes() == as_delivered(a_track(B))
    # Three new files, each at the place the layout gives, and nothing else anywhere.
    new = set(files_under(Path("data"))) - before
    assert new == {
        track_path(REAL_RAW_ROOT, track_id, found=True).relative_to("data").as_posix()
        for track_id in (A, B, C)
    }


def test_an_answer_with_another_id_than_the_one_asked_for_is_saved_under_the_id_asked_for(
    zone, spotify, credentials, monkeypatch, capsys
):
    # A relinked track: asked for A, and Spotify answers with D.
    spotify.answers[A] = found(D)

    assert confirmed(monkeypatch, capsys)[0] == 0

    assert answers_here() == {A: True, B: True, C: True}
    saved = json.loads(track_path(REAL_RAW_ROOT, A, found=True).read_bytes())
    assert saved["id"] == D
    assert D not in spotify.asked
    assert not track_path(REAL_RAW_ROOT, D, found=True).exists()
    # And it is not asked for again: the name is what says A is answered.
    assert confirmed(monkeypatch, capsys)[0] == 0
    assert spotify.asked == [A, B, C]


def test_a_save_that_fails_part_way_leaves_no_answer_and_the_track_is_asked_again(
    zone, spotify, credentials, monkeypatch, capsys
):
    real_write = Path.write_bytes

    def half_then_fail(self, data):
        if self.name.startswith(B):
            real_write(self, data[: len(data) // 2])
            raise OSError(f"disk full writing {self}")
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", half_then_fail)

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == f"Could not save an answer (OSError). {RESUME}"
    # A is saved whole. B has no file a load or a later run would read, and no half file
    # is left behind under any name.
    assert answers_here() == {A: True}
    left = [path.name for path in (REAL_RAW_ROOT / TRACK_DIR).rglob("*") if path.is_file()]
    assert left == [f"{A}.json"]
    assert out.splitlines()[-1] == "Looked up 1 of 3: 1 found, 0 not found."

    monkeypatch.setattr(Path, "write_bytes", real_write)
    assert confirmed(monkeypatch, capsys)[0] == 0
    assert spotify.asked == [A, B, B, C]


def test_an_answer_is_written_under_another_name_first_and_never_as_a_half_json(
    zone, spotify, credentials, monkeypatch, capsys
):
    seen = []
    real_write = Path.write_bytes

    def watch(self, data):
        # Sorted: a folder hands back its files in no fixed order, and CI's Linux runner
        # gave these two the other way round from my Mac.
        seen.append((self.name, sorted(path.name for path in self.parent.glob("*.json"))))
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", watch)

    assert confirmed(monkeypatch, capsys)[0] == 0

    # Each write went to a name that is not .json, so `find` never reads it part-written.
    assert len(seen) == 3
    for name, _ in seen:
        assert name.endswith(".partial") and not name.endswith(".json")
    assert [existing for _, existing in seen] == [[], [f"{A}.json"], [f"{A}.json", f"{B}.json"]]
    assert load_tracks.track_named(seen[0][0]) is None


def test_an_answer_is_flushed_to_disk_before_it_gets_its_name(
    zone, spotify, credentials, monkeypatch, capsys
):
    # A power cut after the name is given must not leave an empty .json: it would count
    # as answered, and stop every load.
    events = []
    real_fsync, real_link = os.fsync, os.link

    def fsync(fd):
        about = os.fstat(fd)
        here = sorted(path.name for path in (REAL_RAW_ROOT / TRACK_DIR).rglob("*.json"))
        events.append(("fsync", about.st_ino, about.st_size, here))
        return real_fsync(fd)

    def link(source, target):
        assert Path(source).name.endswith(".partial")
        events.append(("link", os.stat(source).st_ino, Path(target).name))
        return real_link(source, target)

    monkeypatch.setattr(enrich.os, "fsync", fsync)
    monkeypatch.setattr(enrich.os, "link", link)

    assert confirmed(monkeypatch, capsys)[0] == 0

    assert [event[0] for event in events] == ["fsync", "link"] * 3
    for (_, flushed, size, here), (_, linked, name) in zip(events[::2], events[1::2], strict=True):
        # The file flushed is the one that then gets the name, whole, before it has it.
        assert flushed == linked
        assert size == len(as_delivered(a_track(name.removesuffix(".json"))))
        assert name not in here


def test_a_flush_that_fails_is_a_failed_save_and_leaves_no_answer(
    zone, spotify, credentials, monkeypatch, capsys
):
    real_fsync = os.fsync
    calls = []

    def fsync(fd):
        calls.append(fd)
        if len(calls) == 2:
            raise OSError(f"I/O error flushing {B}")
        return real_fsync(fd)

    monkeypatch.setattr(enrich.os, "fsync", fsync)

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == f"Could not save an answer (OSError). {RESUME}"
    assert answers_here() == {A: True}
    left = [path.name for path in (REAL_RAW_ROOT / TRACK_DIR).rglob("*") if path.is_file()]
    assert left == [f"{A}.json"]
    assert spotify.asked == [A, B]
    nothing_about_tracks_or_credentials(out, err)


def test_an_answer_already_there_is_never_overwritten(
    zone, spotify, credentials, monkeypatch, capsys
):
    # Another run saved B between this run's list and its request for B.
    other = as_delivered({"id": B, "saved_by": "another run"})

    def answer_after_the_other_run_saved():
        path = track_path(REAL_RAW_ROOT, B, found=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(other)
        return found(B)

    real_get = requests.get

    def get(url, **kwargs):
        if url.endswith(B):
            real_get(url, **kwargs)
            return answer_after_the_other_run_saved()
        return real_get(url, **kwargs)

    monkeypatch.setattr(requests, "get", get)

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == f"An answer is already saved for a track. {RESUME}"
    assert track_path(REAL_RAW_ROOT, B, found=True).read_bytes() == other


def test_the_lookups_make_no_aws_client_and_name_nothing_of_aws(
    zone, spotify, credentials, monkeypatch, capsys, no_real_aws
):
    # Even with the bucket's settings there, as .env has them: the answers are local.
    monkeypatch.setenv("RAW_BUCKET", "test-raw-zone")
    monkeypatch.setenv("AWS_REGION", "ap-southeast-2")
    monkeypatch.setenv("AWS_PROFILE", "test-read-profile")
    monkeypatch.setenv("SYNC_TARGET", "s3")

    assert confirmed(monkeypatch, capsys)[0] == 0

    assert no_real_aws == []
    assert answers_here() == {A: True, B: True, C: True}
    # The code itself: no AWS library is imported, and no name of the bucket's is read.
    source = (ROOT / "ingestion" / "lookups" / "enrich_tracks.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        if isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert not imported & {"boto3", "botocore", "awscrt", "s3transfer"}
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    strings = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    for aws in ("s3_client", "s3_for", "upload", "uploader", "top_up", "copy_down", "S3_ROOT"):
        assert aws not in names | attributes, aws
    for setting in ("RAW_BUCKET", "AWS_REGION", "AWS_PROFILE", "SYNC_TARGET", "UPLOAD_PROFILE"):
        assert setting not in strings, setting


# AC4: 429s, a 404, and every other error.


def test_a_429_with_no_reason_waits_as_retry_after_says_and_asks_again(
    zone, spotify, credentials, monkeypatch, capsys, waits
):
    spotify.answers[A] = [rate_limited("7"), found(A)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert spotify.asked == [A, A, B, C]
    # Seven seconds for the 429, then the usual pause before each of the next two tracks.
    assert waits == [7, 2, 2]
    assert answers_here() == {A: True, B: True, C: True}


@pytest.mark.parametrize(
    "header",
    [None, "", "soon", "Wed, 21 Oct 2026 07:28:00 GMT", "-5", "1.5", "٣"],
)
def test_a_missing_or_unreadable_retry_after_falls_back_to_a_fixed_wait(
    zone, spotify, credentials, monkeypatch, capsys, waits, header
):
    spotify.answers[A] = [rate_limited(header), found(A)]

    assert confirmed(monkeypatch, capsys)[0] == 0

    assert enrich.DEFAULT_WAIT == 30
    assert waits == [30, 2, 2]
    assert spotify.asked == [A, A, B, C]


@pytest.mark.parametrize("header", ["0", "1", "2"])
def test_the_wait_after_a_429_is_never_shorter_than_the_pause(
    zone, spotify, credentials, monkeypatch, capsys, waits, header
):
    spotify.answers[A] = [rate_limited(header), rate_limited(header), found(A)]

    assert confirmed(monkeypatch, capsys)[0] == 0

    # Two requests are never back to back, whatever Spotify says.
    assert waits == [2, 2, 2, 2]
    assert min(waits) >= enrich.PAUSE_SECONDS
    assert spotify.asked == [A, A, A, B, C]


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"<html><body>Too Many Requests</body></html>",
        b'"reason"',
        b"[1, 2]",
        b'{"error": {"status": 429, "reason": null}}',
        # Nested too deeply for Python to read: no reason can be seen in it.
        b"[" * 100_000 + b"]" * 100_000,
    ],
)
def test_a_429_whose_body_holds_no_reason_it_can_read_is_a_rate_limit(
    zone, spotify, credentials, monkeypatch, capsys, waits, body
):
    spotify.answers[A] = [FakeResponse(429, body, {"Retry-After": "7"}), found(A)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert waits == [7, 2, 2]
    assert spotify.asked == [A, A, B, C]
    assert answers_here() == {A: True, B: True, C: True}


def test_after_the_limit_of_429s_in_a_row_it_stops_and_what_it_saved_stays(
    zone, spotify, credentials, monkeypatch, capsys, waits
):
    spotify.answers[B] = [rate_limited("5"), rate_limited("6"), rate_limited("7"), found(B)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert enrich.MAX_429S == 3
    assert stopped(code, err) == (
        f"Spotify answered HTTP 429 3 times in a row. {enrich.LATER}"
    )
    # The pause after A, a wait after the first and second 429, and none after the third.
    assert waits == [2, 5, 6]
    assert spotify.asked == [A, B, B, B]
    assert answers_here() == {A: True}
    assert out.splitlines()[-1] == "Looked up 1 of 3: 1 found, 0 not found."


def test_the_429s_are_counted_in_a_row_so_an_answer_between_them_starts_the_count_again(
    zone, spotify, credentials, monkeypatch, capsys, waits
):
    # Two 429s, an answer, two more, an answer, two more, an answer: six in all, never three
    # in a row.
    for track_id in (A, B, C):
        spotify.answers[track_id] = [rate_limited("4"), rate_limited("4"), found(track_id)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert spotify.asked == [A, A, A, B, B, B, C, C, C]
    assert waits == [4, 4, 2, 4, 4, 2, 4, 4]
    assert answers_here() == {A: True, B: True, C: True}


@pytest.mark.parametrize("nested", [False, True])
def test_a_429_that_says_quota_exceeded_stops_the_run_at_once_with_no_retry(
    zone, spotify, credentials, monkeypatch, capsys, waits, nested
):
    spotify.answers[B] = [quota_exceeded(nested), found(B)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == (
        "Spotify says the developer account's quota is used up (HTTP 429, QUOTA_EXCEEDED). "
        "Nothing was asked again. Spotify said to wait 86400 seconds (about 24 h). "
        f"{enrich.LATER}"
    )
    # Asked once and not again, and no wait for it: only the pause after A.
    assert spotify.asked == [A, B]
    assert waits == [2]
    assert answers_here() == {A: True}
    assert out.splitlines()[-1] == "Looked up 1 of 3: 1 found, 0 not found."


def test_a_429_with_a_reason_it_does_not_know_stops_at_once_too(
    zone, spotify, credentials, monkeypatch, capsys, waits
):
    body = {"error": {"status": 429, "message": BODY_TEXT, "reason": f"NEW_{BODY_TEXT}"}}
    spotify.answers[A] = [FakeResponse(429, body, {"Retry-After": "1"}), found(A)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == (
        "Spotify answered HTTP 429 with a reason that is not a rate limit. "
        f"Nothing was asked again. Spotify said to wait 1 second. {enrich.LATER}"
    )
    assert (spotify.asked, waits) == ([A], [])
    assert answers_here() == {}


@pytest.mark.parametrize("header", [None, "", "soon", "Wed, 21 Oct 2026 07:28:00 GMT", "-5"])
@pytest.mark.parametrize("kind", ["quota", "another reason"])
def test_a_stop_on_a_429_with_no_readable_retry_after_gives_no_wait(
    zone, spotify, credentials, monkeypatch, capsys, waits, header, kind
):
    if kind == "quota":
        spotify.answers[A] = [quota_exceeded(retry_after=header)]
        said = (
            "Spotify says the developer account's quota is used up "
            "(HTTP 429, QUOTA_EXCEEDED). Nothing was asked again."
        )
    else:
        body = {"error": {"status": 429, "reason": "SOMETHING_NEW"}}
        spotify.answers[A] = [FakeResponse(429, body, {"Retry-After": header} if header else {})]
        said = (
            "Spotify answered HTTP 429 with a reason that is not a rate limit. "
            "Nothing was asked again."
        )

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == f"{said} {enrich.LATER}"
    assert (spotify.asked, waits) == ([A], [])


@pytest.mark.parametrize(
    ("asked", "said"),
    [
        ("0", "0 seconds"),
        ("39600", "39600 seconds (about 11 h)"),
        ("999999", "999999 seconds (about 12 days)"),
        ("1000000", "more than 11 days"),
        ("99999999999999999999", "more than 11 days"),
    ],
)
def test_a_quota_stop_says_the_wait_spotify_asked_for(
    zone, spotify, credentials, monkeypatch, capsys, waits, asked, said
):
    spotify.answers[A] = [quota_exceeded(retry_after=asked)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == (
        "Spotify says the developer account's quota is used up (HTTP 429, QUOTA_EXCEEDED). "
        f"Nothing was asked again. Spotify said to wait {said}. {enrich.LATER}"
    )
    assert (spotify.asked, waits) == ([A], [])


@pytest.mark.parametrize(
    ("seconds", "words"),
    [
        (0, "0 seconds"),
        (1, "1 second"),
        (2, "2 seconds"),
        (119, "119 seconds"),
        (120, "120 seconds (about 2 min)"),
        (301, "301 seconds (about 5 min)"),
        (3599, "3599 seconds (about 60 min)"),
        (3600, "3600 seconds (about 1 h)"),
        (39600, "39600 seconds (about 11 h)"),
        (86400, "86400 seconds (about 24 h)"),
        (172799, "172799 seconds (about 48 h)"),
        (172800, "172800 seconds (about 2 days)"),
        (999999, "999999 seconds (about 12 days)"),
        (1000000, "more than 11 days"),
        (10**30, "more than 11 days"),
    ],
)
def test_a_wait_in_words_is_its_seconds_and_a_rounded_length(seconds, words):
    assert enrich.wait_in_words(seconds) == words


@pytest.mark.parametrize(
    ("asked", "said"),
    [
        ("301", "301 seconds (about 5 min)"),
        ("3600", "3600 seconds (about 1 h)"),
        ("86400", "86400 seconds (about 24 h)"),
        ("99999999999999999999", "more than 11 days"),
    ],
)
def test_a_429_asking_for_a_longer_wait_than_the_cap_stops_at_once(
    zone, spotify, credentials, monkeypatch, capsys, waits, asked, said
):
    spotify.answers[A] = [rate_limited(asked), found(A)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert enrich.MAX_RETRY_AFTER == 300
    assert stopped(code, err) == (
        f"Spotify said to wait {said}: longer than the 300 seconds this run waits for "
        f"(HTTP 429). {enrich.LATER}"
    )
    assert (spotify.asked, waits) == ([A], [])


def test_a_retry_after_of_exactly_the_cap_is_still_waited_for(
    zone, spotify, credentials, monkeypatch, capsys, waits
):
    spotify.answers[A] = [rate_limited("300"), found(A)]

    assert confirmed(monkeypatch, capsys)[0] == 0

    assert waits == [300, 2, 2]


def test_a_404_is_saved_as_an_answer_and_not_asked_for_again(
    zone, spotify, credentials, monkeypatch, capsys
):
    spotify.answers[B] = not_found()

    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert answers_here() == {A: True, B: False, C: True}
    # The error body as delivered, in the folder for tracks Spotify doesn't have.
    saved = track_path(REAL_RAW_ROOT, B, found=False)
    assert saved.read_bytes() == as_delivered(NOT_FOUND_BODY)
    assert not track_path(REAL_RAW_ROOT, B, found=True).exists()
    assert out.splitlines()[-1] == "Looked up 3 of 3: 2 found, 1 not found."

    code, out, _ = confirmed(monkeypatch, capsys)
    assert code == 0
    assert spotify.asked == [A, B, C]
    assert out.splitlines()[1:] == [
        "Already answered: 3 (2 found, 1 not found)",
        "Still to look up: 0",
        NOTHING,
    ]


def test_a_401_gets_a_new_token_once_and_the_same_track_is_asked_again(
    zone, spotify, credentials, monkeypatch, capsys, waits
):
    # A laptop that slept past the hour: the token ran out while the clock stood still.
    spotify.token = [
        FakeResponse(200, {"access_token": SECRETS["access_token"]}),
        FakeResponse(200, {"access_token": SECRETS["second_token"]}),
    ]
    refused = FakeResponse(401, {"error": {"status": 401, "message": BODY_TEXT}})
    spotify.answers[B] = [refused, found(B)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert spotify.asked == [A, B, B, C]
    assert spotify.tokens == [SECRETS["access_token"]] * 2 + [SECRETS["second_token"]] * 2
    assert len(spotify.posts) == 2
    # The usual pause before B, before B again, and before C.
    assert waits == [2, 2, 2]
    assert answers_here() == {A: True, B: True, C: True}
    assert out.splitlines()[-1] == "Looked up 3 of 3: 3 found, 0 not found."


def test_a_second_401_for_the_same_track_stops_the_run_with_the_status_only(
    zone, spotify, credentials, monkeypatch, capsys, waits
):
    refused = {"error": {"status": 401, "message": BODY_TEXT}}
    spotify.token = [
        FakeResponse(200, {"access_token": SECRETS["access_token"]}),
        FakeResponse(200, {"access_token": SECRETS["second_token"]}),
        FakeResponse(200, {"access_token": "fake-third-access-token"}),
    ]
    spotify.answers[B] = [FakeResponse(401, refused), FakeResponse(401, refused), found(B)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == f"A track request failed: HTTP 401. {RESUME}"
    assert spotify.asked == [A, B, B]
    # One new token, and no third.
    assert len(spotify.posts) == 2
    assert waits == [2, 2]
    assert answers_here() == {A: True}
    nothing_about_tracks_or_credentials(out, err)
    assert "fake-third-access-token" not in out + err


def test_each_track_that_meets_a_401_gets_one_new_token(
    zone, spotify, credentials, monkeypatch, capsys
):
    refused = {"error": {"status": 401}}
    spotify.token = [
        FakeResponse(200, {"access_token": name})
        for name in (SECRETS["access_token"], SECRETS["second_token"], "fake-third-access-token")
    ]
    spotify.answers[A] = [FakeResponse(401, refused), found(A)]
    spotify.answers[C] = [FakeResponse(401, refused), found(C)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert spotify.asked == [A, A, B, C, C]
    assert len(spotify.posts) == 3
    assert spotify.tokens[-1] == "fake-third-access-token"


def test_a_new_token_that_cannot_be_had_after_a_401_stops_the_run(
    zone, spotify, credentials, monkeypatch, capsys
):
    spotify.token = [
        FakeResponse(200, {"access_token": SECRETS["access_token"]}),
        FakeResponse(400, {"error": "invalid_grant", "error_description": BODY_TEXT}),
    ]
    spotify.answers[B] = [FakeResponse(401, {"error": {"status": 401}}), found(B)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == (
        "Spotify refused the refresh token (invalid_grant). Run `make auth`."
    )
    assert spotify.asked == [A, B]
    assert answers_here() == {A: True}


@pytest.mark.parametrize("status", [400, 403, 500, 502, 503])
def test_any_other_status_stops_the_run_with_the_status_only(
    zone, spotify, credentials, monkeypatch, capsys, waits, status
):
    refused = FakeResponse(status, {"error": {"status": status, "message": BODY_TEXT}})
    spotify.answers[B] = [refused, found(B)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == f"A track request failed: HTTP {status}. {RESUME}"
    # No retry of it, and nothing saved for it.
    assert spotify.asked == [A, B]
    assert waits == [2]
    assert answers_here() == {A: True}
    nothing_about_tracks_or_credentials(out, err)


@pytest.mark.parametrize(
    "problem",
    [
        requests.ConnectionError(f"{TRACK_URL}{B} {BODY_TEXT} Bearer {SECRETS['access_token']}"),
        requests.Timeout(f"{TRACK_URL}{B}"),
        requests.exceptions.ChunkedEncodingError(BODY_TEXT),
        requests.exceptions.InvalidHeader(f"Bearer {SECRETS['access_token']}"),
    ],
)
def test_a_network_failure_stops_the_run_with_the_kind_of_error_only(
    zone, spotify, credentials, monkeypatch, capsys, problem
):
    spotify.answers[B] = [problem]

    code, out, err = confirmed(monkeypatch, capsys)

    kind = type(problem).__name__
    assert stopped(code, err) == f"A track request got no answer ({kind}). {RESUME}"
    assert spotify.asked == [A, B]
    assert answers_here() == {A: True}
    nothing_about_tracks_or_credentials(out, err)


@pytest.mark.parametrize(
    ("status", "body", "said"),
    [
        (200, b"<html>not json</html>", NOT_AN_OBJECT),
        (200, b'[{"id": "in a list"}]', NOT_AN_OBJECT),
        (200, b'{"id": NaN}', NOT_AN_OBJECT),
        (200, b'{"id": "\xff"}', NOT_AN_OBJECT),
        (200, b"", NOT_AN_OBJECT),
        (404, b"<html>gateway</html>", NOT_AN_OBJECT),
        (404, b"", NOT_AN_OBJECT),
        # What Python's JSON reader takes and the load's doesn't: a byte order mark, two
        # bytes a letter, and half a pair of surrogates. Saved, each would stop every load.
        (200, b'\xef\xbb\xbf{"id": "after a byte order mark"}', NOT_AN_OBJECT),
        (200, '{"id": "two bytes a letter"}'.encode("utf-16"), NOT_AN_OBJECT),
        (200, '{"id": "two bytes a letter"}'.encode("utf-16-le"), NOT_AN_OBJECT),
        (200, '{"id": "four bytes a letter"}'.encode("utf-32"), NOT_AN_OBJECT),
        (200, b'{"id": "half a pair \\ud83c"}', NOT_AN_OBJECT),
        (200, b'{"id": "the other half \\udfb5"}', NOT_AN_OBJECT),
        (200, b'{"id": {"deep": ["\\ud800 in a list"]}}', NOT_AN_OBJECT),
        (200, b'{"\\udc00 in a key": 1}', NOT_AN_OBJECT),
        (404, b'\xef\xbb\xbf{"error": {"status": 404}}', NOT_AN_OBJECT),
        # Nested too deeply for Python to read, and under the size cap.
        (200, b'{"a":' + b"[" * 100_000 + b"]" * 100_000 + b"}", NOT_AN_OBJECT),
        (
            200,
            b'{"id": "' + b"x" * (256 * 1024) + b'"}',
            "A track answer is over 256 KB. Not saving it.",
        ),
        # One byte over the cap.
        (
            200,
            b'{"id": "' + b"x" * (256 * 1024 + 1 - 10) + b'"}',
            "A track answer is over 256 KB. Not saving it.",
        ),
    ],
)
def test_an_answer_the_load_could_not_read_is_never_saved(
    zone, spotify, credentials, monkeypatch, capsys, status, body, said
):
    spotify.answers[B] = [FakeResponse(status, body)]

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == f"{said} {RESUME}"
    assert answers_here() == {A: True}
    assert spotify.asked == [A, B]


def test_an_answer_of_exactly_the_size_cap_is_saved(
    zone, spotify, credentials, monkeypatch, capsys
):
    body = b'{"id": "' + b"x" * (256 * 1024 - 10) + b'"}'
    assert len(body) == enrich.MAX_ANSWER_BYTES == 256 * 1024
    spotify.answers[B] = FakeResponse(200, body)

    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert track_path(REAL_RAW_ROOT, B, found=True).read_bytes() == body


def test_an_awkward_but_legal_answer_is_saved_and_the_load_reads_it(
    zone, spotify, credentials, monkeypatch, capsys
):
    # What the load's JSON reader takes: text that isn't ASCII, an escaped pair of
    # surrogates, an escaped NUL and a key written twice.
    bodies = {
        A: '{"id": "x", "name": "Invénted 五 🎧"}'.encode(),
        B: b'{"id": "x", "name": "a pair \\ud83c\\udfb5"}',
        C: b'{"id": "x", "name": "nul \\u0000", "id": "y"}',
    }
    for track_id, body in bodies.items():
        spotify.answers[track_id] = FakeResponse(200, body)

    assert confirmed(monkeypatch, capsys)[0] == 0
    for track_id, body in bodies.items():
        assert track_path(REAL_RAW_ROOT, track_id, found=True).read_bytes() == body
    make_load.main()
    out, err = capsys.readouterr()

    assert err == ""
    assert out.splitlines()[-1] == "Rows in raw.tracks: 3 (3 found, 0 not found)"
    with duckdb.connect(str(REAL_WAREHOUSE), read_only=True) as con:
        names = con.execute(
            "select answer ->> '$.name' from raw.tracks order by track_id"
        ).fetchall()
    assert names[:2] == [("Invénted 五 🎧",), ("a pair 🎵",)]


def test_every_answer_it_refuses_is_one_the_load_would_stop_on(folder):
    # The two readers are held to each other: whatever `checked` lets through, DuckDB
    # reads as one JSON object, so a saved answer never stops a load. And each of these
    # it turns away is one DuckDB can't read.
    refused = [
        b'\xef\xbb\xbf{"id": "x"}',
        '{"id": "x"}'.encode("utf-16"),
        '{"id": "x"}'.encode("utf-16-le"),
        b'{"id": "\xff"}',
        b'{"id": "\\ud800"}',
        b"[]",
        b"",
    ]
    # Stricter here than the load: DuckDB reads NaN, which is not JSON, and this doesn't.
    stricter = [b'{"id": NaN}', b'{"id": -Infinity}']
    taken = [
        b'{"id": "x"}',
        '{"id": "é 五 🎧"}'.encode(),
        b'{"id": "\\ud83c\\udfb5"}',
        b'{"id": "\\u0000"}',
        b' {\n"id" : 1.50,\t"id": 2 }\n\n',
    ]
    con = duckdb.connect()
    for number, body in enumerate(refused + stricter + taken):
        path = folder / f"{number}.json"
        path.write_bytes(body)
        try:
            (read,) = con.execute(
                "select json_valid(content) and json_type(content) = 'OBJECT' "
                "from read_text(?)",
                [str(path)],
            ).fetchone()
        except duckdb.Error:
            read = False
        try:
            enrich.checked(body)
            accepted = True
        except enrich.Stopped:
            accepted = False
        assert accepted == (body in taken), number
        assert read == (body not in refused), number
        assert read or not accepted, number


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (
            FakeResponse(400, {"error": "invalid_grant", "error_description": BODY_TEXT}),
            "Spotify refused the refresh token (invalid_grant). Run `make auth`.",
        ),
        (
            FakeResponse(400, {"error": "invalid_client", "error_description": BODY_TEXT}),
            "Token refresh failed: HTTP 400 (invalid_client)",
        ),
        (FakeResponse(200, {"token_type": "Bearer"}), "Token refresh returned no access token."),
    ],
)
def test_a_token_that_cannot_be_had_stops_the_run_before_any_track_is_asked_for(
    zone, spotify, credentials, monkeypatch, capsys, answer, said
):
    spotify.token = answer

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == said
    assert spotify.gets == []
    assert answers_here() == {}
    for secret in SECRETS.values():
        assert secret not in out + err


@pytest.mark.parametrize(
    "missing", ["SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REFRESH_TOKEN"]
)
def test_a_missing_credential_stops_a_confirmed_run_before_any_request(
    zone, spotify, credentials, monkeypatch, capsys, missing
):
    monkeypatch.setenv(missing, "  ")

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == (
        f"{missing} is not set. Fill it in .env and run this with `make enrich CONFIRM=1`."
    )
    assert (spotify.gets, spotify.posts) == ([], [])
    for secret in SECRETS.values():
        assert secret not in out + err


# AC5: a fixed pause between requests, and a token that is renewed on a long run.


def test_it_pauses_between_requests_and_not_before_the_first_or_after_the_last(
    folder, spotify, credentials, monkeypatch, capsys, waits
):
    tracks = [invented(number) for number in range(1, 8)]
    build_zone(monkeypatch, capsys, dict.fromkeys(tracks, 1))

    assert confirmed(monkeypatch, capsys)[0] == 0

    assert spotify.asked == tracks
    assert waits == [enrich.PAUSE_SECONDS] * 6
    assert enrich.PAUSE_SECONDS == 2


def test_it_pauses_after_a_404_as_after_a_found_answer(
    zone, spotify, credentials, monkeypatch, capsys, waits
):
    spotify.answers[A] = not_found()

    assert confirmed(monkeypatch, capsys)[0] == 0

    assert waits == [2, 2]


def test_the_real_pause_is_time_sleep(monkeypatch):
    # What production does: no sleep of its own that a test's stand-in would miss.
    slept = Waits()
    monkeypatch.setattr(enrich.time, "sleep", slept.sleep)

    enrich.wait(1.5)

    assert slept == [1.5]
    assert enrich.time is __import__("time")


def test_a_token_is_renewed_before_it_runs_out_on_a_long_run(
    folder, spotify, credentials, monkeypatch, capsys
):
    tracks = [invented(number) for number in range(1, 6)]
    build_zone(monkeypatch, capsys, dict.fromkeys(tracks, 1))
    spotify.token = [
        FakeResponse(200, {"access_token": SECRETS["access_token"]}),
        FakeResponse(200, {"access_token": SECRETS["second_token"]}),
    ]
    # A clock that moves on 20 minutes each time a request is sent.
    now = [0.0]
    monkeypatch.setattr(enrich, "monotonic", lambda: now[0])
    real_get = requests.get

    def get(url, **kwargs):
        answer = real_get(url, **kwargs)
        now[0] += 20 * 60
        return answer

    monkeypatch.setattr(requests, "get", get)

    assert confirmed(monkeypatch, capsys)[0] == 0

    # A token is used for 45 minutes: the first three requests are sent at 0, 20 and 40
    # minutes, and the fourth, at 60, gets a new one.
    assert enrich.TOKEN_SECONDS == 45 * 60
    assert spotify.tokens == [SECRETS["access_token"]] * 3 + [SECRETS["second_token"]] * 2
    assert len(spotify.posts) == 2


# AC7: counts only. Nothing about a track, and no credential, is ever printed.


def test_a_whole_run_prints_counts_only(
    folder, spotify, credentials, monkeypatch, capsys
):
    odd = record("spotify:track:InventedOdd", 59)
    build_zone(monkeypatch, capsys, {A: 3, B: 2, C: 1, D: 1, IN_API: 2}, records=[odd])
    spotify.answers[B] = not_found()
    spotify.answers[C] = [rate_limited("3"), found(D)]

    dry = run(capsys)
    done = confirmed(monkeypatch, capsys)
    again = confirmed(monkeypatch, capsys)

    for code, out, err in (dry, done, again):
        assert (code, err) == (0, "")
        nothing_about_tracks_or_credentials(out)
        # Every line is words and counts: no ID-shaped run of letters and digits.
        for line in out.splitlines():
            assert not any(len(word.strip("`.,:()")) >= 20 for word in line.split()), line
    assert done[1].splitlines() == [
        "Tracks only the export has: 4",
        "Track URIs that are not a track's ID, passed over: 1",
        "Already answered: 0 (0 found, 0 not found)",
        "Still to look up: 4",
        "Estimated time: at least 1 min, at one request every 2 seconds.",
        "Looked up 4 of 4: 3 found, 1 not found.",
    ]


def test_progress_is_a_count_every_hundred_lookups(
    folder, spotify, credentials, monkeypatch, capsys
):
    tracks = [invented(number) for number in range(1, 251)]
    build_zone(monkeypatch, capsys, dict.fromkeys(tracks, 1))
    spotify.answers[tracks[4]] = not_found()

    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert enrich.PROGRESS_EVERY == 100
    assert out.splitlines()[4:] == [
        "Looked up 100 of 250 so far.",
        "Looked up 200 of 250 so far.",
        "Looked up 250 of 250: 249 found, 1 not found.",
    ]
    nothing_about_tracks_or_credentials(out)


@pytest.mark.parametrize(
    ("total", "progress"),
    [
        (99, []),
        (100, []),
        (101, ["Looked up 100 of 101 so far."]),
        (200, ["Looked up 100 of 200 so far."]),
    ],
)
def test_a_run_of_a_round_hundred_ends_on_the_done_line_alone(
    folder, spotify, credentials, monkeypatch, capsys, total, progress
):
    tracks = [invented(number) for number in range(1, total + 1)]
    build_zone(monkeypatch, capsys, dict.fromkeys(tracks, 1))

    code, out, err = confirmed(monkeypatch, capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[4:] == [
        *progress,
        f"Looked up {total} of {total}: {total} found, 0 not found.",
    ]


def test_a_bug_prints_the_kind_of_error_only(zone, spotify, credentials, monkeypatch, capsys):
    def broken(*args, **kwargs):
        raise RuntimeError(f"{A} {NAME} {SECRETS['access_token']}")

    monkeypatch.setattr(enrich, "save_answer", broken)

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == "unexpected RuntimeError."
    assert out.splitlines()[-1] == "Looked up 0 of 3: 0 found, 0 not found."
    nothing_about_tracks_or_credentials(out, err)


def test_stopping_it_by_hand_keeps_what_was_saved_and_says_how_to_carry_on(
    zone, spotify, credentials, monkeypatch, capsys
):
    spotify.answers[B] = [KeyboardInterrupt()]

    code, out, err = confirmed(monkeypatch, capsys)

    assert code == 130
    assert err == f"Enrich stopped: stopped by hand. {RESUME}\n"
    assert out.splitlines()[-1] == "Looked up 1 of 3: 1 found, 0 not found."
    assert answers_here() == {A: True}


def test_a_failure_of_duckdbs_prints_the_kind_of_error_only(zone, spotify, monkeypatch, capsys):
    def broken(*args, **kwargs):
        raise duckdb.InvalidInputException(f"near {NAME}")

    monkeypatch.setattr(enrich, "wanted_tracks", broken)

    code, out, err = run(capsys)

    assert stopped(code, err) == "DuckDB stopped with InvalidInputException."
    nothing_about_tracks_or_credentials(out, err)


# The warehouse: the one `make load` built, opened read-only.


def test_the_warehouse_is_opened_read_only_and_is_not_changed(
    zone, spotify, credentials, monkeypatch, capsys
):
    opened = []
    real_connect = duckdb.connect

    def connect(*args, **kwargs):
        opened.append((args, kwargs))
        return real_connect(*args, **kwargs)

    before = hashlib.sha256(REAL_WAREHOUSE.read_bytes()).hexdigest()
    monkeypatch.setattr(duckdb, "connect", connect)

    assert confirmed(monkeypatch, capsys)[0] == 0

    ((args, kwargs),) = opened
    assert args == (str(REAL_WAREHOUSE.resolve()),)
    assert kwargs == {"read_only": True}
    assert hashlib.sha256(REAL_WAREHOUSE.read_bytes()).hexdigest() == before
    assert sorted(path.name for path in Path("data").glob("*")) == ["listening.duckdb", "raw"]


@pytest.mark.parametrize("confirm", ["", "1"])
def test_with_no_warehouse_yet_it_says_to_run_make_load_first(
    folder, spotify, credentials, monkeypatch, capsys, confirm
):
    monkeypatch.setenv("RAW_ROOT", str(REAL_RAW_ROOT))
    monkeypatch.setenv("WAREHOUSE", str(REAL_WAREHOUSE))
    monkeypatch.setenv("CONFIRM", confirm)

    code, out, err = run(capsys)

    assert stopped(code, err) == "No warehouse at WAREHOUSE yet. Run `make load` first."
    assert (out, spotify.gets, spotify.posts) == ("", [], [])
    # And it made none: a read never creates the file.
    assert not REAL_WAREHOUSE.exists()


def test_a_warehouse_from_before_the_export_was_loaded_says_to_run_make_load(
    folder, spotify, monkeypatch, capsys
):
    monkeypatch.setenv("RAW_ROOT", str(REAL_RAW_ROOT))
    monkeypatch.setenv("WAREHOUSE", str(REAL_WAREHOUSE))
    REAL_WAREHOUSE.parent.mkdir(parents=True)
    with duckdb.connect(str(REAL_WAREHOUSE)) as con:
        con.execute("create schema raw")
        con.execute("create table raw.plays_api (track_id varchar)")

    code, out, err = run(capsys)

    assert stopped(code, err) == (
        "The warehouse has no raw.plays_export or no raw.plays_api. Run `make load` first."
    )
    assert out == ""


def test_a_warehouse_open_in_another_program_says_to_close_it(zone, spotify, monkeypatch, capsys):
    def locked(*args, **kwargs):
        raise duckdb.IOException(f"IO Error: Could not set lock on file {REAL_WAREHOUSE.resolve()}")

    monkeypatch.setattr(duckdb, "connect", locked)

    code, out, err = run(capsys)

    assert stopped(code, err) == (
        "The warehouse is open in another program. Close it, then run `make enrich` again."
    )
    assert "listening.duckdb" not in err


@pytest.mark.parametrize(
    ("problem", "said"),
    [
        (duckdb.IOException, "Could not open the warehouse (IOException)."),
        (duckdb.SerializationException, "DuckDB stopped with SerializationException."),
        (duckdb.InternalException, "DuckDB stopped with InternalException."),
    ],
)
def test_a_warehouse_that_cannot_be_opened_says_the_kind_of_error_only(
    zone, spotify, monkeypatch, capsys, problem, said
):
    def refused(*args, **kwargs):
        # DuckDB's own text names the file, and could quote what is in it.
        raise problem(f'Cannot open file "{REAL_WAREHOUSE.resolve()}": denied near {NAME} {A}')

    monkeypatch.setattr(duckdb, "connect", refused)

    code, out, err = run(capsys)

    assert stopped(code, err) == said
    assert "listening.duckdb" not in err and "denied" not in err
    assert "another program" not in err
    assert (out, spotify.gets, spotify.posts) == ("", [], [])
    nothing_about_tracks_or_credentials(out, err)


def test_it_picks_the_warehouse_by_the_loaders_one_rule(zone, spotify, monkeypatch, capsys):
    # The rule itself is asked, not copied: a setting it refuses is refused here too.
    monkeypatch.setenv("WAREHOUSE", "/tmp/elsewhere.duckdb")

    code, out, err = run(capsys)

    assert stopped(code, err).startswith("WAREHOUSE must be inside data/.")
    assert "/tmp/elsewhere" not in err


# The fake zone: a dry run works on it, and nothing is ever looked up for it.


@pytest.fixture
def fake_zone(folder, monkeypatch, capsys):
    """The fake zone as `make fake` then `make load` leave it, with no .env."""
    monkeypatch.setattr(sys, "argv", ["fake"])
    make_fake.main()
    make_load.main()
    capsys.readouterr()
    return folder


def test_on_the_fake_zone_a_dry_run_counts_the_track_make_fake_left_unanswered(
    fake_zone, spotify, capsys
):
    week = fake_api.build_responses(seed=1, days=7)
    export = fake_export.build_export(1, week)
    own = fake_tracks.own_tracks(export, week)
    answers = fake_tracks.build_answers(1, export, week)

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert (len(own), len(answers)) == (6, 5)
    assert out.splitlines() == [
        "Tracks only the export has: 6",
        "Already answered: 5 (4 found, 1 not found)",
        "Still to look up: 1",
        "Estimated time: at least 1 min, at one request every 2 seconds.",
        DRY,
    ]
    assert (spotify.gets, spotify.posts) == ([], [])


@pytest.mark.parametrize("how", ["no RAW_ROOT", "FAKE=1"])
def test_confirm_1_is_refused_on_the_fake_zone_and_nothing_is_asked(
    fake_zone, spotify, credentials, monkeypatch, capsys, how
):
    if how == "FAKE=1":
        monkeypatch.setenv("RAW_ROOT", str(REAL_RAW_ROOT))
        monkeypatch.setenv("WAREHOUSE", str(REAL_WAREHOUSE))
        monkeypatch.setenv("FAKE", "1")
    before = files_under(Path("data"))

    code, out, err = confirmed(monkeypatch, capsys)

    assert stopped(code, err) == (
        "The fake zone's tracks are invented, so Spotify has none of them: `make fake` "
        "writes their answers. Nothing was looked up."
    )
    assert (out, spotify.gets, spotify.posts) == ("", [], [])
    assert files_under(Path("data")) == before


# AC6: never part of the sync, and the Makefile's target.


def imports_of(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found_imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found_imports |= {alias.name for alias in node.names}
        if isinstance(node, ast.ImportFrom):
            found_imports.add(node.module or "")
            found_imports |= {f"{node.module}.{alias.name}" for alias in node.names}
    return found_imports


def lambda_sources(folder: Path) -> list[str]:
    """The files the Makefile puts in the function's zip, asked of the Makefile itself."""
    probe = "\nprobe-sources:\n\t@echo $(LAMBDA_SOURCES)\n"
    (folder / "Makefile").write_text((ROOT / "Makefile").read_text() + probe)
    result = subprocess.run(
        ["make", "-s", "--no-print-directory", "probe-sources"],
        cwd=folder,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        check=True,
    )
    return result.stdout.split()


def test_the_lambda_zip_never_takes_the_lookups_and_nothing_in_it_imports_them(tmp_path):
    sources = lambda_sources(tmp_path)

    assert len(sources) == 6
    # Nothing of the lookups' folder, and no file of their names wherever it is.
    assert not [source for source in sources if source.startswith("ingestion/lookups/")]
    for module in ("enrich_tracks", "load_tracks", "fake_tracks"):
        assert f"ingestion/lookups/{module}.py" not in sources
        assert not [source for source in sources if source.endswith(f"/{module}.py")]
    # Nothing the function runs imports the lookups, their loader or their fake answers.
    for source in sources:
        for imported in imports_of(ROOT / source):
            for module in ("enrich_tracks", "load_tracks", "fake_tracks"):
                assert module not in imported, f"{source} imports {imported}"


def test_the_sync_never_asks_for_a_track(monkeypatch):
    # The sync's own code names two endpoints and the token's, and Get Track is none of them.
    for name in ("sync_recently_played.py", "lambda_handler.py", "auth.py"):
        code = (ROOT / "ingestion" / "api" / name).read_text(encoding="utf-8")
        assert "/v1/tracks" not in code, name
        assert "enrich" not in code, name
    assert enrich.TRACK_URL == TRACK_URL


def _make(folder: Path, *arguments: str) -> subprocess.CompletedProcess:
    """Run a target of the real Makefile with a stand-in Python that prints what it was given."""
    (folder / "Makefile").write_text((ROOT / "Makefile").read_text())
    stand_in = folder / "python"
    stand_in.write_text('#!/bin/sh\necho "$* CONFIRM=${CONFIRM:-unset} FAKE=${FAKE:-unset}"\n')
    stand_in.chmod(0o755)
    return subprocess.run(
        ["make", "-s", "--no-print-directory", *arguments, "PY=./python"],
        cwd=folder,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
    )


def test_make_enrich_runs_the_lookups_dry_unless_confirm_1_is_given(tmp_path):
    dry = _make(tmp_path, "enrich")
    confirmed_run = _make(tmp_path, "enrich", "CONFIRM=1")

    assert dry.returncode == 0, dry.stderr
    assert dry.stdout.strip() == "-m ingestion.lookups.enrich_tracks CONFIRM=unset FAKE=unset"
    assert confirmed_run.stdout.strip() == "-m ingestion.lookups.enrich_tracks CONFIRM=1 FAKE=unset"


def test_make_enrich_is_a_phony_target_with_help_text_and_no_other_target_runs_it():
    makefile = (ROOT / "Makefile").read_text().splitlines()

    (phony,) = [line for line in makefile if line.startswith(".PHONY:")]
    assert "enrich" in phony.split()
    (target,) = [line for line in makefile if line.startswith("enrich:")]
    assert "## " in target and "CONFIRM=1" in target
    assert makefile[makefile.index(target) + 1] == "\t$(PY) -m ingestion.lookups.enrich_tracks"
    # The one line that runs it: `make sync`, `make load` and `make all` never do.
    assert [line for line in makefile if "enrich_tracks" in line and not line.startswith("#")] == [
        "\t$(PY) -m ingestion.lookups.enrich_tracks"
    ]
    assert not any("$(MAKE)" in line and "enrich" in line for line in makefile)


def test_run_as_a_module_it_prints_one_line_and_no_traceback_when_it_fails(tmp_path):
    # As `make enrich` runs it, in a folder with no warehouse and no .env.
    result = subprocess.run(
        [sys.executable, "-m", "ingestion.lookups.enrich_tracks"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT)},
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == (
        "Enrich failed: No fake warehouse yet. Run `make fake`, then `make load FAKE=1`, first.\n"
    )
