"""Each song's first play: `mart_track_first_play`, a table in schema `marts` with one row
per user and track that has a counted play.

`first_played_at` is the earliest `played_at` among the pair's counted rows of `fct_plays`:
the rows where `is_counted` is true (pick 3 of ADR 0032). `first_played_date_nz` is the
`date_nz` of that same play, carried from `fct_plays` and never worked out again. A track
whose plays were all skipped or short has no row (ADR 0035).

Two warehouses are read here, both in temp folders and neither with a real play in it:

- the fake data (`built`, from conftest.py). It has one user, plays of both sources, and
  plays that don't count.
- a crafted one (`crafted`): a copy of the fake warehouse whose raw.plays_api and
  raw.plays_export are emptied and filled with invented plays of two users, built under
  three session time zones. Every play is labelled, by hand, with whether it counts, and
  the whole table is written out by hand.

What the table should hold is worked out here in Python, never with the model's own SQL.
The model's own SQL is run too, changed in each way the criteria name, to show that the
crafted plays tell the right table from each wrong one.
"""

import json
import shutil

import duckdb
import pytest
from dbt_runs import RAW_TABLES, TRANSFORM, manifest, not_passed, raw_snapshot, run_dbt, statuses
from fake_union import expected_first_plays

# The check that a model never asks the time or the zone is test_marts_dim_date.py's.
from test_marts_dim_date import CLOCKS, split_sql

# How the sessions' tests write crafted plays, run one dbt test on a changed table, run a
# singular test's own query on stand-in tables and find a part of a time worked out.
from test_marts_sessions import (
    add_plays,
    failed_tests,
    micros,
    nz_day,
    parts_of_a_time,
    query,
    run_dbt_test,
    run_singular_test,
    track_body,
    utc_day,
)

# A record as the cleaned export holds it is test_staging_union.py's.
from test_staging_union import export_record

MODEL = "mart_track_first_play"
MODEL_ID = f"model.backtrack.{MODEL}"
FACT_ID = "model.backtrack.fct_plays"
# The model's columns in order, with DuckDB's types.
TYPES = {
    "user_id": "INTEGER",
    "track_id": "VARCHAR",
    "first_played_at": "TIMESTAMP WITH TIME ZONE",
    "first_played_date_nz": "DATE",
}
# The one expression the two-column key is tested with.
KEY_EXPRESSION = "cast(user_id as varchar) || '|' || track_id"
KEY_TEST = "mart_track_first_play_key_is_unique"
FIRST_PLAY_TEST = "assert_mart_track_first_play_is_the_first_counted_play"
TRACK_TEST = "relationships_mart_track_first_play_track_id__track_id__ref_dim_track_"
DAY_TEST = "relationships_mart_track_first_play_first_played_date_nz__date_day__ref_dim_date_"
# Every test that reads the mart, as dbt names it: seven written under it in the .yml and
# the singular test.
MART_TESTS = [
    KEY_TEST,
    "not_null_mart_track_first_play_first_played_at",
    "not_null_mart_track_first_play_first_played_date_nz",
    "not_null_mart_track_first_play_track_id",
    "not_null_mart_track_first_play_user_id",
    DAY_TEST,
    TRACK_TEST,
    FIRST_PLAY_TEST,
]
ZONES = ["UTC", "America/Los_Angeles", "Pacific/Auckland"]


def first_plays(warehouse, zone="UTC"):
    """Every row of marts.mart_track_first_play, sorted.

    The instant is read as whole microseconds and the day as text, so no row depends on the
    zone the test reads it in.
    """
    rows = query(
        warehouse,
        "select user_id, track_id, epoch_us(first_played_at), first_played_date_nz "
        f"from marts.{MODEL} order by all",
        zone,
    )
    return [(user_id, track_id, at, day.isoformat()) for user_id, track_id, at, day in rows]


def fact_plays(warehouse):
    """Every row of fct_plays as (user_id, played_at, track_id, date_nz, is_counted)."""
    rows = query(
        warehouse,
        "select user_id, epoch_us(played_at), track_id, date_nz, is_counted "
        "from marts.fct_plays order by all",
    )
    return [(user, at, track, day.isoformat(), counted) for user, at, track, day, counted in rows]


def mart_in_python(plays, counted_only=True, latest=False):
    """The table for plays given as (user_id, played_at, track_id, date_nz, is_counted), sorted.

    A pair's first play is its counted play with the lowest played_at, and the day is that
    play's own. `counted_only=False` and `latest=True` give the two wrong tables the criteria
    name: the first row of any kind, and the last play.
    """
    picked = {}
    for user_id, played_at, track_id, day, counted in plays:
        if counted_only and not counted:
            continue
        key = (user_id, track_id)
        better = (
            key not in picked
            or (played_at > picked[key][0] if latest else played_at < picked[key][0])
        )
        if better:
            picked[key] = (played_at, day)
    return sorted((user_id, track_id, *picked[(user_id, track_id)]) for user_id, track_id in picked)


# The crafted rows. Every ID, name and file name below is invented.

# Each play as (user_id, source, when it ended, track_id, ms_played, skipped, whether it
# counts). An API play has no listen time and always counts. A play of the export counts
# when it ran 30 seconds or more and was not skipped (ADR 0032). The last column is written
# by hand: the tests hold fct_plays, and then the mart, to it. No API play is within minutes
# of a record of its track, so each is a row of its own: test_staging_union.py has the match.
CRAFTED_PLAYS = [
    # The track's earliest row is a two-second skip. Its first play is the later record,
    # which counts, and not the API play after that.
    (1, "export", "2029-01-10T02:00:00Z", "track_skip_first", 2_000, True, False),
    (1, "export", "2029-01-12T03:00:00Z", "track_skip_first", 200_000, False, True),
    (1, "api", "2029-01-14T04:00:00.250Z", "track_skip_first", None, None, True),
    # User 2 only ever skipped that track: no row for user 2, though user 1 has one.
    (2, "export", "2029-01-13T09:00:00Z", "track_skip_first", 1_000, True, False),
    # The earliest row is a millisecond short of 30 seconds, and was not skipped. The first
    # play is the API's, to the millisecond, and a record that counts comes after it.
    (1, "export", "2029-01-10T02:10:00Z", "track_short_first", 29_999, False, False),
    (1, "api", "2029-01-13T05:00:00.750Z", "track_short_first", None, None, True),
    (1, "export", "2029-01-20T05:00:00Z", "track_short_first", 180_000, False, True),
    # The earliest row ran long and was skipped. The first play ran exactly 30 seconds.
    (1, "export", "2029-01-10T02:20:00Z", "track_long_skip", 150_000, True, False),
    (1, "export", "2029-01-11T02:20:00Z", "track_long_skip", 30_000, False, True),
    # Only rows that don't count: a skip, a short play and a long skip. No row at all.
    (1, "export", "2029-01-10T02:30:00Z", "track_never_counted", 1_500, True, False),
    (1, "export", "2029-01-11T02:30:00Z", "track_never_counted", 29_000, False, False),
    (1, "export", "2029-01-12T02:30:00Z", "track_never_counted", 240_000, True, False),
    # Summer, when New Zealand is 13 hours ahead of UTC. 19:30 UTC on 15 January is half
    # past eight in the morning of 16 January there: the first play's day is the 16th,
    # though its UTC day, and its day in Los Angeles, is the 15th.
    (1, "api", "2029-01-15T19:30:00.000Z", "track_morning", None, None, True),
    (1, "api", "2029-01-18T02:00:00.000Z", "track_morning", None, None, True),
    # A skip at five to midnight on 31 January in New Zealand, then the first play at five
    # past: 1 February there, and still 31 January in UTC.
    (1, "export", "2029-01-31T10:55:00Z", "track_midnight", 4_000, True, False),
    (1, "export", "2029-01-31T11:05:00Z", "track_midnight", 210_000, False, True),
    # Winter, when New Zealand is 12 hours ahead. 11:30 UTC on 30 June is half past eleven
    # at night there, still June: a model that always added 13 hours would say 1 July.
    (1, "api", "2029-06-30T11:30:00.000Z", "track_winter", None, None, True),
    (1, "api", "2029-07-01T12:30:00.000Z", "track_winter", None, None, True),
    # One track, two users. The track's earliest row of all is user 2's skip. User 1's first
    # play is before user 2's, and user 1's last play is after it, so each user's row has
    # that user's own time whichever way the two are mixed up.
    (2, "export", "2029-01-09T01:00:00Z", "track_shared", 3_000, True, False),
    (1, "api", "2029-01-12T06:00:00.000Z", "track_shared", None, None, True),
    (2, "api", "2029-01-16T07:00:00.500Z", "track_shared", None, None, True),
    (1, "api", "2029-01-17T06:00:00.000Z", "track_shared", None, None, True),
    # A track only user 2 has, from the export alone.
    (2, "export", "2029-01-11T08:00:00Z", "track_user_2_only", 200_000, False, True),
]

# The whole table the crafted plays should give, written out by hand:
# (user_id, track_id, first_played_at, first_played_date_nz), sorted.
EXPECTED_AS_TEXT = [
    (1, "track_long_skip", "2029-01-11T02:20:00.000Z", "2029-01-11"),
    (1, "track_midnight", "2029-01-31T11:05:00.000Z", "2029-02-01"),
    (1, "track_morning", "2029-01-15T19:30:00.000Z", "2029-01-16"),
    (1, "track_shared", "2029-01-12T06:00:00.000Z", "2029-01-12"),
    (1, "track_short_first", "2029-01-13T05:00:00.750Z", "2029-01-13"),
    (1, "track_skip_first", "2029-01-12T03:00:00.000Z", "2029-01-12"),
    (1, "track_winter", "2029-06-30T11:30:00.000Z", "2029-06-30"),
    (2, "track_shared", "2029-01-16T07:00:00.500Z", "2029-01-16"),
    (2, "track_user_2_only", "2029-01-11T08:00:00.000Z", "2029-01-11"),
]
# The same rows as the tests read them: the instant as whole microseconds.
EXPECTED = [(user_id, track_id, micros(at), day) for user_id, track_id, at, day in EXPECTED_AS_TEXT]

# One response file per user, each fetched after all of that user's plays, and one export.
SYNC_OF = {
    1: "crafted/dt=2029-07-03/000000_user_1.json",
    2: "crafted/dt=2029-07-03/000000_user_2.json",
}
FETCHED_AT = "2029-07-03T00:00:00Z"
EXPORT_FILE = "crafted/delivered=2029-07-02/Streaming_History_Audio_2029.json"
DELIVERED = "2029-07-02"


def labelled_plays():
    """The crafted plays as fact_plays reads them, with the day by Python's time zone data."""
    return sorted(
        (user_id, micros(when), track_id, nz_day(micros(when)).isoformat(), counted)
        for user_id, _, when, track_id, _, _, counted in CRAFTED_PLAYS
    )


def api_rows():
    """The API's plays as (user_id, source_file, fetched_at, position, item): a response a user."""
    rows = []
    for user_id, source_file in SYNC_OF.items():
        plays = sorted(
            (play for play in CRAFTED_PLAYS if play[0] == user_id and play[1] == "api"),
            key=lambda play: play[2],
        )
        # A response lists the newest play first.
        for position, (_, _, played_at, track_id, _, _, _) in enumerate(reversed(plays)):
            item = {
                "track": track_body(track_id, album_id="album_first_play"),
                "played_at": played_at,
                "context": None,
            }
            rows.append((user_id, source_file, FETCHED_AT, position, item))
    return rows


def add_records(con):
    """Insert the export's crafted plays into raw.plays_export, built the way the loader does."""
    records = [play for play in CRAFTED_PLAYS if play[1] == "export"]
    for position, (user_id, _, ts, track_id, ms_played, skipped, _) in enumerate(records):
        text = json.dumps(export_record(ts, track_id, ms_played, skipped))
        con.execute(
            """
            insert into raw.plays_export
            select
                cast(? as integer) as user_id,
                cast(? as date) as delivery_date,
                cast(? as integer) as position,
                try_cast(cast(? as json) ->> 'ts' as timestamptz) as ts,
                cast(? as json) ->> 'spotify_track_uri' as track_uri,
                cast(? as json) as record,
                ? as source_file,
                now() as loaded_at
            """,
            [user_id, DELIVERED, position, text, text, text, EXPORT_FILE],
        )


def rows_or_nothing(warehouse):
    """The model's rows, or None if it is missing.

    A broken build must fail the tests that read it, each for its own reason, not stop the
    fixture: test_the_crafted_build_passes_every_test_under_each_time_zone says whether it
    passed.
    """
    try:
        return first_plays(warehouse)
    except duckdb.Error:
        return None


@pytest.fixture(scope="module")
def crafted(built, tmp_path_factory):
    """The crafted warehouse, built three times over: once under each zone in ZONES."""
    work = tmp_path_factory.mktemp("crafted-first-play")
    warehouse = work / "crafted.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute("delete from raw.plays_api")
    con.execute("delete from raw.plays_export")
    add_plays(con, api_rows())
    add_records(con)
    con.close()
    raw_before = raw_snapshot(warehouse)

    builds = {}
    for zone in ZONES:
        # Without the table of the build before, or of the fake data the copy came with, a
        # build that fails to make the table leaves none, not one made under another zone.
        con = duckdb.connect(str(warehouse))
        con.execute(f"drop table if exists marts.{MODEL}")
        con.close()
        result, target = run_dbt(work, warehouse, zone.lower().replace("/", "-"), time_zone=zone)
        builds[zone] = {"result": result, "target": target, "rows": rows_or_nothing(warehouse)}
    return {
        "work": work,
        "warehouse": warehouse,
        "raw_before": raw_before,
        "builds": builds,
        # The rows from the first build, under UTC.
        "rows": builds["UTC"]["rows"],
    }


# AC1: one row for each user and track with a counted play, and no other row.


def test_the_crafted_days_are_the_ones_pythons_time_zone_data_gives():
    for user_id, track_id, at, day in EXPECTED_AS_TEXT:
        assert nz_day(micros(at)).isoformat() == day, (user_id, track_id)
    # Two first plays are on the day before by their UTC day: the one in the New Zealand
    # morning and the one just after New Zealand midnight.
    a_day_behind = [
        track_id
        for _, track_id, at, day in EXPECTED_AS_TEXT
        if utc_day(micros(at)).isoformat() != day
    ]
    assert a_day_behind == ["track_midnight", "track_morning"]


def test_the_table_written_out_by_hand_is_what_the_labels_give_in_python():
    assert mart_in_python(labelled_plays()) == EXPECTED
    assert len(CRAFTED_PLAYS) == 23
    assert len(EXPECTED) == 9
    # Eleven pairs have a row in fct_plays, and two of them have no play that counts.
    pairs = {(play[0], play[3]) for play in CRAFTED_PLAYS}
    assert len(pairs) == 11
    assert pairs - {row[:2] for row in EXPECTED} == {
        (1, "track_never_counted"),
        (2, "track_skip_first"),
    }


def test_fct_plays_holds_the_crafted_plays_and_counts_the_ones_the_labels_say(crafted):
    # The labels are written by hand. This holds fct_plays to them, so what the mart is
    # compared with below is not the mart's own reading of the fact.
    assert fact_plays(crafted["warehouse"]) == labelled_plays()
    sources = query(
        crafted["warehouse"],
        "select source, count(*) from marts.fct_plays group by source order by source",
    )
    assert sources == [("api", 9), ("export", 14)]


def test_the_crafted_table_is_the_one_written_out_by_hand(crafted):
    assert crafted["rows"] == EXPECTED


def test_the_fake_datas_table_is_what_python_works_out_from_the_fake_plays(built):
    assert built["result"].returncode == 0, built["result"].stdout
    expected = [
        (user_id, track_id, at, day.isoformat())
        for user_id, track_id, at, day in expected_first_plays()
    ]

    found = first_plays(built["warehouse"])

    assert found == expected
    # One user, more than a handful of tracks, and each track once.
    assert {row[0] for row in found} == {1}
    assert len(found) > 5
    assert len({row[1] for row in found}) == len(found)


def test_there_is_a_row_for_each_pair_with_a_counted_play_and_no_other(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        plays = fact_plays(warehouse)
        counted = {(play[0], play[2]) for play in plays if play[4]}
        found = first_plays(warehouse)
        assert {row[:2] for row in found} == counted
        # Exactly one row for each of them.
        assert len(found) == len(counted)
        assert found == mart_in_python(plays)


def test_a_track_with_no_counted_play_has_no_row(built, crafted):
    rows = {row[:2] for row in crafted["rows"]}
    assert (1, "track_never_counted") not in rows
    # User 2 only skipped the track, and user 1's counted play of it gives user 2 no row.
    assert (1, "track_skip_first") in rows
    assert (2, "track_skip_first") not in rows
    # Both are in fct_plays, and the track is in dim_track: the rows are left out for not
    # counting, not for being unknown.
    in_fact = query(
        crafted["warehouse"],
        "select user_id, track_id, count(*), count(*) filter (where is_counted) "
        "from marts.fct_plays where track_id = 'track_never_counted' "
        "or (user_id = 2 and track_id = 'track_skip_first') group by all order by all",
    )
    assert in_fact == [(1, "track_never_counted", 3, 0), (2, "track_skip_first", 1, 0)]
    known = query(
        crafted["warehouse"],
        "select count(*) from marts.dim_track where track_id = 'track_never_counted'",
    )
    assert known == [(1,)]
    # The fake data has plays that don't count too. A track of its with no counted play
    # would have no row, and a track whose earliest row doesn't count has its later,
    # counted play: there are some of those, and no row is earlier than the track's
    # earliest row of any kind.
    plays = fact_plays(built["warehouse"])
    assert [play for play in plays if not play[4]]
    first_row = {row[:2]: row[2] for row in mart_in_python(plays, counted_only=False)}
    found = first_plays(built["warehouse"])
    assert {row[:2] for row in found} <= set(first_row)
    assert [row[:2] for row in found if row[2] > first_row[row[:2]]]
    assert not [row[:2] for row in found if row[2] < first_row[row[:2]]]


def test_the_same_track_played_by_two_users_gives_two_rows_one_per_user(crafted):
    shared = [row for row in crafted["rows"] if row[1] == "track_shared"]
    assert shared == [
        (1, "track_shared", micros("2029-01-12T06:00:00.000Z"), "2029-01-12"),
        (2, "track_shared", micros("2029-01-16T07:00:00.500Z"), "2029-01-16"),
    ]
    # Mixed together, the track would have one row, with user 1's time.
    assert len({row[2] for row in shared}) == 2
    # A track only one user has a counted play of is that user's alone.
    assert [row[0] for row in crafted["rows"] if row[1] == "track_user_2_only"] == [2]
    assert [row[0] for row in crafted["rows"] if row[1] == "track_skip_first"] == [1]


def test_with_no_plays_at_all_the_table_is_empty_and_the_build_passes(built, tmp_path):
    warehouse = tmp_path / "no-plays.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute("delete from raw.plays_api")
    con.execute("delete from raw.plays_export")
    con.close()

    result, target = run_dbt(tmp_path, warehouse, "no-plays", time_zone="UTC")

    assert result.returncode == 0, result.stdout
    assert not_passed(target) == {}
    assert first_plays(warehouse) == []
    described = query(warehouse, f"describe marts.{MODEL}")
    assert {row[0]: row[1] for row in described} == TYPES


# AC2: first_played_at is the earliest played_at among the pair's counted plays.


def test_a_track_whose_earliest_row_is_a_skip_gets_its_first_counted_plays_time(crafted):
    by_pair = {row[:2]: row[2:] for row in crafted["rows"]}
    # The skip was on 10 January, the first counted play on the 12th, the next on the 14th.
    assert by_pair[(1, "track_skip_first")] == (micros("2029-01-12T03:00:00Z"), "2029-01-12")
    # A short play is not a first play either, and the API's time keeps its milliseconds.
    assert by_pair[(1, "track_short_first")] == (micros("2029-01-13T05:00:00.750Z"), "2029-01-13")
    # Nor is a long play that was skipped: the first play ran exactly 30 seconds.
    assert by_pair[(1, "track_long_skip")] == (micros("2029-01-11T02:20:00Z"), "2029-01-11")


def test_first_played_at_is_the_earliest_counted_played_at_in_fct_plays(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        earliest = {}
        for user_id, played_at, track_id, _, counted in fact_plays(warehouse):
            if counted:
                key = (user_id, track_id)
                earliest[key] = min(played_at, earliest.get(key, played_at))
        found = {row[:2]: row[2] for row in first_plays(warehouse)}
        assert found == earliest
        assert len(found) > 5


def test_the_first_row_of_any_kind_or_the_last_play_would_give_another_table(crafted):
    plays = fact_plays(crafted["warehouse"])
    every_row = mart_in_python(plays, counted_only=False)
    last = mart_in_python(plays, latest=True)
    assert crafted["rows"] != every_row
    assert crafted["rows"] != last
    # Every row of the fact: the two pairs with no counted play get a row, and five of the
    # nine others move back to a play that doesn't count.
    assert {row[:2] for row in every_row} - {row[:2] for row in EXPECTED} == {
        (1, "track_never_counted"),
        (2, "track_skip_first"),
    }
    unchanged = [row[:2] for row in every_row if row in EXPECTED]
    assert unchanged == [
        (1, "track_morning"),
        (1, "track_shared"),
        (1, "track_winter"),
        (2, "track_user_2_only"),
    ]
    # The last play: only the four pairs with one counted play keep their row.
    assert [row[:2] for row in last if row in EXPECTED] == [
        (1, "track_long_skip"),
        (1, "track_midnight"),
        (2, "track_shared"),
        (2, "track_user_2_only"),
    ]


def test_the_first_play_test_reads_the_fact_and_the_mart_and_passes_on_every_build(built, crafted):
    node = manifest(built["target"])["nodes"][f"test.backtrack.{FIRST_PLAY_TEST}"]
    assert "test_metadata" not in node  # a singular test: a .sql file, not a generic test
    assert sorted(node["depends_on"]["nodes"]) == [FACT_ID, MODEL_ID]
    assert node["config"]["severity"].lower() == "error"
    assert not node["config"]["store_failures"]
    for target in (built["target"], *(b["target"] for b in crafted["builds"].values())):
        assert statuses(target)[f"test.backtrack.{FIRST_PLAY_TEST}"] == "pass"


def damaged_mart(crafted, folder, name, *statements):
    """A copy of the built crafted warehouse with the mart changed by hand, and the test's run."""
    warehouse = folder / f"{name}.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    for statement in statements:
        con.execute(statement)
    con.close()
    return run_dbt_test(folder, warehouse, name, FIRST_PLAY_TEST)


def test_the_first_play_test_passes_when_run_alone_on_the_untouched_crafted_warehouse(
    crafted, tmp_path
):
    # The same run as the ones below, with nothing changed: so what fails them is the change.
    result, target = damaged_mart(crafted, tmp_path, "untouched", "select 1")

    assert result.returncode == 0, result.stdout
    assert statuses(target) == {f"test.backtrack.{FIRST_PLAY_TEST}": "pass"}


@pytest.mark.parametrize(
    ("name", "statement"),
    [
        # The track's last play, where its first should be.
        (
            "last-play",
            f"update marts.{MODEL} set first_played_at = timestamptz '2029-01-14 04:00:00.25+00' "
            "where user_id = 1 and track_id = 'track_skip_first'",
        ),
        # The track's earliest row of any kind, which is a skip.
        (
            "first-row",
            f"update marts.{MODEL} set first_played_at = timestamptz '2029-01-10 02:00:00+00' "
            "where user_id = 1 and track_id = 'track_skip_first'",
        ),
        # A pair with a counted play and no row.
        ("pair-missing", f"delete from marts.{MODEL} where user_id = 2"),
        # A pair with no counted play and a row all the same.
        (
            "pair-never-counted",
            f"insert into marts.{MODEL} values "
            "(1, 'track_never_counted', timestamptz '2029-01-10 02:30:00+00', date '2029-01-10')",
        ),
        # The right instant with the day before: the UTC day of the play in the morning.
        (
            "day-before",
            f"update marts.{MODEL} set first_played_date_nz = date '2029-01-15' "
            "where user_id = 1 and track_id = 'track_morning'",
        ),
    ],
)
def test_the_first_play_test_fails_when_a_row_is_not_the_first_counted_play(
    crafted, tmp_path, name, statement
):
    result, target = damaged_mart(crafted, tmp_path, name, statement)

    assert result.returncode != 0
    assert failed_tests(target) == [FIRST_PLAY_TEST]
    # dbt says how many pairs differ and prints no play: user 2 has two rows to lose.
    differ = 2 if name == "pair-missing" else 1
    assert f"FAIL {differ} {FIRST_PLAY_TEST}" in result.stdout


def test_the_first_play_test_fails_for_both_users_when_their_rows_swap_times(crafted, tmp_path):
    # Each time is still a first play of the track, only the other user's.
    result, target = damaged_mart(
        crafted,
        tmp_path,
        "swapped",
        f"update marts.{MODEL} set first_played_at = timestamptz '2029-01-16 07:00:00.5+00' "
        "where user_id = 1 and track_id = 'track_shared'",
        f"update marts.{MODEL} set first_played_at = timestamptz '2029-01-12 06:00:00+00' "
        "where user_id = 2 and track_id = 'track_shared'",
    )

    assert result.returncode != 0
    assert failed_tests(target) == [FIRST_PLAY_TEST]
    assert f"FAIL 2 {FIRST_PLAY_TEST}" in result.stdout


def test_the_first_play_test_returns_each_pair_that_differs_and_nothing_else():
    returned = run_singular_test(
        FIRST_PLAY_TEST,
        {"fct_plays": "fact_stand_in", MODEL: "mart_stand_in"},
        [
            "create table fact_stand_in (user_id integer, track_id varchar, "
            "played_at timestamptz, date_nz date, is_counted boolean)",
            "create table mart_stand_in (user_id integer, track_id varchar, "
            "first_played_at timestamptz, first_played_date_nz date)",
            """
            insert into fact_stand_in values
                (1, 'track_ok', '2029-03-01 10:00:00+00', '2029-03-01', false),
                (1, 'track_ok', '2029-03-02 10:00:00+00', '2029-03-02', true),
                (1, 'track_ok', '2029-03-03 10:00:00+00', '2029-03-03', true),
                (1, 'track_never_counted_ok', '2029-03-01 11:00:00+00', '2029-03-01', false),
                (1, 'track_first_row', '2029-03-01 12:00:00+00', '2029-03-01', false),
                (1, 'track_first_row', '2029-03-02 12:00:00+00', '2029-03-02', true),
                (1, 'track_last_play', '2029-03-01 13:00:00+00', '2029-03-01', true),
                (1, 'track_last_play', '2029-03-02 13:00:00+00', '2029-03-02', true),
                (1, 'track_wrong_day', '2029-03-01 19:30:00+00', '2029-03-02', true),
                (1, 'track_missing', '2029-03-01 14:00:00+00', '2029-03-02', true),
                (1, 'track_never_counted', '2029-03-01 15:00:00+00', '2029-03-02', false),
                (1, 'track_shared', '2029-03-01 16:00:00+00', '2029-03-02', true),
                (2, 'track_shared', '2029-03-05 16:00:00+00', '2029-03-06', true)
            """,
            """
            insert into mart_stand_in values
                (1, 'track_ok', '2029-03-02 10:00:00+00', '2029-03-02'),
                (1, 'track_first_row', '2029-03-01 12:00:00+00', '2029-03-01'),
                (1, 'track_last_play', '2029-03-02 13:00:00+00', '2029-03-02'),
                (1, 'track_wrong_day', '2029-03-01 19:30:00+00', '2029-03-01'),
                (1, 'track_never_counted', '2029-03-01 15:00:00+00', '2029-03-02'),
                (1, 'track_unknown', '2029-03-01 17:00:00+00', '2029-03-02'),
                (1, 'track_shared', '2029-03-05 16:00:00+00', '2029-03-06'),
                (2, 'track_shared', '2029-03-05 16:00:00+00', '2029-03-06')
            """,
        ],
    )

    found = sorted((row["user_id"], row["track_id"]) for row in returned)
    assert found == [
        # The mart has the earliest row of any kind, a play that doesn't count.
        (1, "track_first_row"),
        # The mart has the last play.
        (1, "track_last_play"),
        # A pair with a counted play and no row in the mart.
        (1, "track_missing"),
        # A pair with a row in the mart and no counted play, or no play at all.
        (1, "track_never_counted"),
        # User 1's row has user 2's first play.
        (1, "track_shared"),
        (1, "track_unknown"),
        # The right instant, with a day that is not that play's.
        (1, "track_wrong_day"),
    ]
    # track_ok is not returned, nor is the track with no counted play and no row, nor is
    # user 2's row of the shared track.
    assert set(returned[0]) == {
        "user_id",
        "track_id",
        "fact_first_played_at",
        "mart_first_played_at",
        "fact_first_played_date_nz",
        "mart_first_played_date_nz",
    }


# AC3: the day is the first play's own date_nz, carried, under any build zone.


def test_first_played_date_nz_is_the_date_nz_of_the_play_first_played_at_names(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        day_of = {
            (user_id, track_id, played_at): day
            for user_id, played_at, track_id, day, counted in fact_plays(warehouse)
            if counted
        }
        found = first_plays(warehouse)
        assert found
        for user_id, track_id, at, day in found:
            assert day_of[(user_id, track_id, at)] == day, (user_id, track_id)
            # And that is the New Zealand day of the instant, by Python's time zone data.
            assert nz_day(at).isoformat() == day, (user_id, track_id)


def test_a_first_play_in_the_new_zealand_morning_carries_the_new_zealand_day(crafted):
    by_pair = {row[:2]: row[2:] for row in crafted["rows"]}
    at, day = by_pair[(1, "track_morning")]
    # Half past eight in the morning of 16 January in New Zealand, 19:30 on the 15th in UTC.
    assert at == micros("2029-01-15T19:30:00Z")
    assert day == "2029-01-16"
    assert utc_day(at).isoformat() == "2029-01-15"
    # Five past midnight on 1 February in New Zealand, 11:05 on 31 January in UTC. The skip
    # ten minutes before it was on 31 January in New Zealand too, and is not the first play.
    assert by_pair[(1, "track_midnight")] == (micros("2029-01-31T11:05:00Z"), "2029-02-01")
    # Winter: half past eleven at night on 30 June in New Zealand, which is 12 hours ahead.
    assert by_pair[(1, "track_winter")] == (micros("2029-06-30T11:30:00Z"), "2029-06-30")


def test_the_same_rows_come_out_built_under_utc_los_angeles_and_auckland(crafted):
    assert list(crafted["builds"]) == ZONES == ["UTC", "America/Los_Angeles", "Pacific/Auckland"]
    for zone in ZONES:
        assert crafted["builds"][zone]["rows"] == EXPECTED, zone


@pytest.mark.parametrize("zone", ZONES)
def test_the_table_reads_the_same_under_any_session_time_zone(crafted, zone):
    assert first_plays(crafted["warehouse"], zone) == EXPECTED


def test_a_day_worked_out_from_the_instant_with_no_zone_named_is_wrong_under_two_of_the_three(
    crafted,
):
    # What the table would hold if the model worked the day out itself from first_played_at:
    # the day in the session's zone. Right under Auckland, which is why one build there
    # proves nothing, and wrong for the play in the New Zealand morning under the other two.
    right = {row[:2]: row[3] for row in EXPECTED}
    wrong = {}
    for zone in ZONES:
        rows = query(
            crafted["warehouse"],
            f"select user_id, track_id, cast(first_played_at as date) from marts.{MODEL}",
            zone,
        )
        days = {(user_id, track_id): day.isoformat() for user_id, track_id, day in rows}
        assert set(days) == set(right)
        wrong[zone] = sorted(pair for pair, day in days.items() if day != right[pair])
    assert wrong["Pacific/Auckland"] == []
    assert wrong["UTC"] == [(1, "track_midnight"), (1, "track_morning")]
    for pair in wrong["UTC"]:
        assert pair in wrong["America/Los_Angeles"]


def model_text():
    return (TRANSFORM / "models" / "marts" / f"{MODEL}.sql").read_text()


def model_sql():
    return split_sql(model_text())


def model_query():
    """The model's SQL without its comments, each line where it was."""
    return "\n".join(line.partition("--")[0].rstrip() for line in model_text().splitlines())


def test_the_model_names_no_time_zone_converts_nothing_and_reads_no_clock():
    code, _ = model_sql()
    for clock in CLOCKS:
        assert clock not in code, clock
    # It turns no instant into a day or into text: the day comes from fct_plays as it is, so
    # there is no zone to name and no cast that would use the session's.
    for conversion in ("time zone", "timezone", "strftime", "::", "cast(", "date_trunc"):
        assert conversion not in code, conversion
    assert " as date" not in code and " as varchar" not in code
    # And it calls no function that takes a time apart: each reads the session's time zone
    # when no zone is named.
    assert parts_of_a_time(code) == []
    # The singular test is SQL of this change too, so it is held to the same.
    test_code, _ = split_sql((TRANSFORM / "tests" / f"{FIRST_PLAY_TEST}.sql").read_text())
    for clock in CLOCKS:
        assert clock not in test_code, clock
    for conversion in ("time zone", "timezone", "strftime", "::", "cast(", "date_trunc"):
        assert conversion not in test_code, conversion
    assert parts_of_a_time(test_code) == []


def test_the_model_takes_the_earliest_counted_play_and_that_plays_own_day():
    code, comments = model_sql()
    assert "from {{ ref('fct_plays') }} where is_counted" in code
    assert "min(played_at) as first_played_at" in code
    # arg_min(a, b) is the `a` of the row with the lowest `b`: the day of the first play.
    assert "arg_min(date_nz, played_at) as first_played_date_nz" in code
    assert "group by user_id, track_id" in code
    for other in ("max(", "arg_max(", "row_number(", " join "):
        assert other not in code, other
    # The comments say what the owner is new to, and which decision the filter is.
    for said in ("arg_min", "ADR 0032", "ADR 0035", FIRST_PLAY_TEST):
        assert said in comments, said


def run_model(warehouse, sql, zone="UTC"):
    """The model's query, as given, on the crafted fct_plays, read like first_plays reads."""
    assert sql.count("{{") == 1
    sql = sql.replace("{{ ref('fct_plays') }}", "marts.fct_plays")
    return [
        (user_id, track_id, at, day.isoformat())
        for user_id, track_id, at, day in query(
            warehouse,
            "select user_id, track_id, epoch_us(first_played_at), first_played_date_nz "
            f"from (\n{sql}\n) order by all",
            zone,
        )
    ]


def changed(sql, *replacements):
    """The model's SQL with each (old, new) swapped in. Each `old` must be there exactly once."""
    for old, new in replacements:
        assert sql.count(old) == 1, old
        sql = sql.replace(old, new)
    return sql


# The model's own SQL with one thing changed, each a way to get the first play wrong that
# the criteria name: (what is swapped, the session's zone, the pairs whose row is wrong).
WRONG_MODELS = {
    # Every row of fct_plays, counted or not.
    "every-row": (
        [("where is_counted", "")],
        "UTC",
        [
            (1, "track_long_skip"),
            (1, "track_midnight"),
            (1, "track_never_counted"),
            (1, "track_short_first"),
            (1, "track_skip_first"),
            (2, "track_shared"),
            (2, "track_skip_first"),
        ],
    ),
    # The last play and its day.
    "last-play": (
        [("min(played_at)", "max(played_at)"), ("arg_min(", "arg_max(")],
        "UTC",
        [
            (1, "track_morning"),
            (1, "track_shared"),
            (1, "track_short_first"),
            (1, "track_skip_first"),
            (1, "track_winter"),
        ],
    ),
    # The first play's instant with the last play's day.
    "day-of-the-last-play": (
        [("arg_min(", "arg_max(")],
        "UTC",
        [
            (1, "track_morning"),
            (1, "track_shared"),
            (1, "track_short_first"),
            (1, "track_skip_first"),
            (1, "track_winter"),
        ],
    ),
    # The day worked out from the instant with no zone named, built under UTC and under Los
    # Angeles: the session's day, not New Zealand's.
    "day-in-utc": (
        [("arg_min(date_nz, played_at)", "cast(min(played_at) as date)")],
        "UTC",
        [(1, "track_midnight"), (1, "track_morning")],
    ),
    "day-in-los-angeles": (
        [("arg_min(date_nz, played_at)", "cast(min(played_at) as date)")],
        "America/Los_Angeles",
        [
            (1, "track_long_skip"),
            (1, "track_midnight"),
            (1, "track_morning"),
            (1, "track_shared"),
            (1, "track_short_first"),
            (1, "track_skip_first"),
            (2, "track_shared"),
        ],
    ),
}


def test_the_models_own_query_gives_the_table_written_out_by_hand_under_each_zone(crafted):
    # The harness the next test changes the query with, shown to give the right table first.
    for zone in ZONES:
        assert run_model(crafted["warehouse"], model_query(), zone) == EXPECTED, zone
    # And under Auckland alone, a day worked out with no zone named would pass: one zone
    # proves nothing.
    swaps = WRONG_MODELS["day-in-utc"][0]
    in_auckland = run_model(
        crafted["warehouse"], changed(model_query(), *swaps), "Pacific/Auckland"
    )
    assert in_auckland == EXPECTED


@pytest.mark.parametrize("name", list(WRONG_MODELS))
def test_each_wrong_way_to_pick_the_first_play_gives_another_table_and_fails_the_dbt_test(
    crafted, name
):
    swaps, zone, wrong_pairs = WRONG_MODELS[name]
    sql = changed(model_query(), *swaps)

    rows = run_model(crafted["warehouse"], sql, zone)

    # The table differs from the one written out by hand, in exactly these pairs.
    right = {row[:2]: row for row in EXPECTED}
    assert sorted(row[:2] for row in rows if right.get(row[:2]) != row) == wrong_pairs
    assert rows != EXPECTED
    # And the singular test, run on that table, returns exactly the same pairs.
    returned = run_singular_test(
        FIRST_PLAY_TEST,
        {"fct_plays": "crafted.marts.fct_plays", MODEL: "wrong_mart"},
        [
            f"attach '{crafted['warehouse']}' as crafted (read_only)",
            f"set TimeZone = '{zone}'",
            "create table wrong_mart as "
            + sql.replace("{{ ref('fct_plays') }}", "crafted.marts.fct_plays"),
        ],
    )
    assert sorted((row["user_id"], row["track_id"]) for row in returned) == wrong_pairs


# AC4: a table in `marts` that reads fct_plays alone, documented, with these tests.


def attached(target):
    """The generic tests written under the model in the .yml, as (kind, column or expression)."""
    return sorted(
        (node["test_metadata"]["name"], node["test_metadata"]["kwargs"]["column_name"])
        for node in model_tests(target)
    )


def model_tests(target):
    return [
        node
        for node in manifest(target)["nodes"].values()
        if node["resource_type"] == "test" and node.get("attached_node") == MODEL_ID
    ]


def test_the_model_has_these_tests_and_no_others(built, crafted):
    assert attached(built["target"]) == [
        ("not_null", "first_played_at"),
        ("not_null", "first_played_date_nz"),
        ("not_null", "track_id"),
        ("not_null", "user_id"),
        ("relationships", "first_played_date_nz"),
        ("relationships", "track_id"),
        ("unique", KEY_EXPRESSION),
    ]
    assert sorted(node["name"] for node in model_tests(built["target"])) == sorted(
        name for name in MART_TESTS if name != FIRST_PLAY_TEST
    )
    # Every one of them is dbt's own, fails the build when it fails, and passed everywhere.
    for node in model_tests(built["target"]):
        assert node["test_metadata"].get("namespace") is None
        assert node["config"]["severity"].lower() == "error"
        assert not node["config"]["store_failures"]
        for target in (built["target"], *(b["target"] for b in crafted["builds"].values())):
            assert statuses(target)[node["unique_id"]] == "pass", node["unique_id"]
    # The first play test is the only other test that reads the mart.
    reading = sorted(
        node["name"]
        for node in manifest(built["target"])["nodes"].values()
        if node["resource_type"] == "test" and MODEL_ID in node["depends_on"]["nodes"]
    )
    assert reading == sorted(MART_TESTS)
    assert len(MART_TESTS) == 8


def test_every_column_is_tested_not_null(built):
    not_null = sorted(column for kind, column in attached(built["target"]) if kind == "not_null")
    assert not_null == sorted(TYPES)


def test_the_key_has_the_built_in_unique_test_on_one_expression_of_its_two_columns(built, crafted):
    (unique,) = [
        node for node in model_tests(built["target"]) if node["test_metadata"]["name"] == "unique"
    ]
    expression = unique["test_metadata"]["kwargs"]["column_name"]
    assert expression == KEY_EXPRESSION
    for column in ("user_id", "track_id"):
        assert column in expression, column
    assert unique["name"] == KEY_TEST
    # Attached to the model, not to one column.
    assert unique["column_name"] is None
    # It gives one value for each row of the crafted table, and two users of one track get
    # two values.
    values = query(crafted["warehouse"], f"select {expression} from marts.{MODEL}")
    assert len(set(values)) == len(values) == len(EXPECTED)
    assert ("1|track_shared",) in values and ("2|track_shared",) in values


def test_a_row_repeated_in_the_mart_fails_the_key_test(crafted, tmp_path):
    warehouse = tmp_path / "repeated.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    # The track's second counted play, as a second row: what a model with one row per play
    # would hold.
    con.execute(
        f"insert into marts.{MODEL} values "
        "(1, 'track_morning', timestamptz '2029-01-18 02:00:00+00', date '2029-01-18')"
    )
    con.close()

    result, target = run_dbt_test(tmp_path, warehouse, "repeated", KEY_TEST)

    assert result.returncode != 0
    assert failed_tests(target) == [KEY_TEST]


@pytest.mark.parametrize(
    ("test_name", "column", "to", "field"),
    [
        (TRACK_TEST, "track_id", "dim_track", "track_id"),
        (DAY_TEST, "first_played_date_nz", "dim_date", "date_day"),
    ],
)
def test_a_relationships_test_stands_in_for_each_foreign_key(
    built, crafted, test_name, column, to, field
):
    (test,) = [
        node
        for node in model_tests(built["target"])
        if node["test_metadata"]["name"] == "relationships" and node["column_name"] == column
    ]
    assert test["name"] == test_name
    assert test["test_metadata"]["kwargs"]["to"] == f"ref('{to}')"
    assert test["test_metadata"]["kwargs"]["field"] == field
    assert sorted(test["depends_on"]["nodes"]) == sorted([f"model.backtrack.{to}", MODEL_ID])
    # Every value in the mart is in the other table, on both warehouses.
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        unknown = query(
            warehouse,
            f"select count(*) from marts.{MODEL} where {column} not in "
            f"(select {field} from marts.{to})",
        )
        assert unknown == [(0,)]


@pytest.mark.parametrize(
    ("name", "statement", "test_name"),
    [
        ("no-track", "delete from marts.dim_track where track_id = 'track_winter'", TRACK_TEST),
        ("no-day", "delete from marts.dim_date where date_day = date '2029-01-16'", DAY_TEST),
    ],
)
def test_a_value_the_dimension_lacks_fails_its_relationships_test(
    crafted, tmp_path, name, statement, test_name
):
    warehouse = tmp_path / f"{name}.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute(statement)
    con.close()

    result, target = run_dbt_test(tmp_path, warehouse, name, test_name)

    assert result.returncode != 0
    assert failed_tests(target) == [test_name]


def test_the_table_has_exactly_its_four_columns_with_these_types(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        described = query(warehouse, f"describe marts.{MODEL}")
        assert [row[0] for row in described] == list(TYPES)
        assert {row[0]: row[1] for row in described} == TYPES
    assert list(TYPES) == ["user_id", "track_id", "first_played_at", "first_played_date_nz"]
    # About my listening, so it carries user_id (ADR 0025), and it comes first.
    assert list(TYPES)[0] == "user_id"


def test_mart_track_first_play_is_a_table_in_the_marts_schema(built):
    found = query(
        built["warehouse"],
        "select table_schema, table_name, table_type from information_schema.tables "
        f"where table_name = '{MODEL}'",
    )
    assert found == [("marts", MODEL, "BASE TABLE")]
    node = manifest(built["target"])["nodes"][MODEL_ID]
    assert node["config"]["materialized"] == "table"
    assert node["schema"] == "marts"
    assert node["original_file_path"] == f"models/marts/{MODEL}.sql"
    assert statuses(built["target"])[MODEL_ID] == "success"


def test_the_model_reads_fct_plays_with_ref_and_nothing_else(built):
    node = manifest(built["target"])["nodes"][MODEL_ID]
    assert node["depends_on"]["nodes"] == [FACT_ID]
    assert node["sources"] == []
    text = model_text()
    assert text.count("{{") == 1
    assert "{{ ref('fct_plays') }}" in text


def test_the_model_and_every_column_has_a_description(built):
    node = manifest(built["target"])["nodes"][MODEL_ID]
    assert node["description"].strip()
    # Every column the table has is documented, in the table's own order, and no other.
    assert list(node["columns"]) == list(TYPES)
    for name, column in node["columns"].items():
        assert column["description"].strip(), name
    assert node["patch_path"] == "backtrack://models/marts/_marts.yml"


def test_the_models_description_states_its_grain_and_which_play_is_first(built):
    node = manifest(built["target"])["nodes"][MODEL_ID]
    said = " ".join(node["description"].split())
    assert said.startswith("Grain: one row per track per user."), said
    for part in ("`user_id`", "`track_id`", "`fct_plays`", "`is_counted`", "ADR 0035"):
        assert part in said, part
    assert "skipped or short has no row" in said
    at = " ".join(node["columns"]["first_played_at"]["description"].split())
    assert "earliest `played_at`" in at and "counted" in at
    day = " ".join(node["columns"]["first_played_date_nz"]["description"].split())
    assert "`date_nz`" in day and "`dim_date`" in day
    assert "not worked out again" in day


def test_the_marts_yml_says_what_it_holds():
    marts = (TRANSFORM / "models" / "marts" / "_marts.yml").read_text()
    header = marts.partition("version: 2")[0]
    for name in (MODEL, FIRST_PLAY_TEST):
        assert name in header, name
    # Eleven with this mart, and fifteen since the sync's own four were added (ADR 0037).
    assert "There are fifteen" in header
    for stale in ("There are ten", "There are eleven", "There are fourteen"):
        assert stale not in header, stale


# AC5: the builds pass with no warning, and leave the raw tables as they were.


def test_the_crafted_build_passes_every_test_under_each_time_zone(crafted):
    for zone, build in crafted["builds"].items():
        assert build["result"].returncode == 0, build["result"].stdout
        assert not_passed(build["target"]) == {}, zone
        assert statuses(build["target"])[MODEL_ID] == "success", zone
        assert "WARN=0" in build["result"].stdout, zone
        assert "WARNING" not in build["result"].stdout, zone


def test_the_build_leaves_the_raw_tables_rows_unchanged(crafted):
    assert set(crafted["raw_before"]) == RAW_TABLES
    assert crafted["raw_before"]["plays_api"][1] == 9
    assert crafted["raw_before"]["plays_export"][1] == 14
    assert raw_snapshot(crafted["warehouse"]) == crafted["raw_before"]
