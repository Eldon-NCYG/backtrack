"""`dim_date`: the calendar. One table in schema `marts` with one row per New Zealand
calendar day, made by counting days (a date spine), not from the plays. It starts on the day
of the first play and ends on the day of the last sync that was loaded.

Two warehouses are read here, both in temp folders and neither with a real play in it:

- the fake data (`built`, from conftest.py): the fake API's week and, since the union
  (ADR 0032), the fake export, which starts years before it. Its last sync is on the day
  of its last play, so it can't show where the table ends.
- a crafted one (`crafted`): a copy of the fake warehouse whose raw.plays_api is emptied and
  filled with invented rows, built under three session time zones. Its first play is in the
  New Zealand morning, two days in the middle have no plays, its last sync is a week after
  its last play and also in the New Zealand morning, and the stretch runs over a year end.
  It has two users: the first play is one's, the last sync is the other's, and one day is
  in neither's own stretch. Its raw.plays_export is emptied.

What a day's week, month and weekday should be is worked out here with Python's datetime,
never with the model's own SQL.
"""

import json
import re
import shutil
from datetime import date, datetime, timedelta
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

from ingestion.api import fake_api
from ingestion.export import fake_export

MODEL = "model.backtrack.dim_date"
# The fake calendar's two ends, as New Zealand saw them. The last day is the fake week's
# last sync, as it was before the union. The first day was 2 November 2026, the fake week's
# Monday, until the fake export joined in (ADR 0032): it is now the day of the fake
# export's first music record.
FAKE_FIRST_DAY = date(2019, 3, 11)
FAKE_WEEK_FIRST_DAY = date(2026, 11, 2)
FAKE_LAST_DAY = date(2026, 11, 8)
# The table's columns, in order, each with the type DuckDB should give it.
TYPES = {
    "date_day": "DATE",
    "week_start": "DATE",
    "year_month": "VARCHAR",
    "year": "INTEGER",
    "month": "INTEGER",
    "day_of_week": "INTEGER",
    "day_name": "VARCHAR",
    "is_weekend": "BOOLEAN",
}
COLUMNS = list(TYPES)
GRAIN = "Grain: one row per New Zealand calendar day."
NZ = ZoneInfo("Pacific/Auckland")
# Written out, because Python's own day names follow the machine's language.
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
# The session time zones the crafted warehouse is built under, in this order. Under the first
# two, the last sync's day is the day before its New Zealand day. dbt gets each one in the TZ
# variable: test_the_tz_variable_sets_duckdbs_session_time_zone, in test_staging.py, shows
# DuckDB takes all three from there.
ZONES = ["UTC", "America/Los_Angeles", "Pacific/Auckland"]


def query(warehouse, sql):
    con = duckdb.connect(str(warehouse), read_only=True)
    rows = con.execute(sql).fetchall()
    con.close()
    return rows


def calendar(warehouse):
    """Every row of dim_date, oldest day first."""
    return query(warehouse, f"select {', '.join(COLUMNS)} from marts.dim_date order by all")


def instant(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def nz_day(moment):
    """The New Zealand calendar day of an instant, by Python's time zone data."""
    return moment.astimezone(NZ).date()


def utc_day(moment):
    return moment.astimezone(ZoneInfo("UTC")).date()


def days_from(first, last):
    """Every day from `first` to `last`, both included, counted in Python."""
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def expected_row(day):
    """One day's row, worked out with Python's datetime and nothing from the model."""
    return (
        day,
        day - timedelta(days=day.weekday()),
        f"{day.year:04d}-{day.month:02d}",
        day.year,
        day.month,
        day.isoweekday(),
        DAY_NAMES[day.weekday()],
        day.weekday() >= 5,
    )


# The crafted rows. Every ID, name, URI and file name below is invented.

FIRST_SYNC = "crafted/dt=2026-12-27/010000.json"
MIDDLE_SYNC = "crafted/dt=2026-12-30/060000.json"
LAST_SYNC = "crafted/dt=2027-01-05/181500.json"
# Fetched after every other file, and holding no row that can be read as a play.
UNREADABLE_SYNC = "crafted/dt=2027-01-09/000000.json"
FETCHED_AT = {
    # The first sync ran the New Zealand day after the first play. It is user 2's only one.
    FIRST_SYNC: "2026-12-27T01:00:00Z",
    # The rest are user 1's.
    MIDDLE_SYNC: "2026-12-30T06:00:00Z",
    # 7:15 am on Wednesday 6 January in New Zealand, and still 5 January in UTC and in Los
    # Angeles. A week after the last play.
    LAST_SYNC: "2027-01-05T18:15:00Z",
    UNREADABLE_SYNC: "2027-01-09T00:00:00Z",
}
# 8:30 am on Saturday 26 December in New Zealand, and still 25 December in UTC. User 2's
# only play, and the first play of all.
FIRST_PLAY = "2026-12-25T19:30:00.000Z"
# Nothing on Sunday 27 or Monday 28 December. Then user 1's two plays: Tuesday, and
# Wednesday 30 December, the last play of all.
TUESDAY_PLAY = "2026-12-29T10:59:00.000Z"
LAST_PLAY = "2026-12-30T04:00:00.000Z"
# Each user's plays as (user_id, played_at), oldest first.
USER_2_PLAYS = [(2, FIRST_PLAY)]
USER_1_PLAYS = [(1, TUESDAY_PLAY), (1, LAST_PLAY)]

# What the crafted table should hold, written out by hand: Saturday 26 December 2026 to
# Wednesday 6 January 2027, twelve days.
CRAFTED_FIRST_DAY = date(2026, 12, 26)
CRAFTED_QUIET_DAYS = [date(2026, 12, 27), date(2026, 12, 28)]
CRAFTED_LAST_PLAY_DAY = date(2026, 12, 30)
CRAFTED_LAST_DAY = date(2027, 1, 6)
# Each user's own stretch, from their first play's day to their last sync's day. Neither is
# the whole table, and Monday 28 December is in neither: a calendar made from one user's
# rows, or from each user's stretch on its own, would not be the table above.
USER_2_STRETCH = (date(2026, 12, 26), date(2026, 12, 27))
USER_1_STRETCH = (date(2026, 12, 29), date(2027, 1, 6))
# Rows of it, written out by hand too: date_day, week_start, year_month, year, month,
# day_of_week, day_name, is_weekend.
NAMED_DAYS = [
    # The first day. Its week started on a Monday the table doesn't hold.
    (date(2026, 12, 26), date(2026, 12, 21), "2026-12", 2026, 12, 6, "Saturday", True),
    (date(2026, 12, 27), date(2026, 12, 21), "2026-12", 2026, 12, 7, "Sunday", True),
    # One whole week, Monday to Sunday, that starts in one year and ends in the next.
    (date(2026, 12, 28), date(2026, 12, 28), "2026-12", 2026, 12, 1, "Monday", False),
    (date(2026, 12, 29), date(2026, 12, 28), "2026-12", 2026, 12, 2, "Tuesday", False),
    (date(2026, 12, 30), date(2026, 12, 28), "2026-12", 2026, 12, 3, "Wednesday", False),
    (date(2026, 12, 31), date(2026, 12, 28), "2026-12", 2026, 12, 4, "Thursday", False),
    # New Year's Day: its own month and year, and a week that started in the old ones.
    (date(2027, 1, 1), date(2026, 12, 28), "2027-01", 2027, 1, 5, "Friday", False),
    (date(2027, 1, 2), date(2026, 12, 28), "2027-01", 2027, 1, 6, "Saturday", True),
    (date(2027, 1, 3), date(2026, 12, 28), "2027-01", 2027, 1, 7, "Sunday", True),
    # The next week.
    (date(2027, 1, 4), date(2027, 1, 4), "2027-01", 2027, 1, 1, "Monday", False),
    (date(2027, 1, 5), date(2027, 1, 4), "2027-01", 2027, 1, 2, "Tuesday", False),
    (date(2027, 1, 6), date(2027, 1, 4), "2027-01", 2027, 1, 3, "Wednesday", False),
]


def track_body(track_id="track_invented"):
    """A track as the API sends it inside a play, with the fields the models read.

    The track and its album each have one artist, so the catalogue's tests pass.
    """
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
            "id": "album_invented",
            "images": [],
            "name": "Invented album",
            "release_date": "2020-05-17",
            "release_date_precision": "day",
            "total_tracks": 10,
            "uri": "spotify:album:album_invented",
        },
    }


def crafted_rows():
    """The rows as (user_id, source_file, position, item).

    A response is one user's: it holds that user's newest plays, newest first, and a play
    stays in every response after it. So user 1's last sync holds a copy of each of user
    1's plays, and the copy staging keeps of each one is fetched then.
    """
    rows = []

    def response(source_file, plays):
        for position, (user_id, played_at) in enumerate(reversed(plays)):
            item = {"track": track_body(), "played_at": played_at, "context": None}
            rows.append((user_id, source_file, position, item))

    response(FIRST_SYNC, USER_2_PLAYS)
    response(MIDDLE_SYNC, USER_1_PLAYS)
    response(LAST_SYNC, USER_1_PLAYS)
    # Fetched three days after the last sync above, with nothing staging can read as a play:
    # one row with no played_at, one with no track ID. stg_plays drops both, so this fetch
    # is not in it, and the table must not run on to its day.
    rows.append(
        (1, UNREADABLE_SYNC, 0, {"track": track_body(), "played_at": None, "context": None})
    )
    rows.append(
        (
            1,
            UNREADABLE_SYNC,
            1,
            {"track": track_body(None), "played_at": "2027-01-08T23:00:00.000Z", "context": None},
        )
    )
    return rows


def add_plays(con, rows):
    """Insert crafted rows into raw.plays_api, built the way the loader builds them."""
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


def calendar_or_nothing(warehouse):
    """The table's rows, or None if it is missing.

    A broken build must fail the tests that read it, each for its own reason, not stop the
    fixture: test_the_crafted_build_passes_every_test_under_each_time_zone says whether it
    passed.
    """
    try:
        return calendar(warehouse)
    except duckdb.Error:
        return None


@pytest.fixture(scope="module")
def crafted(built, tmp_path_factory):
    """The crafted warehouse, built three times over: once under each zone in ZONES."""
    work = tmp_path_factory.mktemp("crafted-dim-date")
    warehouse = work / "crafted.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute("delete from raw.plays_api")
    # The crafted rows are the API's alone. The fake export the copy came with is emptied
    # too, so stg_plays holds these plays and no others: tests/test_staging_union.py has
    # the two sources together.
    con.execute("delete from raw.plays_export")
    add_plays(con, crafted_rows())
    # The copy came with the fake week's calendar. Without it, a build that fails to make
    # the table leaves none, not November's.
    con.execute("drop table if exists marts.dim_date")
    con.close()
    raw_before = raw_snapshot(warehouse)

    builds = {}
    for zone in ZONES:
        result, target = run_dbt(work, warehouse, zone.lower().replace("/", "-"), time_zone=zone)
        builds[zone] = {
            "result": result,
            "target": target,
            "rows": calendar_or_nothing(warehouse),
        }
    return {
        "work": work,
        "warehouse": warehouse,
        "raw_before": raw_before,
        "builds": builds,
        # The rows the first build made, under UTC.
        "rows": builds["UTC"]["rows"],
    }


@pytest.fixture(scope="module")
def fake_week():
    """When the fake week's plays and fetches were, as the generator made them.

    `recorded` is when the fake export's music records say a play ended, oldest first.
    """
    responses = fake_api.build_responses(seed=1, days=7)
    played = sorted({instant(item["played_at"]) for _, r in responses for item in r["items"]})
    # Only a response with a play in it reaches stg_plays.
    fetched = sorted(fetched_at for fetched_at, r in responses if r["items"])
    assert len(played) > 50 and len(fetched) > 50
    recorded = sorted(
        fake_export.parse_ts(record["ts"])
        for _, records in fake_export.build_export(1, responses)
        for record in records
        # A podcast or an audiobook has no track URI and is in no model.
        if record["spotify_track_uri"] is not None
    )
    assert len(recorded) > 50
    return {"played": played, "fetched": fetched, "recorded": recorded}


def staged_days(warehouse):
    """The New Zealand days stg_plays has a play on."""
    return {row[0] for row in query(warehouse, "select distinct date_nz from staging.stg_plays")}


# AC1: one row for every New Zealand day from the first play's day to the last loaded sync's
# day. None missing, none outside, none twice.


def test_the_fake_calendar_is_exactly_the_days_from_the_first_play_to_the_last_sync(
    built, fake_week
):
    # The first play is the first of either source. Until the union it was the fake week's
    # own, on Monday 2 November 2026, and the calendar was that week's 7 days. The fake
    # export's first music record is years earlier, so the calendar starts there now.
    first = nz_day(min(fake_week["played"][0], fake_week["recorded"][0]))
    last = nz_day(fake_week["fetched"][-1])
    # The generator's week is Monday 2 to Sunday 8 November 2026, as New Zealand saw it.
    # In UTC it starts and ends a day earlier.
    assert nz_day(fake_week["played"][0]) == FAKE_WEEK_FIRST_DAY
    assert (first, last) == (FAKE_FIRST_DAY, FAKE_LAST_DAY)
    assert utc_day(fake_week["played"][0]) == date(2026, 11, 1)
    assert utc_day(fake_week["fetched"][-1]) == date(2026, 11, 7)

    days = [row[0] for row in calendar(built["warehouse"])]

    assert days == days_from(first, last)
    # 2,800 days, from 11 March 2019 to 8 November 2026, and the week is the last 7.
    assert len(days) == 2800
    assert days[-7:] == days_from(FAKE_WEEK_FIRST_DAY, FAKE_LAST_DAY)


def test_the_fake_calendar_starts_on_the_fake_exports_first_day_and_ends_where_it_did(
    built, fake_week
):
    # AC7. No new rule in the model: the first day is still the first play's, and the fake
    # export's first record is now the first play.
    days = [row[0] for row in calendar(built["warehouse"])]
    first_record = fake_week["recorded"][0]

    assert first_record < fake_week["played"][0]
    assert days[0] == nz_day(first_record) == FAKE_FIRST_DAY
    # That record ends after midnight in New Zealand: read in UTC its day is the day before.
    assert utc_day(first_record) == date(2019, 3, 10)
    # The last day is what it was: the day of the last sync, which only the API has. The
    # fake export stops before the fake week does, and no record of it has a fetch time.
    assert days[-1] == nz_day(fake_week["fetched"][-1]) == FAKE_LAST_DAY
    assert fake_week["recorded"][-1] < fake_week["played"][-1]
    assert query(
        built["warehouse"],
        "select count(*) from staging.stg_plays where fetched_at is null and source = 'api'",
    ) == [(0,)]
    assert (
        query(
            built["warehouse"],
            "select count(*) from staging.stg_plays where fetched_at is null",
        )[0][0]
        > 0
    )
    # The years between hold days with no play at all, and each still has its row.
    assert len(staged_days(built["warehouse"])) < len(days)
    assert staged_days(built["warehouse"]) <= set(days)


def test_the_crafted_calendar_is_exactly_the_days_from_first_play_to_last_sync_once_each(
    crafted,
):
    days = [row[0] for row in crafted["rows"]]
    assert days == days_from(CRAFTED_FIRST_DAY, CRAFTED_LAST_DAY)
    assert len(days) == len(set(days)) == 12
    # The dates written by hand above are the ones Python gives the crafted instants.
    assert nz_day(instant(FIRST_PLAY)) == CRAFTED_FIRST_DAY
    assert nz_day(instant(LAST_PLAY)) == CRAFTED_LAST_PLAY_DAY
    assert nz_day(instant(FETCHED_AT[LAST_SYNC])) == CRAFTED_LAST_DAY


def test_a_day_with_no_plays_between_two_days_with_plays_has_a_row(crafted):
    played_on = staged_days(crafted["warehouse"])
    # Saturday and Tuesday have plays, and the Sunday and Monday between them have none.
    before = CRAFTED_QUIET_DAYS[0] - timedelta(days=1)
    after = CRAFTED_QUIET_DAYS[-1] + timedelta(days=1)
    assert (before, after) == (date(2026, 12, 26), date(2026, 12, 29))
    assert before in played_on and after in played_on
    assert not played_on & set(CRAFTED_QUIET_DAYS)

    days = [row[0] for row in crafted["rows"]]

    for quiet in CRAFTED_QUIET_DAYS:
        assert days.count(quiet) == 1, quiet
    # Every day with a play is there too, so a fact's date_nz always finds its day.
    assert played_on <= set(days)
    assert played_on == {date(2026, 12, 26), date(2026, 12, 29), date(2026, 12, 30)}


def test_the_calendar_ends_on_the_last_syncs_day_when_that_is_after_the_last_play(crafted):
    played_on = staged_days(crafted["warehouse"])
    assert max(played_on) == CRAFTED_LAST_PLAY_DAY

    days = [row[0] for row in crafted["rows"]]

    # A week of days after the last play: each one a day the sync looked and found nothing.
    assert days[-1] == CRAFTED_LAST_DAY
    quiet_end = days_from(CRAFTED_LAST_PLAY_DAY + timedelta(days=1), CRAFTED_LAST_DAY)
    assert len(quiet_end) == 7
    assert days[-7:] == quiet_end


def test_the_calendar_starts_on_the_first_plays_new_zealand_day_not_its_utc_day(crafted):
    first_play = instant(FIRST_PLAY)
    assert utc_day(first_play) == date(2026, 12, 25)
    assert nz_day(first_play) == CRAFTED_FIRST_DAY == date(2026, 12, 26)

    days = [row[0] for row in crafted["rows"]]

    assert days[0] == CRAFTED_FIRST_DAY
    assert date(2026, 12, 25) not in days
    # Not the day of the first sync either, which ran the day after.
    assert nz_day(instant(FETCHED_AT[FIRST_SYNC])) == date(2026, 12, 27)


@pytest.mark.parametrize("zone", ZONES)
def test_the_calendar_ends_on_the_last_syncs_new_zealand_day_not_its_utc_day(crafted, zone):
    last_sync = instant(FETCHED_AT[LAST_SYNC])
    assert utc_day(last_sync) == date(2027, 1, 5)
    assert nz_day(last_sync) == CRAFTED_LAST_DAY == date(2027, 1, 6)

    days = [row[0] for row in crafted["builds"][zone]["rows"]]

    assert days[-1] == CRAFTED_LAST_DAY


def test_the_crafted_last_sync_is_a_day_earlier_in_the_session_time_zones_built_under(crafted):
    # What the table's last day would be if the model cast fetched_at with the session time
    # zone: wrong under UTC and Los Angeles, right only under Auckland. So the builds above
    # tell a model that names the zone from one that doesn't.
    found = {}
    for zone in ZONES:
        con = duckdb.connect(str(crafted["warehouse"]), read_only=True)
        con.execute(f"set TimeZone = '{zone}'")
        found[zone] = con.execute(
            "select cast(max(fetched_at) as date) from staging.stg_plays"
        ).fetchone()[0]
        con.close()
    assert found == {
        "UTC": date(2027, 1, 5),
        "America/Los_Angeles": date(2027, 1, 5),
        "Pacific/Auckland": date(2027, 1, 6),
    }


def test_a_fetch_with_no_readable_play_does_not_move_the_end(crafted):
    # The newest file in raw holds only rows stg_plays drops, so the model, which reads
    # stg_plays, never sees its fetch time.
    newest_in_raw = query(
        crafted["warehouse"], "select max(epoch_us(fetched_at)) from raw.plays_api"
    )[0][0]
    newest_in_staging = query(
        crafted["warehouse"], "select max(epoch_us(fetched_at)) from staging.stg_plays"
    )[0][0]
    epoch = instant("1970-01-01T00:00:00Z")
    assert newest_in_raw == (instant(FETCHED_AT[UNREADABLE_SYNC]) - epoch) // timedelta(
        microseconds=1
    )
    assert newest_in_staging == (instant(FETCHED_AT[LAST_SYNC]) - epoch) // timedelta(
        microseconds=1
    )

    days = [row[0] for row in crafted["rows"]]

    assert days[-1] == CRAFTED_LAST_DAY
    assert nz_day(instant(FETCHED_AT[UNREADABLE_SYNC])) not in days


def test_two_users_share_one_calendar(crafted):
    # Each user's own stretch, read from stg_plays: their first play's day, and the day of
    # their newest fetch, worked out in Python.
    epoch = instant("1970-01-01T00:00:00Z")
    stretches = {
        user_id: (first_day, nz_day(epoch + timedelta(microseconds=last_fetch)))
        for user_id, first_day, last_fetch in query(
            crafted["warehouse"],
            "select user_id, min(date_nz), max(epoch_us(fetched_at)) "
            "from staging.stg_plays group by user_id",
        )
    }
    assert stretches == {1: USER_1_STRETCH, 2: USER_2_STRETCH}
    # The first play is user 2's and the last sync is user 1's, so neither user's rows alone
    # give the table: without user 2 it starts three days late, and without user 1 it ends
    # ten days early.
    assert USER_2_STRETCH[0] < USER_1_STRETCH[0]
    assert USER_2_STRETCH[1] < USER_1_STRETCH[1]

    days = [row[0] for row in crafted["rows"]]

    # One calendar for everyone: from the earliest first play of any user to the newest
    # sync of any user.
    assert days[0] == USER_2_STRETCH[0] == date(2026, 12, 26)
    assert days[-1] == USER_1_STRETCH[1] == date(2027, 1, 6)
    assert days == days_from(USER_2_STRETCH[0], USER_1_STRETCH[1])
    assert days != days_from(*USER_1_STRETCH)
    assert days != days_from(*USER_2_STRETCH)
    # Monday 28 December is in neither user's own stretch, and it is there, once: the table
    # is not the two stretches put together either.
    in_a_stretch = {*days_from(*USER_1_STRETCH), *days_from(*USER_2_STRETCH)}
    assert set(days) - in_a_stretch == {date(2026, 12, 28)}
    assert days.count(date(2026, 12, 28)) == 1
    assert len(days) == len(set(days)) == 12


def test_with_no_plays_at_all_the_build_passes_and_dim_date_is_empty(built, tmp_path):
    warehouse = tmp_path / "no-plays.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute("delete from raw.plays_api")
    # The crafted rows are the API's alone. The fake export the copy came with is emptied
    # too, so stg_plays holds these plays and no others: tests/test_staging_union.py has
    # the two sources together.
    con.execute("delete from raw.plays_export")
    con.close()

    result, target = run_dbt(tmp_path, warehouse, "no-plays", time_zone="UTC")

    assert result.returncode == 0, result.stdout
    assert not_passed(target) == {}
    assert statuses(target)[MODEL] == "success"
    assert query(warehouse, "select count(*) from staging.stg_plays") == [(0,)]
    # No first play, so no first day: the table is there, with its columns, and no rows.
    assert calendar(warehouse) == []
    described = query(warehouse, "describe marts.dim_date")
    assert {row[0]: row[1] for row in described} == TYPES


def test_a_last_sync_before_the_first_play_gives_no_rows_and_fails_only_the_facts_day_tests(
    built, tmp_path
):
    # It can't happen in real data: a play is fetched after it is played. Counting from a
    # later day down to an earlier one gives nothing, and the model itself has no error. The
    # play's day is then in no calendar, so the two foreign key tests from the facts to
    # dim_date fail, on purpose, and no other test fails. dbt doesn't build a model when a
    # test on the models it reads has failed, so mart_monthly_top, which reads fct_plays and
    # dim_date, is skipped, and its eight tests with it. Nothing else is skipped.
    # mart_track_first_play (phase 4) reads fct_plays and not dim_date, so no failed test
    # is on all it reads and it is built. Its row carries the play's day, so its own foreign
    # key to dim_date fails as the facts' two do, and its seven other tests pass.
    warehouse = tmp_path / "backwards.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute("delete from raw.plays_api")
    # The crafted rows are the API's alone. The fake export the copy came with is emptied
    # too, so stg_plays holds these plays and no others: tests/test_staging_union.py has
    # the two sources together.
    con.execute("delete from raw.plays_export")
    item = {"track": track_body(), "played_at": "2027-01-20T00:00:00.000Z", "context": None}
    add_plays(con, [(1, FIRST_SYNC, 0, item)])
    con.close()

    result, target = run_dbt(tmp_path, warehouse, "backwards", time_zone="UTC")

    assert statuses(target)[MODEL] == "success"
    assert query(warehouse, "select count(*) from staging.stg_plays") == [(1,)]
    assert calendar(warehouse) == []
    assert result.returncode != 0
    assert {uid.split(".")[2]: status for uid, status in not_passed(target).items()} == {
        "relationships_fct_plays_date_nz__date_day__ref_dim_date_": "fail",
        "relationships_fct_sessions_date_nz__date_day__ref_dim_date_": "fail",
        "mart_monthly_top": "skipped",
        "mart_monthly_top_key_is_unique": "skipped",
        "not_null_mart_monthly_top_plays": "skipped",
        "not_null_mart_monthly_top_rank": "skipped",
        "not_null_mart_monthly_top_track_id": "skipped",
        "not_null_mart_monthly_top_user_id": "skipped",
        "not_null_mart_monthly_top_year_month": "skipped",
        "relationships_mart_monthly_top_track_id__track_id__ref_dim_track_": "skipped",
        "assert_mart_monthly_top_plays_add_up_to_fct_plays": "skipped",
        "relationships_mart_track_first_play_first_played_date_nz__date_day__ref_dim_date_": (
            "fail"
        ),
    }
    assert statuses(target)["model.backtrack.mart_track_first_play"] == "success"
    assert query(warehouse, "select count(*) from marts.mart_track_first_play") == [(1,)]


# AC2: each day's week, month and weekday.


def test_every_fake_day_has_the_week_month_and_weekday_pythons_datetime_gives(built):
    rows = calendar(built["warehouse"])
    # 7 until the union: the fake export moved the first day back to 11 March 2019.
    assert len(rows) == 2800
    assert rows == [expected_row(row[0]) for row in rows]
    # The fake week is one whole week, and the calendar's last: it starts on its own
    # Monday and ends on its Sunday.
    week = rows[-7:]
    assert {row[1] for row in week} == {date(2026, 11, 2)}
    assert [row[5] for row in week] == [1, 2, 3, 4, 5, 6, 7]
    assert [row[6] for row in week] == DAY_NAMES


def test_year_month_is_2026_11_for_a_november_day(built):
    row = query(
        built["warehouse"],
        "select year_month, year, month from marts.dim_date where date_day = date '2026-11-05'",
    )
    assert row == [("2026-11", 2026, 11)]


def test_every_crafted_day_has_the_week_month_and_weekday_pythons_datetime_gives(crafted):
    rows = crafted["rows"]
    assert len(rows) == 12
    assert rows == [expected_row(row[0]) for row in rows]


def test_the_days_around_the_year_end_are_as_written_out_by_hand(crafted):
    assert crafted["rows"] == NAMED_DAYS
    # And the rows written by hand agree with Python's datetime, so neither is a typo.
    assert [expected_row(row[0]) for row in NAMED_DAYS] == NAMED_DAYS


def row_for(crafted, day):
    (row,) = [row for row in crafted["rows"] if row[0] == day]
    return dict(zip(COLUMNS, row, strict=True))


def test_week_start_is_the_monday_and_a_monday_is_its_own_week_start(crafted):
    monday = row_for(crafted, date(2026, 12, 28))
    assert date(2026, 12, 28).weekday() == 0
    assert monday["week_start"] == monday["date_day"]
    assert (monday["day_of_week"], monday["day_name"]) == (1, "Monday")
    for row in crafted["rows"]:
        week_start = row[1]
        assert week_start.weekday() == 0, row
        assert 0 <= (row[0] - week_start).days <= 6, row
    # A week_start is a Monday even when the table has no row for it.
    assert row_for(crafted, CRAFTED_FIRST_DAY)["week_start"] == date(2026, 12, 21)
    assert date(2026, 12, 21) not in [row[0] for row in crafted["rows"]]


def test_a_sunday_is_day_7_and_ends_the_week_its_monday_started(crafted):
    sunday = row_for(crafted, date(2027, 1, 3))
    assert date(2027, 1, 3).isoweekday() == 7
    assert (sunday["day_of_week"], sunday["day_name"]) == (7, "Sunday")
    assert sunday["week_start"] == date(2026, 12, 28)
    # The day after starts a new week.
    assert row_for(crafted, date(2027, 1, 4))["week_start"] == date(2027, 1, 4)


def test_a_week_over_the_year_end_keeps_each_days_own_month_and_year(crafted):
    week = [row for row in crafted["rows"] if row[1] == date(2026, 12, 28)]
    assert [row[0] for row in week] == days_from(date(2026, 12, 28), date(2027, 1, 3))
    assert [(row[2], row[3], row[4]) for row in week] == [
        ("2026-12", 2026, 12),
        ("2026-12", 2026, 12),
        ("2026-12", 2026, 12),
        ("2026-12", 2026, 12),
        ("2027-01", 2027, 1),
        ("2027-01", 2027, 1),
        ("2027-01", 2027, 1),
    ]
    # New Year's Day is in January 2027, in a week that started in December 2026.
    new_year = row_for(crafted, date(2027, 1, 1))
    assert (new_year["week_start"].year, new_year["week_start"].month) == (2026, 12)
    assert (new_year["year"], new_year["month"], new_year["year_month"]) == (2027, 1, "2027-01")


def test_is_weekend_is_true_on_saturday_and_sunday_only(built, crafted):
    for rows in (calendar(built["warehouse"]), crafted["rows"]):
        weekend = {row[6] for row in rows if row[7] is True}
        weekdays = {row[6] for row in rows if row[7] is False}
        assert weekend == {"Saturday", "Sunday"}
        assert weekdays == {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday"}
        assert all(row[7] is not None for row in rows)
    saturday = row_for(crafted, date(2027, 1, 2))
    assert (saturday["day_of_week"], saturday["day_name"], saturday["is_weekend"]) == (
        6,
        "Saturday",
        True,
    )
    friday = row_for(crafted, date(2027, 1, 1))
    assert (friday["day_of_week"], friday["is_weekend"]) == (5, False)


# AC3: the session time zone changes nothing.


def test_the_crafted_build_passes_every_test_under_each_time_zone(crafted):
    for zone, build in crafted["builds"].items():
        assert build["result"].returncode == 0, build["result"].stdout
        assert not_passed(build["target"]) == {}, zone
        assert statuses(build["target"])[MODEL] == "success", zone
        assert "WARN=0" in build["result"].stdout, zone
        assert "WARNING" not in build["result"].stdout, zone


def test_the_table_is_the_same_under_utc_los_angeles_and_auckland(crafted):
    under_utc = crafted["builds"]["UTC"]["rows"]
    assert under_utc
    for zone in ZONES:
        assert crafted["builds"][zone]["rows"] == under_utc, zone


@pytest.mark.parametrize("zone", ZONES)
def test_a_play_in_the_new_zealand_morning_of_the_first_day_is_inside_the_table(crafted, zone):
    first_play = instant(FIRST_PLAY)
    assert first_play.astimezone(NZ).hour == 8
    (staged,) = query(
        crafted["warehouse"],
        "select date_nz from staging.stg_plays "
        f"where epoch_us(played_at) = epoch_us(timestamptz '{FIRST_PLAY}')",
    )
    assert staged[0] == nz_day(first_play)

    days = [row[0] for row in crafted["builds"][zone]["rows"]]

    assert staged[0] in days
    assert staged[0] == days[0]


def test_every_plays_day_is_in_the_table(built, crafted):
    # What the facts' foreign keys lean on: no play's date_nz is outside the calendar.
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        outside = query(
            warehouse,
            "select date_nz from staging.stg_plays "
            "where date_nz not in (select date_day from marts.dim_date)",
        )
        assert outside == []


def run_model_on(first_day, last_fetch, zone):
    """The model's own query on a one-row stand-in for stg_plays, under one session zone.

    ref() is swapped for the stand-in's name, so no dbt run is needed: a stretch too long
    for a crafted warehouse costs nothing here.
    """
    text = (TRANSFORM / "models" / "marts" / "dim_date.sql").read_text()
    assert text.count("{{") == 1
    sql = text.replace("{{ ref('stg_plays') }}", "stg_plays_stand_in")
    assert "{{" not in sql
    con = duckdb.connect()
    con.execute(f"set TimeZone = '{zone}'")
    con.execute("create table stg_plays_stand_in (date_nz date, fetched_at timestamptz)")
    con.execute(
        "insert into stg_plays_stand_in values (?, cast(? as timestamptz))",
        [first_day, last_fetch],
    )
    rows = con.execute(f"{sql} order by date_day").fetchall()
    con.close()
    return rows


# The three zones the crafted warehouse is built under, and the two furthest from UTC.
MANY_ZONES = [*ZONES, "Pacific/Kiritimati", "Pacific/Pago_Pago"]


@pytest.mark.parametrize("zone", MANY_ZONES)
def test_a_year_over_daylight_saving_changes_and_a_leap_day_is_right_under_any_zone(zone):
    # 20 September 2027 to 10 November 2028: the clocks change three times in New Zealand
    # and three times in Los Angeles, and 2028 is a leap year. Every day must still come
    # out once, with its own week and weekday, whichever zone the session is in.
    first = date(2027, 9, 20)
    last_fetch = "2028-11-09T19:00:00Z"
    last = date(2028, 11, 10)
    assert nz_day(instant(last_fetch)) == last
    assert utc_day(instant(last_fetch)) == date(2028, 11, 9)

    rows = run_model_on(first, last_fetch, zone)

    assert [row[0] for row in rows] == days_from(first, last)
    assert rows == [expected_row(row[0]) for row in rows]
    assert len(rows) == 418
    assert date(2028, 2, 29) in [row[0] for row in rows]


@pytest.mark.parametrize("zone", MANY_ZONES)
@pytest.mark.parametrize(
    ("last_fetch", "last"),
    [
        # 11:30 UTC is half past midnight the next day in New Zealand's summer (UTC+13)...
        ("2027-01-05T11:30:00Z", date(2027, 1, 6)),
        # ...and half past eleven at night the same day in its winter (UTC+12).
        ("2027-07-05T11:30:00Z", date(2027, 7, 5)),
        # 12:30 UTC is the next day in both.
        ("2027-07-05T12:30:00Z", date(2027, 7, 6)),
    ],
)
def test_the_last_syncs_day_follows_new_zealands_daylight_saving(zone, last_fetch, last):
    assert nz_day(instant(last_fetch)) == last
    first = last - timedelta(days=3)

    rows = run_model_on(first, last_fetch, zone)

    assert [row[0] for row in rows] == days_from(first, last)


def split_sql(text):
    """SQL without its comments, in lower case, and its comments on their own.

    In the SQL, runs of white space become one space, and any before a `(` is dropped, so
    `now ()` reads as `now()`.
    """
    lines = text.splitlines()
    code = " ".join(line.partition("--")[0] for line in lines).lower()
    comments = " ".join(line.partition("--")[2].strip() for line in lines if "--" in line)
    return re.sub(r"\s+\(", "(", " ".join(code.split())), " ".join(comments.split())


def model_sql():
    return split_sql((TRANSFORM / "models" / "marts" / "dim_date.sql").read_text())


# Every way DuckDB has to ask what the time is, or what zone the session is in.
CLOCKS = (
    "current_date",
    "current_timestamp",
    "current_time",
    "current_localtime",
    "current_localtimestamp",
    "localtime",
    "localtimestamp",
    "now(",
    "today(",
    "get_current_",
    "transaction_timestamp",
    "current_setting",
    # DuckDB takes the setting spelt as one word or as two.
    "set timezone",
    "set time zone",
)


def test_the_clock_check_reads_a_call_however_it_is_spaced():
    code, comments = split_sql(
        "select\n"
        "    now  ()  as a, -- today() in a comment\n"
        "    Current_LocalTimestamp\n"
        "    ( ) as b"
    )
    assert code == "select now() as a, current_localtimestamp( ) as b"
    assert comments == "today() in a comment"
    assert [clock for clock in CLOCKS if clock in code] == [
        "current_localtime",
        "current_localtimestamp",
        "localtime",
        "localtimestamp",
        "now(",
    ]


@pytest.mark.parametrize(
    "setting",
    [
        "set timezone = 'UTC'",
        "SET TimeZone to 'UTC'",
        "set time zone 'UTC'",
        "Set  Time\nZone 'UTC'",
    ],
)
def test_the_clock_check_reads_the_time_zone_setting_however_it_is_spelt(setting):
    code, _ = split_sql(f"{{{{ config(pre_hook=\"{setting}\") }}}}\nselect 1 as a")
    assert [clock for clock in CLOCKS if clock in code] in (["set timezone"], ["set time zone"])


def test_the_model_names_the_zone_and_never_asks_what_day_it_is():
    code, _ = model_sql()
    # The last sync's day is worked out with the zone named, as date_nz is in stg_plays.
    assert "max(fetched_at) at time zone 'pacific/auckland'" in code
    assert "min(date_nz)" in code
    # Nothing reads the clock, so the table is the same whenever it is built, and nothing
    # reads or sets the session's time zone.
    for clock in CLOCKS:
        assert clock not in code, clock
    # The days are counted with range(), not read from the plays or from a package.
    assert "range(" in code
    assert "dbt_utils" not in code


def test_the_model_says_what_its_last_day_leans_on_and_what_the_export_changed():
    # Until the union the model said "Phase 3 has to revisit this" and "export plays have
    # no fetch time". Phase 3 did (ADR 0032), so it now says what was found: the rule
    # stands, why it stands, and the one limit that comes with it.
    _, comments = model_sql()
    for said in (
        "the newest play's kept copy comes from the newest response",
        "the last sync's time",
        # The one case that fact leaves out, which the crafted unreadable file is.
        "a last response with no readable play",
        "the table ends at the sync before it",
        "The export joined in phase 3 (ADR 0032) and the rule stayed as it was",
        "A play only the export has carries no fetch time",
        "A play both sources have keeps the API's fetch time in stg_plays",
        "a warehouse with export plays and no API play at all has no last day",
    ):
        assert said in comments, said
    assert "has to revisit" not in comments


def test_the_model_and_its_description_say_when_a_days_zero_can_be_trusted(built):
    # A day with no plays shows as zero. That is only as true as the sync is complete, and
    # neither place may say more than that.
    _, comments = model_sql()
    for said in (
        "That zero is true as long as the sync kept up",
        "a response holds the last 50 plays",
        "more than 50 plays between two syncs loses some",
    ):
        assert said in comments, said
        assert said in description(built), said
    for overstated in ("true zero", "a day the sync looked at"):
        assert overstated not in comments, overstated
        assert overstated not in description(built), overstated


# AC4: a table in `marts`, with exactly these columns, and a tested key.


def test_dim_date_is_a_table_in_the_marts_schema(built):
    assert built["result"].returncode == 0, built["result"].stdout
    found = query(
        built["warehouse"],
        "select table_schema, table_name, table_type from information_schema.tables "
        "where table_name = 'dim_date'",
    )
    assert found == [("marts", "dim_date", "BASE TABLE")]
    node = manifest(built["target"])["nodes"][MODEL]
    assert node["config"]["materialized"] == "table"
    assert node["schema"] == "marts"
    assert statuses(built["target"])[MODEL] == "success"


def test_dim_date_has_exactly_its_eight_columns_and_no_user_id(built):
    actual = [row[0] for row in query(built["warehouse"], "describe marts.dim_date")]
    assert actual == COLUMNS
    assert len(actual) == 8
    assert "user_id" not in actual


def test_date_day_and_week_start_are_dates_and_the_numbers_are_integers(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        described = query(warehouse, "describe marts.dim_date")
        assert {row[0]: row[1] for row in described} == TYPES
    # A date, not a timestamp at midnight: Python reads it back as a date.
    for row in crafted["rows"]:
        assert type(row[0]) is date and type(row[1]) is date, row


def attached(target):
    """The generic tests written under dim_date in the .yml, as (kind, column)."""
    return sorted(
        (node["test_metadata"]["name"], node["test_metadata"]["kwargs"]["column_name"])
        for node in manifest(target)["nodes"].values()
        if node["resource_type"] == "test" and node.get("attached_node") == MODEL
    )


def test_date_day_has_unique_and_not_null_and_dim_date_has_no_other_test(built):
    assert attached(built["target"]) == [("not_null", "date_day"), ("unique", "date_day")]
    nodes = manifest(built["target"])["nodes"]
    found = statuses(built["target"])
    reading = [
        node
        for node in nodes.values()
        if node["resource_type"] == "test" and MODEL in node["depends_on"]["nodes"]
    ]
    ours = [node for node in reading if node.get("attached_node") == MODEL]
    # Two tests are the table's own, both dbt's, both written under date_day, and both pass.
    assert len(ours) == 2
    for node in ours:
        assert node["test_metadata"].get("namespace") is None
        assert node["column_name"] == "date_day"
        assert node["config"]["severity"].lower() == "error"
        assert found[node["unique_id"]] == "pass", node["unique_id"]
    # The only other tests that read it are foreign keys: the two facts', each written under
    # the fact's own date_nz, and since phase 4 mart_track_first_play's, written under its
    # first_played_date_nz. Each points at date_day. mart_sync_days reads the table too and
    # has no such test: its days run on to the day of the load, past this table's last.
    theirs = [node for node in reading if node.get("attached_node") != MODEL]
    assert sorted((node["attached_node"], node["column_name"]) for node in theirs) == [
        ("model.backtrack.fct_plays", "date_nz"),
        ("model.backtrack.fct_sessions", "date_nz"),
        ("model.backtrack.mart_track_first_play", "first_played_date_nz"),
    ]
    for node in theirs:
        assert node["test_metadata"]["name"] == "relationships"
        assert node["test_metadata"]["kwargs"]["field"] == "date_day"
        assert found[node["unique_id"]] == "pass", node["unique_id"]


def test_dim_date_reads_stg_plays_with_ref_and_nothing_else(built):
    node = manifest(built["target"])["nodes"][MODEL]
    assert node["depends_on"]["nodes"] == ["model.backtrack.stg_plays"]
    assert node["sources"] == []


# AC5: the model and every column are described, and the description states the grain.


def description(built):
    return " ".join(manifest(built["target"])["nodes"][MODEL]["description"].split())


def test_dim_date_and_every_column_has_a_description(built):
    node = manifest(built["target"])["nodes"][MODEL]
    assert node["description"].strip()
    # Every column the table has is documented, in the table's own order, and no other.
    assert list(node["columns"]) == COLUMNS
    for name, column in node["columns"].items():
        assert column["description"].strip(), name


def test_dim_dates_description_states_its_grain_and_where_it_starts_and_ends(built):
    said = description(built)
    assert said.startswith(GRAIN), said
    for part in (
        "`date_day`",
        "It starts on the day of the first play",
        "ends on the day of the last sync that was loaded",
        "a day with no plays has a row and shows as zero",
        "the quiet days after the last play are there too",
        "`stg_plays`",
    ):
        assert part in said, part


def test_the_column_descriptions_say_how_the_week_and_the_weekday_are_counted(built):
    columns = manifest(built["target"])["nodes"][MODEL]["columns"]
    said = {name: " ".join(column["description"].split()) for name, column in columns.items()}
    assert "Monday" in said["week_start"]
    assert "1 for Monday" in said["day_of_week"] and "7 for Sunday" in said["day_of_week"]
    assert "`2026-11`" in said["year_month"]
    assert "Saturday" in said["is_weekend"] and "Sunday" in said["is_weekend"]
    assert "English" in said["day_name"]


def test_the_marts_file_no_longer_says_it_holds_only_the_catalogues_five():
    text = (TRANSFORM / "models" / "marts" / "_marts.yml").read_text()
    header = text.partition("version: 2")[0]
    assert "So far these are the catalogue's five:" not in header
    assert "dim_date" in header


# AC6: building again gives the same rows, and `make all` twice in a row passes.


def test_building_again_gives_the_same_rows(crafted):
    # Each build ran over the one before's table.
    first = crafted["builds"][ZONES[0]]["rows"]
    assert first
    for zone in ZONES[1:]:
        assert crafted["builds"][zone]["rows"] == first, zone


def test_the_build_leaves_the_raw_tables_rows_unchanged(crafted):
    assert set(crafted["raw_before"]) == RAW_TABLES
    assert raw_snapshot(crafted["warehouse"]) == crafted["raw_before"]


def test_make_all_twice_passes_and_dim_date_runs_on_to_the_second_loads_last_sync(tmp_path):
    project_copy(tmp_path)
    for target in ("fake", "all"):
        result = run_make(tmp_path, target)
        assert result.returncode == 0, result.stdout + result.stderr
    warehouse = tmp_path / "data" / "fake" / "listening.duckdb"
    first = calendar(warehouse)
    # The first day was 2 November 2026 until the union: `make fake` writes a fake export
    # too, and the calendar now starts on its first day (ADR 0032).
    assert [row[0] for row in first] == days_from(FAKE_FIRST_DAY, FAKE_LAST_DAY)

    # The same again: the load replaces the raw tables while the table exists, and the same
    # raw rows give the same table.
    result = run_make(tmp_path, "all")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not_passed(tmp_path / "transform" / "target") == {}
    assert calendar(warehouse) == first

    # One more response lands in the fake raw zone, fetched 30 days after the first, at 1 pm
    # on 1 December in New Zealand. Its one play is three days old. The table is rebuilt
    # whole, so it now runs on to the day of that sync, over three weeks with no plays.
    fetched_at = fake_api.FIRST_FETCH + timedelta(days=30)
    new_play = {
        "played_at": fetched_at - timedelta(days=3),
        "track": track_body("track_second_load"),
        "context": None,
    }
    assert nz_day(new_play["played_at"]) == date(2026, 11, 28)
    assert nz_day(fetched_at) == date(2026, 12, 1)
    fake_api.write_responses(
        tmp_path / "data" / "fake" / "raw",
        [(fetched_at, fake_api.build_response([new_play], fetched_at))],
    )
    result = run_make(tmp_path, "all")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not_passed(tmp_path / "transform" / "target") == {}
    assert statuses(tmp_path / "transform" / "target")[MODEL] == "success"
    second = calendar(warehouse)
    assert [row[0] for row in second] == days_from(FAKE_FIRST_DAY, date(2026, 12, 1))
    # 30 days from 2 November until the union. From the fake export's first day it is
    # 2,823: the 2,800 there were and the 23 days the new sync adds.
    assert len(second) == 2823
    assert [row[0] for row in second[-30:]] == days_from(date(2026, 11, 2), date(2026, 12, 1))
    assert second == [expected_row(row[0]) for row in second]
    # Nothing the first load built is gone or changed.
    assert second[: len(first)] == first
    assert duckdb_files_under(tmp_path) == {warehouse}
