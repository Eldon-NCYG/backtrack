"""Tests for the export's part of `make load`: a delivery's files into raw.plays_export.

Invented records only. Each test builds its raw zone in a temporary folder from the fake
generators and runs the loader there. A "real" zone here is real in its settings and
nothing else: its files are the generators', standing in data/raw.

None can reach AWS. The top-up's tests hand the loader a real boto3 client whose calls
are answered by botocore's Stubber, and a test that asks for a client any other way fails.
"""

import ast
import dataclasses
import io
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import boto3
import botocore.session
import duckdb
import pytest
from botocore.exceptions import EndpointConnectionError
from botocore.response import StreamingBody
from botocore.stub import Stubber

from ingestion import fake as make_fake
from ingestion import load as make_load
from ingestion import raw_bucket, zones
from ingestion.api import fake_api, load_api
from ingestion.api.sync_recently_played import MAX_BYTES
from ingestion.export import fake_export, load_export, upload_export
from ingestion.raw_zone import EXPORT_DIR, S3_ROOT, export_path, playlist_path

ROOT = Path(__file__).resolve().parents[1]
FAKE_WAREHOUSE = Path("data/fake/listening.duckdb")
REAL_WAREHOUSE = Path("data/listening.duckdb")
REAL_RAW_ROOT = Path("data/raw")

# The default fake week and its export, built once: (file name, records) pairs.
WEEK = fake_api.build_responses(seed=1, days=7)
FILES = fake_export.build_export(1, WEEK)
RECORDS = [record for _, records in FILES for record in records]

# An invented delivery, and an invented one from before it.
DELIVERED = date(2031, 2, 3)
OLDER = date(2030, 1, 15)
TS = "%Y-%m-%dT%H:%M:%SZ"
MB = 1024 * 1024

BUCKET = "test-raw-zone"
REGION = "ap-southeast-2"
PROFILE = "test-read-profile"
API_PREFIX = "raw/spotify_api/"
EXPORT_PREFIX = "raw/spotify_export/"
# The kind of text AWS puts in an error message. None of it may be printed.
AWS_MESSAGE = (
    "User: arn:aws:sts::000000000000:assumed-role/test-read/laptop is not authorized to "
    f"perform: s3:ListBucket on resource: arn:aws:s3:::{BUCKET}"
)
NEVER_PRINTED = (BUCKET, PROFILE, "arn:aws", "000000000000", "not authorized", "amazonaws")

NO_BUCKET = "No RAW_BUCKET set: loading the local copy only."
OFFLINE = "Top-up skipped (OFFLINE=1): loading the local copy as it is."
NO_EXPORT = "No export in the raw zone yet: raw.plays_export is empty."
NO_TRACKS = "No track answers in the raw zone yet: raw.tracks is empty."
API_UP_TO_DATE = "Top-up: 30 files in the bucket, 30 already here, 0 fetched."
OUTSIDE_LINE = (
    "Load failed: The bucket holds a key outside the raw zone's layout. Nothing was fetched.\n"
)
NOT_AUDIO_LINE = (
    "Load failed: The bucket holds a .json file in the export's folders that is not an "
    "audio file of a delivery. Nothing was fetched.\n"
)
TOO_BIG_LINE = (
    "Load failed: A file of the export in the bucket is over 50 MB. Nothing was fetched.\n"
)

# The table's columns, in order, with DuckDB's names for their types.
COLUMNS = [
    ("user_id", "INTEGER"),
    ("delivery_date", "DATE"),
    ("position", "INTEGER"),
    ("ts", "TIMESTAMP WITH TIME ZONE"),
    ("track_uri", "VARCHAR"),
    ("record", "JSON"),
    ("source_file", "VARCHAR"),
    ("loaded_at", "TIMESTAMP WITH TIME ZONE"),
]


def minus_ip(records: list[dict]) -> list[dict]:
    """The records with `ip_addr` taken off each, worked out apart from the uploader."""
    return [{key: value for key, value in record.items() if key != "ip_addr"} for record in records]


def as_text(records: list[dict]) -> bytes:
    """A file's bytes as the raw zone holds them: compact JSON, text that isn't ASCII kept."""
    return json.dumps(records, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def source_file(delivered: date, name: str) -> str:
    """Where an export file sits inside a raw zone, as `source_file` gives it."""
    return export_path(Path(), delivered, name).as_posix()


def land(root: Path, delivered: date = DELIVERED, files=FILES) -> None:
    """Write a delivery into a raw zone as the uploader lands it: cleaned, under its date."""
    for name, records in files:
        path = export_path(root, delivered, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(as_text(minus_ip(records)))


def as_instant(ts) -> datetime | None:
    """The instant a `ts` names, or None when it is missing or can't be read."""
    try:
        return datetime.strptime(ts, TS).replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return None


def expected_rows(delivered: date, files, user_id: int = 1) -> list[tuple]:
    """The rows a delivery must give, worked out here from the generator's records."""
    rows = []
    for name, records in sorted(files):
        for position, record in enumerate(minus_ip(records)):
            rows.append(
                (
                    user_id,
                    delivered,
                    position,
                    as_instant(record.get("ts")),
                    record.get("spotify_track_uri"),
                    list(record.items()),
                    source_file(delivered, name),
                )
            )
    return rows


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """An empty folder to run in, with none of .env's settings: `make test` passes them on."""
    monkeypatch.chdir(tmp_path)
    for name in (
        "FAKE",
        "RAW_ROOT",
        "WAREHOUSE",
        "USER_ID",
        "RAW_BUCKET",
        "AWS_REGION",
        "AWS_PROFILE",
        "OFFLINE",
    ):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture(autouse=True)
def no_real_aws(request, monkeypatch):
    """No test here can reach AWS: making an AWS client, by any route, fails the test.

    The loader's own way to a client and boto3's are all replaced. The top-up's tests
    swap in a stubbed client (the `bucket` fixture). Gives the routes a client was asked
    for by, which stays empty.
    """
    # The stubbed client is a real boto3 one, so it is built first, while boto3 still can.
    if "stubbed_s3" in request.fixturenames:
        request.getfixturevalue("stubbed_s3")
    asked: list[str] = []

    def refuse(route: str):
        def refused(*args, **kwargs):
            asked.append(route)
            raise AssertionError(f"a test made an AWS client ({route})")

        return refused

    monkeypatch.setattr(make_load, "s3_client", refuse("make_load.s3_client"))
    monkeypatch.setattr(upload_export, "s3_for", refuse("upload_export.s3_for"))
    monkeypatch.setattr(boto3, "client", refuse("boto3.client"))
    monkeypatch.setattr(boto3, "resource", refuse("boto3.resource"))
    monkeypatch.setattr(boto3, "Session", refuse("boto3.Session"))
    monkeypatch.setattr(
        botocore.session.Session, "create_client", refuse("botocore's create_client")
    )
    yield asked
    # The loader turns any error into one line, so the check is made here too.
    assert asked == [], "a test made an AWS client"


@pytest.fixture
def fake_zone(folder, monkeypatch, capsys):
    """The fake raw zone as `make fake` leaves it: the API's week and the cleaned export."""
    monkeypatch.setattr(sys, "argv", ["fake"])
    make_fake.main()
    capsys.readouterr()
    return folder


@pytest.fixture
def real_zone(folder, monkeypatch):
    """A real zone's settings, with fake plays standing in for real ones in data/raw.

    It holds API files and no export: a test lands the delivery it needs.
    """
    fake_api.write_responses(REAL_RAW_ROOT, WEEK[:30])
    monkeypatch.setenv("RAW_ROOT", str(REAL_RAW_ROOT))
    monkeypatch.setenv("WAREHOUSE", str(REAL_WAREHOUSE))
    return folder


def load(capsys) -> tuple[int, str, str]:
    """Run the loader as `make load` does. Returns the exit code, stdout and stderr."""
    try:
        make_load.main()
        code = 0
    except SystemExit as stop:
        code = stop.code
    out, err = capsys.readouterr()
    return code, out, err


def a_load_failure(code: int, out: str, err: str, said: tuple[str, ...] = ()) -> str:
    """The one line a failed load prints. Fails the test if it printed more, or exited 0.

    `said` is what a real load printed before the load began, if it got that far.
    """
    assert code == 1
    assert out == "".join(f"{line}\n" for line in said)
    assert err.count("\n") == 1, err
    assert err.startswith("Load failed: ")
    assert "Traceback" not in err
    return err


def query(warehouse: Path, sql: str, params=None) -> list[tuple]:
    with duckdb.connect(str(warehouse), read_only=True) as con:
        con.execute("set TimeZone = 'UTC'")
        return con.execute(sql, params or []).fetchall()


def export_rows(warehouse: Path = FAKE_WAREHOUSE) -> list[tuple]:
    """Every row but its load time, with the record read back in the order it is written."""
    rows = query(
        warehouse,
        "select user_id, delivery_date, position, ts, track_uri, record, source_file "
        "from raw.plays_export order by source_file, position",
    )
    return [
        (*row[:5], json.loads(row[5], object_pairs_hook=list), row[6])
        for row in rows
    ]


def api_rows(warehouse: Path) -> tuple[list[tuple], list[tuple]]:
    return (
        query(warehouse, "select * exclude (loaded_at) from raw.plays_api order by all"),
        query(warehouse, "select * exclude (loaded_at) from raw.playlists_api order by all"),
    )


def loaded_at(table: str, warehouse: Path) -> list[tuple]:
    return query(warehouse, f"select distinct loaded_at from raw.{table}")


def three_tables(warehouse: Path) -> tuple:
    """All three raw tables: their rows and the moment each was loaded."""
    return (
        api_rows(warehouse),
        export_rows(warehouse),
        [loaded_at(table, warehouse) for table in ("plays_api", "playlists_api", "plays_export")],
    )


def no_tables(warehouse: Path) -> bool:
    """True if a load left no table behind: no warehouse file, or an empty one."""
    if not warehouse.exists():
        return True
    return query(warehouse, "select count(*) from information_schema.tables") == [(0,)]


def columns(warehouse: Path) -> list[tuple]:
    return query(
        warehouse,
        "select column_name, data_type from information_schema.columns "
        "where table_schema = 'raw' and table_name = 'plays_export' order by ordinal_position",
    )


def export_lines(out: str) -> list[str]:
    """What the loader prints about the export: every line after the API's report.

    All but the last line, which is the track lookups' one and is always there: their
    row count, or that there are no answers yet (tests/test_load_tracks.py).
    """
    lines = out.splitlines()
    (key_check,) = [n for n, line in enumerate(lines) if line.startswith("Key check, ")]
    assert lines[-1] == NO_TRACKS or re.fullmatch(
        r"Rows in raw\.tracks: \d+ \(\d+ found, \d+ not found\)", lines[-1]
    ), lines[-1]
    assert len(lines) > key_check + 2
    return lines[key_check + 1 : -1]


def said(out: str) -> dict[str, str]:
    """The export's `label: value` lines, without the indented ones under them."""
    return dict(line.split(": ", 1) for line in export_lines(out) if not line.startswith(" "))


def nulls_said(out: str) -> list[tuple[str, int]]:
    """The indented lines under `Export nulls by field`: each field and its count, in order."""
    lines = export_lines(out)
    (heading,) = [n for n, line in enumerate(lines) if line.startswith("Export nulls by field: ")]
    pairs = []
    for line in lines[heading + 1 :]:
        if not line.startswith("  "):
            break
        field, count = line.strip().rsplit(": ", 1)
        pairs.append((field, int(count)))
    return pairs


# AC1: raw.plays_export, one row per record of the newest delivery.


def test_make_fake_then_make_load_builds_plays_export_from_the_fake_export(fake_zone, capsys):
    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "Loaded the fake raw zone into data/fake/listening.duckdb"
    tables = query(
        FAKE_WAREHOUSE,
        "select table_schema, table_name from information_schema.tables order by all",
    )
    # The fourth is the track lookups', built from the fake answers `make fake` writes.
    assert tables == [
        ("raw", "playlists_api"),
        ("raw", "plays_api"),
        ("raw", "plays_export"),
        ("raw", "responses_api"),
        ("raw", "tracks"),
    ]
    assert export_rows() == expected_rows(fake_export.FAKE_DELIVERED, FILES)
    assert len(export_rows()) == len(RECORDS) > 0
    assert not REAL_WAREHOUSE.exists()


def test_plays_export_columns_and_types(fake_zone, capsys):
    assert load(capsys)[0] == 0

    assert columns(FAKE_WAREHOUSE) == COLUMNS


def test_each_row_keeps_its_record_whole_and_says_where_it_came_from(real_zone, capsys):
    land(REAL_RAW_ROOT)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    rows = export_rows(REAL_WAREHOUSE)
    assert rows == expected_rows(DELIVERED, FILES)
    # Every field but `ip_addr`, in the order the file has them, and text that isn't ASCII.
    kept = [field for field in fake_export.FIELDS if field != "ip_addr"]
    assert all([field for field, _ in row[5]] == kept for row in rows)
    names = {dict(row[5])["master_metadata_track_name"] for row in rows}
    assert {name for name, _, _ in fake_export.ONLY_HERE} <= names
    # The position counts from 0 inside each file.
    for name, records in FILES:
        positions = [row[2] for row in rows if row[6] == source_file(DELIVERED, name)]
        assert positions == list(range(len(records)))
    assert not FAKE_WAREHOUSE.exists()


def test_with_two_deliveries_only_the_newest_is_loaded(real_zone, capsys):
    # The older delivery holds records the newer one doesn't, and its files were written
    # last: the newest is the one with the latest date in its folder's name.
    land(REAL_RAW_ROOT, DELIVERED, FILES[:2])
    only_older = [("Streaming_History_Audio_1999.json", RECORDS[:7])]
    land(REAL_RAW_ROOT, OLDER, [*FILES, *only_older])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    rows = export_rows(REAL_WAREHOUSE)
    assert rows == expected_rows(DELIVERED, FILES[:2])
    assert {row[1] for row in rows} == {DELIVERED}
    assert not any(f"{OLDER:%Y-%m-%d}" in row[6] for row in rows)
    assert said(out)["Export files read"] == f"2, delivered {DELIVERED:%Y-%m-%d}"


def test_the_newest_delivery_is_picked_by_date_not_by_the_order_of_the_names(real_zone, capsys):
    ninth, tenth = date(2031, 9, 30), date(2031, 10, 1)
    land(REAL_RAW_ROOT, tenth, FILES[:1])
    land(REAL_RAW_ROOT, ninth, FILES[1:2])

    assert load(capsys)[0] == 0

    assert {row[1] for row in export_rows(REAL_WAREHOUSE)} == {tenth}


def test_a_podcast_or_audiobook_record_loads_with_a_null_track_uri_and_its_record_whole(
    fake_zone, capsys
):
    not_tracks = [record for record in minus_ip(RECORDS) if record["spotify_track_uri"] is None]
    podcasts = [record for record in not_tracks if record["spotify_episode_uri"]]
    audiobooks = [record for record in not_tracks if record["audiobook_uri"]]
    assert len(podcasts) == len(audiobooks) == 1 and len(not_tracks) == 2

    assert load(capsys)[0] == 0

    rows = [row for row in export_rows() if row[4] is None]
    assert sorted(row[5] for row in rows) == sorted(list(record.items()) for record in not_tracks)
    assert all(row[3] is not None for row in rows)


def test_a_record_with_no_ts_or_one_that_cannot_be_read_still_gets_its_row(real_zone, capsys):
    records = [dict(record) for record in RECORDS[:4]]
    del records[1]["ts"]
    records[2]["ts"] = "not a time"
    records[3]["ts"] = None
    land(REAL_RAW_ROOT, files=[("Streaming_History_Audio_2030.json", records)])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    rows = export_rows(REAL_WAREHOUSE)
    assert [row[3] for row in rows] == [as_instant(RECORDS[0]["ts"]), None, None, None]
    assert [row[5] for row in rows] == [list(record.items()) for record in minus_ip(records)]
    assert said(out)["Export rows with no ts"] == "3"
    first = RECORDS[0]["ts"]
    assert said(out)["Export date range (UTC)"] == f"{first} to {first}"


def test_ts_is_stored_as_the_instant_it_names_whatever_the_machines_time_zone(fake_zone):
    result = subprocess.run(
        [sys.executable, "-m", "ingestion.load"],
        cwd=fake_zone,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT), "TZ": "Pacific/Auckland"},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    stamps = sorted(record["ts"] for record in RECORDS)
    assert said(result.stdout)["Export date range (UTC)"] == f"{stamps[0]} to {stamps[-1]}"
    first = query(FAKE_WAREHOUSE, "select epoch(min(ts)), epoch(max(ts)) from raw.plays_export")
    assert first == [(as_instant(stamps[0]).timestamp(), as_instant(stamps[-1]).timestamp())]


@pytest.mark.parametrize("setting, expected", [(None, 1), ("7", 7)])
def test_user_id_comes_from_user_id_and_defaults_to_1(
    fake_zone, monkeypatch, capsys, setting, expected
):
    if setting is not None:
        monkeypatch.setenv("USER_ID", setting)

    assert load(capsys)[0] == 0

    assert query(FAKE_WAREHOUSE, "select distinct user_id from raw.plays_export") == [(expected,)]


def test_partial_files_and_files_that_are_not_json_are_ignored(real_zone, capsys):
    land(REAL_RAW_ROOT)
    delivery = export_path(REAL_RAW_ROOT, DELIVERED, "x").parent
    (delivery / "Streaming_History_Audio_2030.json.123.partial").write_text("[{")
    (delivery / "notes.txt").write_text("not a file of the export")
    (delivery / ".DS_Store").write_bytes(b"\x00")
    (delivery / "Streaming_History_Audio_2040.json").mkdir()
    (delivery.parent / "notes.txt").write_text("beside the deliveries")
    (delivery.parent / "another folder").mkdir()

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)


def test_a_json_file_not_named_as_an_audio_file_stops_the_load_and_is_named(real_zone, capsys):
    land(REAL_RAW_ROOT)
    stray = export_path(REAL_RAW_ROOT, DELIVERED, "Streaming_History_Video_2030.json")
    stray.write_text("[]")

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    name = source_file(DELIVERED, "Streaming_History_Video_2030.json")
    assert err == f"Load failed: {name} is not named as an audio file of the export.\n"
    assert no_tables(REAL_WAREHOUSE)


@pytest.mark.parametrize("name", ["2031-13-45", "2031-2-3", "20310203", "2031-W05-1", "", "x"])
def test_a_folder_named_like_a_delivery_with_no_real_date_stops_the_load(
    real_zone, capsys, name
):
    land(REAL_RAW_ROOT)
    good = export_path(REAL_RAW_ROOT, DELIVERED, "x").parent
    bad = good.with_name(good.name.replace(f"{DELIVERED:%Y-%m-%d}", name))
    bad.mkdir()

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert err == (
        f"Load failed: {bad.relative_to(REAL_RAW_ROOT).as_posix()} is not named for the day "
        "an export was delivered.\n"
    )
    assert no_tables(REAL_WAREHOUSE)


def test_a_newest_delivery_with_no_audio_file_stops_the_load(real_zone, capsys):
    land(REAL_RAW_ROOT, OLDER)
    empty = export_path(REAL_RAW_ROOT, DELIVERED, "x").parent
    empty.mkdir(parents=True)

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    # It never falls back to the delivery before: that one is ignored, not second choice.
    assert err == (
        f"Load failed: {empty.relative_to(REAL_RAW_ROOT).as_posix()} holds no audio file "
        "of the export.\n"
    )
    assert no_tables(REAL_WAREHOUSE)


def test_a_hidden_file_beside_the_audio_files_is_passed_over(real_zone, capsys):
    # A Mac writes `._<name>` beside a file it copies to some disks. The uploader leaves
    # a hidden file out, and so does the loader.
    land(REAL_RAW_ROOT)
    delivery = export_path(REAL_RAW_ROOT, DELIVERED, "x").parent
    (delivery / "._Streaming_History_Audio_2020.json").write_bytes(b"\x00\x05\x16\x07")
    (delivery / f".{FILES[0][0]}").write_text("[{")

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)
    assert said(out)["Export files read"] == f"{len(FILES)}, delivered {DELIVERED:%Y-%m-%d}"


@pytest.mark.parametrize("day", [date(2031, 6, 1), OLDER], ids=["the newest", "an older one"])
def test_a_file_named_like_a_delivery_stops_the_load(real_zone, capsys, day):
    # Not a folder, so not a delivery. Passed over, the delivery before it would load in
    # its place without a word.
    land(REAL_RAW_ROOT)
    stray = export_path(REAL_RAW_ROOT, day, "x").parent
    stray.write_text("[]")

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert err == (
        f"Load failed: {stray.relative_to(REAL_RAW_ROOT).as_posix()} is named like a "
        "delivery and is not a folder.\n"
    )
    assert no_tables(REAL_WAREHOUSE)


@pytest.mark.parametrize("depth", [2, 1], ids=["the folder of deliveries", "the folder above it"])
def test_a_file_where_the_exports_folder_should_be_stops_the_load(real_zone, capsys, depth):
    # Not the same as no export yet: an empty table here would hide a broken raw zone.
    before = loaded_once(capsys)
    shutil.rmtree(REAL_RAW_ROOT / EXPORT_DIR.parts[0])
    in_the_way = REAL_RAW_ROOT.joinpath(*EXPORT_DIR.parts[:depth])
    in_the_way.parent.mkdir(parents=True, exist_ok=True)
    in_the_way.write_text("not a folder")

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert err == (
        f"Load failed: {in_the_way.relative_to(REAL_RAW_ROOT).as_posix()} is not a folder.\n"
    )
    assert three_tables(REAL_WAREHOUSE) == before


def test_a_delivery_folder_that_is_a_link_stops_the_load(real_zone, capsys):
    # `raw_files.find`, which finds the API's files, has no rule for a link in the raw
    # zone. The export's loader has: a delivery is a folder of the raw zone itself, never a
    # link to one somewhere else.
    kept = Path("kept")
    land(kept)
    delivery = export_path(REAL_RAW_ROOT, DELIVERED, "x").parent
    delivery.parent.mkdir(parents=True)
    delivery.symlink_to(
        export_path(kept, DELIVERED, "x").parent.resolve(), target_is_directory=True
    )

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert err == (
        f"Load failed: {delivery.relative_to(REAL_RAW_ROOT).as_posix()} is a link. The "
        "export is read from the raw zone's own folders and files only.\n"
    )
    assert no_tables(REAL_WAREHOUSE)


@pytest.mark.parametrize("depth", [2, 1], ids=["the folder of deliveries", "the folder above it"])
def test_the_exports_folder_being_a_link_stops_the_load(real_zone, capsys, depth):
    # The same rule one level up: a link to a whole folder of deliveries somewhere else
    # is no part of the raw zone either, however good the deliveries it leads to.
    kept = Path("kept")
    land(kept)
    linked = REAL_RAW_ROOT.joinpath(*EXPORT_DIR.parts[:depth])
    linked.parent.mkdir(parents=True, exist_ok=True)
    linked.symlink_to(kept.joinpath(*EXPORT_DIR.parts[:depth]).resolve(), target_is_directory=True)

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert err == (
        f"Load failed: {linked.relative_to(REAL_RAW_ROOT).as_posix()} is a link. The "
        "export is read from the raw zone's own folders and files only.\n"
    )
    assert no_tables(REAL_WAREHOUSE)


@pytest.mark.parametrize("depth", [2, 1], ids=["the folder of deliveries", "the folder above it"])
def test_the_exports_folder_being_a_link_to_nothing_stops_the_load_too(real_zone, capsys, depth):
    # A link whose target is gone is still a link. Read as "no export here", it would
    # replace the table with an empty one.
    land(REAL_RAW_ROOT)
    assert load(capsys)[0] == 0
    before = three_tables(REAL_WAREHOUSE)
    linked = REAL_RAW_ROOT.joinpath(*EXPORT_DIR.parts[:depth])
    linked.rename(Path("moved"))
    linked.symlink_to(Path("gone").resolve(), target_is_directory=True)
    assert linked.is_symlink() and not linked.exists()

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert err == (
        f"Load failed: {linked.relative_to(REAL_RAW_ROOT).as_posix()} is a link. The "
        "export is read from the raw zone's own folders and files only.\n"
    )
    assert three_tables(REAL_WAREHOUSE) == before


def test_an_older_delivery_that_is_a_link_stops_the_load_though_it_is_never_read(
    real_zone, capsys
):
    # The newest delivery is a folder of the raw zone, and whole. The older one is a link.
    land(REAL_RAW_ROOT)
    kept = Path("kept")
    land(kept, OLDER)
    older = export_path(REAL_RAW_ROOT, OLDER, "x").parent
    older.symlink_to(export_path(kept, OLDER, "x").parent.resolve(), target_is_directory=True)

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert err == (
        f"Load failed: {older.relative_to(REAL_RAW_ROOT).as_posix()} is a link. The "
        "export is read from the raw zone's own folders and files only.\n"
    )
    assert no_tables(REAL_WAREHOUSE)


@pytest.mark.parametrize("target", ["a file", "nothing"])
def test_an_audio_file_that_is_a_link_stops_the_load(real_zone, capsys, target):
    land(REAL_RAW_ROOT)
    name = "Streaming_History_Audio_2040.json"
    elsewhere = Path("elsewhere.json")
    if target == "a file":
        elsewhere.write_bytes(as_text(minus_ip(RECORDS[:3])))
    export_path(REAL_RAW_ROOT, DELIVERED, name).symlink_to(elsewhere.absolute())

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert err == (
        f"Load failed: {source_file(DELIVERED, name)} is a link. The export is read from "
        "the raw zone's own folders and files only.\n"
    )
    assert no_tables(REAL_WAREHOUSE)


# AC2: a full refresh.


def test_a_second_run_gives_the_same_rows_apart_from_loaded_at(fake_zone, capsys):
    assert load(capsys)[0] == 0
    api, export, stamps = three_tables(FAKE_WAREHOUSE)
    # One load, one moment: all three tables carry it.
    assert len(stamps[0]) == 1 and stamps[0] == stamps[1] == stamps[2]

    assert load(capsys)[0] == 0

    again_api, again_export, again_stamps = three_tables(FAKE_WAREHOUSE)
    assert (again_api, again_export) == (api, export)
    assert len(export) == len(RECORDS)
    assert again_stamps[0] == again_stamps[1] == again_stamps[2]
    assert again_stamps[2][0][0] > stamps[2][0][0]


def test_a_delivery_that_changed_between_runs_replaces_every_row(real_zone, capsys):
    land(REAL_RAW_ROOT, OLDER)
    assert load(capsys)[0] == 0
    assert export_rows(REAL_WAREHOUSE) == expected_rows(OLDER, FILES)

    # A newer delivery arrives, with fewer files: nothing of the first one is left.
    land(REAL_RAW_ROOT, DELIVERED, FILES[:1])
    assert load(capsys)[0] == 0

    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES[:1])


def test_the_api_tables_hold_the_same_rows_with_the_export_there_or_not(real_zone, capsys):
    code, without, err = load(capsys)
    assert (code, err) == (0, "")
    before = api_rows(REAL_WAREHOUSE)

    land(REAL_RAW_ROOT)
    code, with_it, err = load(capsys)

    assert (code, err) == (0, "")
    assert api_rows(REAL_WAREHOUSE) == before
    # What the load says about the API's files is the same, line for line. The one
    # line after the export's is the track lookups'.
    api_part = len(with_it.splitlines()) - len(export_lines(with_it)) - 1
    assert with_it.splitlines()[api_part - 1].startswith("Key check, ")
    assert with_it.splitlines()[:api_part] == without.splitlines()[:api_part]
    assert export_lines(without) == [NO_EXPORT]


# AC3: the top-up of the export's files, with stubbed AWS calls.


class StubbedBucket:
    """A real boto3 S3 client that can't reach AWS. Tests queue the answers it gives.

    .calls holds every operation the loader asked for and its parameters, in order.
    .regions holds the region each time the loader asked for a client.
    """

    def __init__(self):
        self.client = boto3.client(
            "s3", region_name=REGION, aws_access_key_id="fake", aws_secret_access_key="fake"
        )
        self.calls: list[tuple[str, dict]] = []
        self.regions: list[str] = []
        self.client.meta.events.register_first("provide-client-params.s3", self._called)
        self.stubber = Stubber(self.client)
        self.stubber.activate()

    def _called(self, params, event_name, **_):
        self.calls.append((event_name.rsplit(".", 1)[1], dict(params)))

    def operations(self) -> list[str]:
        return [operation for operation, _ in self.calls]

    def lists(self, prefix: str, *pages: list[tuple[str, int]]) -> None:
        """Queue one listing of a prefix, a page at a time. Each page is (key, size) pairs."""
        for number, page in enumerate(pages, start=1):
            asked = {"Bucket": BUCKET, "Prefix": prefix}
            if number > 1:
                asked["ContinuationToken"] = f"page-{number}"
            answer = {"IsTruncated": number < len(pages), "KeyCount": len(page)}
            if page:
                # S3 leaves Contents out of a page with no keys.
                answer["Contents"] = [{"Key": key, "Size": size} for key, size in page]
            if number < len(pages):
                answer["NextContinuationToken"] = f"page-{number + 1}"
            self.stubber.add_response("list_objects_v2", answer, asked)

    def gives(self, key: str, body, length: int) -> None:
        """Queue one GetObject answer: a stream to read, and the length S3 says it has."""
        self.stubber.add_response(
            "get_object",
            {"Body": StreamingBody(body, length), "ContentLength": length},
            {"Bucket": BUCKET, "Key": key},
        )

    def holds(self, prefix: str, objects: dict[str, bytes], fetched=None) -> None:
        """Queue a one-page listing of a prefix, and a download for each object fetched."""
        self.lists(prefix, [(key, len(data)) for key, data in objects.items()])
        for key in objects if fetched is None else fetched:
            self.gives(key, io.BytesIO(objects[key]), len(objects[key]))

    def api_is_up_to_date(self) -> None:
        """Queue the API's listing: the 30 files `real_zone` wrote, so none is fetched."""
        self.holds(API_PREFIX, api_already_here(), fetched=[])

    def refuses(self, operation: str, code: str, status: int = 403) -> None:
        self.stubber.add_client_error(
            operation,
            service_error_code=code,
            service_message=AWS_MESSAGE,
            http_status_code=status,
        )


@pytest.fixture
def stubbed_s3(folder, monkeypatch):
    """The stubbed client. `no_real_aws` asks for it first, while boto3 can still build one."""
    # Nothing of this machine's AWS setup reaches the client: no profile, no config file.
    for name in ("AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "fake")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fake")
    stubbed = StubbedBucket()
    yield stubbed
    stubbed.stubber.deactivate()
    # An answer a test queued and the loader never asked for is a call that didn't happen.
    stubbed.stubber.assert_no_pending_responses()


@pytest.fixture
def bucket(real_zone, stubbed_s3, monkeypatch):
    """A real zone with the bucket's settings, and a stubbed client standing in for S3.

    data/raw starts with the first 30 fake responses and no export, as `real_zone`
    leaves it.
    """
    monkeypatch.setenv("RAW_BUCKET", BUCKET)
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("AWS_PROFILE", PROFILE)

    def s3_client(region):
        stubbed_s3.regions.append(region)
        return stubbed_s3.client

    monkeypatch.setattr(make_load, "s3_client", s3_client)
    return stubbed_s3


def api_already_here() -> dict[str, bytes]:
    """The 30 responses `real_zone` wrote to data/raw, as the bucket would hold them."""
    return {
        f"raw/{path.relative_to(REAL_RAW_ROOT).as_posix()}": path.read_bytes()
        for path in sorted(REAL_RAW_ROOT.rglob("*.json"))
        if EXPORT_DIR.parts[0] not in path.parts
    }


def in_the_bucket(delivered: date = DELIVERED, files=FILES) -> dict[str, bytes]:
    """A delivery as the bucket holds it: each key and its cleaned bytes, as S3 lists them."""
    objects = {
        export_path(S3_ROOT, delivered, name).as_posix(): as_text(minus_ip(records))
        for name, records in files
    }
    return dict(sorted(objects.items()))


def here(key: str) -> Path:
    """Where a key of the bucket belongs on this machine: under RAW_ROOT, minus `raw/`."""
    assert key.startswith("raw/")
    return REAL_RAW_ROOT / key.removeprefix("raw/")


def files_under(folder: Path) -> dict[str, tuple[bytes, int]]:
    """Every file under a folder: its bytes and when it was last written."""
    return {
        path.as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def never_opened(monkeypatch) -> list:
    """Make opening the warehouse fail the test. Gives the tries, which stay empty."""
    tries: list = []

    def refuse(warehouse):
        tries.append(warehouse)
        raise AssertionError("the warehouse was opened")

    monkeypatch.setattr(make_load, "connect", refuse)
    return tries


def test_the_exports_prefix_is_its_own_and_the_layouts(bucket):
    assert load_export.EXPORT_PREFIX == EXPORT_PREFIX
    assert load_export.EXPORT_PREFIX == f"{S3_ROOT.as_posix()}/{EXPORT_DIR.parts[0]}/"
    assert all(key.startswith(EXPORT_PREFIX) for key in in_the_bucket())
    # Neither top-up lists the other's files.
    assert not EXPORT_PREFIX.startswith(API_PREFIX) and not API_PREFIX.startswith(EXPORT_PREFIX)
    assert load_api.API_PREFIX == API_PREFIX


def test_a_delivery_only_in_the_bucket_is_fetched_to_its_place_byte_for_byte_and_loaded(
    bucket, capsys
):
    objects = in_the_bucket()
    assert not any(here(key).exists() for key in objects)
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    # One client, signed in the way the API's top-up is, asked for two listings and the
    # export's files and nothing else.
    assert bucket.regions == [REGION]
    assert bucket.calls == [
        ("ListObjectsV2", {"Bucket": BUCKET, "Prefix": API_PREFIX}),
        ("ListObjectsV2", {"Bucket": BUCKET, "Prefix": EXPORT_PREFIX}),
        *[("GetObject", {"Bucket": BUCKET, "Key": key}) for key in objects],
    ]
    for (name, _), (key, data) in zip(sorted(FILES), objects.items(), strict=True):
        assert here(key) == export_path(REAL_RAW_ROOT, DELIVERED, name)
        assert here(key).read_bytes() == data
    assert out.splitlines()[:3] == [
        API_UP_TO_DATE,
        f"Export top-up: {len(FILES)} files in the bucket, 0 already here, {len(FILES)} fetched.",
        "Loaded the real raw zone into data/listening.duckdb",
    ]
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)
    assert not list(Path("data").rglob("*.partial"))


def test_a_file_already_here_with_the_listed_size_is_not_fetched(bucket, capsys):
    land(REAL_RAW_ROOT)
    before = files_under(REAL_RAW_ROOT)
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, in_the_bucket(), fetched=[])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert bucket.operations() == ["ListObjectsV2", "ListObjectsV2"]
    assert out.splitlines()[1] == (
        f"Export top-up: {len(FILES)} files in the bucket, {len(FILES)} already here, 0 fetched."
    )
    assert files_under(REAL_RAW_ROOT) == before


def test_a_file_here_with_another_size_is_fetched_again_and_one_missing_is_fetched(
    bucket, capsys
):
    land(REAL_RAW_ROOT)
    objects = in_the_bucket()
    changed, missing = list(objects)[0], list(objects)[-1]
    here(changed).write_text("[]", encoding="utf-8")
    here(missing).unlink()
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects, fetched=[changed, missing])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[1] == (
        f"Export top-up: {len(FILES)} files in the bucket, {len(FILES) - 2} already here, "
        "2 fetched."
    )
    assert all(here(key).read_bytes() == data for key, data in objects.items())
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)


def test_the_exports_listing_is_read_a_page_at_a_time(bucket, capsys):
    objects = in_the_bucket()
    sizes = [(key, len(data)) for key, data in objects.items()]
    bucket.api_is_up_to_date()
    bucket.lists(EXPORT_PREFIX, sizes[:2], sizes[2:])
    for key, data in objects.items():
        bucket.gives(key, io.BytesIO(data), len(data))

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert set(bucket.operations()) == {"ListObjectsV2", "GetObject"}
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)


def test_every_delivery_in_the_bucket_is_copied_down_and_the_newest_is_loaded(bucket, capsys):
    objects = {**in_the_bucket(OLDER, FILES[:1]), **in_the_bucket(DELIVERED, FILES[1:3])}
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert all(here(key).read_bytes() == data for key, data in objects.items())
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES[1:3])


@pytest.mark.parametrize("signed_in", [True, False], ids=["bucket set", "nothing of AWS set"])
def test_offline_1_skips_the_exports_top_up_too_and_loads_the_copy_here(
    real_zone, monkeypatch, capsys, no_real_aws, signed_in
):
    land(REAL_RAW_ROOT)
    if signed_in:
        monkeypatch.setenv("RAW_BUCKET", BUCKET)
        monkeypatch.setenv("AWS_REGION", REGION)
        monkeypatch.setenv("AWS_PROFILE", PROFILE)
    monkeypatch.setenv("OFFLINE", "1")

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert no_real_aws == []
    # One line for both top-ups, then the load.
    assert out.splitlines()[:2] == [OFFLINE, "Loaded the real raw zone into data/listening.duckdb"]
    assert "top-up:" not in out.lower()
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)


def test_a_real_load_with_no_bucket_set_loads_the_exports_copy_here_and_makes_no_client(
    real_zone, capsys, no_real_aws
):
    land(REAL_RAW_ROOT)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert no_real_aws == []
    assert out.splitlines()[:2] == [
        NO_BUCKET,
        "Loaded the real raw zone into data/listening.duckdb",
    ]
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)


def test_a_fake_load_makes_no_aws_client_even_with_the_buckets_settings(
    fake_zone, monkeypatch, capsys, no_real_aws
):
    monkeypatch.setenv("RAW_BUCKET", BUCKET)
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("AWS_PROFILE", PROFILE)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert no_real_aws == []
    assert out.splitlines()[0] == "Loaded the fake raw zone into data/fake/listening.duckdb"
    assert "top-up" not in out.lower() and BUCKET not in out


def a_good_load_first(bucket, capsys) -> tuple:
    """Load a delivery already here, so a later failure has three tables to leave alone."""
    land(REAL_RAW_ROOT)
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, in_the_bucket(), fetched=[])
    code, out, err = load(capsys)
    assert (code, err) == (0, ""), err
    return three_tables(REAL_WAREHOUSE)


@pytest.mark.parametrize(
    "code, line",
    [
        ("AccessDenied", "Load failed: Could not read the bucket (AccessDenied).\n"),
        (
            "ExpiredToken",
            "Load failed: The AWS sign-in has expired or is missing. Run "
            "`aws login --profile backtrack-admin`, then `make load` again. "
            "`make load OFFLINE=1` loads the copy already here.\n",
        ),
    ],
)
def test_a_failed_top_up_of_the_export_stops_the_load_before_the_warehouse_is_opened(
    bucket, monkeypatch, capsys, code, line
):
    before = a_good_load_first(bucket, capsys)
    bucket.api_is_up_to_date()
    bucket.refuses("list_objects_v2", code)

    with monkeypatch.context() as for_this_load:
        tries = never_opened(for_this_load)
        result = load(capsys)

    # The API's top-up had finished, and its line shows. The export's then failed.
    assert a_load_failure(*result, said=(API_UP_TO_DATE,)) == line
    assert tries == []
    assert not any(secret in result[1] + result[2] for secret in NEVER_PRINTED)
    assert three_tables(REAL_WAREHOUSE) == before


def test_a_failed_top_up_of_the_api_stops_the_load_before_the_exports_and_the_warehouse(
    bucket, monkeypatch, capsys
):
    tries = never_opened(monkeypatch)
    bucket.refuses("list_objects_v2", "AccessDenied")

    err = a_load_failure(*load(capsys))

    assert err == "Load failed: Could not read the bucket (AccessDenied).\n"
    # The export's listing was never asked for.
    assert bucket.calls == [("ListObjectsV2", {"Bucket": BUCKET, "Prefix": API_PREFIX})]
    assert tries == []
    assert not REAL_WAREHOUSE.exists()


def test_an_export_download_that_fails_stops_the_load_before_the_warehouse_is_opened(
    bucket, monkeypatch, capsys
):
    tries = never_opened(monkeypatch)
    objects = in_the_bucket()
    first, second = list(objects)[:2]
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects, fetched=[first])
    bucket.refuses("get_object", "AccessDenied")

    err = a_load_failure(*load(capsys), said=(API_UP_TO_DATE,))

    assert err == "Load failed: Could not read the bucket (AccessDenied).\n"
    assert tries == []
    # The file fetched before it stays, and the next run finds it here.
    assert here(first).read_bytes() == objects[first]
    assert not here(second).exists()
    assert not list(Path("data").rglob("*.partial"))


def test_an_export_download_cut_short_leaves_no_json_and_no_table(bucket, monkeypatch, capsys):
    tries = never_opened(monkeypatch)
    objects = in_the_bucket()
    key = list(objects)[0]
    bucket.api_is_up_to_date()
    bucket.lists(EXPORT_PREFIX, [(key, len(objects[key]))])
    bucket.gives(key, io.BytesIO(objects[key][:-10]), len(objects[key]))

    err = a_load_failure(*load(capsys), said=(API_UP_TO_DATE,))

    assert err == "Load failed: Could not read the bucket (IncompleteReadError).\n"
    assert tries == []
    assert not here(key).exists()
    assert not list(Path("data").rglob("*.partial"))


def test_no_network_during_the_exports_top_up_is_one_line(bucket, monkeypatch, capsys):
    tries = never_opened(monkeypatch)
    bucket.api_is_up_to_date()
    endpoint = f"https://{BUCKET}.s3.{REGION}.amazonaws.com/"

    def stop(params, **_):
        if params.get("Prefix") == EXPORT_PREFIX:
            raise EndpointConnectionError(endpoint_url=endpoint)

    bucket.client.meta.events.register_first("provide-client-params.s3.ListObjectsV2", stop)

    result = load(capsys)

    err = a_load_failure(*result, said=(API_UP_TO_DATE,))
    assert err == "Load failed: Could not read the bucket (EndpointConnectionError).\n"
    assert tries == []
    assert not any(secret in result[1] + result[2] for secret in NEVER_PRINTED)


def test_an_object_over_the_exports_cap_stops_the_load_before_anything_is_downloaded(
    bucket, monkeypatch, capsys
):
    tries = never_opened(monkeypatch)
    objects = in_the_bucket()
    sizes = [(key, len(data)) for key, data in objects.items()]
    sizes[-1] = (sizes[-1][0], 50 * MB + 1)
    bucket.api_is_up_to_date()
    bucket.lists(EXPORT_PREFIX, sizes)

    err = a_load_failure(*load(capsys), said=(API_UP_TO_DATE,))

    assert err == TOO_BIG_LINE
    assert bucket.operations() == ["ListObjectsV2", "ListObjectsV2"]
    assert tries == []
    assert not (REAL_RAW_ROOT / EXPORT_DIR).exists()


def test_an_export_file_exactly_at_the_exports_cap_is_fetched_and_loaded(
    bucket, monkeypatch, capsys
):
    key = export_path(S3_ROOT, DELIVERED, AUDIO).as_posix()
    data = as_text(minus_ip(RECORDS[:3]))
    # The cap is 50 MB. Lowered here to this file's size, so the test needn't hold 50 MB.
    # The top-up reads the cap from its part, so that is what is lowered.
    at_the_cap = dataclasses.replace(load_export.EXPORT_FILES, max_bytes=len(data))
    monkeypatch.setattr(load_export, "EXPORT_FILES", at_the_cap)
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, {key: data})

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert here(key).read_bytes() == data
    assert len(export_rows(REAL_WAREHOUSE)) == 3


def test_an_export_file_one_byte_over_the_exports_cap_is_refused(bucket, monkeypatch, capsys):
    tries = never_opened(monkeypatch)
    key = export_path(S3_ROOT, DELIVERED, AUDIO).as_posix()
    data = as_text(minus_ip(RECORDS[:3]))
    one_under = dataclasses.replace(load_export.EXPORT_FILES, max_bytes=len(data) - 1)
    monkeypatch.setattr(load_export, "EXPORT_FILES", one_under)
    bucket.api_is_up_to_date()
    bucket.lists(EXPORT_PREFIX, [(key, len(data))])

    err = a_load_failure(*load(capsys), said=(API_UP_TO_DATE,))

    assert err == TOO_BIG_LINE
    assert bucket.operations() == ["ListObjectsV2", "ListObjectsV2"]
    assert tries == []
    assert not (REAL_RAW_ROOT / EXPORT_DIR).exists()


def test_the_exports_cap_is_50_mb_and_the_apis_is_still_5(bucket):
    assert load_export.MAX_BYTES == upload_export.MAX_FILE_BYTES == 50 * MB
    assert load_api.MAX_BYTES == MAX_BYTES == 5 * MB
    assert "over 5 MB" in load_api.TOO_BIG


def test_an_export_file_over_the_apis_cap_and_inside_its_own_is_fetched_and_loaded(
    bucket, capsys
):
    # A file bigger than any API response may be: an array padded out with spaces.
    records = as_text(minus_ip(RECORDS[:3]))
    padded = records[:-1] + b" " * (MAX_BYTES + 1 - len(records)) + b"]"
    assert MAX_BYTES < len(padded) < load_export.MAX_BYTES
    key = export_path(S3_ROOT, DELIVERED, "Streaming_History_Audio_2030.json").as_posix()
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, {key: padded})

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert here(key).read_bytes() == padded
    assert len(export_rows(REAL_WAREHOUSE)) == 3


def test_an_api_object_over_5_mb_is_still_refused(bucket, monkeypatch, capsys):
    tries = never_opened(monkeypatch)
    key = API_PREFIX + "recently_played/dt=2026-11-08/20261108T000000Z.json"
    listed = [(key, len(data)) for key, data in api_already_here().items()]
    bucket.lists(API_PREFIX, [*listed, (key, MAX_BYTES + 1)])

    err = a_load_failure(*load(capsys))

    assert err == "Load failed: A file in the bucket is over 5 MB. Nothing was fetched.\n"
    assert bucket.operations() == ["ListObjectsV2"]
    assert tries == []


DELIVERY = f"raw/{source_file(DELIVERED, 'x')}".removesuffix("x")
AUDIO = "Streaming_History_Audio_2030.json"
VIDEO = "Streaming_History_Video_2030.json"


@pytest.mark.parametrize(
    "key",
    [
        f"other/{source_file(DELIVERED, AUDIO)}",
        f"raw/spotify_export_2/streaming_history/{AUDIO}",
        f"raw/spotify_api/recently_played/dt=2026-11-08/{AUDIO}",
        f"{DELIVERY}../{AUDIO}",
        f"{DELIVERY}../../../../escaped.json",
        f"{DELIVERY}/{AUDIO}",
        f"{DELIVERY}./{AUDIO}",
        f"{DELIVERY}..\\{AUDIO}",
        f"{DELIVERY}Streaming_History_Audio_20\x0030.json",
        f"{DELIVERY}Streaming_History_Audio_2030\n.json",
        f"{DELIVERY.rstrip('/')}\r/{AUDIO}",
    ],
    ids=[
        "outside raw/",
        "a prefix that only starts like the export's",
        "under the API's prefix",
        "a dot-dot part that stays inside",
        "dot-dot parts out of the zone",
        "an empty part",
        "a dot part",
        "a backslash",
        "a NUL",
        "a newline",
        "a carriage return in a folder",
    ],
)
def test_a_key_outside_the_exports_layout_stops_the_load_before_anything_is_written(
    bucket, monkeypatch, capsys, key
):
    tries = never_opened(monkeypatch)
    before = files_under(Path("data"))
    objects = in_the_bucket()
    bucket.api_is_up_to_date()
    bucket.lists(EXPORT_PREFIX, [*[(k, len(d)) for k, d in objects.items()], (key, 2)])

    result = load(capsys)

    assert a_load_failure(*result, said=(API_UP_TO_DATE,)) == OUTSIDE_LINE
    assert bucket.operations() == ["ListObjectsV2", "ListObjectsV2"]
    assert files_under(Path("data")) == before
    assert tries == []


def test_a_key_that_a_link_leads_out_of_raw_root_stops_the_load(bucket, monkeypatch, capsys):
    tries = never_opened(monkeypatch)
    outside = Path("elsewhere")
    outside.mkdir()
    (REAL_RAW_ROOT / EXPORT_DIR).parent.mkdir(parents=True)
    (REAL_RAW_ROOT / EXPORT_DIR).symlink_to(outside.resolve(), target_is_directory=True)
    bucket.api_is_up_to_date()
    bucket.lists(EXPORT_PREFIX, [(key, len(data)) for key, data in in_the_bucket().items()])

    assert a_load_failure(*load(capsys), said=(API_UP_TO_DATE,)) == OUTSIDE_LINE
    assert list(outside.iterdir()) == []
    assert tries == []


@pytest.mark.parametrize(
    "key",
    [
        f"{DELIVERY}Streaming_History_Video_2030.json",
        f"{DELIVERY}Streaming_History_Audio_2030 (1).json",
        f"{DELIVERY}notes.json",
        f"{DELIVERY.replace('2031-02-03', '2031-13-45')}{AUDIO}",
        f"{DELIVERY.replace('2031-02-03', '2031-2-3')}{AUDIO}",
        f"{DELIVERY.replace('2031-02-03', '')}{AUDIO}",
        f"{DELIVERY.replace('delivered', 'Delivered')}{AUDIO}",
        f"{DELIVERY.replace('delivered', 'DELIVERED').replace('2031-02-03', 'x')}deeper/{AUDIO}",
        f"{DELIVERY.replace('streaming_history', 'Streaming_History')}notes.json",
        f"{DELIVERY.replace('streaming_history', 'STREAMING_HISTORY')}{VIDEO}",
        f"{DELIVERY.rstrip('/')}.json",
        f"{DELIVERY.replace('delivered=2031-02-03/', 'Delivered=2032-01-01.json')}",
    ],
    ids=[
        "a video file",
        "a copy a browser made",
        "another .json",
        "a delivery folder with no such day",
        "a delivery folder with a short date",
        "a delivery folder with no date",
        "a delivery folder in another letter case",
        "below a folder named like a delivery, in capitals",
        "another .json, with the export's folder in another letter case",
        "a video file, with the export's folder in capitals",
        "a .json file named like a delivery, beside the deliveries",
        "a .json file named like a delivery in another letter case, beside the deliveries",
    ],
)
def test_a_json_key_the_loader_would_refuse_once_here_stops_the_load_before_any_download(
    bucket, monkeypatch, capsys, key
):
    tries = never_opened(monkeypatch)
    objects = in_the_bucket()
    bucket.api_is_up_to_date()
    bucket.lists(EXPORT_PREFIX, [(key, 2), *[(k, len(d)) for k, d in objects.items()]])

    result = load(capsys)

    assert a_load_failure(*result, said=(API_UP_TO_DATE,)) == NOT_AUDIO_LINE
    assert bucket.operations() == ["ListObjectsV2", "ListObjectsV2"]
    assert not (REAL_RAW_ROOT / EXPORT_DIR).exists()
    assert tries == []
    # The key is a file's name, and never printed.
    assert key.rsplit("/", 1)[1] not in result[1] + result[2]


def test_folder_markers_and_keys_that_are_not_json_are_passed_over_and_not_counted(
    bucket, capsys
):
    objects = in_the_bucket()
    others = {
        EXPORT_PREFIX: b"",
        DELIVERY: b"",
        f"{DELIVERY}Read_Me_First.pdf": b"%PDF",
        f"{DELIVERY}{AUDIO}.123.partial": b"[{",
    }
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, {**others, **objects}, fetched=list(objects))

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[1] == (
        f"Export top-up: {len(FILES)} files in the bucket, 0 already here, {len(FILES)} fetched."
    )
    assert not any(here(key).exists() for key in others if not key.endswith("/"))
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)


@pytest.mark.parametrize("name", [f"._{AUDIO}", ".hidden.json"])
def test_a_hidden_json_key_in_a_delivery_is_passed_over_as_one_here_would_be(
    bucket, capsys, name
):
    # A load passes over a hidden file beside the audio files, so the top-up does too: it
    # is not fetched, not counted, and stops nothing.
    objects = in_the_bucket()
    hidden = f"{DELIVERY}{name}"
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, {hidden: b"[{", **objects}, fetched=list(objects))

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[1] == (
        f"Export top-up: {len(FILES)} files in the bucket, 0 already here, {len(FILES)} fetched."
    )
    assert not here(hidden).exists()
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)


def test_a_json_key_in_a_place_the_loader_never_reads_is_fetched_and_the_load_goes_on(
    bucket, capsys
):
    objects = in_the_bucket()
    elsewhere = f"{EXPORT_PREFIX}another_kind/{AUDIO}"
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, {elsewhere: b"[]", **objects})

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert here(elsewhere).read_bytes() == b"[]"
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)


@pytest.mark.parametrize("name", [AUDIO, "notes.json"])
def test_a_json_key_in_a_folder_inside_a_delivery_is_fetched_and_never_read(bucket, capsys, name):
    # Only the files directly inside a delivery's folder are its audio files. One a
    # folder further down is copied to its place, counted by the top-up and left unread:
    # this one isn't even JSON, and the load goes on.
    objects = in_the_bucket()
    deeper = f"{DELIVERY}deeper/{name}"
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, {**objects, deeper: b"{not json"})

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[1] == (
        f"Export top-up: {len(FILES) + 1} files in the bucket, 0 already here, "
        f"{len(FILES) + 1} fetched."
    )
    assert here(deeper).read_bytes() == b"{not json"
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)
    assert said(out)["Export files read"] == f"{len(FILES)}, delivered {DELIVERED:%Y-%m-%d}"


def test_an_audio_file_under_the_exports_folder_in_another_letter_case_is_fetched_to_its_place(
    bucket, capsys
):
    # The key is checked as a delivery's file whatever the case of the export's folder:
    # on a Mac, `Streaming_History` is the folder the loader reads. A well-named audio
    # file passes and is copied to the place its key names. (One that isn't is refused:
    # see the keys above.)
    key = f"{DELIVERY.replace('streaming_history', 'Streaming_History')}{AUDIO}"
    data = as_text(minus_ip(RECORDS[:3]))
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, {key: data})

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert here(key).read_bytes() == data
    assert out.splitlines()[1] == "Export top-up: 1 files in the bucket, 0 already here, 1 fetched."
    # Where folders ignore case it landed in the folder the loader reads, and loads.
    # Where they don't, it is in a folder the loader never reads.
    same_folder = export_path(REAL_RAW_ROOT, DELIVERED, AUDIO).exists()
    assert len(export_rows(REAL_WAREHOUSE)) == (3 if same_folder else 0)


def test_the_exports_loader_asks_s3_for_nothing_itself():
    # The read role allows a listing and an object. The export's top-up makes both
    # through the copy-down's functions (ingestion/raw_bucket.py), so this file names no
    # call at all.
    source = (ROOT / "ingestion" / "export" / "load_export.py").read_text(encoding="utf-8")

    assert re.findall(r"\bclient\.(\w+)\(", source) == []
    used = {node.attr for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Attribute)}
    never = {
        "get_object",
        "get_paginator",
        "download_file",
        "download_fileobj",
        "head_object",
        "head_bucket",
        "put_object",
        "copy_object",
        "delete_object",
        "delete_objects",
        "upload_file",
        "upload_fileobj",
        "resource",
        "s3_for",
        "unlink",
        "rmtree",
    }
    assert not used & never


def test_files_only_on_the_laptop_are_never_changed_or_deleted(bucket, capsys):
    # The bucket lists one delivery. An older one, and a file beside the newest's, are
    # only here: the top-up leaves both alone.
    land(REAL_RAW_ROOT, OLDER, FILES[:1])
    land(REAL_RAW_ROOT, DELIVERED, FILES[:1])
    before = files_under(REAL_RAW_ROOT)
    objects = in_the_bucket(DELIVERED, FILES[1:])
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    after = files_under(REAL_RAW_ROOT)
    assert {path: after[path] for path in before} == before
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)


# A copy of a delivery that a top-up left part-way is marked, and never loaded.

# The file the top-up keeps in a delivery's folder while that delivery is being copied down.
MARK = "incomplete.mark"


def mark_of(delivered: date = DELIVERED) -> Path:
    return export_path(REAL_RAW_ROOT, delivered, MARK)


def incomplete_line(delivered: date = DELIVERED) -> str:
    """What a load says of a newest delivery that carries the mark: its folder, and what to do."""
    folder = export_path(Path(), delivered, "x").parent.as_posix()
    return (
        f"Load failed: {folder} is an incomplete copy of a delivery: a top-up stopped "
        "part-way through it. Run `make load` again without OFFLINE=1.\n"
    )


def without_the_bucket(monkeypatch, how: str) -> str:
    """Turn the top-up off, one way or the other. Returns the line the load then starts with."""
    if how == "OFFLINE=1":
        monkeypatch.setenv("OFFLINE", "1")
        return OFFLINE
    monkeypatch.delenv("RAW_BUCKET")
    return NO_BUCKET


def says_nothing_of_a_file(printed: str) -> bool:
    """True if no file of the export is named in what a load printed."""
    return not any(name in printed for name, _ in FILES) and "Streaming_History" not in printed


def test_the_mark_is_not_a_json_file_and_the_layout_gives_no_file_its_name():
    assert load_export.INCOMPLETE == MARK
    assert not MARK.endswith(".json")
    assert not upload_export.AUDIO_NAME.fullmatch(MARK)
    # A key of that name in the bucket is passed over, as any file that isn't .json is.
    assert load_export.place(REAL_RAW_ROOT, f"{DELIVERY}{MARK}") is None


@pytest.mark.parametrize("how", ["OFFLINE=1", "no bucket set"])
def test_a_top_up_that_stops_part_way_through_a_delivery_marks_it_and_it_is_not_loaded(
    bucket, monkeypatch, capsys, how
):
    # An older delivery is here whole, and loaded.
    land(REAL_RAW_ROOT, OLDER)
    older = in_the_bucket(OLDER)
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, older, fetched=[])
    assert load(capsys)[0] == 0
    before = three_tables(REAL_WAREHOUSE)
    assert not mark_of(OLDER).exists()
    # A newer one is in the bucket now. Its first file is fetched, and the second fails.
    objects = in_the_bucket()
    first, second = list(objects)[:2]
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, {**older, **objects}, fetched=[first])
    bucket.refuses("get_object", "AccessDenied")

    err = a_load_failure(*load(capsys), said=(API_UP_TO_DATE,))

    assert err == "Load failed: Could not read the bucket (AccessDenied).\n"
    assert here(first).read_bytes() == objects[first]
    assert not here(second).exists()
    assert mark_of().is_file()
    assert not mark_of(OLDER).exists()

    # The fragment is the newest delivery here. Loaded, it would replace the whole table.
    first_line = without_the_bucket(monkeypatch, how)
    result = load(capsys)

    assert a_load_failure(*result, said=(first_line,)) == incomplete_line()
    assert says_nothing_of_a_file(result[1] + result[2])
    assert three_tables(REAL_WAREHOUSE) == before
    assert mark_of().is_file()


@pytest.mark.parametrize("how", ["OFFLINE=1", "no bucket set"])
def test_a_file_here_with_another_size_whose_download_fails_marks_its_delivery_too(
    bucket, monkeypatch, capsys, how
):
    # The delivery is here whole, and loaded. One of its files then has another size than
    # the bucket lists, so it is fetched again, and that download fails.
    land(REAL_RAW_ROOT)
    objects = in_the_bucket()
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects, fetched=[])
    assert load(capsys)[0] == 0
    before = three_tables(REAL_WAREHOUSE)
    first = list(objects)[0]
    here(first).write_bytes(b"[]")
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects, fetched=[])
    bucket.refuses("get_object", "AccessDenied")

    err = a_load_failure(*load(capsys), said=(API_UP_TO_DATE,))

    assert err == "Load failed: Could not read the bucket (AccessDenied).\n"
    assert here(first).read_bytes() == b"[]"
    assert mark_of().is_file()

    # Every file of the delivery is here, and one is not the bucket's. It is not loaded.
    first_line = without_the_bucket(monkeypatch, how)
    result = load(capsys)

    assert a_load_failure(*result, said=(first_line,)) == incomplete_line()
    assert three_tables(REAL_WAREHOUSE) == before


@pytest.mark.parametrize("kind", ["a folder", "a link to nothing"])
def test_a_mark_that_is_not_a_plain_file_still_stops_the_load(real_zone, capsys, kind):
    land(REAL_RAW_ROOT)
    if kind == "a folder":
        mark_of().mkdir()
    else:
        mark_of().symlink_to(Path("gone").resolve())

    assert a_load_failure(*load(capsys), said=(NO_BUCKET,)) == incomplete_line()
    assert no_tables(REAL_WAREHOUSE)


def test_the_mark_of_a_file_is_its_deliverys_however_deep_or_in_whatever_letter_case():
    delivery = export_path(REAL_RAW_ROOT, DELIVERED, "x").parent
    # A file further down a delivery's folder marks the delivery: the bucket lists it there.
    assert load_export.mark(REAL_RAW_ROOT, delivery / AUDIO) == delivery / MARK
    assert load_export.mark(REAL_RAW_ROOT, delivery / "deeper" / "x.json") == delivery / MARK
    # The export's folder in another letter case is the same folder on this laptop's disk.
    cased = REAL_RAW_ROOT.joinpath(*[part.upper() for part in EXPORT_DIR.parts], delivery.name)
    assert load_export.mark(REAL_RAW_ROOT, cased / AUDIO) == cased / MARK
    # A file in no delivery's folder has no mark.
    assert load_export.mark(REAL_RAW_ROOT, delivery.parent / "notes.json") is None
    assert load_export.mark(REAL_RAW_ROOT, delivery.parent / "delivered=x" / AUDIO) is None
    assert load_export.mark(REAL_RAW_ROOT, REAL_RAW_ROOT / "elsewhere" / "a" / "b.json") is None


@pytest.mark.parametrize("how", ["OFFLINE=1", "no bucket set"])
def test_a_top_up_that_stops_in_an_older_delivery_has_already_marked_a_newer_one_part_here(
    bucket, monkeypatch, capsys, how
):
    # Both deliveries are part here and neither is marked: each was copied while its
    # upload was unfinished. The older one's missing file is asked for first, and fails.
    land(REAL_RAW_ROOT, OLDER, files=FILES[:1])
    land(REAL_RAW_ROOT, files=FILES[:1])
    objects = {**in_the_bucket(OLDER, FILES[:2]), **in_the_bucket(DELIVERED, FILES[:2])}
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects, fetched=[])
    bucket.refuses("get_object", "AccessDenied")

    err = a_load_failure(*load(capsys), said=(API_UP_TO_DATE,))

    assert err == "Load failed: Could not read the bucket (AccessDenied).\n"
    # The newer one was never reached, and is marked all the same.
    assert mark_of().is_file()
    assert mark_of(OLDER).is_file()

    first_line = without_the_bucket(monkeypatch, how)
    result = load(capsys)

    assert a_load_failure(*result, said=(first_line,)) == incomplete_line()
    assert no_tables(REAL_WAREHOUSE)


@pytest.mark.parametrize("fails", ["the download", "the save"])
def test_a_top_up_that_fails_on_a_deliverys_first_file_marks_it_too(
    bucket, monkeypatch, capsys, fails
):
    objects = in_the_bucket()
    first = list(objects)[0]
    bucket.api_is_up_to_date()
    if fails == "the download":
        bucket.lists(EXPORT_PREFIX, [(key, len(data)) for key, data in objects.items()])
        bucket.refuses("get_object", "AccessDenied")
        line = "Load failed: Could not read the bucket (AccessDenied).\n"
    else:
        bucket.holds(EXPORT_PREFIX, objects, fetched=[first])
        line = "Load failed: Could not save a file from the bucket (OSError).\n"

    def full_disk(*args, **kwargs):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as for_this_load:
        if fails == "the save":
            for_this_load.setattr(raw_bucket.os, "replace", full_disk)
        assert a_load_failure(*load(capsys), said=(API_UP_TO_DATE,)) == line

    # The delivery's folder is here with no audio file in it, and it is marked.
    delivery = mark_of().parent
    assert [path.name for path in delivery.iterdir()] == [MARK]
    monkeypatch.setenv("OFFLINE", "1")

    err = a_load_failure(*load(capsys), said=(OFFLINE,))

    assert err == incomplete_line()
    assert "holds no audio file" not in err
    assert no_tables(REAL_WAREHOUSE)


def test_a_normal_run_after_one_that_stopped_finishes_the_copy_clears_the_mark_and_loads(
    bucket, capsys
):
    objects = in_the_bucket()
    first, *rest = list(objects)
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects, fetched=[first])
    bucket.refuses("get_object", "AccessDenied")
    a_load_failure(*load(capsys), said=(API_UP_TO_DATE,))
    assert mark_of().is_file()
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects, fetched=rest)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[1] == (
        f"Export top-up: {len(FILES)} files in the bucket, 1 already here, "
        f"{len(FILES) - 1} fetched."
    )
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)
    assert not list(Path("data").rglob(MARK))
    assert sorted(path.name for path in mark_of().parent.iterdir()) == sorted(
        name for name, _ in FILES
    )


def test_a_delivery_is_marked_from_before_its_first_file_is_saved_until_its_last_one_is(
    bucket, monkeypatch, capsys
):
    objects = in_the_bucket()
    names = [key.rsplit("/", 1)[1] for key in objects]
    seen = []
    taken_away = []
    save = raw_bucket.save
    unlink = Path.unlink

    def audio_files_here() -> list[str]:
        return sorted(each.name for each in mark_of().parent.glob("*.json"))

    def watched(path, data):
        seen.append((path.name, mark_of().is_file(), audio_files_here()))
        save(path, data)

    def watched_unlink(path, *args, **kwargs):
        if path.name == MARK and path.exists():
            taken_away.append(audio_files_here())
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(raw_bucket, "save", watched)
    monkeypatch.setattr(Path, "unlink", watched_unlink)
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert seen == [(name, True, names[:number]) for number, name in enumerate(names)]
    # The mark is taken away once, and not between two files: a top-up killed there would
    # leave a fragment with no mark on it.
    assert taken_away == [names]
    # Whole, it carries no mark, and nothing but its files is left in its folder.
    assert sorted(path.name for path in mark_of().parent.iterdir()) == names
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)


def test_every_delivery_with_a_file_to_come_is_marked_first_and_unmarked_once_whole(
    bucket, monkeypatch, capsys
):
    # Two deliveries, neither here. Both are marked before the first download, so a
    # top-up that stops in the older one leaves the newer one marked too. The older is
    # whole before the newer is begun, and its mark goes then.
    objects = {**in_the_bucket(OLDER, FILES[:2]), **in_the_bucket(DELIVERED, FILES[1:3])}
    seen = []
    save = raw_bucket.save

    def watched(path, data):
        seen.append((path.parent.name, mark_of(OLDER).is_file(), mark_of().is_file()))
        save(path, data)

    monkeypatch.setattr(raw_bucket, "save", watched)
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    older, newer = mark_of(OLDER).parent.name, mark_of().parent.name
    assert seen == [(older, True, True)] * 2 + [(newer, False, True)] * 2
    assert not list(Path("data").rglob(MARK))


def test_a_delivery_already_whole_here_is_never_marked(bucket, capsys):
    land(REAL_RAW_ROOT)
    delivery = mark_of().parent
    before = (files_under(REAL_RAW_ROOT), delivery.stat().st_mtime_ns)
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, in_the_bucket(), fetched=[])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    # A file made in the folder and taken away again would still change the folder's time.
    assert (files_under(REAL_RAW_ROOT), delivery.stat().st_mtime_ns) == before


@pytest.mark.parametrize("how", ["OFFLINE=1", "no bucket set"])
def test_a_new_file_in_the_bucket_for_a_delivery_already_here_marks_it_until_it_is_fetched(
    bucket, monkeypatch, capsys, how
):
    # The delivery is here but for its last file, and loaded: whole, as far as a load knows.
    land(REAL_RAW_ROOT, files=FILES[:-1])
    objects = in_the_bucket()
    *already, new = list(objects)
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, {key: objects[key] for key in already}, fetched=[])
    assert load(capsys)[0] == 0
    before = three_tables(REAL_WAREHOUSE)
    assert not mark_of().exists()
    # The bucket lists one more file for it now, and the download fails.
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects, fetched=[])
    bucket.refuses("get_object", "AccessDenied")
    a_load_failure(*load(capsys), said=(API_UP_TO_DATE,))
    assert mark_of().is_file()

    with monkeypatch.context() as for_this_load:
        first_line = without_the_bucket(for_this_load, how)
        assert a_load_failure(*load(capsys), said=(first_line,)) == incomplete_line()
    assert three_tables(REAL_WAREHOUSE) == before

    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, objects, fetched=[new])
    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert not mark_of().exists()
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)


def test_a_mark_left_on_a_copy_that_is_whole_is_cleared_by_the_next_top_up(
    bucket, monkeypatch, capsys
):
    # A top-up killed after its last file was saved and before the mark was taken away.
    land(REAL_RAW_ROOT)
    mark_of().touch()
    with monkeypatch.context() as for_this_load:
        for_this_load.setenv("OFFLINE", "1")
        assert a_load_failure(*load(capsys), said=(OFFLINE,)) == incomplete_line()
    assert no_tables(REAL_WAREHOUSE)
    bucket.api_is_up_to_date()
    bucket.holds(EXPORT_PREFIX, in_the_bucket(), fetched=[])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert bucket.operations() == ["ListObjectsV2", "ListObjectsV2"]
    assert not mark_of().exists()
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)


def test_a_mark_on_a_delivery_that_is_not_the_newest_does_not_stop_the_load(real_zone, capsys):
    # Only the newest delivery is read, so only its mark is looked for.
    land(REAL_RAW_ROOT, OLDER, FILES[:1])
    mark_of(OLDER).touch()
    land(REAL_RAW_ROOT)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)
    assert mark_of(OLDER).is_file()


def test_a_mark_that_cannot_be_written_stops_the_top_up_before_the_deliverys_first_download(
    bucket, monkeypatch, capsys
):
    tries = never_opened(monkeypatch)
    # A file stands where the folder of deliveries should be, so no mark can be made.
    (REAL_RAW_ROOT / EXPORT_DIR).parent.mkdir(parents=True)
    (REAL_RAW_ROOT / EXPORT_DIR).write_text("not a folder")
    bucket.api_is_up_to_date()
    bucket.lists(EXPORT_PREFIX, [(key, len(data)) for key, data in in_the_bucket().items()])

    result = load(capsys)

    err = a_load_failure(*result, said=(API_UP_TO_DATE,))
    assert err == "Load failed: Could not mark a copy as incomplete (NotADirectoryError).\n"
    assert bucket.operations() == ["ListObjectsV2", "ListObjectsV2"]
    assert tries == []


def test_the_apis_top_up_is_as_it_was_the_same_calls_lines_and_files_and_no_mark(
    bucket, monkeypatch, capsys
):
    staged = Path("staged")
    fake_api.write_responses(staged / S3_ROOT, WEEK[30:32])
    new = {
        path.relative_to(staged).as_posix(): path.read_bytes()
        for path in sorted(staged.rglob("*.json"))
    }
    assert len(new) == 2
    objects = in_the_bucket()
    before = set(files_under(REAL_RAW_ROOT))
    marks_at_each_save = []
    save = raw_bucket.save

    def watched(path, data):
        marks_at_each_save.append([each.as_posix() for each in REAL_RAW_ROOT.rglob(MARK)])
        save(path, data)

    monkeypatch.setattr(raw_bucket, "save", watched)
    bucket.holds(API_PREFIX, {**api_already_here(), **new}, fetched=list(new))
    bucket.holds(EXPORT_PREFIX, objects)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    # The API's part first: its listing, then its two new files. Then the export's.
    assert bucket.calls == [
        ("ListObjectsV2", {"Bucket": BUCKET, "Prefix": API_PREFIX}),
        *[("GetObject", {"Bucket": BUCKET, "Key": key}) for key in new],
        ("ListObjectsV2", {"Bucket": BUCKET, "Prefix": EXPORT_PREFIX}),
        *[("GetObject", {"Bucket": BUCKET, "Key": key}) for key in objects],
    ]
    assert out.splitlines()[:2] == [
        "Top-up: 32 files in the bucket, 30 already here, 2 fetched.",
        f"Export top-up: {len(FILES)} files in the bucket, 0 already here, {len(FILES)} fetched.",
    ]
    # No mark while the API's files were saved, and one, the delivery's, for the export's.
    assert marks_at_each_save == [[]] * 2 + [[mark_of().as_posix()]] * len(FILES)
    # What was written: the files the bucket listed, each in its place, and nothing else.
    assert set(files_under(REAL_RAW_ROOT)) == before | {
        here(key).as_posix() for key in [*new, *objects]
    }
    assert all(here(key).read_bytes() == data for key, data in {**new, **objects}.items())


# AC4: the three tables are replaced in one transaction.


def one_more_api_file() -> None:
    """A new plays file and a new playlist answer, which a load that commits would take."""
    later = WEEK[29][0] + timedelta(hours=1)
    fake_api.write_responses(REAL_RAW_ROOT, [(later, WEEK[29][1])])
    answer = playlist_path(REAL_RAW_ROOT, later, "0123456789abcdefABCDEF")
    answer.parent.mkdir(parents=True, exist_ok=True)
    answer.write_text('{"id": "0123456789abcdefABCDEF"}', encoding="utf-8")


def loaded_once(capsys) -> tuple:
    """A good load of a delivery in a real zone with no bucket set."""
    land(REAL_RAW_ROOT)
    code, out, err = load(capsys)
    assert (code, err) == (0, ""), err
    return three_tables(REAL_WAREHOUSE)


def rewrite(name: str, body: bytes) -> str:
    """Replace one landed file of the delivery. Returns its `source_file`."""
    export_path(REAL_RAW_ROOT, DELIVERED, name).write_bytes(body)
    return source_file(DELIVERED, name)


def with_a_field(records: list[dict], field: str, value="192.0.2.1") -> bytes:
    """A cleaned file whose third record also holds one more field."""
    changed = minus_ip(records)
    changed[2] = {**changed[2], field: value}
    return as_text(changed)


@pytest.mark.parametrize(
    "body",
    [
        as_text(FILES[1][1]),
        with_a_field(FILES[1][1], "ip_addr"),
        with_a_field(FILES[1][1], "IP_ADDR"),
        with_a_field(FILES[1][1], "Ip_Addr", None),
        as_text(minus_ip(FILES[1][1])).replace(b'"platform"', b'"ip\\u005faddr"', 1),
        as_text(minus_ip(FILES[1][1])).replace(b'"platform"', b'"IP\\u005fADDR"', 1),
        with_a_field(FILES[1][1], "note", "the ip_addr was here"),
        b'["ip_addr"]',
        b'[{"ts": "2030-01-01T00:00:00Z"}, ["IP_Addr"]]',
    ],
    ids=[
        "every record, as downloaded",
        "one record",
        "in capitals",
        "in mixed case, and null",
        "written with an escape",
        "written with an escape, in capitals",
        "inside a value",
        "in an array that holds no object",
        "in an item that is not an object",
    ],
)
def test_a_record_holding_ip_addr_stops_the_load_and_all_three_tables_are_what_they_were(
    real_zone, capsys, body
):
    before = loaded_once(capsys)
    # The API's tables would change too, if this load were kept.
    one_more_api_file()
    name = rewrite(FILES[1][0], body)

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert err == (
        f"Load failed: {name} holds ip_addr. A raw zone never holds it, so nothing was "
        "loaded.\n"
    )
    assert three_tables(REAL_WAREHOUSE) == before
    # No address, and nothing else of a record, is printed.
    assert "192.0.2" not in err


def test_a_first_load_that_meets_ip_addr_leaves_no_table_at_all(real_zone, capsys):
    land(REAL_RAW_ROOT)
    rewrite(FILES[0][0], as_text(FILES[0][1]))

    a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert no_tables(REAL_WAREHOUSE)


def test_ip_addr_in_an_older_delivery_is_never_read(real_zone, capsys):
    land(REAL_RAW_ROOT)
    older = export_path(REAL_RAW_ROOT, OLDER, FILES[0][0])
    older.parent.mkdir(parents=True)
    older.write_bytes(as_text(FILES[0][1]))

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES)


NOT_JSON = "is not valid JSON."
NOT_AN_ARRAY = "is not a JSON array of objects."


@pytest.mark.parametrize(
    "body, problem",
    [
        (b'{"ts": "2030-01-01T00:00:00Z"}', NOT_AN_ARRAY),
        (b"null", NOT_AN_ARRAY),
        (b'"text"', NOT_AN_ARRAY),
        (b"[1, 2]", NOT_AN_ARRAY),
        (b'[{"ts": "2030-01-01T00:00:00Z"}, "text"]', NOT_AN_ARRAY),
        (b'[{"ts": "2030-01-01T00:00:00Z"}, null]', NOT_AN_ARRAY),
        (b'[[{"ts": "2030-01-01T00:00:00Z"}]]', NOT_AN_ARRAY),
        (b'[{"ts": "2030-01-01T00:00:00Z"}', NOT_JSON),
        (b"", NOT_JSON),
    ],
    ids=[
        "an object",
        "null",
        "a text",
        "an array of numbers",
        "an array with a text in it",
        "an array with a null in it",
        "an array of arrays",
        "cut short",
        "no bytes",
    ],
)
def test_a_file_that_is_not_a_json_array_of_objects_stops_the_load_the_same_way(
    real_zone, capsys, body, problem
):
    before = loaded_once(capsys)
    one_more_api_file()
    name = rewrite(FILES[-1][0], body)

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert err == f"Load failed: {name} {problem}\n"
    assert three_tables(REAL_WAREHOUSE) == before


def test_the_first_file_that_fails_a_check_stops_the_load_whatever_a_later_one_holds(
    real_zone, capsys
):
    # The files are read one at a time, in the order of their names, and never all at
    # once: the first one a check refuses is the one named.
    before = loaded_once(capsys)
    one_more_api_file()
    names = sorted(name for name, _ in FILES)
    first = rewrite(names[0], with_a_field(dict(FILES)[names[0]], "ip_addr"))
    rewrite(names[-1], b"[{")

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert err == (
        f"Load failed: {first} holds ip_addr. A raw zone never holds it, so nothing was "
        "loaded.\n"
    )
    assert three_tables(REAL_WAREHOUSE) == before


def test_a_file_that_is_not_text_stops_the_load_and_names_only_the_kind_of_error(
    real_zone, capsys
):
    # DuckDB won't read a file that isn't UTF-8 as text, and its message names the file.
    before = loaded_once(capsys)
    one_more_api_file()
    name = rewrite(FILES[-1][0], b'[{"ts": "SECRET-PLAY-\xff\xfe"}]')

    err = a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert err == "Load failed: DuckDB stopped with InvalidInputException.\n"
    assert "SECRET-PLAY" not in err and name not in err
    assert three_tables(REAL_WAREHOUSE) == before


@pytest.mark.parametrize(
    "pattern", ["Streaming_History_Audio_203*.json", "Streaming_History_Audio_203?.json"]
)
def test_a_path_duckdb_reads_as_a_glob_stops_the_load_and_no_other_file_is_read(folder, pattern):
    # No name `find` gives has a glob character, and RAW_ROOT's are caught at the API's
    # files first. The check is made on the export's all the same, as
    # `raw_files.read_files` makes it on the API's: one path, one file, and that file.
    Path("Streaming_History_Audio_2030.json").write_bytes(as_text(minus_ip(RECORDS[:3])))
    if "*" in pattern:
        Path("Streaming_History_Audio_2031.json").write_bytes(as_text(minus_ip(RECORDS[3:6])))
    asked_for = load_export.ExportFile(Path(pattern), "a file of the export")

    with duckdb.connect() as con, pytest.raises(zones.LoadError) as stopped:
        load_export.check_file(con, asked_for)

    assert str(stopped.value) == (
        "DuckDB read other files than the ones found: a file went missing during the load, "
        "or RAW_ROOT has a glob character such as * or ?."
    )


def test_a_file_with_no_records_is_an_array_of_objects_and_loads_no_rows(real_zone, capsys):
    land(REAL_RAW_ROOT, files=[*FILES[:1], ("Streaming_History_Audio_2030.json", [])])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert export_rows(REAL_WAREHOUSE) == expected_rows(DELIVERED, FILES[:1])
    assert said(out)["Export files read"] == f"2, delivered {DELIVERED:%Y-%m-%d}"


def test_a_broken_api_file_leaves_the_exports_table_as_it_was_too(real_zone, capsys):
    before = loaded_once(capsys)
    land(REAL_RAW_ROOT, date(2031, 6, 1), FILES[:1])
    later = WEEK[29][0] + timedelta(hours=1)
    broken = playlist_path(REAL_RAW_ROOT, later, "0123456789abcdefABCDEF")
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_text("{not json", encoding="utf-8")

    a_load_failure(*load(capsys), said=(NO_BUCKET,))

    assert three_tables(REAL_WAREHOUSE) == before


def test_run_as_a_program_a_file_holding_ip_addr_is_one_plain_line_and_no_traceback(fake_zone):
    # `python -m` runs the runner's file under the name `__main__`. The failure the
    # export's loader raises must still be one the runner catches: both take `LoadError`
    # from ingestion/zones.py, so there is one copy of it.
    name = FILES[0][0]
    landed = export_path(zones.FAKE_RAW_ROOT, fake_export.FAKE_DELIVERED, name)
    landed.write_bytes(as_text(FILES[0][1]))

    result = subprocess.run(
        [sys.executable, "-m", "ingestion.load"],
        cwd=fake_zone,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == (
        f"Load failed: {source_file(fake_export.FAKE_DELIVERED, name)} holds ip_addr. "
        "A raw zone never holds it, so nothing was loaded.\n"
    )


# AC5: no delivery anywhere is not a failure.


def test_with_no_delivery_in_the_bucket_or_here_a_real_load_builds_an_empty_table_and_says_so(
    bucket, capsys
):
    bucket.api_is_up_to_date()
    bucket.lists(EXPORT_PREFIX, [])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[:3] == [
        API_UP_TO_DATE,
        "Export top-up: 0 files in the bucket, 0 already here, 0 fetched.",
        "Loaded the real raw zone into data/listening.duckdb",
    ]
    # One line about the export, and it is the last.
    assert export_lines(out) == [NO_EXPORT]
    assert out.count("plays_export") == 1
    assert columns(REAL_WAREHOUSE) == COLUMNS
    assert query(REAL_WAREHOUSE, "select count(*) from raw.plays_export") == [(0,)]
    assert query(REAL_WAREHOUSE, "select count(*) from raw.plays_api")[0][0] > 0


@pytest.mark.parametrize("how", ["no bucket set", "OFFLINE=1", "an empty folder"])
def test_with_no_delivery_here_and_no_top_up_the_table_is_empty_too(
    real_zone, monkeypatch, capsys, how
):
    if how == "OFFLINE=1":
        monkeypatch.setenv("OFFLINE", "1")
    if how == "an empty folder":
        (REAL_RAW_ROOT / EXPORT_DIR).mkdir(parents=True)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert export_lines(out) == [NO_EXPORT]
    assert columns(REAL_WAREHOUSE) == COLUMNS
    assert query(REAL_WAREHOUSE, "select count(*) from raw.plays_export") == [(0,)]


def test_an_empty_table_replaces_the_rows_of_a_delivery_that_is_gone(real_zone, capsys):
    loaded_once(capsys)
    for path in sorted((REAL_RAW_ROOT / EXPORT_DIR).rglob("*.json")):
        path.unlink()
    export_path(REAL_RAW_ROOT, DELIVERED, "x").parent.rmdir()

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert export_lines(out) == [NO_EXPORT]
    assert query(REAL_WAREHOUSE, "select count(*) from raw.plays_export") == [(0,)]


def test_a_fake_zone_with_no_export_builds_the_empty_table_too(folder, capsys):
    fake_api.write_responses(zones.FAKE_RAW_ROOT, WEEK)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert export_lines(out) == [NO_EXPORT]
    assert columns(FAKE_WAREHOUSE) == COLUMNS


# AC6: the row count, the date range and the profile.


def kind_of(record: dict) -> str:
    """What a record is a play of, read off its four URIs, apart from the loader."""
    track = record.get("spotify_track_uri") is not None
    episode = record.get("spotify_episode_uri") is not None
    audiobook = any(
        record.get(field) is not None for field in ("audiobook_uri", "audiobook_chapter_uri")
    )
    if track and not episode and not audiobook:
        return "track"
    if episode and not track and not audiobook:
        return "podcast"
    if audiobook and not track and not episode:
        return "audiobook"
    return "other"


def repeats(values: list) -> int:
    """How many of the values repeat one before them."""
    return len(values) - len(set(values))


def test_the_profile_of_the_fake_export_is_what_the_generator_made(fake_zone, capsys):
    made = minus_ip(RECORDS)
    kinds = [kind_of(record) for record in made]
    stamps = sorted(record["ts"] for record in made)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    printed = said(out)
    assert printed["Export files read"] == (
        f"{len(FILES)}, delivered {fake_export.FAKE_DELIVERED:%Y-%m-%d}"
    )
    assert printed["Rows in raw.plays_export"] == str(len(made))
    assert printed["Export date range (UTC)"] == f"{stamps[0]} to {stamps[-1]}"
    assert printed["Export rows with no ts"] == "0"
    assert printed["Export rows by kind"] == (
        f"{kinds.count('track')} tracks, {kinds.count('podcast')} podcast episodes, "
        f"{kinds.count('audiobook')} audiobook chapters, {kinds.count('other')} other"
    )
    assert printed["Export podcast share"] == f"{100 * kinds.count('podcast') / len(made):.1f}%"
    assert printed["Export exact duplicates"] == str(
        repeats([json.dumps(record) for record in made])
    )
    assert printed["Export rows repeating a ts and track URI"] == str(
        repeats([(record["ts"], record["spotify_track_uri"]) for record in made])
    )
    # Nulls by field: every field the records have, in their order, and no `ip_addr`.
    fields = [field for field in fake_export.FIELDS if field != "ip_addr"]
    assert printed["Export nulls by field"] == f"{len(fields)} fields"
    assert nulls_said(out) == [
        (field, sum(1 for record in made if record[field] is None)) for field in fields
    ]

    # What the generator sets out to make: one podcast episode, one audiobook chapter,
    # one record written twice, and a null in more than one field.
    assert (kinds.count("podcast"), kinds.count("audiobook"), kinds.count("other")) == (1, 1, 0)
    assert printed["Export exact duplicates"] == "1"
    assert dict(nulls_said(out))["spotify_track_uri"] == 2
    assert dict(nulls_said(out))["incognito_mode"] > 0
    assert dict(nulls_said(out))["ts"] == 0


def test_the_profile_of_an_invented_delivery_line_for_line(real_zone, capsys):
    track = {
        "ts": "2030-05-01T10:00:00Z",
        "ms_played": 1000,
        "spotify_track_uri": "spotify:track:aaaaaaaaaaaaaaaaaaaaaa",
        "spotify_episode_uri": None,
        "audiobook_uri": None,
        "audiobook_chapter_uri": None,
        "platform": "ios",
    }
    podcast = {
        **track,
        "ts": "2030-05-02T10:00:00Z",
        "spotify_track_uri": None,
        "spotify_episode_uri": "spotify:episode:bbbbbbbbbbbbbbbbbbbbbb",
    }
    # An audiobook chapter is known by either of its two URIs: one record has only the
    # chapter's, the next only the book's.
    audiobook = {
        **track,
        "ts": "2030-05-03T10:00:00Z",
        "spotify_track_uri": None,
        "audiobook_chapter_uri": "spotify:episode:cccccccccccccccccccccc",
    }
    whole_book = {
        **track,
        "ts": "2030-05-04T10:00:00Z",
        "spotify_track_uri": None,
        "audiobook_uri": "spotify:show:dddddddddddddddddddddd",
    }
    # A record with the URIs of two kinds is none of the three: it counts as other.
    track_and_episode = {
        **track,
        "ts": "2030-05-05T10:00:00Z",
        "spotify_episode_uri": podcast["spotify_episode_uri"],
    }
    episode_and_book = {
        **podcast,
        "ts": "2030-05-06T10:00:00Z",
        "audiobook_uri": whole_book["audiobook_uri"],
    }
    track_and_book = {
        **track,
        "ts": "2030-05-08T10:00:00Z",
        "audiobook_chapter_uri": audiobook["audiobook_chapter_uri"],
    }
    nothing = {**track, "ts": None, "ms_played": None, "spotify_track_uri": None}
    # The same play of the same track at the same moment, with another length: it repeats
    # a ts and a track URI, and is not an exact duplicate.
    same_moment = {**track, "ms_played": 2000}
    # Two records the same in ts, track URI and length, and different in one other field:
    # they repeat a ts and a track URI too, and are not exact duplicates either.
    once = {**track, "ts": "2030-05-07T10:00:00Z"}
    again = {**once, "platform": "osx"}
    # A record with a field the others lack, and without one they have.
    odd = {"ts": "2029-12-31T23:59:59Z", "spotify_track_uri": track["spotify_track_uri"], "x": 1}
    # Exact duplicates: the podcast written twice, and the track in both files. The two
    # podcast records share a ts and have no track URI, so they repeat no ts and track URI.
    first = [track, podcast, podcast, audiobook, whole_book, track_and_episode, track_and_book]
    second = [nothing, same_moment, track, odd, episode_and_book, once, again]
    land(
        REAL_RAW_ROOT,
        files=[
            ("Streaming_History_Audio_2029.json", first),
            ("Streaming_History_Audio_2030.json", second),
        ],
    )

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert export_lines(out) == [
        "Export files read: 2, delivered 2031-02-03",
        "Rows in raw.plays_export: 14",
        "Export date range (UTC): 2029-12-31T23:59:59Z to 2030-05-08T10:00:00Z",
        "Export rows with no ts: 1",
        "Export rows by kind: 6 tracks, 2 podcast episodes, 2 audiobook chapters, 4 other",
        "Export podcast share: 14.3%",
        "Export exact duplicates: 2",
        "Export rows repeating a ts and track URI: 3",
        "Export nulls by field: 8 fields",
        "  ts: 1",
        "  ms_played: 2",
        "  spotify_track_uri: 6",
        "  spotify_episode_uri: 10",
        "  audiobook_uri: 12",
        "  audiobook_chapter_uri: 12",
        "  platform: 1",
        "  x: 13",
    ]


def test_only_rows_with_both_a_ts_and_a_track_uri_can_repeat_one(real_zone, capsys):
    track = {
        "ts": "2030-05-01T10:00:00Z",
        "ms_played": 1000,
        "spotify_track_uri": "spotify:track:aaaaaaaaaaaaaaaaaaaaaa",
        "spotify_episode_uri": None,
    }
    # Two different podcast episodes in the same second: neither has a track URI.
    episode = {
        **track,
        "ts": "2030-05-02T10:00:00Z",
        "spotify_track_uri": None,
        "spotify_episode_uri": "spotify:episode:bbbbbbbbbbbbbbbbbbbbbb",
    }
    another = {**episode, "spotify_episode_uri": "spotify:episode:cccccccccccccccccccccc"}
    # Two records of one track with no ts, and one whose ts can't be read: no moment to repeat.
    no_ts = {**track, "ts": None}
    no_ts_either = {**no_ts, "ms_played": 2000}
    unreadable = {**track, "ts": "not a time", "ms_played": 3000}
    # The one repeat: the same track at the same moment, with another length.
    same_moment = {**track, "ms_played": 4000}
    land(
        REAL_RAW_ROOT,
        files=[
            (
                "Streaming_History_Audio_2030.json",
                [track, episode, another, no_ts, no_ts_either, unreadable, same_moment],
            )
        ],
    )

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    printed = said(out)
    assert printed["Rows in raw.plays_export"] == "7"
    assert printed["Export rows with no ts"] == "3"
    assert printed["Export exact duplicates"] == "0"
    assert printed["Export rows repeating a ts and track URI"] == "1"


def test_nulls_by_field_are_counted_across_files_in_the_order_the_fields_are_first_met(
    real_zone, capsys
):
    # `b` is first met in the first file's second record, and `c` in the second file's
    # first record, before the fields that record shares with the first file. `e` is null
    # in one file and missing in the other. `d` is first met last of all.
    first = [
        {"ts": "2030-05-01T10:00:00Z", "a": 1},
        {"ts": "2030-05-02T10:00:00Z", "a": None, "b": None, "e": None},
        {"ts": "2030-05-03T10:00:00Z", "a": 2, "b": 5},
    ]
    second = [
        {"c": "x", "ts": "2030-05-04T10:00:00Z", "a": 3},
        {"d": 1, "c": None, "ts": None, "a": 4},
    ]
    land(
        REAL_RAW_ROOT,
        files=[
            ("Streaming_History_Audio_2029.json", first),
            ("Streaming_History_Audio_2030.json", second),
        ],
    )

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert export_lines(out) == [
        "Export files read: 2, delivered 2031-02-03",
        "Rows in raw.plays_export: 5",
        "Export date range (UTC): 2030-05-01T10:00:00Z to 2030-05-04T10:00:00Z",
        "Export rows with no ts: 1",
        "Export rows by kind: 0 tracks, 0 podcast episodes, 0 audiobook chapters, 5 other",
        "Export podcast share: 0.0%",
        "Export exact duplicates: 0",
        "Export rows repeating a ts and track URI: 0",
        "Export nulls by field: 6 fields",
        "  ts: 1",
        "  a: 1",
        "  b: 4",
        "  e: 5",
        "  c: 4",
        "  d: 4",
    ]


def test_a_delivery_with_no_records_prints_its_counts_and_no_share(real_zone, capsys):
    land(REAL_RAW_ROOT, files=[("Streaming_History_Audio_2030.json", [])])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert export_lines(out) == [
        "Export files read: 1, delivered 2031-02-03",
        "Rows in raw.plays_export: 0",
        "Export date range (UTC): no rows with a ts",
        "Export rows with no ts: 0",
        "Export rows by kind: 0 tracks, 0 podcast episodes, 0 audiobook chapters, 0 other",
        "Export podcast share: no rows",
        "Export exact duplicates: 0",
        "Export rows repeating a ts and track URI: 0",
        "Export nulls by field: 0 fields",
    ]


def test_the_load_prints_on_the_terminal_and_writes_nothing_but_the_warehouse(
    fake_zone, capsys
):
    before = set(Path(".").rglob("*"))

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    new = {path for path in set(Path(".").rglob("*")) - before if path.is_file()}
    assert {path.name for path in new} <= {"listening.duckdb", "listening.duckdb.wal"}
    assert FAKE_WAREHOUSE in new


def test_the_exports_loader_keeps_no_log_and_writes_no_file_of_its_own():
    source = (ROOT / "ingestion" / "export" / "load_export.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert not imported & {"logging", "requests", "urllib", "http", "socket", "subprocess"}
    used = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not used & {
        "write_text",
        "write_bytes",
        "set_stream_logger",
        "set_file_logger",
        "getLogger",
    }
    assert "open(" not in source
    # It prints nothing itself: the lines go back to the loader, which prints them.
    assert "print(" not in source


def test_the_exports_loader_is_not_in_the_lambda_zip_and_nothing_in_it_imports_it():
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
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "load_export" not in text and "load_api" not in text, name


def test_make_load_still_has_one_entry_point_the_api_loaders():
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8").splitlines()

    (target,) = [line for line in makefile if line.startswith("load:")]
    assert makefile[makefile.index(target) + 1] == "\t$(PY) -m ingestion.load"
    assert not any("ingestion.export.load_export" in line for line in makefile)
    # The export's file can't be run by itself.
    source = (ROOT / "ingestion" / "export" / "load_export.py").read_text(encoding="utf-8")
    assert "__main__" not in source
