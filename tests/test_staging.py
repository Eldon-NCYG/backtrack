"""The staging model `stg_plays` in transform/models/staging: one row per music play. The
catalogue's four staging models have their own file, test_staging_catalogue.py, and so has
`stg_playlists`, test_staging_playlists.py.

Two warehouses are read here, both in temp folders and neither with a real play in it:

- the fake week (`built`, from conftest.py): fake API responses and a fake export, the
  loader, then dbt. Its stg_plays holds the two sources together (ADR 0032).
- a crafted one (`crafted`): a copy of the fake warehouse whose raw.plays_api is emptied
  and filled with a few invented rows, one for each edge the fake week doesn't have. The
  fake week is all November 2026, so the December and daylight-saving plays are here. Its
  raw.plays_export is emptied, so it says what the API's plays alone give: a play only
  the API has is as it was before the export joined in.

The edges of the union itself, with hand-made rows in both raw tables, are in
test_staging_union.py.

Timestamps are read as microseconds since 1970 and dates as text, so nothing a test
compares depends on the time zone of the machine running it.
"""

import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import duckdb
import pytest
from dbt_runs import (
    RAW_TABLES,
    TRANSFORM,
    duckdb_files_under,
    manifest,
    not_passed,
    project_copy,
    raw_snapshot,
    run_dbt,
    run_make,
    statuses,
)
from fake_union import expected_plays

from ingestion.api import fake_api

MODEL = "model.backtrack.stg_plays"
# The three columns the export brings (ms_played, skipped, is_stream) joined the eleven
# with the union (ADR 0032). hour_nz is the fifteenth, straight after date_nz: the
# dashboard's listening clock reads it (phase 4).
COLUMNS = [
    "user_id",
    "played_at",
    "date_nz",
    "hour_nz",
    "track_id",
    "album_id",
    "context_type",
    "context_uri",
    "playlist_id",
    "source",
    "ms_played",
    "skipped",
    "is_stream",
    "fetched_at",
    "source_file",
]
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
NZ = ZoneInfo("Pacific/Auckland")


def microseconds(moment):
    """An ISO time ending in Z, as microseconds since 1970: what DuckDB's epoch_us gives."""
    return (datetime.fromisoformat(moment.replace("Z", "+00:00")) - EPOCH) // timedelta(
        microseconds=1
    )


def nz_hour(played_at):
    """The New Zealand hour of the day of an instant, by Python's time zone data.

    `played_at` is microseconds since 1970, as `staged` reads it.
    """
    return (EPOCH + timedelta(microseconds=played_at)).astimezone(NZ).hour


def staged(warehouse, time_zone="UTC"):
    """Every row of staging.stg_plays as a dict, read under the given session time zone."""
    con = duckdb.connect(str(warehouse), read_only=True)
    con.execute(f"set TimeZone = '{time_zone}'")
    rows = con.execute(
        """
        select
            user_id,
            epoch_us(played_at),
            cast(date_nz as varchar),
            hour_nz,
            track_id,
            album_id,
            context_type,
            context_uri,
            playlist_id,
            source,
            ms_played,
            skipped,
            is_stream,
            epoch_us(fetched_at),
            source_file
        from staging.stg_plays
        order by
            user_id,
            played_at,
            track_id
        """
    ).fetchall()
    con.close()
    return [dict(zip(COLUMNS, row, strict=True)) for row in rows]


def query(warehouse, sql):
    con = duckdb.connect(str(warehouse), read_only=True)
    rows = con.execute(sql).fetchall()
    con.close()
    return rows


# The crafted rows. Every ID, URI and file name below is invented.

FIRST_FILE = "crafted/dt=2026-12-20/090000.json"
TIED_FILE_EARLIER_NAME = "crafted/dt=2026-12-20/100000_a.json"
TIED_FILE_LATER_NAME = "crafted/dt=2026-12-20/100000_b.json"
# Fetched after every other file, with a name that sorts before all of them. Real file names
# carry the fetch time, so name order and fetch order agree: here they are pulled apart, so
# a model that picked the kept copy by file name alone would pick the wrong one.
LAST_FETCH_EARLIEST_NAME = "crafted/dt=2026-12-20/000000_fetched_last.json"
FETCHED_AT = {
    FIRST_FILE: "2026-12-20T09:00:00Z",
    # Two files fetched at the same instant: only their names can break the tie.
    TIED_FILE_EARLIER_NAME: "2026-12-20T10:00:00Z",
    TIED_FILE_LATER_NAME: "2026-12-20T10:00:00Z",
    LAST_FETCH_EARLIEST_NAME: "2026-12-20T11:00:00Z",
}
NO_CONTEXT_KEY = object()

# played_at in UTC, and the Pacific/Auckland day it falls on. Daylight saving ended in
# New Zealand at 14:00 UTC on 4 April 2026 (3 am on 5 April there): UTC+13 before, UTC+12 after.
NZ_DAYS = {
    "december-10-30-utc-is-the-same-day": ("2026-12-10T10:30:00.000Z", "2026-12-10"),
    "december-11-30-utc-is-the-next-day": ("2026-12-10T11:30:00.000Z", "2026-12-11"),
    "before-the-clocks-go-back-10-30-utc-is-the-same-day": (
        "2026-04-04T10:30:00.000Z",
        "2026-04-04",
    ),
    "before-the-clocks-go-back-11-30-utc-is-the-next-day": (
        "2026-04-04T11:30:00.000Z",
        "2026-04-05",
    ),
    "after-the-clocks-go-back-10-30-utc-is-the-same-day": (
        "2026-04-05T10:30:00.000Z",
        "2026-04-05",
    ),
    # UTC+13 would already make this the 6th. It is 11:30 pm on the 5th.
    "after-the-clocks-go-back-11-30-utc-is-still-the-same-day": (
        "2026-04-05T11:30:00.000Z",
        "2026-04-05",
    ),
    "after-the-clocks-go-back-12-30-utc-is-the-next-day": (
        "2026-04-05T12:30:00.000Z",
        "2026-04-06",
    ),
}

# played_at in UTC, and the Pacific/Auckland hour of the day it falls in, from 0 to 23. Each
# hour is written by hand, and a test holds it to Python's time zone data.
NZ_HOURS = {
    # December is UTC+13, so 11:00 UTC is midnight.
    "a-millisecond-before-midnight-is-hour-23": ("2026-12-10T10:59:59.999Z", 23),
    "midnight-is-hour-0": ("2026-12-10T11:00:00.000Z", 0),
    # The clocks went back at 14:00 UTC on 4 April 2026: 3 am on 5 April became 2 am, so
    # the hour from 2 to 3 happened twice. UTC+13 before, UTC+12 after.
    "half-an-hour-before-the-clocks-go-back-is-hour-2": ("2026-04-04T13:30:00.000Z", 2),
    "half-an-hour-after-the-clocks-go-back-is-hour-2-again": ("2026-04-04T14:30:00.000Z", 2),
    "an-hour-later-still-is-hour-3": ("2026-04-04T15:30:00.000Z", 3),
    # The clocks went forward at 14:00 UTC on 26 September 2026: 2 am on 27 September became
    # 3 am, so that day has no hour 2. UTC+12 before, UTC+13 after.
    "half-an-hour-before-the-clocks-go-forward-is-hour-1": ("2026-09-26T13:30:00.000Z", 1),
    "half-an-hour-after-the-clocks-go-forward-is-hour-3": ("2026-09-26T14:30:00.000Z", 3),
}

# What a play was started from, and what stg_plays should say about it:
# (the play's context, context_type, context_uri, playlist_id).
CONTEXTS = {
    "playlist": (
        {"type": "playlist", "uri": "spotify:playlist:playlist_invented_1"},
        "playlist",
        "spotify:playlist:playlist_invented_1",
        "playlist_invented_1",
    ),
    # The older URI shape, which the sync reads a playlist ID from too.
    "playlist-with-a-user-in-its-uri": (
        {"type": "playlist", "uri": "spotify:user:invented_user:playlist:playlist_invented_2"},
        "playlist",
        "spotify:user:invented_user:playlist:playlist_invented_2",
        "playlist_invented_2",
    ),
    "album": (
        {"type": "album", "uri": "spotify:album:album_invented_9"},
        "album",
        "spotify:album:album_invented_9",
        None,
    ),
    "artist": (
        {"type": "artist", "uri": "spotify:artist:artist_invented_9"},
        "artist",
        "spotify:artist:artist_invented_9",
        None,
    ),
    "null-context": (None, None, None, None),
    "no-context-key": (NO_CONTEXT_KEY, None, None, None),
}


# Who every crafted track and album is credited to. stg_plays reads no artist, but the
# marts built after it fail a track or an album with no position-0 artist (ADR 0009).
ARTISTS = [{"id": "artist_invented_1", "name": "Invented artist"}]


def play(played_at, track_id, context=None, album_id="album_invented_1"):
    """One item of a recently-played response, with only the fields the models read."""
    item = {
        "track": {
            "id": track_id,
            "name": "Invented track",
            "artists": ARTISTS,
            "album": {"id": album_id, "name": "Invented album", "artists": ARTISTS},
        },
        "played_at": played_at,
        "context": context,
    }
    if context is NO_CONTEXT_KEY:
        del item["context"]
    return item


def crafted_rows():
    """The rows as (user_id, source_file, position, item). Position 100 and up means "anywhere"."""
    rows = [
        # Unreadable: no played_at, and no track ID (Spotify gives a local file none).
        (1, FIRST_FILE, 0, play(None, "track_no_time")),
        (1, FIRST_FILE, 1, play("2026-12-01T07:00:00.000Z", None)),
        # Two different tracks with one played_at.
        (1, FIRST_FILE, 2, play("2026-12-01T08:00:00.000Z", "track_twin_a")),
        (1, FIRST_FILE, 3, play("2026-12-01T08:00:00.000Z", "track_twin_b")),
        # One played_at and track for two users.
        (1, FIRST_FILE, 4, play("2026-12-01T08:30:00.000Z", "track_two_users")),
        (2, FIRST_FILE, 5, play("2026-12-01T08:30:00.000Z", "track_two_users")),
        # One play in three responses. The copy to keep is the one fetched last, and of the
        # two fetched last the one in the file with the later name. It is neither the first
        # nor the last row here, and has neither the lowest nor the highest position.
        (1, TIED_FILE_EARLIER_NAME, 7, play("2026-12-02T08:00:00.000Z", "track_copied")),
        (1, TIED_FILE_LATER_NAME, 1, play("2026-12-02T08:00:00.000Z", "track_copied")),
        (1, FIRST_FILE, 6, play("2026-12-02T08:00:00.000Z", "track_copied")),
        # One play three times in one file, which only position can tell apart. The copies
        # differ in their context, so the row shows which one was kept: the highest position.
        (
            1,
            TIED_FILE_EARLIER_NAME,
            3,
            play(
                "2026-12-02T09:00:00.000Z",
                "track_same_file",
                {"type": "album", "uri": "spotify:album:copy_at_position_3"},
            ),
        ),
        (
            1,
            TIED_FILE_EARLIER_NAME,
            4,
            play(
                "2026-12-02T09:00:00.000Z",
                "track_same_file",
                {"type": "album", "uri": "spotify:album:copy_at_position_4"},
            ),
        ),
        (
            1,
            TIED_FILE_EARLIER_NAME,
            2,
            play(
                "2026-12-02T09:00:00.000Z",
                "track_same_file",
                {"type": "album", "uri": "spotify:album:copy_at_position_2"},
            ),
        ),
        # One play in two responses, where the copy fetched last loses on both tie-breakers:
        # its file name sorts first and its position is lower. Only fetched_at picks it.
        (
            1,
            TIED_FILE_LATER_NAME,
            9,
            play(
                "2026-12-02T10:00:00.000Z",
                "track_fetch_order",
                {"type": "album", "uri": "spotify:album:copy_fetched_earlier"},
            ),
        ),
        (
            1,
            LAST_FETCH_EARLIEST_NAME,
            0,
            play(
                "2026-12-02T10:00:00.000Z",
                "track_fetch_order",
                {"type": "album", "uri": "spotify:album:copy_fetched_last"},
            ),
        ),
        # One track played at two times, one copy of each: two plays, not one.
        (1, FIRST_FILE, 8, play("2026-12-04T08:00:00.000Z", "track_played_twice")),
        (1, FIRST_FILE, 9, play("2026-12-04T09:00:00.000Z", "track_played_twice")),
        # played_at to the millisecond, and an album ID of its own.
        (
            1,
            FIRST_FILE,
            7,
            play("2026-12-03T08:00:00.123Z", "track_millisecond", album_id="album_invented_7"),
        ),
    ]
    position = 100
    for case, (played_at, _) in NZ_DAYS.items():
        rows.append((1, FIRST_FILE, position, play(played_at, f"track_nz_{case}")))
        position += 1
    for case, (played_at, _) in NZ_HOURS.items():
        rows.append((1, FIRST_FILE, position, play(played_at, f"track_hour_{case}")))
        position += 1
    for case, (context, *_) in CONTEXTS.items():
        rows.append(
            (1, FIRST_FILE, position, play("2026-12-05T08:00:00.000Z", f"track_{case}", context))
        )
        position += 1
    return rows


# The keys stg_plays should hold for the crafted rows, as (user_id, track_id).
CRAFTED_KEYS = sorted(
    [
        (1, "track_twin_a"),
        (1, "track_twin_b"),
        (1, "track_two_users"),
        (2, "track_two_users"),
        (1, "track_copied"),
        (1, "track_same_file"),
        (1, "track_fetch_order"),
        (1, "track_played_twice"),
        (1, "track_played_twice"),
        (1, "track_millisecond"),
        *[(1, f"track_nz_{case}") for case in NZ_DAYS],
        *[(1, f"track_hour_{case}") for case in NZ_HOURS],
        *[(1, f"track_{case}") for case in CONTEXTS],
    ]
)


def replace_plays(warehouse, rows):
    """Empty raw.plays_api and fill it with crafted rows, built the way the loader builds them.

    The crafted rows are the API's alone. The fake export the copy came with is emptied
    too, so stg_plays holds these plays and no others: tests/test_staging_union.py has the
    two sources together.
    """
    con = duckdb.connect(str(warehouse))
    con.execute("delete from raw.plays_api")
    con.execute("delete from raw.plays_export")
    add_plays(con, rows)
    con.close()


def add_plays(con, rows):
    for user_id, source_file, position, item in rows:
        text = json.dumps(item)
        con.execute(
            # played_at and track_id are read from the item with the loader's own expressions.
            """
            insert into raw.plays_api
            select
                cast(? as integer) as user_id,
                cast(? as timestamptz) as fetched_at,
                cast(? as integer) as position,
                try_cast(cast(? as json) ->> 'played_at' as timestamptz) as played_at,
                cast(? as json) -> 'track' ->> 'id' as track_id,
                cast(? as json) as item,
                ? as source_file,
                now() as loaded_at
            """,
            [user_id, FETCHED_AT[source_file], position, text, text, text, source_file],
        )


@pytest.fixture(scope="module")
def crafted(built, tmp_path_factory):
    """The crafted warehouse, built twice: under UTC, then under Los Angeles time."""
    work = tmp_path_factory.mktemp("crafted")
    warehouse = work / "crafted.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    replace_plays(warehouse, crafted_rows())
    raw_before = raw_snapshot(warehouse)

    first, first_target = run_dbt(work, warehouse, "utc", time_zone="UTC")
    rows_first = staged(warehouse, "UTC")
    second, second_target = run_dbt(
        work, warehouse, "los-angeles", time_zone="America/Los_Angeles"
    )
    rows_second = staged(warehouse, "America/Los_Angeles")
    return {
        "work": work,
        "warehouse": warehouse,
        "raw_before": raw_before,
        "first": first,
        "first_target": first_target,
        "rows_first": rows_first,
        "second": second,
        "second_target": second_target,
        "rows_second": rows_second,
    }


def only(rows, track_id, user_id=1):
    """The one row for a track. Fails if the play is missing or there twice."""
    (row,) = [r for r in rows if r["track_id"] == track_id and r["user_id"] == user_id]
    return row


def damaged_copy(crafted, folder, rows):
    """A copy of the crafted warehouse with more rows, and one dbt build on it."""
    warehouse = folder / "damaged.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    add_plays(con, rows)
    con.close()
    return run_dbt(folder, warehouse, "damaged")


def failed_tests(target):
    return [uid.split(".")[2] for uid, status in statuses(target).items() if status == "fail"]


# Criterion 1: one row for each readable key, and no key twice.


def test_stg_plays_has_one_row_for_each_readable_key_in_the_fake_warehouse(built):
    # Until the union the keys were the readable keys of raw.plays_api. They are now the
    # plays of the two sources together (ADR 0032), which fake_union.py works out in
    # Python from the generators: a play both have is there once, under the export's time.
    assert built["result"].returncode == 0, built["result"].stdout
    readable = query(
        built["warehouse"],
        "select distinct user_id, epoch_us(played_at), track_id from raw.plays_api "
        "where played_at is not null and track_id is not null",
    )
    copies = query(built["warehouse"], "select count(*) from raw.plays_api")[0][0]
    found = [(r["user_id"], r["played_at"], r["track_id"]) for r in staged(built["warehouse"])]
    expected = [(p["user_id"], p["played_at"], p["track_id"]) for p in expected_plays()]

    assert found
    assert len(found) == len(set(found))
    assert sorted(found) == sorted(expected)
    # A play only the API has keeps the key raw.plays_api gives it, and there are some:
    # the fake export stops before the fake week does.
    only_api = [p for p in expected_plays() if p["source"] == "api"]
    assert only_api
    assert {(p["user_id"], p["played_at"], p["track_id"]) for p in only_api} < set(readable)
    # The fake week really has repeats to remove: far more copies than plays.
    assert copies > 10 * len(readable)


def test_the_fake_warehouses_rows_are_the_ones_python_works_out_from_the_two_sources(built):
    # AC1 on the fake data: the source, the three export columns, the album, the context
    # and the fetch time of every play, beside what Python makes of the generators. The
    # New Zealand hour too, since phase 4.
    columns = (
        "user_id",
        "played_at",
        "hour_nz",
        "track_id",
        "album_id",
        "context_type",
        "context_uri",
        "source",
        "ms_played",
        "skipped",
        "is_stream",
        "fetched_at",
    )
    found = [tuple(row[column] for column in columns) for row in staged(built["warehouse"])]
    expected = [tuple(play[column] for column in columns) for play in expected_plays()]

    assert found == expected
    # All three kinds of play are there: both sources, the export only, the API only.
    kinds = {(play["source"], play["fetched_at"] is not None) for play in expected_plays()}
    assert kinds == {("export", True), ("export", False), ("api", True)}


def test_stg_plays_has_exactly_the_readable_keys_of_the_crafted_rows(crafted):
    found = [(r["user_id"], r["track_id"]) for r in crafted["rows_first"]]
    assert sorted(found) == CRAFTED_KEYS


def test_the_crafted_build_passes_every_test_both_times(crafted):
    for result, target in (
        (crafted["first"], crafted["first_target"]),
        (crafted["second"], crafted["second_target"]),
    ):
        assert result.returncode == 0, result.stdout
        assert statuses(target)[MODEL] == "success"
        assert not_passed(target) == {}


# Criterion 2: rows the loader couldn't read a play's time or track from are dropped.


def test_a_raw_row_with_no_played_at_is_not_in_stg_plays_and_the_build_passes(crafted):
    in_raw = query(
        crafted["warehouse"],
        "select count(*) from raw.plays_api where track_id = 'track_no_time' and played_at is null",
    )
    assert in_raw == [(1,)]
    assert crafted["first"].returncode == 0, crafted["first"].stdout
    assert [r for r in crafted["rows_first"] if r["track_id"] == "track_no_time"] == []
    assert [r for r in crafted["rows_first"] if r["played_at"] is None] == []


def test_a_raw_row_with_no_track_id_is_not_in_stg_plays_and_the_build_passes(crafted):
    played_at = microseconds("2026-12-01T07:00:00.000Z")
    in_raw = query(
        crafted["warehouse"],
        f"select count(*) from raw.plays_api where track_id is null "
        f"and epoch_us(played_at) = {played_at}",
    )
    assert in_raw == [(1,)]
    assert crafted["first"].returncode == 0, crafted["first"].stdout
    assert [r for r in crafted["rows_first"] if r["played_at"] == played_at] == []
    assert [r for r in crafted["rows_first"] if r["track_id"] is None] == []


# Criterion 3, and the user_id in the key.


def test_two_different_tracks_with_the_same_played_at_are_both_kept(crafted):
    first = only(crafted["rows_first"], "track_twin_a")
    second = only(crafted["rows_first"], "track_twin_b")
    assert first["played_at"] == second["played_at"] == microseconds("2026-12-01T08:00:00.000Z")


def test_the_same_played_at_and_track_for_two_users_is_one_row_each(crafted):
    first = only(crafted["rows_first"], "track_two_users", user_id=1)
    second = only(crafted["rows_first"], "track_two_users", user_id=2)
    assert first["played_at"] == second["played_at"]


def test_one_track_played_at_two_times_is_two_plays(crafted):
    times = [r["played_at"] for r in crafted["rows_first"] if r["track_id"] == "track_played_twice"]
    assert times == [
        microseconds("2026-12-04T08:00:00.000Z"),
        microseconds("2026-12-04T09:00:00.000Z"),
    ]


# Criterion 4: which copy of a play is kept.


def test_a_play_in_several_responses_keeps_the_fetch_time_of_the_last_one(crafted):
    row = only(crafted["rows_first"], "track_copied")
    assert row["fetched_at"] == microseconds("2026-12-20T10:00:00Z")
    assert row["fetched_at"] != microseconds(FETCHED_AT[FIRST_FILE])


def test_the_copy_fetched_last_is_kept_even_when_its_file_name_and_position_come_first(crafted):
    # Fails if the kept copy is picked by file name or position before fetched_at.
    row = only(crafted["rows_first"], "track_fetch_order")
    assert row["fetched_at"] == microseconds(FETCHED_AT[LAST_FETCH_EARLIEST_NAME])
    assert row["source_file"] == LAST_FETCH_EARLIEST_NAME
    assert row["context_uri"] == "spotify:album:copy_fetched_last"


def test_copies_fetched_at_the_same_instant_keep_the_file_with_the_later_name(crafted):
    row = only(crafted["rows_first"], "track_copied")
    assert row["source_file"] == TIED_FILE_LATER_NAME


def test_copies_in_one_file_keep_the_one_at_the_highest_position(crafted):
    row = only(crafted["rows_first"], "track_same_file")
    assert row["source_file"] == TIED_FILE_EARLIER_NAME
    assert row["context_uri"] == "spotify:album:copy_at_position_4"


def test_every_fake_play_carries_the_fetch_time_and_file_of_its_last_response(built):
    # Until the union this was every row. It is now every play only the API has: a play
    # the export has too carries the export's time and file, and has a test of its own
    # below.
    assert query(built["warehouse"], "select count(*) from staging.stg_plays where source = 'api'")[
        0
    ][0] > 10
    wrong = query(
        built["warehouse"],
        """
        with last_response as (
            select
                user_id,
                played_at,
                track_id,
                max(fetched_at) as fetched_at,
                arg_max(source_file, fetched_at) as source_file
            from raw.plays_api
            group by
                user_id,
                played_at,
                track_id
        )
        select count(*)
        from staging.stg_plays as plays
        left join last_response
            on plays.user_id = last_response.user_id
            and plays.played_at = last_response.played_at
            and plays.track_id = last_response.track_id
        where plays.source = 'api'
            and (
                plays.fetched_at is distinct from last_response.fetched_at
                or plays.source_file is distinct from last_response.source_file
            )
        """,
    )
    assert wrong == [(0,)]


def test_a_fake_play_the_export_has_carries_the_exports_file_and_the_apis_fetch_time(built):
    rows = [row for row in staged(built["warehouse"]) if row["source"] == "export"]
    expected = {
        (play["played_at"], play["track_id"]): play["fetched_at"]
        for play in expected_plays()
        if play["source"] == "export"
    }

    assert rows
    # The fetch time of the API's copy, or none when only the export has the play.
    assert {(row["played_at"], row["track_id"]): row["fetched_at"] for row in rows} == expected
    assert None in expected.values() and any(expected.values())
    # The file is one of the export's, in the delivery's folder of the fake raw zone.
    files = {row["source_file"] for row in rows}
    assert files == {
        row[0] for row in query(built["warehouse"], "select source_file from raw.plays_export")
    }
    assert all("spotify_export/streaming_history/delivered=" in name for name in files)


def test_building_twice_gives_the_same_rows(crafted):
    # The second build ran under another time zone too, and every column still agrees.
    assert crafted["rows_first"]
    assert crafted["rows_second"] == crafted["rows_first"]


# Criterion 5: date_nz is the Pacific/Auckland day.


@pytest.mark.parametrize("case", list(NZ_DAYS), ids=list(NZ_DAYS))
def test_date_nz_is_the_pacific_auckland_day(crafted, case):
    played_at, day = NZ_DAYS[case]
    row = only(crafted["rows_first"], f"track_nz_{case}")
    assert row["played_at"] == microseconds(played_at)
    assert row["date_nz"] == day


# Criterion 6: date_nz does not change with the session time zone.


@pytest.mark.parametrize("zone", ["UTC", "America/Los_Angeles", "Pacific/Auckland"])
def test_the_tz_variable_sets_duckdbs_session_time_zone(zone):
    # What makes the two builds below run under two zones: without this they prove nothing.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import duckdb; "
            "print(duckdb.connect().execute(\"select current_setting('TimeZone')\").fetchone()[0])",
        ],
        env={"PATH": "/usr/bin:/bin", "TZ": zone},
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == zone, result.stderr


@pytest.mark.parametrize("zone", ["UTC", "America/Los_Angeles", "Pacific/Auckland"])
def test_run_dbt_gives_the_build_the_time_zone_it_is_asked_for(zone, tmp_path, monkeypatch):
    # The other half of the test above. run_dbt is what every "built under" test in these
    # files builds with. If it stopped handing the zone on, each of those builds would run
    # in the machine's own zone and the tests would still pass. So the environment run_dbt
    # gives dbt is caught here, and a DuckDB started with it is asked for its zone.
    environments = []

    def caught(command, **given):
        environments.append(given["env"])
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", caught)
    run_dbt(tmp_path, tmp_path / "not_built.duckdb", "zone", time_zone=zone)
    run_dbt(tmp_path, tmp_path / "not_built.duckdb", "none")
    monkeypatch.undo()
    asked_for, machines_own = environments
    # With no zone asked for there is no TZ, so dbt runs in the machine's zone.
    assert "TZ" not in machines_own
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import duckdb; "
            "print(duckdb.connect().execute(\"select current_setting('TimeZone')\").fetchone()[0])",
        ],
        env=asked_for,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == zone, result.stderr


def test_date_nz_is_the_same_built_under_utc_and_under_los_angeles(crafted):
    expected = {f"track_nz_{case}": day for case, (_, day) in NZ_DAYS.items()}
    for rows in (crafted["rows_first"], crafted["rows_second"]):
        found = {r["track_id"]: r["date_nz"] for r in rows if r["track_id"] in expected}
        assert found == expected


@pytest.mark.parametrize("zone", ["UTC", "America/Los_Angeles", "Pacific/Auckland", "Asia/Tokyo"])
def test_date_nz_is_the_same_read_under_any_session_time_zone(crafted, zone):
    # A view runs its query when it is read, so the reader's time zone counts too.
    expected = {f"track_nz_{case}": day for case, (_, day) in NZ_DAYS.items()}
    rows = staged(crafted["warehouse"], zone)
    assert {r["track_id"]: r["date_nz"] for r in rows if r["track_id"] in expected} == expected
    assert rows == crafted["rows_first"]


# hour_nz is the Pacific/Auckland hour of the day, and does not change with the session
# time zone (phase 4: the dashboard's listening clock reads it).


def test_each_hour_written_by_hand_is_the_one_pythons_time_zone_data_gives():
    assert [hour for _, hour in NZ_HOURS.values()] == [23, 0, 2, 2, 3, 1, 3]
    for case, (played_at, hour) in NZ_HOURS.items():
        assert nz_hour(microseconds(played_at)) == hour, case
    utc_hours = {
        case: datetime.fromisoformat(played_at.replace("Z", "+00:00")).hour
        for case, (played_at, _) in NZ_HOURS.items()
    }
    # No case has the same hour in UTC, so an hour read in UTC is wrong for every one.
    assert [case for case, (_, hour) in NZ_HOURS.items() if utc_hours[case] == hour] == []
    # A fixed 13 hours ahead of UTC is right in December, and wrong after the clocks went
    # back in April and before they went forward in September.
    thirteen_ahead_is_wrong = [
        case for case, (_, hour) in NZ_HOURS.items() if (utc_hours[case] + 13) % 24 != hour
    ]
    assert thirteen_ahead_is_wrong == [
        "half-an-hour-after-the-clocks-go-back-is-hour-2-again",
        "an-hour-later-still-is-hour-3",
        "half-an-hour-before-the-clocks-go-forward-is-hour-1",
    ]
    # And a fixed 12 hours ahead is wrong for the other four.
    assert sorted(
        case for case, (_, hour) in NZ_HOURS.items() if (utc_hours[case] + 12) % 24 != hour
    ) == sorted(set(NZ_HOURS) - set(thirteen_ahead_is_wrong))


@pytest.mark.parametrize("case", list(NZ_HOURS), ids=list(NZ_HOURS))
def test_hour_nz_is_the_pacific_auckland_hour(crafted, case):
    played_at, hour = NZ_HOURS[case]
    row = only(crafted["rows_first"], f"track_hour_{case}")
    assert row["played_at"] == microseconds(played_at)
    assert row["hour_nz"] == hour


def test_the_hour_that_happens_twice_is_hour_2_both_times_and_the_missing_hour_is_never_given(
    crafted,
):
    hours = {
        row["played_at"]: row["hour_nz"]
        for row in crafted["rows_first"]
        if row["track_id"].startswith("track_hour_")
    }
    # An hour apart, either side of the clocks going back: the same hour of the day.
    assert hours[microseconds("2026-04-04T13:30:00.000Z")] == 2
    assert hours[microseconds("2026-04-04T14:30:00.000Z")] == 2
    # An hour apart, either side of the clocks going forward: two hours of the day apart.
    assert hours[microseconds("2026-09-26T13:30:00.000Z")] == 1
    assert hours[microseconds("2026-09-26T14:30:00.000Z")] == 3
    # A millisecond apart, either side of midnight: the last hour of one day and the first
    # of the next, as date_nz says too.
    last, first = (
        only(crafted["rows_first"], f"track_hour_{case}")
        for case in ("a-millisecond-before-midnight-is-hour-23", "midnight-is-hour-0")
    )
    assert first["played_at"] - last["played_at"] == 1_000
    assert (last["date_nz"], last["hour_nz"]) == ("2026-12-10", 23)
    assert (first["date_nz"], first["hour_nz"]) == ("2026-12-11", 0)


def test_every_plays_hour_nz_is_the_hour_python_works_out_from_its_played_at(built, crafted):
    fake = staged(built["warehouse"])
    for rows in (crafted["rows_first"], crafted["rows_second"], fake):
        assert rows
        for row in rows:
            assert row["hour_nz"] == nz_hour(row["played_at"]), row["track_id"]
            assert 0 <= row["hour_nz"] <= 23
    # The fake week has plays in many hours of the day, and November is UTC+13 there, so
    # none of them is the hour in UTC.
    assert len({row["hour_nz"] for row in fake}) > 6
    for row in fake:
        assert row["hour_nz"] != (EPOCH + timedelta(microseconds=row["played_at"])).hour


def test_hour_nz_is_the_same_built_under_utc_and_under_los_angeles(crafted):
    expected = {f"track_hour_{case}": hour for case, (_, hour) in NZ_HOURS.items()}
    for rows in (crafted["rows_first"], crafted["rows_second"]):
        found = {r["track_id"]: r["hour_nz"] for r in rows if r["track_id"] in expected}
        assert found == expected


@pytest.mark.parametrize("zone", ["UTC", "America/Los_Angeles", "Pacific/Auckland", "Asia/Tokyo"])
def test_hour_nz_is_the_same_read_under_any_session_time_zone(crafted, zone):
    # A view runs its query when it is read, so the reader's time zone counts too.
    expected = {f"track_hour_{case}": hour for case, (_, hour) in NZ_HOURS.items()}
    rows = staged(crafted["warehouse"], zone)
    assert {r["track_id"]: r["hour_nz"] for r in rows if r["track_id"] in expected} == expected
    assert [r["hour_nz"] for r in rows] == [r["hour_nz"] for r in crafted["rows_first"]]
    assert rows == crafted["rows_first"]


def test_hour_nz_is_an_integer(built, crafted):
    # Not the BIGINT that extract() gives by itself: a whole number like user_id and ms_played.
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        types = dict(
            query(
                warehouse,
                "select column_name, data_type from information_schema.columns "
                "where table_schema = 'staging' and table_name = 'stg_plays'",
            )
        )
        assert types["hour_nz"] == "INTEGER"


# Criterion 7: played_at is a timestamptz and the same instant as in raw.


def test_played_at_is_a_timestamptz(built):
    types = dict(
        query(
            built["warehouse"],
            "select column_name, data_type from information_schema.columns "
            "where table_schema = 'staging' and table_name = 'stg_plays'",
        )
    )
    assert types["played_at"] == "TIMESTAMP WITH TIME ZONE"
    assert types["fetched_at"] == "TIMESTAMP WITH TIME ZONE"
    assert types["date_nz"] == "DATE"


def test_played_at_is_the_same_instant_as_in_raw_to_the_millisecond(crafted):
    row = only(crafted["rows_first"], "track_millisecond")
    assert row["played_at"] == microseconds("2026-12-03T08:00:00.123Z")
    assert row["played_at"] % 1_000_000 == 123_000


def test_every_fake_played_at_is_an_instant_raw_holds_for_that_track(built):
    # Until the union every instant was one raw.plays_api holds. A play the export has
    # now carries the export's `ts`, so the instant is one its own source's raw table
    # holds for that track: the API's for an 'api' row, the export's for an 'export' row.
    in_raw = {
        "api": set(
            query(
                built["warehouse"],
                "select distinct track_id, epoch_us(played_at) from raw.plays_api "
                "where played_at is not null and track_id is not null",
            )
        ),
        "export": set(
            query(
                built["warehouse"],
                "select distinct replace(track_uri, 'spotify:track:', ''), epoch_us(ts) "
                "from raw.plays_export where ts is not null and track_uri is not null",
            )
        ),
    }
    rows = staged(built["warehouse"])

    for source, instants in in_raw.items():
        found = {(r["track_id"], r["played_at"]) for r in rows if r["source"] == source}
        assert found
        assert found <= instants, source
    # Every music record's instant is in stg_plays: the export's time always wins.
    assert {(r["track_id"], r["played_at"]) for r in rows if r["source"] == "export"} == in_raw[
        "export"
    ]


# Criterion 8: the context columns, and the playlist_id rule.


@pytest.mark.parametrize("case", list(CONTEXTS), ids=list(CONTEXTS))
def test_context_columns_come_from_the_plays_context(crafted, case):
    _, context_type, context_uri, playlist_id = CONTEXTS[case]
    row = only(crafted["rows_first"], f"track_{case}")
    assert row["context_type"] == context_type
    assert row["context_uri"] == context_uri
    assert row["playlist_id"] == playlist_id


def test_album_id_is_the_tracks_album(crafted):
    assert only(crafted["rows_first"], "track_millisecond")["album_id"] == "album_invented_7"
    assert only(crafted["rows_first"], "track_copied")["album_id"] == "album_invented_1"


def test_fake_playlist_plays_carry_the_playlist_ids_the_sync_asked_about(built):
    rows = staged(built["warehouse"])
    from_playlists = [r for r in rows if r["context_type"] == "playlist"]
    others = [r for r in rows if r["context_type"] != "playlist"]
    assert from_playlists and others
    assert {r["context_type"] for r in rows} == {"playlist", "album", "artist", None}
    for row in from_playlists:
        assert row["context_uri"] == f"spotify:playlist:{row['playlist_id']}"
    assert {r["playlist_id"] for r in others} == {None}
    # The sync read the same IDs out of the same URIs, to ask for each playlist's details.
    answered = {
        r[0] for r in query(built["warehouse"], "select playlist_id from raw.playlists_api")
    }
    assert answered
    assert answered <= {r["playlist_id"] for r in from_playlists}


def test_a_playlist_context_with_no_uri_fails_the_playlist_id_test(crafted, tmp_path):
    broken = play(
        "2026-12-06T08:00:00.000Z", "track_playlist_no_uri", {"type": "playlist", "uri": None}
    )

    result, target = damaged_copy(crafted, tmp_path, [(1, FIRST_FILE, 900, broken)])

    assert result.returncode != 0
    assert failed_tests(target) == ["assert_stg_plays_playlist_id_matches_context"]


def test_the_playlist_id_test_returns_both_ways_of_breaking_the_rule():
    # The model can only break the rule one way (a playlist with no URI). The test's own
    # query is run here on rows that break it both ways, with ref() swapped for a table.
    text = (TRANSFORM / "tests" / "assert_stg_plays_playlist_id_matches_context.sql").read_text()
    assert text.count("{{ ref('stg_plays') }}") == 1
    con = duckdb.connect()
    con.execute(
        """
        create table stand_in as
        select *
        from (
            values
                ('track_ok_playlist', 'playlist', 'spotify:playlist:p1', 'p1'),
                ('track_ok_album', 'album', 'spotify:album:a1', null),
                ('track_ok_no_context', null, null, null),
                ('track_playlist_without_id', 'playlist', null, null),
                ('track_album_with_id', 'album', 'spotify:album:a1', 'a1'),
                ('track_no_context_with_id', null, null, 'p1')
        ) as rows (track_id, context_type, context_uri, playlist_id)
        """
    )
    con.execute(
        "alter table stand_in add column user_id integer default 1; "
        "alter table stand_in add column played_at timestamptz default now()"
    )

    returned = con.execute(text.replace("{{ ref('stg_plays') }}", "stand_in")).fetchall()
    names = [d[0] for d in con.description]
    con.close()

    assert sorted(dict(zip(names, row, strict=True))["track_id"] for row in returned) == [
        "track_album_with_id",
        "track_no_context_with_id",
        "track_playlist_without_id",
    ]


# Criterion 9: source, and the accepted values.


def test_source_is_api_on_every_row_only_the_api_has_and_export_on_the_rest(built, crafted):
    # Until the union every row said 'api'. The crafted warehouse has no export, so it
    # still does. The fake week has both, and a row says 'export' whenever the export has
    # the play (ADR 0032).
    assert {r["source"] for r in crafted["rows_first"]} == {"api"}
    rows = staged(built["warehouse"])
    assert {r["source"] for r in rows} == {"api", "export"}
    assert [r["source"] for r in rows] == [play["source"] for play in expected_plays()]
    # The three export columns are filled on exactly the rows that say 'export'.
    for row in rows:
        from_the_export = row["source"] == "export"
        assert (row["ms_played"] is not None) == from_the_export
        assert (row["skipped"] is not None) == from_the_export
        assert (row["is_stream"] is not None) == from_the_export


def test_a_play_only_the_api_has_has_null_in_the_three_export_columns(crafted):
    assert crafted["rows_first"]
    for row in crafted["rows_first"]:
        assert (row["ms_played"], row["skipped"], row["is_stream"]) == (None, None, None)


def accepted_values(target, column):
    found = [
        node["test_metadata"]["kwargs"]["values"]
        for node in manifest(target)["nodes"].values()
        if node.get("test_metadata", {}).get("name") == "accepted_values"
        and node["test_metadata"]["kwargs"].get("column_name") == column
        and node["depends_on"]["nodes"] == [MODEL]
    ]
    (values,) = found
    return values


def test_source_has_an_accepted_values_test_that_allows_only_api_and_export(built):
    # It allowed only 'api' until the export joined in (ADR 0032).
    assert accepted_values(built["target"], "source") == ["api", "export"]


@pytest.mark.parametrize("column", ["skipped", "is_stream"])
def test_each_flag_has_an_accepted_values_test_for_true_and_false(built, column):
    assert accepted_values(built["target"], column) == [True, False]
    (quote,) = [
        node["test_metadata"]["kwargs"].get("quote")
        for node in manifest(built["target"])["nodes"].values()
        if node.get("test_metadata", {}).get("name") == "accepted_values"
        and node["test_metadata"]["kwargs"].get("column_name") == column
        and node["depends_on"]["nodes"] == [MODEL]
    ]
    # Compared as the values true and false, not as the texts 'true' and 'false'.
    assert quote is False


def test_hour_nz_has_an_accepted_values_test_for_the_hours_0_to_23_as_numbers(built):
    values = accepted_values(built["target"], "hour_nz")
    by_hand = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23]
    assert values == by_hand == list(range(24))
    # Whole numbers in the .yml: not the texts '0' to '23', and not true and false.
    assert all(type(value) is int for value in values)
    (quote,) = [
        node["test_metadata"]["kwargs"].get("quote")
        for node in manifest(built["target"])["nodes"].values()
        if node.get("test_metadata", {}).get("name") == "accepted_values"
        and node["test_metadata"]["kwargs"].get("column_name") == "hour_nz"
        and node["depends_on"]["nodes"] == [MODEL]
    ]
    # Compared as the numbers 0 to 23, not as the texts '0' to '23'.
    assert quote is False


def test_both_hour_nz_tests_pass_on_the_plays_either_side_of_midnight_and_the_clock_changes(
    crafted,
):
    for target in (crafted["first_target"], crafted["second_target"]):
        found = {
            uid.split(".")[2]: status
            for uid, status in statuses(target).items()
            if "_stg_plays_hour_nz" in uid
        }
        assert sorted(name.partition("_stg_plays_hour_nz")[0] for name in found) == [
            "accepted_values",
            "not_null",
        ]
        assert set(found.values()) == {"pass"}


def test_context_type_has_an_accepted_values_test_for_the_three_known_types(built):
    assert accepted_values(built["target"], "context_type") == ["playlist", "album", "artist"]


def test_a_play_with_no_context_passes_the_accepted_values_test(crafted):
    assert [r for r in crafted["rows_first"] if r["context_type"] is None]
    (name,) = [
        uid
        for uid in statuses(crafted["first_target"])
        if uid.split(".")[2].startswith("accepted_values_stg_plays_context_type")
    ]
    assert statuses(crafted["first_target"])[name] == "pass"


def test_a_raw_row_with_an_unknown_context_type_makes_dbt_build_exit_non_zero(crafted, tmp_path):
    unknown = play(
        "2026-12-06T09:00:00.000Z",
        "track_from_a_show",
        {"type": "show", "uri": "spotify:show:show_invented_1"},
    )

    result, target = damaged_copy(crafted, tmp_path, [(1, FIRST_FILE, 901, unknown)])

    assert result.returncode != 0
    (failed,) = failed_tests(target)
    assert failed.startswith("accepted_values_stg_plays_context_type")


# Criterion 10: the tests on the key, as the manifest shows them.


def model_tests(target, name):
    """The built-in generic tests of one kind that are attached to stg_plays."""
    return [
        node
        for node in manifest(target)["nodes"].values()
        if node.get("test_metadata", {}).get("name") == name
        and node["test_metadata"].get("namespace") is None
        and node["depends_on"]["nodes"] == [MODEL]
    ]


def key_expression(target):
    (unique,) = model_tests(target, "unique")
    return unique["test_metadata"]["kwargs"]["column_name"]


def test_the_key_has_the_built_in_unique_test_on_an_expression_of_its_three_columns(built):
    (unique,) = model_tests(built["target"], "unique")
    expression = unique["test_metadata"]["kwargs"]["column_name"]
    for column in ("user_id", "played_at", "track_id"):
        assert column in expression, column
    assert unique["name"] == "stg_plays_key_is_unique"
    # Attached to the model, not to one column.
    assert unique["column_name"] is None
    assert statuses(built["target"])[unique["unique_id"]] == "pass"


def test_not_null_is_on_each_key_column_and_on_date_nz_hour_nz_and_source(built):
    # hour_nz joined the five in phase 4.
    columns = {
        node["test_metadata"]["kwargs"]["column_name"]
        for node in model_tests(built["target"], "not_null")
    }
    assert columns == {"user_id", "played_at", "track_id", "date_nz", "hour_nz", "source"}


@pytest.mark.parametrize("zone", ["UTC", "Pacific/Auckland"])
def test_the_key_expression_gives_one_value_for_each_key_and_no_more(built, zone):
    # Run on the raw copies, where every key repeats: the expression must give as many
    # values as there are keys, so the unique test fails on a repeat and only on a repeat.
    expression = key_expression(built["target"])
    con = duckdb.connect(str(built["warehouse"]), read_only=True)
    con.execute(f"set TimeZone = '{zone}'")
    rows, values, keys = con.execute(
        f"""
        select
            count(*),
            count(distinct {expression}),
            count(distinct (user_id, played_at, track_id))
        from raw.plays_api
        where played_at is not null
            and track_id is not null
        """
    ).fetchone()
    con.close()
    assert values == keys
    assert rows > keys


def test_the_key_expression_reads_the_same_under_any_session_time_zone(crafted):
    expression = key_expression(crafted["first_target"])
    found = []
    for zone in ("UTC", "America/Los_Angeles", "Pacific/Auckland"):
        con = duckdb.connect(str(crafted["warehouse"]), read_only=True)
        con.execute(f"set TimeZone = '{zone}'")
        found.append(
            con.execute(f"select {expression} from staging.stg_plays order by all").fetchall()
        )
        con.close()
    assert found[0]
    assert found[0] == found[1] == found[2]
    assert len(set(found[0])) == len(CRAFTED_KEYS)


# Criterion 11: where the model lands, and what the build leaves alone.


def relations(warehouse):
    return sorted(
        query(
            warehouse,
            "select table_schema, table_name, table_type from information_schema.tables",
        )
    )


def test_stg_plays_is_a_view_in_the_staging_schema(built):
    assert ("staging", "stg_plays", "VIEW") in relations(built["warehouse"])


def test_no_main_staging_schema_is_made(built):
    schemas = {r[0] for r in query(built["warehouse"], "select schema_name from duckdb_schemas()")}
    assert "staging" in schemas
    assert not [name for name in schemas if "main_" in name]


def test_the_build_makes_the_nine_views_the_fifteen_tables_and_nothing_else(built):
    # Ten tables until phase 4 added the eleventh, mart_track_first_play. Seven views and
    # eleven tables until the sync's runs added two views and three tables (ADR 0037).
    assert relations(built["warehouse"]) == [
        ("intermediate", "int_sessions", "VIEW"),
        ("marts", "bridge_album_artist", "BASE TABLE"),
        ("marts", "bridge_track_artist", "BASE TABLE"),
        ("marts", "dim_album", "BASE TABLE"),
        ("marts", "dim_artist", "BASE TABLE"),
        ("marts", "dim_date", "BASE TABLE"),
        ("marts", "dim_playlist", "BASE TABLE"),
        ("marts", "dim_track", "BASE TABLE"),
        ("marts", "fct_plays", "BASE TABLE"),
        ("marts", "fct_possible_gaps", "BASE TABLE"),
        ("marts", "fct_sessions", "BASE TABLE"),
        ("marts", "fct_sync_runs", "BASE TABLE"),
        ("marts", "mart_monthly_top", "BASE TABLE"),
        ("marts", "mart_playlist_answers", "BASE TABLE"),
        ("marts", "mart_sync_days", "BASE TABLE"),
        ("marts", "mart_track_first_play", "BASE TABLE"),
        ("raw", "playlists_api", "BASE TABLE"),
        ("raw", "plays_api", "BASE TABLE"),
        # The loader's, since phase 3, step 5. The build makes nothing from it yet.
        ("raw", "plays_export", "BASE TABLE"),
        # The loader's, since phase 4: one row per saved response (ADR 0037).
        ("raw", "responses_api", "BASE TABLE"),
        # The loader's too, since phase 3, step 7. The build makes nothing from it yet.
        ("raw", "tracks", "BASE TABLE"),
        ("staging", "stg_album_artists", "VIEW"),
        ("staging", "stg_albums", "VIEW"),
        ("staging", "stg_playlists", "VIEW"),
        ("staging", "stg_plays", "VIEW"),
        ("staging", "stg_response_plays", "VIEW"),
        ("staging", "stg_sync_runs", "VIEW"),
        ("staging", "stg_track_artists", "VIEW"),
        ("staging", "stg_tracks", "VIEW"),
    ]


def test_the_build_leaves_the_raw_tables_rows_unchanged(built, crafted):
    for case in (built, crafted):
        # The export's raw table is the third since phase 3, step 5, the track lookups'
        # the fourth since step 7, and the table of responses the fifth since phase 4.
        assert set(case["raw_before"]) == RAW_TABLES
        assert raw_snapshot(case["warehouse"]) == case["raw_before"]


# Criterion 12: a load under the existing view.


def test_make_all_twice_passes_and_the_view_reads_the_second_load(tmp_path):
    project_copy(tmp_path)
    for target in ("fake", "all"):
        result = run_make(tmp_path, target)
        assert result.returncode == 0, result.stdout + result.stderr
    warehouse = tmp_path / "data" / "fake" / "listening.duckdb"
    plays_before = len(staged(warehouse))

    # One more response lands in the fake raw zone, with one play no earlier file has.
    fetched_at = fake_api.FIRST_FETCH + timedelta(days=30)
    new_play = {
        "played_at": fetched_at - timedelta(minutes=5),
        "track": {
            "id": "track_second_load",
            "artists": ARTISTS,
            "album": {"id": "album_invented_1", "artists": ARTISTS},
        },
        "context": None,
    }
    fake_api.write_responses(
        tmp_path / "data" / "fake" / "raw",
        [(fetched_at, fake_api.build_response([new_play], fetched_at))],
    )
    result = run_make(tmp_path, "all")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not_passed(tmp_path / "transform" / "target") == {}
    assert statuses(tmp_path / "transform" / "target")[MODEL] == "success"
    rows = staged(warehouse)
    assert len(rows) == plays_before + 1
    assert only(rows, "track_second_load")["fetched_at"] == (fetched_at - EPOCH) // timedelta(
        microseconds=1
    )
    assert duckdb_files_under(tmp_path) == {warehouse}


# Criterion 13: the model is documented.


def models_in(target):
    return [n for n in manifest(target)["nodes"].values() if n["resource_type"] == "model"]


def test_every_model_and_every_model_column_has_a_description(built):
    models = models_in(built["target"])
    assert sorted(m["name"] for m in models) == [
        "bridge_album_artist",
        "bridge_track_artist",
        "dim_album",
        "dim_artist",
        "dim_date",
        "dim_playlist",
        "dim_track",
        "fct_plays",
        "fct_possible_gaps",
        "fct_sessions",
        "fct_sync_runs",
        "int_sessions",
        "mart_monthly_top",
        "mart_playlist_answers",
        "mart_sync_days",
        "mart_track_first_play",
        "stg_album_artists",
        "stg_albums",
        "stg_playlists",
        "stg_plays",
        "stg_response_plays",
        "stg_sync_runs",
        "stg_track_artists",
        "stg_tracks",
    ]
    for model in models:
        assert model["description"].strip(), model["name"]
        assert model["columns"], model["name"]
        for name, column in model["columns"].items():
            assert column["description"].strip(), f"{model['name']}.{name}"


def test_the_documented_columns_are_the_columns_the_view_has(built):
    model = manifest(built["target"])["nodes"][MODEL]
    actual = [row[0] for row in query(built["warehouse"], "describe staging.stg_plays")]
    assert list(model["columns"]) == actual == COLUMNS
    # Fifteen since phase 4, with the hour straight after the day it is the hour of.
    assert len(actual) == 15
    assert actual[:5] == ["user_id", "played_at", "date_nz", "hour_nz", "track_id"]


def test_each_models_description_states_its_grain(built):
    models = models_in(built["target"])
    assert models
    for model in models:
        assert "Grain: one row per " in model["description"], model["name"]
    description = manifest(built["target"])["nodes"][MODEL]["description"]
    for column in ("`user_id`", "`played_at`", "`track_id`"):
        assert column in description, column

