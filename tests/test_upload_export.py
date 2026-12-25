"""Tests for `make upload`: the export into a raw zone, with `ip_addr` dropped.

Invented records only. Each test builds its download in a temporary folder from the fake
export's generator and runs the uploader there. A "real" run here is real in its settings
and nothing else: its files are the fake generator's, standing in data/export.

None can reach AWS. The upload's and the check's tests hand the uploader a real boto3
client whose calls are answered by botocore's Stubber, and a test that asks for a client
any other way fails.
"""

import ast
import io
import json
import os
import re
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import boto3
import botocore.session
import pytest
from botocore.exceptions import (
    EndpointConnectionError,
    LoginRefreshRequired,
    MissingDependencyException,
    NoCredentialsError,
    ProfileNotFound,
)
from botocore.response import StreamingBody
from botocore.stub import Stubber

from ingestion import fake as make_fake
from ingestion import load as make_load
from ingestion import raw_bucket, raw_zone, zones
from ingestion.api import fake_api
from ingestion.api import sync_recently_played as sync
from ingestion.export import fake_export, upload_export

ROOT = Path(__file__).resolve().parents[1]

# The default fake week's export, built once: (file name, records) pairs.
FILES = fake_export.build_export(1, fake_api.build_responses(seed=1, days=7))
RECORDS = [record for _, records in FILES for record in records]
NAMES = [name for name, _ in FILES]

EXPORT = Path("data/export")
FAKE_DOWNLOAD = Path("data/fake/export")
FAKE_RAW = Path("data/fake/raw")
# An invented delivery date and an invented today, a little after it.
DELIVERED = "2031-02-03"
TODAY = date(2031, 3, 1)
PREFIX = f"raw/spotify_export/streaming_history/delivered={DELIVERED}/"
FAKE_FOLDER = FAKE_RAW / "spotify_export/streaming_history/delivered=2026-11-20"

BUCKET = "test-raw-zone"
REGION = "ap-southeast-2"
READ_PROFILE = "test-read-profile"
UPLOAD_PROFILE = "test-upload-profile"
# The kind of text AWS puts in an error message. None of it may be printed.
AWS_MESSAGE = (
    "User: arn:aws:sts::000000000000:assumed-role/test-upload/laptop is not authorized to "
    f"perform: s3:PutObject on resource: arn:aws:s3:::{BUCKET}/raw/spotify_export"
)
NEVER_PRINTED = (
    BUCKET,
    READ_PROFILE,
    UPLOAD_PROFILE,
    "arn:aws",
    "000000000000",
    "not authorized",
    "amazonaws",
)
ENDPOINT = f"https://{BUCKET}.s3.{REGION}.amazonaws.com/"

SIGN_IN_LINE = (
    "Upload failed: The AWS sign-in has expired or is missing. Run "
    "`aws login --profile backtrack-admin`, then run this again.\n"
)
DRY_LINE = "Dry run: nothing was uploaded. To upload, run `make upload CONFIRM=1`."

# The uploader's own way to a client and its own clock, kept before any test swaps them.
REAL_S3_FOR = upload_export.s3_for
REAL_TODAY = upload_export.today


def minus_ip(records: list[dict]) -> list[dict]:
    """The records with `ip_addr` taken off each, worked out apart from the uploader."""
    return [{key: value for key, value in record.items() if key != "ip_addr"} for record in records]


def cleaned(records: list[dict]) -> bytes:
    """The bytes a cleaned file must be: written down here, so the format can't drift."""
    return json.dumps(minus_ip(records), ensure_ascii=False, separators=(",", ":")).encode("utf-8")


CLEANED = {name: cleaned(records) for name, records in FILES}
TOTAL = sum(len(body) for body in CLEANED.values())


def tree(folder: Path) -> dict[str, tuple[bytes, int]]:
    """Every file under a folder: its bytes and when it was last written."""
    return {
        path.relative_to(folder).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """An empty folder to run in, on my laptop, with none of .env's settings."""
    monkeypatch.chdir(tmp_path)
    for name in (
        "FAKE",
        "CONFIRM",
        "CHECK",
        "EXPORT_GLOB",
        "EXPORT_DELIVERED",
        "RAW_ROOT",
        "RAW_BUCKET",
        "AWS_REGION",
        "AWS_PROFILE",
        "UPLOAD_PROFILE",
        # `make test` runs in CI too, and a real run is refused there.
        *sync.NOT_MY_LAPTOP,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(upload_export, "today", lambda: TODAY)
    return tmp_path


@pytest.fixture(autouse=True)
def no_real_aws(request, monkeypatch):
    """No test here can reach AWS: making an AWS client, by any route, fails the test.

    The uploader's own way to a client and boto3's are all replaced. The tests of the
    upload and the check swap in a stubbed client (the `s3` fixture). Gives the routes a
    client was asked for by, which stays empty.
    """
    # The stubbed client is a real boto3 one, so it is built first, while boto3 still can.
    if "stubbed" in request.fixturenames:
        request.getfixturevalue("stubbed")
    asked: list[str] = []

    def refuse(route: str):
        def refused(*args, **kwargs):
            asked.append(route)
            raise AssertionError(f"a test made an AWS client ({route})")

        return refused

    monkeypatch.setattr(upload_export, "s3_for", refuse("upload_export.s3_for"))
    monkeypatch.setattr(boto3, "client", refuse("boto3.client"))
    monkeypatch.setattr(boto3, "resource", refuse("boto3.resource"))
    monkeypatch.setattr(boto3, "Session", refuse("boto3.Session"))
    monkeypatch.setattr(
        botocore.session.Session, "create_client", refuse("botocore's create_client")
    )
    yield asked
    # The uploader turns any error into one line, so the check is made here too.
    assert asked == [], "a test made an AWS client"


@pytest.fixture
def download(folder, monkeypatch):
    """A download in data/export, as Spotify delivers one: audio files, video files, a PDF."""
    fake_export.write_export(EXPORT, FILES)
    video = json.dumps([{"ts": "2030-01-01T00:00:00Z", "ip_addr": "192.0.2.9"}])
    (EXPORT / "Streaming_History_Video_2029.json").write_text(video)
    (EXPORT / "Streaming_History_Video_2030.json").write_text(video)
    (EXPORT / "ReadMeFirst_ExtendedStreamingHistory.pdf").write_bytes(b"%PDF-1.4 invented")
    monkeypatch.setenv("EXPORT_DELIVERED", DELIVERED)
    return folder


@pytest.fixture
def fake_download(folder):
    """The fake download, where `make fake` writes it."""
    fake_export.write_export(FAKE_DOWNLOAD, FILES)
    return folder


def run(capsys) -> tuple[int, str, str]:
    """Run the uploader as `make upload` does. Returns the exit code, stdout and stderr."""
    try:
        upload_export.main()
        code = 0
    except SystemExit as stop:
        code = stop.code
    out, err = capsys.readouterr()
    return code, out, err


def stopped(code: int, out: str, err: str) -> str:
    """The one line a stopped run prints. Fails the test if it printed more, or exited 0."""
    assert code == 1
    assert err.count("\n") == 1, err
    assert err.startswith(("Upload failed: ", "Check failed: "))
    assert "Traceback" not in out + err
    return err


def stopped_before_reading(code: int, out: str, err: str) -> str:
    """A run that stopped before it said anything about the files."""
    assert out == ""
    return stopped(code, out, err)


class StubbedBucket:
    """A real boto3 S3 client that can't reach AWS. Tests queue the answers it gives.

    .calls holds every operation the uploader asked for and its parameters, in order.
    .made holds the profile and region each time the uploader asked for a client.
    """

    def __init__(self):
        self.client = boto3.client(
            "s3", region_name=REGION, aws_access_key_id="fake", aws_secret_access_key="fake"
        )
        self.calls: list[tuple[str, dict]] = []
        self.made: list[tuple[str, str]] = []
        self.client.meta.events.register_first("provide-client-params.s3", self._called)
        self.stubber = Stubber(self.client)
        self.stubber.activate()

    def _called(self, params, event_name, **_):
        self.calls.append((event_name.rsplit(".", 1)[1], dict(params)))

    def operations(self) -> list[str]:
        return [operation for operation, _ in self.calls]

    def puts(self) -> list[dict]:
        return [params for operation, params in self.calls if operation == "PutObject"]

    def saves(self, times: int = 1) -> None:
        for _ in range(times):
            self.stubber.add_response("put_object", {"ETag": '"fake-etag"'})

    def refuses(self, operation: str, code: str, status: int = 403, retries: int = 0) -> None:
        self.stubber.add_client_error(
            operation,
            service_error_code=code,
            service_message=AWS_MESSAGE,
            http_status_code=status,
            response_meta={"RetryAttempts": retries},
        )

    def lists(self, *pages: list[tuple[str, int]]) -> None:
        """Queue one listing of the delivery's folder, a page at a time: (key, size) pairs."""
        for number, page in enumerate(pages, start=1):
            asked = {"Bucket": BUCKET, "Prefix": PREFIX}
            if number > 1:
                asked["ContinuationToken"] = f"page-{number}"
            answer = {"IsTruncated": number < len(pages), "KeyCount": len(page)}
            if page:
                # S3 leaves Contents out of a page with no keys.
                answer["Contents"] = [{"Key": key, "Size": size} for key, size in page]
            if number < len(pages):
                answer["NextContinuationToken"] = f"page-{number + 1}"
            self.stubber.add_response("list_objects_v2", answer, asked)

    def gives(self, key: str, data: bytes) -> None:
        self.stubber.add_response(
            "get_object",
            {"Body": StreamingBody(io.BytesIO(data), len(data)), "ContentLength": len(data)},
            {"Bucket": BUCKET, "Key": key},
        )

    def holds(self, objects: dict[str, bytes], fetched: list[str] | None = None) -> None:
        """Queue a one-page listing of these objects, and a download for each one fetched."""
        self.lists([(key, len(data)) for key, data in objects.items()])
        for key in objects if fetched is None else fetched:
            self.gives(key, objects[key])

    def breaks(self, operation: str, problem: Exception) -> None:
        """From now on this operation fails inside botocore, before AWS is asked."""

        def stop(**_):
            raise problem

        self.client.meta.events.register_first(f"provide-client-params.s3.{operation}", stop)


@pytest.fixture
def stubbed(folder, monkeypatch):
    """The stubbed client. `no_real_aws` asks for it first, while boto3 can still build one."""
    for name in ("AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "fake")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fake")
    bucket = StubbedBucket()
    yield bucket
    bucket.stubber.deactivate()
    # An answer a test queued and the uploader never asked for is a call that didn't happen.
    bucket.stubber.assert_no_pending_responses()


def with_the_buckets_settings(monkeypatch) -> None:
    monkeypatch.setenv("RAW_BUCKET", BUCKET)
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("AWS_PROFILE", READ_PROFILE)
    monkeypatch.setenv("UPLOAD_PROFILE", UPLOAD_PROFILE)


@pytest.fixture
def s3(download, stubbed, monkeypatch):
    """A download, the bucket's settings, and a stubbed client standing in for S3."""
    # Set after the client is built, so boto3 never looks a profile up.
    with_the_buckets_settings(monkeypatch)

    def s3_for(profile, region):
        stubbed.made.append((profile, region))
        return stubbed.client

    monkeypatch.setattr(upload_export, "s3_for", s3_for)
    return stubbed


def in_the_bucket() -> dict[str, bytes]:
    """The delivery's folder as a good upload leaves it: each key and its cleaned bytes."""
    return {PREFIX + name: body for name, body in CLEANED.items()}


def dry_run_lines(kind: str, delivered: str, left_out: str, destination: str) -> list[str]:
    """What a dry run prints for the default fake week's files."""
    return [
        f"The {kind} export, delivered {delivered}",
        f"Files to upload: {len(FILES)}",
        f"Files left out: {left_out}",
        f"Total size after cleaning: {TOTAL / 2**20:.2f} MB ({TOTAL:,} bytes)",
        "Estimated cost: under US$0.01 a month to store, at US$0.025 per GB a month",
        f"Destination: {destination}",
        f"Rows: {len(RECORDS)}",
        f"Date range (UTC): {min(r['ts'] for r in RECORDS)} to {max(r['ts'] for r in RECORDS)}",
    ]


REAL_REPORT = dry_run_lines("real", DELIVERED, "3 (2 video, 1 other)", PREFIX)
FAKE_REPORT = dry_run_lines("fake", "2026-11-20", "0", f"{FAKE_FOLDER.as_posix()}/")


# AC1: which files, and the delivery date.


def test_export_glob_defaults_to_the_audio_files_in_data_export(download, capsys):
    assert upload_export.DEFAULT_GLOB == "data/export/Streaming_History_Audio_*.json"

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines() == [*REAL_REPORT, DRY_LINE]


@pytest.mark.parametrize("left", ["empty", "blank"])
def test_an_empty_export_glob_is_the_default(download, monkeypatch, capsys, left):
    monkeypatch.setenv("EXPORT_GLOB", "" if left == "empty" else "  ")

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[1] == f"Files to upload: {len(FILES)}"


def test_export_glob_names_the_files_to_read(download, monkeypatch, capsys):
    # Another folder inside data/, and a pattern that takes the 2019 file only.
    elsewhere = Path("data/second_export")
    fake_export.write_export(elsewhere, FILES)
    monkeypatch.setenv("EXPORT_GLOB", str(elsewhere / "Streaming_History_Audio_2019*.json"))
    (only,) = [name for name in NAMES if "_2019" in name]

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    lines = out.splitlines()
    assert lines[1] == "Files to upload: 1"
    # The other audio files in that folder were not asked for, and are counted as left out.
    assert lines[2] == f"Files left out: {len(FILES) - 1} (0 video, {len(FILES) - 1} other)"
    assert lines[6] == f"Rows: {len(dict(FILES)[only])}"


@pytest.mark.parametrize("left", ["unset", "empty", "blank"])
def test_a_real_run_with_no_delivery_date_stops_with_a_plain_message(
    download, monkeypatch, capsys, left
):
    monkeypatch.setenv("CONFIRM", "1")
    with_the_buckets_settings(monkeypatch)
    if left == "unset":
        monkeypatch.delenv("EXPORT_DELIVERED")
    else:
        monkeypatch.setenv("EXPORT_DELIVERED", "" if left == "empty" else "  ")

    assert stopped_before_reading(*run(capsys)) == (
        "Upload failed: EXPORT_DELIVERED is not set. It is the day Spotify's email delivered "
        "the export: run `make upload EXPORT_DELIVERED=YYYY-MM-DD`, or `make upload FAKE=1` "
        "for the fake export.\n"
    )


@pytest.mark.parametrize(
    "value",
    [
        "03-02-2031",
        "2031-2-3",
        "20310203",
        "2031-13-01",
        "2031-02-30",
        "2031-02-03T00:00:00",
        "2031-W05-1",
        "yesterday",
        "2031/02/03",
    ],
)
def test_a_malformed_delivery_date_stops_the_run_and_is_not_printed(
    download, monkeypatch, capsys, value
):
    monkeypatch.setenv("CONFIRM", "1")
    with_the_buckets_settings(monkeypatch)
    monkeypatch.setenv("EXPORT_DELIVERED", value)

    line = stopped_before_reading(*run(capsys))

    assert line == "Upload failed: EXPORT_DELIVERED must be a real date written YYYY-MM-DD.\n"
    assert value not in line


def test_a_delivery_date_in_the_future_stops_the_run(download, monkeypatch, capsys):
    monkeypatch.setenv("CONFIRM", "1")
    with_the_buckets_settings(monkeypatch)
    monkeypatch.setenv("EXPORT_DELIVERED", "2031-03-02")  # the day after TODAY

    assert stopped_before_reading(*run(capsys)) == (
        "Upload failed: EXPORT_DELIVERED is a day that hasn't come yet. It is the day the "
        "export arrived.\n"
    )


def test_a_delivery_today_is_allowed(download, monkeypatch, capsys):
    monkeypatch.setenv("EXPORT_DELIVERED", TODAY.isoformat())

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[0] == f"The real export, delivered {TODAY.isoformat()}"


def test_today_is_this_machines_date():
    assert REAL_TODAY() == date.today()


# The day of the newest play in the download, in UTC.
NEWEST_DAY = date.fromisoformat(max(record["ts"] for record in RECORDS)[:10])
# It names the setting and holds no date: not the one typed, and not a play's.
TOO_EARLY_LINE = (
    "Upload failed: EXPORT_DELIVERED is earlier than the newest play in the files, and an "
    "export can't hold a play from after it arrived. Check the date, and its year. Nothing "
    "was uploaded.\n"
)


@pytest.mark.parametrize("flag", [None, "CONFIRM", "CHECK"], ids=["dry run", "confirm", "check"])
@pytest.mark.parametrize("days_before", [2, 366], ids=["two days", "a year"])
def test_a_delivery_date_before_the_newest_play_stops_the_run_before_any_aws_call(
    download, monkeypatch, capsys, no_real_aws, flag, days_before
):
    # The delivery's folder is write-once, so a mistyped year would stay there for good.
    with_the_buckets_settings(monkeypatch)
    if flag:
        monkeypatch.setenv(flag, "1")
    monkeypatch.setenv("EXPORT_DELIVERED", (NEWEST_DAY - timedelta(days=days_before)).isoformat())

    assert stopped_before_reading(*run(capsys)) == TOO_EARLY_LINE
    assert no_real_aws == []


@pytest.mark.parametrize("flag", [None, "CONFIRM"], ids=["dry run", "confirm"])
@pytest.mark.parametrize("days_before", [0, 1], ids=["the newest play's day", "the day before it"])
def test_a_delivery_date_on_the_newest_plays_day_or_the_day_before_is_allowed(
    s3, monkeypatch, capsys, flag, days_before
):
    # One day of slack: a `ts` is UTC, and the delivery date is the day it was here.
    typed = (NEWEST_DAY - timedelta(days=days_before)).isoformat()
    monkeypatch.setenv("EXPORT_DELIVERED", typed)
    if flag:
        monkeypatch.setenv(flag, "1")
        s3.saves(len(FILES))

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[0] == f"The real export, delivered {typed}"
    assert len(s3.puts()) == (len(FILES) if flag else 0)


def test_a_newest_ts_that_is_not_a_day_does_not_stop_the_run(download, capsys):
    # The raw zone takes a `ts` as it was delivered. One that can't be read as a day says
    # nothing about the delivery date, and the dry run prints the range to be read.
    (EXPORT / NAMES[0]).write_text(json.dumps([{"ts": "soon", "ip_addr": "192.0.2.1"}]))
    for name in NAMES[1:]:
        (EXPORT / name).write_text("[]")

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[7] == "Date range (UTC): soon to soon"


NO_AUDIO_LINE = (
    "Upload failed: EXPORT_GLOB matches no audio file (Streaming_History_Audio_*.json). Copy "
    "the export's audio files into data/export/ first.\n"
)


@pytest.mark.parametrize(
    "glob",
    [None, "data/export/Nothing_*.json", "data/export/Streaming_History_Video_*.json"],
    ids=["an empty folder", "a pattern nothing matches", "a pattern only video files match"],
)
def test_a_glob_that_matches_no_audio_file_stops_the_run(download, monkeypatch, capsys, glob):
    monkeypatch.setenv("CONFIRM", "1")
    with_the_buckets_settings(monkeypatch)
    if glob is None:
        for path in EXPORT.iterdir():
            path.unlink()
    else:
        monkeypatch.setenv("EXPORT_GLOB", glob)

    assert stopped_before_reading(*run(capsys)) == NO_AUDIO_LINE


def test_files_outside_data_are_refused_and_the_setting_is_not_printed(
    download, monkeypatch, capsys
):
    outside = Path("elsewhere-000000000000")
    fake_export.write_export(outside, FILES)
    monkeypatch.setenv("EXPORT_GLOB", str(outside / "Streaming_History_Audio_*.json"))

    line = stopped_before_reading(*run(capsys))

    assert line == (
        "Upload failed: EXPORT_GLOB must match files inside data/. Git ignores data/, so the "
        "export there can't be committed.\n"
    )
    assert "elsewhere" not in line


def test_a_file_in_data_that_is_a_link_out_of_it_is_refused(download, capsys):
    outside = Path("elsewhere")
    fake_export.write_export(outside, FILES[:1])
    (EXPORT / NAMES[0]).unlink()
    (EXPORT / NAMES[0]).symlink_to((outside / NAMES[0]).resolve())

    assert stopped_before_reading(*run(capsys)).startswith(
        "Upload failed: EXPORT_GLOB must match files inside data/."
    )


@pytest.mark.parametrize(
    ("body", "line"),
    [
        (b"[{", "is not a JSON array of objects."),
        (b"", "is not a JSON array of objects."),
        (b'{"ts": "2030-01-01T00:00:00Z"}', "is not a JSON array of objects."),
        (b"[1, 2]", "is not a JSON array of objects."),
        (b'[{"ts": "2030-01-01T00:00:00Z"}, null]', "is not a JSON array of objects."),
        (b'"text"', "is not a JSON array of objects."),
        (b"\xff\xfe\xfd", "is not a JSON array of objects."),
        (b'[{"ms_played": NaN}]', "is not a JSON array of objects."),
        (b'[{"ms_played": Infinity}]', "is not a JSON array of objects."),
        # Python reads these as infinity, which can't be written back as a number.
        (b'[{"ms_played": 1e400}]', "holds a number too big to copy."),
        (b'[{"ms_played": [-1E999]}]', "holds a number too big to copy."),
        # Python would keep the last of the two and drop the first without a word.
        (b'[{"ts": "a", "ts": "b"}]', "holds a record with the same field twice."),
        # Half of a pair of \u escapes: no character, and it can't be written as UTF-8.
        (b'[{"episode_name": "\\ud83c"}]', "holds text that is not valid Unicode."),
    ],
    ids=[
        "cut short",
        "empty",
        "an object",
        "an array of numbers",
        "a null among the records",
        "text",
        "not UTF-8",
        "NaN",
        "Infinity",
        "a number too big",
        "a number too big, below zero, in a list",
        "a field twice",
        "half an escaped pair",
    ],
)
def test_a_file_that_is_not_a_json_array_of_objects_stops_the_run(
    download, monkeypatch, capsys, body, line
):
    monkeypatch.setenv("CONFIRM", "1")
    with_the_buckets_settings(monkeypatch)
    (EXPORT / NAMES[1]).write_bytes(body)

    assert stopped_before_reading(*run(capsys)) == (
        f"Upload failed: {NAMES[1]} {line} Nothing was uploaded.\n"
    )


def test_an_empty_array_is_a_file_with_no_rows(download, capsys):
    for name in NAMES:
        (EXPORT / name).write_text("[]")

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    lines = out.splitlines()
    assert lines[6] == "Rows: 0"
    assert lines[7] == "Date range (UTC): no rows with a ts"


def test_two_files_with_one_name_are_refused(download, monkeypatch, capsys):
    # They would be one object in the bucket.
    fake_export.write_export(Path("data/second_export"), FILES[:1])
    monkeypatch.setenv("EXPORT_GLOB", "data/*export/Streaming_History_Audio_*.json")

    assert stopped_before_reading(*run(capsys)) == (
        "Upload failed: EXPORT_GLOB matches two files with the same name. Nothing was read.\n"
    )


def test_the_audio_name_takes_spotifys_names_and_nothing_that_could_leave_the_folder():
    takes = upload_export.AUDIO_NAME.fullmatch
    for name in (
        "Streaming_History_Audio_2030.json",
        "Streaming_History_Audio_2030_12.json",
        "Streaming_History_Audio_2029-2030_0.json",
    ):
        assert takes(name), name
    for name in (
        "Streaming_History_Video_2030.json",
        "Streaming_History_Audio_2030 (1).json",
        "Streaming_History_Audio_2030.json.partial",
        "Streaming_History_Audio_.json",
        "Streaming_History_Audio_../x.json",
        "streaming_history_audio_2030.json",
        "Streaming_History_Audio_2030.JSON",
        "Streaming_History_Audio_2030.json\n",
    ):
        assert not takes(name), name


# AC1's edge: video files and the PDF are left out and counted, never uploaded.


def test_video_files_and_the_pdf_are_left_out_counted_and_never_uploaded(s3, monkeypatch, capsys):
    monkeypatch.setenv("CONFIRM", "1")
    s3.saves(len(FILES))

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert "Files left out: 3 (2 video, 1 other)" in out.splitlines()
    assert sorted(put["Key"] for put in s3.puts()) == sorted(in_the_bucket())
    for put in s3.puts():
        assert "Video" not in put["Key"]
        assert not put["Key"].endswith(".pdf")
        assert not put["Body"].startswith(b"%PDF")


def test_a_pattern_wide_enough_to_match_them_still_leaves_them_out(s3, monkeypatch, capsys):
    monkeypatch.setenv("CONFIRM", "1")
    monkeypatch.setenv("EXPORT_GLOB", "data/export/*")
    # A copy the browser made of one file: not a name Spotify gives, so it is left out too.
    (EXPORT / "Streaming_History_Audio_2030 (1).json").write_text("[]")
    s3.saves(len(FILES))

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert "Files left out: 4 (2 video, 2 other)" in out.splitlines()
    assert sorted(put["Key"] for put in s3.puts()) == sorted(in_the_bucket())


def test_hidden_files_are_not_uploaded_and_not_counted(s3, monkeypatch, capsys):
    monkeypatch.setenv("CONFIRM", "1")
    # What a Mac leaves in a folder it has shown, and beside a file it has copied.
    (EXPORT / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    (EXPORT / f"._{NAMES[0]}").write_bytes(b"\x00\x05\x16\x07")
    s3.saves(len(FILES))

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    # The same count as without them: the two video files and the PDF.
    assert out.splitlines()[: len(REAL_REPORT)] == REAL_REPORT
    assert sorted(put["Key"] for put in s3.puts()) == sorted(in_the_bucket())


# AC2: the cleaning, and the proof of it at run time.


@pytest.mark.parametrize("name", NAMES)
def test_a_cleaned_file_is_the_original_minus_ip_addr_and_nothing_else(tmp_path, name):
    records = dict(FILES)[name]
    fake_export.write_export(tmp_path, [(name, records)])
    original = (tmp_path / name).read_bytes()
    assert b'"ip_addr"' in original

    body = upload_export.clean(original)

    parsed = json.loads(body)
    assert parsed == minus_ip(records)
    # The fields in the order they came, with only the one gone.
    without = [field for field in fake_export.FIELDS if field != "ip_addr"]
    assert all(list(record) == without for record in parsed)
    assert len(without) == 22
    assert b"ip_addr" not in body
    # And the very bytes: compact, UTF-8, nothing after the array.
    assert body == CLEANED[name]


def test_cleaning_leaves_non_ascii_text_as_text_and_types_as_they_were():
    original = json.dumps(
        [
            {
                "ts": "2030-01-01T00:00:00Z",
                "ip_addr": "192.0.2.1",
                "master_metadata_track_name": "Fake Track 五 🎧 Whā",
                "ms_played": 0,
                "shuffle": False,
                "skipped": True,
                "offline_timestamp": None,
                "ratio": 1.0,
            }
        ]
    ).encode()
    # The download wrote the name as \u escapes. The cleaned copy holds the same text.
    assert b"\\u4e94" in original

    body = upload_export.clean(original)

    assert "Fake Track 五 🎧 Whā".encode() in body
    assert b"\\u" not in body
    assert body == (
        '[{"ts":"2030-01-01T00:00:00Z","master_metadata_track_name":"Fake Track 五 🎧 Whā",'
        '"ms_played":0,"shuffle":false,"skipped":true,"offline_timestamp":null,"ratio":1.0}]'
    ).encode()


def test_cleaning_a_file_with_no_ip_addr_changes_nothing_it_holds():
    records = minus_ip(RECORDS[:3])

    assert json.loads(upload_export.clean(json.dumps(records).encode())) == records


ORIGINAL = json.dumps(
    [
        {"ts": "2030-01-01T00:00:00Z", "ip_addr": "192.0.2.1", "ms_played": 1, "shuffle": True},
        {"ts": "2030-01-01T00:05:00Z", "ip_addr": "192.0.2.2", "ms_played": 0, "shuffle": False},
    ]
).encode()
GOOD = (
    b'[{"ts":"2030-01-01T00:00:00Z","ms_played":1,"shuffle":true},'
    b'{"ts":"2030-01-01T00:05:00Z","ms_played":0,"shuffle":false}]'
)


def test_the_proof_passes_the_original_minus_ip_addr():
    assert upload_export.clean(ORIGINAL) == GOOD
    upload_export.prove("a.json", ORIGINAL, GOOD)  # nothing raised


@pytest.mark.parametrize(
    ("body", "said"),
    [
        (GOOD.replace(b'"ms_played":1', b'"ms_played":2'), "is not the original minus ip_addr"),
        # True and 1 are equal in Python, and 0 and false. Not here.
        (GOOD.replace(b'"shuffle":true', b'"shuffle":1'), "is not the original minus ip_addr"),
        (GOOD.replace(b'"ms_played":0', b'"ms_played":false'), "is not the original minus ip_addr"),
        (GOOD.replace(b'"ms_played":1', b'"ms_played":1.0'), "is not the original minus ip_addr"),
        (
            b'[{"ms_played":1,"ts":"2030-01-01T00:00:00Z","shuffle":true},'
            b'{"ts":"2030-01-01T00:05:00Z","ms_played":0,"shuffle":false}]',
            "is not the original minus ip_addr",
        ),
        (GOOD.partition(b",{")[0] + b"]", "is not the original minus ip_addr"),
        (
            b'[{"ts":"2030-01-01T00:05:00Z","ms_played":0,"shuffle":false},'
            b'{"ts":"2030-01-01T00:00:00Z","ms_played":1,"shuffle":true}]',
            "is not the original minus ip_addr",
        ),
        (GOOD.replace(b',"shuffle":true', b""), "is not the original minus ip_addr"),
        (GOOD.replace(b"}]", b',"extra":null}]'), "is not the original minus ip_addr"),
        # Python would read this copy as the good one: it keeps the last of the two.
        (
            GOOD.replace(b'"ms_played":1', b'"ms_played":1,"ms_played":1'),
            "is not the original minus ip_addr",
        ),
        (b"[", "is not the original minus ip_addr"),
        (ORIGINAL, "still holds the text ip_addr"),
        (GOOD.replace(b"2030-01-01T00:00:00Z", b"ip_addr"), "still holds the text ip_addr"),
        (
            GOOD.replace(b"}]", b',"IP_ADDR":"192.0.2.1"}]'),
            "still holds the text ip_addr in another letter case",
        ),
        (
            GOOD.replace(b"2030-01-01T00:00:00Z", b"Ip_Addr"),
            "still holds the text ip_addr in another letter case",
        ),
    ],
    ids=[
        "a value changed",
        "true became 1",
        "0 became false",
        "1 became 1.0",
        "fields in another order",
        "a record dropped",
        "records in another order",
        "a field dropped",
        "a field added",
        "a field written twice",
        "not JSON",
        "ip_addr left in",
        "the text ip_addr in a value",
        "a field named IP_ADDR",
        "the text Ip_Addr in a value",
    ],
)
def test_the_proof_refuses_a_copy_that_is_anything_else(body, said):
    with pytest.raises(upload_export.UploadError) as failure:
        upload_export.prove("a.json", ORIGINAL, body)

    assert said in str(failure.value)
    assert str(failure.value).startswith("a.json: ")
    assert str(failure.value).endswith("Nothing was uploaded.")


def changes_another_field(raw: bytes) -> bytes:
    records = minus_ip(json.loads(raw))
    if records and records[0]["ts"].startswith("2023"):
        records[0]["ms_played"] += 1
    return json.dumps(records, ensure_ascii=False, separators=(",", ":")).encode()


def leaves_ip_addr_in(raw: bytes) -> bytes:
    records = json.loads(raw)
    cleaned_records = minus_ip(records)
    if records and records[0]["ts"].startswith("2023"):
        cleaned_records[-1] = records[-1]
    return json.dumps(cleaned_records, ensure_ascii=False, separators=(",", ":")).encode()


# One file of the six is cleaned wrongly, and not the first, so every file must be proved.
(BAD_FILE,) = [name for name in NAMES if "_2023" in name]


@pytest.mark.parametrize("flag", [None, "CONFIRM", "CHECK"], ids=["dry run", "confirm", "check"])
def test_a_cleaner_that_changes_another_field_stops_the_run_before_any_aws_call(
    download, monkeypatch, capsys, no_real_aws, flag
):
    with_the_buckets_settings(monkeypatch)
    if flag:
        monkeypatch.setenv(flag, "1")
    monkeypatch.setattr(upload_export, "clean", changes_another_field)

    assert stopped_before_reading(*run(capsys)) == (
        f"Upload failed: {BAD_FILE}: the cleaned copy is not the original minus ip_addr. "
        "Nothing was uploaded.\n"
    )
    assert no_real_aws == []


@pytest.mark.parametrize("flag", [None, "CONFIRM", "CHECK"], ids=["dry run", "confirm", "check"])
def test_a_cleaner_that_leaves_ip_addr_in_stops_the_run_before_any_aws_call(
    download, monkeypatch, capsys, no_real_aws, flag
):
    with_the_buckets_settings(monkeypatch)
    if flag:
        monkeypatch.setenv(flag, "1")
    monkeypatch.setattr(upload_export, "clean", leaves_ip_addr_in)

    assert stopped_before_reading(*run(capsys)) == (
        f"Upload failed: {BAD_FILE}: the cleaned copy still holds the text ip_addr. "
        "Nothing was uploaded.\n"
    )
    assert no_real_aws == []


@pytest.mark.parametrize("flag", [None, "CONFIRM", "CHECK"], ids=["dry run", "confirm", "check"])
def test_the_proof_shares_no_code_with_the_cleaner_so_a_wrong_helper_is_caught_too(
    download, monkeypatch, capsys, no_real_aws, flag
):
    # The cleaner's own helper goes wrong and drops a second field from every record. A
    # proof that worked out what to expect with the same helper would agree with it.
    with_the_buckets_settings(monkeypatch)
    if flag:
        monkeypatch.setenv(flag, "1")
    monkeypatch.setattr(
        upload_export,
        "without_dropped",
        lambda record: {k: v for k, v in record.items() if k not in ("ip_addr", "platform")},
    )

    code, out, err = run(capsys)

    assert code == 1
    assert out == ""
    assert err.startswith("Upload failed: ")
    assert err.endswith(
        ": the cleaned copy is not the original minus ip_addr. Nothing was uploaded.\n"
    )
    assert no_real_aws == []


@pytest.mark.parametrize("flag", [None, "CONFIRM", "CHECK"], ids=["dry run", "confirm", "check"])
@pytest.mark.parametrize("field", ["IP_ADDR", "Ip_Addr"])
def test_ip_addr_in_another_case_stops_the_run_before_any_aws_call(
    download, monkeypatch, capsys, no_real_aws, flag, field
):
    with_the_buckets_settings(monkeypatch)
    if flag:
        monkeypatch.setenv(flag, "1")
    record = {"ts": "2030-01-01T00:00:00Z", "ip_addr": "192.0.2.1", field: "192.0.2.2"}
    (EXPORT / BAD_FILE).write_text(json.dumps([record]))
    # The cleaner drops the one exact field, so the other is still in the cleaned copy.
    assert json.loads(upload_export.clean((EXPORT / BAD_FILE).read_bytes())) == [
        {"ts": "2030-01-01T00:00:00Z", field: "192.0.2.2"}
    ]

    assert stopped_before_reading(*run(capsys)) == (
        f"Upload failed: {BAD_FILE}: the cleaned copy still holds the text ip_addr in another "
        "letter case. Nothing was uploaded.\n"
    )
    assert no_real_aws == []


TWICE = b'[{"ts": "2030-01-01T00:00:00Z", "ms_played": 1, "ms_played": 2}]'


@pytest.mark.parametrize("flag", [None, "CONFIRM", "CHECK"], ids=["dry run", "confirm", "check"])
def test_the_proof_refuses_a_field_named_twice_by_itself_with_the_cleaners_check_off(
    download, monkeypatch, capsys, no_real_aws, flag
):
    with_the_buckets_settings(monkeypatch)
    if flag:
        monkeypatch.setenv(flag, "1")
    # The cleaner's own refusal is gone, so it keeps the last of the two, as Python does.
    monkeypatch.setattr(upload_export, "no_repeats", dict)
    (EXPORT / BAD_FILE).write_bytes(TWICE)
    assert upload_export.clean(TWICE) == b'[{"ts":"2030-01-01T00:00:00Z","ms_played":2}]'

    assert stopped_before_reading(*run(capsys)) == (
        f"Upload failed: {BAD_FILE}: the original holds a record with the same field twice. "
        "Nothing was uploaded.\n"
    )
    assert no_real_aws == []


def test_the_proof_refuses_a_field_named_twice_inside_a_value_too():
    original = b'[{"ts": "2030-01-01T00:00:00Z", "more": {"a": 1, "a": 2}}]'

    with pytest.raises(upload_export.UploadError) as failure:
        upload_export.prove("a.json", original, b'[{"ts":"2030-01-01T00:00:00Z","more":{"a":2}}]')

    assert str(failure.value) == (
        "a.json: the original holds a record with the same field twice. Nothing was uploaded."
    )


def test_a_wrong_cleaner_stops_a_fake_run_with_nothing_landed(fake_download, monkeypatch, capsys):
    monkeypatch.setenv("FAKE", "1")
    monkeypatch.setenv("CONFIRM", "1")
    monkeypatch.setattr(upload_export, "clean", leaves_ip_addr_in)

    stopped_before_reading(*run(capsys))

    assert not FAKE_RAW.exists()


@pytest.mark.parametrize("flag", [None, "CONFIRM"], ids=["dry run", "confirm"])
def test_every_file_is_proved_before_anything_is_sent_and_the_bytes_proved_are_the_bytes_sent(
    s3, monkeypatch, capsys, flag
):
    events: list[tuple[str, str, bytes]] = []
    real_prove = upload_export.prove

    def prove(name, original, body):
        events.append(("proved", name, body))
        assert original == (EXPORT / name).read_bytes()
        real_prove(name, original, body)

    monkeypatch.setattr(upload_export, "prove", prove)
    s3.client.meta.events.register_first(
        "provide-client-params.s3.PutObject",
        lambda params, **_: events.append(("sent", Path(params["Key"]).name, params["Body"])),
    )
    if flag:
        monkeypatch.setenv(flag, "1")
        s3.saves(len(FILES))

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    proved = [event for event in events if event[0] == "proved"]
    assert [(name, body) for _, name, body in proved] == sorted(CLEANED.items())
    # Every proof comes before the first upload.
    assert events[: len(FILES)] == proved
    sent = events[len(FILES) :]
    assert [(name, body) for _, name, body in sent] == (sorted(CLEANED.items()) if flag else [])


# AC3: the dry run.


def test_with_no_flag_it_prints_the_dry_run_report_and_makes_no_aws_call(
    download, monkeypatch, capsys, no_real_aws
):
    # Even with every AWS setting there: a dry run never signs in.
    with_the_buckets_settings(monkeypatch)
    before = tree(Path("."))

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines() == [
        f"The real export, delivered {DELIVERED}",
        f"Files to upload: {len(FILES)}",
        "Files left out: 3 (2 video, 1 other)",
        f"Total size after cleaning: {TOTAL / 2**20:.2f} MB ({TOTAL:,} bytes)",
        "Estimated cost: under US$0.01 a month to store, at US$0.025 per GB a month",
        f"Destination: raw/spotify_export/streaming_history/delivered={DELIVERED}/",
        f"Rows: {len(RECORDS)}",
        f"Date range (UTC): {RECORDS[0]['ts']} to {RECORDS[-1]['ts']}",
        "Dry run: nothing was uploaded. To upload, run `make upload CONFIRM=1`.",
    ]
    assert no_real_aws == []
    # Nothing was written, anywhere.
    assert tree(Path(".")) == before
    # The bucket's name is never part of where it says the files would go.
    for leak in NEVER_PRINTED:
        assert leak not in out, leak


def test_a_dry_run_needs_no_aws_setting(download, capsys, no_real_aws):
    for name in ("RAW_BUCKET", "AWS_REGION", "AWS_PROFILE", "UPLOAD_PROFILE"):
        assert name not in os.environ

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[-1] == DRY_LINE


def test_the_size_printed_is_the_cleaned_size_not_the_downloads(download, capsys):
    on_disk = sum((EXPORT / name).stat().st_size for name in NAMES)
    assert TOTAL < on_disk

    _, out, _ = run(capsys)

    assert f"({TOTAL:,} bytes)" in out
    assert f"{on_disk:,}" not in out


@pytest.mark.parametrize(
    ("size", "line"),
    [
        (0, "under US$0.01 a month to store, at US$0.025 per GB a month"),
        (2**30 // 5, "under US$0.01 a month to store, at US$0.025 per GB a month"),
        (2**30, "about US$0.03 a month to store, at US$0.025 per GB a month"),
        (40 * 2**30, "about US$1.00 a month to store, at US$0.025 per GB a month"),
    ],
)
def test_the_cost_is_the_size_at_s3s_price_per_gb_month(size, line):
    assert upload_export.PRICE_PER_GB_MONTH == 0.025
    assert upload_export.cost(size) == line


def test_rows_with_no_ts_are_counted_and_left_out_of_the_date_range(download, capsys):
    records = [
        {"ts": "2030-05-01T00:00:00Z", "ip_addr": "192.0.2.1"},
        {"ip_addr": "192.0.2.1"},
        {"ts": None, "ip_addr": "192.0.2.1"},
        {"ts": "2030-04-01T00:00:00Z", "ip_addr": "192.0.2.1"},
    ]
    for name in NAMES:
        (EXPORT / name).write_text("[]")
    (EXPORT / NAMES[0]).write_text(json.dumps(records))

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[6:] == [
        "Rows: 4",
        "Date range (UTC): 2030-04-01T00:00:00Z to 2030-05-01T00:00:00Z",
        "Rows with no ts: 2",
        DRY_LINE,
    ]


@pytest.mark.parametrize("flag", ["CONFIRM", "CHECK", "FAKE"])
@pytest.mark.parametrize("value", ["0", "yes", "true", "2"])
def test_each_flag_takes_only_1_or_nothing(download, monkeypatch, capsys, flag, value):
    monkeypatch.setenv(flag, value)

    assert stopped_before_reading(*run(capsys)) == (
        f"Upload failed: {flag} must be 1 or left empty.\n"
    )


def test_confirm_and_check_together_are_refused(s3, monkeypatch, capsys):
    monkeypatch.setenv("CONFIRM", "1")
    monkeypatch.setenv("CHECK", "1")

    assert stopped_before_reading(*run(capsys)) == (
        "Upload failed: CONFIRM=1 and CHECK=1 can't go together. Upload first, then check.\n"
    )
    assert s3.calls == []


# AC4: the confirmed upload.


def test_confirm_sends_one_write_once_put_object_per_file_to_the_deliverys_folder(
    s3, monkeypatch, capsys
):
    monkeypatch.setenv("CONFIRM", "1")
    s3.saves(len(FILES))

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    # One call per file and no other call of any kind.
    assert s3.calls == [
        (
            "PutObject",
            {
                "Bucket": BUCKET,
                "Key": f"raw/spotify_export/streaming_history/delivered={DELIVERED}/{name}",
                "Body": CLEANED[name],
                "ContentType": "application/json",
                # Without this header the upload role is refused. With it, S3 refuses a
                # name that is taken, so an upload can add but never overwrite.
                "IfNoneMatch": "*",
            },
        )
        for name in sorted(NAMES)
    ]
    # The key is the layout's own, not one spelt here.
    year, month, day = (int(part) for part in DELIVERED.split("-"))
    assert [put["Key"] for put in s3.puts()] == [
        raw_zone.export_path(raw_zone.S3_ROOT, date(year, month, day), name).as_posix()
        for name in sorted(NAMES)
    ]
    for put in s3.puts():
        assert b"ip_addr" not in put["Body"]
        assert json.loads(put["Body"]) == minus_ip(dict(FILES)[Path(put["Key"]).name])
    assert out.splitlines() == [
        *REAL_REPORT,
        *[f"  new: {name}" for name in sorted(NAMES)],
        f"Landed: {len(FILES)} new, 0 already there.",
        "To check it, run `make upload CHECK=1`.",
    ]
    for leak in NEVER_PRINTED:
        assert leak not in out, leak


def test_the_upload_signs_in_with_the_upload_profile_and_never_the_read_one(
    s3, monkeypatch, capsys
):
    monkeypatch.setenv("CONFIRM", "1")
    s3.saves(len(FILES))

    assert run(capsys)[0] == 0

    assert s3.made == [(UPLOAD_PROFILE, REGION)]


@pytest.mark.parametrize("missing", ["RAW_BUCKET", "AWS_REGION", "UPLOAD_PROFILE"])
@pytest.mark.parametrize("left", ["unset", "blank"])
def test_an_upload_with_a_setting_missing_stops_before_any_client_is_made(
    s3, monkeypatch, capsys, missing, left
):
    monkeypatch.setenv("CONFIRM", "1")
    if left == "unset":
        monkeypatch.delenv(missing)
    else:
        monkeypatch.setenv(missing, "  ")

    assert stopped_before_reading(*run(capsys)) == (
        f"Upload failed: {missing} is not set. Fill it in .env (see docs/runbooks/aws-setup.md).\n"
    )
    # The read profile being set is no way in: the upload never falls back to it.
    assert s3.made == []
    assert s3.calls == []


def test_s3_for_names_its_profile_itself_and_retries_as_the_sync_does(monkeypatch):
    made = []

    class Session:
        def __init__(self, **kwargs):
            made.append(("session", kwargs))

        def client(self, *args, **kwargs):
            made.append(("client", args, kwargs))
            return "the client"

    monkeypatch.setattr(boto3, "Session", Session)

    assert REAL_S3_FOR(UPLOAD_PROFILE, REGION) == "the client"

    # A profile named this way is the only place boto3 looks: keys in the environment
    # and AWS_PROFILE are passed over.
    assert made[0] == ("session", {"profile_name": UPLOAD_PROFILE})
    _, args, kwargs = made[1]
    assert args == ("s3",)
    assert sorted(kwargs) == ["config", "region_name"]
    assert kwargs["region_name"] == REGION
    assert kwargs["config"].retries == {"mode": "standard", "total_max_attempts": 3}
    assert kwargs["config"].connect_timeout == 5
    assert kwargs["config"].read_timeout == 20


def test_the_uploaders_code_puts_lists_and_gets_and_never_uses_a_managed_transfer():
    # One put_object per file: upload_file switches to a multipart upload above 8 MB, and
    # the role's rule and the bucket's write-once design are built on single uploads.
    source = (ROOT / "ingestion" / "export" / "upload_export.py").read_text(encoding="utf-8")

    used = {node.attr for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Attribute)}
    assert {"put_object", "get_object", "get_paginator"} <= used
    assert re.findall(r"get_paginator\(([^)]*)\)", source) == ['"list_objects_v2"']
    never = {
        "upload_file",
        "upload_fileobj",
        "create_multipart_upload",
        "upload_part",
        "complete_multipart_upload",
        "copy",
        "copy_object",
        "delete_object",
        "delete_objects",
        "delete_object_version",
        "put_bucket_versioning",
        "download_file",
        "download_fileobj",
        "head_object",
        "resource",
    }
    assert not used & never
    for word in ("TransferConfig", "s3transfer", "multipart_threshold"):
        assert word not in source, word
    # And the one put carries the header, written once.
    assert source.count('IfNoneMatch="*"') == 1
    assert len(re.findall(r"\.put_object\(", source)) == 1


def test_boto3_would_switch_to_a_multipart_upload_at_8_mb():
    # Why upload_file is not used: this is the installed boto3's own default.
    from boto3.s3.transfer import TransferConfig

    assert TransferConfig().multipart_threshold == 8 * 1024 * 1024
    assert upload_export.MAX_FILE_BYTES > TransferConfig().multipart_threshold


# AC5: a name that is taken, and any other answer from AWS.


def test_a_412_is_counted_as_already_there_and_the_run_goes_on(s3, monkeypatch, capsys):
    monkeypatch.setenv("CONFIRM", "1")
    order = sorted(NAMES)
    s3.saves(2)
    s3.refuses("put_object", "PreconditionFailed", 412)
    # After a retry too: this upload's own earlier try may have landed.
    s3.refuses("put_object", "PreconditionFailed", 412, retries=1)
    s3.saves(len(FILES) - 4)

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert [put["Key"] for put in s3.puts()] == [PREFIX + name for name in order]
    assert out.splitlines()[len(REAL_REPORT) :] == [
        f"  new: {order[0]}",
        f"  new: {order[1]}",
        f"  already there: {order[2]}",
        f"  already there: {order[3]}",
        *[f"  new: {name}" for name in order[4:]],
        f"Landed: {len(FILES) - 2} new, 2 already there.",
        "To check it, run `make upload CHECK=1`.",
    ]


def test_a_second_upload_finds_every_name_taken_and_still_exits_0(s3, monkeypatch, capsys):
    monkeypatch.setenv("CONFIRM", "1")
    for _ in FILES:
        s3.refuses("put_object", "PreconditionFailed", 412)

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert f"Landed: 0 new, {len(FILES)} already there." in out.splitlines()
    assert len(s3.puts()) == len(FILES)


@pytest.mark.parametrize(
    ("code", "status", "said"),
    [
        ("AccessDenied", 403, "Could not upload a file (AccessDenied)."),
        ("SlowDown", 503, "Could not upload a file (SlowDown)."),
        # What S3 answers when another write to the same name was under way.
        (
            "ConditionalRequestConflict",
            409,
            "Could not upload a file (ConditionalRequestConflict).",
        ),
        # Only plain characters of a code are printed, as the sync's `short` trims them.
        ("Odd:code/\n<b>", 400, "Could not upload a file (Oddcodeb)."),
        ("", 500, "Could not upload a file (unknown)."),
        (
            "ExpiredToken",
            400,
            "The AWS sign-in has expired or is missing. Run `aws login --profile "
            "backtrack-admin`, then run this again.",
        ),
    ],
    ids=["denied", "slow down", "a conflict", "odd code", "no code", "expired"],
)
def test_any_other_answer_from_aws_prints_its_short_code_only_and_exits_non_zero(
    s3, monkeypatch, capsys, code, status, said
):
    monkeypatch.setenv("CONFIRM", "1")
    s3.saves(1)
    s3.refuses("put_object", "PreconditionFailed", 412)
    s3.refuses("put_object", code, status)

    exit_code, out, err = run(capsys)

    assert stopped(exit_code, out, err) == (
        f"Upload failed: {said} 1 new, 1 already there before it stopped. "
        "Run it again to finish.\n"
    )
    # It stopped there: the files after it were not tried.
    assert len(s3.puts()) == 3
    for leak in NEVER_PRINTED:
        assert leak not in out + err, leak


@pytest.mark.parametrize(
    ("problem", "said"),
    [
        (LoginRefreshRequired(), SIGN_IN_LINE.removeprefix("Upload failed: ").strip()),
        (NoCredentialsError(), SIGN_IN_LINE.removeprefix("Upload failed: ").strip()),
        (
            MissingDependencyException(msg='You will need to pip install "botocore[crt]".'),
            "boto3 can't read the `aws login` sign-in without the awscrt package. "
            "Run `make setup`.",
        ),
        (
            EndpointConnectionError(endpoint_url=ENDPOINT),
            "Could not upload a file (EndpointConnectionError).",
        ),
    ],
    ids=["sign-in expired", "no credentials", "no awscrt", "no answer"],
)
def test_an_upload_that_fails_inside_botocore_is_one_line_with_none_of_its_text(
    s3, monkeypatch, capsys, problem, said
):
    monkeypatch.setenv("CONFIRM", "1")
    s3.breaks("PutObject", problem)

    code, out, err = run(capsys)

    assert stopped(code, out, err) == (
        f"Upload failed: {said} 0 new, 0 already there before it stopped. "
        "Run it again to finish.\n"
    )
    for leak in NEVER_PRINTED:
        assert leak not in out + err, leak


@pytest.mark.parametrize(
    ("flag", "problem", "line"),
    [
        (
            "CONFIRM",
            ProfileNotFound(profile=UPLOAD_PROFILE),
            "Upload failed: UPLOAD_PROFILE names a profile that isn't set up on this machine. "
            "See docs/runbooks/aws-setup.md.\n",
        ),
        (
            "CHECK",
            ProfileNotFound(profile=READ_PROFILE),
            "Upload failed: AWS_PROFILE names a profile that isn't set up on this machine. "
            "See docs/runbooks/aws-setup.md.\n",
        ),
        ("CONFIRM", LoginRefreshRequired(), SIGN_IN_LINE),
        ("CHECK", LoginRefreshRequired(), SIGN_IN_LINE),
    ],
    ids=["no upload profile", "no read profile", "upload signed out", "check signed out"],
)
def test_a_client_that_cannot_be_made_is_one_line(s3, monkeypatch, capsys, flag, problem, line):
    monkeypatch.setenv(flag, "1")

    def no_client(profile, region):
        raise problem

    monkeypatch.setattr(upload_export, "s3_for", no_client)

    code, out, err = run(capsys)

    assert stopped(code, out, err) == line
    for leak in NEVER_PRINTED:
        assert leak not in out + err, leak


def test_the_syncs_own_upload_still_fails_on_a_first_try_412(stubbed):
    # The uploader reads a 412 as "already there". The sync reads a first-try 412 as a
    # failure, and that is unchanged: the uploader has an upload function of its own.
    stubbed.refuses("put_object", "PreconditionFailed", 412)

    with pytest.raises(sync.SyncError) as failure:
        sync.upload(stubbed.client, BUCKET, "raw/spotify_api/x.json", b"{}")

    assert str(failure.value) == sync.ALREADY_SAVED
    source = (ROOT / "ingestion" / "export" / "upload_export.py").read_text(encoding="utf-8")
    assert "sync_recently_played.upload" not in source
    imported = [
        alias.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom) and node.module == "ingestion.api.sync_recently_played"
        for alias in node.names
    ]
    assert "upload" not in imported and "uploader" not in imported


# AC6: the guards against a wrong glob.


def test_the_guards_are_50_mb_a_file_200_files_and_1_gb_in_all():
    assert upload_export.MAX_FILE_BYTES == 50 * 1024 * 1024
    assert upload_export.MAX_FILES == 200
    assert upload_export.MAX_TOTAL_BYTES == 1024**3


def biggest_on_disk() -> int:
    return max((EXPORT / name).stat().st_size for name in NAMES)


def test_a_file_over_the_size_cap_stops_the_run_before_any_aws_call(
    s3, monkeypatch, capsys, no_real_aws
):
    monkeypatch.setenv("CONFIRM", "1")
    monkeypatch.setattr(upload_export, "MAX_FILE_BYTES", biggest_on_disk() - 1)
    read = []
    real_clean = upload_export.clean
    monkeypatch.setattr(upload_export, "clean", lambda raw: read.append(1) or real_clean(raw))

    assert stopped_before_reading(*run(capsys)) == (
        f"Upload failed: A file is over {(biggest_on_disk() - 1) // 2**20} MB. EXPORT_GLOB is "
        "probably wrong. Nothing was uploaded.\n"
    )
    assert s3.made == [] and s3.calls == []
    assert no_real_aws == []
    # Not one file was cleaned first: the sizes are read off the folder.
    assert read == []


def test_a_file_exactly_at_the_size_cap_goes_up(s3, monkeypatch, capsys):
    monkeypatch.setenv("CONFIRM", "1")
    monkeypatch.setattr(upload_export, "MAX_FILE_BYTES", biggest_on_disk())
    s3.saves(len(FILES))

    assert run(capsys)[0] == 0


def test_more_files_than_the_cap_stop_the_run_before_any_aws_call(s3, monkeypatch, capsys):
    monkeypatch.setenv("CONFIRM", "1")
    monkeypatch.setattr(upload_export, "MAX_FILES", len(FILES) - 1)

    assert stopped_before_reading(*run(capsys)) == (
        f"Upload failed: More than {len(FILES) - 1} files match. EXPORT_GLOB is probably "
        "wrong. Nothing was uploaded.\n"
    )
    assert s3.made == [] and s3.calls == []


def test_as_many_files_as_the_cap_go_up(s3, monkeypatch, capsys):
    monkeypatch.setenv("CONFIRM", "1")
    monkeypatch.setattr(upload_export, "MAX_FILES", len(FILES))
    s3.saves(len(FILES))

    assert run(capsys)[0] == 0


def test_files_over_the_total_cap_stop_the_run_before_any_aws_call(s3, monkeypatch, capsys):
    monkeypatch.setenv("CONFIRM", "1")
    on_disk = sum((EXPORT / name).stat().st_size for name in NAMES)
    monkeypatch.setattr(upload_export, "MAX_TOTAL_BYTES", on_disk - 1)

    assert stopped_before_reading(*run(capsys)) == (
        "Upload failed: The files are over 0 GB in all. EXPORT_GLOB is probably wrong. "
        "Nothing was uploaded.\n"
    )
    assert s3.made == [] and s3.calls == []


def test_files_exactly_at_the_total_cap_go_up(s3, monkeypatch, capsys):
    monkeypatch.setenv("CONFIRM", "1")
    on_disk = sum((EXPORT / name).stat().st_size for name in NAMES)
    monkeypatch.setattr(upload_export, "MAX_TOTAL_BYTES", on_disk)
    s3.saves(len(FILES))

    assert run(capsys)[0] == 0
    assert len(s3.puts()) == len(FILES)


def test_a_file_that_is_over_the_size_cap_only_once_cleaned_stops_the_run_too(
    s3, monkeypatch, capsys
):
    monkeypatch.setenv("CONFIRM", "1")
    # A number written 1E15 is four bytes in the download and eighteen written back, so
    # this file is bigger cleaned than it was on disk. It has no ip_addr to lose.
    grows = b"[" + b",".join([b'{"n":1E15}'] * biggest_on_disk()) + b"]"
    (EXPORT / BAD_FILE).write_bytes(grows)
    assert len(upload_export.clean(grows)) > len(grows) == biggest_on_disk()
    # On disk every file is inside the cap, this one exactly at it.
    monkeypatch.setattr(upload_export, "MAX_FILE_BYTES", len(grows))
    proved = []
    real_prove = upload_export.prove
    monkeypatch.setattr(
        upload_export, "prove", lambda name, *rest: proved.append(name) or real_prove(name, *rest)
    )

    assert stopped_before_reading(*run(capsys)) == (
        f"Upload failed: A file is over {len(grows) // 2**20} MB. EXPORT_GLOB is probably "
        "wrong. Nothing was uploaded.\n"
    )
    # The sizes on disk passed, so every file was cleaned and proved. Then it stopped.
    assert proved == sorted(NAMES)
    assert s3.made == [] and s3.calls == []


def test_the_guards_hold_in_a_dry_run_too(download, monkeypatch, capsys):
    monkeypatch.setattr(upload_export, "MAX_FILES", 1)

    assert stopped_before_reading(*run(capsys)).startswith("Upload failed: More than 1 files")


# AC7: the check.


def check_lines(listed: int, missing=0, extra=0, different=0, holding=0, unread=0) -> list[str]:
    lines = [
        f"Checked {PREFIX}",
        f"Files here: {len(FILES)}, in the raw zone: {listed}",
        f"Missing: {missing}, extra: {extra}, different: {different}, holding ip_addr: {holding}",
    ]
    # Said only when there is one, so a check that passes prints what it always did.
    if unread:
        lines.append(f"Not read: {unread} (over 50 MB, so not looked in for ip_addr)")
    return lines


CHECK_PASSED = (
    "Check passed: every file is there, byte for byte as cleaned here, and none holds ip_addr."
)
CHECK_FAILED = (
    "Check failed: The raw zone's copy is not the cleaned export. The counts above say how.\n"
)


def test_check_passes_when_every_object_is_the_cleaned_file_byte_for_byte(s3, monkeypatch, capsys):
    monkeypatch.setenv("CHECK", "1")
    s3.holds(in_the_bucket())

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines() == [*REAL_REPORT, *check_lines(len(FILES)), CHECK_PASSED]
    # It read with the read profile, and only listed and downloaded.
    assert s3.made == [(READ_PROFILE, REGION)]
    assert s3.operations() == ["ListObjectsV2"] + ["GetObject"] * len(FILES)
    assert [params["Key"] for op, params in s3.calls if op == "GetObject"] == sorted(
        in_the_bucket()
    )


def test_check_fails_when_an_object_is_missing(s3, monkeypatch, capsys):
    monkeypatch.setenv("CHECK", "1")
    objects = in_the_bucket()
    del objects[PREFIX + NAMES[2]]
    s3.holds(objects)

    code, out, err = run(capsys)

    assert stopped(code, out, err) == CHECK_FAILED
    assert out.splitlines() == [*REAL_REPORT, *check_lines(len(FILES) - 1, missing=1)]


@pytest.mark.parametrize(
    "key",
    [
        PREFIX + "Streaming_History_Video_2030.json",
        PREFIX + "Streaming_History_Audio_1999.json",
        PREFIX + "nested/" + NAMES[0],
        PREFIX,
    ],
    ids=["a video file", "an audio file not here", "a file in a folder below", "a folder marker"],
)
def test_check_fails_when_the_folder_holds_an_extra_object(s3, monkeypatch, capsys, key):
    monkeypatch.setenv("CHECK", "1")
    objects = {**in_the_bucket(), key: b"[]"}
    # The extra one is downloaded too, to be read for ip_addr.
    s3.holds(objects, fetched=sorted(objects))

    code, out, err = run(capsys)

    assert stopped(code, out, err) == CHECK_FAILED
    assert out.splitlines() == [*REAL_REPORT, *check_lines(len(FILES) + 1, extra=1)]
    assert s3.operations() == ["ListObjectsV2"] + ["GetObject"] * (len(FILES) + 1)


@pytest.mark.parametrize("field", ["ip_addr", "IP_ADDR"])
def test_check_reads_an_extra_object_and_counts_it_when_it_holds_ip_addr(
    s3, monkeypatch, capsys, field
):
    monkeypatch.setenv("CHECK", "1")
    extra = PREFIX + "Streaming_History_Audio_1999.json"
    held = json.dumps([{"ts": "1999-01-01T00:00:00Z", field: "192.0.2.1"}]).encode()
    objects = {**in_the_bucket(), extra: held}
    s3.holds(objects, fetched=sorted(objects))

    code, out, err = run(capsys)

    assert stopped(code, out, err) == CHECK_FAILED
    assert out.splitlines() == [*REAL_REPORT, *check_lines(len(FILES) + 1, extra=1, holding=1)]
    assert extra in [params["Key"] for op, params in s3.calls if op == "GetObject"]


@pytest.mark.parametrize(
    "change",
    [
        lambda body: body + b"\n",
        lambda body: body[:-2] + b" ]",
        lambda body: body.replace(b"Fake", b"Fork", 1),
        lambda body: b"",
    ],
    ids=["a newline more", "the same size", "a letter changed", "empty"],
)
def test_check_fails_when_an_object_is_different(s3, monkeypatch, capsys, change):
    monkeypatch.setenv("CHECK", "1")
    objects = in_the_bucket()
    objects[PREFIX + NAMES[3]] = change(objects[PREFIX + NAMES[3]])
    assert objects != in_the_bucket()
    s3.holds(objects)

    code, out, err = run(capsys)

    assert stopped(code, out, err) == CHECK_FAILED
    assert out.splitlines() == [*REAL_REPORT, *check_lines(len(FILES), different=1)]


def test_check_fails_when_an_object_holds_ip_addr(s3, monkeypatch, capsys):
    monkeypatch.setenv("CHECK", "1")
    objects = in_the_bucket()
    # The file as it was downloaded, never cleaned.
    objects[PREFIX + NAMES[0]] = (EXPORT / NAMES[0]).read_bytes()
    s3.holds(objects)

    code, out, err = run(capsys)

    assert stopped(code, out, err) == CHECK_FAILED
    assert out.splitlines() == [*REAL_REPORT, *check_lines(len(FILES), different=1, holding=1)]


def test_check_counts_an_object_holding_ip_addr_in_another_case(s3, monkeypatch, capsys):
    monkeypatch.setenv("CHECK", "1")
    objects = in_the_bucket()
    key = PREFIX + NAMES[0]
    objects[key] = objects[key].replace(b'{"ts"', b'{"IP_ADDR":"192.0.2.1","ts"', 1)
    assert b"IP_ADDR" in objects[key] and b"ip_addr" not in objects[key]
    s3.holds(objects)

    code, out, err = run(capsys)

    assert stopped(code, out, err) == CHECK_FAILED
    assert out.splitlines() == [*REAL_REPORT, *check_lines(len(FILES), different=1, holding=1)]


def test_check_counts_each_thing_wrong(s3, monkeypatch, capsys):
    monkeypatch.setenv("CHECK", "1")
    objects = in_the_bucket()
    del objects[PREFIX + NAMES[0]]
    del objects[PREFIX + NAMES[1]]
    objects[PREFIX + NAMES[2]] = (EXPORT / NAMES[2]).read_bytes()
    objects[PREFIX + NAMES[3]] += b" "
    objects[PREFIX + "other.json"] = b"[]"
    # Every object that is there is downloaded, the extra one too.
    s3.holds(objects, fetched=sorted(objects))

    code, out, err = run(capsys)

    assert stopped(code, out, err) == CHECK_FAILED
    assert out.splitlines()[len(REAL_REPORT) :] == check_lines(
        len(FILES) - 1, missing=2, extra=1, different=2, holding=1
    )


def test_check_on_an_empty_folder_says_every_file_is_missing(s3, monkeypatch, capsys):
    monkeypatch.setenv("CHECK", "1")
    s3.lists([])

    code, out, err = run(capsys)

    assert stopped(code, out, err) == CHECK_FAILED
    assert out.splitlines()[len(REAL_REPORT) :] == check_lines(0, missing=len(FILES))


def test_check_reads_every_page_of_the_listing(s3, monkeypatch, capsys):
    monkeypatch.setenv("CHECK", "1")
    objects = sorted(in_the_bucket().items())
    s3.lists(
        [(key, len(body)) for key, body in objects[:2]],
        [(key, len(body)) for key, body in objects[2:]],
    )
    for key, body in objects:
        s3.gives(key, body)

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[-1] == CHECK_PASSED


def test_check_does_not_download_an_object_over_the_size_cap(s3, monkeypatch, capsys):
    monkeypatch.setenv("CHECK", "1")
    objects = in_the_bucket()
    big = PREFIX + sorted(NAMES)[0]
    s3.lists(
        [(key, upload_export.MAX_FILE_BYTES + 1 if key == big else len(body))
         for key, body in objects.items()]
    )
    for key in sorted(objects):
        if key != big:
            s3.gives(key, objects[key])

    code, out, err = run(capsys)

    assert stopped(code, out, err) == CHECK_FAILED
    # Not the cleaned file, which is inside the cap. And the check says it was not read.
    assert out.splitlines()[len(REAL_REPORT) :] == check_lines(len(FILES), different=1, unread=1)
    assert big not in [params["Key"] for op, params in s3.calls if op == "GetObject"]


def test_check_does_not_download_an_extra_object_over_the_size_cap_and_says_so(
    s3, monkeypatch, capsys
):
    monkeypatch.setenv("CHECK", "1")
    objects = in_the_bucket()
    big = PREFIX + "Streaming_History_Audio_1999.json"
    s3.lists(
        [
            (big, upload_export.MAX_FILE_BYTES + 1),
            *[(key, len(body)) for key, body in objects.items()],
        ]
    )
    for key in sorted(objects):
        s3.gives(key, objects[key])

    code, out, err = run(capsys)

    assert stopped(code, out, err) == CHECK_FAILED
    assert out.splitlines()[len(REAL_REPORT) :] == check_lines(len(FILES) + 1, extra=1, unread=1)
    assert s3.operations() == ["ListObjectsV2"] + ["GetObject"] * len(FILES)


def test_check_downloads_an_object_exactly_at_the_size_cap(s3, monkeypatch, capsys):
    monkeypatch.setenv("CHECK", "1")
    objects = in_the_bucket()
    at_the_cap = PREFIX + sorted(NAMES)[0]
    # The listing gives the cap itself as one object's size. It is downloaded all the same.
    s3.lists(
        [
            (key, upload_export.MAX_FILE_BYTES if key == at_the_cap else len(body))
            for key, body in objects.items()
        ]
    )
    for key in sorted(objects):
        s3.gives(key, objects[key])

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[len(REAL_REPORT) :] == [*check_lines(len(FILES)), CHECK_PASSED]


@pytest.mark.parametrize("missing", ["RAW_BUCKET", "AWS_REGION", "AWS_PROFILE"])
def test_a_check_with_a_setting_missing_stops_before_any_client_is_made(
    s3, monkeypatch, capsys, missing
):
    monkeypatch.setenv("CHECK", "1")
    monkeypatch.delenv(missing)

    assert stopped_before_reading(*run(capsys)) == (
        f"Upload failed: {missing} is not set. Fill it in .env (see docs/runbooks/aws-setup.md).\n"
    )
    # The upload profile being set is no way in: the check reads with the read profile.
    assert s3.made == []


@pytest.mark.parametrize("operation", ["list_objects_v2", "get_object"])
@pytest.mark.parametrize(
    ("code", "status", "line"),
    [
        ("AccessDenied", 403, "Upload failed: Could not read the bucket (AccessDenied).\n"),
        ("NoSuchKey", 404, "Upload failed: Could not read the bucket (NoSuchKey).\n"),
        ("ExpiredToken", 400, SIGN_IN_LINE),
    ],
)
def test_a_check_aws_refuses_prints_its_short_code_only(
    s3, monkeypatch, capsys, operation, code, status, line
):
    monkeypatch.setenv("CHECK", "1")
    if operation == "get_object":
        s3.lists([(key, len(body)) for key, body in in_the_bucket().items()])
    s3.refuses(operation, code, status)

    exit_code, out, err = run(capsys)

    assert stopped(exit_code, out, err) == line
    assert CHECK_PASSED not in out
    for leak in NEVER_PRINTED:
        assert leak not in out + err, leak


def test_check_never_writes_to_the_bucket_or_to_this_machine(s3, monkeypatch, capsys):
    monkeypatch.setenv("CHECK", "1")
    s3.holds(in_the_bucket())
    before = tree(Path("."))

    assert run(capsys)[0] == 0

    assert "PutObject" not in s3.operations()
    assert tree(Path(".")) == before


# AC8: FAKE=1.


def with_real_settings_too(monkeypatch) -> None:
    """Every real setting, as .env would give them. A fake run must use none of them."""
    with_the_buckets_settings(monkeypatch)
    monkeypatch.setenv("EXPORT_GLOB", str(EXPORT / "Streaming_History_Audio_*.json"))
    monkeypatch.setenv("EXPORT_DELIVERED", DELIVERED)
    monkeypatch.setenv("RAW_ROOT", "data/raw")


def test_fake_1_dry_run_reads_the_fake_download_under_the_generators_date(
    fake_download, download, monkeypatch, capsys, no_real_aws
):
    with_real_settings_too(monkeypatch)
    monkeypatch.setenv("FAKE", "1")

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert fake_export.FAKE_DELIVERED == date(2026, 11, 20)
    assert out.splitlines() == [
        "The fake export, delivered 2026-11-20",
        f"Files to upload: {len(FILES)}",
        "Files left out: 0",
        f"Total size after cleaning: {TOTAL / 2**20:.2f} MB ({TOTAL:,} bytes)",
        "Estimated cost: under US$0.01 a month to store, at US$0.025 per GB a month",
        "Destination: data/fake/raw/spotify_export/streaming_history/delivered=2026-11-20/",
        f"Rows: {len(RECORDS)}",
        f"Date range (UTC): {RECORDS[0]['ts']} to {RECORDS[-1]['ts']}",
        "Dry run: nothing was uploaded. To upload, run `make upload FAKE=1 CONFIRM=1`.",
    ]
    assert not FAKE_RAW.exists()
    assert no_real_aws == []


def test_fake_1_confirm_lands_the_cleaned_files_in_the_fake_raw_zone_and_never_reaches_aws(
    fake_download, download, monkeypatch, capsys, no_real_aws
):
    with_real_settings_too(monkeypatch)
    monkeypatch.setenv("FAKE", "1")
    monkeypatch.setenv("CONFIRM", "1")
    real_download = tree(EXPORT)

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert no_real_aws == []
    landed = {name: body for name, (body, _) in tree(FAKE_RAW).items()}
    assert landed == {
        f"spotify_export/streaming_history/delivered=2026-11-20/{name}": body
        for name, body in CLEANED.items()
    }
    for body in landed.values():
        assert b"ip_addr" not in body
    assert out.splitlines() == [
        *FAKE_REPORT,
        *[f"  new: {name}" for name in sorted(NAMES)],
        f"Landed: {len(FILES)} new, 0 already there.",
        "To check it, run `make upload FAKE=1 CHECK=1`.",
    ]
    # The real download beside it was not read into the fake zone, or touched.
    assert tree(EXPORT) == real_download
    assert not Path("data/raw").exists()


def test_the_fake_raw_zone_is_write_once_a_name_there_is_counted_and_left_alone(
    fake_download, monkeypatch, capsys
):
    monkeypatch.setenv("FAKE", "1")
    monkeypatch.setenv("CONFIRM", "1")
    assert run(capsys)[0] == 0
    # One file is taken away, and one is changed by hand.
    order = sorted(NAMES)
    (FAKE_FOLDER / order[0]).unlink()
    (FAKE_FOLDER / order[1]).write_bytes(b"[]")
    before = tree(FAKE_FOLDER)

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[len(FAKE_REPORT) :] == [
        f"  new: {order[0]}",
        *[f"  already there: {name}" for name in order[1:]],
        f"Landed: 1 new, {len(FILES) - 1} already there.",
        "To check it, run `make upload FAKE=1 CHECK=1`.",
    ]
    after = tree(FAKE_FOLDER)
    assert after[order[0]][0] == CLEANED[order[0]]
    # Every file that was there is the same bytes, written when it was: not overwritten.
    assert {name: after[name] for name in before} == before
    assert after[order[1]][0] == b"[]"
    assert not list(FAKE_RAW.rglob("*.partial"))


def test_fake_1_check_passes_on_what_a_fake_upload_landed_and_fails_once_it_is_changed(
    fake_download, monkeypatch, capsys, no_real_aws
):
    monkeypatch.setenv("FAKE", "1")
    monkeypatch.setenv("CONFIRM", "1")
    assert run(capsys)[0] == 0
    monkeypatch.delenv("CONFIRM")
    monkeypatch.setenv("CHECK", "1")
    where = "data/fake/raw/spotify_export/streaming_history/delivered=2026-11-20/"

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines() == [
        *FAKE_REPORT,
        f"Checked {where}",
        f"Files here: {len(FILES)}, in the raw zone: {len(FILES)}",
        "Missing: 0, extra: 0, different: 0, holding ip_addr: 0",
        CHECK_PASSED,
    ]

    (FAKE_FOLDER / NAMES[0]).write_bytes((FAKE_DOWNLOAD / NAMES[0]).read_bytes())
    (FAKE_FOLDER / NAMES[1]).unlink()
    (FAKE_FOLDER / "left_over.json").write_text("[]")

    code, out, err = run(capsys)

    assert stopped(code, out, err) == CHECK_FAILED
    assert out.splitlines()[-1] == "Missing: 1, extra: 1, different: 1, holding ip_addr: 1"
    assert no_real_aws == []


def test_fake_1_check_with_every_real_setting_there_reads_the_fake_raw_zone_and_never_reaches_aws(
    fake_download, download, monkeypatch, capsys, no_real_aws
):
    with_real_settings_too(monkeypatch)
    monkeypatch.setenv("FAKE", "1")
    monkeypatch.setenv("CONFIRM", "1")
    assert run(capsys)[0] == 0
    monkeypatch.delenv("CONFIRM")
    monkeypatch.setenv("CHECK", "1")

    code, out, err = run(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines() == [
        *FAKE_REPORT,
        f"Checked {FAKE_FOLDER.as_posix()}/",
        f"Files here: {len(FILES)}, in the raw zone: {len(FILES)}",
        "Missing: 0, extra: 0, different: 0, holding ip_addr: 0",
        CHECK_PASSED,
    ]
    # The bucket, its region and both profiles were there to use, and no client was made.
    assert no_real_aws == []


def test_a_file_the_fake_raw_zone_cannot_save_is_one_line_with_no_path(
    fake_download, monkeypatch, capsys
):
    monkeypatch.setenv("FAKE", "1")
    monkeypatch.setenv("CONFIRM", "1")
    write_bytes = Path.write_bytes

    def full_disk(path, data):
        if path.name.endswith(".partial"):
            # As the system words it, with the file's full path in the error's text.
            raise OSError(28, "No space left on device", str(path.resolve()))
        return write_bytes(path, data)

    monkeypatch.setattr(Path, "write_bytes", full_disk)

    code, out, err = run(capsys)

    assert stopped(code, out, err) == (
        "Upload failed: Could not save a file (OSError). 0 new, 0 already there before it "
        "stopped. Run it again to finish.\n"
    )
    assert out.splitlines() == FAKE_REPORT
    assert str(fake_download.resolve()) not in out + err
    # Nothing landed, and no half-written file was left behind.
    assert [path for path in FAKE_RAW.rglob("*") if path.is_file()] == []


def test_fake_1_check_before_any_fake_upload_says_every_file_is_missing(
    fake_download, monkeypatch, capsys
):
    monkeypatch.setenv("FAKE", "1")
    monkeypatch.setenv("CHECK", "1")

    code, out, err = run(capsys)

    assert stopped(code, out, err) == CHECK_FAILED
    assert out.splitlines()[-1] == (
        f"Missing: {len(FILES)}, extra: 0, different: 0, holding ip_addr: 0"
    )


def test_fake_1_with_no_fake_download_says_to_run_make_fake(folder, monkeypatch, capsys):
    monkeypatch.setenv("FAKE", "1")

    assert stopped_before_reading(*run(capsys)) == (
        "Upload failed: No fake export in data/fake/export. Run `make fake` first.\n"
    )


@pytest.mark.parametrize("where", ["data/fake/export", "data/FAKE/export"])
def test_a_real_run_on_files_in_the_fake_zone_is_refused(
    fake_download, monkeypatch, capsys, where
):
    # The fake export must never land in the real bucket: objects there can't be removed.
    with_the_buckets_settings(monkeypatch)
    monkeypatch.setenv("CONFIRM", "1")
    monkeypatch.setenv("EXPORT_DELIVERED", DELIVERED)
    monkeypatch.setenv("EXPORT_GLOB", f"{where}/Streaming_History_Audio_*.json")
    if not Path(where).exists():
        pytest.skip("this machine's folders tell data/FAKE from data/fake")

    assert stopped_before_reading(*run(capsys)) == (
        "Upload failed: EXPORT_GLOB points into data/fake. The fake export can't go in the "
        "real bucket: run `make upload FAKE=1` for it.\n"
    )


def test_a_real_run_on_a_link_into_the_fake_zone_is_refused(
    fake_download, download, monkeypatch, capsys
):
    (EXPORT / NAMES[0]).unlink()
    (EXPORT / NAMES[0]).symlink_to((FAKE_DOWNLOAD / NAMES[0]).resolve())

    assert stopped_before_reading(*run(capsys)).startswith(
        "Upload failed: EXPORT_GLOB points into data/fake."
    )


def test_a_fake_run_on_a_link_to_the_real_download_is_refused(
    fake_download, download, monkeypatch, capsys
):
    # Real records would land in the fake raw zone, which CI and the tests read.
    monkeypatch.setenv("FAKE", "1")
    monkeypatch.setenv("CONFIRM", "1")
    (FAKE_DOWNLOAD / NAMES[0]).unlink()
    (FAKE_DOWNLOAD / NAMES[0]).symlink_to((EXPORT / NAMES[0]).resolve())

    assert stopped_before_reading(*run(capsys)) == (
        "Upload failed: The fake export and the fake raw zone must be folders inside "
        "data/fake, not links out of it.\n"
    )
    assert not FAKE_RAW.exists()


@pytest.mark.parametrize("linked", ["data/fake/export", "data/fake/raw", "data/fake"])
def test_a_fake_run_through_a_folder_that_is_a_link_out_of_the_fake_zone_is_refused(
    folder, monkeypatch, capsys, linked
):
    monkeypatch.setenv("FAKE", "1")
    monkeypatch.setenv("CONFIRM", "1")
    elsewhere = folder / "elsewhere"
    if linked == "data/fake/export":
        fake_export.write_export(elsewhere, FILES)
    else:
        fake_export.write_export(FAKE_DOWNLOAD, FILES)
        elsewhere.mkdir()
    if linked == "data/fake":
        Path("data/fake").rename(folder / "moved")
        elsewhere = folder / "moved"
    Path(linked).parent.mkdir(parents=True, exist_ok=True)
    Path(linked).symlink_to(elsewhere, target_is_directory=True)
    before = tree(elsewhere)

    assert stopped_before_reading(*run(capsys)) == (
        "Upload failed: The fake export and the fake raw zone must be folders inside "
        "data/fake, not links out of it.\n"
    )
    assert tree(elsewhere) == before


def test_real_and_fake_are_kept_apart_by_the_loaders_own_rule():
    # Reused, not rewritten: the same function says what is in the fake zone, the same
    # one reads a flag, and the fake raw zone is the one the loader reads.
    source = (ROOT / "ingestion" / "export" / "upload_export.py").read_text(encoding="utf-8")
    tree_ = ast.parse(source)
    from_the_loader = {
        module: {
            node.attr
            for node in ast.walk(tree_)
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == module
        }
        for module in ("zones", "raw_bucket")
    }
    assert {"in_fake_zone", "read_flag"} <= from_the_loader["zones"]
    assert {"require_aws", "aws_errors"} <= from_the_loader["raw_bucket"]
    defined = {node.name for node in ast.walk(tree_) if isinstance(node, ast.FunctionDef)}
    assert not defined & {"in_fake_zone", "read_flag", "require_aws", "aws_errors", "folded"}
    assert upload_export.FAKE_RAW_ROOT is make_fake.FAKE_RAW_ROOT is make_load.FAKE_RAW_ROOT
    assert make_load.FAKE_RAW_ROOT is zones.FAKE_RAW_ROOT
    # The top-up's own lines for a sign-in and a profile still say what they said.
    assert raw_bucket.SIGN_IN == (
        "The AWS sign-in has expired or is missing. Run `aws login --profile backtrack-admin`, "
        "then `make load` again. `make load OFFLINE=1` loads the copy already here."
    )
    assert raw_bucket.NO_PROFILE == (
        "AWS_PROFILE names a profile that isn't set up on this machine. "
        "See docs/runbooks/aws-setup.md."
    )


# AC9: nothing about plays goes anywhere but my terminal.


@pytest.mark.parametrize("variable", sync.NOT_MY_LAPTOP)
@pytest.mark.parametrize("flag", [None, "CONFIRM", "CHECK"])
def test_a_real_run_anywhere_but_my_laptop_is_refused_before_a_file_is_read(
    s3, monkeypatch, capsys, variable, flag
):
    assert sync.NOT_MY_LAPTOP == ("CI", "GITHUB_ACTIONS", "AWS_LAMBDA_FUNCTION_NAME")
    monkeypatch.setenv(variable, "true")
    if flag:
        monkeypatch.setenv(flag, "1")
    monkeypatch.setattr(
        upload_export, "clean", lambda raw: pytest.fail("a file was read off my laptop")
    )

    line = stopped_before_reading(*run(capsys))

    assert line == (
        "Upload failed: The real export is read on my laptop only, never in CI or a Lambda "
        "function. `make upload FAKE=1` works anywhere.\n"
    )
    assert s3.made == [] and s3.calls == []


def test_a_fake_run_works_in_ci(fake_download, monkeypatch, capsys):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("FAKE", "1")
    monkeypatch.setenv("CONFIRM", "1")

    assert run(capsys)[0] == 0


def test_a_failure_says_nothing_of_what_the_files_hold(download, monkeypatch, capsys):
    monkeypatch.setattr(upload_export, "clean", leaves_ip_addr_in)

    line = stopped_before_reading(*run(capsys))

    for record in RECORDS[:50]:
        for value in (record["ts"], record["ip_addr"], record["master_metadata_track_name"]):
            assert value is None or str(value) not in line
    assert str(len(RECORDS)) not in line


def test_an_unexpected_error_is_one_line_naming_its_kind_and_never_its_text(
    download, monkeypatch, capsys
):
    monkeypatch.setenv("CI", "true")  # so no frames are printed either
    monkeypatch.setenv("FAKE", "1")
    fake_export.write_export(FAKE_DOWNLOAD, FILES)

    def broken(raw):
        raise RuntimeError(f"a play: {RECORDS[0]['master_metadata_track_name']}")

    monkeypatch.setattr(upload_export, "clean", broken)

    code, out, err = run(capsys)

    assert (code, out) == (1, "")
    assert err == "Upload failed: unexpected RuntimeError.\n"


def test_on_my_laptop_an_unexpected_error_also_says_where_and_still_not_its_text(
    download, monkeypatch, capsys
):
    def broken(raw):
        raise RuntimeError(f"a play: {RECORDS[0]['master_metadata_track_name']}")

    monkeypatch.setattr(upload_export, "clean", broken)

    code, out, err = run(capsys)

    assert (code, out) == (1, "")
    assert err.startswith(sync.WHERE)
    assert err.endswith("Upload failed: unexpected RuntimeError.\n")
    # The frames are lines of code, read from the source files. The error's own text,
    # the one part made at run time, is not among them.
    assert str(RECORDS[0]["master_metadata_track_name"]) not in err


def test_the_uploader_keeps_no_log_and_writes_only_through_the_fake_raw_zones_save():
    source = (ROOT / "ingestion" / "export" / "upload_export.py").read_text(encoding="utf-8")
    tree_ = ast.parse(source)

    imported = set()
    for node in ast.walk(tree_):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert not imported & {"logging", "requests", "urllib", "http", "socket", "subprocess"}
    used = {node.attr for node in ast.walk(tree_) if isinstance(node, ast.Attribute)}
    assert not used & {"write_text", "set_stream_logger", "set_file_logger", "getLogger"}
    # One place writes a file: the save that lands a cleaned file in a local raw zone.
    assert source.count(".write_bytes(") == 1
    assert "open(" not in source


def test_the_uploader_is_not_in_the_lambda_zip_and_nothing_in_it_imports_the_uploader():
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    sources = re.search(r"^LAMBDA_SOURCES := (.*\\\n.*)$", makefile, re.MULTILINE).group(1)

    assert sources.replace("\\\n", " ").split() == [
        "ingestion/__init__.py",
        "ingestion/raw_zone.py",
        "ingestion/api/__init__.py",
        "ingestion/api/auth.py",
        "ingestion/api/lambda_handler.py",
        "ingestion/api/sync_recently_played.py",
    ]
    for name in sources.replace("\\\n", " ").split():
        assert "upload_export" not in (ROOT / name).read_text(encoding="utf-8"), name


# `make upload`, and what `make fake` lands.


def make_upload(folder: Path, *arguments: str) -> str:
    """Run `make upload` with a stand-in Python that prints what it was given."""
    (folder / "Makefile").write_text((ROOT / "Makefile").read_text())
    stand_in = folder / "python"
    stand_in.write_text(
        "#!/bin/sh\n"
        'echo "$* FAKE=${FAKE:-unset} CONFIRM=${CONFIRM:-unset} CHECK=${CHECK:-unset} '
        'EXPORT_DELIVERED=${EXPORT_DELIVERED:-unset} UPLOAD_PROFILE=${UPLOAD_PROFILE:-unset}"\n'
    )
    stand_in.chmod(0o755)
    result = subprocess.run(
        ["make", "-s", "--no-print-directory", "upload", "PY=./python", *arguments],
        cwd=folder,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        check=True,
    )
    return result.stdout.strip()


def test_make_upload_runs_the_uploader_dry_with_the_settings_in_env(tmp_path):
    (tmp_path / ".env").write_text("EXPORT_DELIVERED=2031-02-03\nUPLOAD_PROFILE=some-profile\n")

    assert make_upload(tmp_path) == (
        "-m ingestion.export.upload_export FAKE=unset CONFIRM=unset CHECK=unset "
        "EXPORT_DELIVERED=2031-02-03 UPLOAD_PROFILE=some-profile"
    )


@pytest.mark.parametrize(
    ("arguments", "said"),
    [
        (["CONFIRM=1"], "FAKE=unset CONFIRM=1 CHECK=unset"),
        (["CHECK=1"], "FAKE=unset CONFIRM=unset CHECK=1"),
        (["FAKE=1"], "FAKE=1 CONFIRM=unset CHECK=unset"),
        (["FAKE=1", "CONFIRM=1"], "FAKE=1 CONFIRM=1 CHECK=unset"),
    ],
)
def test_the_flags_on_the_command_line_reach_the_uploader(tmp_path, arguments, said):
    assert make_upload(tmp_path, *arguments) == (
        f"-m ingestion.export.upload_export {said} EXPORT_DELIVERED=unset UPLOAD_PROFILE=unset"
    )


def test_upload_is_a_phony_target_with_help_text_that_says_it_is_dry_by_default():
    makefile = (ROOT / "Makefile").read_text().splitlines()

    (phony,) = [line for line in makefile if line.startswith(".PHONY:")]
    assert "upload" in phony.split()
    (target,) = [line for line in makefile if line.startswith("upload:")]
    assert "## " in target
    assert "dry run" in target
    assert makefile[makefile.index(target) + 1] == "\t$(PY) -m ingestion.export.upload_export"
    comment = []
    for line in reversed(makefile[: makefile.index(target)]):
        if not line.startswith("#"):
            break
        comment.insert(0, line)
    said = " ".join(line.lstrip("# ") for line in comment)
    for phrase in ("make upload CONFIRM=1", "make upload CHECK=1", "FAKE=1", "EXPORT_DELIVERED"):
        assert phrase in said, phrase


def test_run_as_a_program_with_nothing_set_it_prints_one_line_and_no_traceback(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "ingestion.export.upload_export"],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.startswith("Upload failed: EXPORT_DELIVERED is not set.")
    assert result.stderr.count("\n") == 1
