"""Tests for `make load`: the raw zone into the warehouse's two raw tables.

Fake data only. Each test builds its raw zone in a temporary folder from the fake
generator's functions and runs the loader there, so no test reads real plays or makes an
AWS client.
"""

import copy
import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from ingestion import fake_api, load_api
from ingestion.raw_zone import playlist_path, raw_path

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
    for name in ("FAKE", "RAW_ROOT", "WAREHOUSE", "USER_ID"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture
def fake_week(folder):
    """The default fake week, written where `make fake` writes it."""
    fake_api.write_responses(fake_api.FAKE_RAW_ROOT, WEEK)
    fake_api.write_playlist_answers(fake_api.FAKE_RAW_ROOT, ANSWERS)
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
        load_api.main()
        code = 0
    except SystemExit as stop:
        code = stop.code
    out, err = capsys.readouterr()
    return code, out, err


def summary(out: str) -> dict[str, str]:
    """The `label: value` lines the loader prints, after its first line."""
    lines = out.splitlines()[1:]
    return dict(line.split(": ", 1) for line in lines if not line.startswith(" "))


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


def a_load_failure(code: int, out: str, err: str) -> str:
    """The one line a failed load prints. Fails the test if it printed more, or exited 0."""
    assert code == 1
    assert out == ""
    assert err.count("\n") == 1, err
    assert err.startswith("Load failed: ")
    assert "Traceback" not in err
    return err


# AC1: which zone, and the two tables in the fake warehouse.


def test_make_fake_then_make_load_with_no_env_file_builds_both_tables_in_the_fake_warehouse(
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
    assert tables == [("raw", "playlists_api"), ("raw", "plays_api")]
    assert query(warehouse, "select count(*) from raw.plays_api") == [(len(items_of(WEEK)),)]
    assert query(warehouse, "select count(*) from raw.playlists_api") == [(len(ANSWERS),)]
    assert not (tmp_path / REAL_WAREHOUSE).exists()


def test_with_no_raw_root_the_fake_zone_is_loaded(fake_week, capsys):
    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "Loaded the fake raw zone into data/fake/listening.duckdb"
    assert len(plays_rows()) == len(items_of(WEEK))


def test_fake_1_loads_the_fake_zone_even_when_raw_root_and_warehouse_are_set(
    real_zone, monkeypatch, capsys
):
    fake_api.write_responses(fake_api.FAKE_RAW_ROOT, WEEK)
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
    assert out.splitlines()[0] == "Loaded the real raw zone into data/listening.duckdb"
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
    write_plays(fake_api.FAKE_RAW_ROOT, datetime(2026, 11, 2, 11, tzinfo=UTC), items)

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
    fake_api.write_responses(fake_api.FAKE_RAW_ROOT, [WEEK[99], (fetched_at, response)])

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
    fake_api.write_responses(fake_api.FAKE_RAW_ROOT, responses)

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


def loaded_at(table: str) -> list[tuple]:
    return query(FAKE_WAREHOUSE, f"select distinct loaded_at from raw.{table}")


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
    write_plays(fake_api.FAKE_RAW_ROOT, later, WEEK[-1][1]["items"])
    broken = playlist_path(fake_api.FAKE_RAW_ROOT, later, PLAYLISTS[0]["id"])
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
    fake_api.write_responses(fake_api.FAKE_RAW_ROOT, [WEEK[0], WEEK[100]])
    day = raw_path(fake_api.FAKE_RAW_ROOT, WEEK[100][0]).parent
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
    bad = raw_path(fake_api.FAKE_RAW_ROOT, WEEK[50][0])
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
    bad = raw_path(fake_api.FAKE_RAW_ROOT, WEEK[50][0])
    bad.write_text(body, encoding="utf-8")

    err = a_load_failure(*load(capsys))

    assert err == f"Load failed: {source_file(WEEK[50][0])} has no list of plays (items).\n"


def test_a_playlist_answer_that_is_not_a_json_object_stops_the_load_and_is_named(fake_week, capsys):
    fetched_at, playlist_id, _ = ANSWERS[3]
    playlist_path(fake_api.FAKE_RAW_ROOT, fetched_at, playlist_id).write_text("[]")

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
    day = fake_api.FAKE_RAW_ROOT / "spotify_api" / folder_name / "dt=2026-11-01"
    day.mkdir(parents=True, exist_ok=True)
    (day / name).write_text('{"items": []}', encoding="utf-8")

    err = a_load_failure(*load(capsys))

    named = f"spotify_api/{folder_name}/dt=2026-11-01/{name}"
    assert err == f"Load failed: {named} is not named for the fetch it holds.\n"


@pytest.mark.parametrize("what", ["no folder", "no plays files"])
def test_no_raw_zone_or_no_files_says_to_run_make_fake(folder, capsys, what):
    if what == "no plays files":
        fake_api.write_playlist_answers(fake_api.FAKE_RAW_ROOT, ANSWERS)
        (fake_api.FAKE_RAW_ROOT / "spotify_api" / "recently_played").mkdir(parents=True)

    err = a_load_failure(*load(capsys))

    assert err == "Load failed: No fake plays files in data/fake/raw. Run `make fake` first.\n"
    assert not FAKE_WAREHOUSE.exists()


def test_a_real_zone_with_no_files_says_how_to_try_the_fake_one(real_zone, capsys):
    for path in sorted(REAL_RAW_ROOT.rglob("*.json")):
        path.unlink()

    err = a_load_failure(*load(capsys))

    assert "`make fake`" in err
    assert "make load FAKE=1" in err
    assert str(REAL_RAW_ROOT) not in err
    assert not REAL_WAREHOUSE.exists()


def test_run_as_a_program_with_no_raw_zone_it_prints_one_line_and_no_traceback(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "ingestion.load_api"],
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

    err = a_load_failure(*load(capsys))

    assert err == (
        "Load failed: DuckDB read other files than the ones found: a file went missing "
        "during the load, or RAW_ROOT has a glob character such as * or ?.\n"
    )
    assert no_tables(REAL_WAREHOUSE)


def test_a_folder_named_like_a_plays_file_is_not_a_file_and_is_ignored(fake_week, capsys):
    folder_like_a_file = raw_path(fake_api.FAKE_RAW_ROOT, WEEK[-1][0] + timedelta(minutes=1))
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
    write_plays(fake_api.FAKE_RAW_ROOT, between, [])
    fake_api.write_responses(fake_api.FAKE_RAW_ROOT, [first, second])

    code, out, _ = load(capsys)

    assert code == 0
    assert summary(out)["Possible gaps"] == "1"
    lines = out.splitlines()
    gap = lines[lines.index("Possible gaps: 1") + 1]
    assert gap == f"  between {stamp(between)} and {stamp(second[0])}"


def test_a_short_response_whose_plays_are_all_new_is_not_a_gap(folder, capsys):
    first, second = full_pair()
    fake_api.write_responses(fake_api.FAKE_RAW_ROOT, [first])
    write_plays(fake_api.FAKE_RAW_ROOT, second[0], second[1]["items"][:49])

    code, out, _ = load(capsys)

    assert code == 0
    assert summary(out)["Possible gaps"] == "0"


def test_the_first_response_is_not_a_gap(folder, capsys):
    _, second = full_pair()
    fake_api.write_responses(fake_api.FAKE_RAW_ROOT, [second])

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
    "raw_root", [str(fake_api.FAKE_RAW_ROOT), "data/FAKE/raw", "data/fAkE/raw"]
)
def test_a_real_load_from_the_fake_raw_zone_is_refused(real_zone, monkeypatch, capsys, raw_root):
    fake_api.write_responses(fake_api.FAKE_RAW_ROOT, WEEK[:10])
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
    raw_root = load_api.REPO_FAKE_ZONE.parent / folder_name / "raw"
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
        f"Rows in raw.plays_api: {len(items)}",
        f"Different plays: {len(plays_in({'items': items}))}",
        f"Date range (UTC): {played[0]} to {played[-1]}",
        "Rows with no played_at: 0",
        "Rows with no track ID: 0",
        f"Playlist answers in raw.playlists_api: {len(ANSWERS)}, "
        f"from {len(answered)} different playlists",
        "Possible gaps: 0",
        "Key check, responses with the same played_at and track ID twice: 0",
    ]


def test_timestamps_are_utc_whatever_the_machines_time_zone(fake_week):
    result = subprocess.run(
        [sys.executable, "-m", "ingestion.load_api"],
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

    for table in ("plays_api", "playlists_api"):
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

    err = a_load_failure(*load(capsys))

    assert err == "Load failed: Could not open the warehouse (IOException).\n"
    assert "notes-not-a-warehouse" not in err


def test_a_duckdb_error_names_only_its_kind_never_what_the_file_holds(fake_week, capsys):
    # DuckDB won't read a file that isn't UTF-8 as text, and its message names the file.
    # What the loader prints names only the kind of error: no path, and no content.
    bad = raw_path(fake_api.FAKE_RAW_ROOT, WEEK[50][0])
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
