"""Sessions and the play fact: `int_sessions`, a view in schema `intermediate` with one row
per play and the session it is in, and the two facts in `marts` that read it, `fct_sessions`
(one row per listening session) and `fct_plays` (one row per play).

The session rule: a play starts a new session when it is the user's first, or when more than
30 minutes separate its `played_at` from the play before. A session's ID is the md5 of its
user, a `|` and its first play's instant as a whole number of microseconds.

Two warehouses are read by most tests here, both in temp folders and neither with a real play
in it:

- the fake week (`built`, from conftest.py). It has one user and no two plays at one instant,
  so it can't show that two users are kept apart or how a tie is sorted.
- a crafted one (`crafted`): a copy of the fake warehouse whose raw.plays_api is emptied and
  filled with invented rows, built under three session time zones. Its three users are 1, 2
  and 11, and every play below is labelled, by hand, with the session it should be in.
  Its raw.plays_export is emptied, so every play in it is one only the API has.

A third (`hours`) holds test_staging.py's crafted plays, built under the same three zones.
Only the tests of `fct_plays.hour_nz` read it: it has the plays either side of New Zealand
midnight and of the two clock changes.

The fake week has a fake export too since the union (ADR 0032), so its facts hold plays of
both sources: the export's listen time and flags, which plays count, and a session's skips
are checked on it. The edges of those, with hand-made rows, are in test_staging_union.py.

What a session's start, end, day, count and ID should be is worked out here in Python, never
with the models' own SQL.
"""

import hashlib
import itertools
import json
import re
import shutil
import subprocess
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import duckdb
import pytest
from dbt_runs import (
    DBT,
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

# The check that a model never asks the time or the zone is test_marts_dim_date.py's.
from test_marts_dim_date import CLOCKS, split_sql

# The plays either side of New Zealand midnight and of the two clock changes, each with its
# hour written by hand, are test_staging.py's, and so is the way its crafted rows are loaded.
from test_staging import NZ_HOURS, nz_hour, replace_plays
from test_staging import crafted_rows as staging_crafted_rows

INT = "int_sessions"
SESSIONS = "fct_sessions"
PLAYS = "fct_plays"
# Each model's schema, how it is stored, and its columns in order with DuckDB's types.
SCHEMAS = {INT: "intermediate", SESSIONS: "marts", PLAYS: "marts"}
STORED_AS = {INT: "view", SESSIONS: "table", PLAYS: "table"}
TYPES = {
    INT: {
        "user_id": "INTEGER",
        "played_at": "TIMESTAMP WITH TIME ZONE",
        "track_id": "VARCHAR",
        "session_id": "VARCHAR",
        "session_started_at": "TIMESTAMP WITH TIME ZONE",
    },
    SESSIONS: {
        "session_id": "VARCHAR",
        "user_id": "INTEGER",
        "started_at": "TIMESTAMP WITH TIME ZONE",
        "ended_at": "TIMESTAMP WITH TIME ZONE",
        "date_nz": "DATE",
        "tracks_played": "INTEGER",
        # Added with the union (ADR 0032).
        "skips": "INTEGER",
    },
    PLAYS: {
        "user_id": "INTEGER",
        "played_at": "TIMESTAMP WITH TIME ZONE",
        "date_nz": "DATE",
        # The New Zealand hour of the day, carried from stg_plays since phase 4.
        "hour_nz": "INTEGER",
        "track_id": "VARCHAR",
        "album_id": "VARCHAR",
        "session_id": "VARCHAR",
        "context_type": "VARCHAR",
        "context_uri": "VARCHAR",
        "playlist_id": "VARCHAR",
        "source": "VARCHAR",
        # The last four came with the union (ADR 0032).
        "ms_played": "INTEGER",
        "skipped": "BOOLEAN",
        "is_stream": "BOOLEAN",
        "is_counted": "BOOLEAN",
    },
}
GRAINS = {
    INT: "Grain: one row per play.",
    SESSIONS: "Grain: one row per listening session.",
    PLAYS: "Grain: one row per play.",
}
# The models each one reads, all with ref(). fct_sessions read int_sessions and stg_plays
# until the union. It now reads fct_plays alone (ADR 0032): a session is built over every
# row of the play fact, which is where a play says whether it counts. fct_plays read
# int_sessions and stg_plays until the lookups were read: it reads stg_tracks too, for the
# album of a play only the export has (ADR 0033). Not dim_track, which has the same rows:
# the album test compares fct_plays with dim_track, and while fct_plays is not built from
# dim_track, a failure of that test skips no model
# (test_a_track_whose_play_and_dim_track_row_disagree_on_album_fails_the_album_test).
READS = {
    INT: ["stg_plays"],
    SESSIONS: ["fct_plays"],
    PLAYS: ["int_sessions", "stg_plays", "stg_tracks"],
}
# The one expression each three-column key is tested with, the same as stg_plays's.
KEY_EXPRESSION = (
    "cast(user_id as varchar) || '|' || cast(epoch_us(played_at) as varchar) || '|' || track_id"
)
ROW_TEST = "assert_fct_plays_has_the_rows_of_stg_plays"
ALBUM_TEST = "assert_fct_plays_album_matches_dim_track"
TOTALS_TEST = "assert_mart_monthly_top_plays_add_up_to_fct_plays"
FIRST_PLAY_TEST = "assert_mart_track_first_play_is_the_first_counted_play"
NZ = ZoneInfo("Pacific/Auckland")
UTC = ZoneInfo("UTC")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
HALF_AN_HOUR = 30 * 60 * 1_000_000  # in microseconds
# The session time zones the crafted warehouse is built under, in this order. dbt gets each
# one in the TZ variable, which DuckDB takes as the session's zone (test_staging.py shows it).
ZONES = ["UTC", "America/Los_Angeles", "Pacific/Auckland"]
# Functions of DuckDB's that give the hour of an instant, or that an hour could be worked
# out from: a part of a time, a time cut down to the hour, the time between two instants,
# or a count of seconds. It is not every function that takes a time apart (there is a
# `second` and a `year` too). With no zone named, each one that is given an instant reads
# the session's time zone. epoch_us is not one of them: the models use it for the whole
# instant as a number, which is the same in every zone.
PARTS_OF_A_TIME = (
    "extract",
    "date_part",
    "datepart",
    "date_trunc",
    "datetrunc",
    "date_diff",
    "datediff",
    "date_sub",
    "datesub",
    "time_bucket",
    "hour",
    "minute",
    "epoch",
    "epoch_ms",
)


def parts_of_a_time(code):
    """Each call in `code`, as split_sql gives it, to one of the functions above, in order.

    The whole name is matched, so `regexp_extract(` is not `extract(` and `epoch_us(` is
    not `epoch(`.
    """
    return re.findall(rf"(?<![a-z0-9_])({'|'.join(PARTS_OF_A_TIME)})\(", code)

# How each relation is read here: every instant as whole microseconds, so no row depends on
# the zone the test reads it in.
SELECTS = {
    INT: "user_id, epoch_us(played_at), track_id, session_id, epoch_us(session_started_at)",
    SESSIONS: "session_id, user_id, epoch_us(started_at), epoch_us(ended_at), date_nz, "
    "tracks_played, skips",
    PLAYS: "user_id, epoch_us(played_at), date_nz, hour_nz, track_id, album_id, session_id, "
    "context_type, context_uri, playlist_id, source, ms_played, skipped, is_stream, is_counted",
}
# fct_plays without its session and without is_counted: the columns stg_plays has too.
STAGED = (
    "user_id, epoch_us(played_at), date_nz, hour_nz, track_id, album_id, context_type, "
    "context_uri, playlist_id, source, ms_played, skipped, is_stream"
)
# Where a column sits in a row read with SELECTS[PLAYS], and in one read with STAGED. Both
# moved one along from track_id on when hour_nz came in after date_nz (phase 4).
P_USER, P_PLAYED_AT, P_DAY, P_HOUR, P_TRACK, P_ALBUM, P_SESSION = range(7)
P_SOURCE, P_MS_PLAYED, P_SKIPPED, P_IS_STREAM, P_IS_COUNTED = range(10, 15)
S_USER, S_PLAYED_AT, S_DAY, S_HOUR, S_TRACK, S_ALBUM = range(6)
S_SOURCE, S_MS_PLAYED, S_SKIPPED, S_IS_STREAM = range(9, 13)


def model_id(model):
    return f"model.backtrack.{model}"


def relation(model):
    return f"{SCHEMAS[model]}.{model}"


def query(warehouse, sql, zone="UTC"):
    con = duckdb.connect(str(warehouse), read_only=True)
    con.execute(f"set TimeZone = '{zone}'")
    rows = con.execute(sql).fetchall()
    con.close()
    return rows


def rows_of(warehouse, model, zone="UTC"):
    """Every row of one of the three models, sorted."""
    return query(warehouse, f"select {SELECTS[model]} from {relation(model)} order by all", zone)


def staged_plays(warehouse):
    return query(warehouse, f"select {STAGED} from staging.stg_plays order by all")


def micros(text):
    """An instant as whole microseconds since 1970, worked out in Python."""
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return (moment - EPOCH) // timedelta(microseconds=1)


def nz_day(microseconds):
    """The New Zealand calendar day of an instant, by Python's time zone data."""
    return (EPOCH + timedelta(microseconds=microseconds)).astimezone(NZ).date()


def utc_day(microseconds):
    return (EPOCH + timedelta(microseconds=microseconds)).date()


def python_id(user_id, started):
    """A session's ID as ADR 0026 defines it, made with Python's own md5."""
    return hashlib.md5(f"{user_id}|{started}".encode()).hexdigest()


def sessions_in_python(plays):
    """The session rule, written again in Python: {(user_id, start): [(played_at, track_id)]}.

    `plays` are (user_id, played_at in microseconds, track_id).
    """
    by_user = defaultdict(list)
    for user_id, played_at, track_id in plays:
        by_user[user_id].append((played_at, track_id))
    found = {}
    for user_id, rows in by_user.items():
        start = previous = None
        for played_at, track_id in sorted(rows):
            if previous is None or played_at - previous > HALF_AN_HOUR:
                start = played_at
            found.setdefault((user_id, start), []).append((played_at, track_id))
            previous = played_at
    return found


def counts(source, ms_played, skipped):
    """Pick 3 of ADR 0032, in Python: does this play count as a play?

    A play only the API has counts: the API lists a play only when it does. A play the
    export has counts when it ran 30 seconds or more and was not skipped.
    """
    if source == "api":
        return True
    return ms_played is not None and ms_played >= 30_000 and skipped is not True


def session_rows_in_python(staged):
    """What fct_sessions should hold, from rows of stg_plays read with STAGED, sorted.

    A session is made of every play, counted or not. `tracks_played` is its counted plays,
    and `skips` its skipped ones, or None when no play in it says whether it was skipped.
    """
    by_key = {(row[S_USER], row[S_PLAYED_AT], row[S_TRACK]): row for row in staged}
    rows = []
    for (user_id, start), plays in sessions_in_python(
        (row[S_USER], row[S_PLAYED_AT], row[S_TRACK]) for row in staged
    ).items():
        first = min(plays)
        its_rows = [by_key[(user_id, played_at, track_id)] for played_at, track_id in plays]
        skipped = [row[S_SKIPPED] for row in its_rows if row[S_SKIPPED] is not None]
        rows.append(
            (
                python_id(user_id, start),
                user_id,
                start,
                max(plays)[0],
                by_key[(user_id, first[0], first[1])][S_DAY],
                sum(
                    counts(row[S_SOURCE], row[S_MS_PLAYED], row[S_SKIPPED]) for row in its_rows
                ),
                sum(skipped) if skipped else None,
            )
        )
    return sorted(rows)


# The crafted rows. Every ID, name, URI and file name below is invented.

# The start of user 1's first session: midnight UTC on 1 January 2027, which is 1 pm that
# day in New Zealand. As microseconds it begins `17`.
FIRST_START = "2027-01-01T00:00:00.000Z"
# The start of user 11's only session: the same digits without the leading 1, which is an
# evening in April 1995. Without a separator, user `1` and `1798...` run together into the
# same text as user `11` and `798...`.
NINETIES_START = "1995-04-24T22:13:20.000Z"
# The instant user 1 and user 2 each start a session at.
SHARED_START = "2027-01-01T03:00:00.000Z"
# The first and the last play of user 1's long session: 75 minutes apart, with two plays
# between them.
LONG_START = "2027-01-01T05:00:00.000Z"
LONG_END = "2027-01-01T06:15:00.000Z"

# Each play as (user_id, played_at, track_id, the session it should be in). The label is
# written by hand: the tests hold the models to it.
CRAFTED_PLAYS = [
    # The user's first play starts a session.
    (1, FIRST_START, "track_a", "1 first"),
    # Exactly 30 minutes after the play before: the same session.
    (1, "2027-01-01T00:30:00.000Z", "track_b", "1 first"),
    # 30 minutes and 1 millisecond after the play before: a new session.
    (1, "2027-01-01T01:00:00.001Z", "track_c", "1 after the gap"),
    # Two tracks at one played_at in the middle of a session, the higher track ID first here.
    (1, "2027-01-01T01:10:00.000Z", "track_e", "1 after the gap"),
    (1, "2027-01-01T01:10:00.000Z", "track_d", "1 after the gap"),
    # The session's first track again: a track played twice in a session counts twice.
    (1, "2027-01-01T01:20:00.000Z", "track_c", "1 after the gap"),
    # Two tracks at one played_at that are the first plays of a session, and one after them.
    (1, SHARED_START, "track_h", "1 tied start"),
    (1, SHARED_START, "track_g", "1 tied start"),
    (1, "2027-01-01T03:05:00.000Z", "track_a", "1 tied start"),
    # Four plays, each 25 minutes after the one before: no gap is more than 30 minutes, so
    # it is one session, and its last play is 75 minutes after its first. A rule that
    # measured from the session's first play would cut it.
    (1, LONG_START, "track_d", "1 long run"),
    (1, "2027-01-01T05:25:00.000Z", "track_e", "1 long run"),
    (1, "2027-01-01T05:50:00.000Z", "track_f", "1 long run"),
    (1, LONG_END, "track_g", "1 long run"),
    # Ten to midnight on 1 January in New Zealand, then ten past midnight on 2 January.
    (1, "2027-01-01T10:50:00.000Z", "track_b", "1 over midnight"),
    (1, "2027-01-01T11:10:00.000Z", "track_c", "1 over midnight"),
    # One play alone, at 9 am on 3 January in New Zealand, which is still 2 January in UTC
    # and in Los Angeles.
    (1, "2027-01-02T20:00:00.000Z", "track_b", "1 one play"),
    # User 2's first play is ten minutes after user 1's first and twenty before user 1's
    # second: a rule that forgets whose play it is puts it inside user 1's session.
    (2, "2027-01-01T00:10:00.000Z", "track_a", "2 own start"),
    # User 2 starts again at the instant user 1 does.
    (2, SHARED_START, "track_g", "2 shared start"),
    (2, "2027-01-01T03:20:00.000Z", "track_f", "2 shared start"),
    (11, NINETIES_START, "track_a", "11 nineties"),
]
# What the labels above come to, counted by hand.
CRAFTED_SESSION_COUNT = 9
SESSIONS_PER_USER = {1: 6, 2: 2, 11: 1}

# One response file per user, each fetched after all of that user's plays.
SYNC_OF = {
    1: "crafted/dt=2027-01-03/000000_user_1.json",
    2: "crafted/dt=2027-01-01/040000_user_2.json",
    11: "crafted/dt=1995-04-25/000000_user_11.json",
}
FETCHED_AT = {
    SYNC_OF[1]: "2027-01-03T00:00:00Z",
    SYNC_OF[2]: "2027-01-01T04:00:00Z",
    SYNC_OF[11]: "1995-04-25T00:00:00Z",
}
ALBUM_OF = {
    "track_a": "album_one",
    "track_b": "album_one",
    "track_c": "album_one",
    "track_d": "album_one",
    "track_e": "album_two",
    "track_f": "album_two",
    "track_g": "album_two",
    "track_h": "album_two",
}
# What two of the plays were started from. The rest have no context.
PLAYLIST_CONTEXT = {"type": "playlist", "uri": "spotify:playlist:playlist_invented"}
ALBUM_CONTEXT = {"type": "album", "uri": "spotify:album:album_one"}
CONTEXT_OF = {
    (1, FIRST_START, "track_a"): PLAYLIST_CONTEXT,
    (1, "2027-01-01T00:30:00.000Z", "track_b"): ALBUM_CONTEXT,
}


def track_body(track_id, album_id=None):
    """A track as the API sends it inside a play, with the fields the models read.

    The track and its album each have one artist, so the catalogue's tests pass.
    """
    album_id = album_id or ALBUM_OF[track_id]
    artists = [
        {
            "id": "artist_invented",
            "name": "Invented artist",
            "uri": "spotify:artist:artist_invented",
        }
    ]
    return {
        "id": track_id,
        "name": f"Invented {track_id}",
        "uri": f"spotify:track:{track_id}",
        "duration_ms": 200_000,
        "external_ids": {"isrc": "ZZINV2600001"},
        "artists": artists,
        "album": {
            "album_type": "album",
            "artists": artists,
            "id": album_id,
            "images": [],
            "name": f"Invented {album_id}",
            "release_date": "2020-05-17",
            "release_date_precision": "day",
            "total_tracks": 10,
            "uri": f"spotify:album:{album_id}",
        },
    }


def crafted_rows():
    """The rows as (user_id, source_file, fetched_at, position, item), a response per user."""
    rows = []
    for user_id, source_file in SYNC_OF.items():
        plays = [play for play in CRAFTED_PLAYS if play[0] == user_id]
        # A response lists the newest play first.
        for position, (_, played_at, track_id, _) in enumerate(reversed(plays)):
            item = {
                "track": track_body(track_id),
                "played_at": played_at,
                "context": CONTEXT_OF.get((user_id, played_at, track_id)),
            }
            rows.append((user_id, source_file, FETCHED_AT[source_file], position, item))
    return rows


def add_plays(con, rows):
    """Insert crafted rows into raw.plays_api, built the way the loader builds them."""
    for user_id, source_file, fetched_at, position, item in rows:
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
            [user_id, fetched_at, position, text, text, text, source_file],
        )


def rows_or_nothing(warehouse, model):
    """One model's rows, or None if it is missing.

    A broken build must fail the tests that read it, each for its own reason, not stop the
    fixture: test_the_crafted_build_passes_every_test_under_each_time_zone says whether it
    passed.
    """
    try:
        return rows_of(warehouse, model)
    except duckdb.Error:
        return None


@pytest.fixture(scope="module")
def crafted(built, tmp_path_factory):
    """The crafted warehouse, built three times over: once under each zone in ZONES."""
    work = tmp_path_factory.mktemp("crafted-sessions")
    warehouse = work / "crafted.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute("delete from raw.plays_api")
    # The crafted rows are the API's alone. The fake export the copy came with is emptied
    # too, so stg_plays holds these plays and no others: tests/test_staging_union.py has
    # the two sources together.
    con.execute("delete from raw.plays_export")
    add_plays(con, crafted_rows())
    # The copy came with the fake week's facts. Without them, a build that fails to make a
    # table leaves none, not November's.
    con.execute("drop table if exists marts.fct_plays")
    con.execute("drop table if exists marts.fct_sessions")
    con.close()
    raw_before = raw_snapshot(warehouse)

    builds = {}
    for zone in ZONES:
        result, target = run_dbt(work, warehouse, zone.lower().replace("/", "-"), time_zone=zone)
        builds[zone] = {
            "result": result,
            "target": target,
            **{model: rows_or_nothing(warehouse, model) for model in TYPES},
        }
    return {
        "work": work,
        "warehouse": warehouse,
        "raw_before": raw_before,
        "builds": builds,
        # Each model's rows from the first build, under UTC, by the model's name.
        **{model: builds["UTC"][model] for model in TYPES},
    }


def expected_sessions():
    """The crafted sessions, by label, from the hand-written labels and Python alone."""
    grouped = defaultdict(list)
    for user_id, played_at, track_id, label in CRAFTED_PLAYS:
        grouped[label].append((user_id, micros(played_at), track_id))
    found = {}
    for label, plays in grouped.items():
        (user_id,) = {play[0] for play in plays}
        started = min(play[1] for play in plays)
        found[label] = {
            "session_id": python_id(user_id, started),
            "user_id": user_id,
            "started_at": started,
            "ended_at": max(play[1] for play in plays),
            "date_nz": nz_day(started),
            # Every crafted play is the API's alone, so each one counts and none says
            # whether it was skipped.
            "tracks_played": len(plays),
            "skips": None,
        }
    return found


def expected_session_rows():
    """What fct_sessions should hold for the crafted rows, sorted as rows_of sorts them."""
    return sorted(
        (
            s["session_id"],
            s["user_id"],
            s["started_at"],
            s["ended_at"],
            s["date_nz"],
            s["tracks_played"],
            s["skips"],
        )
        for s in expected_sessions().values()
    )


def session_of(rows, user_id, played_at, track_id):
    """The session_id and session start int_sessions gives one crafted play."""
    (row,) = [row for row in rows if row[:3] == (user_id, micros(played_at), track_id)]
    return row[3], row[4]


def labelled(rows):
    """int_sessions' rows as {label: set of session_ids its plays were given}."""
    found = defaultdict(set)
    for user_id, played_at, track_id, label in CRAFTED_PLAYS:
        found[label].add(session_of(rows, user_id, played_at, track_id)[0])
    return found


def session_row(crafted, label):
    """The one row of fct_sessions for a labelled session, by column name."""
    session_id = expected_sessions()[label]["session_id"]
    (row,) = [row for row in crafted[SESSIONS] if row[0] == session_id]
    return dict(zip(TYPES[SESSIONS], row, strict=True))


def run_dbt_test(work, warehouse, name, select):
    """One `dbt test` of the selected tests, on the warehouse as it stands.

    `dbt build` would make the tables again first. This runs the tests only, so a test can
    be shown a table that was changed by hand.
    """
    home = work / "home"
    home.mkdir(exist_ok=True)
    target = work / f"target-{name}"
    result = subprocess.run(
        [
            str(DBT),
            "test",
            "--select",
            select,
            "--project-dir",
            str(TRANSFORM),
            "--profiles-dir",
            str(TRANSFORM),
            "--target-path",
            str(target),
            "--log-path",
            str(work / f"logs-{name}"),
        ],
        cwd=work,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(home),
            "DBT_DUCKDB_PATH": str(warehouse),
            "TZ": "UTC",
        },
        capture_output=True,
        text=True,
    )
    return result, target


def failed_tests(target):
    return sorted(uid.split(".")[2] for uid, status in statuses(target).items() if status == "fail")


# AC1: exactly 30 minutes is the same session, a millisecond more is a new one, a user's
# first play starts one, and a session runs on for as long as no gap is more than 30 minutes.


def test_the_crafted_gaps_are_the_ones_the_comments_say():
    first, second, third = (micros(play[1]) for play in CRAFTED_PLAYS[:3])
    assert {play[0] for play in CRAFTED_PLAYS[:3]} == {1}
    # Exactly 30 minutes, then 30 minutes and one millisecond.
    assert second - first == HALF_AN_HOUR
    assert third - second == HALF_AN_HOUR + 1_000
    # No other gap inside one user's plays is at the line: each is at most 25 minutes or at
    # least 100, so only these two say where the line is.
    by_user = defaultdict(list)
    for user_id, played_at, _, _ in CRAFTED_PLAYS[3:]:
        by_user[user_id].append(micros(played_at))
    by_user[1].append(third)
    gaps = []
    for moments in by_user.values():
        moments.sort()
        for before, after in itertools.pairwise(moments):
            minutes = (after - before) / 60_000_000
            assert minutes <= 25 or minutes >= 100, (before, after)
            gaps.append(minutes)
    # The 25-minute gaps are the three inside the long session, and no other is over 20.
    assert sorted(gap for gap in gaps if 20 < gap < 100) == [25, 25, 25]


def test_a_session_can_run_longer_than_30_minutes_when_no_gap_is(crafted):
    chain = [play for play in CRAFTED_PLAYS if play[3] == "1 long run"]
    moments = [micros(play[1]) for play in chain]
    assert {play[0] for play in chain} == {1}
    assert (moments[0], moments[-1]) == (micros(LONG_START), micros(LONG_END))
    # Each play is 25 minutes after the one before, and the last is 75 minutes after the
    # first: every play from the third on is more than 30 minutes after the session began.
    twenty_five_minutes = 25 * 60 * 1_000_000
    assert [after - before for before, after in itertools.pairwise(moments)] == [
        twenty_five_minutes
    ] * 3
    assert [moment - moments[0] > HALF_AN_HOUR for moment in moments] == [False, False, True, True]
    # The play before the chain is more than 30 minutes earlier, and so is the chain's last
    # play from the play after it: the session is these four plays and no others.
    user_1 = sorted(micros(play[1]) for play in CRAFTED_PLAYS if play[0] == 1)
    before = max(moment for moment in user_1 if moment < moments[0])
    after = min(moment for moment in user_1 if moment > moments[-1])
    assert moments[0] - before > HALF_AN_HOUR < after - moments[-1]

    found = [
        session_of(crafted[INT], user_id, played_at, track_id)
        for user_id, played_at, track_id, _ in chain
    ]

    # All four are in one session, which starts at the first of them.
    assert found == [(python_id(1, moments[0]), moments[0])] * 4
    row = session_row(crafted, "1 long run")
    assert (row["started_at"], row["ended_at"]) == (moments[0], moments[-1])
    assert row["tracks_played"] == 4
    assert row["ended_at"] - row["started_at"] == 3 * twenty_five_minutes > 2 * HALF_AN_HOUR
    # And fct_plays gives the four that session, and no other play has it.
    in_session = sorted(
        play[P_PLAYED_AT] for play in crafted[PLAYS] if play[P_SESSION] == row["session_id"]
    )
    assert in_session == moments


def test_a_play_exactly_30_minutes_after_the_one_before_is_in_the_same_session(crafted):
    first = session_of(crafted[INT], 1, FIRST_START, "track_a")
    second = session_of(crafted[INT], 1, "2027-01-01T00:30:00.000Z", "track_b")
    assert micros("2027-01-01T00:30:00.000Z") - micros(FIRST_START) == HALF_AN_HOUR
    assert second == first
    assert second[1] == micros(FIRST_START)


def test_a_play_30_minutes_and_a_millisecond_after_the_one_before_starts_a_new_session(crafted):
    before = session_of(crafted[INT], 1, "2027-01-01T00:30:00.000Z", "track_b")
    after = session_of(crafted[INT], 1, "2027-01-01T01:00:00.001Z", "track_c")
    gap = micros("2027-01-01T01:00:00.001Z") - micros("2027-01-01T00:30:00.000Z")
    assert gap == HALF_AN_HOUR + 1_000
    assert after[0] != before[0]
    # The new session starts at that play.
    assert after[1] == micros("2027-01-01T01:00:00.001Z")


@pytest.mark.parametrize(
    ("user_id", "played_at", "track_id"),
    [
        (1, FIRST_START, "track_a"),
        (2, "2027-01-01T00:10:00.000Z", "track_a"),
        (11, NINETIES_START, "track_a"),
    ],
)
def test_a_users_first_play_starts_a_session(crafted, user_id, played_at, track_id):
    earliest = min(micros(play[1]) for play in CRAFTED_PLAYS if play[0] == user_id)
    assert micros(played_at) == earliest
    session_id, started = session_of(crafted[INT], user_id, played_at, track_id)
    assert started == earliest
    assert session_id == python_id(user_id, earliest)


def test_every_crafted_play_is_in_the_session_its_label_says(crafted):
    found = labelled(crafted[INT])
    # The plays with one label share one ID, and no two labels share an ID.
    assert {label: len(ids) for label, ids in found.items()} == dict.fromkeys(found, 1)
    ids = [next(iter(ids)) for ids in found.values()]
    assert len(set(ids)) == len(ids) == CRAFTED_SESSION_COUNT
    # Each play carries the start of its own session: its label's earliest play.
    expected = expected_sessions()
    for user_id, played_at, track_id, label in CRAFTED_PLAYS:
        assert session_of(crafted[INT], user_id, played_at, track_id) == (
            expected[label]["session_id"],
            expected[label]["started_at"],
        ), (user_id, played_at, track_id)


def test_the_labels_written_by_hand_are_the_sessions_the_rule_gives_in_python():
    # The hand-written labels and the rule written again in Python agree, so neither is a typo.
    by_rule = sessions_in_python((play[0], micros(play[1]), play[2]) for play in CRAFTED_PLAYS)
    by_label = defaultdict(list)
    for user_id, played_at, track_id, label in CRAFTED_PLAYS:
        by_label[(user_id, label)].append((micros(played_at), track_id))
    assert sorted((user_id, sorted(plays)) for (user_id, _), plays in by_rule.items()) == sorted(
        (user_id, sorted(plays)) for (user_id, _), plays in by_label.items()
    )
    assert len(by_rule) == CRAFTED_SESSION_COUNT
    per_user = defaultdict(int)
    for user_id, _ in by_rule:
        per_user[user_id] += 1
    assert per_user == SESSIONS_PER_USER


def test_int_sessions_has_exactly_the_plays_of_stg_plays(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        keys = [(row[0], row[1], row[2]) for row in rows_of(warehouse, INT)]
        assert keys == sorted(
            (row[S_USER], row[S_PLAYED_AT], row[S_TRACK]) for row in staged_plays(warehouse)
        )
        assert len(keys) == len(set(keys)) > 10
    assert len(crafted[INT]) == len(CRAFTED_PLAYS)


def test_the_fake_weeks_sessions_are_the_ones_the_rule_gives_in_python(built):
    staged = staged_plays(built["warehouse"])
    by_rule = sessions_in_python((row[S_USER], row[S_PLAYED_AT], row[S_TRACK]) for row in staged)
    # The fake week has sessions of more than one play and more than a handful of them.
    assert len(by_rule) > 5
    assert max(len(plays) for plays in by_rule.values()) > 1

    expected = sorted(
        (user_id, played_at, track_id, python_id(user_id, start), start)
        for (user_id, start), plays in by_rule.items()
        for played_at, track_id in plays
    )

    assert rows_of(built["warehouse"], INT) == expected


# AC2: two tracks with the same played_at are in one session, the same on every build.


def test_two_tracks_at_one_played_at_that_start_a_session_are_in_one_session(crafted):
    tied = [play for play in CRAFTED_PLAYS if play[0] == 1 and play[1] == SHARED_START]
    assert sorted(play[2] for play in tied) == ["track_g", "track_h"]
    # The play before them is 100 minutes earlier, so the pair starts a session.
    assert micros(SHARED_START) - micros("2027-01-01T01:20:00.000Z") > HALF_AN_HOUR

    first = session_of(crafted[INT], 1, SHARED_START, "track_g")
    second = session_of(crafted[INT], 1, SHARED_START, "track_h")

    assert first == second == (python_id(1, micros(SHARED_START)), micros(SHARED_START))
    # One session of three plays, not one per tied track.
    row = session_row(crafted, "1 tied start")
    assert row["tracks_played"] == 3
    assert row["started_at"] == micros(SHARED_START)


def test_two_tracks_at_one_played_at_in_the_middle_of_a_session_stay_in_it(crafted):
    middle = "2027-01-01T01:10:00.000Z"
    start = micros("2027-01-01T01:00:00.001Z")
    tied = [play for play in CRAFTED_PLAYS if play[0] == 1 and play[1] == middle]
    assert sorted(play[2] for play in tied) == ["track_d", "track_e"]

    found = {
        track_id: session_of(crafted[INT], 1, middle, track_id)
        for track_id in ("track_d", "track_e")
    }

    assert found["track_d"] == found["track_e"] == (python_id(1, start), start)
    # The play after the pair is still in the session the pair is in.
    assert session_of(crafted[INT], 1, "2027-01-01T01:20:00.000Z", "track_c") == found["track_d"]
    # Four plays of three tracks: the session's first track is played again at its end.
    in_session = [play[2] for play in CRAFTED_PLAYS if play[3] == "1 after the gap"]
    assert (len(in_session), len(set(in_session))) == (4, 3)
    assert session_row(crafted, "1 after the gap")["tracks_played"] == 4


def test_the_three_models_have_the_same_rows_on_every_build(crafted):
    # Each build ran over the one before's tables, with the tied plays in them.
    for model in TYPES:
        first = crafted["builds"][ZONES[0]][model]
        assert first
        for zone in ZONES[1:]:
            assert crafted["builds"][zone][model] == first, (model, zone)


def model_sql(model):
    """One model's SQL without its comments, and its comments, as split_sql gives them."""
    folder = "intermediate" if model == INT else "marts"
    return split_sql((TRANSFORM / "models" / folder / f"{model}.sql").read_text())


def test_every_window_in_int_sessions_is_per_user_and_ordered_by_played_at_then_track_id():
    # Any one order of two tied plays gives the same sessions, so no crafted row can show a
    # window that leaves track_id out. It would still leave the order of a tie to chance,
    # so the SQL itself is read: each window names the user, then both columns, in order.
    code, _ = model_sql(INT)
    per_user = "partition by user_id order by played_at, track_id"
    up_to_this_play = "rows between unbounded preceding and current row"
    # Each window is read whole, so nothing follows track_id but the frame of the second: a
    # `track_id desc` or one more sort column starts with the right words and is still wrong.
    windows = [window.strip() for window in re.findall(r"over\(([^)]*)\)", code)]
    assert windows == [per_user, f"{per_user} {up_to_this_play}"]
    assert code.count("over") == code.count(" over(") == len(windows)
    # The first is the lag's and the second is the session start's.
    assert f"lag(played_at) over( {per_user} ) as previous_played_at" in code
    assert (
        "max(case when starts_session then played_at end) "
        f"over( {per_user} {up_to_this_play} ) as session_started_at"
    ) in code


# AC3: two users' plays never share a session.


def test_two_users_plays_never_share_a_session(crafted):
    users_of = defaultdict(set)
    for user_id, _, _, session_id, _ in crafted[INT]:
        users_of[session_id].add(user_id)
    assert len(users_of) == CRAFTED_SESSION_COUNT
    assert all(len(users) == 1 for users in users_of.values())
    per_user = defaultdict(int)
    for _session_id, user_id, *_ in crafted[SESSIONS]:
        per_user[user_id] += 1
    assert per_user == SESSIONS_PER_USER


def test_a_play_by_another_user_inside_30_minutes_does_not_join_the_session(crafted):
    theirs = "2027-01-01T00:10:00.000Z"
    # User 2's play is between two of user 1's plays that are in one session, and inside 30
    # minutes of both.
    assert micros(FIRST_START) < micros(theirs) < micros("2027-01-01T00:30:00.000Z")

    user_2 = session_of(crafted[INT], 2, theirs, "track_a")
    user_1 = session_of(crafted[INT], 1, FIRST_START, "track_a")

    # It starts a session of user 2's own, at its own time.
    assert user_2 == (python_id(2, micros(theirs)), micros(theirs))
    assert user_2[0] != user_1[0]
    # And user 1's session is not cut in two by it, or made longer.
    row = session_row(crafted, "1 first")
    assert (row["user_id"], row["tracks_played"]) == (1, 2)
    assert session_row(crafted, "2 own start")["tracks_played"] == 1


def test_two_users_who_start_at_the_same_instant_have_two_sessions_with_two_ids(crafted):
    start = micros(SHARED_START)
    at_that_instant = sorted(row for row in crafted[SESSIONS] if row[2] == start)

    assert sorted(row[1] for row in at_that_instant) == [1, 2]
    assert {row[0] for row in at_that_instant} == {python_id(1, start), python_id(2, start)}
    assert python_id(1, start) != python_id(2, start)
    # Each has its own plays: three for user 1, two for user 2.
    assert {row[1]: row[5] for row in at_that_instant} == {1: 3, 2: 2}
    # Each user also has a start the other lacks, so an ID made from the user alone, or from
    # the start alone, can't be told from the right one by this pair only.
    starts = defaultdict(set)
    for _session_id, user_id, started_at, *_ in crafted[SESSIONS]:
        starts[user_id].add(started_at)
    assert starts[1] - starts[2] and starts[2] - starts[1]
    assert starts[1] & starts[2] == {start}


def test_user_1_and_user_11_get_two_ids_where_their_numbers_run_together(crafted):
    first, nineties = micros(FIRST_START), micros(NINETIES_START)
    # The crafted pair: `1` then `1798...` is the same text as `11` then `798...`.
    assert str(first).startswith("17")
    assert f"1{first}" == f"11{nineties}"
    assert f"1|{first}" != f"11|{nineties}"

    user_1 = session_of(crafted[INT], 1, FIRST_START, "track_a")
    user_11 = session_of(crafted[INT], 11, NINETIES_START, "track_a")

    assert user_1 == (python_id(1, first), first)
    assert user_11 == (python_id(11, nineties), nineties)
    assert user_1[0] != user_11[0]
    # Without the separator the two would be one ID.
    without = {
        hashlib.md5(f"1{first}".encode()).hexdigest(),
        hashlib.md5(f"11{nineties}".encode()).hexdigest(),
    }
    assert len(without) == 1
    assert not without & {user_1[0], user_11[0]}


# AC4: session_id is the same under any session time zone, and the same before and after an
# earlier session is added. It changes only when the session's first play changes.


@pytest.mark.parametrize("zone", ZONES)
def test_session_id_is_the_md5_python_makes_of_the_user_a_bar_and_the_starts_microseconds(
    crafted, zone
):
    build = crafted["builds"][zone]
    assert sorted(row[0] for row in build[SESSIONS]) == sorted(
        s["session_id"] for s in expected_sessions().values()
    )
    for session_id, user_id, started_at, *_ in build[SESSIONS]:
        assert session_id == python_id(user_id, started_at)
        assert re.fullmatch(r"[0-9a-f]{32}", session_id)
    for user_id, _, _, session_id, started in build[INT]:
        assert session_id == python_id(user_id, started)
    assert {row[P_SESSION] for row in build[PLAYS]} == {row[0] for row in build[SESSIONS]}


def test_session_ids_are_the_same_built_under_utc_los_angeles_and_auckland(crafted):
    under_utc = sorted(row[0] for row in crafted["builds"]["UTC"][SESSIONS])
    assert len(under_utc) == CRAFTED_SESSION_COUNT
    for zone in ZONES:
        build = crafted["builds"][zone]
        assert sorted(row[0] for row in build[SESSIONS]) == under_utc, zone
        assert build[SESSIONS] == crafted["builds"]["UTC"][SESSIONS], zone
        assert build[PLAYS] == crafted["builds"]["UTC"][PLAYS], zone


@pytest.mark.parametrize("zone", ZONES)
def test_int_sessions_reads_the_same_under_any_session_time_zone(built, crafted, zone):
    # A view runs when it is read, so the zone that counts is the reader's.
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        assert rows_of(warehouse, INT, zone) == rows_of(warehouse, INT, "UTC")
    assert rows_of(crafted["warehouse"], INT, zone) == crafted[INT]


def test_a_hash_of_the_start_written_as_text_would_differ_between_the_zones(crafted):
    # What the IDs would be if the model hashed the timestamp as text: one set per zone, and
    # none of them the right one. So the builds above tell the two models apart.
    found = {
        zone: {
            row[0]
            for row in query(
                crafted["warehouse"],
                "select distinct md5(cast(user_id as varchar) || '|' "
                "|| cast(session_started_at as varchar)) from intermediate.int_sessions",
                zone,
            )
        }
        for zone in ZONES
    }
    right = {row[0] for row in crafted[SESSIONS]}
    for zone in ZONES:
        assert len(found[zone]) == CRAFTED_SESSION_COUNT
        assert not found[zone] & right, zone
    assert not found["UTC"] & found["America/Los_Angeles"]
    assert not found["UTC"] & found["Pacific/Auckland"]


def test_adding_an_earlier_session_leaves_every_later_session_id_unchanged(crafted, tmp_path):
    warehouse = tmp_path / "earlier.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    # Two hours before user 1's first play, so more than 30 minutes before every session
    # there is: a new session of its own, and the oldest one.
    earlier = "2026-12-31T22:00:00.000Z"
    assert micros(FIRST_START) - micros(earlier) > HALF_AN_HOUR
    item = {"track": track_body("track_c"), "played_at": earlier, "context": None}
    con = duckdb.connect(str(warehouse))
    add_plays(
        con, [(1, "crafted/dt=2026-12-31/230000_earlier.json", "2026-12-31T23:00:00Z", 0, item)]
    )
    con.close()

    result, target = run_dbt(tmp_path, warehouse, "earlier", time_zone="UTC")

    assert result.returncode == 0, result.stdout
    assert not_passed(target) == {}
    before = crafted[SESSIONS]
    after = rows_of(warehouse, SESSIONS)
    added = (
        python_id(1, micros(earlier)),
        1,
        micros(earlier),
        micros(earlier),
        nz_day(micros(earlier)),
        1,
        # Its skips: the API's play doesn't say.
        None,
    )
    # Every session that was there is still there, row for row, and one is new.
    assert len(before) == CRAFTED_SESSION_COUNT
    assert sorted(after) == sorted([*before, added])
    # It is now user 1's first session: a running number would have renumbered the rest.
    assert min(row[2] for row in after if row[1] == 1) == micros(earlier)
    # Every play that was there points at the session it pointed at.
    plays_after = rows_of(warehouse, PLAYS)
    assert [row for row in plays_after if row[1] != micros(earlier)] == crafted[PLAYS]
    int_after = rows_of(warehouse, INT)
    assert [row for row in int_after if row[1] != micros(earlier)] == crafted[INT]
    assert len(int_after) == len(plays_after) == len(CRAFTED_PLAYS) + 1


def test_a_new_play_that_moves_a_start_or_joins_two_sessions_changes_those_ids_only(
    crafted, tmp_path
):
    warehouse = tmp_path / "later.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    # One new play is 15 minutes before the long session's first play and 100 minutes after
    # the play before it, so it becomes that session's first play. The other is 15 minutes
    # after the last play of user 1's first session and 15 minutes and a millisecond before
    # the first play of the next, so it joins the two.
    moving, joining = "2027-01-01T04:45:00.000Z", "2027-01-01T00:45:00.000Z"
    assert micros(LONG_START) - micros(moving) <= HALF_AN_HOUR
    assert micros(moving) - micros("2027-01-01T03:05:00.000Z") > HALF_AN_HOUR
    assert micros(joining) - micros("2027-01-01T00:30:00.000Z") <= HALF_AN_HOUR
    assert micros("2027-01-01T01:00:00.001Z") - micros(joining) <= HALF_AN_HOUR
    con = duckdb.connect(str(warehouse))
    add_plays(
        con,
        [
            (
                1,
                "crafted/dt=2027-01-03/010000_later.json",
                "2027-01-03T01:00:00Z",
                position,
                {"track": track_body("track_h"), "played_at": played_at, "context": None},
            )
            for position, played_at in enumerate((moving, joining))
        ],
    )
    con.close()

    result, target = run_dbt(tmp_path, warehouse, "later", time_zone="UTC")

    assert result.returncode == 0, result.stdout
    assert not_passed(target) == {}
    was = {label: session["session_id"] for label, session in expected_sessions().items()}
    touched = {was["1 first"], was["1 after the gap"], was["1 long run"]}
    untouched = [row for row in crafted[SESSIONS] if row[0] not in touched]
    assert len(untouched) == CRAFTED_SESSION_COUNT - 3
    # The long session starts at the new play, with five plays. The first two sessions are
    # one, from the first play of the first to the last play of the second, with seven.
    moved = (
        python_id(1, micros(moving)),
        1,
        micros(moving),
        micros(LONG_END),
        date(2027, 1, 1),
        5,
        # Its skips, and the next one's: the API's plays don't say.
        None,
    )
    joined = (
        was["1 first"],
        1,
        micros(FIRST_START),
        micros("2027-01-01T01:20:00.000Z"),
        date(2027, 1, 1),
        7,
        None,
    )
    after = rows_of(warehouse, SESSIONS)
    # Every other session is there row for row, so no other ID changed.
    assert sorted(after) == sorted([*untouched, moved, joined])
    ids = {row[0] for row in after}
    # The moved session has a new ID, made from its new first play, and its old ID is gone.
    assert moved[0] != was["1 long run"]
    assert was["1 long run"] not in ids
    # The joined session keeps the earlier ID, and the later ID is gone.
    assert was["1 first"] in ids
    assert was["1 after the gap"] not in ids
    # And the plays point at the sessions that are there now.
    assert {row[P_SESSION] for row in rows_of(warehouse, PLAYS)} == ids


# AC5: fct_sessions has one row per session, with its first and last played_at, its count
# and its first play's day.


def test_fct_sessions_has_one_row_per_crafted_session_with_what_python_works_out(crafted):
    assert crafted[SESSIONS] == expected_session_rows()
    assert len(crafted[SESSIONS]) == CRAFTED_SESSION_COUNT
    assert len({row[0] for row in crafted[SESSIONS]}) == CRAFTED_SESSION_COUNT


def test_the_crafted_sessions_are_as_written_out_by_hand(crafted):
    # label: user, first played_at, last played_at, New Zealand day, plays.
    by_hand = {
        "1 first": (1, FIRST_START, "2027-01-01T00:30:00.000Z", date(2027, 1, 1), 2),
        "1 after the gap": (
            1,
            "2027-01-01T01:00:00.001Z",
            "2027-01-01T01:20:00.000Z",
            date(2027, 1, 1),
            4,
        ),
        "1 tied start": (1, SHARED_START, "2027-01-01T03:05:00.000Z", date(2027, 1, 1), 3),
        "1 long run": (1, LONG_START, LONG_END, date(2027, 1, 1), 4),
        "1 over midnight": (
            1,
            "2027-01-01T10:50:00.000Z",
            "2027-01-01T11:10:00.000Z",
            date(2027, 1, 1),
            2,
        ),
        "1 one play": (
            1,
            "2027-01-02T20:00:00.000Z",
            "2027-01-02T20:00:00.000Z",
            date(2027, 1, 3),
            1,
        ),
        "2 own start": (
            2,
            "2027-01-01T00:10:00.000Z",
            "2027-01-01T00:10:00.000Z",
            date(2027, 1, 1),
            1,
        ),
        "2 shared start": (2, SHARED_START, "2027-01-01T03:20:00.000Z", date(2027, 1, 1), 2),
        "11 nineties": (11, NINETIES_START, NINETIES_START, date(1995, 4, 25), 1),
    }
    assert len(by_hand) == CRAFTED_SESSION_COUNT
    for label, (user_id, started, ended, day, plays) in by_hand.items():
        assert session_row(crafted, label) == {
            "session_id": python_id(user_id, micros(started)),
            "user_id": user_id,
            "started_at": micros(started),
            "ended_at": micros(ended),
            "date_nz": day,
            "tracks_played": plays,
            # No crafted play is the export's, so no session knows of a skip.
            "skips": None,
        }, label


def test_a_session_that_crosses_new_zealand_midnight_has_its_first_plays_day(crafted):
    first, last = micros("2027-01-01T10:50:00.000Z"), micros("2027-01-01T11:10:00.000Z")
    # Ten to midnight and ten past, in New Zealand. Both are 1 January in UTC.
    assert (nz_day(first), nz_day(last)) == (date(2027, 1, 1), date(2027, 1, 2))
    assert utc_day(first) == utc_day(last) == date(2027, 1, 1)

    row = session_row(crafted, "1 over midnight")

    assert (row["started_at"], row["ended_at"]) == (first, last)
    assert row["date_nz"] == date(2027, 1, 1)
    # Its two plays are on two days, and the session takes the first play's.
    in_session = [play for play in crafted[PLAYS] if play[P_SESSION] == row["session_id"]]
    days = {play[P_PLAYED_AT]: play[P_DAY] for play in in_session}
    assert days == {first: date(2027, 1, 1), last: date(2027, 1, 2)}
    # Ten to midnight is in the last hour of its day, and ten past in the first of the next.
    assert {play[P_PLAYED_AT]: play[P_HOUR] for play in in_session} == {first: 23, last: 0}


@pytest.mark.parametrize("zone", ZONES)
def test_a_sessions_day_is_its_first_plays_new_zealand_day_under_any_zone(crafted, zone):
    start = micros("2027-01-02T20:00:00.000Z")
    # 9 am on 3 January in New Zealand, and still 2 January in UTC and in Los Angeles: a day
    # read off started_at in the session's zone would be a day early under two of the three.
    assert nz_day(start) == date(2027, 1, 3)
    assert utc_day(start) == date(2027, 1, 2)
    in_zone = query(
        crafted["warehouse"],
        "select cast(started_at as date) from marts.fct_sessions "
        f"where epoch_us(started_at) = {start}",
        zone,
    )
    assert in_zone == [(date(2027, 1, 3) if zone == "Pacific/Auckland" else date(2027, 1, 2),)]

    (row,) = [row for row in crafted["builds"][zone][SESSIONS] if row[2] == start]

    assert row[4] == date(2027, 1, 3)
    # Every session's day is the date_nz stg_plays gave its first play.
    day_of = {(play[0], play[1]): play[2] for play in staged_plays(crafted["warehouse"])}
    for _session_id, user_id, started_at, _ended_at, date_nz, _count, _skips in crafted[
        "builds"
    ][zone][SESSIONS]:
        assert date_nz == day_of[(user_id, started_at)] == nz_day(started_at)


def test_a_session_of_one_play_starts_and_ends_at_the_same_instant(crafted):
    for label in ("1 one play", "2 own start", "11 nineties"):
        row = session_row(crafted, label)
        assert row["tracks_played"] == 1, label
        assert row["started_at"] == row["ended_at"], label
    # And a session of more than one play ends after it starts.
    for row in crafted[SESSIONS]:
        assert (row[3] > row[2]) == (row[5] > 1), row


def test_the_fake_weeks_fct_sessions_is_what_python_works_out_from_its_plays(built):
    expected = session_rows_in_python(staged_plays(built["warehouse"]))
    assert len(expected) > 5

    assert rows_of(built["warehouse"], SESSIONS) == expected
    # The fake week shows the three kinds of session there are since the union: one that
    # counts fewer plays than it has, one with a skip, and one that knows of no skip
    # because only the API has its plays.
    held = dict(
        query(
            built["warehouse"],
            "select session_id, count(*) from marts.fct_plays group by session_id",
        )
    )
    assert [row for row in expected if row[5] < held[row[0]]]
    assert [row for row in expected if row[6]]
    assert [row for row in expected if row[6] is None]
    assert [row for row in expected if row[6] == 0]


def test_tracks_played_adds_up_to_the_counted_rows_of_fct_plays(built, crafted):
    # Until the union this was every row of fct_plays: every play was the API's, and the
    # API lists a play only when it counts. A session is still made of every row, and
    # tracks_played is now its counted rows (pick 3 of ADR 0032).
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        (summed,) = query(warehouse, "select sum(tracks_played) from marts.fct_sessions")[0]
        (plays,) = query(warehouse, "select count(*) from marts.fct_plays where is_counted")[0]
        (every,) = query(warehouse, "select count(*) from marts.fct_plays")[0]
        (staged,) = query(warehouse, "select count(*) from staging.stg_plays")[0]
        assert summed == plays > 10
        assert every == staged >= plays
        # And session by session: each count is the counted plays that point at the
        # session. A session whose plays all go uncounted is still a row, with 0.
        counted = query(
            warehouse,
            "select session_id, count(*) filter (where is_counted) from marts.fct_plays "
            "group by session_id order by all",
        )
        stated = query(
            warehouse, "select session_id, tracks_played from marts.fct_sessions order by all"
        )
        assert counted == stated
    # With no export every play counts, so the crafted sum is still every crafted play.
    assert sum(row[5] for row in crafted[SESSIONS]) == len(CRAFTED_PLAYS)
    # The fake week has plays that don't count, so its sum is short of its rows.
    (short,) = query(
        built["warehouse"], "select count(*) from marts.fct_plays where not is_counted"
    )[0]
    assert short > 0


def test_skips_is_the_sessions_skipped_plays_and_null_where_no_play_says(built, crafted):
    stated = dict(query(built["warehouse"], "select session_id, skips from marts.fct_sessions"))
    worked_out = dict(
        query(
            built["warehouse"],
            "select session_id, "
            "case when count(skipped) > 0 then count(*) filter (where skipped) end "
            "from marts.fct_plays group by session_id",
        )
    )
    assert stated == worked_out
    # A skipped play is a row of its session and adds to skips, never to tracks_played.
    (skipped,) = query(
        built["warehouse"], "select count(*) from marts.fct_plays where skipped and is_counted"
    )[0]
    assert skipped == 0
    assert sum(skips for skips in stated.values() if skips) == query(
        built["warehouse"], "select count(*) from marts.fct_plays where skipped"
    )[0][0]
    # A session of plays only the API has doesn't know: null, not 0.
    assert {row[6] for row in crafted[SESSIONS]} == {None}


def test_is_counted_is_true_for_an_api_play_and_30_seconds_unskipped_for_an_export_play(
    built, crafted
):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        fact = rows_of(warehouse, PLAYS)
        assert fact
        for row in fact:
            source, ms_played, skipped, is_stream, is_counted = row[P_SOURCE:]
            assert is_counted is counts(source, ms_played, skipped), row
            if source == "api":
                assert (ms_played, skipped, is_stream) == (None, None, None)
            else:
                assert is_stream is (ms_played >= 30_000)
    fake = rows_of(built["warehouse"], PLAYS)
    # The fake week has each kind: an API-only play, a counted export play, a skipped one
    # of 30 seconds or more, and a short one.
    assert [row for row in fake if row[P_SOURCE] == "api"]
    assert [row for row in fake if row[P_SOURCE] == "export" and row[P_IS_COUNTED]]
    assert [row for row in fake if row[P_SKIPPED] and row[P_IS_STREAM] and not row[P_IS_COUNTED]]
    assert [row for row in fake if row[P_IS_STREAM] is False and not row[P_IS_COUNTED]]


# AC6: fct_plays has exactly the rows of stg_plays, with its columns, and a dbt test fails
# if the rows differ.


def test_fct_plays_has_exactly_its_fifteen_columns(built):
    # Ten until the union. ms_played, skipped and is_stream were kept out until the export
    # brought them, and is_counted is worked out from them (ADR 0032): fourteen. hour_nz is
    # the fifteenth, straight after date_nz, for the dashboard's listening clock (phase 4).
    actual = [row[0] for row in query(built["warehouse"], "describe marts.fct_plays")]
    assert len(actual) == 15
    assert actual == [
        "user_id",
        "played_at",
        "date_nz",
        "hour_nz",
        "track_id",
        "album_id",
        "session_id",
        "context_type",
        "context_uri",
        "playlist_id",
        "source",
        "ms_played",
        "skipped",
        "is_stream",
        "is_counted",
    ]
    for left_out in ("play_id", "fetched_at", "source_file"):
        assert left_out not in actual


def test_fct_sessions_has_exactly_its_seven_columns(built):
    # Six until the union: `skips` came with the export's `skipped` (ADR 0032).
    actual = [row[0] for row in query(built["warehouse"], "describe marts.fct_sessions")]
    assert actual == [
        "session_id",
        "user_id",
        "started_at",
        "ended_at",
        "date_nz",
        "tracks_played",
        "skips",
    ]
    for left_out in ("est_minutes", "duration_ms", "minutes"):
        assert left_out not in actual


def test_fct_plays_has_exactly_the_rows_of_stg_plays(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        fact = rows_of(warehouse, PLAYS)
        # Without its session and its is_counted, a row is stg_plays's, column for column.
        without_session = sorted(
            (row[:P_SESSION] + row[P_SESSION + 1 : P_IS_COUNTED] for row in fact),
            # Nulls can't be sorted in Python: the key is enough, and it is there once.
            key=lambda row: (row[S_USER], row[S_PLAYED_AT], row[S_TRACK]),
        )
        # hour_nz is one of the columns compared: fct_plays carries the hour stg_plays
        # worked out, play for play.
        assert STAGED.split(", ")[S_HOUR] == SELECTS[PLAYS].split(", ")[P_HOUR] == "hour_nz"
        # But for one column of one kind of play: a play only the export has has no album
        # in stg_plays, and in fct_plays it has its track's (ADR 0033).
        album_of = dict(query(warehouse, "select track_id, album_id from marts.dim_track"))
        only_the_exports = set(
            query(
                warehouse,
                "select user_id, epoch_us(played_at), track_id from staging.stg_plays "
                "where source = 'export' and fetched_at is null",
            )
        )
        expected = [
            row[:S_ALBUM] + (album_of[row[S_TRACK]],) + row[S_ALBUM + 1 :]
            if (row[S_USER], row[S_PLAYED_AT], row[S_TRACK]) in only_the_exports
            else row
            for row in staged_plays(warehouse)
        ]
        assert without_session == sorted(
            expected, key=lambda row: (row[S_USER], row[S_PLAYED_AT], row[S_TRACK])
        )
        assert len(fact) > 10
        # One row for each play, and each has a session.
        keys = [(row[P_USER], row[P_PLAYED_AT], row[P_TRACK]) for row in fact]
        assert len(set(keys)) == len(keys)
        assert all(row[P_SESSION] for row in fact)
    assert len(crafted[PLAYS]) == len(CRAFTED_PLAYS)


def test_a_crafted_play_carries_its_own_album_context_and_playlist(crafted):
    by_key = {(row[P_USER], row[P_PLAYED_AT], row[P_TRACK]): row for row in crafted[PLAYS]}
    expected = expected_sessions()
    assert by_key[(1, micros(FIRST_START), "track_a")] == (
        1,
        micros(FIRST_START),
        date(2027, 1, 1),
        # Midnight UTC on 1 January is 1 pm in New Zealand.
        13,
        "track_a",
        "album_one",
        expected["1 first"]["session_id"],
        "playlist",
        "spotify:playlist:playlist_invented",
        "playlist_invented",
        "api",
        # Only the API has it: no listen time and no flags, and it counts.
        None,
        None,
        None,
        True,
    )
    assert by_key[(1, micros("2027-01-01T00:30:00.000Z"), "track_b")][P_ALBUM : P_SOURCE] == (
        "album_one",
        expected["1 first"]["session_id"],
        "album",
        "spotify:album:album_one",
        None,
    )
    # A play with no context, on the other album, in another user's session.
    assert by_key[(2, micros(SHARED_START), "track_g")] == (
        2,
        micros(SHARED_START),
        date(2027, 1, 1),
        # 3 am UTC is 4 pm in New Zealand.
        16,
        "track_g",
        "album_two",
        expected["2 shared start"]["session_id"],
        None,
        None,
        None,
        "api",
        None,
        None,
        None,
        True,
    )


def test_the_row_test_reads_both_models_and_passes_on_both_warehouses(built, crafted):
    node = manifest(built["target"])["nodes"][f"test.backtrack.{ROW_TEST}"]
    assert "test_metadata" not in node  # a singular test: a .sql file, not a generic test
    assert sorted(node["depends_on"]["nodes"]) == [model_id(PLAYS), model_id("stg_plays")]
    assert node["config"]["severity"].lower() == "error"
    assert not node["config"]["store_failures"]
    for target in (built["target"], *(b["target"] for b in crafted["builds"].values())):
        assert statuses(target)[f"test.backtrack.{ROW_TEST}"] == "pass"


def damaged_fact(crafted, folder, name, statement):
    """A copy of the built crafted warehouse with fct_plays changed by hand, and the row test."""
    warehouse = folder / f"{name}.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute(statement)
    con.close()
    result, target = run_dbt_test(folder, warehouse, name, ROW_TEST)
    return warehouse, result, target


def test_the_row_test_passes_when_run_alone_on_the_untouched_crafted_warehouse(crafted, tmp_path):
    # The same run as the two below, with nothing changed: so what fails them is the change.
    _, result, target = damaged_fact(crafted, tmp_path, "untouched", "select 1")

    assert result.returncode == 0, result.stdout
    assert statuses(target) == {f"test.backtrack.{ROW_TEST}": "pass"}


def test_the_row_test_fails_when_a_play_is_doubled_in_fct_plays(crafted, tmp_path):
    # What a join that matches one play to two session rows would do.
    warehouse, result, target = damaged_fact(
        crafted,
        tmp_path,
        "doubled",
        "insert into marts.fct_plays select * from marts.fct_plays "
        f"where user_id = 2 and epoch_us(played_at) = {micros(SHARED_START)}",
    )

    assert query(warehouse, "select count(*) from marts.fct_plays") == [(len(CRAFTED_PLAYS) + 1,)]
    assert query(warehouse, "select count(*) from staging.stg_plays") == [(len(CRAFTED_PLAYS),)]
    assert result.returncode != 0
    assert failed_tests(target) == [ROW_TEST]
    # dbt says how many plays differ, one, and prints no count of the plays there are.
    assert f"FAIL 1 {ROW_TEST}" in result.stdout
    assert "Got 1 result, configured to fail if != 0" in result.stdout


def test_the_row_test_fails_when_a_play_is_missing_from_fct_plays(crafted, tmp_path):
    warehouse, result, target = damaged_fact(
        crafted,
        tmp_path,
        "missing",
        "delete from marts.fct_plays "
        f"where user_id = 1 and epoch_us(played_at) = {micros(FIRST_START)}",
    )

    assert query(warehouse, "select count(*) from marts.fct_plays") == [(len(CRAFTED_PLAYS) - 1,)]
    assert result.returncode != 0
    assert failed_tests(target) == [ROW_TEST]
    assert f"FAIL 1 {ROW_TEST}" in result.stdout


def test_the_row_test_fails_when_one_play_is_doubled_and_another_is_missing(crafted, tmp_path):
    # The two row counts are equal again, so a test that compared only the totals would pass.
    warehouse, result, target = damaged_fact(
        crafted,
        tmp_path,
        "swapped",
        "create or replace table marts.fct_plays as "
        "select * from marts.fct_plays "
        f"where not (user_id = 1 and epoch_us(played_at) = {micros(FIRST_START)}) "
        "union all select * from marts.fct_plays "
        f"where user_id = 2 and epoch_us(played_at) = {micros(SHARED_START)}",
    )

    assert query(warehouse, "select count(*) from marts.fct_plays") == [(len(CRAFTED_PLAYS),)]
    assert result.returncode != 0
    assert failed_tests(target) == [ROW_TEST]
    assert f"FAIL 2 {ROW_TEST}" in result.stdout


def run_singular_test(name, refs, setup):
    """A singular test's own query on stand-in tables, with each ref() swapped for one.

    Returns the rows as dicts. No dbt run is needed, so every way to break the rule can be
    shown at once.
    """
    text = (TRANSFORM / "tests" / f"{name}.sql").read_text()
    assert text.count("{{") == len(refs)
    sql = text
    for model, stand_in in refs.items():
        sql = sql.replace(f"{{{{ ref('{model}') }}}}", stand_in)
    assert "{{" not in sql
    con = duckdb.connect()
    con.execute("set TimeZone = 'UTC'")
    for statement in setup:
        con.execute(statement)
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    rows = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
    con.close()
    return rows


def test_the_row_test_returns_a_doubled_a_missing_and_an_unknown_play_and_nothing_else():
    columns = "(user_id integer, played_at timestamptz, track_id varchar)"
    returned = run_singular_test(
        ROW_TEST,
        {"stg_plays": "staged_stand_in", PLAYS: "fact_stand_in"},
        [
            f"create table staged_stand_in {columns}",
            f"create table fact_stand_in {columns}",
            """
            insert into staged_stand_in values
                (1, '2027-01-01T00:00:00Z', 'track_ok'),
                (1, '2027-01-01T00:00:00Z', 'track_ok_same_instant'),
                (2, '2027-01-01T00:00:00Z', 'track_ok'),
                (1, '2027-01-01T00:05:00Z', 'track_doubled'),
                (1, '2027-01-01T00:10:00Z', 'track_missing')
            """,
            """
            insert into fact_stand_in values
                (1, '2027-01-01T00:00:00Z', 'track_ok'),
                (1, '2027-01-01T00:00:00Z', 'track_ok_same_instant'),
                (2, '2027-01-01T00:00:00Z', 'track_ok'),
                (1, '2027-01-01T00:05:00Z', 'track_doubled'),
                (1, '2027-01-01T00:05:00Z', 'track_doubled'),
                (3, '2027-01-01T00:10:00Z', 'track_missing')
            """,
        ],
    )

    found = sorted(
        (row["user_id"], row["track_id"], row["staged_rows"], row["fact_rows"]) for row in returned
    )
    assert found == [
        (1, "track_doubled", 1, 2),
        (1, "track_missing", 1, 0),
        # The same time and track under another user is another play: staging lacks it.
        (3, "track_missing", 0, 1),
    ]


# hour_nz (phase 4): fct_plays carries the New Zealand hour of the day stg_plays worked out.
# fct_plays is a table, so its rows are made by the build, in the build's time zone: the hour
# has to be right under each of the three.

# One play's hour, as it is read from fct_plays and from stg_plays.
HOUR_OF_A_PLAY = "user_id, epoch_us(played_at), track_id, hour_nz"


def hours_or_nothing(warehouse, relation):
    """Every play's hour in one relation, sorted, or None if the build left none to read."""
    try:
        return query(warehouse, f"select {HOUR_OF_A_PLAY} from {relation} order by all")
    except duckdb.Error:
        return None


@pytest.fixture(scope="module")
def hours(built, tmp_path_factory):
    """test_staging.py's crafted plays, built three times over: once under each zone in ZONES.

    Among them are the plays either side of New Zealand midnight, of the clocks going back
    and of the clocks going forward (NZ_HOURS), which the sessions' crafted plays lack.
    After each build, every play's hour is read from fct_plays and from stg_plays.
    """
    work = tmp_path_factory.mktemp("crafted-hours")
    warehouse = work / "crafted.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    replace_plays(warehouse, staging_crafted_rows())

    builds = {}
    for zone in ZONES:
        # Without the table of the build before, a build that fails to make fct_plays
        # leaves none, not the one made under another zone.
        con = duckdb.connect(str(warehouse))
        con.execute("drop table if exists marts.fct_plays")
        con.close()
        result, target = run_dbt(work, warehouse, zone.lower().replace("/", "-"), time_zone=zone)
        builds[zone] = {
            "result": result,
            "target": target,
            "fact": hours_or_nothing(warehouse, "marts.fct_plays"),
            "staged": hours_or_nothing(warehouse, "staging.stg_plays"),
        }
    return {"warehouse": warehouse, "builds": builds}


def test_the_plays_either_side_of_midnight_and_the_clock_changes_build_under_each_zone(hours):
    assert list(hours["builds"]) == ZONES == ["UTC", "America/Los_Angeles", "Pacific/Auckland"]
    for zone, build in hours["builds"].items():
        assert build["result"].returncode == 0, build["result"].stdout
        assert not_passed(build["target"]) == {}, zone
        assert statuses(build["target"])[model_id(PLAYS)] == "success", zone
        # The two tests on the fact's hour ran on these plays, and passed.
        on_the_hour = {
            uid.split(".")[2].partition("_fct_plays_hour_nz")[0]: status
            for uid, status in statuses(build["target"]).items()
            if "_fct_plays_hour_nz" in uid
        }
        assert on_the_hour == {"accepted_values": "pass", "not_null": "pass"}, zone


@pytest.mark.parametrize("zone", ZONES)
def test_fct_plays_carries_the_new_zealand_hour_stg_plays_gives_built_under_any_zone(hours, zone):
    build = hours["builds"][zone]
    # Play for play, the hour in the table is the hour the view gives.
    assert build["fact"]
    assert build["fact"] == build["staged"]
    # And it is the New Zealand hour, by Python's time zone data, for every play.
    for _user_id, played_at, track_id, hour in build["fact"]:
        assert hour == nz_hour(played_at), track_id
    # Midnight and both clock changes are among the fact's plays, each with the hour
    # written by hand in test_staging.py.
    assert len(NZ_HOURS) == 7
    by_track = {track_id: (played_at, hour) for _, played_at, track_id, hour in build["fact"]}
    for case, (played_at, hour) in NZ_HOURS.items():
        assert by_track[f"track_hour_{case}"] == (micros(played_at), hour), case
    assert [by_track[f"track_hour_{case}"][1] for case in NZ_HOURS] == [23, 0, 2, 2, 3, 1, 3]


def test_fct_plays_holds_the_same_hours_built_under_utc_los_angeles_and_auckland(hours):
    under_utc = hours["builds"]["UTC"]["fact"]
    assert len(under_utc) > len(NZ_HOURS)
    for zone in ZONES:
        assert hours["builds"][zone]["fact"] == under_utc, zone


def test_an_hour_worked_out_in_the_builds_own_zone_would_be_wrong_under_two_of_the_three(hours):
    # What fct_plays would hold if it worked the hour out itself with no zone named: the
    # hour in the session's zone. Right under Auckland, which is why one build there
    # proves nothing, and wrong for every one of the seven plays under the other two.
    right = {micros(played_at): hour for played_at, hour in NZ_HOURS.values()}
    found = {}
    for zone in ZONES:
        rows = query(
            hours["warehouse"],
            "select epoch_us(played_at), cast(extract(hour from played_at) as integer) "
            "from marts.fct_plays where track_id like 'track_hour_%'",
            zone,
        )
        found[zone] = dict(rows)
        assert len(rows) == len(found[zone]) == len(NZ_HOURS)
    assert found["Pacific/Auckland"] == right
    for zone in ("UTC", "America/Los_Angeles"):
        assert [moment for moment, hour in found[zone].items() if hour == right[moment]] == []


@pytest.mark.parametrize("zone", ZONES)
def test_every_session_plays_hour_is_its_new_zealand_hour_built_under_any_zone(crafted, zone):
    # The sessions' crafted plays too, under each of their three builds.
    plays = crafted["builds"][zone][PLAYS]
    assert len(plays) == len(CRAFTED_PLAYS)
    for play in plays:
        assert play[P_HOUR] == nz_hour(play[P_PLAYED_AT]), play
    staged = {
        (row[S_USER], row[S_PLAYED_AT], row[S_TRACK]): row[S_HOUR]
        for row in staged_plays(crafted["warehouse"])
    }
    assert {(play[P_USER], play[P_PLAYED_AT], play[P_TRACK]): play[P_HOUR] for play in plays} == (
        staged
    )
    # One play alone at 9 am on 3 January in New Zealand, which is 8 pm on the 2nd in UTC
    # and noon in Los Angeles.
    (alone,) = [play for play in plays if play[P_PLAYED_AT] == micros("2027-01-02T20:00:00.000Z")]
    assert (alone[P_DAY], alone[P_HOUR]) == (date(2027, 1, 3), 9)


# AC7: the tests on the three models, as the manifest shows them, and the album test.


def attached(target, model):
    """The generic tests written under one model in the .yml, as (kind, column or expression)."""
    return sorted(
        (node["test_metadata"]["name"], node["test_metadata"]["kwargs"]["column_name"])
        for node in manifest(target)["nodes"].values()
        if node["resource_type"] == "test" and node.get("attached_node") == model_id(model)
    )


def generic_tests(target, model, name):
    return [
        node
        for node in manifest(target)["nodes"].values()
        if node["resource_type"] == "test"
        and node.get("attached_node") == model_id(model)
        and node["test_metadata"]["name"] == name
        and node["test_metadata"].get("namespace") is None
    ]


def test_the_three_models_have_these_tests_and_no_others(built):
    assert {model: attached(built["target"], model) for model in TYPES} == {
        INT: [
            ("not_null", "played_at"),
            ("not_null", "session_id"),
            ("not_null", "session_started_at"),
            ("not_null", "track_id"),
            ("not_null", "user_id"),
            ("unique", KEY_EXPRESSION),
        ],
        SESSIONS: [
            ("not_null", "date_nz"),
            ("not_null", "ended_at"),
            ("not_null", "session_id"),
            ("not_null", "started_at"),
            ("not_null", "tracks_played"),
            ("not_null", "user_id"),
            ("relationships", "date_nz"),
            ("unique", "session_id"),
        ],
        # Six more than before the union (ADR 0032): the accepted values of `source` and
        # of the three flags, and not_null on `source` and on `is_counted`, the two columns
        # the models write for every play. ms_played, skipped and is_stream are null for a
        # play only the API has, so they have no not_null. Two more with hour_nz (phase 4):
        # every play has an hour, and it is one of the 24.
        PLAYS: [
            ("accepted_values", "hour_nz"),
            ("accepted_values", "is_counted"),
            ("accepted_values", "is_stream"),
            ("accepted_values", "skipped"),
            ("accepted_values", "source"),
            ("not_null", "date_nz"),
            ("not_null", "hour_nz"),
            ("not_null", "is_counted"),
            ("not_null", "played_at"),
            ("not_null", "session_id"),
            ("not_null", "source"),
            ("not_null", "track_id"),
            ("not_null", "user_id"),
            ("relationships", "album_id"),
            ("relationships", "date_nz"),
            ("relationships", "playlist_id"),
            ("relationships", "session_id"),
            ("relationships", "track_id"),
            ("unique", KEY_EXPRESSION),
        ],
    }
    accepted = {
        node["test_metadata"]["kwargs"]["column_name"]: (
            node["test_metadata"]["kwargs"]["values"],
            node["test_metadata"]["kwargs"].get("quote"),
        )
        for node in generic_tests(built["target"], PLAYS, "accepted_values")
    }
    # A flag is compared as the values true and false, not as the texts, and an hour as
    # one of the numbers 0 to 23.
    a_day = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23]
    assert a_day == list(range(24))
    assert accepted == {
        "source": (["api", "export"], None),
        "skipped": ([True, False], False),
        "is_stream": ([True, False], False),
        "is_counted": ([True, False], False),
        "hour_nz": (a_day, False),
    }
    assert all(type(value) is int for value in accepted["hour_nz"][0])
    # Every one of them is dbt's own, fails the build when it fails, and passed.
    found = statuses(built["target"])
    ours = [
        node
        for node in manifest(built["target"])["nodes"].values()
        if node.get("attached_node") in {model_id(model) for model in TYPES}
    ]
    # 25 until the union: fct_plays gained six. 31 until hour_nz: fct_plays gained two.
    assert len(ours) == 33
    for node in ours:
        assert node["test_metadata"].get("namespace") is None
        assert node["config"]["severity"].lower() == "error"
        assert not node["config"]["store_failures"]
        assert found[node["unique_id"]] == "pass", node["unique_id"]


def test_the_four_singular_tests_are_the_only_other_tests_that_read_the_facts(built):
    nodes = manifest(built["target"])["nodes"]
    singular = sorted(
        node["name"]
        for node in nodes.values()
        if node["resource_type"] == "test"
        and "test_metadata" not in node
        and {model_id(PLAYS), model_id(SESSIONS), model_id(INT)} & set(node["depends_on"]["nodes"])
    )
    # The third came with mart_monthly_top: its plays add up to the rows of fct_plays. The
    # fourth came with mart_track_first_play (phase 4): each row is its pair's first counted
    # play in fct_plays.
    assert singular == [ALBUM_TEST, ROW_TEST, TOTALS_TEST, FIRST_PLAY_TEST]


@pytest.mark.parametrize(
    ("model", "column", "to", "field"),
    [
        (PLAYS, "track_id", "dim_track", "track_id"),
        (PLAYS, "album_id", "dim_album", "album_id"),
        (PLAYS, "date_nz", "dim_date", "date_day"),
        (PLAYS, "session_id", "fct_sessions", "session_id"),
        (PLAYS, "playlist_id", "dim_playlist", "playlist_id"),
        (SESSIONS, "date_nz", "dim_date", "date_day"),
    ],
)
def test_a_relationships_test_stands_in_for_each_foreign_key(
    built, crafted, model, column, to, field
):
    (test,) = [
        node
        for node in generic_tests(built["target"], model, "relationships")
        if node["column_name"] == column
    ]
    assert test["test_metadata"]["kwargs"]["to"] == f"ref('{to}')"
    assert test["test_metadata"]["kwargs"]["field"] == field
    assert sorted(test["depends_on"]["nodes"]) == sorted({model_id(model), model_id(to)})
    for target in (built["target"], *(b["target"] for b in crafted["builds"].values())):
        assert statuses(target)[test["unique_id"]] == "pass"


def test_fct_plays_playlist_id_has_its_relationships_test_now_dim_playlist_is_built(built):
    # The foreign key test came with dim_playlist. test_marts_playlists.py shows it failing.
    nodes = manifest(built["target"])["nodes"]
    assert "model.backtrack.dim_playlist" in nodes
    on_playlist = [
        node
        for node in nodes.values()
        if node["resource_type"] == "test"
        and node.get("attached_node") == model_id(PLAYS)
        and (
            node.get("column_name") == "playlist_id"
            or "playlist" in str(node.get("test_metadata", {}).get("kwargs", {}))
        )
    ]
    # One test on the column, and it is the relationships test: no not_null, since most
    # plays weren't started from a playlist.
    (test,) = on_playlist
    assert test["test_metadata"]["name"] == "relationships"
    assert test["column_name"] == "playlist_id"
    assert test in generic_tests(built["target"], PLAYS, "relationships")


@pytest.mark.parametrize("model", [INT, PLAYS])
def test_a_three_column_key_has_the_unique_test_on_one_expression_with_epoch_us(
    built, crafted, model
):
    (unique,) = generic_tests(built["target"], model, "unique")
    expression = unique["test_metadata"]["kwargs"]["column_name"]
    assert expression == KEY_EXPRESSION
    # The same expression stg_plays's key is tested with.
    (staged,) = [
        node
        for node in manifest(built["target"])["nodes"].values()
        if node["resource_type"] == "test" and node["name"] == "stg_plays_key_is_unique"
    ]
    assert staged["test_metadata"]["kwargs"]["column_name"] == expression
    assert "epoch_us(played_at)" in expression
    assert unique["name"] == f"{model}_key_is_unique"
    # Attached to the model, not to one column.
    assert unique["column_name"] is None
    for target in (built["target"], *(b["target"] for b in crafted["builds"].values())):
        assert statuses(target)[unique["unique_id"]] == "pass"
    # It gives one value for each play of the crafted rows, tied instants included.
    values, rows = query(
        crafted["warehouse"],
        f"select count(distinct {expression}), count(*) from {relation(model)}",
    )[0]
    assert values == rows == len(CRAFTED_PLAYS)


def test_fct_sessions_session_id_has_unique_and_not_null(built, crafted):
    (unique,) = generic_tests(built["target"], SESSIONS, "unique")
    (not_null,) = [
        node
        for node in generic_tests(built["target"], SESSIONS, "not_null")
        if node["column_name"] == "session_id"
    ]
    for test in (unique, not_null):
        assert test["column_name"] == "session_id"
        assert test["test_metadata"]["kwargs"]["column_name"] == "session_id"
        for target in (built["target"], *(b["target"] for b in crafted["builds"].values())):
            assert statuses(target)[test["unique_id"]] == "pass"


def test_the_album_test_reads_fct_plays_and_dim_track_and_passes(built, crafted):
    node = manifest(built["target"])["nodes"][f"test.backtrack.{ALBUM_TEST}"]
    assert "test_metadata" not in node  # a singular test: a .sql file, not a generic test
    # It read stg_plays too from the union (ADR 0032) until the lookups were read (ADR
    # 0033): fetched_at there said which plays only the export has, and the test left
    # those out. It leaves no play out now, so it reads the two tables it compares.
    assert sorted(node["depends_on"]["nodes"]) == [
        model_id("dim_track"),
        model_id(PLAYS),
    ]
    assert node["config"]["severity"].lower() == "error"
    for target in (built["target"], *(b["target"] for b in crafted["builds"].values())):
        assert statuses(target)[f"test.backtrack.{ALBUM_TEST}"] == "pass"


def add_export_record(con, ts, track_id, ms_played=200_000):
    """Insert one music record into raw.plays_export, built the way the loader builds it."""
    record = {
        "ts": ts,
        "ms_played": ms_played,
        "master_metadata_track_name": f"Invented export name of {track_id}",
        "master_metadata_album_artist_name": "Invented export artist",
        "master_metadata_album_album_name": "Invented export album",
        "spotify_track_uri": f"spotify:track:{track_id}",
        "reason_start": "trackdone",
        "reason_end": "trackdone",
        "skipped": False,
    }
    text = json.dumps(record)
    con.execute(
        """
        insert into raw.plays_export
        select
            1 as user_id,
            cast('2027-02-01' as date) as delivery_date,
            0 as position,
            try_cast(cast(? as json) ->> 'ts' as timestamptz) as ts,
            cast(? as json) ->> 'spotify_track_uri' as track_uri,
            cast(? as json) as record,
            'crafted/delivered=2027-02-01/Streaming_History_Audio_2027.json' as source_file,
            now() as loaded_at
        """,
        [text, text, text],
    )


def test_a_track_whose_play_and_dim_track_row_disagree_on_album_fails_the_album_test(
    crafted, tmp_path
):
    warehouse = tmp_path / "moved.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    # One track, played twice. The older play, kept from an older file, says album_before.
    # The newer play, fetched later, says album_after, and dim_track keeps the newest copy.
    older = {
        "track": track_body("track_moved", "album_before"),
        "played_at": "2027-01-04T00:00:00.000Z",
        "context": None,
    }
    newer = {
        "track": track_body("track_moved", "album_after"),
        "played_at": "2027-01-05T00:00:00.000Z",
        "context": None,
    }
    # A second track, played twice too. The older play's copy of it has no album at all,
    # and the newer play's has one, so dim_track has an album for it.
    no_album_yet = {
        "track": {**track_body("track_gained", "album_gained"), "album": None},
        "played_at": "2027-01-04T00:10:00.000Z",
        "context": None,
    }
    with_album = {
        "track": track_body("track_gained", "album_gained"),
        "played_at": "2027-01-05T00:10:00.000Z",
        "context": None,
    }
    con = duckdb.connect(str(warehouse))
    add_plays(
        con,
        [
            (1, "crafted/dt=2027-01-04/010000_moved.json", "2027-01-04T01:00:00Z", 0, older),
            (1, "crafted/dt=2027-01-04/010000_moved.json", "2027-01-04T01:00:00Z", 1, no_album_yet),
            (1, "crafted/dt=2027-01-05/010000_moved.json", "2027-01-05T01:00:00Z", 0, newer),
            (1, "crafted/dt=2027-01-05/010000_moved.json", "2027-01-05T01:00:00Z", 1, with_album),
        ],
    )
    # The export has a record of the older play of track_moved, at the same second: that
    # play is one both sources have, an 'export' row that keeps the API's fetch time.
    add_export_record(con, "2027-01-04T00:00:00Z", "track_moved")
    con.close()

    result, target = run_dbt(tmp_path, warehouse, "moved", time_zone="UTC")

    assert result.returncode != 0
    # Only this test: every album is in dim_album, so every foreign key still holds.
    assert not_passed(target) == {f"test.backtrack.{ALBUM_TEST}": "fail"}
    # Two plays: one until the second track was added here. Each is a play the API has
    # whose own album is not its track's newest one.
    assert f"FAIL 2 {ALBUM_TEST}" in result.stdout
    assert query(
        warehouse,
        "select track_id, album_id from marts.dim_track "
        "where track_id in ('track_moved', 'track_gained') order by track_id",
    ) == [("track_gained", "album_gained"), ("track_moved", "album_after")]
    assert query(
        warehouse,
        "select album_id from marts.fct_plays where track_id = 'track_moved' order by played_at",
    ) == [("album_before",), ("album_after",)]

    # A play both sources have keeps the album its own row says, whatever its track's is
    # now (ADR 0033). Only a play with no API copy takes its track's album: an 'export'
    # row alone is not that. The older play of track_moved is an 'export' row with the
    # API's fetch time, and its album is still the one it was played on.
    staged = query(
        warehouse,
        "select source, fetched_at is not null, ms_played, album_id from staging.stg_plays "
        "where track_id = 'track_moved' order by played_at",
    )
    assert staged == [("export", True, 200_000, "album_before"), ("api", True, None, "album_after")]
    assert query(
        warehouse,
        "select source, album_id from marts.fct_plays "
        "where track_id = 'track_moved' order by played_at",
    ) == [("export", "album_before"), ("api", "album_after")]
    # A play the API has whose own copy has no album has none in fct_plays either, though
    # its track has one: the track's album fills in for no play the API has.
    assert query(
        warehouse,
        "select source, album_id from marts.fct_plays "
        "where track_id = 'track_gained' order by played_at",
    ) == [("api", None), ("api", "album_gained")]
    # And those two are the plays the album test returns, each with both albums.
    compiled = manifest(target)["nodes"][f"test.backtrack.{ALBUM_TEST}"]["compiled_code"]
    returned = query(
        warehouse,
        f"select track_id, album_id, dim_track_album_id from ({compiled}) order by track_id",
    )
    assert returned == [
        ("track_gained", None, "album_gained"),
        ("track_moved", "album_before", "album_after"),
    ]


def test_the_album_test_returns_each_play_whose_album_differs_and_nothing_else():
    returned = run_singular_test(
        ALBUM_TEST,
        {PLAYS: "fact_stand_in", "dim_track": "track_stand_in"},
        [
            # From the union (ADR 0032) until the lookups were read (ADR 0033) the test
            # read stg_plays too, for which plays only the export has, and left those out
            # when they had no album. It reads the fact and the track alone now, and
            # leaves no play out. Every row of the first insert is the API's: the
            # export's rows are the last ones. Users 1 and 2 are the API's alone, user
            # 4's plays are the export's alone, and users 5 and 6 have plays both sources
            # have.
            "create table fact_stand_in (user_id integer, played_at timestamptz, "
            "track_id varchar, album_id varchar, source varchar default 'api')",
            "create table track_stand_in (track_id varchar, album_id varchar)",
            """
            insert into track_stand_in values
                ('track_same', 'album_x'),
                ('track_other_album', 'album_x'),
                ('track_no_album_anywhere', null),
                ('track_album_only_on_track', 'album_x'),
                ('track_album_only_on_play', null),
                ('track_export_only', null)
            """,
            """
            insert into fact_stand_in (user_id, played_at, track_id, album_id) values
                (1, '2027-01-01T00:00:00Z', 'track_same', 'album_x'),
                (1, '2027-01-01T00:05:00Z', 'track_same', 'album_x'),
                (1, '2027-01-01T00:10:00Z', 'track_other_album', 'album_y'),
                (2, '2027-01-01T00:10:00Z', 'track_other_album', 'album_x'),
                (1, '2027-01-01T00:15:00Z', 'track_no_album_anywhere', null),
                (1, '2027-01-01T00:20:00Z', 'track_album_only_on_track', null),
                (1, '2027-01-01T00:25:00Z', 'track_album_only_on_play', 'album_x')
            """,
            # A play only the export has, with no album, on a track that has one: it was
            # left out, and is returned now. On a track with no album it passes, as any
            # play does. One with another album than its track's is returned as before.
            """
            insert into fact_stand_in values
                (4, '2027-01-01T00:30:00Z', 'track_same', null, 'export'),
                (4, '2027-01-01T00:35:00Z', 'track_export_only', null, 'export'),
                (4, '2027-01-01T00:45:00Z', 'track_other_album', 'album_y', 'export')
            """,
            # A play both sources have is an 'export' row with the API's fetch time and the
            # API's album, and is held to the rule like any other. One that lost its album,
            # on a track that has one, is returned: `source` being 'export' excuses nothing.
            """
            insert into fact_stand_in values
                (5, '2027-01-01T00:40:00Z', 'track_same', 'album_x', 'export'),
                (5, '2027-01-01T00:45:00Z', 'track_other_album', 'album_y', 'export'),
                (5, '2027-01-01T00:50:00Z', 'track_same', null, 'export'),
                (5, '2027-01-01T00:55:00Z', 'track_no_album_anywhere', null, 'export')
            """,
            # User 6's play both sources have is at the time, and of the track, of user
            # 4's play only the export has. Neither is excused.
            """
            insert into fact_stand_in values
                (6, '2027-01-01T00:30:00Z', 'track_same', null, 'export')
            """,
        ],
    )

    found = sorted(
        (row["user_id"], row["track_id"], row["album_id"], row["dim_track_album_id"])
        for row in returned
    )
    assert found == [
        (1, "track_album_only_on_play", "album_x", None),
        (1, "track_album_only_on_track", None, "album_x"),
        (1, "track_other_album", "album_y", "album_x"),
        (4, "track_other_album", "album_y", "album_x"),
        (4, "track_same", None, "album_x"),
        (5, "track_other_album", "album_y", "album_x"),
        (5, "track_same", None, "album_x"),
        (6, "track_same", None, "album_x"),
    ]


def test_a_fake_play_only_the_export_has_carries_its_tracks_album_and_passes_the_album_test(
    built,
):
    # The plays only the export has, each with what its own row says in stg_plays and in
    # fct_plays, what dim_track says of its track, and where the track's row came from.
    plays = query(
        built["warehouse"],
        "select staged.album_id, fact.album_id, tracks.album_id, catalogue.source "
        "from staging.stg_plays as staged "
        "join marts.fct_plays as fact on staged.user_id = fact.user_id "
        "and staged.played_at = fact.played_at and staged.track_id = fact.track_id "
        "join marts.dim_track as tracks on staged.track_id = tracks.track_id "
        "join staging.stg_tracks as catalogue on staged.track_id = catalogue.track_id "
        "where staged.source = 'export' and staged.fetched_at is null",
    )
    # The export gives no album ID, and the fact has the track's album, whatever it is.
    assert all(staged is None for staged, _fact, _track, _source in plays)
    assert all(fact == track for _staged, fact, track, _source in plays)
    # The fake export plays the fake API's tracks at times the API never returned: those
    # plays have the API's album. A track a fake lookup answered gives its plays the
    # answer's album. A track with no answer, or a not-found one, gives none.
    by_source = {}
    for _staged, fact, _track, source in plays:
        by_source.setdefault(source, set()).add(fact is not None)
    assert by_source == {"api": {True}, "lookup": {True}, "export": {False}}
    assert statuses(built["target"])[f"test.backtrack.{ALBUM_TEST}"] == "pass"
    # A play both sources have carries the album the API gave it.
    matched = query(
        built["warehouse"],
        "select fact.album_id, staged.album_id from marts.fct_plays as fact "
        "join staging.stg_plays as staged on staged.user_id = fact.user_id "
        "and staged.played_at = fact.played_at and staged.track_id = fact.track_id "
        "where staged.source = 'export' and staged.fetched_at is not null",
    )
    assert len(matched) > 100
    assert all(fact == staged and fact is not None for fact, staged in matched)


# AC8: int_sessions is a view in `intermediate`, and the two facts are tables in `marts`.


def test_int_sessions_is_a_view_in_the_intermediate_schema(built):
    assert built["result"].returncode == 0, built["result"].stdout
    found = query(
        built["warehouse"],
        "select table_schema, table_name, table_type from information_schema.tables "
        "where table_name = 'int_sessions'",
    )
    assert found == [("intermediate", "int_sessions", "VIEW")]
    node = manifest(built["target"])["nodes"][model_id(INT)]
    assert node["config"]["materialized"] == "view"
    assert node["schema"] == "intermediate"
    assert node["config"]["schema"] == "intermediate"
    assert node["original_file_path"] == "models/intermediate/int_sessions.sql"
    assert statuses(built["target"])[model_id(INT)] == "success"


def test_no_main_intermediate_schema_is_made(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        schemas = {row[0] for row in query(warehouse, "select schema_name from duckdb_schemas()")}
        assert "intermediate" in schemas
        assert "main_intermediate" not in schemas
        assert not [name for name in schemas if name.startswith("main_")]
        # int_sessions is the only thing in the schema.
        assert query(
            warehouse,
            "select table_name, table_type from information_schema.tables "
            "where table_schema = 'intermediate'",
        ) == [("int_sessions", "VIEW")]


@pytest.mark.parametrize("model", [SESSIONS, PLAYS])
def test_each_fact_is_a_table_in_the_marts_schema(built, model):
    found = query(
        built["warehouse"],
        "select table_schema, table_name, table_type from information_schema.tables "
        f"where table_name = '{model}'",
    )
    assert found == [("marts", model, "BASE TABLE")]
    node = manifest(built["target"])["nodes"][model_id(model)]
    assert node["config"]["materialized"] == "table"
    assert node["schema"] == "marts"
    assert statuses(built["target"])[model_id(model)] == "success"


@pytest.mark.parametrize("model", list(TYPES))
def test_each_model_has_exactly_its_columns_with_these_types(built, crafted, model):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        described = query(warehouse, f"describe {relation(model)}")
        assert {row[0]: row[1] for row in described} == TYPES[model]
        assert [row[0] for row in described] == list(TYPES[model])
    # All three are about my listening, so each carries user_id (ADR 0025).
    assert "user_id" in TYPES[model]


@pytest.mark.parametrize("model", list(TYPES))
def test_each_model_reads_other_models_with_ref_and_never_a_raw_table(built, model):
    node = manifest(built["target"])["nodes"][model_id(model)]
    assert sorted(node["depends_on"]["nodes"]) == [model_id(name) for name in READS[model]]
    assert node["sources"] == []


# AC9: every model and column is described, each description states the grain, and a clean
# build prints no warning.


def description_of(built, model):
    return " ".join(manifest(built["target"])["nodes"][model_id(model)]["description"].split())


@pytest.mark.parametrize("model", list(TYPES))
def test_each_model_and_every_column_has_a_description(built, model):
    node = manifest(built["target"])["nodes"][model_id(model)]
    assert node["description"].strip()
    # Every column the model has is documented, in the model's own order, and no other.
    assert list(node["columns"]) == list(TYPES[model])
    for name, column in node["columns"].items():
        assert column["description"].strip(), name
    folder = "intermediate/_intermediate.yml" if model == INT else "marts/_marts.yml"
    assert node["patch_path"] == f"backtrack://models/{folder}"


@pytest.mark.parametrize("model", list(TYPES))
def test_each_models_description_states_its_grain(built, model):
    said = description_of(built, model)
    assert said.startswith(GRAINS[model]), said


def test_the_descriptions_say_the_session_rule_and_what_the_id_is_made_of(built):
    said = description_of(built, INT)
    for part in (
        "`user_id`, `played_at` and `track_id`",
        "more than 30 minutes",
        "exactly 30 minutes is the same session",
        "`played_at` and then `track_id`",
        "two users never share one",
    ):
        assert part in said, part
    columns = manifest(built["target"])["nodes"][model_id(SESSIONS)]["columns"]
    session_id = " ".join(columns["session_id"]["description"].split())
    for part in ("md5", "`user_id`", "`|`", "`epoch_us`", "time zone"):
        assert part in session_id, part
    date_nz = " ".join(columns["date_nz"]["description"].split())
    assert "first play" in date_nz and "midnight" in date_nz
    # The long-track limit, in a sentence, where the table is described.
    assert "One track longer than 30 minutes splits a session in two." in description_of(
        built, SESSIONS
    )
    assert "exactly the plays of `stg_plays`" in description_of(built, PLAYS)


def test_the_yml_files_say_what_they_hold():
    marts = (TRANSFORM / "models" / "marts" / "_marts.yml").read_text()
    header = marts.partition("version: 2")[0]
    for name in (SESSIONS, PLAYS, ROW_TEST, ALBUM_TEST):
        assert name in header, name
    assert "So far these are six" not in header
    intermediate = (TRANSFORM / "models" / "intermediate" / "_intermediate.yml").read_text()
    assert "An intermediate model sits between staging and the marts." in intermediate
    assert sorted(path.name for path in (TRANSFORM / "models" / "intermediate").iterdir()) == [
        "_intermediate.yml",
        "int_sessions.sql",
    ]


def test_the_crafted_build_passes_every_test_under_each_time_zone(crafted):
    for zone, build in crafted["builds"].items():
        assert build["result"].returncode == 0, build["result"].stdout
        assert not_passed(build["target"]) == {}, zone
        for model in TYPES:
            assert statuses(build["target"])[model_id(model)] == "success", (zone, model)
        assert "WARN=0" in build["result"].stdout, zone
        assert "WARNING" not in build["result"].stdout, zone


def test_the_clean_build_of_the_three_models_prints_no_warning(built):
    assert built["result"].returncode == 0, built["result"].stdout
    for model in TYPES:
        assert statuses(built["target"])[model_id(model)] == "success", model
    assert "WARN=0" in built["result"].stdout
    assert "WARNING" not in built["result"].stdout


# AC10: nothing reads the clock or the session's time zone, building again gives the same
# rows, and `make all` twice in a row passes.


@pytest.mark.parametrize("model", list(TYPES))
def test_no_model_reads_the_clock_or_the_sessions_time_zone(model):
    code, _ = model_sql(model)
    for clock in CLOCKS:
        assert clock not in code, clock
    # None of the three turns an instant into a day or into text: date_nz comes from
    # stg_plays as it is, so there is no zone to name and no cast that would use one.
    for conversion in ("time zone", "timezone", "strftime", "::"):
        assert conversion not in code, conversion
    assert not re.search(r"\bas (date|timestamp|time)\b", code)
    # An instant is only ever turned into text as its whole number of microseconds.
    for as_text in ("played_at as varchar", "started_at as varchar", "ended_at as varchar"):
        assert as_text not in code, as_text
    # And none calls a function in PARTS_OF_A_TIME: each of them reads the session's time
    # zone when no zone is named. hour_nz comes from stg_plays as it is.
    assert parts_of_a_time(code) == []


def test_the_check_for_a_part_of_a_time_finds_each_way_of_working_an_hour_out():
    # What fct_plays would read like if it worked the hour out itself, each way DuckDB has.
    for worked_out in (
        "extract(hour from played_at) as hour_nz",
        "extract (hour from plays.played_at + interval 13 hours) as hour_nz",
        "hour(played_at) as hour_nz",
        "hour (plays.played_at) as hour_nz",
        "date_part('hour', played_at) as hour_nz",
        "datepart('hour', played_at) as hour_nz",
        "date_trunc('hour', played_at)",
        "datetrunc('hour', played_at)",
        "date_diff('hour', date_nz, played_at) as hour_nz",
        "datediff('hour', date_nz, played_at) as hour_nz",
        "date_sub('hour', date_nz, played_at) as hour_nz",
        "datesub('hour', date_nz, played_at) as hour_nz",
        "strftime(played_at, '%H') as hour_nz",
        "played_at::time",
        "cast(timezone('Pacific/Auckland', played_at) as time)",
        "played_at at time zone 'Pacific/Auckland'",
        "epoch(played_at) / 3600 % 24",
        "epoch_ms(played_at) / 3600000 % 24",
        "time_bucket(interval 1 hour, played_at)",
    ):
        code, _ = split_sql(f"select\n    {worked_out}\nfrom plays")
        found = parts_of_a_time(code) + [
            conversion
            for conversion in ("time zone", "timezone", "strftime", "::")
            if conversion in code
        ]
        assert found, worked_out
    # Carrying the column is none of them, and nor are the two functions the models do use
    # whose names end the same way.
    code, _ = split_sql(
        "select\n"
        "    plays.date_nz,\n"
        "    plays.hour_nz,\n"
        "    epoch_us (played_at) as played_us,\n"
        "    regexp_extract(track_uri, ':(.+)$', 1) as track_id\n"
        "from plays"
    )
    assert parts_of_a_time(code) == []


def test_fct_plays_carries_hour_nz_from_stg_plays_and_works_out_no_hour_itself():
    code, _ = model_sql(PLAYS)
    # Named twice: read from stg_plays in the first CTE, and carried in the final select
    # straight after the day. Never the name given to something worked out here.
    assert code.count("hour_nz") == 2
    assert "played_at, date_nz, hour_nz, track_id," in code
    assert "plays.played_at, plays.date_nz, plays.hour_nz, plays.track_id," in code
    assert "as hour_nz" not in code
    assert "as date_nz" not in code
    # Only stg_plays names the zone, once for the day and once for the hour.
    staging, _ = split_sql((TRANSFORM / "models" / "staging" / "stg_plays.sql").read_text())
    at_auckland = "played_at at time zone 'pacific/auckland'"
    assert (
        f"cast({at_auckland} as date) as date_nz, "
        f"cast(extract(hour from {at_auckland}) as integer) as hour_nz, track_id,"
    ) in staging
    assert staging.count("as hour_nz") == 1
    assert staging.count("time zone") == staging.count(at_auckland) == 2
    # The one extract() is the hour's, with the zone named inside it.
    assert parts_of_a_time(staging) == ["extract"]


def test_int_sessions_hashes_the_starts_microseconds_and_never_its_text():
    code, comments = model_sql(INT)
    assert (
        "md5( cast(user_id as varchar) || '|' || cast(epoch_us(session_started_at) as varchar) )"
        in code
    )
    assert code.count("md5(") == 1
    assert "> interval 30 minute" in code
    assert ">= interval" not in code
    # The comments say what the owner is new to.
    for said in ("intermediate model", "gaps and islands", "epoch_us", "ADR 0026"):
        assert said in comments, said


def test_fct_sessions_takes_its_day_from_the_first_play_and_adds_no_duration():
    code, _ = model_sql(SESSIONS)
    assert "arg_min(date_nz, played_at) as date_nz" in code
    assert "min(played_at) as started_at" in code
    assert "max(played_at) as ended_at" in code
    # `skips` was left out until the export brought `skipped` (ADR 0032). It and the count
    # are each one filtered count over the session's rows. A listen time is still not
    # added up here: minutes are not this PR's.
    # (split_sql writes a bracket straight after the word before it.)
    assert "cast(count(*) filter(where is_counted) as integer) as tracks_played" in code
    assert "cast(count(*) filter(where skipped) as integer)" in code
    assert code.count(" as skips") == 1
    for left_out in ("minutes", "duration", "ms_played"):
        assert left_out not in code, left_out


def test_the_build_leaves_the_raw_tables_rows_unchanged(crafted):
    assert set(crafted["raw_before"]) == RAW_TABLES
    assert raw_snapshot(crafted["warehouse"]) == crafted["raw_before"]


def test_make_all_twice_passes_and_gives_the_same_rows(tmp_path):
    project_copy(tmp_path)
    for target in ("fake", "all"):
        result = run_make(tmp_path, target)
        assert result.returncode == 0, result.stdout + result.stderr
    warehouse = tmp_path / "data" / "fake" / "listening.duckdb"
    first = {model: rows_of(warehouse, model) for model in TYPES}
    for model in TYPES:
        assert len(first[model]) > 5, model
        assert statuses(tmp_path / "transform" / "target")[model_id(model)] == "success"
    assert not_passed(tmp_path / "transform" / "target") == {}

    # The same again: the load replaces the raw tables while the facts exist, and the same
    # raw rows give the same rows, IDs included.
    result = run_make(tmp_path, "all")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not_passed(tmp_path / "transform" / "target") == {}
    assert "WARN=0 ERROR=0 SKIP=0" in result.stdout
    assert {model: rows_of(warehouse, model) for model in TYPES} == first
    # Nine views and fifteen tables, each where it belongs, in the one fake warehouse. Ten
    # tables until phase 4 added mart_track_first_play, and seven views and eleven tables
    # until it added the sync's runs and the playlist answers (ADR 0037).
    made = query(
        warehouse,
        "select table_schema, table_type, count(*) from information_schema.tables "
        "where table_schema <> 'raw' group by all order by all",
    )
    assert made == [
        ("intermediate", "VIEW", 1),
        ("marts", "BASE TABLE", 15),
        ("staging", "VIEW", 8),
    ]
    assert duckdb_files_under(tmp_path) == {warehouse}
