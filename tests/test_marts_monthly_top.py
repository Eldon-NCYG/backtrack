"""The monthly top tracks: `mart_monthly_top`, a table in schema `marts` with one row per
user, New Zealand month and track played in it.

`plays` is how many counted rows of `fct_plays` the track has for that user in that month:
the rows where `is_counted` is true (pick 3 of ADR 0032). `rank` is `rank()` over the user's
month by `plays`, highest first: tied tracks share a rank and the next rank is skipped. The
month is `dim_date.year_month`, reached through the play's `date_nz`, so it is the New
Zealand month and never worked out from `played_at`.

Two warehouses are read here, both in temp folders and neither with a real play in it:

- the fake data (`built`, from conftest.py). It has one user. Until the union it was one
  week in one month. With the fake export it reaches back over several years, and holds
  plays that don't count.
- a crafted one (`crafted`): a copy of the fake warehouse whose raw.plays_api is emptied and
  filled with invented plays, built under three session time zones. Every play is labelled,
  by hand, with the month it should count in, and the whole table is written out by hand.
  Its raw.plays_export is emptied, so every play in it is the API's and every play counts.

What the table should hold is worked out here in Python, never with the model's own SQL.
"""

import re
import shutil
import subprocess
from collections import Counter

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

# How the sessions' tests write crafted plays, run one dbt test on a changed table and run a
# singular test's own query on stand-in tables.
from test_marts_sessions import (
    add_plays,
    failed_tests,
    micros,
    nz_day,
    query,
    run_dbt_test,
    run_singular_test,
    track_body,
    utc_day,
)

MODEL = "mart_monthly_top"
MODEL_ID = f"model.backtrack.{MODEL}"
FACT_ID = "model.backtrack.fct_plays"
# The model's columns in order, with DuckDB's types.
TYPES = {
    "user_id": "INTEGER",
    "year_month": "VARCHAR",
    "track_id": "VARCHAR",
    "plays": "INTEGER",
    "rank": "INTEGER",
}
# The one expression the three-column key is tested with.
KEY_EXPRESSION = "cast(user_id as varchar) || '|' || year_month || '|' || track_id"
TOTALS_TEST = "assert_mart_monthly_top_plays_add_up_to_fct_plays"
TRACK_TEST = "relationships_mart_monthly_top_track_id__track_id__ref_dim_track_"
# Every test that reads the mart, as dbt names it: seven written under it and the totals test.
MART_TESTS = [
    "mart_monthly_top_key_is_unique",
    "not_null_mart_monthly_top_plays",
    "not_null_mart_monthly_top_rank",
    "not_null_mart_monthly_top_track_id",
    "not_null_mart_monthly_top_user_id",
    "not_null_mart_monthly_top_year_month",
    TRACK_TEST,
    TOTALS_TEST,
]
# The other mart that reads fct_plays, with every test that reads it (phase 4). It doesn't
# read dim_date, so dbt builds it when a test from a fact to dim_date fails.
FIRST_PLAY_MART = "mart_track_first_play"
FIRST_PLAY_TESTS = [
    "mart_track_first_play_key_is_unique",
    "not_null_mart_track_first_play_first_played_at",
    "not_null_mart_track_first_play_first_played_date_nz",
    "not_null_mart_track_first_play_track_id",
    "not_null_mart_track_first_play_user_id",
    "relationships_mart_track_first_play_first_played_date_nz__date_day__ref_dim_date_",
    "relationships_mart_track_first_play_track_id__track_id__ref_dim_track_",
    "assert_mart_track_first_play_is_the_first_counted_play",
]
# The two tests that fail when a play's day is not in the calendar.
DAY_TESTS = [
    "relationships_fct_plays_date_nz__date_day__ref_dim_date_",
    "relationships_fct_sessions_date_nz__date_day__ref_dim_date_",
]
ZONES = ["UTC", "America/Los_Angeles", "Pacific/Auckland"]


def top_tracks(warehouse, zone="UTC"):
    """Every row of marts.mart_monthly_top, sorted."""
    return query(
        warehouse,
        "select user_id, year_month, track_id, plays, rank from marts.mart_monthly_top "
        "order by all",
        zone,
    )


def mart_in_python(plays):
    """The table for plays given as (user_id, year_month, track_id), sorted.

    A track's rank is one more than the number of tracks with more plays in the same user's
    month: what SQL's rank() gives, worked out without it.
    """
    counted = Counter(plays)
    rows = []
    for (user_id, month, track_id), count in counted.items():
        ahead = sum(
            1
            for (other_user, other_month, _), other in counted.items()
            if (other_user, other_month) == (user_id, month) and other > count
        )
        rows.append((user_id, month, track_id, count, ahead + 1))
    return sorted(rows)


def fact_plays(warehouse):
    """The counted plays of fct_plays as (user_id, year_month, track_id).

    The month is read off date_nz in Python. Until the union every row of fct_plays was
    here: only the counted ones are now, since those are what the mart counts (ADR 0032).
    """
    rows = query(
        warehouse, "select user_id, date_nz, track_id from marts.fct_plays where is_counted"
    )
    return [(user_id, day.strftime("%Y-%m"), track_id) for user_id, day, track_id in rows]


# The crafted rows. Every ID, name and file name below is invented.

# Each play as (user_id, played_at, track_id, the New Zealand month it should count in). The
# month is written by hand: the tests hold the model to it.
CRAFTED_PLAYS = [
    # User 1's January: track_a three times, track_b and track_c twice each, track_d once.
    # So b and c tie, and d comes after the tie.
    (1, "2027-01-05T00:00:00.000Z", "track_a", "2027-01"),
    (1, "2027-01-06T00:00:00.000Z", "track_a", "2027-01"),
    (1, "2027-01-07T00:00:00.000Z", "track_a", "2027-01"),
    (1, "2027-01-05T00:10:00.000Z", "track_b", "2027-01"),
    (1, "2027-01-06T00:10:00.000Z", "track_b", "2027-01"),
    (1, "2027-01-05T00:20:00.000Z", "track_c", "2027-01"),
    (1, "2027-01-06T00:20:00.000Z", "track_c", "2027-01"),
    (1, "2027-01-05T00:30:00.000Z", "track_d", "2027-01"),
    # Summer, when New Zealand is 13 hours ahead of UTC. 10:55 UTC on 31 January is five to
    # midnight there, still January. 11:05 UTC is five past midnight on 1 February: that play
    # counts in February, though its UTC day, and its day in Los Angeles, is 31 January.
    (1, "2027-01-31T10:55:00.000Z", "track_e", "2027-01"),
    (1, "2027-01-31T11:05:00.000Z", "track_e", "2027-02"),
    # track_a again, in February: a track played in two months has a row in each.
    (1, "2027-02-10T00:00:00.000Z", "track_a", "2027-02"),
    # Winter, when New Zealand is 12 hours ahead. 11:30 UTC on 30 June is half past eleven
    # at night there, still June: a model that always added 13 hours would call it July.
    # 12:30 UTC is half past midnight on 1 July.
    (1, "2027-06-15T00:00:00.000Z", "track_g", "2027-06"),
    (1, "2027-06-16T00:00:00.000Z", "track_g", "2027-06"),
    (1, "2027-06-30T11:30:00.000Z", "track_f", "2027-06"),
    (1, "2027-06-30T12:30:00.000Z", "track_f", "2027-07"),
    # User 2's January has the same two tracks the other way round: track_b twice and
    # track_a once. So each user's count and rank of track_a and of track_b differ.
    (2, "2027-01-05T01:00:00.000Z", "track_a", "2027-01"),
    (2, "2027-01-05T01:10:00.000Z", "track_b", "2027-01"),
    (2, "2027-01-06T01:10:00.000Z", "track_b", "2027-01"),
    # A month only user 2 has.
    (2, "2027-03-15T00:00:00.000Z", "track_h", "2027-03"),
]

# The whole table the crafted plays should give, written out by hand:
# (user_id, year_month, track_id, plays, rank), sorted.
EXPECTED = [
    (1, "2027-01", "track_a", 3, 1),
    # Two tracks tied on two plays share rank 2.
    (1, "2027-01", "track_b", 2, 2),
    (1, "2027-01", "track_c", 2, 2),
    # The next rank is skipped: 4, not 3. And two tracks share it again.
    (1, "2027-01", "track_d", 1, 4),
    (1, "2027-01", "track_e", 1, 4),
    (1, "2027-02", "track_a", 1, 1),
    (1, "2027-02", "track_e", 1, 1),
    (1, "2027-06", "track_f", 1, 2),
    (1, "2027-06", "track_g", 2, 1),
    (1, "2027-07", "track_f", 1, 1),
    (2, "2027-01", "track_a", 1, 2),
    (2, "2027-01", "track_b", 2, 1),
    (2, "2027-03", "track_h", 1, 1),
]

# One response file per user, each fetched after all of that user's plays.
SYNC_OF = {
    1: "crafted/dt=2027-07-02/000000_user_1.json",
    2: "crafted/dt=2027-03-16/000000_user_2.json",
}
FETCHED_AT = {
    SYNC_OF[1]: "2027-07-02T00:00:00Z",
    SYNC_OF[2]: "2027-03-16T00:00:00Z",
}


def crafted_rows():
    """The plays as (user_id, source_file, fetched_at, position, item), a response per user."""
    rows = []
    for user_id, source_file in SYNC_OF.items():
        plays = sorted(
            (play for play in CRAFTED_PLAYS if play[0] == user_id), key=lambda play: play[1]
        )
        # A response lists the newest play first.
        for position, (_, played_at, track_id, _) in enumerate(reversed(plays)):
            item = {"track": track_body(track_id), "played_at": played_at, "context": None}
            rows.append((user_id, source_file, FETCHED_AT[source_file], position, item))
    return rows


def rows_or_nothing(warehouse):
    """The model's rows, or None if it is missing.

    A broken build must fail the tests that read it, each for its own reason, not stop the
    fixture: test_the_crafted_build_passes_every_test_under_each_time_zone says whether it
    passed.
    """
    try:
        return top_tracks(warehouse)
    except duckdb.Error:
        return None


@pytest.fixture(scope="module")
def crafted(built, tmp_path_factory):
    """The crafted warehouse, built three times over: once under each zone in ZONES."""
    work = tmp_path_factory.mktemp("crafted-monthly-top")
    warehouse = work / "crafted.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute("delete from raw.plays_api")
    # The crafted rows are the API's alone. The fake export the copy came with is emptied
    # too, so stg_plays holds these plays and no others: tests/test_staging_union.py has
    # the two sources together.
    con.execute("delete from raw.plays_export")
    add_plays(con, crafted_rows())
    # The copy came with the fake week's table. Without it, a build that fails to make the
    # table leaves none, not November's.
    con.execute("drop table if exists marts.mart_monthly_top")
    con.close()
    raw_before = raw_snapshot(warehouse)

    builds = {}
    for zone in ZONES:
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


def run_dbt_build_of(work, warehouse, name, select):
    """One `dbt build` of the selected models and their tests, on the warehouse as it stands.

    A whole `dbt build` skips a model when a test on a model it reads fails. This builds the
    one model anyway, from the tables that are there, and runs the tests that read it.
    """
    home = work / "home"
    home.mkdir(exist_ok=True)
    target = work / f"target-{name}"
    result = subprocess.run(
        [
            str(DBT),
            "build",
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


def by_name(results):
    """dbt's results by the node's own name, without `model.backtrack.` or `test.backtrack.`."""
    return {uid.split(".")[2]: status for uid, status in results.items()}


# AC7: one row per user, New Zealand month and track, with the track's plays that month.


def test_the_crafted_months_are_the_ones_pythons_time_zone_data_gives():
    for user_id, played_at, track_id, month in CRAFTED_PLAYS:
        assert nz_day(micros(played_at)).strftime("%Y-%m") == month, (user_id, played_at, track_id)
    # And the two plays on a month's edge are in the month before by their UTC day.
    edges = [play for play in CRAFTED_PLAYS if play[1][5:10] in ("01-31", "06-30")]
    assert [(play[1][11:16], play[3]) for play in edges] == [
        ("10:55", "2027-01"),
        ("11:05", "2027-02"),
        ("11:30", "2027-06"),
        ("12:30", "2027-07"),
    ]
    for _, played_at, _, month in edges:
        in_utc = utc_day(micros(played_at)).strftime("%Y-%m")
        assert (in_utc != month) == (played_at[11:16] in ("11:05", "12:30"))


def test_the_table_written_out_by_hand_is_what_the_labels_give_in_python():
    labelled = [(user_id, month, track_id) for user_id, _, track_id, month in CRAFTED_PLAYS]
    assert mart_in_python(labelled) == EXPECTED
    assert sum(row[3] for row in EXPECTED) == len(CRAFTED_PLAYS) == 19
    assert len(EXPECTED) == 13


def test_the_crafted_table_is_the_one_written_out_by_hand(crafted):
    assert crafted["rows"] == EXPECTED


def test_the_fake_weeks_table_is_what_python_counts_from_fct_plays(built):
    assert built["result"].returncode == 0, built["result"].stdout
    plays = fact_plays(built["warehouse"])
    expected = mart_in_python(plays)

    found = top_tracks(built["warehouse"])

    assert found == expected
    # One user, with more plays than tracks: some track was played twice in a month. Until
    # the union the fake data was one month, November 2026. The fake export reaches back
    # over several years, so there are more months now, and November 2026 is still one.
    assert {row[0] for row in found} == {1}
    months = {row[1] for row in found}
    assert "2026-11" in months and len(months) > 3
    assert 5 < len(found) < len(plays)
    # The fake week has ties: fewer ranks than tracks, and a rank that is skipped.
    ranks = sorted({row[4] for row in found})
    assert ranks[0] == 1
    assert len(ranks) < len(found)
    assert ranks != list(range(1, len(ranks) + 1))


def test_plays_is_the_tracks_counted_row_count_in_fct_plays_for_that_user_and_month(
    built, crafted
):
    # Until the union this was every row of the track's: every play was the API's, and
    # every one counted. It is the counted rows now (pick 3 of ADR 0032).
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        counted = Counter(fact_plays(warehouse))
        found = top_tracks(warehouse)
        assert {row[:3]: row[3] for row in found} == dict(counted)
        # Every track with a counted play in the month has a row, not only the top few.
        assert len(found) == len(counted)


def test_a_play_that_does_not_count_adds_to_no_row_of_the_fake_table(built):
    every = Counter(
        (user_id, day.strftime("%Y-%m"), track_id)
        for user_id, day, track_id in query(
            built["warehouse"], "select user_id, date_nz, track_id from marts.fct_plays"
        )
    )
    counted = Counter(fact_plays(built["warehouse"]))
    found = {row[:3]: row[3] for row in top_tracks(built["warehouse"])}

    # The fake export has skipped and short plays: a track's month with one of them has
    # fewer plays in the mart than rows in the fact.
    fewer = [key for key in found if found[key] < every[key]]
    assert fewer
    # And a track's month with none that count has no row at all, never a row of 0.
    absent = set(every) - set(counted)
    assert absent
    assert not absent & set(found)
    assert min(found.values()) >= 1


def test_the_plays_add_up_to_the_counted_rows_of_fct_plays_for_each_user(built, crafted):
    # Until the union the sum was every row of fct_plays, and of stg_plays. A play that
    # doesn't count is still a row of both, so the sum is now the counted rows, and the
    # two models still hold the same number of rows as each other.
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        summed = query(
            warehouse,
            "select user_id, cast(sum(plays) as bigint) from marts.mart_monthly_top "
            "group by user_id order by all",
        )
        counted = query(
            warehouse,
            "select user_id, count(*) from marts.fct_plays where is_counted "
            "group by user_id order by all",
        )
        in_fact = query(
            warehouse, "select user_id, count(*) from marts.fct_plays group by user_id order by all"
        )
        in_staging = query(
            warehouse,
            "select user_id, count(*) from staging.stg_plays group by user_id order by all",
        )
        assert summed == counted
        assert in_fact == in_staging
        assert sum(count for _, count in summed) > 10
    # With no export every play counts, so the crafted sums are still every row.
    assert query(
        crafted["warehouse"],
        "select user_id, count(*) from marts.fct_plays group by user_id order by all",
    ) == [(1, 15), (2, 4)]
    # The fake data has plays that don't count, so its sum is short of its rows.
    assert query(
        built["warehouse"], "select count(*) from marts.fct_plays where not is_counted"
    )[0][0] > 0
    assert query(
        crafted["warehouse"],
        "select user_id, cast(sum(plays) as bigint) from marts.mart_monthly_top "
        "group by user_id order by all",
    ) == [(1, 15), (2, 4)]


def test_two_users_plays_of_one_track_in_one_month_are_two_rows_with_their_own_counts(crafted):
    january = {row[:1] + row[2:] for row in crafted["rows"] if row[1] == "2027-01"}
    assert (1, "track_a", 3, 1) in january
    assert (2, "track_a", 1, 2) in january
    assert (1, "track_b", 2, 2) in january
    assert (2, "track_b", 2, 1) in january
    # Put together, track_a would have four plays in one row, and track_b four as well.
    assert not [row for row in crafted["rows"] if row[3] == 4]
    # Ranked together, user 2's track_b would share rank 2 with user 1's tied tracks.
    assert [row[4] for row in crafted["rows"] if row[:3] == (2, "2027-01", "track_b")] == [1]


def test_a_track_played_in_two_months_has_a_row_in_each(crafted):
    track_a = [row for row in crafted["rows"] if row[0] == 1 and row[2] == "track_a"]
    assert track_a == [(1, "2027-01", "track_a", 3, 1), (1, "2027-02", "track_a", 1, 1)]
    track_f = [row for row in crafted["rows"] if row[2] == "track_f"]
    assert track_f == [(1, "2027-06", "track_f", 1, 2), (1, "2027-07", "track_f", 1, 1)]


def test_a_month_only_one_user_has_is_that_users_alone(crafted):
    assert [row for row in crafted["rows"] if row[1] == "2027-03"] == [
        (2, "2027-03", "track_h", 1, 1)
    ]
    assert {row[0] for row in crafted["rows"] if row[1] in ("2027-02", "2027-06", "2027-07")} == {1}


def test_with_no_plays_at_all_the_table_is_empty_and_the_build_passes(built, tmp_path):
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
    assert top_tracks(warehouse) == []
    described = query(warehouse, "describe marts.mart_monthly_top")
    assert {row[0]: row[1] for row in described} == TYPES


# AC7: a dbt test fails when the plays don't add up.


def test_the_totals_test_reads_the_fact_and_the_mart_and_passes_on_every_build(built, crafted):
    node = manifest(built["target"])["nodes"][f"test.backtrack.{TOTALS_TEST}"]
    assert "test_metadata" not in node  # a singular test: a .sql file, not a generic test
    assert sorted(node["depends_on"]["nodes"]) == [FACT_ID, MODEL_ID]
    assert node["config"]["severity"].lower() == "error"
    assert not node["config"]["store_failures"]
    for target in (built["target"], *(b["target"] for b in crafted["builds"].values())):
        assert statuses(target)[f"test.backtrack.{TOTALS_TEST}"] == "pass"


def damaged_mart(crafted, folder, name, *statements):
    """A copy of the built crafted warehouse with the mart changed by hand, and the totals test."""
    warehouse = folder / f"{name}.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    for statement in statements:
        con.execute(statement)
    con.close()
    return run_dbt_test(folder, warehouse, name, TOTALS_TEST)


def test_the_totals_test_passes_when_run_alone_on_the_untouched_crafted_warehouse(
    crafted, tmp_path
):
    # The same run as the ones below, with nothing changed: so what fails them is the change.
    result, target = damaged_mart(crafted, tmp_path, "untouched", "select 1")

    assert result.returncode == 0, result.stdout
    assert statuses(target) == {f"test.backtrack.{TOTALS_TEST}": "pass"}


@pytest.mark.parametrize(
    ("name", "statement"),
    [
        # What a join that repeats a play would do.
        (
            "one-too-many",
            "update marts.mart_monthly_top set plays = plays + 1 "
            "where user_id = 1 and year_month = '2027-01' and track_id = 'track_a'",
        ),
        # What a join that drops a play would do: here a whole row, a track played once.
        (
            "one-missing",
            "delete from marts.mart_monthly_top "
            "where user_id = 1 and year_month = '2027-07' and track_id = 'track_f'",
        ),
        # A user with plays and no row in the mart at all.
        ("user-missing", "delete from marts.mart_monthly_top where user_id = 2"),
        # A user the fact doesn't have.
        (
            "user-unknown",
            "insert into marts.mart_monthly_top values (3, '2027-01', 'track_a', 1, 1)",
        ),
    ],
)
def test_the_totals_test_fails_when_one_users_plays_do_not_add_up(
    crafted, tmp_path, name, statement
):
    result, target = damaged_mart(crafted, tmp_path, name, statement)

    assert result.returncode != 0
    assert failed_tests(target) == [TOTALS_TEST]
    # dbt says how many users differ, one, and prints no count of plays.
    assert f"FAIL 1 {TOTALS_TEST}" in result.stdout
    assert "Got 1 result, configured to fail if != 0" in result.stdout


def test_the_totals_test_fails_for_both_users_when_one_gains_the_play_another_loses(
    crafted, tmp_path
):
    # The two totals are equal again across everyone, so a test that compared one grand
    # total would pass.
    result, target = damaged_mart(
        crafted,
        tmp_path,
        "swapped",
        "update marts.mart_monthly_top set plays = plays + 1 "
        "where user_id = 1 and year_month = '2027-01' and track_id = 'track_a'",
        "update marts.mart_monthly_top set plays = plays - 1 "
        "where user_id = 2 and year_month = '2027-01' and track_id = 'track_b'",
    )

    assert result.returncode != 0
    assert failed_tests(target) == [TOTALS_TEST]
    assert f"FAIL 2 {TOTALS_TEST}" in result.stdout


def test_the_totals_test_returns_each_user_whose_plays_differ_and_nothing_else():
    returned = run_singular_test(
        TOTALS_TEST,
        {"fct_plays": "fact_stand_in", MODEL: "mart_stand_in"},
        [
            # The test counts the counted rows since the union (ADR 0032). Every row here
            # counted before it, and still does: the rows that don't are added after.
            "create table fact_stand_in "
            "(user_id integer, track_id varchar, is_counted boolean default true)",
            "create table mart_stand_in "
            "(user_id integer, year_month varchar, track_id varchar, plays integer)",
            """
            insert into fact_stand_in (user_id, track_id) values
                (1, 'track_ok'), (1, 'track_ok'), (1, 'track_other'),
                (2, 'track_short'), (2, 'track_short'),
                (4, 'track_fact_only'),
                (5, 'track_over')
            """,
            # Plays that don't count are in the fact and in no row of the mart. User 1 has
            # two and still adds up. User 6 has nothing else, and is not returned either:
            # no counted play and no row in the mart is 0 on both sides.
            """
            insert into fact_stand_in values
                (1, 'track_ok', false), (1, 'track_skipped', false),
                (6, 'track_never_counted', false)
            """,
            """
            insert into mart_stand_in values
                (1, '2027-01', 'track_ok', 1),
                (1, '2027-02', 'track_ok', 1),
                (1, '2027-02', 'track_other', 1),
                (2, '2027-01', 'track_short', 1),
                (3, '2027-01', 'track_mart_only', 1),
                (5, '2027-01', 'track_over', 2)
            """,
        ],
    )

    found = sorted((row["user_id"], row["fact_rows"], row["mart_plays"]) for row in returned)
    assert found == [
        # One play short, which is what a join that drops a play gives.
        (2, 2, 1),
        # A user only the mart has, and a user only the fact has.
        (3, 0, 1),
        (4, 1, 0),
        # One play too many, which is what a join that repeats a play gives.
        (5, 1, 2),
    ]
    # User 1's three plays add up across two months and two tracks, so user 1 is not returned.
    assert set(returned[0]) == {"user_id", "fact_rows", "mart_plays"}


def test_a_play_whose_day_is_outside_the_calendar_fails_the_totals_test(crafted, tmp_path):
    # It can't happen in real data: a play is fetched after it is played, and the calendar
    # runs to the last fetch. Here one more play of user 2's is dated a month after every
    # fetch, so its day is in no row of dim_date.
    warehouse = tmp_path / "outside.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    item = {
        "track": track_body("track_h"),
        "played_at": "2027-08-15T00:00:00.000Z",
        "context": None,
    }
    add_plays(con, [(2, SYNC_OF[2], FETCHED_AT[SYNC_OF[2]], 900, item)])
    con.close()

    # A whole build stops before the mart: the two foreign key tests from the facts to
    # dim_date fail, and dbt skips a model when a test on a model it reads has failed. So
    # the mart and its eight tests are skipped, and nothing else fails. The other mart that
    # reads fct_plays, mart_track_first_play (phase 4), doesn't read dim_date, so no failed
    # test is on all it reads: it is built, and its eight tests pass, its own foreign key to
    # dim_date among them, since the added play is not user 2's first of the track.
    result, target = run_dbt(tmp_path, warehouse, "outside", time_zone="UTC")

    assert result.returncode != 0
    assert by_name(not_passed(target)) == {
        **{name: "fail" for name in DAY_TESTS},
        MODEL: "skipped",
        **{name: "skipped" for name in MART_TESTS},
    }
    found = by_name(statuses(target))
    assert found[FIRST_PLAY_MART] == "success"
    assert {name: found[name] for name in FIRST_PLAY_TESTS} == dict.fromkeys(
        FIRST_PLAY_TESTS, "pass"
    )
    assert query(warehouse, "select count(*) from marts.fct_plays") == [(len(CRAFTED_PLAYS) + 1,)]

    # Built anyway, from the tables as they stand, the mart loses the play without a word:
    # the join to dim_date finds no day for it. Its key, its not_null tests and its foreign
    # key all pass. The totals test is the one that fails.
    result, target = run_dbt_build_of(tmp_path, warehouse, "outside-mart", MODEL)

    assert result.returncode != 0
    assert by_name(not_passed(target)) == {TOTALS_TEST: "fail"}
    assert by_name(statuses(target)) == {
        MODEL: "success",
        **{name: "pass" for name in MART_TESTS if name != TOTALS_TEST},
        TOTALS_TEST: "fail",
    }
    assert f"FAIL 1 {TOTALS_TEST}" in result.stdout
    # The mart is the crafted table, unchanged: user 2 has five plays and the mart counts four.
    assert top_tracks(warehouse) == EXPECTED
    assert query(warehouse, "select count(*) from marts.fct_plays where user_id = 2") == [(5,)]


# AC8: tied tracks share a rank and the next is skipped, and the month is New Zealand's.


def test_tied_tracks_share_a_rank_and_the_next_rank_is_skipped(crafted):
    january = [row[2:] for row in crafted["rows"] if row[:2] == (1, "2027-01")]
    assert january == [
        ("track_a", 3, 1),
        ("track_b", 2, 2),
        ("track_c", 2, 2),
        ("track_d", 1, 4),
        ("track_e", 1, 4),
    ]
    ranks = [rank for _, _, rank in january]
    # row_number() would give 1 to 5 and dense_rank() 1, 2, 2, 3, 3.
    assert ranks != [1, 2, 3, 4, 5]
    assert ranks != [1, 2, 2, 3, 3]
    # The most played track is rank 1, not the least.
    assert max(january, key=lambda row: row[1])[2] == 1


def test_every_rank_is_one_more_than_the_tracks_with_more_plays_that_month(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        found = top_tracks(warehouse)
        assert found
        for user_id, month, track_id, plays, rank in found:
            ahead = [r for r in found if r[:2] == (user_id, month) and r[3] > plays]
            assert rank == len(ahead) + 1, (user_id, month, track_id)
        # Every user's month has a rank 1.
        months = {row[:2] for row in found}
        assert {row[:2] for row in found if row[4] == 1} == months


def test_a_play_just_after_new_zealand_midnight_on_the_first_counts_in_that_month(crafted):
    # Summer: five past midnight on 1 February in New Zealand, 11:05 on 31 January in UTC.
    assert (1, "2027-02", "track_e", 1, 1) in crafted["rows"]
    # And the play ten minutes earlier, five to midnight on 31 January, is January's.
    assert (1, "2027-01", "track_e", 1, 4) in crafted["rows"]
    days = query(
        crafted["warehouse"],
        "select date_nz, cast(played_at at time zone 'UTC' as date) from marts.fct_plays "
        "where track_id = 'track_e' order by played_at",
    )
    assert [(str(nz), str(utc)) for nz, utc in days] == [
        ("2027-01-31", "2027-01-31"),
        ("2027-02-01", "2027-01-31"),
    ]


def test_in_winter_the_month_turns_at_noon_utc_not_at_eleven(crafted):
    # 11:30 UTC on 30 June is still June in New Zealand, which is 12 hours ahead in winter.
    # 12:30 UTC is July.
    assert (1, "2027-06", "track_f", 1, 2) in crafted["rows"]
    assert (1, "2027-07", "track_f", 1, 1) in crafted["rows"]
    assert [row for row in crafted["rows"] if row[1] == "2027-07"] == [
        (1, "2027-07", "track_f", 1, 1)
    ]


def test_the_same_rows_come_out_under_utc_los_angeles_and_auckland(crafted):
    for zone in ZONES:
        assert crafted["builds"][zone]["rows"] == EXPECTED, zone


@pytest.mark.parametrize("zone", ZONES)
def test_the_table_reads_the_same_under_any_session_time_zone(crafted, zone):
    assert top_tracks(crafted["warehouse"], zone) == EXPECTED


def test_every_month_in_the_table_is_a_month_of_the_calendar(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        months = {row[1] for row in top_tracks(warehouse)}
        calendar = {
            m for (m,) in query(warehouse, "select distinct year_month from marts.dim_date")
        }
        assert months and months <= calendar
    # The crafted calendar runs from January to July, and March to May have no play of
    # user 1's: a month with no plays has no row.
    assert {row[1] for row in crafted["rows"] if row[0] == 1} == {
        "2027-01",
        "2027-02",
        "2027-06",
        "2027-07",
    }


def model_sql():
    return split_sql((TRANSFORM / "models" / "marts" / f"{MODEL}.sql").read_text())


def test_the_model_ranks_within_a_users_month_by_plays_highest_first():
    code, comments = model_sql()
    windows = [window.strip() for window in re.findall(r"over\(([^)]*)\)", code)]
    assert windows == ["partition by user_id, year_month order by plays desc"]
    assert "cast(rank() over(" in code
    for other in ("row_number(", "dense_rank("):
        assert other not in code, other
    assert "cast(count(*) as integer) as plays" in code
    # The comments say what the owner is new to.
    for said in ("row_number()", "dense_rank()", "summary", TOTALS_TEST):
        assert said in comments, said


def test_the_month_comes_from_dim_date_and_never_from_played_at():
    code, _ = model_sql()
    assert "played_at" not in code
    assert "date_nz = calendar.date_day" in code
    assert "calendar.year_month" in code
    for conversion in ("time zone", "timezone", "strftime", "::", "date_trunc", "month("):
        assert conversion not in code, conversion
    for clock in CLOCKS:
        assert clock not in code, clock


def test_the_totals_test_reads_no_clock_and_turns_no_instant_into_a_day_or_text():
    # The singular test is SQL of this change too, so it is held to what the models are.
    code, _ = split_sql((TRANSFORM / "tests" / f"{TOTALS_TEST}.sql").read_text())
    assert "from {{ ref('fct_plays') }}" in code and "from {{ ref('mart_monthly_top') }}" in code
    for clock in CLOCKS:
        assert clock not in code, clock
    for conversion in ("time zone", "timezone", "strftime", "::", "date_trunc", "played_at"):
        assert conversion not in code, conversion


# AC9: the tests on the model, as the manifest shows them, and the two integer columns.


def attached(target):
    """The generic tests written under the model in the .yml, as (kind, column or expression)."""
    return sorted(
        (node["test_metadata"]["name"], node["test_metadata"]["kwargs"]["column_name"])
        for node in manifest(target)["nodes"].values()
        if node["resource_type"] == "test" and node.get("attached_node") == MODEL_ID
    )


def model_tests(target):
    return [
        node
        for node in manifest(target)["nodes"].values()
        if node["resource_type"] == "test" and node.get("attached_node") == MODEL_ID
    ]


def test_the_model_has_these_tests_and_no_others(built, crafted):
    assert attached(built["target"]) == [
        ("not_null", "plays"),
        ("not_null", "rank"),
        ("not_null", "track_id"),
        ("not_null", "user_id"),
        ("not_null", "year_month"),
        ("relationships", "track_id"),
        ("unique", KEY_EXPRESSION),
    ]
    assert sorted(node["name"] for node in model_tests(built["target"])) == sorted(
        name for name in MART_TESTS if name != TOTALS_TEST
    )
    # Every one of them is dbt's own, fails the build when it fails, and passed everywhere.
    for node in model_tests(built["target"]):
        assert node["test_metadata"].get("namespace") is None
        assert node["config"]["severity"].lower() == "error"
        assert not node["config"]["store_failures"]
        for target in (built["target"], *(b["target"] for b in crafted["builds"].values())):
            assert statuses(target)[node["unique_id"]] == "pass", node["unique_id"]
    # The totals test is the only other test that reads the mart.
    reading = sorted(
        node["name"]
        for node in manifest(built["target"])["nodes"].values()
        if node["resource_type"] == "test" and MODEL_ID in node["depends_on"]["nodes"]
    )
    assert reading == sorted(MART_TESTS)


def test_the_key_has_the_built_in_unique_test_on_one_expression_of_its_three_columns(
    built, crafted
):
    (unique,) = [
        node for node in model_tests(built["target"]) if node["test_metadata"]["name"] == "unique"
    ]
    expression = unique["test_metadata"]["kwargs"]["column_name"]
    assert expression == KEY_EXPRESSION
    for column in ("user_id", "year_month", "track_id"):
        assert column in expression, column
    assert unique["name"] == "mart_monthly_top_key_is_unique"
    # Attached to the model, not to one column.
    assert unique["column_name"] is None
    # It gives one value for each row of the crafted table, and the same value for the two
    # rows a repeat would make.
    values = query(crafted["warehouse"], f"select {expression} from marts.mart_monthly_top")
    assert len(set(values)) == len(values) == len(EXPECTED)
    assert ("1|2027-01|track_a",) in values and ("2|2027-01|track_a",) in values


def test_a_row_repeated_in_the_mart_fails_the_key_test(crafted, tmp_path):
    warehouse = tmp_path / "repeated.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute(
        "insert into marts.mart_monthly_top select * from marts.mart_monthly_top "
        "where user_id = 2 and year_month = '2027-03'"
    )
    con.close()

    result, target = run_dbt_test(tmp_path, warehouse, "repeated", "mart_monthly_top_key_is_unique")

    assert result.returncode != 0
    assert failed_tests(target) == ["mart_monthly_top_key_is_unique"]


def test_track_id_has_a_relationships_test_to_dim_track(built, crafted):
    (test,) = [
        node
        for node in model_tests(built["target"])
        if node["test_metadata"]["name"] == "relationships"
    ]
    assert test["name"] == TRACK_TEST
    assert test["column_name"] == "track_id"
    assert test["test_metadata"]["kwargs"]["to"] == "ref('dim_track')"
    assert test["test_metadata"]["kwargs"]["field"] == "track_id"
    assert sorted(test["depends_on"]["nodes"]) == ["model.backtrack.dim_track", MODEL_ID]
    # Every track in the mart is in dim_track, on both warehouses.
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        unknown = query(
            warehouse,
            "select count(*) from marts.mart_monthly_top where track_id not in "
            "(select track_id from marts.dim_track)",
        )
        assert unknown == [(0,)]


def test_a_track_the_dimension_lacks_fails_the_relationships_test(crafted, tmp_path):
    warehouse = tmp_path / "unknown-track.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute("delete from marts.dim_track where track_id = 'track_h'")
    con.close()

    result, target = run_dbt_test(tmp_path, warehouse, "unknown-track", TRACK_TEST)

    assert result.returncode != 0
    assert failed_tests(target) == [TRACK_TEST]


def test_the_table_has_exactly_its_five_columns_and_plays_and_rank_are_integers(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        described = query(warehouse, "describe marts.mart_monthly_top")
        assert [row[0] for row in described] == list(TYPES)
        assert {row[0]: row[1] for row in described} == TYPES
    # count(*) and rank() both give a bigint, so each is cast.
    assert TYPES["plays"] == TYPES["rank"] == "INTEGER"
    # About my listening, so it carries user_id (ADR 0025).
    assert list(TYPES)[0] == "user_id"


def test_rank_is_a_column_name_duckdb_and_dbt_take_without_quotes(built):
    # `rank` is also a function's name. The model, the .yml, dbt's not_null test on it and
    # the queries here all write it bare.
    code, _ = model_sql()
    assert ") as rank from" in code
    assert '"rank"' not in code
    yml = (TRANSFORM / "models" / "marts" / "_marts.yml").read_text()
    assert "      - name: rank\n" in yml
    assert by_name(statuses(built["target"]))["not_null_mart_monthly_top_rank"] == "pass"
    found = query(
        built["warehouse"],
        "select rank, count(*) from marts.mart_monthly_top where rank is not null "
        "group by rank order by rank",
    )
    assert found[0][0] == 1


# AC10: a table in `marts`, read from the fact and the calendar.


def test_mart_monthly_top_is_a_table_in_the_marts_schema(built):
    found = query(
        built["warehouse"],
        "select table_schema, table_name, table_type from information_schema.tables "
        f"where table_name = '{MODEL}'",
    )
    assert found == [("marts", MODEL, "BASE TABLE")]
    node = manifest(built["target"])["nodes"][MODEL_ID]
    assert node["config"]["materialized"] == "table"
    assert node["schema"] == "marts"
    assert node["original_file_path"] == "models/marts/mart_monthly_top.sql"
    assert statuses(built["target"])[MODEL_ID] == "success"


def test_the_model_reads_fct_plays_and_dim_date_with_ref_and_no_raw_table(built):
    node = manifest(built["target"])["nodes"][MODEL_ID]
    assert sorted(node["depends_on"]["nodes"]) == ["model.backtrack.dim_date", FACT_ID]
    assert node["sources"] == []


def test_nothing_new_lands_outside_staging_and_marts(built):
    made = query(
        built["warehouse"],
        "select table_schema, table_name, table_type from information_schema.tables "
        "where table_name in ('stg_playlists', 'dim_playlist', 'mart_monthly_top') order by all",
    )
    assert made == [
        ("marts", "dim_playlist", "BASE TABLE"),
        ("marts", "mart_monthly_top", "BASE TABLE"),
        ("staging", "stg_playlists", "VIEW"),
    ]
    schemas = query(
        built["warehouse"], "select distinct table_schema from information_schema.tables"
    )
    assert sorted(schema for (schema,) in schemas) == ["intermediate", "marts", "raw", "staging"]


# AC11: the model and every column is described, and the description states the grain.


def test_the_model_and_every_column_has_a_description(built):
    node = manifest(built["target"])["nodes"][MODEL_ID]
    assert node["description"].strip()
    # Every column the table has is documented, in the table's own order, and no other.
    assert list(node["columns"]) == list(TYPES)
    for name, column in node["columns"].items():
        assert column["description"].strip(), name
    assert node["patch_path"] == "backtrack://models/marts/_marts.yml"


def test_the_models_description_states_its_grain_and_how_a_tie_is_ranked(built):
    node = manifest(built["target"])["nodes"][MODEL_ID]
    said = " ".join(node["description"].split())
    assert said.startswith("Grain: one row per track per user per New Zealand month."), said
    for part in ("`user_id`", "`year_month`", "`track_id`", "`fct_plays`", "`dim_date`"):
        assert part in said, part
    rank = " ".join(node["columns"]["rank"]["description"].split())
    assert "share a rank" in rank and "skipped" in rank
    plays = " ".join(node["columns"]["plays"]["description"].split())
    assert "`fct_plays`" in plays


def test_the_marts_yml_says_what_it_holds():
    marts = (TRANSFORM / "models" / "marts" / "_marts.yml").read_text()
    header = marts.partition("version: 2")[0]
    for name in (MODEL, "dim_playlist", TOTALS_TEST):
        assert name in header, name
    assert "So far these are" not in header


# AC12: the builds pass, twice over, with no warning.


def test_the_crafted_build_passes_every_test_under_each_time_zone(crafted):
    for zone, build in crafted["builds"].items():
        assert build["result"].returncode == 0, build["result"].stdout
        assert not_passed(build["target"]) == {}, zone
        assert statuses(build["target"])[MODEL_ID] == "success", zone
        assert "WARN=0" in build["result"].stdout, zone
        assert "WARNING" not in build["result"].stdout, zone


def test_the_build_leaves_the_raw_tables_rows_unchanged(crafted):
    assert set(crafted["raw_before"]) == RAW_TABLES
    assert crafted["raw_before"]["plays_api"][1] == len(CRAFTED_PLAYS)
    assert raw_snapshot(crafted["warehouse"]) == crafted["raw_before"]


NEW_MODELS = {
    "stg_playlists": "staging.stg_playlists",
    "dim_playlist": "marts.dim_playlist",
    MODEL: "marts.mart_monthly_top",
}


def test_make_all_twice_passes_and_gives_the_same_rows_of_the_three_new_models(tmp_path):
    project_copy(tmp_path)
    for target in ("fake", "all"):
        result = run_make(tmp_path, target)
        assert result.returncode == 0, result.stdout + result.stderr
    warehouse = tmp_path / "data" / "fake" / "listening.duckdb"

    def rows():
        return {
            name: query(warehouse, f"select * from {relation} order by all")
            for name, relation in NEW_MODELS.items()
        }

    first = rows()
    # Two playlists answered, three played from, and more tracks than that in the month.
    assert len(first["stg_playlists"]) == 2
    assert len(first["dim_playlist"]) == 3
    assert len(first[MODEL]) > 5
    for name in NEW_MODELS:
        assert statuses(tmp_path / "transform" / "target")[f"model.backtrack.{name}"] == "success"
    assert not_passed(tmp_path / "transform" / "target") == {}

    # The same again: the load replaces the raw tables while the models exist, and the same
    # raw rows give the same rows.
    result = run_make(tmp_path, "all")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not_passed(tmp_path / "transform" / "target") == {}
    assert "WARN=0 ERROR=0 SKIP=0" in result.stdout
    assert "WARNING" not in result.stdout
    assert rows() == first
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
