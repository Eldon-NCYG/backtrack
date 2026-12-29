"""The sync's runs and the possible gaps, as dbt models (ADR 0037).

Five models, all read here:

- `stg_sync_runs`, a view: one row per saved response, with its New Zealand day, the New
  Zealand day of the load (`loaded_date_nz`), and its fetch and load times as New Zealand
  text.
- `stg_response_plays`, a view: one row per play per saved response, every copy.
- `fct_sync_runs`, a table: the runs, as the dashboard reads them.
- `fct_possible_gaps`, a table: one row per possible gap. Its rule is the loader's own
  (`possible_gaps` in ingestion/api/load_api.py), written again in SQL, and the two must
  give the same gaps.
- `mart_sync_days`, a table: one row per user and New Zealand day, with how many runs the
  day had and whether that is short of the 36 the schedule gives (ADR 0018). Its days end
  on the newest `loaded_date_nz`, the day of the load, and not where `dim_date` ends. That
  last day has no verdict.

Two warehouses are read, both in temp folders and neither with a real play in it:

- the fake data (`built`, from conftest.py);
- a crafted one (`crafted`). Its responses are written as files, as the sync writes them,
  and loaded by the real loader, so the loader's own gap lines are there to compare
  with. A second user's rows and one export record are then added to the raw tables by
  hand, and the models are built three times, once under each session time zone.

What each table should hold is worked out here in Python, or written out by hand, and
never with a model's own SQL.
"""

import json
import re
import shutil
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import duckdb
import pytest
from dbt_runs import ROOT, TRANSFORM, manifest, not_passed, raw_snapshot, run_dbt, statuses

# The check that a model never asks the time or the zone is test_marts_dim_date.py's.
from test_marts_dim_date import CLOCKS, split_sql

# One `dbt test` on a table changed by hand is test_marts_sessions.py's.
from test_marts_sessions import run_dbt_test
from test_staging import play
from test_staging_union import export_record

from ingestion.api import fake_api, load_api
from ingestion.api.sync_recently_played import PAGE_SIZE
from ingestion.raw_zone import raw_path
from ingestion.zones import FAKE_RAW_ROOT

NZ = ZoneInfo("Pacific/Auckland")
ZONES = ["UTC", "Pacific/Auckland", "America/Los_Angeles"]
MODELS = ["stg_sync_runs", "stg_response_plays", "fct_sync_runs", "fct_possible_gaps"]
MODELS.append("mart_sync_days")
# The first whole day under ADR 0018's schedule, and the runs it gives a day.
EXPECTED_FROM = date(2026, 12, 16)
EXPECTED_RUNS = 36


def nz(day: str, clock: str, fold: int = 0) -> datetime:
    """The instant a New Zealand clock shows this day and time. `fold=1` is the second
    time round, in the hour that happens twice when the clocks go back."""
    shown = datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=NZ, fold=fold)
    return shown.astimezone(UTC)


def scheduled(day: str) -> list[datetime]:
    """The 36 runs ADR 0018's schedule gives one New Zealand day: minutes 17 and 47 of
    midnight and 1 am, then of 8 am to 11 pm."""
    return [
        nz(day, f"{hour:02d}:{minute}:00") for hour in (0, 1, *range(8, 24)) for minute in (17, 47)
    ]


def nz_text(moment: datetime) -> str:
    """An instant as the models write it out: New Zealand time, such as
    `5 December 2026, 08:17`."""
    shown = moment.astimezone(NZ)
    return f"{shown.day} {shown:%B %Y, %H:%M}"


def new_plays(label: str, count: int, before: datetime) -> list[dict]:
    """`count` plays of tracks no other response has, the last one three minutes before
    the fetch, newest first as the API gives them."""
    return [
        play(
            f"{before - timedelta(minutes=3 * (place + 1)):%Y-%m-%dT%H:%M:%S}.000Z",
            f"track_{label}_{place:02d}",
        )
        for place in range(count)
    ]


# The crafted syncs, by name. Each is a fetch time and the plays the response held.
FIRST = nz("2026-12-14", "20:17:00")
ORDINARY = nz("2026-12-14", "20:47:00")
EMPTY = nz("2026-12-14", "23:47:00")
GAP = nz("2026-12-15", "00:17:00")
FORTY_NINE = nz("2026-12-15", "08:17:00")
ONE_SEEN = nz("2026-12-15", "08:47:00")
NO_TIME = nz("2026-12-15", "09:17:00")
NO_TRACK = nz("2026-12-15", "09:47:00")
SEEN_UNREADABLE = nz("2026-12-20", "10:17:00")
LATE_GAP = nz("2026-12-20", "10:47:00")
LAST = nz("2027-09-27", "08:17:00")

FIRST_PLAYS = new_plays("first", 50, FIRST)
FORTY_NINE_PLAYS = new_plays("fortynine", 49, FORTY_NINE)
# A play whose time can't be read: the loader keeps its row with no played_at.
UNREADABLE = play("not a time", "track_unreadable")

SYNCS = {
    # The first sync of all: 50 plays, all new. Not a gap: there is no fetch before it.
    FIRST: FIRST_PLAYS,
    # An ordinary one: ten new plays and forty the first response held.
    ORDINARY: new_plays("ordinary", 10, ORDINARY) + FIRST_PLAYS[:40],
    # An empty response. Not a gap, but it is the fetch before the next one.
    EMPTY: [],
    # 50 plays, all new: a gap, since the empty response a half hour earlier.
    GAP: new_plays("gap", 50, GAP),
    # 49 plays, all new: one short of a full page, so nothing can have been pushed out.
    FORTY_NINE: FORTY_NINE_PLAYS,
    # 50 plays, one of them seen before: the response reaches back to the one before.
    ONE_SEEN: [*new_plays("oneseen", 49, ONE_SEEN), FORTY_NINE_PLAYS[0]],
    # 50 plays, all new, one with no readable time: a gap all the same.
    NO_TIME: [*new_plays("notime", 49, NO_TIME), UNREADABLE],
    # 50 plays, all new, one with no track: a gap too.
    NO_TRACK: [
        *new_plays("notrack", 49, NO_TRACK),
        play(f"{NO_TRACK - timedelta(minutes=1):%Y-%m-%dT%H:%M:%S}.000Z", None),
    ],
    # 49 new plays and the unreadable play again. The loader's rule counts it as seen
    # before, so this is not a gap. A rule that only read the readable plays would say
    # it is.
    SEEN_UNREADABLE: [*new_plays("again", 49, SEEN_UNREADABLE), UNREADABLE],
    # 50 plays, all new, again: a second gap, days later.
    LATE_GAP: new_plays("late", 50, LATE_GAP),
    # The last response holds one play, so dim_date ends on its day.
    LAST: new_plays("last", 1, LAST),
}
# When the crafted warehouse was loaded: ten minutes after its last run, the same New
# Zealand day. The loader stamps its rows with the machine's clock, so the fixture writes
# this over it: the days end on the day of the load, and must not move with the calendar.
LOADED = LAST + timedelta(minutes=10)

# Runs that hold no play, to fill the days whose run counts are judged.
# 16 December: the first whole day under the schedule, with all 36 runs.
# 17 December: one run missing. 18 December: all 36 and one started by hand at 3 am.
# 19 December: none at all. 4 April 2027, when the clocks go back, and 26 September 2027,
# when they go forward: all 36 each, and runs by hand inside the changed hours.
TWICE_FIRST = nz("2027-04-04", "02:30:00", fold=0)
TWICE_SECOND = nz("2027-04-04", "02:30:00", fold=1)
AFTER_THE_JUMP = nz("2027-09-26", "03:30:00")
WINTER_BEFORE_MIDNIGHT = nz("2027-06-30", "23:47:00")
WINTER_AFTER_MIDNIGHT = nz("2027-07-01", "00:17:00")
QUIET_RUNS = [
    *scheduled("2026-12-16"),
    *scheduled("2026-12-17")[:35],
    *scheduled("2026-12-18"),
    nz("2026-12-18", "03:00:00"),
    *scheduled("2027-04-04"),
    TWICE_FIRST,
    TWICE_SECOND,
    WINTER_BEFORE_MIDNIGHT,
    WINTER_AFTER_MIDNIGHT,
    *scheduled("2027-09-26"),
    AFTER_THE_JUMP,
]
RESPONSES = {**SYNCS, **{fetched_at: [] for fetched_at in QUIET_RUNS}}

# A second user, added to the raw tables by hand: an empty response, then a full one
# holding the very plays user 1's first response held. They are new to user 2, so it is a
# gap for user 2. A rule that forgot whose plays they are would call them seen before.
# User 1's ORDINARY response is fetched between the two, so a rule that took the fetch
# before from any user's responses would name that one, and not user 2's own.
OTHER_EMPTY = FIRST + timedelta(minutes=1)
OTHER_FULL = ORDINARY + timedelta(minutes=1)
assert OTHER_EMPTY < ORDINARY < OTHER_FULL
OTHER_USER = {OTHER_EMPTY: [], OTHER_FULL: FIRST_PLAYS}

# The export's last play is at the very instant the NO_TIME run was fetched. So the gaps
# found up to and at that run are filled by the export, and the later ones are open.
EXPORT_ENDS = NO_TIME
EXPORT_FILE = "crafted/delivered=2026-12-16/Streaming_History_Audio_2026.json"

# The possible gaps, written out by hand: (user, the fetch before, the fetch that found
# it, whether the export fills it).
GAPS = [
    (1, EMPTY, GAP, True),
    (1, ONE_SEEN, NO_TIME, True),
    (1, NO_TIME, NO_TRACK, False),
    (1, SEEN_UNREADABLE, LATE_GAP, False),
    (2, OTHER_EMPTY, OTHER_FULL, False),
]


def source_file(fetched_at: datetime, user_id: int = 1) -> str:
    file = raw_path(FAKE_RAW_ROOT, fetched_at).relative_to(FAKE_RAW_ROOT).as_posix()
    return file if user_id == 1 else f"user-{user_id}/{file}"


def body(items: list[dict]) -> dict:
    return {"href": fake_api.HREF, "limit": 50, "next": None, "cursors": None, "items": items}


def query(warehouse, sql, zone="UTC"):
    con = duckdb.connect(str(warehouse), read_only=True)
    con.execute(f"set TimeZone = '{zone}'")
    rows = con.execute(sql).fetchall()
    con.close()
    return rows


def add_response(con, user_id: int, fetched_at: datetime, file: str, items: list[dict]) -> None:
    """One saved response, built in both raw tables the way the loader builds it."""
    con.execute(
        "insert into raw.responses_api values (?, ?, ?, ?, ?)",
        [user_id, fetched_at, file, len(items), LOADED],
    )
    for position, item in enumerate(items):
        text = json.dumps(item)
        con.execute(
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
            [user_id, fetched_at, position, text, text, text, file],
        )


def add_the_other_user(con) -> None:
    """User 2's two responses."""
    for fetched_at, items in OTHER_USER.items():
        add_response(con, 2, fetched_at, source_file(fetched_at, user_id=2), items)


def add_the_export(con) -> None:
    """One record of the export for user 1: its last play, at EXPORT_ENDS."""
    record = export_record(f"{EXPORT_ENDS:%Y-%m-%dT%H:%M:%SZ}", "track_export_end", 200000, False)
    text = json.dumps(record)
    con.execute(
        """
        insert into raw.plays_export
        select
            1 as user_id,
            cast('2026-12-16' as date) as delivery_date,
            0 as position,
            try_cast(cast(? as json) ->> 'ts' as timestamptz) as ts,
            cast(? as json) ->> 'spotify_track_uri' as track_uri,
            cast(? as json) as record,
            ? as source_file,
            now() as loaded_at
        """,
        [text, text, text, EXPORT_FILE],
    )


def micros(moment: datetime) -> int:
    return (moment - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)


def runs_of(warehouse, model="fct_sync_runs", zone="UTC"):
    """A runs model's rows, with each instant as whole microseconds."""
    return query(
        warehouse,
        f"""
        select
            user_id,
            source_file,
            epoch_us(fetched_at),
            date_nz,
            fetched_at_nz,
            plays,
            epoch_us(loaded_at),
            loaded_at_nz,
            loaded_date_nz
        from {"staging" if model.startswith("stg_") else "marts"}.{model}
        order by user_id, source_file
        """,
        zone,
    )


def gaps_of(warehouse, zone="UTC"):
    return query(
        warehouse,
        """
        select
            user_id,
            source_file,
            epoch_us(previous_fetched_at),
            previous_fetched_at_nz,
            epoch_us(found_at),
            found_at_nz,
            plays,
            is_filled_by_export
        from marts.fct_possible_gaps
        order by user_id, found_at
        """,
        zone,
    )


def days_of(warehouse, zone="UTC"):
    return query(
        warehouse,
        """
        select
            user_id,
            date_day,
            runs,
            expected_runs,
            is_short
        from marts.mart_sync_days
        order by user_id, date_day
        """,
        zone,
    )


def rows_or_nothing(read, warehouse):
    """A model's rows, or None if it is missing: a broken build must fail the tests that
    read it, each for its own reason, not stop the fixture."""
    try:
        return read(warehouse)
    except duckdb.Error:
        return None


@pytest.fixture(scope="module")
def crafted(tmp_path_factory):
    """The crafted syncs: written as files, loaded by the loader, then built under each zone."""
    work = tmp_path_factory.mktemp("crafted-sync-runs")
    fake_api.write_responses(
        work / FAKE_RAW_ROOT, [(fetched_at, body(items)) for fetched_at, items in RESPONSES.items()]
    )
    loaded = subprocess.run(
        [sys.executable, "-m", "ingestion.load"],
        cwd=work,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
    )
    assert loaded.returncode == 0, loaded.stderr
    warehouse = work / "data" / "fake" / "listening.duckdb"
    con = duckdb.connect(str(warehouse))
    con.execute("update raw.responses_api set loaded_at = ?", [LOADED])
    (loaded_at,) = con.execute(
        "select distinct epoch_us(loaded_at) from raw.responses_api"
    ).fetchall()
    add_the_other_user(con)
    add_the_export(con)
    con.close()
    raw_before = raw_snapshot(warehouse)

    builds = {}
    for zone in ZONES:
        result, target = run_dbt(work, warehouse, zone.lower().replace("/", "-"), time_zone=zone)
        builds[zone] = {
            "result": result,
            "target": target,
            "runs": rows_or_nothing(runs_of, warehouse),
            "staged": rows_or_nothing(lambda file: runs_of(file, "stg_sync_runs"), warehouse),
            "gaps": rows_or_nothing(gaps_of, warehouse),
            "days": rows_or_nothing(days_of, warehouse),
        }
    return {
        "work": work,
        "warehouse": warehouse,
        "loaded": loaded.stdout,
        "loaded_at": loaded_at[0],
        "raw_before": raw_before,
        "builds": builds,
    }


def expected_runs(loaded_at: int) -> list[tuple]:
    """Every saved response's row, worked out in Python from the crafted syncs."""
    loaded = datetime.fromtimestamp(loaded_at / 1_000_000, tz=UTC)
    rows = []
    for user_id, responses in ((1, RESPONSES), (2, OTHER_USER)):
        for fetched_at, items in responses.items():
            rows.append(
                (
                    user_id,
                    source_file(fetched_at, user_id),
                    micros(fetched_at),
                    fetched_at.astimezone(NZ).date(),
                    nz_text(fetched_at),
                    len(items),
                    loaded_at,
                    nz_text(loaded),
                    loaded.astimezone(NZ).date(),
                )
            )
    return sorted(rows, key=lambda row: (row[0], row[1]))


def expected_days(loaded: datetime = LOADED, last_run: datetime = LAST) -> list[tuple]:
    """Each user's row for every day up to the load's, worked out in Python.

    The days start on the day of the first play, as dim_date's do, and end on the New
    Zealand day of the load. A day is judged from EXPECTED_FROM on, and never the last
    day. A run after `last_run` is not counted: the sync had stopped.
    """
    first = min(
        datetime.fromisoformat(item["played_at"].replace("Z", "+00:00")).astimezone(NZ).date()
        for item in FIRST_PLAYS
    )
    last = loaded.astimezone(NZ).date()
    rows = []
    for user_id, responses in ((1, RESPONSES), (2, OTHER_USER)):
        ran = [run.astimezone(NZ).date() for run in responses if run <= last_run]
        day = first
        while day <= last:
            runs = ran.count(day)
            judged = EXPECTED_FROM <= day < last
            rows.append(
                (
                    user_id,
                    day,
                    runs,
                    EXPECTED_RUNS if day >= EXPECTED_FROM else None,
                    runs < EXPECTED_RUNS if judged else None,
                )
            )
            day += timedelta(days=1)
    return rows


def the_day(rows: list[tuple], day: str, user_id: int = 1) -> tuple:
    (row,) = [row for row in rows if row[0] == user_id and row[1] == date.fromisoformat(day)]
    return row[2:]


def loaders_gaps(printed: str) -> list[tuple[str, str]]:
    """The gaps `make load` printed: its `  between <fetch> and <fetch>` lines."""
    return re.findall(r"^  between (\S+) and (\S+)$", printed, re.MULTILINE)


def stamp(moment: datetime) -> str:
    return f"{moment:%Y-%m-%dT%H:%M:%SZ}"


def pythons_gaps(warehouse, user_id: int = 1) -> list[tuple[str, str]]:
    """`possible_gaps` itself, run on a copy of one user's raw rows.

    The loader's rule reads the list of files and raw.plays_api, and knows one user. Both
    are stood up in memory from the warehouse's raw tables, for that user alone.
    """
    con = duckdb.connect()
    con.execute("set TimeZone = 'UTC'")
    con.execute(f"attach '{warehouse}' as warehouse (read_only)")
    con.execute("create schema raw")
    con.execute(
        "create table raw.plays_api as select * from warehouse.raw.plays_api where user_id = ?",
        [user_id],
    )
    con.execute(
        "create table plays_files as select source_file, fetched_at "
        "from warehouse.raw.responses_api where user_id = ?",
        [user_id],
    )
    gaps = load_api.possible_gaps(con)
    con.close()
    return gaps


def sqls_gaps(warehouse, user_id: int = 1) -> list[tuple[str, str]]:
    """The gaps the model holds, written as the loader prints them."""
    return query(
        warehouse,
        f"""
        select
            strftime(previous_fetched_at, '{load_api.FETCHED}'),
            strftime(found_at, '{load_api.FETCHED}')
        from marts.fct_possible_gaps
        where user_id = {user_id}
        order by found_at
        """,
    )


# The crafted syncs are what they are meant to be.


def test_the_two_clock_change_days_are_25_and_23_hours_long_and_each_has_36_scheduled_runs():
    for day, hours in (("2027-04-04", 25), ("2027-09-26", 23), ("2026-12-16", 24)):
        following = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
        assert nz(following, "00:00:00") - nz(day, "00:00:00") == timedelta(hours=hours)
        runs = scheduled(day)
        assert len(set(runs)) == EXPECTED_RUNS
        assert {run.astimezone(NZ).date().isoformat() for run in runs} == {day}
    assert TWICE_SECOND - TWICE_FIRST == timedelta(hours=1)


def test_the_crafted_syncs_hold_what_their_names_say():
    def keys(items):
        return {(item["played_at"], item["track"]["id"]) for item in items}

    assert len(SYNCS[FIRST]) == len(SYNCS[GAP]) == len(SYNCS[LATE_GAP]) == PAGE_SIZE
    assert len(SYNCS[FORTY_NINE]) == PAGE_SIZE - 1
    assert len(keys(SYNCS[ORDINARY]) & keys(SYNCS[FIRST])) == 40
    for fetched_at in (ONE_SEEN, NO_TIME, NO_TRACK, SEEN_UNREADABLE):
        assert len(SYNCS[fetched_at]) == PAGE_SIZE
    assert len(keys(SYNCS[ONE_SEEN]) & keys(SYNCS[FORTY_NINE])) == 1
    # The longest gap between two scheduled runs is 7 h 30 min, the night the clocks go back.
    runs = sorted([*scheduled("2027-04-03"), *scheduled("2027-04-04")])
    assert max(b - a for a, b in zip(runs, runs[1:], strict=False)) == timedelta(hours=7.5)


def test_the_crafted_build_passes_every_test_under_each_time_zone(crafted):
    for zone, build in crafted["builds"].items():
        assert build["result"].returncode == 0, (zone, build["result"].stdout[-3000:])
        assert not_passed(build["target"]) == {}


def test_the_build_leaves_the_raw_tables_rows_unchanged(crafted):
    assert raw_snapshot(crafted["warehouse"]) == crafted["raw_before"]


# AC2: the runs.


@pytest.mark.parametrize("zone", ZONES)
def test_there_is_one_run_for_every_saved_response_with_its_new_zealand_day_and_text(
    crafted, zone
):
    expected = expected_runs(crafted["loaded_at"])
    assert len(expected) == len(RESPONSES) + len(OTHER_USER)

    for rows in (crafted["builds"][zone]["staged"], crafted["builds"][zone]["runs"]):
        assert rows == expected


@pytest.mark.parametrize("zone", ZONES)
def test_the_runs_read_the_same_under_any_session_time_zone(crafted, zone):
    assert runs_of(crafted["warehouse"], zone=zone) == crafted["builds"]["UTC"]["runs"]


def test_an_empty_response_is_a_run_with_no_plays(crafted):
    rows = {row[1]: row for row in crafted["builds"]["UTC"]["runs"]}

    assert rows[source_file(EMPTY)][5] == 0
    assert rows[source_file(FIRST)][5] == 50
    assert rows[source_file(NO_TRACK)][5] == 50
    in_plays = query(crafted["warehouse"], "select distinct source_file from raw.plays_api")
    assert (source_file(EMPTY),) not in in_plays


@pytest.mark.parametrize(
    ("fetched_at", "day", "text"),
    [
        # Summer: New Zealand is 13 hours ahead, so both are 14 December in UTC.
        (EMPTY, "2026-12-14", "14 December 2026, 23:47"),
        (GAP, "2026-12-15", "15 December 2026, 00:17"),
        # Winter: 12 hours ahead, so both are 30 June in UTC.
        (WINTER_BEFORE_MIDNIGHT, "2027-06-30", "30 June 2027, 23:47"),
        (WINTER_AFTER_MIDNIGHT, "2027-07-01", "1 July 2027, 00:17"),
        # The hour that happens twice when the clocks go back: two runs an hour apart
        # show the same time.
        (TWICE_FIRST, "2027-04-04", "4 April 2027, 02:30"),
        (TWICE_SECOND, "2027-04-04", "4 April 2027, 02:30"),
        # The morning the clocks go forward: 2:30 does not happen, and 3:30 is 14:30 UTC
        # the day before.
        (AFTER_THE_JUMP, "2027-09-26", "26 September 2027, 03:30"),
    ],
    ids=[
        "summer-before-midnight",
        "summer-after-midnight",
        "winter-before-midnight",
        "winter-after-midnight",
        "clocks-back-first",
        "clocks-back-second",
        "clocks-forward",
    ],
)
def test_a_runs_day_and_text_are_new_zealands_either_side_of_midnight_and_of_the_clock_changes(
    crafted, fetched_at, day, text
):
    for zone in ZONES:
        rows = {row[1]: row for row in crafted["builds"][zone]["runs"]}
        row = rows[source_file(fetched_at)]
        assert (row[3], row[4]) == (date.fromisoformat(day), text), zone


def test_the_load_time_is_the_loads_own_as_an_instant_and_as_new_zealand_text(crafted):
    rows = [row for row in crafted["builds"]["UTC"]["runs"] if row[0] == 1]
    loaded = datetime.fromtimestamp(crafted["loaded_at"] / 1_000_000, tz=UTC)

    assert {row[6] for row in rows} == {crafted["loaded_at"]}
    assert {row[7] for row in rows} == {nz_text(loaded)}


def test_the_fake_warehouse_has_a_run_for_every_fake_response(built):
    week = fake_api.build_responses(seed=1, days=7)
    rows = runs_of(built["warehouse"])

    assert [(row[1], row[2], row[3], row[4], row[5]) for row in rows] == sorted(
        (
            source_file(fetched_at),
            micros(fetched_at),
            fetched_at.astimezone(NZ).date(),
            nz_text(fetched_at),
            len(response["items"]),
        )
        for fetched_at, response in week
    )


def test_stg_response_plays_has_every_copy_of_every_play_readable_or_not(crafted):
    rows = query(
        crafted["warehouse"],
        "select user_id, source_file, position, epoch_us(fetched_at), epoch_us(played_at), "
        "track_id from staging.stg_response_plays order by all",
    )
    raw = query(
        crafted["warehouse"],
        "select user_id, source_file, position, epoch_us(fetched_at), epoch_us(played_at), "
        "track_id from raw.plays_api order by all",
    )

    assert rows == raw
    assert len(rows) == sum(len(items) for items in RESPONSES.values()) + PAGE_SIZE
    # The play with no readable time and the play with no track are both there.
    assert [row for row in rows if row[4] is None and row[5] == "track_unreadable"]
    assert [row for row in rows if row[5] is None]


# AC3 and AC4: the possible gaps, and the loader's rule.


def test_the_gaps_are_the_ones_written_out_by_hand_under_each_time_zone(crafted):
    expected = [
        (
            user_id,
            source_file(found, user_id),
            micros(before),
            nz_text(before),
            micros(found),
            nz_text(found),
            PAGE_SIZE,
            filled,
        )
        for user_id, before, found, filled in GAPS
    ]

    for zone in ZONES:
        assert crafted["builds"][zone]["gaps"] == expected, zone
        assert gaps_of(crafted["warehouse"], zone=zone) == expected


def test_the_loader_printed_user_1s_gaps_and_the_model_holds_the_same_ones(crafted):
    by_hand = [(stamp(before), stamp(found)) for user, before, found, _ in GAPS if user == 1]

    assert "Possible gaps: 4" in crafted["loaded"].splitlines()
    assert loaders_gaps(crafted["loaded"]) == by_hand
    assert sqls_gaps(crafted["warehouse"]) == by_hand


@pytest.mark.parametrize("user_id", [1, 2])
def test_the_sql_rule_and_the_loaders_rule_give_the_same_gaps_for_each_user(crafted, user_id):
    python = pythons_gaps(crafted["warehouse"], user_id)

    assert python
    assert sqls_gaps(crafted["warehouse"], user_id) == python


def test_the_two_rules_agree_on_the_fake_warehouse_which_has_no_gap(built):
    assert pythons_gaps(built["warehouse"]) == []
    assert sqls_gaps(built["warehouse"]) == []


def test_the_two_rules_agree_on_fake_responses_with_a_gap_cut_into_them(built, tmp_path):
    """The fake week with responses taken out, so that a later full one shares no play
    with the ones left: the loader's rule finds gaps there, and the model finds the same."""
    warehouse = tmp_path / "cut.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    # Every response fetched on the third, fourth and fifth day is taken out.
    for table in ("responses_api", "plays_api"):
        con.execute(
            f"delete from raw.{table} "
            "where fetched_at >= timestamptz '2026-11-03 00:00:00+00' "
            "and fetched_at < timestamptz '2026-11-06 00:00:00+00'"
        )
    con.close()
    result, _ = run_dbt(tmp_path, warehouse, "cut", time_zone="Pacific/Auckland")
    assert result.returncode == 0, result.stdout[-3000:]

    python = pythons_gaps(warehouse)

    assert python
    assert sqls_gaps(warehouse) == python


def test_two_syncs_at_the_same_instant_are_put_in_order_by_their_files_names(crafted, tmp_path):
    """Three full pages of new plays, fetched at one instant and saved in three files. The
    fetch before the first by name is the sync before them, and the fetch before each of
    the others is that same instant, whatever order the rows were loaded in."""
    warehouse = tmp_path / "tied.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    tied = LATE_GAP + timedelta(minutes=30)
    con = duckdb.connect(str(warehouse))
    for name in ("c", "a", "b"):
        file = source_file(tied).replace(".json", f"-{name}.json")
        add_response(con, 1, tied, file, new_plays(f"tied{name}", 50, tied))
    con.close()
    result, _ = run_dbt(tmp_path, warehouse, "tied", time_zone="UTC")
    assert result.returncode == 0, result.stdout[-3000:]

    before = {row[1][-6]: row[2] for row in gaps_of(warehouse) if row[4] == micros(tied)}

    assert before == {"a": micros(LATE_GAP), "b": micros(tied), "c": micros(tied)}
    # The loader's rule gives the same times.
    assert sorted(pythons_gaps(warehouse)) == sorted(sqls_gaps(warehouse))


@pytest.mark.parametrize(
    ("fetched_at", "is_a_gap"),
    [
        (FIRST, False),
        (ORDINARY, False),
        (EMPTY, False),
        (GAP, True),
        (FORTY_NINE, False),
        (ONE_SEEN, False),
        (NO_TIME, True),
        (NO_TRACK, True),
        (SEEN_UNREADABLE, False),
        (LATE_GAP, True),
        (LAST, False),
    ],
    ids=[
        "the-first-sync-of-50-new-plays",
        "an-ordinary-one",
        "an-empty-response",
        "50-new-plays",
        "49-new-plays",
        "50-with-one-seen-before",
        "50-new-with-one-unreadable-time",
        "50-new-with-one-play-with-no-track",
        "50-with-an-unreadable-play-seen-before",
        "50-new-plays-again",
        "the-last-of-one-play",
    ],
)
def test_each_crafted_sync_is_or_is_not_a_gap(crafted, fetched_at, is_a_gap):
    found = {row[1] for row in crafted["builds"]["UTC"]["gaps"]}

    assert (source_file(fetched_at) in found) is is_a_gap


def test_the_fetch_before_a_gap_is_the_empty_response_just_before_it(crafted):
    (gap,) = [row for row in crafted["builds"]["UTC"]["gaps"] if row[1] == source_file(GAP)]

    assert gap[2] == micros(EMPTY)
    assert gap[3] == "14 December 2026, 23:47"
    assert gap[5] == "15 December 2026, 00:17"


def test_the_same_plays_are_new_to_a_second_user_and_the_fetch_before_is_that_users_own(crafted):
    (gap,) = [row for row in crafted["builds"]["UTC"]["gaps"] if row[0] == 2]

    assert gap[1] == source_file(OTHER_FULL, user_id=2)
    # User 2's own empty response, though user 1's ORDINARY one was fetched after it.
    assert gap[2] == micros(OTHER_EMPTY)
    assert gap[2] != micros(ORDINARY)


def test_the_export_fills_a_gap_only_when_its_last_play_is_at_or_after_the_run_that_found_it(
    crafted,
):
    filled = {row[1]: row[7] for row in crafted["builds"]["UTC"]["gaps"]}

    # Found before the export's last play, and found at that very instant: filled.
    assert filled[source_file(GAP)] is True
    assert EXPORT_ENDS == NO_TIME
    assert filled[source_file(NO_TIME)] is True
    # Found half an hour after it, and days after it: open.
    assert filled[source_file(NO_TRACK)] is False
    assert filled[source_file(LATE_GAP)] is False
    # The other user has no export at all: open.
    assert filled[source_file(OTHER_FULL, user_id=2)] is False


def project_vars() -> dict[str, str]:
    """The `vars:` of dbt_project.yml, as written."""
    text = (TRANSFORM / "dbt_project.yml").read_text(encoding="utf-8")
    block = text.split("\nvars:\n", 1)[1].split("\n\n", 1)[0]
    return dict(re.findall(r"^  (\w+): \"?([^\"\n]+)\"?$", block, re.MULTILINE))


def test_the_page_size_the_sql_rule_reads_is_the_syncs_own():
    assert int(project_vars()["sync_page_size"]) == PAGE_SIZE
    sql, _ = split_sql((TRANSFORM / "models/marts/fct_possible_gaps.sql").read_text())
    assert "var('sync_page_size')" in sql
    assert "50" not in sql


# AC7's model: runs per day, against the runs the schedule gives.


@pytest.mark.parametrize("zone", ZONES)
def test_every_user_has_a_row_for_every_day_up_to_the_loads_with_its_runs_and_its_verdict(
    crafted, zone
):
    expected = expected_days()
    # Loaded on the day of the last run, which held a play: the days are dim_date's own.
    days = query(crafted["warehouse"], "select count(*) from marts.dim_date")[0][0]
    assert len(expected) == 2 * days

    assert crafted["builds"][zone]["days"] == expected
    assert days_of(crafted["warehouse"], zone=zone) == expected


@pytest.mark.parametrize(
    ("day", "runs", "expected", "is_short"),
    [
        # Before the schedule's first whole day: counted, and no verdict.
        ("2026-12-14", 3, None, None),
        ("2026-12-15", 5, None, None),
        # The first whole day, with every run.
        ("2026-12-16", 36, 36, False),
        ("2026-12-17", 35, 36, True),
        # One more than the schedule gives is no fault.
        ("2026-12-18", 37, 36, False),
        # A day with no run at all still has its row.
        ("2026-12-19", 0, 36, True),
        ("2026-12-20", 2, 36, True),
        # 36 is a full day when the clocks go back and when they go forward.
        ("2027-04-04", 38, 36, False),
        ("2027-09-26", 37, 36, False),
        # The last day, the load's, was still going: it is never called short.
        ("2027-09-27", 1, 36, None),
    ],
)
def test_a_days_runs_and_verdict_are_the_ones_written_out_by_hand(
    crafted, day, runs, expected, is_short
):
    for zone in ZONES:
        assert the_day(crafted["builds"][zone]["days"], day) == (runs, expected, is_short), zone


def test_a_clock_change_day_with_exactly_36_runs_is_not_short(crafted, tmp_path):
    """Without the runs started by hand, each clock change day has its 36 and no more."""
    warehouse = tmp_path / "exactly.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    by_hand = [source_file(run) for run in (TWICE_FIRST, TWICE_SECOND, AFTER_THE_JUMP)]
    con.execute("delete from raw.responses_api where source_file in (?, ?, ?)", by_hand)
    con.close()
    result, _ = run_dbt(tmp_path, warehouse, "exactly", time_zone="Pacific/Auckland")
    assert result.returncode == 0, result.stdout[-3000:]

    rows = days_of(warehouse)

    assert the_day(rows, "2027-04-04") == (36, 36, False)
    assert the_day(rows, "2027-09-26") == (36, 36, False)


# The sync stops, and the warehouse is loaded later. dim_date ends on the day of the last
# sync that held a play, so none of the days since is in it. Each must have a row here, and
# every one but the day of the load must be judged, the day the sync stopped included.
# Each case: the last run, the load, then the days written out by hand as
# (day, runs, expected, is short), from the day of the last run to the last day.
SHORT_OF_36 = (36, True)
STOPPED = {
    "dead-for-51-days": (
        LAST,
        nz("2027-11-17", "09:00:00"),
        [("2027-09-27", 1, *SHORT_OF_36)]
        + [
            ((date(2027, 9, 27) + timedelta(days=after)).isoformat(), 0, *SHORT_OF_36)
            for after in range(1, 51)
        ]
        + [("2027-11-17", 0, 36, None)],
    ),
    "dead-for-one-day": (
        LAST,
        nz("2027-09-28", "09:00:00"),
        [("2027-09-27", 1, *SHORT_OF_36), ("2027-09-28", 0, 36, None)],
    ),
    # The last instant of the last run's own New Zealand day, and the first of the next.
    # In UTC both are on the 27th, and in Los Angeles too.
    "loaded-just-before-midnight": (
        LAST,
        nz("2027-09-28", "00:00:00") - timedelta(microseconds=1),
        [("2027-09-27", 1, 36, None)],
    ),
    "loaded-just-after-midnight": (
        LAST,
        nz("2027-09-28", "00:00:00"),
        [("2027-09-27", 1, *SHORT_OF_36), ("2027-09-28", 0, 36, None)],
    ),
    # The clocks go back on 4 April 2027, a day of 25 hours, and forward on 26 September,
    # one of 23. Each is one day with no run, and the load is minutes after the midnight
    # that ends it. The last run before each held no play, so dim_date ended months before.
    "dead-when-the-clocks-go-back": (
        nz("2027-04-03", "23:47:00"),
        nz("2027-04-05", "00:05:00"),
        [
            ("2027-04-03", 1, *SHORT_OF_36),
            ("2027-04-04", 0, *SHORT_OF_36),
            ("2027-04-05", 0, 36, None),
        ],
    ),
    "dead-when-the-clocks-go-forward": (
        nz("2027-09-25", "23:47:00"),
        nz("2027-09-27", "00:05:00"),
        [
            ("2027-09-25", 1, *SHORT_OF_36),
            ("2027-09-26", 0, *SHORT_OF_36),
            ("2027-09-27", 0, 36, None),
        ],
    ),
}


@pytest.mark.parametrize("zone", ["UTC", "Pacific/Auckland"])
@pytest.mark.parametrize("case", sorted(STOPPED))
def test_every_day_since_the_sync_stopped_has_a_row_and_a_verdict_but_the_loads(
    crafted, tmp_path, case, zone
):
    last_run, loaded, by_hand = STOPPED[case]
    warehouse = tmp_path / "stopped.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    for table in ("responses_api", "plays_api"):
        con.execute(f"delete from raw.{table} where fetched_at > ?", [last_run])
    if last_run not in RESPONSES:
        con.execute(
            "insert into raw.responses_api values (1, ?, ?, 0, ?)",
            [last_run, source_file(last_run), loaded],
        )
    con.execute("update raw.responses_api set loaded_at = ?", [loaded])
    con.close()

    result, target = run_dbt(tmp_path, warehouse, "stopped", time_zone=zone)

    assert result.returncode == 0, result.stdout[-3000:]
    assert not_passed(target) == {}
    rows = days_of(warehouse)
    ours = [(row[1].isoformat(), *row[2:]) for row in rows if row[0] == 1]
    assert ours[-len(by_hand) :] == by_hand
    # Both users have the same days, and no day is missing or there twice.
    first = date.fromisoformat(ours[0][0])
    every = [(first + timedelta(days=n)).isoformat() for n in range(len(ours))]
    assert [row[0] for row in ours] == every
    assert [row[1].isoformat() for row in rows if row[0] == 2] == every
    if last_run == LAST:
        assert rows == expected_days(loaded)
    # dim_date is as it was: it ends on the day of the last sync that held a play.
    held = LAST if last_run == LAST else LATE_GAP
    ends = query(warehouse, "select max(date_day) from marts.dim_date")
    assert ends == [(held.astimezone(NZ).date(),)]


def test_a_run_after_dim_dates_last_day_is_a_run_and_is_counted_on_its_own_day(crafted, tmp_path):
    """An empty response after the last one with a play: dim_date ends before it."""
    warehouse = tmp_path / "after.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    after = nz("2027-09-28", "08:17:00")
    con = duckdb.connect(str(warehouse))
    con.execute(
        "insert into raw.responses_api values (1, ?, ?, 0, ?)",
        [after, source_file(after), after + timedelta(minutes=10)],
    )
    con.close()
    result, _ = run_dbt(tmp_path, warehouse, "after", time_zone="UTC")
    assert result.returncode == 0, result.stdout[-3000:]

    assert source_file(after) in {row[1] for row in runs_of(warehouse)}
    assert query(warehouse, "select max(date_day) from marts.dim_date") == [(date(2027, 9, 27),)]
    rows = days_of(warehouse)
    assert the_day(rows, "2027-09-27") == (1, 36, True)
    assert the_day(rows, "2027-09-28") == (1, 36, None)
    assert max(row[1] for row in rows) == date(2027, 9, 28)


def test_the_schedules_runs_and_first_day_are_in_one_place_and_the_model_reads_them():
    assert project_vars()["sync_runs_per_day"] == str(EXPECTED_RUNS)
    assert project_vars()["sync_runs_per_day_from"] == EXPECTED_FROM.isoformat()
    sql, _ = split_sql((TRANSFORM / "models/marts/mart_sync_days.sql").read_text())
    assert "var('sync_runs_per_day')" in sql
    assert "var('sync_runs_per_day_from')" in sql
    # Neither is written anywhere else in the models or the macros.
    for path in sorted([*TRANSFORM.glob("models/**/*.sql"), *TRANSFORM.glob("macros/*.sql")]):
        code, _ = split_sql(path.read_text(encoding="utf-8"))
        assert "2026-12-16" not in code, path.name
        assert not re.search(r"\b36\b", code), path.name


def test_the_fake_warehouses_days_are_counted_and_only_the_schedules_are_judged(built):
    week = fake_api.build_responses(seed=1, days=7)
    ran = [fetched_at.astimezone(NZ).date() for fetched_at, _ in week]
    rows = days_of(built["warehouse"])

    assert rows
    assert [(row[1], row[2]) for row in rows] == [(row[1], ran.count(row[1])) for row in rows]
    # The fake week is in November 2026, before the schedule's first whole day, and it is
    # loaded today: every day since is here with no run, and is short from that first day
    # to yesterday.
    assert max(ran) < EXPECTED_FROM
    (loaded,) = query(built["warehouse"], "select max(loaded_date_nz) from marts.fct_sync_runs")
    assert rows[-1][1] == loaded[0]
    for _, day, _, expected, is_short in rows:
        assert expected == (EXPECTED_RUNS if day >= EXPECTED_FROM else None), day
        assert is_short == (True if EXPECTED_FROM <= day < loaded[0] else None), day


# AC5: each model in its layer, and no clock.


def depends_on(target, model):
    return sorted(manifest(target)["nodes"][f"model.backtrack.{model}"]["depends_on"]["nodes"])


def test_each_model_reads_only_what_its_layer_may(built):
    target = built["target"]

    assert depends_on(target, "stg_sync_runs") == ["source.backtrack.raw.responses_api"]
    assert depends_on(target, "stg_response_plays") == ["source.backtrack.raw.plays_api"]
    assert depends_on(target, "fct_sync_runs") == ["model.backtrack.stg_sync_runs"]
    assert depends_on(target, "fct_possible_gaps") == [
        "model.backtrack.stg_plays",
        "model.backtrack.stg_response_plays",
        "model.backtrack.stg_sync_runs",
    ]
    assert depends_on(target, "mart_sync_days") == [
        "model.backtrack.dim_date",
        "model.backtrack.fct_sync_runs",
    ]


def model_text(model):
    (path,) = TRANSFORM.glob(f"models/*/{model}.sql")
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("model", ["stg_sync_runs", "stg_response_plays"])
def test_the_staging_models_join_nothing_and_work_nothing_out_across_rows(model):
    sql, _ = split_sql(model_text(model))

    for word in (" join ", " over(", " over ", " group by ", "qualify", " union "):
        assert word not in sql, word


@pytest.mark.parametrize("model", MODELS)
def test_no_model_reads_the_clock_or_the_sessions_time_zone(model):
    sql, _ = split_sql(model_text(model))

    for clock in CLOCKS:
        assert clock not in sql, clock
    assert "timezone" not in sql.replace("time zone 'pacific/auckland'", "")


def test_only_staging_turns_an_instant_into_new_zealand_time_and_names_the_zone():
    macro, _ = split_sql((TRANSFORM / "macros/nz_text.sql").read_text(encoding="utf-8"))
    assert "at time zone 'pacific/auckland'" in macro
    for model in ("fct_sync_runs", "fct_possible_gaps", "mart_sync_days"):
        sql, _ = split_sql(model_text(model))
        for conversion in ("at time zone", "nz_text", "strftime", "cast(", "date_trunc"):
            if conversion == "cast(" and model != "fct_sync_runs":
                continue
            assert conversion not in sql, (model, conversion)
    staged, _ = split_sql(model_text("stg_sync_runs"))
    assert "at time zone 'pacific/auckland'" in staged
    assert staged.count("nz_text(") == 2
    # Two days, the fetch's and the load's, each with the zone named.
    assert staged.count("at time zone 'pacific/auckland'") == 2


def test_the_text_macro_is_what_every_new_zealand_text_is_made_with():
    for model in ("stg_sync_runs", "stg_playlists"):
        sql, _ = split_sql(model_text(model))
        assert "{{ nz_text(" in sql
        assert "strftime" not in sql


# The tables themselves: columns, keys, grain.


TYPES = {
    "stg_sync_runs": [
        ("user_id", "INTEGER"),
        ("source_file", "VARCHAR"),
        ("fetched_at", "TIMESTAMP WITH TIME ZONE"),
        ("date_nz", "DATE"),
        ("fetched_at_nz", "VARCHAR"),
        ("plays", "INTEGER"),
        ("loaded_at", "TIMESTAMP WITH TIME ZONE"),
        ("loaded_at_nz", "VARCHAR"),
        ("loaded_date_nz", "DATE"),
    ],
    "stg_response_plays": [
        ("user_id", "INTEGER"),
        ("source_file", "VARCHAR"),
        ("position", "INTEGER"),
        ("fetched_at", "TIMESTAMP WITH TIME ZONE"),
        ("played_at", "TIMESTAMP WITH TIME ZONE"),
        ("track_id", "VARCHAR"),
    ],
    "fct_sync_runs": [
        ("user_id", "INTEGER"),
        ("source_file", "VARCHAR"),
        ("fetched_at", "TIMESTAMP WITH TIME ZONE"),
        ("date_nz", "DATE"),
        ("fetched_at_nz", "VARCHAR"),
        ("plays", "INTEGER"),
        ("loaded_at", "TIMESTAMP WITH TIME ZONE"),
        ("loaded_at_nz", "VARCHAR"),
        ("loaded_date_nz", "DATE"),
    ],
    "fct_possible_gaps": [
        ("user_id", "INTEGER"),
        ("source_file", "VARCHAR"),
        ("previous_fetched_at", "TIMESTAMP WITH TIME ZONE"),
        ("previous_fetched_at_nz", "VARCHAR"),
        ("found_at", "TIMESTAMP WITH TIME ZONE"),
        ("found_at_nz", "VARCHAR"),
        ("plays", "INTEGER"),
        ("is_filled_by_export", "BOOLEAN"),
    ],
    "mart_sync_days": [
        ("user_id", "INTEGER"),
        ("date_day", "DATE"),
        ("runs", "INTEGER"),
        ("expected_runs", "INTEGER"),
        ("is_short", "BOOLEAN"),
    ],
}


@pytest.mark.parametrize("model", MODELS)
def test_each_model_has_exactly_its_columns_and_carries_user_id(built, crafted, model):
    schema = "staging" if model.startswith("stg_") else "marts"
    kind = "VIEW" if model.startswith("stg_") else "BASE TABLE"
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        columns = query(
            warehouse,
            "select column_name, data_type from information_schema.columns "
            f"where table_schema = '{schema}' and table_name = '{model}' "
            "order by ordinal_position",
        )
        assert columns == TYPES[model]
        assert columns[0] == ("user_id", "INTEGER")
        assert query(
            warehouse,
            "select table_type from information_schema.tables "
            f"where table_schema = '{schema}' and table_name = '{model}'",
        ) == [(kind,)]


def attached_tests(target, model):
    """The names of the tests attached to a model, sorted."""
    nodes = manifest(target)["nodes"].values()
    model_id = f"model.backtrack.{model}"
    return sorted(
        node["name"]
        for node in nodes
        if node["resource_type"] == "test" and node.get("attached_node") == model_id
    )


KEY_TESTS = {
    "stg_sync_runs": ["not_null_stg_sync_runs_source_file", "unique_stg_sync_runs_source_file"],
    "stg_response_plays": [
        "not_null_stg_response_plays_position",
        "not_null_stg_response_plays_source_file",
        "stg_response_plays_key_is_unique",
    ],
    "fct_sync_runs": ["not_null_fct_sync_runs_source_file", "unique_fct_sync_runs_source_file"],
    "fct_possible_gaps": [
        "not_null_fct_possible_gaps_source_file",
        "unique_fct_possible_gaps_source_file",
    ],
    "mart_sync_days": [
        "mart_sync_days_key_is_unique",
        "not_null_mart_sync_days_date_day",
        "not_null_mart_sync_days_user_id",
    ],
}


@pytest.mark.parametrize("model", MODELS)
def test_each_models_key_is_tested_unique_and_not_null_and_every_test_passes(
    built, crafted, model
):
    attached = attached_tests(built["target"], model)

    for name in KEY_TESTS[model]:
        assert name in attached
    for target in (built["target"], *(b["target"] for b in crafted["builds"].values())):
        found = {uid.split(".")[2]: status for uid, status in statuses(target).items()}
        assert {found[name] for name in attached} == {"pass"}


def test_the_new_raw_tables_key_is_tested_and_every_column_is_declared(built):
    sources = manifest(built["target"])["sources"]
    table = sources["source.backtrack.raw.responses_api"]

    declared = ["fetched_at", "loaded_at", "plays", "source_file", "user_id"]
    assert sorted(table["columns"]) == declared
    names = {
        node["name"]
        for node in manifest(built["target"])["nodes"].values()
        if node["resource_type"] == "test"
    }
    for name in (
        "source_unique_raw_responses_api_source_file",
        "source_not_null_raw_responses_api_source_file",
        "source_not_null_raw_responses_api_user_id",
        "source_not_null_raw_responses_api_fetched_at",
        "source_not_null_raw_responses_api_plays",
        "source_not_null_raw_responses_api_loaded_at",
    ):
        assert name in names


def test_a_response_saved_twice_fails_the_key_tests(crafted, tmp_path):
    warehouse = tmp_path / "twice.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute(
        "insert into raw.responses_api select * from raw.responses_api where source_file = ?",
        [source_file(EMPTY)],
    )
    con.close()

    result, target = run_dbt(tmp_path, warehouse, "twice")

    assert result.returncode != 0
    found = {uid.split(".")[2]: status for uid, status in statuses(target).items()}
    assert found["source_unique_raw_responses_api_source_file"] == "fail"
    # dbt builds nothing on a source whose test failed: the models that read it are skipped.
    assert found["stg_sync_runs"] == "skipped"
    assert found["fct_sync_runs"] == "skipped"


def test_a_run_repeated_in_the_mart_fails_its_key_test(crafted, tmp_path):
    """The mart's own key test, run alone on a table changed by hand."""
    warehouse = tmp_path / "repeated.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    for table, file in (("fct_sync_runs", EMPTY), ("fct_possible_gaps", GAP)):
        con.execute(
            f"insert into marts.{table} select * from marts.{table} where source_file = ?",
            [source_file(file)],
        )
    con.execute("insert into marts.mart_sync_days select * from marts.mart_sync_days limit 1")
    con.close()

    _, target = run_dbt_test(
        tmp_path, warehouse, "repeated", "fct_sync_runs fct_possible_gaps mart_sync_days"
    )

    failed = {uid.split(".")[2] for uid, status in statuses(target).items() if status == "fail"}
    assert failed == {
        "unique_fct_sync_runs_source_file",
        "unique_fct_possible_gaps_source_file",
        "mart_sync_days_key_is_unique",
    }


@pytest.mark.parametrize("model", MODELS)
def test_each_models_description_states_its_grain_and_every_column_has_one(built, model):
    node = manifest(built["target"])["nodes"][f"model.backtrack.{model}"]

    assert node["description"].startswith("Grain: one row per ")
    assert sorted(node["columns"]) == sorted(name for name, _ in TYPES[model])
    for column in node["columns"].values():
        assert column["description"].strip()


def test_a_gap_points_at_a_run_and_a_day_is_not_held_to_dim_date(built):
    names = {
        node["name"]
        for node in manifest(built["target"])["nodes"].values()
        if node["resource_type"] == "test"
    }

    assert (
        "relationships_fct_possible_gaps_source_file__source_file__ref_fct_sync_runs_" in names
    )
    # The days run on to the load's, past dim_date's last when the sync has stopped.
    assert not [name for name in names if name.startswith("relationships_mart_sync_days_")]
