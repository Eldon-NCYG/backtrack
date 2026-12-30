"""Tests for `make load`: the raw zone into the warehouse's two raw tables.

Fake data only. Each test builds its raw zone in a temporary folder from the fake
generator's functions and runs the loader there, so no test reads real plays. None can
reach AWS either: the top-up's tests hand the loader a real boto3 client whose calls are
answered by botocore's Stubber, and a test that asks for a client any other way fails.
"""

import ast
import copy
import dataclasses
import io
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3
import botocore.session
import duckdb
import pytest
import urllib3.exceptions
from botocore.exceptions import (
    EndpointConnectionError,
    LoginInsufficientPermissions,
    LoginRefreshRequired,
    LoginTokenLoadError,
    MissingDependencyException,
    NoCredentialsError,
    ProfileNotFound,
)
from botocore.response import StreamingBody
from botocore.stub import Stubber

from ingestion import fake as make_fake
from ingestion import load as make_load
from ingestion import warehouse_path, zones
from ingestion.api import fake_api, load_api
from ingestion.api.sync_recently_played import MAX_BYTES
from ingestion.export import fake_export
from ingestion.raw_zone import PLAYLIST_DIR, S3_ROOT, SOURCE_DIR, playlist_path, raw_path

ROOT = Path(__file__).resolve().parents[1]
FAKE_WAREHOUSE = Path("data/fake/listening.duckdb")
REAL_WAREHOUSE = Path("data/listening.duckdb")
REAL_RAW_ROOT = Path("data/raw")

# The default fake week, built once: every test that writes it gets its own copy on disk.
WEEK = fake_api.build_responses(seed=1, days=7)
ANSWERS = fake_api.build_playlist_answers(seed=1, days=7)
PLAYLISTS = fake_api.build_week(seed=1, days=7)[1]

PLAYED = "%Y-%m-%dT%H:%M:%S.%gZ"  # Spotify's played_at format, in DuckDB's strftime
FETCHED = "%Y-%m-%dT%H:%M:%SZ"


def items_of(responses) -> list[dict]:
    return [item for _, response in responses for item in response["items"]]


def plays_in(response: dict) -> set[tuple[str, str]]:
    return {(item["played_at"], item["track"]["id"]) for item in response["items"]}


def source_file(fetched_at: datetime) -> str:
    """Where a plays response sits inside a raw zone, as `source_file` gives it."""
    return raw_path(Path(), fetched_at).as_posix()


def stamp(fetched_at: datetime) -> str:
    return f"{fetched_at:%Y-%m-%dT%H:%M:%SZ}"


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

    `make test` passes on .env, so RAW_BUCKET and AWS_PROFILE can name the real bucket and
    a real sign-in. The loader's own way to a client and boto3's are all replaced, so a
    client made anywhere in the loader is caught, not only one made through `s3_client`.
    The top-up's tests swap in a stubbed client (the `bucket` fixture). Gives the routes
    a client was asked for by, which stays empty.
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
def fake_week(folder):
    """The default fake week, written where `make fake` writes it."""
    fake_api.write_responses(zones.FAKE_RAW_ROOT, WEEK)
    fake_api.write_playlist_answers(zones.FAKE_RAW_ROOT, ANSWERS)
    return folder


@pytest.fixture
def real_zone(folder, monkeypatch):
    """A real zone's settings, with fake plays standing in for real ones in data/raw."""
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


def summary(out: str) -> dict[str, str]:
    """The `label: value` lines the loader prints, after the line naming the zone."""
    lines = out.splitlines()
    (zone_line,) = [n for n, line in enumerate(lines) if line.startswith("Loaded the ")]
    return dict(line.split(": ", 1) for line in lines[zone_line + 1 :] if not line.startswith(" "))


def query(warehouse: Path, sql: str, params=None) -> list[tuple]:
    with duckdb.connect(str(warehouse), read_only=True) as con:
        con.execute("set TimeZone = 'UTC'")
        return con.execute(sql, params or []).fetchall()


def plays_rows(warehouse: Path = FAKE_WAREHOUSE) -> list[tuple]:
    return query(
        warehouse,
        "select * exclude (loaded_at) from raw.plays_api order by source_file, position",
    )


def playlist_rows(warehouse: Path = FAKE_WAREHOUSE) -> list[tuple]:
    return query(
        warehouse,
        "select * exclude (loaded_at) from raw.playlists_api order by source_file",
    )


def no_tables(warehouse: Path) -> bool:
    """True if a load left no table behind: no warehouse file, or an empty one."""
    if not warehouse.exists():
        return True
    return query(warehouse, "select count(*) from information_schema.tables") == [(0,)]


def write_plays(root: Path, fetched_at: datetime, items: list[dict]) -> None:
    body = {"href": fake_api.HREF, "limit": 50, "next": None, "cursors": None, "items": items}
    fake_api.write_responses(root, [(fetched_at, body)])


# What a real load says first when no bucket is set, as in the `real_zone` fixture.
NO_BUCKET = "No RAW_BUCKET set: loading the local copy only."


def a_load_failure(code: int, out: str, err: str, said: str = "") -> str:
    """The one line a failed load prints. Fails the test if it printed more, or exited 0.

    `said` is the line a real load printed before the load began, if it got that far.
    """
    assert code == 1
    assert out == (f"{said}\n" if said else "")
    assert err.count("\n") == 1, err
    assert err.startswith("Load failed: ")
    assert "Traceback" not in err
    return err


# AC1: which zone, and the two tables in the fake warehouse.


def test_make_fake_then_make_load_with_no_env_file_builds_the_three_tables_in_the_fake_warehouse(
    tmp_path,
):
    (tmp_path / "Makefile").write_text((ROOT / "Makefile").read_text())
    assert not (tmp_path / ".env").exists()
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT)}

    for target in ("fake", "load"):
        result = subprocess.run(
            ["make", "-s", "--no-print-directory", target, f"PY={sys.executable}"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr

    assert result.stdout.splitlines()[0] == f"Loaded the fake raw zone into {FAKE_WAREHOUSE}"
    warehouse = tmp_path / FAKE_WAREHOUSE
    tables = query(
        warehouse,
        "select table_schema, table_name from information_schema.tables order by all",
    )
    # The export's table is the third: `make fake` lands a fake export, and it is loaded.
    # The table of responses is the API's own third, built from the plays' files. The
    # track lookups' is the last: `make fake` writes fake answers too.
    assert tables == [
        ("raw", "playlists_api"),
        ("raw", "plays_api"),
        ("raw", "plays_export"),
        ("raw", "responses_api"),
        ("raw", "tracks"),
    ]
    assert query(warehouse, "select count(*) from raw.responses_api") == [(len(WEEK),)]
    assert query(warehouse, "select count(*) from raw.plays_api") == [(len(items_of(WEEK)),)]
    assert query(warehouse, "select count(*) from raw.playlists_api") == [(len(ANSWERS),)]
    records = sum(len(records) for _, records in fake_export.build_export(1, WEEK))
    assert query(warehouse, "select count(*) from raw.plays_export") == [(records,)]
    assert records > 0
    assert not (tmp_path / REAL_WAREHOUSE).exists()


def test_the_cleaned_export_in_the_fake_raw_zone_changes_nothing_about_the_apis_two_tables(
    folder, monkeypatch, capsys
):
    # `make fake` lands the cleaned fake export in the fake raw zone too, and the loader
    # builds raw.plays_export from it. The API's two tables hold the same rows with the
    # export there or not, and the lines about them are the same.
    from ingestion.raw_zone import EXPORT_DIR

    monkeypatch.setattr(sys, "argv", ["fake"])
    make_fake.main()
    capsys.readouterr()
    landed = zones.FAKE_RAW_ROOT / EXPORT_DIR
    assert list(landed.rglob("Streaming_History_Audio_*.json"))

    code, with_the_export, err = load(capsys)
    assert (code, err) == (0, "")
    rows = (plays_rows(), playlist_rows())
    assert query(FAKE_WAREHOUSE, "select count(*) from raw.plays_export")[0][0] > 0
    shutil.rmtree(landed)
    code, without_it, err = load(capsys)

    assert (code, err) == (0, "")
    # The API's report is its twelve lines, the same both times. Only what follows differs:
    # the export's lines, then the one line about the fake answers to the track lookups.
    assert with_the_export.splitlines()[:12] == without_it.splitlines()[:12]
    assert without_it.splitlines()[12:] == [NO_EXPORT, FAKE_TRACKS]
    assert with_the_export.splitlines()[12].startswith("Export files read: ")
    assert with_the_export.splitlines()[-1] == FAKE_TRACKS
    assert (plays_rows(), playlist_rows()) == rows
    # The counts are the API week's own, as before the export was there.
    assert summary(with_the_export)["Rows in raw.plays_api"] == str(len(items_of(WEEK)))
    empty = sum(1 for _, response in WEEK if not response["items"])
    assert summary(with_the_export)["Plays files read"] == f"{len(WEEK)} ({empty} empty)"
    tables = query(
        FAKE_WAREHOUSE, "select table_name from information_schema.tables order by table_name"
    )
    # With the export gone from the zone, its table is still there, and empty. The track
    # lookups' table is the fourth.
    assert tables == [
        ("playlists_api",),
        ("plays_api",),
        ("plays_export",),
        ("responses_api",),
        ("tracks",),
    ]
    assert query(FAKE_WAREHOUSE, "select count(*) from raw.plays_export") == [(0,)]


def test_with_no_raw_root_the_fake_zone_is_loaded(fake_week, capsys):
    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "Loaded the fake raw zone into data/fake/listening.duckdb"
    assert len(plays_rows()) == len(items_of(WEEK))


def test_fake_1_loads_the_fake_zone_even_when_raw_root_and_warehouse_are_set(
    real_zone, monkeypatch, capsys
):
    fake_api.write_responses(zones.FAKE_RAW_ROOT, WEEK)
    monkeypatch.setenv("FAKE", "1")

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "Loaded the fake raw zone into data/fake/listening.duckdb"
    assert len(plays_rows()) == len(items_of(WEEK))
    assert not REAL_WAREHOUSE.exists()


def test_fake_takes_only_1_or_nothing(fake_week, monkeypatch, capsys):
    monkeypatch.setenv("FAKE", "yes")

    err = a_load_failure(*load(capsys))

    assert err == "Load failed: FAKE must be 1 or left empty.\n"
    assert not FAKE_WAREHOUSE.exists()


def test_with_raw_root_and_warehouse_set_the_real_zone_is_loaded(real_zone, capsys):
    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    # No RAW_BUCKET here, so nothing is fetched and the first line says so.
    assert out.splitlines()[:2] == [
        NO_BUCKET,
        "Loaded the real raw zone into data/listening.duckdb",
    ]
    assert len(plays_rows(REAL_WAREHOUSE)) == len(items_of(WEEK[:30]))
    assert not FAKE_WAREHOUSE.exists()


def test_a_real_zone_with_no_warehouse_set_is_refused(real_zone, monkeypatch, capsys):
    monkeypatch.delenv("WAREHOUSE")

    err = a_load_failure(*load(capsys))

    assert "WAREHOUSE is not set." in err
    assert not REAL_WAREHOUSE.exists()


# AC2: one row per item of every response, each saying where it came from.


def test_plays_api_has_one_row_for_every_item_of_every_response(fake_week, capsys):
    assert load(capsys)[0] == 0

    expected = sorted(
        (
            1,
            fetched_at.isoformat(),
            position,
            item["played_at"],
            item["track"]["id"],
            item,
            source_file(fetched_at),
        )
        for fetched_at, response in WEEK
        for position, item in enumerate(response["items"])
    )
    got = query(
        FAKE_WAREHOUSE,
        f"""
        select
            user_id,
            strftime(fetched_at, '%Y-%m-%dT%H:%M:%S+00:00'),
            position,
            strftime(played_at, '{PLAYED}'),
            track_id,
            item,
            source_file
        from raw.plays_api
        """,
    )
    assert sorted((*row[:5], json.loads(row[5]), row[6]) for row in got) == expected
    # Position 0 is the first item in the response, which the API gives newest first.
    assert len(got) == len(items_of(WEEK)) == 6806


def test_plays_api_columns_and_types(fake_week, capsys):
    assert load(capsys)[0] == 0

    columns = query(
        FAKE_WAREHOUSE,
        "select column_name, data_type from information_schema.columns "
        "where table_schema = 'raw' and table_name = 'plays_api' order by ordinal_position",
    )
    assert columns == [
        ("user_id", "INTEGER"),
        ("fetched_at", "TIMESTAMP WITH TIME ZONE"),
        ("position", "INTEGER"),
        ("played_at", "TIMESTAMP WITH TIME ZONE"),
        ("track_id", "VARCHAR"),
        ("item", "JSON"),
        ("source_file", "VARCHAR"),
        ("loaded_at", "TIMESTAMP WITH TIME ZONE"),
    ]


# raw.responses_api: one row for every saved response, an empty one included.


def response_rows(warehouse: Path = FAKE_WAREHOUSE) -> list[tuple]:
    return query(
        warehouse,
        "select * exclude (loaded_at) from raw.responses_api order by source_file",
    )


def test_responses_api_has_one_row_for_every_saved_response_an_empty_one_included(
    fake_week, capsys
):
    assert load(capsys)[0] == 0

    expected = sorted(
        (1, fetched_at.isoformat(), source_file(fetched_at), len(response["items"]))
        for fetched_at, response in WEEK
    )
    got = query(
        FAKE_WAREHOUSE,
        """
        select
            user_id,
            strftime(fetched_at, '%Y-%m-%dT%H:%M:%S+00:00'),
            source_file,
            plays
        from raw.responses_api
        """,
    )
    assert sorted(got) == expected
    assert len(got) == len(WEEK)
    # The fake week has empty responses, and each has its row here and none in raw.plays_api.
    empty = {source_file(fetched_at) for fetched_at, response in WEEK if not response["items"]}
    assert empty
    assert {file for _, _, file, plays in got if plays == 0} == empty
    with_plays = {
        file for (file,) in query(FAKE_WAREHOUSE, "select source_file from raw.plays_api")
    }
    assert not with_plays & empty
    assert with_plays | empty == {file for _, _, file, _ in got}


def test_responses_api_counts_every_item_a_response_holds_readable_or_not(folder, capsys):
    """`plays` is how many items the response held, not how many could be read."""
    fetched_at, response = next(pair for pair in WEEK if len(pair[1]["items"]) >= 3)
    items = copy.deepcopy(response["items"][:3])
    items[0]["played_at"] = "not a time"
    items[1]["track"]["id"] = None
    write_plays(zones.FAKE_RAW_ROOT, fetched_at, items)

    assert load(capsys)[0] == 0

    assert response_rows() == [(1, fetched_at, source_file(fetched_at), 3)]


def test_responses_api_columns_and_types(fake_week, capsys):
    assert load(capsys)[0] == 0

    columns = query(
        FAKE_WAREHOUSE,
        "select column_name, data_type from information_schema.columns "
        "where table_schema = 'raw' and table_name = 'responses_api' order by ordinal_position",
    )
    assert columns == [
        ("user_id", "INTEGER"),
        ("fetched_at", "TIMESTAMP WITH TIME ZONE"),
        ("source_file", "VARCHAR"),
        ("plays", "INTEGER"),
        ("loaded_at", "TIMESTAMP WITH TIME ZONE"),
    ]


def test_a_second_run_gives_the_same_responses_apart_from_loaded_at(fake_week, capsys):
    assert load(capsys)[0] == 0
    responses = response_rows()
    first = loaded_at("responses_api")
    # One load, one moment: the plays' table carries the same one.
    assert len(first) == 1
    assert loaded_at("plays_api") == first

    assert load(capsys)[0] == 0

    assert response_rows() == responses
    second = loaded_at("responses_api")
    assert len(second) == 1
    assert second[0][0] > first[0][0]


def test_a_run_that_fails_part_way_leaves_the_responses_as_they_were(fake_week, capsys):
    assert load(capsys)[0] == 0
    responses, stamps = response_rows(), loaded_at("responses_api")

    # A new plays file, which the table would take, then a broken playlist answer, which
    # stops the load after the table is replaced.
    later = WEEK[-1][0] + timedelta(hours=1)
    write_plays(zones.FAKE_RAW_ROOT, later, WEEK[-1][1]["items"])
    broken = playlist_path(zones.FAKE_RAW_ROOT, later, PLAYLISTS[0]["id"])
    broken.write_text("{not json", encoding="utf-8")

    a_load_failure(*load(capsys))

    assert response_rows() == responses
    assert loaded_at("responses_api") == stamps


def test_a_load_changes_no_file_of_the_raw_zone(fake_week, capsys):
    def listing() -> dict:
        return {
            path: (path.stat().st_size, path.stat().st_mtime_ns, path.read_bytes())
            for path in sorted(zones.FAKE_RAW_ROOT.rglob("*"))
            if path.is_file()
        }

    before = listing()

    assert load(capsys)[0] == 0

    assert listing() == before


def test_the_different_plays_equal_what_the_generator_made(fake_week, capsys):
    code, out, _ = load(capsys)

    assert code == 0
    made = {(item["played_at"], item["track"]["id"]) for item in items_of(WEEK)}
    assert summary(out)["Different plays"] == str(len(made)) == "248"
    different = query(
        FAKE_WAREHOUSE,
        f"""
        with different as (
            select distinct
                strftime(played_at, '{PLAYED}') as played_at,
                track_id
            from raw.plays_api
        )
        select
            played_at,
            track_id
        from different
        """,
    )
    assert set(different) == made


def test_an_item_with_a_null_context_or_no_track_id_still_gets_its_row(folder, capsys):
    track = copy.deepcopy(WEEK[100][1]["items"][0]["track"])
    no_id = {key: value for key, value in track.items() if key != "id"}
    items = [
        {"track": track, "played_at": "2026-11-02T10:00:03.000Z", "context": None},
        {"track": None, "played_at": "2026-11-02T10:00:02.000Z", "context": None},
        {"track": no_id, "played_at": "2026-11-02T10:00:01.000Z", "context": None},
        {"track": track, "context": None},
    ]
    write_plays(zones.FAKE_RAW_ROOT, datetime(2026, 11, 2, 11, tzinfo=UTC), items)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    rows = query(
        FAKE_WAREHOUSE,
        "select position, track_id, played_at is null from raw.plays_api order by position",
    )
    assert rows == [
        (0, track["id"], False),
        (1, None, False),
        (2, None, False),
        (3, track["id"], True),
    ]
    numbers = summary(out)
    assert numbers["Rows in raw.plays_api"] == "4"
    # A missing track ID is counted as a play of its own, not lost.
    assert numbers["Different plays"] == "4"
    assert numbers["Rows with no played_at"] == "1"
    assert numbers["Rows with no track ID"] == "2"


# AC3: the key is played_at plus the track ID.


def test_two_tracks_with_the_same_played_at_are_two_plays(fake_week, capsys):
    code, out, _ = load(capsys)

    assert code == 0
    shared = query(
        FAKE_WAREHOUSE,
        """
        with plays as (
            select distinct
                played_at,
                track_id
            from raw.plays_api
        )
        select
            count(*)
        from plays
        group by played_at
        having count(*) > 1
        """,
    )
    # The generator copies one played_at onto the next track, as a live response did.
    assert shared == [(2,)]
    assert summary(out)["Key check, responses with the same played_at and track ID twice"] == "0"


def test_the_key_check_counts_a_response_that_holds_the_same_play_twice(folder, capsys):
    fetched_at, response = copy.deepcopy(WEEK[100])
    response["items"].insert(1, copy.deepcopy(response["items"][0]))
    fake_api.write_responses(zones.FAKE_RAW_ROOT, [WEEK[99], (fetched_at, response)])

    code, out, _ = load(capsys)

    assert code == 0
    numbers = summary(out)
    assert numbers["Key check, responses with the same played_at and track ID twice"] == "1"
    # Both copies are kept: raw holds the response as delivered.
    assert numbers["Rows in raw.plays_api"] == str(
        len(WEEK[99][1]["items"]) + len(response["items"])
    )


def with_repeats(pair: tuple[datetime, dict], positions: list[int]) -> tuple[datetime, dict]:
    """A copy of a response with the items at `positions` each saved twice."""
    fetched_at, response = copy.deepcopy(pair)
    for position in sorted(positions, reverse=True):
        response["items"].insert(position + 1, copy.deepcopy(response["items"][position]))
    return fetched_at, response


@pytest.mark.parametrize(
    "repeats, counted",
    [({100: [0, 1]}, 1), ({99: [0], 100: [0]}, 2)],
    ids=["two pairs in one response", "one pair in each of two responses"],
)
def test_the_key_check_counts_responses_not_repeated_pairs(folder, capsys, repeats, counted):
    responses = [with_repeats(WEEK[index], repeats.get(index, [])) for index in (99, 100)]
    assert all(len(WEEK[index][1]["items"]) >= 2 for index in (99, 100))
    fake_api.write_responses(zones.FAKE_RAW_ROOT, responses)

    code, out, _ = load(capsys)

    assert code == 0
    key_check = summary(out)["Key check, responses with the same played_at and track ID twice"]
    assert key_check == str(counted)


# AC4: one playlists_api row per answer file.


def test_playlists_api_has_one_row_per_answer_file(fake_week, capsys):
    code, out, _ = load(capsys)

    assert code == 0
    expected = sorted(
        (
            1,
            fetched_at.isoformat(),
            playlist_id,
            answer,
            playlist_path(Path(), fetched_at, playlist_id).as_posix(),
        )
        for fetched_at, playlist_id, answer in ANSWERS
    )
    got = query(
        FAKE_WAREHOUSE,
        """
        select
            user_id,
            strftime(fetched_at, '%Y-%m-%dT%H:%M:%S+00:00'),
            playlist_id,
            answer,
            source_file
        from raw.playlists_api
        """,
    )
    assert sorted((*row[:3], json.loads(row[3]), row[4]) for row in got) == expected
    answered = {playlist_id for _, playlist_id, _ in ANSWERS}
    assert summary(out)["Playlist answers in raw.playlists_api"] == (
        f"{len(ANSWERS)}, from {len(answered)} different playlists"
    )


def test_the_unreadable_playlist_has_no_row_and_the_renamed_one_has_both_names(fake_week, capsys):
    assert load(capsys)[0] == 0

    def names(playlist_id: str) -> list[str]:
        rows = query(
            FAKE_WAREHOUSE,
            "select distinct answer ->> 'name' from raw.playlists_api "
            "where playlist_id = ? order by 1",
            [playlist_id],
        )
        return [name for (name,) in rows]

    assert names(PLAYLISTS[fake_api.UNREADABLE]["id"]) == []
    first_name = PLAYLISTS[fake_api.RENAMED]["name"]
    assert names(PLAYLISTS[fake_api.RENAMED]["id"]) == [first_name, f"{first_name}, renamed"]
    assert names(PLAYLISTS[fake_api.PRIVATE]["id"]) == [PLAYLISTS[fake_api.PRIVATE]["name"]]


def test_playlists_api_columns_and_types(fake_week, capsys):
    assert load(capsys)[0] == 0

    columns = query(
        FAKE_WAREHOUSE,
        "select column_name, data_type from information_schema.columns "
        "where table_schema = 'raw' and table_name = 'playlists_api' order by ordinal_position",
    )
    assert columns == [
        ("user_id", "INTEGER"),
        ("fetched_at", "TIMESTAMP WITH TIME ZONE"),
        ("playlist_id", "VARCHAR"),
        ("answer", "JSON"),
        ("source_file", "VARCHAR"),
        ("loaded_at", "TIMESTAMP WITH TIME ZONE"),
    ]


def test_a_zone_with_plays_but_no_playlists_folder_gets_an_empty_playlists_table(real_zone, capsys):
    assert not (REAL_RAW_ROOT / "spotify_api" / "playlists").exists()

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert query(REAL_WAREHOUSE, "select count(*) from raw.playlists_api") == [(0,)]
    assert "Playlist answers in raw.playlists_api: 0, from 0 different playlists" in (
        out.splitlines()
    )


# AC5: safe to re-run, and a failed run changes nothing.


def loaded_at(table: str, warehouse: Path = FAKE_WAREHOUSE) -> list[tuple]:
    return query(warehouse, f"select distinct loaded_at from raw.{table}")


def test_a_second_run_gives_the_same_rows_apart_from_loaded_at(fake_week, capsys):
    assert load(capsys)[0] == 0
    plays, playlists = plays_rows(), playlist_rows()
    first = loaded_at("plays_api")
    # One load, one moment: both tables carry it.
    assert len(first) == 1
    assert loaded_at("playlists_api") == first

    assert load(capsys)[0] == 0

    assert plays_rows() == plays
    assert playlist_rows() == playlists
    second = loaded_at("plays_api")
    assert len(second) == 1
    assert second[0][0] > first[0][0]


def test_a_run_that_fails_part_way_leaves_the_earlier_tables_as_they_were(fake_week, capsys):
    assert load(capsys)[0] == 0
    plays, playlists = plays_rows(), playlist_rows()
    stamps = loaded_at("plays_api"), loaded_at("playlists_api")

    # A new plays file, which the first table would take, then a broken playlist answer,
    # which stops the load after that table is replaced.
    later = WEEK[-1][0] + timedelta(hours=1)
    write_plays(zones.FAKE_RAW_ROOT, later, WEEK[-1][1]["items"])
    broken = playlist_path(zones.FAKE_RAW_ROOT, later, PLAYLISTS[0]["id"])
    broken.write_text("{not json", encoding="utf-8")

    err = a_load_failure(*load(capsys))

    assert playlist_path(Path(), later, PLAYLISTS[0]["id"]).as_posix() in err
    assert plays_rows() == plays
    assert playlist_rows() == playlists
    assert (loaded_at("plays_api"), loaded_at("playlists_api")) == stamps


# AC6: which files are read, and the files that stop a load.


def test_partial_and_non_json_files_are_ignored_and_an_empty_response_counts_as_a_file(
    folder, capsys
):
    first_fetch, empty = WEEK[0]
    assert empty["items"] == []
    fake_api.write_responses(zones.FAKE_RAW_ROOT, [WEEK[0], WEEK[100]])
    day = raw_path(zones.FAKE_RAW_ROOT, WEEK[100][0]).parent
    (day / "20261105T100000Z.json.4242.partial").write_text("{half a fi", encoding="utf-8")
    (day / "notes.txt").write_text("not a response", encoding="utf-8")
    (day / "20261105T110000Z.json.gz").write_bytes(b"\x1f\x8b")

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    numbers = summary(out)
    assert numbers["Plays files read"] == "2 (1 empty)"
    assert numbers["Rows in raw.plays_api"] == str(len(WEEK[100][1]["items"]))
    files = query(FAKE_WAREHOUSE, "select distinct source_file from raw.plays_api")
    assert files == [(source_file(WEEK[100][0]),)]


@pytest.mark.parametrize("body", ['{"items": [', ""], ids=["cut short", "zero bytes"])
def test_a_file_that_is_not_valid_json_stops_the_load_and_is_named(fake_week, capsys, body):
    bad = raw_path(zones.FAKE_RAW_ROOT, WEEK[50][0])
    bad.write_text(body, encoding="utf-8")
    assert bad.stat().st_size == len(body)

    err = a_load_failure(*load(capsys))

    assert err == f"Load failed: {source_file(WEEK[50][0])} is not valid JSON.\n"
    assert no_tables(FAKE_WAREHOUSE)


@pytest.mark.parametrize(
    "body",
    ['{"href": "x"}', '{"items": null}', '{"items": {"0": 1}}', "[1, 2]", '"items"'],
    ids=["no items", "null items", "items not a list", "a list", "a string"],
)
def test_a_file_with_no_items_list_stops_the_load_and_is_named(fake_week, capsys, body):
    bad = raw_path(zones.FAKE_RAW_ROOT, WEEK[50][0])
    bad.write_text(body, encoding="utf-8")

    err = a_load_failure(*load(capsys))

    assert err == f"Load failed: {source_file(WEEK[50][0])} has no list of plays (items).\n"


def test_a_playlist_answer_that_is_not_a_json_object_stops_the_load_and_is_named(fake_week, capsys):
    fetched_at, playlist_id, _ = ANSWERS[3]
    playlist_path(zones.FAKE_RAW_ROOT, fetched_at, playlist_id).write_text("[]")

    err = a_load_failure(*load(capsys))

    named = playlist_path(Path(), fetched_at, playlist_id).as_posix()
    assert err == f"Load failed: {named} is not a JSON object.\n"


@pytest.mark.parametrize(
    "folder_name, name",
    [
        ("recently_played", "copy of 20261101T000000Z.json"),
        ("recently_played", "20261399T000000Z.json"),
        ("playlists", "20261101T000000Z.json"),
    ],
)
def test_a_json_file_not_named_for_its_fetch_stops_the_load_and_is_named(
    fake_week, capsys, folder_name, name
):
    day = zones.FAKE_RAW_ROOT / "spotify_api" / folder_name / "dt=2026-11-01"
    day.mkdir(parents=True, exist_ok=True)
    (day / name).write_text('{"items": []}', encoding="utf-8")

    err = a_load_failure(*load(capsys))

    named = f"spotify_api/{folder_name}/dt=2026-11-01/{name}"
    assert err == f"Load failed: {named} is not named for the fetch it holds.\n"


@pytest.mark.parametrize("what", ["no folder", "no plays files"])
def test_no_raw_zone_or_no_files_says_to_run_make_fake(folder, capsys, what):
    if what == "no plays files":
        fake_api.write_playlist_answers(zones.FAKE_RAW_ROOT, ANSWERS)
        (zones.FAKE_RAW_ROOT / "spotify_api" / "recently_played").mkdir(parents=True)

    err = a_load_failure(*load(capsys))

    assert err == "Load failed: No fake plays files in data/fake/raw. Run `make fake` first.\n"
    assert not FAKE_WAREHOUSE.exists()


def test_a_real_zone_with_no_files_says_how_to_try_the_fake_one(real_zone, capsys):
    for path in sorted(REAL_RAW_ROOT.rglob("*.json")):
        path.unlink()

    err = a_load_failure(*load(capsys), said=NO_BUCKET)

    assert "`make fake`" in err
    assert "make load FAKE=1" in err
    assert str(REAL_RAW_ROOT) not in err
    assert not REAL_WAREHOUSE.exists()


def test_run_as_a_program_with_no_raw_zone_it_prints_one_line_and_no_traceback(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "ingestion.load"],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == (
        "Load failed: No fake plays files in data/fake/raw. Run `make fake` first.\n"
    )


def test_a_file_list_duckdb_reads_differently_stops_the_load(real_zone, monkeypatch, capsys):
    # DuckDB reads a path as a glob, so a raw zone whose name holds a glob character
    # can be read as more files than were found. The loader checks it read exactly those.
    globbed = Path("data/raw?")
    REAL_RAW_ROOT.rename(globbed)
    shutil.copytree(globbed, "data/rawX")
    monkeypatch.setenv("RAW_ROOT", str(globbed))

    err = a_load_failure(*load(capsys), said=NO_BUCKET)

    assert err == (
        "Load failed: DuckDB read other files than the ones found: a file went missing "
        "during the load, or RAW_ROOT has a glob character such as * or ?.\n"
    )
    assert no_tables(REAL_WAREHOUSE)


def test_a_folder_named_like_a_plays_file_is_not_a_file_and_is_ignored(fake_week, capsys):
    folder_like_a_file = raw_path(zones.FAKE_RAW_ROOT, WEEK[-1][0] + timedelta(minutes=1))
    folder_like_a_file.mkdir()
    (folder_like_a_file / "inside.json").write_text('{"items": []}', encoding="utf-8")

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert summary(out)["Plays files read"].startswith(f"{len(WEEK)} (")


# AC7: possible gaps.


def full_pair() -> tuple[tuple[datetime, dict], tuple[datetime, dict]]:
    """Two full responses from the fake week, the second sharing no play with the first."""
    full = [(fetched_at, r) for fetched_at, r in WEEK if len(r["items"]) == 50]
    first = full[0]
    second = next(pair for pair in full if not plays_in(pair[1]) & plays_in(first[1]))
    return first, second


def test_the_default_fake_week_has_no_possible_gaps(fake_week, capsys):
    code, out, _ = load(capsys)

    assert code == 0
    assert summary(out)["Possible gaps"] == "0"
    assert not [line for line in out.splitlines() if line.startswith("  between")]


def test_a_full_response_sharing_no_play_with_earlier_ones_is_a_possible_gap(folder, capsys):
    first, second = full_pair()
    # An empty response in between still counts as the fetch before the gap.
    between = first[0] + timedelta(minutes=30)
    write_plays(zones.FAKE_RAW_ROOT, between, [])
    fake_api.write_responses(zones.FAKE_RAW_ROOT, [first, second])

    code, out, _ = load(capsys)

    assert code == 0
    assert summary(out)["Possible gaps"] == "1"
    lines = out.splitlines()
    gap = lines[lines.index("Possible gaps: 1") + 1]
    assert gap == f"  between {stamp(between)} and {stamp(second[0])}"


def test_a_short_response_whose_plays_are_all_new_is_not_a_gap(folder, capsys):
    first, second = full_pair()
    fake_api.write_responses(zones.FAKE_RAW_ROOT, [first])
    write_plays(zones.FAKE_RAW_ROOT, second[0], second[1]["items"][:49])

    code, out, _ = load(capsys)

    assert code == 0
    assert summary(out)["Possible gaps"] == "0"


def test_the_first_response_is_not_a_gap(folder, capsys):
    _, second = full_pair()
    fake_api.write_responses(zones.FAKE_RAW_ROOT, [second])

    code, out, _ = load(capsys)

    assert code == 0
    assert summary(out)["Possible gaps"] == "0"


# AC8: fake and real never mix, and a refused path is never printed.


FAKE_WAREHOUSE_REFUSED = (
    "Load failed: WAREHOUSE points into data/fake. Real plays can't go in the fake warehouse.\n"
)
FAKE_RAW_ROOT_REFUSED = (
    "Load failed: RAW_ROOT points into data/fake. Fake plays can't go in the real "
    "warehouse: run `make load FAKE=1` for them.\n"
)


# A Mac's folders ignore case, so data/FAKE is data/fake there. Linux's don't, and
# refusing data/FAKE there too is only stricter.
@pytest.mark.parametrize(
    "warehouse", [str(FAKE_WAREHOUSE), "data/FAKE/listening.duckdb", "data/Fake/x.duckdb"]
)
def test_a_real_load_into_the_fake_warehouse_is_refused(real_zone, monkeypatch, capsys, warehouse):
    FAKE_WAREHOUSE.parent.mkdir(parents=True)
    monkeypatch.setenv("WAREHOUSE", warehouse)

    err = a_load_failure(*load(capsys))

    assert err == FAKE_WAREHOUSE_REFUSED
    assert list(FAKE_WAREHOUSE.parent.iterdir()) == []
    assert not Path(warehouse).exists()


@pytest.mark.parametrize(
    "raw_root", [str(zones.FAKE_RAW_ROOT), "data/FAKE/raw", "data/fAkE/raw"]
)
def test_a_real_load_from_the_fake_raw_zone_is_refused(real_zone, monkeypatch, capsys, raw_root):
    fake_api.write_responses(zones.FAKE_RAW_ROOT, WEEK[:10])
    monkeypatch.setenv("RAW_ROOT", raw_root)

    err = a_load_failure(*load(capsys))

    assert err == FAKE_RAW_ROOT_REFUSED
    assert not REAL_WAREHOUSE.exists()


@pytest.mark.parametrize("folder_name", ["fake", "FAKE"])
def test_a_real_load_from_the_repos_own_fake_raw_zone_is_refused(
    real_zone, monkeypatch, capsys, folder_name
):
    # Run from another folder, data/fake is a different place: the repo's own fake raw
    # zone must still be refused, given as a full path.
    raw_root = zones.REPO_FAKE_ZONE.parent / folder_name / "raw"
    assert not raw_root.resolve().is_relative_to(Path.cwd())
    monkeypatch.setenv("RAW_ROOT", str(raw_root))

    err = a_load_failure(*load(capsys))

    assert err == FAKE_RAW_ROOT_REFUSED
    assert not REAL_WAREHOUSE.exists()


def test_a_fake_warehouse_that_leads_to_the_real_one_is_refused(fake_week, capsys):
    REAL_WAREHOUSE.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(REAL_WAREHOUSE)) as con:
        con.execute("create table kept as select 1 as one")
    FAKE_WAREHOUSE.symlink_to(REAL_WAREHOUSE.resolve())

    err = a_load_failure(*load(capsys))

    assert err == (
        "Load failed: The fake warehouse must be a file inside data/fake, not a link out of it.\n"
    )
    tables = query(REAL_WAREHOUSE, "select table_name from information_schema.tables")
    assert tables == [("kept",)]


@pytest.mark.parametrize("setting", ["WAREHOUSE", "RAW_ROOT"])
@pytest.mark.parametrize(
    "value",
    ["warehouse-of-bucket-example-123/listening.duckdb", "../bucket-example-123/raw", "/tmp/x"],
)
def test_a_path_outside_data_is_refused_and_its_value_is_not_printed(
    real_zone, monkeypatch, capsys, setting, value
):
    monkeypatch.setenv(setting, value)

    err = a_load_failure(*load(capsys))

    assert err.startswith(f"Load failed: {setting} must be inside data/.")
    for part in ("bucket-example-123", "warehouse-of", "/tmp"):
        assert part not in err
    assert not REAL_WAREHOUSE.exists()


# AC9: what the load prints, in UTC, and who the rows belong to.


def test_the_output_has_the_zone_the_counts_the_range_and_the_checks(fake_week, capsys):
    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    items = items_of(WEEK)
    played = sorted(item["played_at"] for item in items)
    empty = sum(1 for _, response in WEEK if not response["items"])
    answered = {playlist_id for _, playlist_id, _ in ANSWERS}
    assert out.splitlines() == [
        "Loaded the fake raw zone into data/fake/listening.duckdb",
        f"Plays files read: {len(WEEK)} ({empty} empty)",
        # The table of responses: its row count, and the fetches it runs from and to.
        f"Rows in raw.responses_api: {len(WEEK)}",
        f"Fetched (UTC): {stamp(WEEK[0][0])} to {stamp(WEEK[-1][0])}",
        f"Rows in raw.plays_api: {len(items)}",
        f"Different plays: {len(plays_in({'items': items}))}",
        f"Date range (UTC): {played[0]} to {played[-1]}",
        "Rows with no played_at: 0",
        "Rows with no track ID: 0",
        f"Playlist answers in raw.playlists_api: {len(ANSWERS)}, "
        f"from {len(answered)} different playlists",
        "Possible gaps: 0",
        "Key check, responses with the same played_at and track ID twice: 0",
        # `fake_week` holds the API's files only. The export's lines are tested with
        # the export, in tests/test_load_export.py, and the track lookups' line with
        # their answers, in tests/test_load_tracks.py.
        NO_EXPORT,
        NO_TRACKS,
    ]


def test_timestamps_are_utc_whatever_the_machines_time_zone(fake_week):
    result = subprocess.run(
        [sys.executable, "-m", "ingestion.load"],
        cwd=fake_week,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT), "TZ": "Pacific/Auckland"},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    played = sorted(item["played_at"] for item in items_of(WEEK))
    assert summary(result.stdout)["Date range (UTC)"] == f"{played[0]} to {played[-1]}"
    # The stored instants are the API's, not shifted by the machine's offset.
    first = query(FAKE_WAREHOUSE, "select epoch_ms(min(played_at)) from raw.plays_api")
    stated = datetime.strptime(played[0], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    assert first == [(fake_api.to_ms(stated),)]


@pytest.mark.parametrize(
    "setting, expected", [(None, 1), ("7", 7), (" 2 ", 2), ("2147483647", 2**31 - 1)]
)
def test_user_id_comes_from_user_id_and_defaults_to_1(
    fake_week, monkeypatch, capsys, setting, expected
):
    if setting is not None:
        monkeypatch.setenv("USER_ID", setting)

    assert load(capsys)[0] == 0

    for table in ("plays_api", "playlists_api", "responses_api"):
        assert query(FAKE_WAREHOUSE, f"select distinct user_id from raw.{table}") == [(expected,)]


# The column is an INTEGER, so 2147483647 is the largest that fits.
@pytest.mark.parametrize("setting", ["abc", "0", "-1", "1.5", "١", "2147483648", "99999999999"])
def test_a_user_id_that_is_not_a_whole_number_is_refused(fake_week, monkeypatch, capsys, setting):
    monkeypatch.setenv("USER_ID", setting)

    err = a_load_failure(*load(capsys))

    assert err == "Load failed: USER_ID must be a whole number, 1 or more.\n"
    assert not FAKE_WAREHOUSE.exists()


def test_a_warehouse_another_program_has_open_is_one_line_and_a_non_zero_exit(fake_week, capsys):
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import duckdb, sys\n"
            f"con = duckdb.connect({str(FAKE_WAREHOUSE)!r})\n"
            "print('open', flush=True)\n"
            "sys.stdin.read()\n",
        ],
        cwd=fake_week,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "open"
        err = a_load_failure(*load(capsys))
    finally:
        holder.stdin.close()
        holder.wait(timeout=30)

    assert err == (
        "Load failed: The warehouse is open in another program. "
        "Close it, then run `make load` again.\n"
    )


@pytest.mark.parametrize("kind", ["a folder", "not a DuckDB file"])
def test_a_warehouse_duckdb_cannot_open_is_one_line_and_a_non_zero_exit(
    real_zone, monkeypatch, capsys, kind
):
    warehouse = Path("data/unopenable.duckdb")
    if kind == "a folder":
        warehouse.mkdir()
    else:
        warehouse.write_text("notes-not-a-warehouse " * 20, encoding="utf-8")
    monkeypatch.setenv("WAREHOUSE", str(warehouse))

    err = a_load_failure(*load(capsys), said=NO_BUCKET)

    assert err == "Load failed: Could not open the warehouse (IOException).\n"
    assert "notes-not-a-warehouse" not in err


def test_a_duckdb_error_names_only_its_kind_never_what_the_file_holds(fake_week, capsys):
    # DuckDB won't read a file that isn't UTF-8 as text, and its message names the file.
    # What the loader prints names only the kind of error: no path, and no content.
    bad = raw_path(zones.FAKE_RAW_ROOT, WEEK[50][0])
    bad.write_bytes(b'{"items": [{"played_at": "SECRET-PLAY-\xff\xfe"}]}')

    code, out, err = load(capsys)

    assert a_load_failure(code, out, err) == (
        "Load failed: DuckDB stopped with InvalidInputException.\n"
    )
    for leak in ("SECRET-PLAY", source_file(WEEK[50][0]), "dt="):
        assert leak not in out + err, leak
    assert no_tables(FAKE_WAREHOUSE)


def test_the_loader_never_makes_an_aws_client(fake_week, monkeypatch, capsys):
    import boto3

    def no_aws(*args, **kwargs):
        raise AssertionError("the loader made an AWS client")

    monkeypatch.setattr(boto3, "client", no_aws)
    monkeypatch.setattr(boto3, "resource", no_aws)

    assert load(capsys)[0] == 0


# The top-up: before a real load, the bucket's files that aren't in RAW_ROOT are fetched.

BUCKET = "test-raw-zone"
REGION = "ap-southeast-2"
PROFILE = "test-read-profile"
PREFIX = "raw/spotify_api/"
# The export's part of the bucket, which the loader lists after the API's, and what its
# top-up says when the bucket holds no export.
EXPORT_PREFIX = "raw/spotify_export/"
NO_EXPORT_IN_BUCKET = "Export top-up: 0 files in the bucket, 0 already here, 0 fetched."
# What the report ends with when the raw zone holds no export.
NO_EXPORT = "No export in the raw zone yet: raw.plays_export is empty."
# And what it ends with when the raw zone holds no answer to a track lookup, and when it
# holds the fake ones `make fake` writes.
NO_TRACKS = "No track answers in the raw zone yet: raw.tracks is empty."
FAKE_TRACKS = "Rows in raw.tracks: 5 (4 found, 1 not found)"
# The kind of text AWS puts in an error message. None of it may be printed.
AWS_MESSAGE = (
    "User: arn:aws:sts::000000000000:assumed-role/test-read/laptop is not authorized to "
    f"perform: s3:ListBucket on resource: arn:aws:s3:::{BUCKET}"
)
ENDPOINT = f"https://{BUCKET}.s3.{REGION}.amazonaws.com/"
NEVER_PRINTED = (BUCKET, PROFILE, "arn:aws", "000000000000", "not authorized", "amazonaws")

SIGN_IN_LINE = (
    "Load failed: The AWS sign-in has expired or is missing. Run "
    "`aws login --profile backtrack-admin`, then `make load` again. "
    "`make load OFFLINE=1` loads the copy already here.\n"
)
NO_AWSCRT_LINE = (
    "Load failed: boto3 can't read the `aws login` sign-in without the awscrt package. "
    "Run `make setup`.\n"
)
NO_PROFILE_LINE = (
    "Load failed: AWS_PROFILE names a profile that isn't set up on this machine. "
    "See docs/runbooks/aws-setup.md.\n"
)
OUTSIDE_LINE = (
    "Load failed: The bucket holds a key outside the raw zone's layout. Nothing was fetched.\n"
)


class StubbedBucket:
    """A real boto3 S3 client that can't reach AWS. Tests queue the answers it gives.

    .calls holds every operation the loader asked for and its parameters, in order.
    .regions holds the region each time the loader asked for a client.

    These tests are about the API's files, so the bucket here holds no export. Once the
    API's top-up has finished the loader lists the export's part too, and that listing is
    answered with no keys when it comes: no test has to queue it. It is still a call, and
    .calls holds it. The export's own top-up is tested in tests/test_load_export.py.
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
        operation = event_name.rsplit(".", 1)[1]
        self.calls.append((operation, dict(params)))
        if operation == "ListObjectsV2" and params.get("Prefix") == EXPORT_PREFIX:
            # Queued now, behind anything a test queued and the loader hasn't asked for
            # yet: such an answer still fails the test, as a call that didn't happen.
            self.stubber.add_response(
                "list_objects_v2",
                {"IsTruncated": False, "KeyCount": 0},
                {"Bucket": BUCKET, "Prefix": EXPORT_PREFIX},
            )

    def operations(self) -> list[str]:
        return [operation for operation, _ in self.calls]

    def lists(self, *pages: list[tuple[str, int]]) -> None:
        """Queue one listing, a page at a time. Each page is (key, size) pairs."""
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

    def gives(self, key: str, body, length: int) -> None:
        """Queue one GetObject answer: a stream to read, and the length S3 says it has."""
        self.stubber.add_response(
            "get_object",
            {"Body": StreamingBody(body, length), "ContentLength": length},
            {"Bucket": BUCKET, "Key": key},
        )

    def holds(self, objects: dict[str, bytes], fetched: list[str] | None = None) -> None:
        """Queue a one-page listing of these objects, and a download for each one fetched."""
        self.lists([(key, len(data)) for key, data in objects.items()])
        for key in objects if fetched is None else fetched:
            self.gives(key, io.BytesIO(objects[key]), len(objects[key]))

    def refuses(self, operation: str, code: str, status: int = 403) -> None:
        self.stubber.add_client_error(
            operation,
            service_error_code=code,
            service_message=AWS_MESSAGE,
            http_status_code=status,
        )

    def breaks(self, operation: str, problem: Exception) -> None:
        """From now on this operation fails inside botocore, before AWS is asked."""

        def stop(**_):
            raise problem

        self.client.meta.events.register_first(f"provide-client-params.s3.{operation}", stop)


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

    data/raw starts with the first 30 fake responses, as `real_zone` leaves it.
    """
    # The loader's own settings, set after the client is built so boto3 never looks the
    # profile up.
    monkeypatch.setenv("RAW_BUCKET", BUCKET)
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("AWS_PROFILE", PROFILE)

    def s3_client(region):
        stubbed_s3.regions.append(region)
        return stubbed_s3.client

    monkeypatch.setattr(make_load, "s3_client", s3_client)
    return stubbed_s3


def in_the_bucket(responses=(), answers=()) -> dict[str, bytes]:
    """Fake files as the bucket holds them: each key and its bytes, in the order S3 lists."""
    staged = Path("staged")
    objects = {}
    fake_api.write_responses(staged / S3_ROOT, list(responses))
    fake_api.write_playlist_answers(staged / S3_ROOT, list(answers))
    paths = [raw_path(staged / S3_ROOT, fetched_at) for fetched_at, _ in responses]
    paths += [
        playlist_path(staged / S3_ROOT, fetched_at, playlist_id)
        for fetched_at, playlist_id, _ in answers
    ]
    for path in paths:
        objects[path.relative_to(staged).as_posix()] = path.read_bytes()
    return dict(sorted(objects.items()))


def here(key: str) -> Path:
    """Where a key of the bucket belongs on this machine: under RAW_ROOT, minus `raw/`."""
    assert key.startswith("raw/")
    return REAL_RAW_ROOT / key.removeprefix("raw/")


def already_here() -> dict[str, bytes]:
    """The 30 responses `real_zone` wrote to data/raw, as the bucket would hold them."""
    return in_the_bucket(WEEK[:30])


def files_under(folder: Path) -> dict[str, tuple[bytes, int]]:
    """Every file under a folder: its bytes and when it was last written."""
    return {
        path.as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def real_tables() -> tuple:
    """Both real tables' rows and the moment each was loaded."""
    return (
        plays_rows(REAL_WAREHOUSE),
        playlist_rows(REAL_WAREHOUSE),
        loaded_at("plays_api", REAL_WAREHOUSE),
        loaded_at("playlists_api", REAL_WAREHOUSE),
    )


def a_good_load_first(bucket, capsys) -> tuple:
    """Load the 30 files already here, so a later failure has tables to leave alone."""
    bucket.holds(already_here(), fetched=[])
    code, out, err = load(capsys)
    assert (code, err) == (0, ""), err
    return real_tables()


# Top-up AC1: a file only in the bucket is fetched to its place, and loaded.


def test_a_file_only_in_the_bucket_is_fetched_to_its_place_byte_for_byte_and_its_plays_load(
    bucket, capsys
):
    new = in_the_bucket(WEEK[30:32])
    assert not any(here(key).exists() for key in new)
    bucket.holds({**already_here(), **new}, fetched=list(new))

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert bucket.regions == [REGION]
    for (fetched_at, _), (key, data) in zip(WEEK[30:32], new.items(), strict=True):
        # The key minus `raw/`, under RAW_ROOT: the place the loader reads it from.
        assert here(key) == raw_path(REAL_RAW_ROOT, fetched_at)
        assert here(key).read_bytes() == data
    assert len(plays_rows(REAL_WAREHOUSE)) == len(items_of(WEEK[:32]))
    for fetched_at, response in WEEK[30:32]:
        rows = query(
            REAL_WAREHOUSE,
            "select count(*) from raw.plays_api where source_file = ?",
            [source_file(fetched_at)],
        )
        assert rows == [(len(response["items"]),)]
    assert any(response["items"] for _, response in WEEK[30:32])
    assert not list(Path("data").rglob("*.partial"))


def test_a_playlist_answer_in_the_bucket_lands_under_playlists_and_loads_into_playlists_api(
    bucket, capsys
):
    answers = in_the_bucket(answers=ANSWERS[:3])
    bucket.holds({**answers, **already_here()}, fetched=list(answers))

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    for (fetched_at, playlist_id, _), (key, data) in zip(
        sorted(ANSWERS[:3], key=lambda answer: playlist_path(Path(), *answer[:2])),
        answers.items(),
        strict=True,
    ):
        assert here(key) == playlist_path(REAL_RAW_ROOT, fetched_at, playlist_id)
        assert here(key).is_relative_to(REAL_RAW_ROOT / "spotify_api" / "playlists")
        assert here(key).read_bytes() == data
    loaded = query(REAL_WAREHOUSE, "select source_file from raw.playlists_api order by 1")
    assert loaded == [(key.removeprefix("raw/"),) for key in answers]


# Top-up AC2: which files are fetched, and the line that counts them.


def test_a_file_already_here_with_the_listed_size_is_not_fetched(bucket, capsys):
    before = files_under(REAL_RAW_ROOT)
    bucket.holds(already_here(), fetched=[])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    # Two listings, the API's and then the export's, and no download.
    assert bucket.calls == [
        ("ListObjectsV2", {"Bucket": BUCKET, "Prefix": PREFIX}),
        ("ListObjectsV2", {"Bucket": BUCKET, "Prefix": EXPORT_PREFIX}),
    ]
    assert out.splitlines()[:2] == [
        "Top-up: 30 files in the bucket, 30 already here, 0 fetched.",
        NO_EXPORT_IN_BUCKET,
    ]
    assert files_under(REAL_RAW_ROOT) == before


def test_a_file_here_with_a_different_size_is_fetched_again_and_replaced_by_the_buckets_bytes(
    bucket, capsys
):
    objects = already_here()
    key = list(objects)[5]
    here(key).write_text('{"items": []}', encoding="utf-8")
    assert here(key).stat().st_size != len(objects[key])
    bucket.holds(objects, fetched=[key])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert here(key).read_bytes() == objects[key]
    assert out.splitlines()[0] == "Top-up: 30 files in the bucket, 29 already here, 1 fetched."
    assert len(plays_rows(REAL_WAREHOUSE)) == len(items_of(WEEK[:30]))


def test_the_line_before_the_report_counts_the_buckets_files_those_here_and_those_fetched(
    bucket, capsys
):
    new = in_the_bucket(WEEK[30:32], ANSWERS[:1])
    objects = {**already_here(), **new}
    changed = list(already_here())[0]
    here(changed).write_bytes(objects[changed] + b"\n")
    bucket.holds(dict(sorted(objects.items())), fetched=sorted([changed, *new]))

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    lines = out.splitlines()
    assert lines[0] == "Top-up: 33 files in the bucket, 29 already here, 4 fetched."
    # The export's top-up says its own line next, then the report follows as it was,
    # with the export's one line after it: this bucket holds no export. The track
    # lookups' one line is last: there are no answers here.
    assert lines[1] == NO_EXPORT_IN_BUCKET
    assert lines[2] == "Loaded the real raw zone into data/listening.duckdb"
    assert lines[3].startswith("Plays files read: 32 (")
    assert lines[-3] == "Key check, responses with the same played_at and track ID twice: 0"
    assert lines[-2:] == [NO_EXPORT, NO_TRACKS]
    assert len(lines) == 16


def test_a_bucket_with_no_files_yet_fetches_nothing_and_the_local_copy_loads(bucket, capsys):
    bucket.lists([])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "Top-up: 0 files in the bucket, 0 already here, 0 fetched."
    assert len(plays_rows(REAL_WAREHOUSE)) == len(items_of(WEEK[:30]))


# Top-up AC3: a key outside the layout stops the load before anything is written.

NEW_KEY, NEW_BODY = PREFIX + "recently_played/dt=2026-11-08/20261108T000000Z.json", b'{"items": []}'


@pytest.mark.parametrize(
    "key",
    [
        "other/spotify_api/recently_played/dt=2026-11-08/20261108T010000Z.json",
        "rawer/spotify_api/recently_played/dt=2026-11-08/20261108T010000Z.json",
        "/raw/spotify_api/recently_played/dt=2026-11-08/20261108T010000Z.json",
        "other/notes.txt",
        "raw/spotify_api/recently_played/../../../../escaped.json",
        "raw/../escaped.json",
        "raw/spotify_api/recently_played/dt=2026-11-08/../20261108T010000Z.json",
        "raw/spotify_api//recently_played/dt=2026-11-08/20261108T010000Z.json",
        "raw//escaped.json",
        "raw/spotify_api/recently_played/./20261108T010000Z.json",
        "raw/spotify_api/recently_played\\dt=2026-11-08\\20261108T010000Z.json",
        "raw/spotify_api/recently_played/dt=2026-11-08/..\\..\\escaped.json",
        "raw/export/x.json",
        "raw/spotify_api.json",
        "raw/spotify_api/recently_played/dt=2026-11-08/20261108T01\x000000Z.json",
        "raw/spotify_api/recently_played/dt=2026-11-08/20261108T010000Z\n.json",
        "raw/spotify_api/recently_played/dt=2026-11-08\r/20261108T010000Z.json",
        "raw/spotify_api/other/\tx.json",
        "raw/spotify_api/other/x\x7f.json",
        "raw/spotify_api/other/\x1fx.json",
    ],
    ids=[
        "outside raw/",
        "a prefix that only starts like raw",
        "a leading slash",
        "outside raw/ and not json",
        "dot-dot parts out of the zone",
        "dot-dot straight after raw/",
        "a dot-dot part that stays inside",
        "an empty part",
        "an empty part after raw/",
        "a dot part",
        "backslashes",
        "backslashes and dot-dots",
        "under raw/ but outside the prefix that was listed",
        "beside the prefix, not under it",
        "a NUL",
        "a newline",
        "a carriage return in a folder",
        "a tab",
        "a delete character",
        "the last control character",
    ],
)
def test_a_key_outside_the_raw_zones_layout_stops_the_load_before_anything_is_written(
    bucket, capsys, key
):
    before = files_under(Path.cwd())
    # A good new file is listed first: it must not be fetched either.
    bucket.lists([(NEW_KEY, len(NEW_BODY)), (key, 13)])

    err = a_load_failure(*load(capsys))

    assert err == OUTSIDE_LINE
    assert bucket.operations() == ["ListObjectsV2"]
    assert files_under(Path.cwd()) == before
    assert not here(NEW_KEY).exists()
    assert not REAL_WAREHOUSE.exists()
    assert not (Path.cwd().parent / "escaped.json").exists()


def test_a_key_that_a_link_leads_out_of_raw_root_stops_the_load_before_anything_is_written(
    bucket, capsys
):
    # The key's own parts are fine, but a folder inside RAW_ROOT is a link to somewhere else.
    elsewhere = Path("elsewhere")
    elsewhere.mkdir()
    day = REAL_RAW_ROOT / "spotify_api" / "recently_played" / "dt=2026-11-09"
    day.symlink_to(elsewhere.resolve(), target_is_directory=True)
    key = PREFIX + "recently_played/dt=2026-11-09/20261109T000000Z.json"
    bucket.lists([(NEW_KEY, len(NEW_BODY)), (key, 13)])

    err = a_load_failure(*load(capsys))

    assert err == OUTSIDE_LINE
    assert bucket.operations() == ["ListObjectsV2"]
    assert list(elsewhere.iterdir()) == []
    assert not here(NEW_KEY).exists()
    assert not REAL_WAREHOUSE.exists()


def test_a_link_that_loops_inside_raw_root_stops_the_load_with_the_same_line(bucket, capsys):
    # Following the key's place never ends. That is a refused key, not a crash.
    day = REAL_RAW_ROOT / "spotify_api" / "recently_played" / "dt=2026-11-09"
    day.symlink_to(day.name, target_is_directory=True)
    key = PREFIX + "recently_played/dt=2026-11-09/20261109T000000Z.json"
    bucket.lists([(NEW_KEY, len(NEW_BODY)), (key, 13)])

    err = a_load_failure(*load(capsys))

    assert err == OUTSIDE_LINE
    assert bucket.operations() == ["ListObjectsV2"]
    assert not here(NEW_KEY).exists()
    assert not REAL_WAREHOUSE.exists()


NOT_A_FETCH_LINE = (
    "Load failed: The bucket holds a .json file not named for the fetch it holds. "
    "Nothing was fetched.\n"
)


@pytest.mark.parametrize(
    "key",
    [
        "raw/spotify_api/recently_played/dt=2026-01-01/SECRET-NAME.json",
        "raw/spotify_api/recently_played/dt=2026-01-01/20261399T000000Z.json",
        "raw/spotify_api/recently_played/dt=2026-01-01/20260101T000000Z_SECRETNAME.json",
        "raw/spotify_api/recently_played/dt=2026-01-01/20260101t000000z.json",
        "raw/spotify_api/recently_played/dt=/SECRET-NAME.json",
        "raw/spotify_api/playlists/dt=2026-01-01/SECRET-NAME.json",
        "raw/spotify_api/playlists/dt=2026-01-01/20260101T000000Z.json",
        "raw/spotify_api/playlists/dt=2026-01-01/20261399T000000Z_SECRETNAME.json",
        "raw/spotify_api/Recently_Played/dt=2026-01-01/SECRET-NAME.json",
        "raw/spotify_api/playlists/DT=2026-01-01/SECRET-NAME.json",
    ],
    ids=[
        "plays: not a fetch time",
        "plays: a time that never was",
        "plays: named like a playlist answer",
        "plays: the stamp in small letters",
        "plays: a day folder with no date",
        "playlists: not a fetch time",
        "playlists: named like a plays file",
        "playlists: a time that never was",
        "plays: the folder in other letters, which a Mac reads as the same folder",
        "playlists: the day folder in capitals, which a Mac reads as the same folder",
    ],
)
def test_a_json_key_the_loader_would_refuse_once_here_stops_the_load_before_any_download(
    bucket, capsys, key
):
    # Fetched, it would stop this load and every later one, OFFLINE=1 too, until the file
    # was deleted by hand. So it is refused while it is still only in the bucket.
    tables = a_good_load_first(bucket, capsys)
    # A well-named new file is listed first: it must not be fetched either.
    bucket.lists(
        [(name, len(data)) for name, data in already_here().items()]
        + [(NEW_KEY, len(NEW_BODY)), (key, 13)]
    )
    before = files_under(Path.cwd())

    code, out, err = load(capsys)

    assert a_load_failure(code, out, err) == NOT_A_FETCH_LINE
    # The good load's two listings, the API's and the export's, then the listing that
    # holds the refused key. Nothing follows it: no download, and no listing of the export.
    assert bucket.calls == [
        ("ListObjectsV2", {"Bucket": BUCKET, "Prefix": PREFIX}),
        ("ListObjectsV2", {"Bucket": BUCKET, "Prefix": EXPORT_PREFIX}),
        ("ListObjectsV2", {"Bucket": BUCKET, "Prefix": PREFIX}),
    ]
    bucket.stubber.assert_no_pending_responses()
    assert files_under(Path.cwd()) == before
    assert not here(NEW_KEY).exists()
    assert not here(key).exists()
    assert real_tables() == tables
    for leak in ("SECRET", "dt=", "spotify_api", "20261399", "20260101"):
        assert leak not in out + err, leak


@pytest.mark.parametrize(
    "key",
    [
        "raw/spotify_api/other/dt=2026-01-01/x.json",
        "raw/spotify_api/recently_played/x.json",
        "raw/spotify_api/recently_played/kept/x.json",
        "raw/spotify_api/recently_played/dt=2026-01-01/deeper/x.json",
        "raw/spotify_api/playlists/kept/dt=2026-01-01/x.json",
        "raw/spotify_api/x.json",
    ],
    ids=[
        "another folder",
        "not in a day folder",
        "in a folder beside the day folders",
        "deeper than a day folder",
        "a day folder that is not directly under playlists",
        "straight under the prefix",
    ],
)
def test_a_json_key_in_a_place_the_loader_never_reads_is_still_fetched_and_the_load_goes_on(
    bucket, capsys, key
):
    body = b"anything at all"
    bucket.holds({**already_here(), key: body}, fetched=[key])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "Top-up: 31 files in the bucket, 30 already here, 1 fetched."
    assert here(key).read_bytes() == body
    assert len(plays_rows(REAL_WAREHOUSE)) == len(items_of(WEEK[:30]))


def test_a_file_with_no_bytes_is_fetched_as_it_is_then_stops_the_load_by_name(bucket, capsys):
    # The bucket's copy is the true one, so an empty object is an empty file here. The
    # loader then says which file it can't read, as it does for any file that isn't JSON.
    not_json = (
        "Load failed: spotify_api/recently_played/dt=2026-11-08/20261108T000000Z.json "
        "is not valid JSON.\n"
    )
    sizes = [(name, len(data)) for name, data in already_here().items()]
    bucket.lists([*sizes, (NEW_KEY, 0)])
    bucket.gives(NEW_KEY, io.BytesIO(b""), 0)

    code, out, err = load(capsys)

    # Both top-ups finish and say their lines before the load meets the file.
    said = f"Top-up: 31 files in the bucket, 30 already here, 1 fetched.\n{NO_EXPORT_IN_BUCKET}"
    assert a_load_failure(code, out, err, said=said) == not_json
    assert here(NEW_KEY).read_bytes() == b""

    # A second run finds it here, at the size listed, and does not fetch it again.
    bucket.lists([*sizes, (NEW_KEY, 0)])

    code, out, err = load(capsys)

    said = f"Top-up: 31 files in the bucket, 31 already here, 0 fetched.\n{NO_EXPORT_IN_BUCKET}"
    assert a_load_failure(code, out, err, said=said) == not_json
    # Each run lists the API's part and then the export's. Only the first run downloads.
    assert bucket.operations() == [
        "ListObjectsV2",
        "GetObject",
        "ListObjectsV2",
        "ListObjectsV2",
        "ListObjectsV2",
    ]
    assert [call[1]["Prefix"] for call in bucket.calls if call[0] == "ListObjectsV2"] == [
        PREFIX,
        EXPORT_PREFIX,
        PREFIX,
        EXPORT_PREFIX,
    ]


def test_a_refused_key_is_never_printed(bucket, capsys):
    bucket.lists([("raw/spotify_api/../../SECRET-KEY-NAME.json", 13)])

    code, out, err = load(capsys)

    assert code == 1
    assert "SECRET-KEY-NAME" not in out + err
    assert ".." not in err


def test_folder_markers_and_keys_that_are_not_json_are_skipped_not_fetched_and_not_counted(
    bucket, capsys
):
    skipped = [
        "raw/spotify_api/",
        "raw/spotify_api/recently_played/dt=2026-11-08/",
        "raw/spotify_api/recently_played/dt=2026-11-08/notes.txt",
        "raw/spotify_api/recently_played/dt=2026-11-08/20261108T020000Z.json.gz",
        "raw/spotify_api/recently_played/dt=2026-11-08/20261108T030000Z.json.4242.partial",
        "raw/spotify_api/recently_played/dt=2026-11-08/20261108T040000Z.JSON",
    ]
    new = in_the_bucket(WEEK[30:31])
    (new_key,) = new
    listing = sorted([(key, 0 if key.endswith("/") else 13) for key in skipped])
    bucket.lists([*listing, (new_key, len(new[new_key]))])
    bucket.gives(new_key, io.BytesIO(new[new_key]), len(new[new_key]))
    before = set(files_under(REAL_RAW_ROOT))

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "Top-up: 1 files in the bucket, 0 already here, 1 fetched."
    # The API's listing and its one download, then the export's listing.
    assert bucket.operations() == ["ListObjectsV2", "GetObject", "ListObjectsV2"]
    assert bucket.calls[-1] == ("ListObjectsV2", {"Bucket": BUCKET, "Prefix": EXPORT_PREFIX})
    assert set(files_under(REAL_RAW_ROOT)) == before | {here(new_key).as_posix()}
    assert not (REAL_RAW_ROOT / "spotify_api/recently_played/dt=2026-11-08").exists()


def test_an_object_over_the_size_cap_is_refused_before_anything_is_downloaded(bucket, capsys):
    before = files_under(Path.cwd())
    big = PREFIX + "recently_played/dt=2026-11-08/20261108T010000Z.json"
    bucket.lists([(NEW_KEY, len(NEW_BODY)), (big, MAX_BYTES + 1)])

    err = a_load_failure(*load(capsys))

    assert MAX_BYTES == 5 * 1024 * 1024
    assert err == "Load failed: A file in the bucket is over 5 MB. Nothing was fetched.\n"
    assert bucket.operations() == ["ListObjectsV2"]
    assert files_under(Path.cwd()) == before
    assert not REAL_WAREHOUSE.exists()


def test_an_object_exactly_at_the_size_cap_is_fetched(bucket, monkeypatch, capsys):
    new = in_the_bucket(WEEK[30:31])
    ((key, data),) = new.items()
    # The cap is 5 MB. Lowered here to this file's size, so the test needn't hold 5 MB.
    # The top-up reads the cap from its part, so that is what is lowered.
    at_the_cap = dataclasses.replace(load_api.API_FILES, max_bytes=len(data))
    monkeypatch.setattr(make_load, "API_FILES", at_the_cap)
    bucket.holds(new)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert here(key).read_bytes() == data


def test_an_object_one_byte_over_a_lowered_size_cap_is_refused(bucket, monkeypatch, capsys):
    # The other side of the same line: the lowered cap is the one the top-up reads.
    new = in_the_bucket(WEEK[30:31])
    ((key, data),) = new.items()
    one_under = dataclasses.replace(load_api.API_FILES, max_bytes=len(data) - 1)
    monkeypatch.setattr(make_load, "API_FILES", one_under)
    bucket.lists([(key, len(data))])

    err = a_load_failure(*load(capsys))

    assert err == "Load failed: A file in the bucket is over 5 MB. Nothing was fetched.\n"
    assert bucket.operations() == ["ListObjectsV2"]
    assert not here(key).exists()


# Top-up AC4: two S3 operations only, under one prefix, and every page of keys.


def test_the_top_up_reads_every_page_of_keys_and_calls_only_list_and_get(bucket, capsys):
    new = in_the_bucket(WEEK[30:33], ANSWERS[:1])
    keys = list(new)
    sizes = [(key, len(data)) for key, data in new.items()]
    bucket.lists(sizes[:2], sizes[2:3], sizes[3:])
    for key in keys:
        bucket.gives(key, io.BytesIO(new[key]), len(new[key]))

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    listing = {"Bucket": BUCKET, "Prefix": "raw/spotify_api/"}
    assert bucket.calls == [
        ("ListObjectsV2", listing),
        ("ListObjectsV2", {**listing, "ContinuationToken": "page-2"}),
        ("ListObjectsV2", {**listing, "ContinuationToken": "page-3"}),
        *[("GetObject", {"Bucket": BUCKET, "Key": key}) for key in keys],
        # Then the export's part of the bucket: a listing too, and here it holds nothing.
        ("ListObjectsV2", {"Bucket": BUCKET, "Prefix": EXPORT_PREFIX}),
    ]
    bucket.stubber.assert_no_pending_responses()
    # A key from each page is here, the last page's too.
    assert [here(key).read_bytes() for key in keys] == list(new.values())
    assert out.splitlines()[0] == "Top-up: 4 files in the bucket, 0 already here, 4 fetched."
    assert len(plays_rows(REAL_WAREHOUSE)) == len(items_of(WEEK[:33]))
    assert len(playlist_rows(REAL_WAREHOUSE)) == 1


def test_the_one_prefix_listed_covers_both_folders_the_loader_reads_and_not_all_of_raw():
    # Phase 3 lands the export in the same bucket, under raw/ too. This loader lists only
    # the API's files.
    assert PLAYLIST_DIR.parent == SOURCE_DIR.parent
    assert load_api.API_PREFIX == PREFIX == f"{S3_ROOT.as_posix()}/{SOURCE_DIR.parent.as_posix()}/"


def test_the_loaders_code_asks_s3_for_a_listing_and_an_object_and_nothing_else():
    # The read role allows ListBucket and GetObject. download_file would also call
    # HeadObject, and nothing here may ever write to or delete from the bucket.
    # The loader is five files (ADR 0034): the runner, the copy-down from the bucket, the
    # rule for the zone, the reader of raw files and the API's own part.
    names = ("load.py", "raw_bucket.py", "zones.py", "raw_files.py", "api/load_api.py")
    sources = [(ROOT / "ingestion" / name).read_text() for name in names]
    source = "\n".join(sources)

    assert sorted(set(re.findall(r"\bclient\.(\w+)\(", source))) == ["get_object", "get_paginator"]
    assert re.findall(r"get_paginator\(([^)]*)\)", source) == ['"list_objects_v2"']
    # Whatever the client is called, no method of these names is used anywhere in the files.
    used = {
        node.attr
        for each in sources
        for node in ast.walk(ast.parse(each))
        if isinstance(node, ast.Attribute)
    }
    never = {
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
    }
    assert not used & never


# Top-up AC5: a download that stops part-way leaves no .json and no changed table.


class BrokenStream:
    """A response body whose read fails the way urllib3 says a dropped connection does."""

    def __init__(self, problem: Exception):
        self.problem = problem

    def read(self, amount=None):
        raise self.problem

    def close(self):
        pass


def cut_short(data: bytes):
    return io.BytesIO(data[: len(data) // 2]), len(data)


def shorter_than_listed(data: bytes):
    return io.BytesIO(data[:-1]), len(data) - 1


def longer_than_listed(data: bytes):
    return io.BytesIO(data + b" "), len(data) + 1


def connection_dropped(data: bytes):
    return BrokenStream(urllib3.exceptions.ProtocolError("Connection broken")), len(data)


def timed_out(data: bytes):
    problem = urllib3.exceptions.ReadTimeoutError(None, ENDPOINT, "Read timed out.")
    return BrokenStream(problem), len(data)


WRONG_SIZE_LINE = (
    "Load failed: A download was not the size the bucket listed. Run `make load` again.\n"
)


@pytest.mark.parametrize(
    "body, line",
    [
        (cut_short, "Load failed: Could not read the bucket (IncompleteReadError).\n"),
        (connection_dropped, "Load failed: Could not read the bucket (ResponseStreamingError).\n"),
        (timed_out, "Load failed: Could not read the bucket (ReadTimeoutError).\n"),
        (shorter_than_listed, WRONG_SIZE_LINE),
        (longer_than_listed, WRONG_SIZE_LINE),
    ],
    ids=["cut short", "connection dropped", "timed out", "shorter than listed", "longer"],
)
def test_a_download_that_stops_part_way_or_is_the_wrong_size_leaves_no_json_and_the_tables_alone(
    bucket, capsys, body, line
):
    tables = a_good_load_first(bucket, capsys)
    new = in_the_bucket(WEEK[30:32])
    first, second = new
    bucket.lists([(key, len(data)) for key, data in {**already_here(), **new}.items()])
    bucket.gives(first, io.BytesIO(new[first]), len(new[first]))
    bucket.gives(second, *body(new[second]))

    err = a_load_failure(*load(capsys))

    assert err == line
    assert not here(second).exists()
    assert not list(Path("data").rglob("*.partial"))
    # The file fetched before it stays: the next run finds it here and skips it.
    assert here(first).read_bytes() == new[first]
    assert real_tables() == tables
    for leak in NEVER_PRINTED:
        assert leak not in err, leak


def test_a_file_that_cannot_be_saved_is_one_line_and_leaves_no_partial_and_no_json(
    bucket, monkeypatch, capsys
):
    tables = a_good_load_first(bucket, capsys)
    new = in_the_bucket(WEEK[30:31])
    (key,) = new
    bucket.holds({**already_here(), **new}, fetched=[key])
    partials = []

    def no_room(source, target):
        partials.append((Path(source).name, Path(source).read_bytes()))
        raise PermissionError(13, "Permission denied", str(target))

    monkeypatch.setattr(os, "replace", no_room)

    err = a_load_failure(*load(capsys))

    assert err == "Load failed: Could not save a file from the bucket (PermissionError).\n"
    # It was written beside its place under a .partial name, which the loader never reads.
    assert partials == [(f"{here(key).name}.{os.getpid()}.partial", new[key])]
    assert not here(key).exists()
    assert not list(Path("data").rglob("*.partial"))
    assert real_tables() == tables


def test_a_folder_where_a_json_file_should_go_is_one_line_and_the_folder_stays(bucket, capsys):
    tables = a_good_load_first(bucket, capsys)
    in_the_way = here(NEW_KEY)
    in_the_way.mkdir(parents=True)
    (in_the_way / "kept.txt").write_text("still here", encoding="utf-8")
    # Listed at the very size the folder reports, so only "is it a file?" tells them apart.
    body = b" " * in_the_way.stat().st_size
    bucket.holds({**already_here(), NEW_KEY: body}, fetched=[NEW_KEY])

    err = a_load_failure(*load(capsys))

    assert err == "Load failed: Could not save a file from the bucket (IsADirectoryError).\n"
    assert in_the_way.is_dir()
    assert [path.name for path in in_the_way.iterdir()] == ["kept.txt"]
    assert (in_the_way / "kept.txt").read_text(encoding="utf-8") == "still here"
    assert not list(Path("data").rglob("*.partial"))
    assert real_tables() == tables


def test_each_downloaded_body_is_closed_once_it_is_read(bucket, capsys):
    # An unread or unclosed body holds its connection open.
    new = in_the_bucket(WEEK[30:32])
    bodies = {key: io.BytesIO(data) for key, data in new.items()}
    bucket.lists([(key, len(data)) for key, data in {**already_here(), **new}.items()])
    for key, body in bodies.items():
        bucket.gives(key, body, len(new[key]))

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert [body.closed for body in bodies.values()] == [True, True]
    assert [here(key).read_bytes() for key in new] == list(new.values())


def test_a_body_that_is_the_wrong_size_is_closed_too(bucket, capsys):
    new = in_the_bucket(WEEK[30:31])
    ((key, data),) = new.items()
    body = io.BytesIO(data[:-1])
    bucket.lists([(key, len(data))])
    bucket.gives(key, body, len(data) - 1)

    err = a_load_failure(*load(capsys))

    assert err == WRONG_SIZE_LINE
    assert body.closed


def test_a_different_size_file_whose_download_fails_keeps_the_copy_it_had(bucket, capsys):
    objects = already_here()
    key = list(objects)[5]
    here(key).write_text('{"items": []}', encoding="utf-8")
    bucket.lists([(name, len(data)) for name, data in objects.items()])
    bucket.gives(key, *cut_short(objects[key]))

    a_load_failure(*load(capsys))

    assert here(key).read_text(encoding="utf-8") == '{"items": []}'
    assert not list(Path("data").rglob("*.partial"))


# Top-up AC6: each sign-in or AWS error is its one line, and nothing of AWS's is printed.


@pytest.mark.parametrize(
    "problem, line",
    [
        (
            MissingDependencyException(msg='You will need to pip install "botocore[crt]".'),
            NO_AWSCRT_LINE,
        ),
        (
            LoginTokenLoadError(error_msg=f"Unable to load a login session for {AWS_MESSAGE}"),
            SIGN_IN_LINE,
        ),
        (ProfileNotFound(profile=PROFILE), NO_PROFILE_LINE),
        (
            EndpointConnectionError(endpoint_url=ENDPOINT),
            "Load failed: Could not read the bucket (EndpointConnectionError).\n",
        ),
    ],
    ids=["no awscrt", "no login session", "no such profile", "anything else from botocore"],
)
def test_a_client_that_cannot_be_made_is_one_line_and_leaves_the_tables_alone(
    bucket, monkeypatch, capsys, problem, line
):
    tables = a_good_load_first(bucket, capsys)

    def no_client(region):
        raise problem

    monkeypatch.setattr(make_load, "s3_client", no_client)

    code, out, err = load(capsys)

    assert a_load_failure(code, out, err) == line
    assert real_tables() == tables
    for leak in NEVER_PRINTED:
        assert leak not in out + err, leak


@pytest.mark.parametrize(
    "problem, line",
    [
        (LoginRefreshRequired(), SIGN_IN_LINE),
        (LoginTokenLoadError(error_msg=f"Private key not found for {AWS_MESSAGE}"), SIGN_IN_LINE),
        (NoCredentialsError(), SIGN_IN_LINE),
        (
            MissingDependencyException(msg='You will need to pip install "botocore[crt]".'),
            NO_AWSCRT_LINE,
        ),
        (
            EndpointConnectionError(endpoint_url=ENDPOINT),
            "Load failed: Could not read the bucket (EndpointConnectionError).\n",
        ),
        (
            LoginInsufficientPermissions(),
            "Load failed: Could not read the bucket (LoginInsufficientPermissions).\n",
        ),
    ],
    ids=[
        "sign-in expired",
        "login session unreadable",
        "no credentials",
        "no awscrt",
        "no answer",
        "another login error",
    ],
)
@pytest.mark.parametrize("operation", ["ListObjectsV2", "GetObject"])
def test_a_call_that_fails_inside_botocore_is_one_line_and_leaves_the_tables_alone(
    bucket, capsys, operation, problem, line
):
    tables = a_good_load_first(bucket, capsys)
    new = in_the_bucket(WEEK[30:31])
    (key,) = new
    if operation == "GetObject":
        bucket.lists([(name, len(data)) for name, data in {**already_here(), **new}.items()])
    bucket.breaks(operation, problem)

    code, out, err = load(capsys)

    assert a_load_failure(code, out, err) == line
    assert not here(key).exists()
    assert real_tables() == tables
    for leak in NEVER_PRINTED:
        assert leak not in out + err, leak


@pytest.mark.parametrize(
    "code, status, line",
    [
        ("ExpiredToken", 400, SIGN_IN_LINE),
        ("ExpiredTokenException", 400, SIGN_IN_LINE),
        ("AccessDenied", 403, "Load failed: Could not read the bucket (AccessDenied).\n"),
        ("NoSuchBucket", 404, "Load failed: Could not read the bucket (NoSuchBucket).\n"),
        # Only plain characters of a code are printed, as the sync's `short` trims them.
        ("Odd:code/\n<b>", 400, "Load failed: Could not read the bucket (Oddcodeb).\n"),
        ("", 500, "Load failed: Could not read the bucket (unknown).\n"),
    ],
    ids=["expired", "expired, as STS says it", "denied", "no bucket", "odd code", "no code"],
)
@pytest.mark.parametrize("operation", ["list_objects_v2", "get_object"])
def test_an_answer_from_aws_that_is_an_error_gives_only_its_short_code(
    bucket, capsys, operation, code, status, line
):
    tables = a_good_load_first(bucket, capsys)
    new = in_the_bucket(WEEK[30:31])
    (key,) = new
    if operation == "get_object":
        bucket.lists([(name, len(data)) for name, data in {**already_here(), **new}.items()])
    bucket.refuses(operation, code, status)

    exit_code, out, err = load(capsys)

    assert a_load_failure(exit_code, out, err) == line
    assert not here(key).exists()
    assert real_tables() == tables
    for leak in NEVER_PRINTED:
        assert leak not in out + err, leak


@pytest.mark.parametrize("missing", ["AWS_REGION", "AWS_PROFILE"])
@pytest.mark.parametrize("left", ["unset", "blank"])
def test_a_bucket_with_no_region_or_profile_set_fails_before_any_client_is_made(
    bucket, monkeypatch, capsys, missing, left
):
    if left == "unset":
        monkeypatch.delenv(missing)
    else:
        monkeypatch.setenv(missing, "  ")

    code, out, err = load(capsys)

    assert a_load_failure(code, out, err) == (
        f"Load failed: {missing} is not set. Fill it in .env (see docs/runbooks/aws-setup.md), "
        "or run `make load OFFLINE=1` to load the copy already here.\n"
    )
    assert bucket.regions == []
    assert bucket.calls == []
    assert not REAL_WAREHOUSE.exists()
    for leak in NEVER_PRINTED:
        assert leak not in out + err, leak


def test_the_top_up_line_is_printed_before_the_load_so_it_shows_even_if_the_load_then_fails(
    bucket, capsys
):
    bad = PREFIX + "recently_played/dt=2026-11-08/20261108T000000Z.json"
    body = b'{"items": ['
    bucket.holds({**already_here(), bad: body}, fetched=[bad])

    code, out, err = load(capsys)

    # Both top-ups' lines, the API's and the export's: each is printed as it finishes.
    said = f"Top-up: 31 files in the bucket, 30 already here, 1 fetched.\n{NO_EXPORT_IN_BUCKET}"
    assert a_load_failure(code, out, err, said=said) == (
        "Load failed: spotify_api/recently_played/dt=2026-11-08/20261108T000000Z.json "
        "is not valid JSON.\n"
    )


# Top-up AC7: no AWS client for a fake load, a real one with no bucket, or OFFLINE=1.


def with_the_buckets_settings(monkeypatch) -> None:
    monkeypatch.setenv("RAW_BUCKET", BUCKET)
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("AWS_PROFILE", PROFILE)


@pytest.mark.parametrize("how", ["no RAW_ROOT", "FAKE=1"])
def test_a_fake_load_makes_no_aws_client_even_with_the_buckets_settings(
    fake_week, monkeypatch, capsys, no_real_aws, how
):
    with_the_buckets_settings(monkeypatch)
    if how == "FAKE=1":
        monkeypatch.setenv("RAW_ROOT", str(REAL_RAW_ROOT))
        monkeypatch.setenv("WAREHOUSE", str(REAL_WAREHOUSE))
        monkeypatch.setenv("FAKE", "1")

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert no_real_aws == []
    # No line about the bucket either: a fake load prints its report and nothing before
    # it. The report is the API's ten lines, then the export's one and the track
    # lookups' one: no export is here, and no answers.
    assert out.splitlines()[0] == "Loaded the fake raw zone into data/fake/listening.duckdb"
    assert out.splitlines()[12:] == [NO_EXPORT, NO_TRACKS]
    assert BUCKET not in out


@pytest.mark.parametrize("raw_bucket", [None, "", "  "], ids=["unset", "empty", "blank"])
def test_a_real_load_with_no_bucket_set_says_so_and_makes_no_aws_client(
    real_zone, monkeypatch, capsys, no_real_aws, raw_bucket
):
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("AWS_PROFILE", PROFILE)
    if raw_bucket is not None:
        monkeypatch.setenv("RAW_BUCKET", raw_bucket)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert no_real_aws == []
    lines = out.splitlines()
    assert lines[0] == "No RAW_BUCKET set: loading the local copy only."
    assert lines[1] == "Loaded the real raw zone into data/listening.duckdb"
    # One line before the report, the API's ten, then the export's one and the lookups'.
    assert lines[13:] == [NO_EXPORT, NO_TRACKS]
    assert len(plays_rows(REAL_WAREHOUSE)) == len(items_of(WEEK[:30]))


@pytest.mark.parametrize("signed_in", [True, False], ids=["bucket set", "nothing of AWS set"])
def test_offline_1_skips_the_top_up_says_so_and_makes_no_aws_client(
    real_zone, monkeypatch, capsys, no_real_aws, signed_in
):
    if signed_in:
        with_the_buckets_settings(monkeypatch)
    monkeypatch.setenv("OFFLINE", "1")

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert no_real_aws == []
    lines = out.splitlines()
    assert lines[0] == "Top-up skipped (OFFLINE=1): loading the local copy as it is."
    assert lines[1] == "Loaded the real raw zone into data/listening.duckdb"
    # One line for both top-ups, the API's ten lines, then the export's one and the
    # lookups'.
    assert lines[13:] == [NO_EXPORT, NO_TRACKS]
    assert len(plays_rows(REAL_WAREHOUSE)) == len(items_of(WEEK[:30]))
    assert BUCKET not in out


@pytest.mark.parametrize("value", ["yes", "0", "true", "11"])
@pytest.mark.parametrize("zone", ["fake", "real"])
def test_offline_takes_only_1_or_nothing(fake_week, monkeypatch, capsys, no_real_aws, zone, value):
    if zone == "real":
        fake_api.write_responses(REAL_RAW_ROOT, WEEK[:5])
        monkeypatch.setenv("RAW_ROOT", str(REAL_RAW_ROOT))
        monkeypatch.setenv("WAREHOUSE", str(REAL_WAREHOUSE))
        with_the_buckets_settings(monkeypatch)
    monkeypatch.setenv("OFFLINE", value)

    err = a_load_failure(*load(capsys))

    assert err == "Load failed: OFFLINE must be 1 or left empty.\n"
    assert no_real_aws == []
    assert not FAKE_WAREHOUSE.exists()
    assert not REAL_WAREHOUSE.exists()


@pytest.mark.parametrize("value", ["1", " 1 ", ""])
def test_offline_changes_nothing_about_a_fake_load(fake_week, monkeypatch, capsys, value):
    monkeypatch.setenv("OFFLINE", value)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "Loaded the fake raw zone into data/fake/listening.duckdb"
    assert out.splitlines()[12:] == [NO_EXPORT, NO_TRACKS]


# Top-up AC8: files only on the laptop are never deleted or changed, and they load.


def test_files_only_on_the_laptop_are_never_changed_or_deleted_and_they_load(bucket, capsys):
    # The bucket holds ten of the 30 files here and one new one. The other 20 are only
    # here, as a hand-run `make sync` leaves them, beside two files the loader never reads.
    shared = in_the_bucket(WEEK[10:20])
    new = in_the_bucket(WEEK[30:31])
    (new_key,) = new
    day = raw_path(REAL_RAW_ROOT, WEEK[0][0]).parent
    (day / "notes.txt").write_text("not a response", encoding="utf-8")
    (day / "20261101T000000Z.json.4242.partial").write_text("{half a fi", encoding="utf-8")
    before = files_under(REAL_RAW_ROOT)
    assert len(before) == 32
    bucket.holds({**shared, **new}, fetched=[new_key])

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "Top-up: 11 files in the bucket, 10 already here, 1 fetched."
    after = files_under(REAL_RAW_ROOT)
    # Every file that was here is here still, with the same bytes, last written when it was.
    assert {name: after[name] for name in before} == before
    assert set(after) - set(before) == {here(new_key).as_posix()}
    # The plays of the files only here are loaded, beside the bucket's.
    local_only = [*WEEK[:10], *WEEK[20:30]]
    assert items_of(local_only)
    for fetched_at, response in local_only:
        rows = query(
            REAL_WAREHOUSE,
            "select count(*) from raw.plays_api where source_file = ?",
            [source_file(fetched_at)],
        )
        assert rows == [(len(response["items"]),)]
    assert len(plays_rows(REAL_WAREHOUSE)) == len(items_of(WEEK[:31]))


# The path printer: `make build` hands dbt the warehouse the loader's own rule picks.


def printed_path(capsys) -> tuple[int, str, str]:
    """Run the path printer. Returns the exit code, stdout and stderr."""
    try:
        warehouse_path.main()
        code = 0
    except SystemExit as stop:
        code = stop.code
    out, err = capsys.readouterr()
    return code, out, err


def test_the_path_printer_prints_the_fake_warehouse_as_an_absolute_path(fake_week, capsys):
    make_load.main()
    capsys.readouterr()

    code, out, err = printed_path(capsys)

    assert (code, err) == (0, "")
    assert out == f"{(fake_week / FAKE_WAREHOUSE).resolve()}\n"
    assert Path(out.strip()).is_absolute()


def test_fake_1_makes_the_path_printer_print_the_fake_warehouse(real_zone, monkeypatch, capsys):
    fake_api.write_responses(zones.FAKE_RAW_ROOT, WEEK)
    monkeypatch.setenv("FAKE", "1")
    make_load.main()
    capsys.readouterr()

    code, out, err = printed_path(capsys)

    assert (code, err) == (0, "")
    assert out == f"{(real_zone / FAKE_WAREHOUSE).resolve()}\n"


def test_the_path_printer_prints_the_real_warehouse_as_an_absolute_path(real_zone, capsys):
    make_load.main()
    capsys.readouterr()

    code, out, err = printed_path(capsys)

    assert (code, err) == (0, "")
    assert out == f"{(real_zone / REAL_WAREHOUSE).resolve()}\n"
    assert Path(out.strip()).is_absolute()


@pytest.mark.parametrize(
    "setting",
    [
        {"WAREHOUSE": "data/fake/secret-name.duckdb"},
        {"WAREHOUSE": "elsewhere/secret-name.duckdb"},
        {"WAREHOUSE": ""},
        {"FAKE": "2"},
    ],
    ids=["warehouse-in-fake", "warehouse-outside-data", "warehouse-unset", "fake-is-2"],
)
def test_the_path_printer_refuses_what_the_loader_refuses(real_zone, monkeypatch, capsys, setting):
    for name, value in setting.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(zones.LoadError) as refusal:
        zones.choose_zone()

    code, out, err = printed_path(capsys)

    assert code == 1
    assert out == ""
    assert err == f"Build stopped: {refusal.value}\n"
    assert "secret-name" not in out + err
    assert not list(real_zone.rglob("*.duckdb"))


def test_the_path_printer_stops_when_the_fake_warehouse_is_not_there_and_makes_none(
    fake_week, capsys
):
    code, out, err = printed_path(capsys)

    assert (code, out) == (1, "")
    assert err == f"Build stopped: {warehouse_path.NO_FAKE_WAREHOUSE}\n"
    assert not FAKE_WAREHOUSE.exists()


def test_the_path_printer_stops_when_the_real_warehouse_is_not_there_and_makes_none(
    real_zone, capsys
):
    code, out, err = printed_path(capsys)

    assert (code, out) == (1, "")
    assert err == f"Build stopped: {warehouse_path.NO_WAREHOUSE}\n"
    assert not REAL_WAREHOUSE.exists()


def test_the_path_printer_never_opens_the_warehouse(fake_week, monkeypatch, capsys):
    make_load.main()
    capsys.readouterr()
    warehouse = fake_week / FAKE_WAREHOUSE
    before = warehouse.read_bytes()

    def refuse(*args, **kwargs):
        raise AssertionError("the path printer opened the warehouse")

    monkeypatch.setattr(duckdb, "connect", refuse)

    code, out, err = printed_path(capsys)

    assert (code, err) == (0, "")
    assert out == f"{warehouse.resolve()}\n"
    assert warehouse.read_bytes() == before


def test_an_unexpected_error_in_the_path_printer_is_one_line_with_no_traceback(
    fake_week, monkeypatch, capsys
):
    def broken():
        raise KeyError("secret-name")

    monkeypatch.setattr(zones, "choose_zone", broken)

    code, out, err = printed_path(capsys)

    assert (code, out) == (1, "")
    assert err == "Build stopped: unexpected KeyError.\n"
