"""What the Data health page says: the sync's runs, the gaps, the playlists and dbt's results.

The page's source queries and its own queries are run here with Python's DuckDB, on small
warehouses made up for the test (tests/dashboard_pages.py), under three session time
zones. What each should give is worked out by hand: the runs are written as times on a New
Zealand clock and the texts a page shows are written out. The dbt models behind the marts
are tested in tests/test_sync_runs.py, and the page's check block in
tests/test_dashboard_pages.py.

The last dbt build's results come from a file and not from the marts (ADR 0037).
`write_results` makes one up in dbt's shape, with a message, SQL and a path on every
result, so a test can see that none of them reaches the site.

The real builds at the end need Node and the installed packages, so they run on the
laptop and are skipped where there is no dashboard/node_modules.

Every time, playlist and name in this file is invented.
"""

import importlib.util
import json
import re
import shutil
import signal
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta

import duckdb
import pytest
from dashboard_pages import (
    DASHBOARD,
    EXPECTED_FROM,
    EXPECTED_RUNS,
    NZ,
    PAGES,
    QUERY_FAILED,
    RESULTS_PATH,
    ROOT,
    WARNING,
    WARNING_BLOCK,
    ZONES,
    Gap,
    Play,
    bare_figures,
    built_text,
    compiled,
    crafted_warehouse,
    load_sources,
    needs_node,
    nz_text,
    page_queries,
    run_page_query,
    source_queries,
    strict_build,
    write_results,
)
from dbt_runs import DBT, project_copy, python_module, run_make

PAGE = "data-health.md"
SCRIPT = DASHBOARD / "build_results_check.py"


@pytest.fixture(params=ZONES)
def zone(request):
    return request.param


def day_runs(day: str, count: int = EXPECTED_RUNS) -> list[str]:
    """The first `count` runs of one New Zealand day under the schedule, as UTC times.

    The schedule (ADR 0018): at 17 and 47 past, in the hours 0, 1 and 8 to 23, New Zealand
    time. That is 36 a day. A 37th, for a day with more, is a run at 02:17.
    """
    year, month, date = (int(part) for part in day.split("-"))
    slots = [(hour, minute) for hour in (0, 1, *range(8, 24)) for minute in (17, 47)]
    assert len(slots) == 36
    slots.append((2, 17))
    return [
        datetime(year, month, date, hour, minute, tzinfo=NZ)
        .astimezone(UTC)
        .strftime("%Y-%m-%dT%H:%M:%S")
        for hour, minute in slots[:count]
    ]


def site(zone, plays, last_day, *, results=None, **more):
    """The source step done on a crafted warehouse, with a results file of the test's own."""
    return load_sources(crafted_warehouse(plays, last_day, time_zone=zone, **more), results)


def source_rows(con, name):
    result = con.execute(f"select * from backtrack.{name}")
    columns = [column[0] for column in result.description]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def one(con, name):
    (row,) = run_page_query(con, PAGE, name)
    return row


def rows(con, name):
    return [tuple(row.values()) for row in run_page_query(con, PAGE, name)]


# A busy week, with one of everything the page can show. The warehouse holds seven days,
# 4 to 10 January 2027, all under the schedule. New Zealand is 13 hours ahead of UTC then.
FIRST_DAY = "2027-01-04"
LAST_DAY = "2027-01-10"
RUNS = [
    *day_runs("2027-01-04"),
    *day_runs("2027-01-05"),
    # One run short, one run more than a whole day, and a day with none at all.
    *day_runs("2027-01-06", 35),
    *day_runs("2027-01-07", 37),
    *day_runs("2027-01-09"),
    # The last day, not over yet: its last run is at 01:17.
    *day_runs("2027-01-10", 3),
]
# Loaded at 08:30 on the 10th, New Zealand time: 7 hours 13 minutes after the last run.
LOADED = "2027-01-09T19:30:00"
GAPS = [
    # Found at 09:47 on the 5th, and the export reaches past it.
    Gap("2027-01-04T20:17:00", "2027-01-04T20:47:00", filled=True),
    # Found at 13:17 on the 7th, and still open.
    Gap("2027-01-06T23:47:00", "2027-01-07T00:17:00", plays=50),
]
# A crafted play's instant is its day and hour read as UTC, plus a second for each play
# before it in the list. So "road-trip" was last played from at 14:00:01 UTC on the 9th.
PLAYS = [
    Play("2027-01-05", "song-a", hour=9, playlist="road-trip"),
    Play("2027-01-09", "song-b", hour=14, playlist="road-trip"),
    Play("2027-01-08", "song-d", hour=7, playlist="stale"),
    Play("2027-01-09", "song-c", hour=20, playlist="made-by-spotify"),
    Play("2027-01-10", "song-e", hour=1),
]
NAMES = {"made-by-spotify": None}
# "road-trip" was answered half an hour after its last play. "stale" was last answered
# six days before its last play. "made-by-spotify" never got an answer.
ANSWERS = {"road-trip": "2027-01-09T14:30:00", "stale": "2027-01-02T00:00:00"}
# A build that failed, finished at 08:45 on the 10th: a quarter of an hour after the load.
OUTCOMES = {
    "model.backtrack.fct_plays": "success",
    "model.backtrack.dim_track": "error",
    "model.backtrack.mart_monthly_top": "skipped",
    "test.backtrack.unique_dim_track_track_id.abc123": "fail",
    "test.backtrack.not_null_fct_plays_track_id.1a2b3c4d5e": "pass",
    "test.backtrack.accepted_values_x.ff00": "warn",
    # A status dbt doesn't have today. It must never count as a pass.
    "test.backtrack.some_new_status.aa": "partial success",
}
FINISHED = "2027-01-09T19:45:00"


def busy(zone, tmp_path, **changes):
    made = {
        "first_day": FIRST_DAY,
        "runs": RUNS,
        "loaded_at": LOADED,
        "gaps": GAPS,
        "playlists": NAMES,
        "playlist_answers": ANSWERS,
        **changes,
    }
    outcomes = made.pop("outcomes", OUTCOMES)
    finished = made.pop("finished_at", FINISHED)
    results = write_results(tmp_path / "run_results.json", outcomes, finished_at=finished)
    return site(zone, PLAYS, LAST_DAY, results=results, **made)


def quiet(zone):
    """One play, one run, no playlist, no gap, and a build that passed."""
    return site(zone, [Play(LAST_DAY, "song-a")], LAST_DAY)


def test_the_helper_writes_a_whole_day_of_the_schedule_as_utc():
    runs = day_runs("2027-01-05")
    assert len(runs) == 36 and len(set(runs)) == 36
    # 00:17 on the 5th in New Zealand is 11:17 on the 4th in UTC, and 23:47 is 10:47.
    assert runs[0] == "2027-01-04T11:17:00"
    assert runs[-1] == "2027-01-05T10:47:00"
    assert nz_text(runs[0]) == "5 January 2027, 00:17"
    assert nz_text(runs[-1]) == "5 January 2027, 23:47"
    # The pause: 01:47 to 08:17 is 6 hours 30 minutes.
    assert (nz_text(runs[3]), nz_text(runs[4])) == (
        "5 January 2027, 01:47",
        "5 January 2027, 08:17",
    )
    assert len(day_runs("2027-01-07", 37)) == 37
    # The two numbers the crafted mart is made with are the dbt project's own.
    project = (ROOT / "transform" / "dbt_project.yml").read_text(encoding="utf-8")
    assert f"  sync_runs_per_day: {EXPECTED_RUNS}\n" in project
    assert f'  sync_runs_per_day_from: "{EXPECTED_FROM}"\n' in project


# The sync's status: late only when the last run is more than 8 hours before the load.


@pytest.mark.parametrize(
    ("last_run", "loaded", "late", "hours"),
    [
        # Half an hour, the schedule's own step.
        ("2027-01-09T19:17:00", "2027-01-09T19:47:00", False, 0),
        # An ordinary night: 01:47 to 08:17.
        ("2027-01-09T12:47:00", "2027-01-09T19:17:00", False, 6),
        # Exactly 8 hours is not late. One microsecond more is.
        ("2027-01-09T12:00:00", "2027-01-09T20:00:00", False, 8),
        ("2027-01-09T12:00:00", "2027-01-09T20:00:00.000001", True, 8),
        ("2027-01-09T12:00:00", "2027-01-09T20:01:00", True, 8),
        ("2027-01-08T12:00:00", "2027-01-09T20:00:00", True, 32),
        # The longest quiet night, when the clocks go back (4 April 2027): 01:47 to 08:17
        # on the clock is 7 hours 30 minutes of time. Not late.
        ("2027-04-03T12:47:00", "2027-04-03T20:17:00", False, 7),
        # The same night, loaded at 09:48: the clock reads 8 hours 1 minute after 01:47,
        # and 9 hours 1 minute have passed. Late, by the instants.
        ("2027-04-03T12:47:00", "2027-04-03T21:48:00", True, 9),
        # The night the clocks go forward (26 September 2027), loaded at 09:30: the clock
        # reads 7 hours 43 minutes after 01:47, and 6 hours 43 minutes have passed.
        ("2027-09-25T13:47:00", "2027-09-25T20:30:00", False, 6),
        # And loaded at 10:48 that morning: 9 hours 1 minute on the clock, 8 hours 1 minute
        # of time. Late, though a count by the clock's own hours would be later still.
        ("2027-09-25T13:47:00", "2027-09-25T21:48:00", True, 8),
    ],
)
def test_the_sync_is_late_only_when_its_last_run_is_more_than_8_hours_before_the_load(
    zone, last_run, loaded, late, hours
):
    last_day = datetime.fromisoformat(last_run).replace(tzinfo=UTC).astimezone(NZ).date()
    con = site(
        zone,
        [],
        last_day.isoformat(),
        # An earlier run, so the last one is picked and not the only one.
        runs=["2026-12-20T00:17:00", last_run],
        loaded_at=loaded,
        first_day="2026-12-20",
    )

    (status,) = source_rows(con, "sync_status")

    assert status == {
        "last_run_nz": nz_text(last_run),
        "last_load_nz": nz_text(loaded),
        "runs": 2,
        "is_late": late,
        "hours_before_load": hours,
    }
    assert one(con, "sync")["word"] == ("✗ Late" if late else "✓ On schedule")


def test_the_status_texts_are_new_zealand_clock_times_across_a_clock_change(zone):
    # 12:47 UTC on 3 April 2027 is 01:47 on the 4th, in daylight time. Three hours later
    # the clocks have gone back, and 20:17 UTC is 08:17 standard time.
    con = site(
        zone, [], "2027-04-04", runs=["2027-04-03T12:47:00"], loaded_at="2027-04-03T20:17:00"
    )

    (status,) = source_rows(con, "sync_status")

    assert status["last_run_nz"] == "4 April 2027, 01:47"
    assert status["last_load_nz"] == "4 April 2027, 08:17"
    row = one(con, "sync")
    assert row["last_run"] == "last run 4 April 2027, 01:47"
    assert row["sentence"] == (
        "✓ As of the last load, on 4 April 2027, 08:17, the sync was on schedule. Its last "
        "run, on 4 April 2027, 01:47, was no more than 8 hours before that load. The longest "
        "pause the schedule leaves is 7 hours 30 minutes."
    )


def test_a_late_sync_says_how_long_before_the_load_its_last_run_was(zone):
    con = site(
        zone, [], LAST_DAY, runs=["2027-01-08T12:00:00"], loaded_at="2027-01-09T20:30:00"
    )

    row = one(con, "sync")

    assert row["word"] == "✗ Late"
    assert row["sentence"] == (
        "✗ As of the last load, on 10 January 2027, 09:30, the sync was late. Its last run, "
        "on 9 January 2027, 01:00, was more than 8 hours before that load (32 whole hours). "
        "The longest pause the schedule leaves is 7 hours 30 minutes."
    )


def test_with_no_run_at_all_the_status_is_one_row_and_the_page_says_no_run(zone):
    con = site(zone, [Play(LAST_DAY)], LAST_DAY, runs=[])

    assert source_rows(con, "sync_status") == [
        {
            "last_run_nz": None,
            "last_load_nz": None,
            "runs": 0,
            "is_late": None,
            "hours_before_load": None,
        }
    ]
    # No run: the mart of days is empty, and its source query still gives one row.
    assert source_rows(con, "sync_days") == [
        {
            "day": None,
            "day_label": None,
            "day_long": None,
            "runs": None,
            "expected_runs": None,
            "is_short": None,
        }
    ]
    row = one(con, "sync")
    assert (row["word"], row["last_run"]) == ("✗ No run", "no run is saved")
    assert row["sentence"] == "The sync has saved no run, so there is nothing to judge."
    assert (row["expected_runs"], row["runs_state"], row["expected_note"]) == (
        "No day to judge",
        "– No verdict",
        "no day in the last 30 has a verdict",
    )
    assert rows(con, "run_days") == []
    assert rows(con, "expected_line") == [(None, None, None)]
    assert rows(con, "short_days") == []
    assert one(con, "runs_note")["bars"] == "No run is saved, so there is no day to draw."


# Runs per day.


def test_each_of_the_busy_weeks_days_has_its_runs_and_its_verdict(zone, tmp_path):
    con = busy(zone, tmp_path)

    assert [tuple(row.values()) for row in source_rows(con, "sync_days")] == [
        ("2027-01-04", "4 Jan", "4 January 2027", 36, 36, False),
        ("2027-01-05", "5 Jan", "5 January 2027", 36, 36, False),
        ("2027-01-06", "6 Jan", "6 January 2027", 35, 36, True),
        # More than a whole day's runs is no fault.
        ("2027-01-07", "7 Jan", "7 January 2027", 37, 36, False),
        # A day with no run is a row, with a zero.
        ("2027-01-08", "8 Jan", "8 January 2027", 0, 36, True),
        ("2027-01-09", "9 Jan", "9 January 2027", 36, 36, False),
        # The last day is not over, so it is never called short.
        ("2027-01-10", "10 Jan", "10 January 2027", 3, 36, None),
    ]
    # The chart's rows, in day order: a short day has a mark in its label and in its
    # series' name, and its number is the bar's own. A day with no run has no bar to put a
    # number on, so its label says 0.
    assert rows(con, "run_days") == [
        ("2027-01-04", "4 Jan", 36, "Full day"),
        ("2027-01-05", "5 Jan", 36, "Full day"),
        ("2027-01-06", "▲ 6 Jan", 35, "▲ Short day"),
        ("2027-01-07", "7 Jan", 37, "Full day"),
        ("2027-01-08", "▲ 8 Jan: 0", 0, "▲ Short day"),
        ("2027-01-09", "9 Jan", 36, "Full day"),
        ("2027-01-10", "10 Jan", 3, "No verdict"),
    ]
    assert rows(con, "expected_line") == [(36, "Dashed line: the 36 runs a whole day has", "40")]
    # The short days, newest first, each with its number.
    assert rows(con, "short_days") == [
        ("▲ 8 January 2027", 0, 36, 36),
        ("▲ 6 January 2027", 35, 36, 1),
    ]
    note = one(con, "runs_note")
    assert note["short"] == "▲ 2 short days in the days with a verdict."
    assert "A whole day has 36 runs, on the two days the clocks change too." in note["verdicts"]
    assert "A run that failed saved nothing, so it is not counted here" in note["bars"]
    # After make load OFFLINE=1 the days since the last top-up look like a sync that stopped.
    assert (
        "A day can also be short because the load read an old local copy: make load OFFLINE=1 "
        "asks the bucket for no newer runs, so the days since that copy was last topped up "
        "show too few runs or none. A make load with the top-up puts them right."
    ) in note["bars"]
    # Six days have a verdict. 36 + 36 + 35 + 36 (the 37 counts as a whole day) + 0 + 36.
    row = one(con, "sync")
    assert row["expected_runs"] == "179 of 216"
    assert row["expected_note"] == "expected runs, over 6 days with a verdict"
    assert row["word"] == "✓ On schedule"
    assert row["last_run"] == "last run 10 January 2027, 01:17"


def test_the_days_are_the_last_30_up_to_the_loads_and_earlier_ones_have_no_verdict(zone):
    # dim_date runs from 1 December 2026 to 10 January 2027: 41 days. The schedule's first
    # whole day is 16 December.
    runs = [
        *day_runs("2026-12-05", 5),
        *day_runs("2026-12-13", 20),
        *day_runs("2026-12-15", 36),
        *day_runs("2026-12-16", 36),
        *day_runs("2026-12-17", 34),
        *day_runs("2027-01-10", 2),
    ]
    con = site(zone, [], LAST_DAY, runs=runs, first_day="2026-12-01")

    found = source_rows(con, "sync_days")

    # 30 days: 12 December to 10 January. The run on the 5th is in none of them.
    assert len(found) == 30
    assert [found[0]["day"], found[-1]["day"]] == ["2026-12-12", "2027-01-10"]
    assert [row["day"] for row in found] == sorted(row["day"] for row in found)
    by_day = {row["day"]: (row["runs"], row["expected_runs"], row["is_short"]) for row in found}
    # Before the schedule a day has its count and no verdict, however few its runs.
    assert by_day["2026-12-12"] == (0, None, None)
    assert by_day["2026-12-13"] == (20, None, None)
    assert by_day["2026-12-15"] == (36, None, None)
    assert by_day["2026-12-16"] == (36, 36, False)
    assert by_day["2026-12-17"] == (34, 36, True)
    assert by_day["2026-12-18"] == (0, 36, True)
    assert by_day["2027-01-10"] == (2, 36, None)
    labels = {row["day"]: row["day_label"] for row in found}
    assert (labels["2026-12-12"], labels["2027-01-10"]) == ("12 Dec", "10 Jan")
    # On the page: four days with no verdict before the schedule, and the last day.
    verdicts = [row[3] for row in rows(con, "run_days")]
    assert verdicts.count("No verdict") == 5
    assert verdicts.count("Full day") == 1
    assert verdicts.count("▲ Short day") == 24
    # 25 days have a verdict: 16 December to 9 January. Only 36 + 34 runs are there.
    row = one(con, "sync")
    assert row["expected_runs"] == "70 of 900"
    assert row["expected_note"] == "expected runs, over 25 days with a verdict"


def test_when_the_sync_has_stopped_each_day_since_is_on_the_page_and_short(zone):
    # The last run is at 23:47 on 5 January, and the warehouse is loaded on the 10th, five
    # minutes after midnight in New Zealand: still the 9th in UTC. dim_date ends on the 5th.
    runs = [run for day in ("2027-01-03", "2027-01-04", "2027-01-05") for run in day_runs(day)]
    con = site(
        zone, [], "2027-01-05", runs=runs, first_day="2027-01-03", loaded_at="2027-01-09T11:05:00"
    )

    assert rows(con, "run_days") == [
        ("2027-01-03", "3 Jan", 36, "Full day"),
        ("2027-01-04", "4 Jan", 36, "Full day"),
        ("2027-01-05", "5 Jan", 36, "Full day"),
        ("2027-01-06", "▲ 6 Jan: 0", 0, "▲ Short day"),
        ("2027-01-07", "▲ 7 Jan: 0", 0, "▲ Short day"),
        ("2027-01-08", "▲ 8 Jan: 0", 0, "▲ Short day"),
        ("2027-01-09", "▲ 9 Jan: 0", 0, "▲ Short day"),
        ("2027-01-10", "10 Jan: 0", 0, "No verdict"),
    ]
    assert [row[0] for row in rows(con, "short_days")] == [
        "▲ 9 January 2027",
        "▲ 8 January 2027",
        "▲ 7 January 2027",
        "▲ 6 January 2027",
    ]
    note = one(con, "runs_note")
    assert note["short"] == "▲ 4 short days in the days with a verdict."
    assert "Each bar is one New Zealand day, up to the day of the last load:" in note["bars"]
    assert "neither has the day of the last load, which was not over." in note["verdicts"]
    row = one(con, "sync")
    assert row["word"] == "✗ Late"
    assert row["expected_runs"] == "108 of 252"
    assert row["runs_state"] == "▲ Short days"
    assert row["expected_note"] == "expected runs, over 7 days with a verdict"


def test_a_sync_that_stopped_more_than_30_days_ago_shows_30_days_with_no_run(zone):
    con = site(
        zone,
        [],
        "2027-01-05",
        runs=day_runs("2027-01-05"),
        first_day="2027-01-05",
        loaded_at="2027-02-25T00:00:00",
    )

    found = source_rows(con, "sync_days")
    assert [found[0]["day"], found[-1]["day"], len(found)] == ["2027-01-27", "2027-02-25", 30]
    assert {row["runs"] for row in found} == {0}
    assert [row["is_short"] for row in found] == [True] * 29 + [None]
    assert one(con, "sync")["expected_runs"] == "0 of 1,044"
    # No bar has a length, and the axis still reaches past the line at 36.
    assert one(con, "expected_line")["axis_end"] == "40"
    assert one(con, "runs_note")["short"] == "▲ 29 short days in the days with a verdict."


def test_a_warehouse_from_before_the_schedule_shows_counts_and_no_verdict(zone):
    runs = [*day_runs("2026-11-07", 24), *day_runs("2026-11-08", 9)]
    con = site(zone, [], "2026-11-08", runs=runs, first_day="2026-11-02")

    assert [(row["day"], row["runs"]) for row in source_rows(con, "sync_days")] == [
        ("2026-11-02", 0),
        ("2026-11-03", 0),
        ("2026-11-04", 0),
        ("2026-11-05", 0),
        ("2026-11-06", 0),
        ("2026-11-07", 24),
        ("2026-11-08", 9),
    ]
    assert {row[3] for row in rows(con, "run_days")} == {"No verdict"}
    # No line at the expected runs, no short day, and nothing to judge.
    assert rows(con, "expected_line") == [(None, None, "30")]
    assert rows(con, "short_days") == []
    note = one(con, "runs_note")
    assert note["verdicts"] == (
        "None of these days is under the schedule the sync runs on now, so none has a "
        "verdict: each shows its count and no more."
    )
    assert note["short"] == "No day has a verdict, so there is none to call short."
    assert one(con, "sync")["expected_runs"] == "No day to judge"


def test_a_single_run_on_the_last_day_is_drawn_and_not_judged(zone):
    con = quiet(zone)

    assert rows(con, "run_days") == [("2027-01-10", "10 Jan", 1, "No verdict")]
    assert rows(con, "short_days") == []
    assert one(con, "runs_note")["short"] == "No day has a verdict, so there is none to call short."
    row = one(con, "sync")
    assert row["word"] == "✓ On schedule"
    assert row["last_run"] == "last run 10 January 2027, 14:00"
    assert row["expected_runs"] == "No day to judge"


def test_one_short_day_is_said_in_the_singular_and_none_gets_a_tick(zone):
    runs = [*day_runs("2027-01-08", 30), *day_runs("2027-01-09"), *day_runs("2027-01-10", 1)]
    con = site(zone, [], LAST_DAY, runs=runs, first_day="2027-01-08")
    assert one(con, "runs_note")["short"] == "▲ 1 short day in the days with a verdict."
    assert one(con, "sync")["expected_note"] == "expected runs, over 2 days with a verdict"
    assert one(con, "sync")["runs_state"] == "▲ Short day"

    runs = [*day_runs("2027-01-09"), *day_runs("2027-01-10", 1)]
    con = site(zone, [], LAST_DAY, runs=runs, first_day="2027-01-09")
    assert one(con, "runs_note")["short"] == "✓ No short day in the days with a verdict."
    row = one(con, "sync")
    assert row["expected_runs"] == "36 of 36"
    assert row["runs_state"] == "✓ No short day"
    assert row["expected_note"] == "expected runs, over 1 day with a verdict"


def test_the_short_days_are_listed_newest_first_by_the_day_and_not_by_its_text(zone):
    # Short days either side of a month's end. As text, "9 January" sorts after
    # "31 December" and "3 January" between "30 December" and "29 December".
    full = ("2026-12-30", "2027-01-02")
    days = [f"2026-12-{day}" for day in range(28, 32)]
    days += [f"2027-01-{day:02d}" for day in range(1, 10)]
    runs = [run for day in days for run in day_runs(day, 36 if day in full else 20)]
    con = site(zone, [], LAST_DAY, runs=[*runs, *day_runs(LAST_DAY, 1)], first_day="2026-12-28")

    assert [row["day"] for row in run_page_query(con, PAGE, "short_days")] == [
        "▲ 9 January 2027",
        "▲ 8 January 2027",
        "▲ 7 January 2027",
        "▲ 6 January 2027",
        "▲ 5 January 2027",
        "▲ 4 January 2027",
        "▲ 3 January 2027",
        "▲ 1 January 2027",
        "▲ 31 December 2026",
        "▲ 29 December 2026",
        "▲ 28 December 2026",
    ]
    # The chart's bars are in day order too, oldest first.
    labels = [row["day_label"] for row in run_page_query(con, PAGE, "run_days")]
    assert labels[:5] == ["▲ 28 Dec", "▲ 29 Dec", "30 Dec", "▲ 31 Dec", "▲ 1 Jan"]
    assert labels[-2:] == ["▲ 9 Jan", "10 Jan"]


# Possible gaps.


def test_the_gaps_are_listed_newest_first_with_both_run_times_and_a_status(zone, tmp_path):
    con = busy(zone, tmp_path)

    assert source_rows(con, "gaps") == [
        {
            "newest_first": 1,
            "run_before_nz": "7 January 2027, 12:47",
            "found_at_nz": "7 January 2027, 13:17",
            "plays": 50,
            "is_filled_by_export": False,
        },
        {
            "newest_first": 2,
            "run_before_nz": "5 January 2027, 09:17",
            "found_at_nz": "5 January 2027, 09:47",
            "plays": 50,
            "is_filled_by_export": True,
        },
    ]
    what = (
        "This run brought back 50 plays and none had been seen before, so plays between "
        "the two runs may be missing."
    )
    assert rows(con, "gap_rows") == [
        ("7 January 2027, 12:47", "7 January 2027, 13:17", what, "⚠ Open"),
        ("5 January 2027, 09:17", "5 January 2027, 09:47", what, "✓ Filled by the export"),
    ]
    assert rows(con, "gap_totals") == [(1, "⚠ Open", "of 2 found, 1 filled by the export")]


def test_newest_first_is_by_the_instant_and_not_by_the_text(zone):
    # "9 January" sorts after "10 January" as text. The gap found on the 10th is newest.
    gaps = [
        Gap("2027-01-08T20:17:00", "2027-01-08T20:47:00"),
        Gap("2027-01-09T20:17:00", "2027-01-09T20:47:00", plays=52),
        Gap("2026-12-30T20:17:00", "2026-12-30T20:47:00", filled=True),
    ]
    con = site(zone, [], "2027-01-10", gaps=gaps, first_day="2026-12-30")

    assert [row[1] for row in rows(con, "gap_rows")] == [
        "10 January 2027, 09:47",
        "9 January 2027, 09:47",
        "31 December 2026, 09:47",
    ]
    assert "52 plays" in rows(con, "gap_rows")[0][2]
    assert rows(con, "gap_totals") == [(2, "⚠ Open", "of 3 found, 1 filled by the export")]


def test_with_no_gap_the_source_gives_one_row_of_nulls_and_the_page_counts_none(zone):
    con = quiet(zone)

    assert source_rows(con, "gaps") == [
        {
            "newest_first": None,
            "run_before_nz": None,
            "found_at_nz": None,
            "plays": None,
            "is_filled_by_export": None,
        }
    ]
    assert rows(con, "gap_rows") == []
    assert rows(con, "gap_totals") == [(0, "✓ None open", "none found")]


def test_gaps_that_the_export_all_fills_leave_none_open(zone):
    gaps = [
        Gap("2027-01-08T20:17:00", "2027-01-08T20:47:00", filled=True),
        Gap("2027-01-09T20:17:00", "2027-01-09T20:47:00", filled=True),
    ]
    con = site(zone, [], LAST_DAY, gaps=gaps)

    assert rows(con, "gap_totals") == [(0, "✓ None open", "all 2 filled by the export")]
    assert {row[3] for row in rows(con, "gap_rows")} == {"✓ Filled by the export"}


# Playlists with no name, and the playlist answers.


def test_playlists_with_no_name_are_counted_as_information(zone, tmp_path):
    con = busy(zone, tmp_path)

    assert one(con, "nameless") == {
        "no_name": 1,
        # Information and not a fault, so its mark is neither a tick nor a warning.
        "state": "ℹ Information",
        "note": "of 3 played from",
        "sentence": (
            "1 of the 3 playlists played from has no name. This is information, not a fault: "
            "the sync can't read a playlist Spotify made, so it never gets a name. A playlist "
            'whose lookup failed shows here too. The other pages call each one "Spotify-made '
            'playlist".'
        ),
    }


def test_two_playlists_with_no_name_and_none(zone):
    plays = [Play(LAST_DAY, playlist=name) for name in ("made-one", "made-two", "mine")]
    con = site(zone, plays, LAST_DAY, playlists={"made-one": None, "made-two": None})
    row = one(con, "nameless")
    assert row["no_name"] == 2
    assert row["sentence"].startswith("2 of the 3 playlists played from have no name. ")

    con = site(zone, plays, LAST_DAY)
    row = one(con, "nameless")
    assert (row["no_name"], row["state"], row["note"]) == (0, "✓ All named", "of 3 played from")
    assert row["sentence"] == "Every playlist played from has a name: 3 in all."


def test_with_no_playlist_the_page_says_none_and_does_not_count_the_row_of_nulls(zone):
    con = quiet(zone)

    # playlists.sql gives one row of nulls when no play came from a playlist.
    assert [row["playlist_id"] for row in source_rows(con, "playlists")] == [None]
    assert one(con, "nameless") == {
        "no_name": 0,
        "state": "– Nothing to judge",
        "note": "no playlist played from yet",
        "sentence": "No play has been started from a playlist yet.",
    }
    assert source_rows(con, "playlist_answers") == [
        {"answered": 0, "behind": 0, "last_answer_nz": None, "last_play_nz": None}
    ]
    assert one(con, "answers") == {
        "word": "Nothing to judge",
        "last_saved": "no playlist has an answer",
        "sentence": (
            "No play has come from a playlist that has an answer, so there is nothing to judge."
        ),
    }


def test_an_answer_older_than_its_playlists_last_play_is_behind(zone, tmp_path):
    con = busy(zone, tmp_path)

    # Two playlists have an answer. "stale" has one older than its last play. The last
    # play of all came from "made-by-spotify", which has no answer and is not judged.
    assert source_rows(con, "playlist_answers") == [
        {
            "answered": 2,
            "behind": 1,
            "last_answer_nz": "10 January 2027, 03:30",
            "last_play_nz": "9 January 2027, between 14:00 and 15:00",
        }
    ]
    assert one(con, "answers") == {
        "word": "✗ Behind",
        "last_saved": "last saved 10 January 2027, 03:30",
        "sentence": (
            "✗ The last playlist answer was saved on 10 January 2027, 03:30. The last play "
            "from a playlist that has an answer was on 9 January 2027, between 14:00 and "
            "15:00. 1 of the 2 playlists with an answer have one older than their own last "
            "play, so answers have not kept up."
        ),
    }


@pytest.mark.parametrize(
    ("answered_at", "behind"),
    [
        # The crafted play's instant is 23:00:00 UTC on the 9th. An answer at that instant,
        # or after it, has kept up: a second after, and the day after. One a second before
        # has not, nor one a microsecond before. The dbt model's own tests
        # (tests/test_marts_playlist_answers.py) hold the comparison itself.
        ("2027-01-09T23:00:00", 0),
        ("2027-01-09T23:00:01", 0),
        ("2027-01-10T08:00:00", 0),
        ("2027-01-09T22:59:59", 1),
        ("2027-01-09T22:59:59.999999", 1),
    ],
)
def test_an_answer_at_or_after_the_last_play_has_kept_up(zone, answered_at, behind):
    # hour_nz is 23: the play is shown in the day's last hour.
    plays = [Play("2027-01-09", "song-a", hour=23, playlist="mine")]
    con = site(zone, plays, LAST_DAY, playlist_answers={"mine": answered_at})

    (found,) = source_rows(con, "playlist_answers")

    assert (found["answered"], found["behind"]) == (1, behind)
    assert found["last_play_nz"] == "9 January 2027, between 23:00 and 24:00"
    assert found["last_answer_nz"] == nz_text(answered_at)
    row = one(con, "answers")
    assert row["word"] == ("✗ Behind" if behind else "✓ Kept up")
    if not behind:
        assert row["sentence"] == (
            f"✓ The last playlist answer was saved on {nz_text(answered_at)}. The last play "
            "from a playlist that has an answer was on 9 January 2027, between 23:00 and "
            "24:00. Each of those playlists has an answer at least as new as its own last "
            "play, so answers have kept up."
        )


def test_a_skipped_play_counts_for_the_answers_and_an_unanswered_playlist_does_not(zone):
    plays = [
        Play("2027-01-06", "song-a", hour=5, playlist="mine"),
        # A play that doesn't count still had its playlist asked about.
        Play("2027-01-08", "song-b", hour=7, playlist="mine", counted=False),
        Play("2027-01-09", "song-c", hour=9, playlist="made-by-spotify"),
    ]
    con = site(
        zone,
        plays,
        LAST_DAY,
        playlists={"made-by-spotify": None},
        playlist_answers={"mine": "2027-01-07T00:00:00"},
    )

    (found,) = source_rows(con, "playlist_answers")

    assert (found["answered"], found["behind"]) == (1, 1)
    assert found["last_play_nz"] == "8 January 2027, between 07:00 and 08:00"


# The last dbt build's results.

RESULT_COLUMNS = ["kind", "name", "status", "outcome", "finished_at_nz"]


def test_each_result_has_its_kind_its_name_and_one_of_four_outcomes(zone, tmp_path):
    con = busy(zone, tmp_path)

    found = source_rows(con, "build_results")

    assert [list(row) for row in found] == [RESULT_COLUMNS] * 7
    assert sorted((row["kind"], row["name"], row["status"], row["outcome"]) for row in found) == [
        ("model", "dim_track", "error", "failed"),
        ("model", "fct_plays", "success", "passed"),
        ("model", "mart_monthly_top", "skipped", "skipped"),
        ("test", "accepted_values_x", "warn", "warned"),
        ("test", "not_null_fct_plays_track_id", "pass", "passed"),
        # A status this query doesn't know is a failure, never a pass.
        ("test", "some_new_status", "partial success", "failed"),
        ("test", "unique_dim_track_track_id", "fail", "failed"),
    ]
    # 19:45 UTC on the 9th is 08:45 on the 10th in New Zealand, whatever the session's zone.
    assert {row["finished_at_nz"] for row in found} == {"10 January 2027, 08:45"}


def test_no_message_sql_or_path_from_the_results_file_reaches_the_site(zone, tmp_path):
    results = write_results(tmp_path / "run_results.json", OUTCOMES, finished_at=FINISHED)
    written = results.read_text(encoding="utf-8")
    # The file holds all three, on every result, and a path in its own settings.
    for secret in ("SECRET-MESSAGE", "SECRET-SQL", "secret_relation", "SECRET-PATH"):
        assert secret in written, secret
    con = site(zone, PLAYS, LAST_DAY, results=results, runs=RUNS, loaded_at=LOADED)

    saved = json.dumps(source_rows(con, "build_results"))
    on_the_page = json.dumps(
        [run_page_query(con, PAGE, name) for name in page_queries(PAGE)], default=str
    )

    for text in (saved, on_the_page):
        assert "secret" not in text.lower()
        assert "got 3 results" not in text
    # The query names the three fields it reads, and no more of the file can be read.
    sql = source_queries()["build_results"]
    assert "'metadata': 'struct(generated_at varchar)'" in sql
    assert "'results': 'struct(unique_id varchar, status varchar)[]'" in sql
    for unread in ("message", "compiled_code", "relation_name", "invocation_command"):
        code = "\n".join(line.split("--")[0] for line in sql.splitlines())
        assert unread not in code, unread


@pytest.mark.parametrize(
    ("finished_at", "text"),
    [
        # Summer: 13 hours ahead. Winter: 12.
        ("2027-01-09T19:45:00", "10 January 2027, 08:45"),
        ("2027-07-01T11:59:00", "1 July 2027, 23:59"),
        ("2027-07-01T12:00:00", "2 July 2027, 00:00"),
        # Either side of the clocks going back at 14:00 UTC on 3 April 2027.
        ("2027-04-03T13:30:00", "4 April 2027, 02:30"),
        ("2027-04-03T14:30:00", "4 April 2027, 02:30"),
        # Either side of the clocks going forward at 14:00 UTC on 25 September 2027.
        ("2027-09-25T13:59:00", "26 September 2027, 01:59"),
        ("2027-09-25T14:00:00", "26 September 2027, 03:00"),
    ],
)
def test_the_builds_time_is_new_zealand_text_under_any_session_zone(
    zone, tmp_path, finished_at, text
):
    results = write_results(tmp_path / "run_results.json", finished_at=finished_at)
    con = site(zone, [], LAST_DAY, results=results)

    assert {row["finished_at_nz"] for row in source_rows(con, "build_results")} == {text}
    assert one(con, "build")["finished"] == f"finished {text}"


BUILD_COLUMNS = ["word", "finished", "sentence"]
AFTER_THE_LOAD = (
    "The last dbt build finished after the warehouse was last loaded: `make dashboard-build` "
    "makes sure of that before it builds, and writes no site when a load came later."
)


def test_the_page_does_not_judge_the_load_which_the_look_before_the_build_does(zone, tmp_path):
    # Whether a build followed the last load is made sure of before the site is built,
    # from the raw tables (dashboard/build_results_check.py). The marts only change when
    # a build runs, so no source query could tell. This one reads the file alone, and
    # gives the same rows whenever the marts say the load was.
    sql = source_queries()["build_results"]
    code = "\n".join(line.split("--")[0] for line in sql.splitlines())
    for unread in ("marts.", "loaded_at", " join "):
        assert unread not in code, unread
    passed = {"model.backtrack.a": "success"}
    for name, finished_at in (("before", "2026-12-31T00:00:00"), ("after", FINISHED)):
        folder = tmp_path / name
        folder.mkdir()
        con = busy(zone, folder, finished_at=finished_at, outcomes=passed)
        assert [list(row) for row in source_rows(con, "build_results")] == [RESULT_COLUMNS]
        row = one(con, "build")
        assert list(row) == BUILD_COLUMNS
        assert row["word"] == "✓ Passed"
    # With no run in the marts it is the same.
    results = write_results(tmp_path / "run_results.json")
    con = site(zone, [Play(LAST_DAY)], LAST_DAY, results=results, runs=[])
    assert one(con, "build")["word"] == "✓ Passed"

    # The page has no sentence, word or warning about a build older than the load, and
    # says in plain words what was made sure of. No query is behind that line.
    text = page_text()
    for gone in ("Not of this load", "older than the last load", "load_note", "is_older"):
        assert gone not in text, gone
    for unknowable in ("of the rows this site shows", "Is it of this load"):
        assert unknowable not in text, unknowable
    titled = '<h3 class="sentence-title">Last build</h3>\n<Status data={build} column=sentence />'
    assert f"\n{titled}\n" in text
    assert f"\n\n{AFTER_THE_LOAD}\n\n" in text


@pytest.mark.parametrize(
    ("outcomes", "said"),
    [
        (
            {"model.backtrack.a": "success", "test.backtrack.b.1": "pass"},
            "✓ The last dbt build, finished on 10 January 2027, 08:45, passed: no model or "
            "test failed.",
        ),
        # A build that warned, or skipped something, did not fail, and the sentence says
        # what it did: it never says that every model and test passed.
        (
            {"model.backtrack.a": "success", "test.backtrack.b.1": "warn"},
            "✓ The last dbt build, finished on 10 January 2027, 08:45, passed: no model or "
            "test failed, and 1 warned.",
        ),
        (
            {
                "model.backtrack.a": "success",
                "test.backtrack.b.1": "warn",
                "test.backtrack.c.2": "warn",
            },
            "✓ The last dbt build, finished on 10 January 2027, 08:45, passed: no model or "
            "test failed, and 2 warned.",
        ),
        (
            {"model.backtrack.a": "success", "test.backtrack.b.1": "skipped"},
            "✓ The last dbt build, finished on 10 January 2027, 08:45, passed: no model or "
            "test failed, and 1 was skipped.",
        ),
        (
            {"model.backtrack.a": "skipped", "test.backtrack.b.1": "skipped"},
            "✓ The last dbt build, finished on 10 January 2027, 08:45, passed: no model or "
            "test failed, and 2 were skipped.",
        ),
        (
            {
                "model.backtrack.a": "success",
                "test.backtrack.b.1": "warn",
                "model.backtrack.c": "skipped",
                "test.backtrack.d.2": "skipped",
            },
            "✓ The last dbt build, finished on 10 January 2027, 08:45, passed: no model or "
            "test failed, 1 warned and 2 were skipped.",
        ),
        # A build that failed says how many failed, whatever else warned or was skipped.
        (
            {
                "model.backtrack.a": "error",
                "test.backtrack.b.1": "skipped",
                "test.backtrack.c.2": "warn",
                "test.backtrack.d.3": "pass",
            },
            "✗ The last dbt build, finished on 10 January 2027, 08:45, failed: 1 of its 4 "
            "models and tests failed.",
        ),
    ],
)
def test_the_builds_sentence_says_what_warned_and_what_was_skipped(zone, tmp_path, outcomes, said):
    con = busy(zone, tmp_path, outcomes=outcomes)

    row = one(con, "build")

    assert row["sentence"] == said
    assert row["word"] == ("✗ Failed" if said.startswith("✗") else "✓ Passed")
    assert "every one" not in page_text()


def test_a_failed_build_says_so_names_what_failed_and_counts_each_outcome(zone, tmp_path):
    con = busy(zone, tmp_path)

    assert one(con, "build") == {
        "word": "✗ Failed",
        "finished": "finished 10 January 2027, 08:45",
        "sentence": (
            "✗ The last dbt build, finished on 10 January 2027, 08:45, failed: 3 of its 7 "
            "models and tests failed."
        ),
    }
    assert rows(con, "result_counts") == [
        ("✓ Passed", 2),
        ("✗ Failed", 3),
        ("⚠ Warned", 1),
        ("– Skipped", 1),
    ]
    # Failed first, then warned, then skipped: each by kind and name.
    assert rows(con, "not_passed") == [
        ("dim_track", "Model", "✗ Failed"),
        ("some_new_status", "Test", "✗ Failed"),
        ("unique_dim_track_track_id", "Test", "✗ Failed"),
        ("accepted_values_x", "Test", "⚠ Warned"),
        ("mart_monthly_top", "Model", "– Skipped"),
    ]
    # The warning every page holds counts the same failures, and says the same of them.
    assert one(con, "build_warning") == {
        "failed": 3,
        "what_failed": "3 of its 7 models and tests failed.",
    }


@pytest.mark.parametrize(
    ("outcomes", "word", "counts", "named"),
    [
        # A warning alone is not a failure, and it is named.
        (
            {"model.backtrack.a": "success", "test.backtrack.b.1": "warn"},
            "✓ Passed",
            [1, 0, 1, 0],
            [("b", "Test", "⚠ Warned")],
        ),
        # One error is a failure, and what it skipped is shown as skipped.
        (
            {"model.backtrack.a": "error", "test.backtrack.b.1": "skipped"},
            "✗ Failed",
            [0, 1, 0, 1],
            [("a", "Model", "✗ Failed"), ("b", "Test", "– Skipped")],
        ),
        ({"test.backtrack.b.1": "fail"}, "✗ Failed", [0, 1, 0, 0], [("b", "Test", "✗ Failed")]),
        # Everything passed: nothing is named.
        (
            {"model.backtrack.a": "success", "test.backtrack.b.1": "pass"},
            "✓ Passed",
            [2, 0, 0, 0],
            [],
        ),
    ],
)
def test_a_build_failed_when_a_model_or_a_test_is_error_or_fail(
    zone, tmp_path, outcomes, word, counts, named
):
    con = busy(zone, tmp_path, outcomes=outcomes)

    assert one(con, "build")["word"] == word
    assert [row[1] for row in rows(con, "result_counts")] == counts
    assert [row[0] for row in rows(con, "result_counts")] == [
        "✓ Passed",
        "✗ Failed",
        "⚠ Warned",
        "– Skipped",
    ]
    assert rows(con, "not_passed") == named
    # The warning every page holds is drawn when its query counts a failure: exactly when
    # this page's tile says the build failed, and with the count this page's table gives.
    warning = one(con, "build_warning")
    assert warning["failed"] == counts[1]
    assert (warning["failed"] > 0) == (word == "✗ Failed")


def test_on_the_fake_warehouse_the_counts_are_dbts_own_result_line(built, tmp_path, zone):
    # The `built` warehouse and its results file are dbt's own, from one clean build.
    copy = tmp_path / "listening.duckdb"
    shutil.copy(built["warehouse"], copy)
    con = duckdb.connect(str(copy))
    con.execute(f"set TimeZone = '{zone}'")
    load_sources(con, built["target"] / "run_results.json")

    line = re.search(
        r"Done\. PASS=(\d+) WARN=(\d+) ERROR=(\d+) SKIP=(\d+)", built["result"].stdout
    )
    passed, warned, failed, skipped = (int(number) for number in line.groups())

    assert passed > 0 and (warned, failed, skipped) == (0, 0, 0)
    assert rows(con, "result_counts") == [
        ("✓ Passed", passed),
        ("✗ Failed", failed),
        ("⚠ Warned", warned),
        ("– Skipped", skipped),
    ]
    assert rows(con, "not_passed") == []
    row = one(con, "build")
    assert list(row) == BUILD_COLUMNS
    assert row["word"] == "✓ Passed"
    assert row["sentence"].endswith(", passed: no model or test failed.")
    # The page's other queries run on dbt's own marts too, and the fake week has no gap.
    assert rows(con, "gap_totals") == [(0, "✓ None open", "none found")]
    assert one(con, "answers")["word"] == "✓ Kept up"
    # The fake sync's last run is in November 2026 and the warehouse is loaded today, so
    # the last 30 days have no run, and each under the schedule but today's is short.
    ((loaded,),) = con.execute("select max(loaded_date_nz) from marts.fct_sync_runs").fetchall()
    judged = min((loaded - date.fromisoformat(EXPECTED_FROM)).days, 29)
    assert one(con, "sync")["word"] == "✗ Late"
    assert one(con, "sync")["expected_runs"] == f"0 of {judged * EXPECTED_RUNS:,}"
    assert len(rows(con, "short_days")) == judged
    assert [row[2] for row in rows(con, "run_days")] == [0] * 30


# What the page's rules are, read from its text.


def page_text():
    return (PAGES / PAGE).read_text(encoding="utf-8")


def test_every_query_of_the_page_is_one_this_file_runs():
    # A query added to the page with no test would count unchecked. `checks` is run by
    # tests/test_dashboard_pages.py.
    assert sorted(page_queries(PAGE)) == [
        "answers",
        "build",
        "build_warning",
        "checks",
        "expected_line",
        "gap_rows",
        "gap_totals",
        "nameless",
        "not_passed",
        "result_counts",
        "run_days",
        "runs_note",
        "short_days",
        "sync",
    ]
    this_file = (ROOT / "tests" / "test_dashboard_data_health.py").read_text(encoding="utf-8")
    for name in set(page_queries(PAGE)) - {"checks"}:
        assert f'(con, "{name}")' in this_file, name


def test_the_page_has_no_picker_and_says_its_times_are_new_zealands():
    text = page_text()

    pickers = ("ButtonGroup", "Dropdown", "TextInput", "DateRange", "DateInput", "PeriodFilter")
    for picker in (*pickers, "inputs."):
        assert picker not in text, picker
    assert (
        "\nThis page is about the pipeline and not about a period, so it has no period "
        "filter. Every time on it is New Zealand time.\n"
    ) in text
    # The check block's first count is named for what it is counted from.
    assert "from_the_sites_rows: \"From the site's rows\"" in text
    assert "On the pages" not in text and "on_the_pages" not in text
    # The page says what a short day means and that a failed run isn't counted, what a
    # gap is, and that a playlist with no name is no fault.
    for said in (
        "A run that failed saved nothing, so it is",
        "A day with fewer is short:",
        "Nothing says a play was lost, only that one could have been.",
        "A gap is filled by the export when the export's last play is at or after the run "
        "that found it",
        "This is information, not a fault:",
        "A playlist that was deleted or made private after its last play can't be answered "
        "again, so it can stay behind for good, though every other answer keeps up.",
        "A build failed when a model or a test failed. A warning alone is not a failure.",
        "The sync is judged as of the last load",
    ):
        assert said in text, said


def test_the_page_works_out_no_day_hour_or_time_and_every_status_has_an_icon_and_a_word():
    queries = page_queries(PAGE)
    for name, sql in queries.items():
        code = "\n".join(line.split("--")[0] for line in sql.splitlines()).lower()
        # No clock, no zone, and nothing that turns an instant or a date into another.
        for forbidden in (
            "time zone",
            "timezone",
            "strftime",
            "strptime",
            "now()",
            "current_",
            "today",
            "date_trunc",
            "date_part",
            "extract(",
            "interval",
            "epoch",
            "timestamp",
        ):
            assert forbidden not in code, f"{name}: {forbidden}"
    # Each status is a mark and a word, never a colour alone.
    text = page_text()
    for status in (
        "'✓ On schedule'",
        "'✗ Late'",
        "'▲ Short day'",
        "'⚠ Open'",
        "'✓ Filled by the export'",
        "'✓ Kept up'",
        "'✗ Behind'",
        "'✓ Passed'",
        "'✗ Failed'",
        "'⚠ Warned'",
        "'– Skipped'",
        "'✓ No short day'",
        "'▲ Short days'",
        "'– No verdict'",
        "'✓ None open'",
        "'ℹ Information'",
        "'✓ All named'",
        "'– Nothing to judge'",
    ):
        assert status in text, status
    # The chart: one bar a day in day order, each with its number, a whole-number axis,
    # and a line at the runs expected, drawn only when a day has an expectation.
    (chart,) = re.findall(r"<BarChart [^>]*>", text)
    for setting in (
        "data={run_days}",
        "x=day_label",
        "y=runs",
        "yFmt=num0",
        "series=verdict",
        "sort=false",
        "labels=true",
        "labelFmt=num0",
        # One number a bar, at its end: the chart would draw a second inside it.
        "seriesLabels=false",
        # The days are down the side, each on a line of its own, so a label is whole at a
        # phone's width. Along the bottom 30 of them were cut to "2...". The chart is tall
        # enough for 30 lines of text, and the chart library leaves none out then.
        "chartAreaHeight=130",
        "swapXY=true",
        "echartsOptions={{backgroundColor: 'transparent', xAxis: {minInterval: 1}}}",
        # A verdict keeps its colour whichever day is first.
        "seriesColors={{'Full day': 'primary', '▲ Short day': 'accent', "
        "'No verdict': 'base-content-muted'}}",
        # The line's name is under the title: on the line it sat on the bars' numbers.
        "subtitle={expected_line[0]?.label}",
        "yMax={Number(expected_line[0]?.axis_end) || undefined}",
        "emptySet=pass",
    ):
        assert setting in chart, setting
    assert (
        "{#if expected_line[0]?.runs > 0}\n"
        "    <ReferenceLine data={expected_line} y=runs hideValue=true />\n"
        "{/if}\n</BarChart>"
    ) in text
    # Every list and the chart have an empty state, so a build with nothing to list passes.
    assert 'emptySet=pass emptyMessage="' in chart
    for component in re.findall(r"<StatusList [^>]*>", text):
        assert re.search(r' empty="[^"]+"', component), component


def test_every_query_is_read_by_a_component_outside_any_if():
    # A query read only inside an {#if} that is off is not run by the strict build, and a
    # mistake in it would pass. `expected_line` is read by the {#if} itself.
    # What the page draws starts with the warning every page holds, whose {#if} reads its
    # query (tests/test_dashboard_pages.py), and then the page's first sentence.
    drawn_text = page_text().rpartition("\n```\n")[2]
    assert drawn_text.startswith(f"\n{WARNING_BLOCK}\nThis page is about the pipeline")
    read = set(re.findall(r"data=\{(\w+)\}", drawn_text))
    read |= set(re.findall(r"\{#if (\w+)\[0\]", drawn_text))
    assert read == set(page_queries(PAGE))
    # Two {#if}s on the page, the warning's and the one around the line at the expected
    # runs, and no {:else}.
    text = drawn_text.split(WARNING_BLOCK, 1)[1]
    assert drawn_text.count("{#if ") == 2 and text.count("{#if ") == 1
    assert "{:else" not in drawn_text
    # What only the closed section reads is not drawn while the site is built, so a mistake
    # there would pass: each query it reads is read above it too.
    above, closed = text.split('<Details title="How this is counted">')
    assert set(re.findall(r"data=\{(\w+)\}", closed)) == {"runs_note"}
    assert set(re.findall(r"data=\{(\w+)\}", above)) >= set(page_queries(PAGE)) - {WARNING}
    # No query is planted twice, and none but the check's and the warning's is left out. The
    # warning's is planted on every page at once, in tests/test_dashboard_pages.py.
    assert sorted(PLANTED) == sorted(set(page_queries(PAGE)) - {"checks", WARNING})


# What draws each query. The queries are held above, and the built page can't hold all that a
# list or the chart shows of them. So every tile, every line with a sentence, every list and
# the chart are held here as the page writes them, and each column one of them names is a
# column its query gives.
TILES = [
    '<StatusTile data={sync} title="Sync, as of the last load" value=word note=last_run />',
    '<StatusTile data={sync} title="Runs in the last 30 days" value=expected_runs '
    "state=runs_state note=expected_note />",
    '<StatusTile data={build} title="Last build" value=word note=finished />',
    '<StatusTile data={gap_totals} title="Possible gaps still open" value=open_gaps state=state '
    "note=note />",
    '<StatusTile data={nameless} title="Playlists with no name" value=no_name state=state '
    "note=note />",
    '<StatusTile data={answers} title="Playlist answers" value=word note=last_saved />',
]
LABEL = '<h3 class="sentence-title">{}</h3>'
SENTENCES = [
    # Each under its own label, as it was after it: the label, then the sentence.
    f"{LABEL.format('Sync status')}\n<Status data={{sync}} column=sentence />",
    f"{LABEL.format('Playlists with no name')}\n<Status data={{nameless}} column=sentence />",
    f"{LABEL.format('Playlist answers')}\n<Status data={{answers}} column=sentence />",
    '<StatusList data={short_days} title="Short days" empty="No short day to list." name=day '
    "facts={{runs: 'Runs saved', expected: 'Expected', missing: 'Missing'}} rows={8}>\n"
    "<Status data={runs_note} column=short />",
    '<StatusList data={result_counts} title="The last dbt build" '
    'empty="The build gave no results." name=result count=models_and_tests '
    'countTitle="Models and tests" countOne="model or test">\n'
    f"{LABEL.format('Last build')}\n<Status data={{build}} column=sentence />",
]
VALUE_LINES = [
    # The warning every page holds, above everything else.
    WARNING_BLOCK.splitlines()[4],
    # And two in the closed section.
    "What the bars are: <Value data={runs_note} column=bars />",
    "What a verdict is: <Value data={runs_note} column=verdicts />",
]
CHART = (
    "<BarChart data={run_days} x=day_label y=runs yFmt=num0 series=verdict sort=false "
    "swapXY=true labels=true seriesLabels=false labelFmt=num0 chartAreaHeight=130 "
    "seriesColors={{'Full day': 'primary', '▲ Short day': 'accent', "
    "'No verdict': 'base-content-muted'}} "
    "subtitle={expected_line[0]?.label} "
    'yMax={Number(expected_line[0]?.axis_end) || undefined} yAxisTitle="Runs" '
    "echartsOptions={{backgroundColor: 'transparent', xAxis: {minInterval: 1}}} "
    'emptySet=pass emptyMessage="No run is saved yet.">'
)
# Each list, whole: its title, what it says when there is nothing to list, and which column
# is the name, the line under it, the figures with their words, and the mark at the end.
LISTS = [
    SENTENCES[3].split("\n")[0],
    '<StatusList data={gap_rows} title="Possible gaps" '
    'empty="No possible gap: no run brought back 50 plays it had not seen before." name=status '
    "facts={{run_before: 'Run before', found_at: 'Run that found it'}} detail=what rows={8} />",
    SENTENCES[4].split("\n")[0],
    '<StatusList data={not_passed} title="What did not pass" '
    'empty="Every model and test passed." name=name detail=kind status=result rows={10} />',
    '<StatusList data={checks} title="The site\'s rows against the marts" '
    'empty="Nothing to check: the warehouse gave no figures." name=figure '
    "facts={{from_the_sites_rows: \"From the site's rows\", "
    "in_the_marts: 'Counted again from the marts'}} status=result />",
]


AS_WRITTEN = {
    "tiles": TILES,
    "sentences": SENTENCES,
    "values": VALUE_LINES,
    "charts": [CHART],
    "lists": LISTS,
}


def drawn(text):
    """What a page's text draws: its tiles, its sentences with the line that names each, its
    lines with a <Value>, its chart and its lists."""
    lines = text.splitlines()
    sentences = []
    for number, line in enumerate(lines):
        if line.startswith("<Status "):
            above = lines[number - 1]
            opens = lines[number - 2]
            named = [opens, above] if opens.startswith("<StatusList ") else [above]
            sentences.append("\n".join([*named, line]))
    return {
        "tiles": [line for line in lines if line.startswith("<StatusTile ")],
        "sentences": sentences,
        "values": [line for line in lines if "<Value " in line],
        "charts": [line for line in lines if line.startswith("<BarChart ")],
        "lists": [line for line in lines if line.startswith("<StatusList ")],
    }


def columns_of(con, name):
    """The columns one of the page's queries gives, in order, whether or not it gives a row."""
    return [column[0] for column in con.execute(compiled(page_queries(PAGE), name, {})).description]


def test_every_tile_sentence_list_and_the_chart_is_drawn_as_written():
    text = page_text()

    assert drawn(text) == AS_WRITTEN
    # Nothing else on the page shows a query: these are all of its components but the
    # line at the expected runs, which the chart's own test holds, and the alert around
    # the warning every page holds.
    assert VALUE_LINES[0].startswith("⚠ The last dbt build failed: <Value data={build_warning} ")
    components = re.findall(r"<([A-Z]\w+)[ >]", text)
    counted = {name: components.count(name) for name in set(components)}
    assert counted == {
        "Alert": 1,
        "BarChart": 1,
        "Card": 3,
        "Details": 1,
        "ReferenceLine": 1,
        "Status": 5,
        "StatusList": 5,
        "StatusTile": 6,
        "Value": 3,
    }


def test_every_part_is_in_a_titled_card_and_every_explanation_in_the_closed_section():
    text = page_text().split(WARNING_BLOCK, 1)[1]
    above, closed = text.split('\n<Details title="How this is counted">\n')
    assert closed.count("</Details>") == 1
    # Three cards of the page's own, and the five lists, which are cards themselves.
    assert re.findall(r"<Card (.*)>", above) == [
        'title="The sync"',
        'title="Playlists"',
        'title="Runs per day" note="Runs saved on each of the last 30 days"',
    ]
    # The boxes in order, each by its columns. Each that holds a chart or a long name can be
    # narrower than what is in it, and the chart is inside its card.
    boxes = re.findall(
        r'<(?:div class="(.*?)"|(/?(?:div|Card)|StatusTile|StatusList|BarChart)\b)', above
    )
    shape = " ".join(
        f"[{columns}:" if columns else {"/div": "]", "Card": "Card(", "/Card": ")"}.get(tag, tag)
        for columns, tag in boxes
    )
    assert shape == (
        "[flex flex-col gap-6: "
        f"[stat-cards six: {' '.join(['StatusTile'] * 6)} ] "
        "[grid grid-cols-1 gap-6 lg:grid-cols-3: "
        "[grid min-w-0 grid-rows-[auto_1fr] gap-6: Card( ) Card( ) ] "
        "[grid min-w-0 lg:col-span-2: Card( BarChart ) ] ] "
        "[grid grid-cols-1 gap-6 lg:grid-cols-2: StatusList StatusList ] "
        "[grid grid-cols-1 gap-6 lg:grid-cols-3: StatusList StatusList StatusList ]"
    )
    # No Markdown heading, no stock table, and one line of text outside a card: the one under
    # the page's title, where the other pages say which days they show.
    assert not re.search(r"^#|DataTable|BigValue", above, re.MULTILINE)
    said = [line for line in above.splitlines() if line and not line.startswith(("<", "{", " "))]
    assert said == [
        "This page is about the pipeline and not about a period, so it has no period filter. "
        "Every time on it is New Zealand time."
    ]
    # What the page used to say under its figures, each still said once.
    for sentence in (
        "Nothing here knows the time now. The sync is judged as of the last load: the last time "
        "`make load` filled the warehouse.",
        "Spotify hands the sync the last 50 plays and no more. When a run brings back 50 plays "
        "and has seen none of them before, plays older than those 50 may have been missed. Each "
        "such run is listed under Possible gaps, newest first, with the run before it. Nothing "
        "says a play was lost, only that one could have been. A gap is filled by the export when "
        "the export's last play is at or after the run that found it: the export then holds every "
        "play of that time.",
        "Each run of the sync asks Spotify for the details of every playlist its plays were "
        "started from. Only playlists that have had an answer are judged: a playlist Spotify made "
        "never gets one. A playlist that was deleted or made private after its last play can't be "
        "answered again, so it can stay behind for good, though every other answer keeps up.",
        AFTER_THE_LOAD,
        "A build failed when a model or a test failed. A warning alone is not a failure. A model "
        "or a test is skipped when something it reads failed first. Each one that did not pass is "
        "named under What did not pass.",
        "Plays are counted plays: a skipped or a short play is not one. A session is counted when "
        "it has a counted play.",
    ):
        assert closed.count(f"\n{sentence}\n") == 1, sentence


def test_every_column_a_component_names_is_one_its_query_gives(zone, tmp_path):
    con = busy(zone, tmp_path)
    gives = {name: columns_of(con, name) for name in page_queries(PAGE)}

    read = []
    for tile in TILES:
        (query,) = re.findall(r"data=\{(\w+)\}", tile)
        named = re.findall(r" (?:value|state|note)=(\w+)", tile)
        assert set(named) <= set(gives[query]) and len(set(named)) == len(named), tile
        read += [(query, column) for column in named]
    for line in "\n".join([*SENTENCES, *VALUE_LINES]).splitlines():
        for query, column in re.findall(r"<(?:Status|Value) data=\{(\w+)\} column=(\w+) />", line):
            assert column in gives[query], line
            read.append((query, column))
    # Each tile and each line shows its own: no two read the same column of a query. The
    # tiles' 15, five sentences, two in the closed section, and the warning every page holds.
    assert len(read) == len(set(read)) == 23
    assert (WARNING, "what_failed") in read
    # A list shows every column its query gives, each once.
    for line in LISTS:
        (query,) = re.findall(r"data=\{(\w+)\}", line)
        shown = re.findall(r" (?:name|detail|status|count)=(\w+)", line)
        for facts in re.findall(r"facts=\{\{(.*?)\}\}", line):
            shown += re.findall(r"(\w+): ['\"]", facts)
        assert sorted(shown) == sorted(gives[query]), line
    # The chart: the day's label down the side, the runs along the top, a colour for each
    # verdict.
    assert {"day_label", "runs", "verdict"} <= set(gives["run_days"])
    assert gives["expected_line"] == ["runs", "label", "axis_end"]
    assert "'Full day': " in CHART and "'▲ Short day': " in CHART and "'No verdict': " in CHART
    assert {row[3] for row in rows(con, "run_days")} == {"Full day", "▲ Short day", "No verdict"}


# Faults a review planted, one at a time, that every test passed, with more of the same
# kind: each is one change to what draws a query, and each must now fail the test above.
FAULTS = {
    "the gaps lose their status": (
        " name=status facts={{run_before",
        " name=found_at facts={{run_before",
    ),
    "the gaps show the run before as the run that found it": (
        "found_at: 'Run that found it'",
        "run_before: 'Run that found it'",
    ),
    "the short days show the expected runs as the runs saved": (
        "facts={{runs: 'Runs saved'",
        "facts={{expected: 'Runs saved'",
    ),
    "the list of what did not pass loses its result": (
        "detail=kind status=result ",
        "detail=kind ",
    ),
    "the counts of the build's results lose their count": (
        "name=result count=models_and_tests ",
        "name=result ",
    ),
    "the check shows the site's count twice": (
        "in_the_marts: 'Counted again",
        "from_the_sites_rows: 'Counted again",
    ),
    "a list says it is empty in another's words": (
        'empty="No short day to list."',
        'empty="Every model and test passed."',
    ),
    "the open-gaps tile shows its note": (
        "value=open_gaps ",
        "value=note ",
    ),
    "the runs tile loses its word": (
        "value=expected_runs state=runs_state ",
        "value=expected_runs ",
    ),
    "the Last build tile shows when and not how": (
        'title="Last build" value=word ',
        'title="Last build" value=finished ',
    ),
    "the playlist tile reads the sync's word": (
        '<StatusTile data={answers} title="Playlist answers" ',
        '<StatusTile data={sync} title="Playlist answers" ',
    ),
    "a tile is gone": (f"{TILES[4]}\n", ""),
    "the sync's sentence is gone": ("<Status data={sync} column=sentence />\n", ""),
    "the build's sentence is gone": ("<Status data={build} column=sentence />\n", ""),
    "the playlist line shows the tile's word": (
        "<Status data={answers} column=sentence />",
        "<Status data={answers} column=word />",
    ),
    "two sentences change places": (
        '<h3 class="sentence-title">Playlist answers</h3>',
        '<h3 class="sentence-title">Playlists with no name</h3>',
    ),
    "the chart has no tooltip": (
        "series=verdict sort=false swapXY=true labels=true ",
        "series=verdict sort=false swapXY=true labels=true tooltip=false ",
    ),
    "the chart sorts its days by their runs": (
        "series=verdict sort=false swapXY=true ",
        "series=verdict swapXY=true ",
    ),
    "the chart's bars have no number": (
        "swapXY=true labels=true ",
        "swapXY=true ",
    ),
    "the chart's days are back along the bottom": (
        "sort=false swapXY=true ",
        "sort=false ",
    ),
    "the chart is one colour": (
        "y=runs yFmt=num0 series=verdict ",
        "y=runs yFmt=num0 ",
    ),
}


@pytest.mark.parametrize("fault", sorted(FAULTS))
def test_a_fault_planted_in_what_draws_a_query_is_caught(fault):
    good, bad = FAULTS[fault]
    text = page_text()
    assert text.count(good) == 1, good
    assert drawn(text) == AS_WRITTEN

    assert drawn(text.replace(good, bad)) != AS_WRITTEN


# Counts show as whole numbers at any size. The rule that every number a component shows
# names its format is held for every page in tests/test_dashboard_pages.py
# (`test_every_number_a_page_shows_names_its_format`), which lists this page's tiles, its
# chart and its tables' columns. What is held here is the page's own: every number glued
# into a sentence is written by printf with a separator, and the figures of a site in the
# thousands come out whole.


def test_no_number_is_glued_into_a_sentence_without_a_thousands_separator():
    code = "\n".join(page_queries(PAGE).values()).lower()

    # A number becomes text in one way only: printf with a thousands separator, on a whole
    # number. A plain cast to text would write 13138, or 13138.0 for the double the site
    # saved.
    assert "varchar" not in code
    assert "::" not in code
    assert "format(" not in code
    writes = re.findall(r"printf\(([^,]+),", code)
    assert len(writes) == 24
    assert set(writes) == {"'%"}
    assert code.count("printf('%,d', cast(") == 24
    for written in re.findall(r"printf\('%,d', (.+)", code):
        assert written.startswith("cast(") and " as integer)" in written, written


# A site whose figures are in the thousands: 5,996 runs in one day, a sync 13,138 hours
# late, 6,000 gaps, 10,016 playlists and a build of 18,342 results.
BIG_RUNS = 5_996
BIG_HOURS = 13_138


def lettered(number):
    """A number in letters, so that a made-up name holds no digits to take for a figure."""
    return "".join("abcdefghij"[int(digit)] for digit in str(number))


def big(zone, tmp_path):
    # The runs are a second apart from midnight on 8 January, New Zealand time.
    first_run = datetime(2027, 1, 7, 11, 0, 0, tzinfo=UTC)
    runs = [first_run + timedelta(seconds=number) for number in range(BIG_RUNS)]
    loaded = runs[-1] + timedelta(hours=BIG_HOURS, minutes=30)
    stamp = "%Y-%m-%dT%H:%M:%S"
    # 6,000 gaps a minute apart, the first 4 filled by the export.
    start = datetime(2026, 12, 20, tzinfo=UTC)
    gaps = [
        Gap(
            (start + timedelta(minutes=number)).strftime(stamp),
            (start + timedelta(minutes=number, seconds=30)).strftime(stamp),
            filled=number < 4,
        )
        for number in range(6_000)
    ]
    # 5,012 playlists with no name and no answer, and 5,004 with an answer older than
    # their one play.
    nameless = [f"nameless-{number}" for number in range(5_012)]
    answered = [f"answered-{number}" for number in range(5_004)]
    plays = [Play("2027-01-09", "song-a", hour=9, playlist=name) for name in nameless + answered]
    outcomes = {"model.backtrack.fct_plays": "success"}
    passed = [f"test.backtrack.passed_{lettered(number)}.abc" for number in range(12_345)]
    failed = [f"test.backtrack.failed_{lettered(number)}.abc" for number in range(BIG_RUNS)]
    outcomes |= dict.fromkeys(passed, "pass") | dict.fromkeys(failed, "fail")
    results = write_results(tmp_path / "run_results.json", outcomes, finished_at=FINISHED)
    made = {
        "first_day": "2026-12-12",
        "runs": [run.strftime(stamp) for run in runs],
        "loaded_at": loaded.strftime(stamp),
        "gaps": gaps,
        "playlists": dict.fromkeys(nameless),
        "playlist_answers": dict.fromkeys(answered, "2027-01-01T00:00:00"),
    }
    return plays, made, results


def test_figures_in_the_thousands_are_whole_numbers_with_separators(tmp_path):
    plays, made, results = big("Pacific/Auckland", tmp_path)
    con = site("Pacific/Auckland", plays, LAST_DAY, results=results, **made)
    found = {name: run_page_query(con, PAGE, name) for name in page_queries(PAGE)}

    sync = one(con, "sync")
    assert "(13,138 whole hours)" in sync["sentence"]
    # Loaded a year and a half after the last run: none of the 29 whole days has a run.
    assert sync["expected_runs"] == "0 of 1,044"
    assert one(con, "gap_totals") == {
        "open_gaps": 5996,
        "state": "⚠ Open",
        "note": "of 6,000 found, 4 filled by the export",
    }
    assert one(con, "nameless")["no_name"] == 5012
    assert one(con, "nameless")["note"] == "of 10,016 played from"
    assert one(con, "nameless")["sentence"].startswith(
        "5,012 of the 10,016 playlists played from have no name."
    )
    assert "5,004 of the 5,004 playlists with an answer" in one(con, "answers")["sentence"]
    assert "failed: 5,996 of its 18,342 models and tests failed." in one(con, "build")["sentence"]
    # What a component shows as a number stays one, for its format to write.
    # The same runs, loaded on their own day, are on the chart.
    soon = {**made, "loaded_at": made["runs"][-1]}
    fresh = site("Pacific/Auckland", plays, LAST_DAY, results=results, **soon)
    assert max(row["runs"] for row in run_page_query(fresh, PAGE, "run_days")) == BIG_RUNS
    assert one(fresh, "sync")["expected_runs"] == "36 of 900"
    assert bare_figures(fresh, PAGE, {}) == []
    assert [row["models_and_tests"] for row in found["result_counts"]] == [12346, 5996, 0, 0]
    assert [row["from_the_sites_rows"] for row in found["checks"]][0] == 10016
    # No text any of the page's queries gives holds four digits in a row but a year: the
    # check every page has (tests/dashboard_pages.py). The models' and tests' names are
    # listed too, so the made-up ones are written in letters.
    assert len(found["not_passed"]) == BIG_RUNS
    assert bare_figures(con, PAGE, {}) == []


# A tile, a sentence or the {#if} reads each of these with no empty state, so each must
# give one row whatever the warehouse and the results file hold. The rule test in
# tests/test_dashboard_pages.py lists them as queries that always give a row.
ONE_ROW = (
    "sync",
    "expected_line",
    "runs_note",
    "gap_totals",
    "nameless",
    "answers",
    "build",
    # The warning every page holds.
    WARNING,
)


def test_the_queries_read_with_no_empty_state_give_one_row_whatever_is_there(zone, tmp_path):
    # The results file always holds a result: the look before the build refuses one with
    # none (dashboard/build_results_check.py), so no site is built on it.
    sites = {
        "no play and no run": site(zone, [], LAST_DAY, runs=[]),
        "plays and no run": site(zone, PLAYS, LAST_DAY, runs=[]),
        "one of each": quiet(zone),
        "the busy week": busy(zone, tmp_path),
    }
    for name, con in sites.items():
        for query in ONE_ROW:
            assert len(run_page_query(con, PAGE, query)) == 1, f"{name}: {query}"
        # The counts of the build's results are four rows, one for each outcome.
        assert len(run_page_query(con, PAGE, "result_counts")) == 4, name
    # Every other query of the page but the check can give no
    # rows, and its component says what to show then.
    can_be_empty = set(page_queries(PAGE)) - set(ONE_ROW) - {"checks"}
    assert can_be_empty == {"run_days", "short_days", "gap_rows", "result_counts", "not_passed"}
    for query in ("short_days", "gap_rows", "not_passed"):
        assert run_page_query(sites["no play and no run"], PAGE, query) == [], query


# Every query of the page but the check's, which its own test plants, and the warning's. No
# <Value> outside the closed section reads one, so a mistake in any is told by what the
# build prints.
PLANTED = [
    "answers",
    "build",
    "expected_line",
    "gap_rows",
    "gap_totals",
    "nameless",
    "not_passed",
    "result_counts",
    "run_days",
    "runs_note",
    "short_days",
    "sync",
]
# A column that does not exist, for each query: the text as written, and with the mistake.
SWAPS = {
    "run_days": (
        "cast(runs as integer) as runs,\n    case",
        "cast(runss as integer) as runs,\n    case",
    ),
    "expected_line": (
        "cast(max(expected_runs) as integer) as runs,",
        "cast(max(expected_runss) as integer) as runs,",
    ),
    "short_days": (
        "cast(expected_runs - runs as integer) as missing",
        "cast(expected_runs - runss as integer) as missing",
    ),
    "gap_totals": (
        "count(*) filter (where newest_first is not null) as gaps,",
        "count(*) filter (where newest_firstt is not null) as gaps,",
    ),
    "gap_rows": ("found_at_nz as found_at,", "found_at_nzz as found_at,"),
    "result_counts": (
        "cast(count(results.outcome) as integer)",
        "cast(count(results.outcomee) as integer)",
    ),
    "not_passed": ("where outcome != 'passed'", "where outcomee != 'passed'"),
    "sync": (
        "        is_late,\n        last_run_nz,",
        "        is_latee,\n        last_run_nz,",
    ),
    "runs_note": (
        "count(*) filter (where is_short is not null) as judged,",
        "count(*) filter (where is_shortt is not null) as judged,",
    ),
    "nameless": (
        "count(*) filter (where playlist_id is not null) as played_from,",
        "count(*) filter (where playlist_idd is not null) as played_from,",
    ),
    "answers": (
        "        when answered = 0 then 'Nothing to judge'",
        "        when answeredd = 0 then 'Nothing to judge'",
    ),
    "build": (
        "count(*) filter (where outcome = 'warned') as warned,",
        "count(*) filter (where outcomee = 'warned') as warned,",
    ),
}


def _planted(page: str, names) -> str:
    """The page with a column that doesn't exist in each of these queries."""
    for name in names:
        good, bad = SWAPS[name]
        assert page.count(good) == 1, good
        page = page.replace(good, bad)
    return page


@pytest.mark.parametrize("name", PLANTED)
def test_each_planted_column_breaks_its_query_and_no_other(zone, tmp_path, monkeypatch, name):
    # The planted mistakes are real ones: with one in, that query fails here too.
    con = busy(zone, tmp_path)
    changed = tmp_path / PAGE
    changed.write_text(_planted(page_text(), [name]), encoding="utf-8")
    monkeypatch.setattr("dashboard_pages.PAGES", tmp_path)

    for query in page_queries(PAGE):
        if query == name:
            with pytest.raises(duckdb.Error):
                run_page_query(con, PAGE, query)
        else:
            run_page_query(con, PAGE, query)


# No source query but the results file's turns an instant into a day or a text.


def test_no_source_query_but_the_results_files_names_a_time_zone():
    for name, sql in source_queries().items():
        code = "\n".join(line.split("--")[0] for line in sql.splitlines()).lower()
        if name == "build_results":
            # Its one conversion names the zone, so the session's zone is never used.
            assert code.count("at time zone 'pacific/auckland'") == 1
            assert code.count("time zone") == 1
            assert f"'{RESULTS_PATH}'" in code
            continue
        for forbidden in ("time zone", "timezone", "now()", "current_", "today()", "localtime"):
            assert forbidden not in code, f"{name}: {forbidden}"
        # A strftime in another source query is of a DATE dbt made: a day, a week's start
        # or a month. None is handed an instant.
        for formatted in re.findall(r"strftime\(\s*([^,]+),", code):
            assert not formatted.strip().endswith("_at"), f"{name}: {formatted}"
            assert "at)" not in formatted, f"{name}: {formatted}"


def test_every_source_query_gives_the_same_rows_under_any_session_zone(tmp_path):
    # A query that turned an instant into a day, an hour or a text by the session's zone
    # would give other rows in another zone. The busy week is built under each and every
    # source query's rows are compared.
    found = {}
    for zone in ZONES:
        folder = tmp_path / zone.replace("/", "-")
        folder.mkdir()
        con = busy(zone, folder)
        found[zone] = {
            name: con.execute(f"select * from backtrack.{name} order by all").fetchall()
            for name in source_queries()
        }
    assert found["UTC"] == found["Pacific/Auckland"] == found["America/Los_Angeles"]
    assert found["UTC"]["sync_status"] and found["UTC"]["build_results"]


# The look before a build: dashboard/build_results_check.py. It reads dbt's results file,
# the manifest dbt wrote in the same run, and when the warehouse's raw tables were loaded.


def load_script():
    spec = importlib.util.spec_from_file_location("build_results_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load_script()
RESULTS_SCHEMA = "https://schemas.getdbt.com/dbt/run-results/v6.json"
MANIFEST_SCHEMA = "https://schemas.getdbt.com/dbt/manifest/v12.json"


def manifest_for(results, change=None):
    """The manifest dbt wrote in the same run as this results file, as far as the look reads it.

    dbt writes transform/target/manifest.json at the start of every run: the run's ID, and
    every model and test of the project under `nodes`, each with its kind and whether it
    is enabled. This one names the results file's run and has a node for each result.
    `change` is handed the content before it is written.
    """
    content = json.loads(results.read_text(encoding="utf-8"))
    manifest = {
        "metadata": {
            "dbt_schema_version": MANIFEST_SCHEMA,
            "invocation_id": content["metadata"]["invocation_id"],
        },
        "nodes": {
            result["unique_id"]: {
                "unique_id": result["unique_id"],
                "resource_type": result["unique_id"].split(".")[0],
                "config": {"enabled": True},
            }
            for result in content["results"]
        },
        "sources": {},
        "disabled": {},
        "unit_tests": {},
    }
    if change:
        change(manifest)
    path = results.with_name("manifest.json")
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def a_build(folder, outcomes=None, **more):
    """What a whole build leaves, in one folder: its results file and its manifest."""
    folder.mkdir(exist_ok=True)
    results = write_results(folder / "run_results.json", outcomes, finished_at=FINISHED, **more)
    return results, manifest_for(results)


def test_a_whole_builds_results_file_will_do(tmp_path):
    assert check.problem(*a_build(tmp_path / "passed")) == ""
    assert check.problem(*a_build(tmp_path / "failed", OUTCOMES)) == ""
    # The script looks at the two files `make build` writes, found from its own place.
    assert check.RESULTS_FILE == ROOT / "transform" / "target" / "run_results.json"
    assert check.MANIFEST_FILE == ROOT / "transform" / "target" / "manifest.json"
    assert check.NAMED == "transform/target/run_results.json"
    assert check.MANIFEST_NAMED == "transform/target/manifest.json"
    assert (DASHBOARD / RESULTS_PATH).resolve() == check.RESULTS_FILE


def _changed(tmp_path, change):
    path, manifest = a_build(tmp_path)
    content = json.loads(path.read_text(encoding="utf-8"))
    change(content)
    path.write_text(json.dumps(content), encoding="utf-8")
    return path, manifest


@pytest.mark.parametrize(
    ("written", "problem"),
    [
        # Empty, half written, and JSON that is not dbt's results.
        ("", "NOT_WHOLE"),
        ('{"metadata": {"dbt_schema_version": "https://schemas.getdbt.com/dbt/run', "NOT_WHOLE"),
        ("[]", "NOT_WHOLE"),
        ("null", "NOT_WHOLE"),
        ('{"results": []}', "NOT_WHOLE"),
        ("not json at all", "NOT_WHOLE"),
    ],
)
def test_a_file_that_is_empty_half_written_or_not_json_will_not_do(tmp_path, written, problem):
    path, manifest = a_build(tmp_path)
    path.write_text(written, encoding="utf-8")

    assert check.problem(path, manifest) == getattr(check, problem)


def test_a_half_written_copy_of_a_real_file_will_not_do(tmp_path):
    path, manifest = a_build(tmp_path, OUTCOMES)
    whole = path.read_text(encoding="utf-8")
    assert check.problem(path, manifest) == ""
    for kept in (1, len(whole) // 3, len(whole) - 1):
        path.write_text(whole[:kept], encoding="utf-8")
        assert check.problem(path, manifest) == check.NOT_WHOLE, kept


def _manifest(content):
    content["metadata"]["dbt_schema_version"] = "https://schemas.getdbt.com/dbt/manifest/v12.json"


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        # Another of dbt's files, a file with no time, and one with no result to read.
        (_manifest, "NOT_WHOLE"),
        (lambda content: content["metadata"].pop("dbt_schema_version"), "NOT_WHOLE"),
        (lambda content: content["metadata"].pop("generated_at"), "NOT_WHOLE"),
        (lambda content: content["metadata"].update(generated_at="yesterday"), "NOT_WHOLE"),
        # A time with no zone: nothing says which instant it is.
        (lambda content: content["metadata"].update(generated_at="2027-01-09T19:45"), "NOT_WHOLE"),
        (lambda content: content.update(metadata=[]), "NOT_WHOLE"),
        (lambda content: content.update(results=[]), "NOT_WHOLE"),
        (lambda content: content.update(results={}), "NOT_WHOLE"),
        (lambda content: content.pop("results"), "NOT_WHOLE"),
        (lambda content: content["results"][0].pop("status"), "NOT_WHOLE"),
        (lambda content: content["results"][0].pop("unique_id"), "NOT_WHOLE"),
        (lambda content: content["results"][0].update(unique_id="fct_plays"), "NOT_WHOLE"),
        (lambda content: content["results"][0].update(status=""), "NOT_WHOLE"),
        (lambda content: content["results"].append("a result"), "NOT_WHOLE"),
        # dbt's results, of another command or of part of the project.
        (lambda content: content["args"].update(which="test"), "NOT_A_BUILD"),
        (lambda content: content["args"].update(which="compile"), "NOT_A_BUILD"),
        (lambda content: content["args"].update(which="run"), "NOT_A_BUILD"),
        (lambda content: content["args"].pop("which"), "NOT_A_BUILD"),
        (lambda content: content.pop("args"), "NOT_A_BUILD"),
        (lambda content: content["args"].update(select=["fct_plays"]), "NOT_A_BUILD"),
        (lambda content: content["args"].update(exclude=["fct_plays"]), "NOT_A_BUILD"),
        (lambda content: content["args"].update(selector="nightly"), "NOT_A_BUILD"),
        (lambda content: content["args"].update(resource_types=["model"]), "NOT_A_BUILD"),
        (lambda content: content["args"].update(exclude_resource_types=["test"]), "NOT_A_BUILD"),
        # `dbt build --empty` builds every model on no rows, so every test passes.
        (lambda content: content["args"].update(empty=True), "NOT_A_BUILD"),
    ],
)
def test_a_file_that_is_not_a_whole_builds_results_will_not_do(tmp_path, change, problem):
    assert check.problem(*_changed(tmp_path, change)) == getattr(check, problem)


def test_a_missing_file_or_a_folder_in_its_place_will_not_do(tmp_path):
    _, manifest = a_build(tmp_path)
    assert check.problem(tmp_path / "no_such_file.json", manifest) == check.MISSING
    (tmp_path / "a-folder.json").mkdir()
    assert check.problem(tmp_path / "a-folder.json", manifest) == check.MISSING


def dbts_own(built, folder):
    """A copy of the two files dbt's clean build of the fake week wrote, and the results."""
    folder.mkdir(exist_ok=True)
    for name in ("run_results.json", "manifest.json"):
        shutil.copy(built["target"] / name, folder / name)
    results, manifest = folder / "run_results.json", folder / "manifest.json"
    return results, manifest, json.loads(results.read_text(encoding="utf-8"))


def test_dbts_own_results_file_will_do_and_a_dbt_test_runs_will_not(built, tmp_path):
    target = built["target"]
    assert check.problem(target / "run_results.json", target / "manifest.json") == ""
    # The same file, as `dbt test` would leave it: the models' rows are not in it.
    path, manifest, content = dbts_own(built, tmp_path)
    assert content["args"]["which"] == "build"
    assert not any(content["args"].get(setting) for setting in check.NARROWED_BY)
    assert content["args"]["empty"] is False
    content["args"]["which"] = "test"
    path.write_text(json.dumps(content), encoding="utf-8")
    assert check.problem(path, manifest) == check.NOT_A_BUILD


# A build that was stopped. dbt stopped with Ctrl-C still writes its results file, with
# the models and tests that had finished and nothing for the rest: a file of passes that
# says nothing about most of the project. The manifest of the same run lists every model
# and test the build was to run, so the look wants a result for each of them.


def test_a_build_stopped_part_way_will_not_do_though_every_result_passed(built, tmp_path):
    path, manifest, content = dbts_own(built, tmp_path)
    assert check.problem(path, manifest) == ""
    whole = len(content["results"])
    assert whole > 200

    # The first 69 results of dbt's own file: every one a pass, as a stopped build leaves.
    content["results"] = content["results"][:69]
    assert {result["status"] for result in content["results"]} <= {"success", "pass"}
    path.write_text(json.dumps(content), encoding="utf-8")
    assert check.problem(path, manifest) == check.STOPPED

    # One result short is stopped too, whichever one it is.
    for missing in (0, whole // 2, whole - 1):
        _, _, content = dbts_own(built, tmp_path)
        del content["results"][missing]
        path.write_text(json.dumps(content), encoding="utf-8")
        assert check.problem(path, manifest) == check.STOPPED, missing


def test_dbts_own_manifest_lists_the_models_and_the_tests_on_sources_too(built):
    # What the rule rests on, read from dbt's own two files: every model and every test is
    # under `nodes`, a test on a raw table included, and a whole build has a result for each.
    manifest = json.loads((built["target"] / "manifest.json").read_text(encoding="utf-8"))
    results = json.loads((built["target"] / "run_results.json").read_text(encoding="utf-8"))
    nodes = manifest["nodes"]

    assert manifest["metadata"]["dbt_schema_version"] == MANIFEST_SCHEMA
    assert results["metadata"]["dbt_schema_version"] == RESULTS_SCHEMA
    assert manifest["metadata"]["invocation_id"] == results["metadata"]["invocation_id"]
    assert {node["resource_type"] for node in nodes.values()} == {"model", "test"}
    assert {node["config"]["enabled"] for node in nodes.values()} == {True}
    on_sources = [name for name in nodes if name.startswith("test.backtrack.source_")]
    assert len(on_sources) > 20
    assert set(nodes) == {result["unique_id"] for result in results["results"]}
    assert manifest["disabled"] == {} and manifest["unit_tests"] == {}


def _one_more(kind, enabled=True, under="nodes"):
    """A change to a manifest: one more node, of this kind, that the results file lacks."""

    def change(manifest):
        name = f"{kind}.backtrack.one_more"
        node = {"unique_id": name, "resource_type": kind, "config": {"enabled": enabled}}
        manifest[under][name] = node

    return change


def _metadata(**changed):
    return lambda manifest: manifest["metadata"].update(changed)


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        # A model, a test, a seed, a snapshot or a unit test with no result: the build was
        # to run it and did not.
        (_one_more("model"), "STOPPED"),
        (_one_more("test"), "STOPPED"),
        (_one_more("seed"), "STOPPED"),
        (_one_more("snapshot"), "STOPPED"),
        (_one_more("unit_test", under="unit_tests"), "STOPPED"),
        # A node that doesn't say it is disabled counts as one to run.
        (_one_more("model", enabled=None), "STOPPED"),
        (lambda manifest: manifest["nodes"].update({"model.backtrack.bare": {}}), "STOPPED"),
        (lambda manifest: manifest["nodes"].update({"model.backtrack.bare": "node"}), "STOPPED"),
        # What a build never runs has no result and needs none. dbt 1.12 keeps the tests
        # of a disabled model under `nodes`, each marked as not enabled, and moves the
        # model itself to `disabled`.
        (_one_more("test", enabled=False), ""),
        (_one_more("model", under="disabled"), ""),
        (_one_more("source", under="sources"), ""),
        (_one_more("analysis"), ""),
        (_one_more("operation"), ""),
        # Not this run's manifest: another run's ID, or none.
        (_metadata(invocation_id="another-run"), "NO_MANIFEST"),
        (_metadata(invocation_id=""), "NO_MANIFEST"),
        (_metadata(invocation_id=None), "NO_MANIFEST"),
        (lambda manifest: manifest["metadata"].pop("invocation_id"), "NO_MANIFEST"),
        # Not a manifest: another of dbt's files, or one with no list of nodes.
        (_metadata(dbt_schema_version=RESULTS_SCHEMA), "NO_MANIFEST"),
        (lambda manifest: manifest["metadata"].pop("dbt_schema_version"), "NO_MANIFEST"),
        (lambda manifest: manifest.update(metadata=[]), "NO_MANIFEST"),
        (lambda manifest: manifest.pop("nodes"), "NO_MANIFEST"),
        (lambda manifest: manifest.update(nodes=[]), "NO_MANIFEST"),
        (lambda manifest: manifest.update(nodes={}), "NO_MANIFEST"),
        (lambda manifest: manifest.update(unit_tests=[]), "NO_MANIFEST"),
    ],
)
def test_the_manifest_of_the_same_run_lists_nothing_the_results_lack(tmp_path, change, problem):
    results, _ = a_build(tmp_path, OUTCOMES)

    found = check.problem(results, manifest_for(results, change))

    assert found == (getattr(check, problem) if problem else "")


@pytest.mark.parametrize("written", [None, "", "not json", "[]", "null", '{"metadata": {"dbt_'])
def test_a_manifest_that_is_missing_or_cannot_be_read_will_not_do(tmp_path, written):
    results, manifest = a_build(tmp_path)
    assert check.problem(results, manifest) == ""

    manifest.unlink()
    if written is not None:
        manifest.write_text(written, encoding="utf-8")

    assert check.problem(results, manifest) == check.NO_MANIFEST


def test_a_folder_in_the_manifests_place_or_the_results_file_itself_will_not_do(tmp_path):
    results, manifest = a_build(tmp_path)
    manifest.unlink()
    manifest.mkdir()
    assert check.problem(results, manifest) == check.NO_MANIFEST
    assert check.problem(results, results) == check.NO_MANIFEST


def test_two_files_that_both_lack_a_run_id_are_not_of_one_run(tmp_path):
    results, manifest = a_build(tmp_path)
    for path in (results, manifest):
        content = json.loads(path.read_text(encoding="utf-8"))
        del content["metadata"]["invocation_id"]
        path.write_text(json.dumps(content), encoding="utf-8")

    assert check.problem(results, manifest) == check.NO_MANIFEST


def _dbt_build(folder, warehouse, stop_after=None):
    """`dbt build` as `make build` runs it in a copy of the project, stopped part way or not.

    With `stop_after`, dbt gets Ctrl-C's signal once it has printed that many finished
    models and tests. Returns dbt's exit status.
    """
    home = folder / "home"
    home.mkdir(exist_ok=True)
    process = subprocess.Popen(
        [str(DBT), "build", "--project-dir", "transform", "--profiles-dir", "transform"],
        cwd=folder,
        env={"PATH": "/usr/bin:/bin", "HOME": str(home), "DBT_DUCKDB_PATH": str(warehouse)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    finished = 0
    for line in process.stdout:
        finished += " OK " in line or " PASS " in line
        if finished == stop_after:
            process.send_signal(signal.SIGINT)
            stop_after = None
    return process.wait()


def _look(folder, *arguments):
    """The look itself, run as `make dashboard-build` runs it, on the copy's own files."""
    return subprocess.run(
        [sys.executable, str(folder / "dashboard" / SCRIPT.name), *arguments],
        cwd=folder,
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )


def test_a_real_load_no_build_followed_and_a_real_build_stopped_with_ctrl_c_are_refused(tmp_path):
    # The real thing, in a copy of the project: fake data, the real loader, dbt itself.
    project_copy(tmp_path)
    (tmp_path / "dashboard").mkdir()
    shutil.copy(SCRIPT, tmp_path / "dashboard" / SCRIPT.name)
    python_module("ingestion.fake", tmp_path)
    warehouse = tmp_path / "data" / "fake" / "listening.duckdb"
    target = tmp_path / "transform" / "target"

    # `make all`: a load, then a whole build. The look has nothing to say.
    made = run_make(tmp_path, "all")
    assert made.returncode == 0, made.stdout + made.stderr
    whole = json.loads((target / "run_results.json").read_text(encoding="utf-8"))
    assert len(whole["results"]) > 200
    looked = _look(tmp_path, str(warehouse))
    assert (looked.returncode, looked.stdout, looked.stderr) == (0, "", "")
    # Told no warehouse, it can't say the results are of its rows.
    looked = _look(tmp_path)
    assert (looked.returncode, looked.stdout) == (1, "")
    assert looked.stderr == f"{check.NO_LOAD} {check.LOAD_FIRST}\n"

    # `make load` again, and no build after it: the marts and the results are of the rows
    # before that load.
    made = run_make(tmp_path, "load")
    assert made.returncode == 0, made.stdout + made.stderr
    looked = _look(tmp_path, str(warehouse))
    assert (looked.returncode, looked.stdout) == (1, "")
    assert looked.stderr == f"{check.LOADED_SINCE} {check.WHAT_TO_DO}\n"

    # The build that should follow, stopped with Ctrl-C after 60 models and tests. dbt
    # still writes its results file: fewer results, every one a pass, under the same
    # settings.
    assert _dbt_build(tmp_path, warehouse, stop_after=60) != 0
    stopped = json.loads((target / "run_results.json").read_text(encoding="utf-8"))
    assert 0 < len(stopped["results"]) < len(whole["results"])
    assert {result["status"] for result in stopped["results"]} <= {"success", "pass"}
    assert stopped["args"]["which"] == "build" and not stopped["args"]["select"]
    assert stopped["metadata"]["invocation_id"] != whole["metadata"]["invocation_id"]
    # It was written after the load, so only the missing results say it will not do.
    assert check.stale(target / "run_results.json", warehouse) == ""
    looked = _look(tmp_path, str(warehouse))
    assert (looked.returncode, looked.stdout) == (1, "")
    assert looked.stderr == f"{check.STOPPED} {check.WHAT_TO_DO}\n"

    # `make build`, to its end: the look has nothing to say again.
    made = run_make(tmp_path, "build")
    assert made.returncode == 0, made.stdout + made.stderr
    looked = _look(tmp_path, str(warehouse))
    assert (looked.returncode, looked.stdout, looked.stderr) == (0, "", "")

def _make_site(folder):
    """`make dashboard-build` in a copy of the project, with the real path printer, the real
    look and a stand-in for Evidence that writes a site of one page."""
    dashboard = folder / "dashboard"
    installed = dashboard / "node_modules" / ".package-lock.json"
    if not installed.exists():
        installed.parent.mkdir(parents=True)
        for name in ("package.json", "package-lock.json"):
            (dashboard / name).write_text("{}\n")
        installed.write_text("{}\n")
        (dashboard / "sources" / "backtrack").mkdir(parents=True)
        evidence = folder / "evidence"
        evidence.write_text(
            "#!/bin/sh\n"
            '[ "$1" = "build:strict" ] && mkdir -p build && echo site > build/index.html\n'
            "exit 0\n"
        )
        evidence.chmod(0o755)
    return run_make(folder, "dashboard-build", "EVIDENCE=../evidence")


def test_after_a_make_build_that_cannot_compile_there_is_no_site_until_one_that_can(tmp_path):
    # The real make, the real loader, dbt itself and the real look, on fake data.
    project_copy(tmp_path)
    (tmp_path / "dashboard").mkdir()
    shutil.copy(SCRIPT, tmp_path / "dashboard" / SCRIPT.name)
    python_module("ingestion.fake", tmp_path)
    site_page = tmp_path / "dashboard" / "build" / "index.html"
    results = tmp_path / "transform" / "target" / "run_results.json"

    made = run_make(tmp_path, "all")
    assert made.returncode == 0, made.stdout + made.stderr
    made = _make_site(tmp_path)
    assert made.returncode == 0, made.stdout + made.stderr
    assert site_page.is_file()

    # A model that reads one that does not exist. dbt stops before it runs anything.
    broken = tmp_path / "transform" / "models" / "marts" / "broken.sql"
    broken.write_text("select * from {{ ref('no_such_model') }}\n", encoding="utf-8")
    made = run_make(tmp_path, "build")
    assert made.returncode != 0
    assert "no_such_model" in made.stdout + made.stderr
    assert not results.exists()

    made = _make_site(tmp_path)
    assert made.returncode != 0
    assert f"{check.MISSING} {check.WHAT_TO_DO}\n" in made.stderr
    assert not site_page.parent.exists()

    # Mended: both pass again.
    broken.unlink()
    made = run_make(tmp_path, "build")
    assert made.returncode == 0, made.stdout + made.stderr
    made = _make_site(tmp_path)
    assert made.returncode == 0, made.stdout + made.stderr
    assert site_page.is_file()


# A load that no build followed. `make load` rebuilds the raw tables and stamps each row
# with the time. The marts, and dbt's results, are of the rows before it until `make build`
# runs. So the look reads the newest load time in the raw tables, and wants the build to
# have finished after it.


def raw_warehouse(path, loads=None):
    """A warehouse with only what the look reads: when each raw table's rows were loaded.

    `loads` gives each raw table's load times, in UTC, one for each row. With none given
    there is one table, loaded at LOADED: a quarter of an hour before FINISHED.
    """
    loads = {"responses_api": [LOADED]} if loads is None else loads
    con = duckdb.connect(str(path))
    con.execute("create schema raw")
    for name, times in loads.items():
        con.execute(f"create table raw.{name} (source_file varchar, loaded_at timestamptz)")
        for time in times:
            con.execute(
                f"insert into raw.{name} values ('a file', cast(? as timestamptz))",
                [None if time is None else f"{time}+00"],
            )
    con.close()
    return path


def _problem(name):
    return getattr(check, name) if name else ""


@pytest.mark.parametrize(
    ("loaded_at", "problem"),
    [
        # The build finished at 19:45:00 UTC. A load before that is the one it read.
        (LOADED, ""),
        ("2027-01-09T19:44:59.999999", ""),
        # A load at that instant or after it is one no build has read.
        ("2027-01-09T19:45:00", "LOADED_SINCE"),
        ("2027-01-09T19:45:00.000001", "LOADED_SINCE"),
        ("2027-01-10T08:00:00", "LOADED_SINCE"),
    ],
)
def test_a_load_at_or_after_the_builds_end_wants_a_new_build(
    zone, tmp_path, monkeypatch, loaded_at, problem
):
    # Two instants are compared, so the machine's zone changes nothing.
    monkeypatch.setenv("TZ", zone)
    results, manifest = a_build(tmp_path)
    warehouse = raw_warehouse(tmp_path / "listening.duckdb", {"responses_api": [loaded_at]})

    assert check.stale(results, warehouse) == _problem(problem)
    assert check.look(results, manifest, warehouse) == _problem(problem)


@pytest.mark.parametrize(
    ("loads", "problem"),
    [
        # The newest load time counts: in any raw table, on any row.
        ({"responses_api": [LOADED], "plays_export": ["2027-01-09T19:50:00"]}, "LOADED_SINCE"),
        ({"tracks": ["2027-01-09T19:50:00"], "responses_api": [LOADED]}, "LOADED_SINCE"),
        ({"responses_api": [LOADED, "2027-01-09T19:50:00", LOADED]}, "LOADED_SINCE"),
        # A table with no row, or a row with no time, says nothing.
        ({"responses_api": [LOADED], "plays_export": [], "tracks": [None]}, ""),
        ({"plays_export": [], "responses_api": [None, LOADED]}, ""),
        # With no load time at all, nothing says the results are of these rows.
        ({}, "NO_LOAD"),
        ({"responses_api": []}, "NO_LOAD"),
        ({"responses_api": [None], "plays_export": []}, "NO_LOAD"),
    ],
)
def test_the_newest_load_time_in_any_raw_table_is_the_one_that_counts(tmp_path, loads, problem):
    results, manifest = a_build(tmp_path)
    warehouse = raw_warehouse(tmp_path / "listening.duckdb", loads)

    assert check.stale(results, warehouse) == _problem(problem)
    assert check.look(results, manifest, warehouse) == _problem(problem)


def test_only_the_raw_tables_load_times_are_read(tmp_path):
    results, _ = a_build(tmp_path)
    warehouse = raw_warehouse(tmp_path / "listening.duckdb")
    con = duckdb.connect(str(warehouse))
    # A raw table with no load time, and a mart with a later one: neither is a load.
    con.execute("create table raw.notes (note varchar)")
    con.execute("insert into raw.notes values ('loaded_at 2099-01-01')")
    con.execute("create schema marts")
    con.execute("create table marts.fct_sync_runs (loaded_at timestamptz)")
    con.execute("insert into marts.fct_sync_runs values ('2099-01-01 00:00:00+00')")
    con.close()

    assert check.stale(results, warehouse) == ""

    # A raw table whose load time is not a time can't be read as one.
    con = duckdb.connect(str(warehouse))
    con.execute("create table raw.texts (loaded_at varchar)")
    con.execute("insert into raw.texts values ('yesterday')")
    con.close()
    assert check.stale(results, warehouse) == check.NO_LOAD


def test_a_warehouse_that_cannot_be_read_says_nothing_about_its_load(tmp_path):
    results, _ = a_build(tmp_path)
    assert check.stale(results, None) == check.NO_LOAD
    assert check.stale(results, tmp_path / "no_such_file.duckdb") == check.NO_LOAD
    # The look never makes the file it was told to read.
    assert not (tmp_path / "no_such_file.duckdb").exists()
    assert check.stale(results, tmp_path) == check.NO_LOAD
    text = tmp_path / "not_a_warehouse.duckdb"
    text.write_text("not a DuckDB file", encoding="utf-8")
    assert check.stale(results, text) == check.NO_LOAD
    empty = tmp_path / "empty.duckdb"
    duckdb.connect(str(empty)).close()
    assert check.stale(results, empty) == check.NO_LOAD


def test_the_look_reads_the_warehouse_and_writes_nothing_to_it(tmp_path):
    results, manifest = a_build(tmp_path)
    warehouse = raw_warehouse(tmp_path / "listening.duckdb")
    before = warehouse.read_bytes()

    assert check.look(results, manifest, warehouse) == ""

    assert warehouse.read_bytes() == before
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "listening.duckdb",
        "manifest.json",
        "run_results.json",
    ]
    code = SCRIPT.read_text(encoding="utf-8")
    assert code.count("duckdb.connect(") == 1
    assert "duckdb.connect(str(warehouse), read_only=True)" in code


def test_the_files_are_looked_at_before_the_load(tmp_path):
    # A file that is no whole build's is said first: its time means nothing.
    results, manifest = a_build(tmp_path, command="test")
    late = raw_warehouse(tmp_path / "listening.duckdb", {"responses_api": ["2028-01-01T00:00:00"]})
    assert check.look(results, manifest, late) == check.NOT_A_BUILD
    assert check.look(tmp_path / "no_such_file.json", manifest, late) == check.MISSING
    results, manifest = a_build(tmp_path)
    manifest.unlink()
    assert check.look(results, manifest, late) == check.NO_MANIFEST


def test_dbts_own_build_followed_its_load_and_a_later_load_wants_a_new_build(built, tmp_path):
    target = built["target"]
    files = (target / "run_results.json", target / "manifest.json")
    assert check.look(*files, built["warehouse"]) == ""

    # The same warehouse with its responses loaded again, a moment ago.
    copy = tmp_path / "listening.duckdb"
    shutil.copy(built["warehouse"], copy)
    con = duckdb.connect(str(copy))
    con.execute("update raw.responses_api set loaded_at = now()")
    con.close()
    assert check.look(*files, copy) == check.LOADED_SINCE

    # Every raw table `make load` builds carries the time it was loaded.
    con = duckdb.connect(str(built["warehouse"]), read_only=True)
    stamped = con.execute(
        "select table_name from information_schema.columns "
        "where table_schema = 'raw' and column_name = 'loaded_at' order by table_name"
    ).fetchall()
    con.close()
    assert [name for (name,) in stamped] == [
        "playlists_api",
        "plays_api",
        "plays_export",
        "responses_api",
        "tracks",
    ]


def test_each_message_says_to_run_make_build_and_quotes_nothing_from_the_file():
    messages = (
        check.MISSING,
        check.NOT_WHOLE,
        check.NOT_A_BUILD,
        check.NO_MANIFEST,
        check.STOPPED,
        check.LOADED_SINCE,
        check.NO_LOAD,
    )
    assert len(set(messages)) == 7
    for message in messages:
        assert message.startswith("Build stopped: ")
        assert "transform/target/run_results.json" in message
    assert "transform/target/manifest.json" in check.NO_MANIFEST
    assert "stopped before it finished" in check.STOPPED
    assert "the warehouse was loaded after the last dbt build finished" in check.LOADED_SINCE
    assert "nothing says when the warehouse was last loaded" in check.NO_LOAD
    assert check.WHAT_TO_DO == (
        "Run `make build`, then build the dashboard again. No site was written."
    )
    # A warehouse with no load time needs a load before a build.
    assert check.LOAD_FIRST == (
        "Run `make all`, then build the dashboard again. No site was written."
    )
    # The script prints one of its fixed lines and reads no value out of either file, or
    # out of the warehouse, to print: it has one `print`, of a constant and what to do.
    code = SCRIPT.read_text(encoding="utf-8")
    assert code.count("print(") == 1
    printed = 'print(f"{found} {LOAD_FIRST if found == NO_LOAD else WHAT_TO_DO}", file=sys.stderr)'
    assert printed in code


# Real builds, with Evidence itself.


def _text(build):
    return built_text(build, "data-health").replace("&#39;", "'")


@needs_node
def test_the_strict_build_passes_with_nothing_to_list_and_shows_each_empty_state(tmp_path):
    # No gap, no playlist, no failed test and a single run.
    result, build = strict_build(tmp_path, [Play(LAST_DAY, "song-a")], LAST_DAY)

    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert QUERY_FAILED not in result.stdout + result.stderr
    text = _text(build)
    for said in (
        "Data to 10 January 2027 Data health",
        "Sync, as of the last load On schedule last run 10 January 2027, 14:00",
        "Runs in the last 30 days No day to judge No verdict no day in the last 30 has a verdict",
        "Last build Passed finished 1 January 2030, 13:00",
        "Possible gaps still open 0 None open none found",
        "Playlists with no name 0 Nothing to judge no playlist played from yet",
        "Playlist answers Nothing to judge no playlist has an answer",
        "Short days No day has a verdict, so there is none to call short.",
        "No short day to list.",
        "No possible gap: no run brought back 50 plays it had not seen before.",
        "Playlists with no name No play has been started from a playlist yet.",
        "Playlist answers No play has come from a playlist that has an answer",
        "Last build The last dbt build, finished on 1 January 2030, 13:00, passed",
        "Every model and test passed.",
    ):
        assert said in text, said
    assert "Dataset is empty" not in text
    assert "secret" not in text.lower()


@needs_node
def test_the_strict_build_of_the_busy_week_says_what_the_queries_give(tmp_path):
    def results(path):
        write_results(path, OUTCOMES, finished_at=FINISHED)

    result, build = strict_build(
        tmp_path,
        PLAYS,
        LAST_DAY,
        results=results,
        first_day=FIRST_DAY,
        runs=RUNS,
        loaded_at=LOADED,
        gaps=GAPS,
        playlists=NAMES,
        playlist_answers=ANSWERS,
    )

    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert QUERY_FAILED not in result.stdout + result.stderr
    text = _text(build)
    for said in (
        "Sync, as of the last load On schedule last run 10 January 2027, 01:17",
        "Runs in the last 30 days 179 of 216 Short days expected runs, over 6 days with a verdict",
        "Last build Failed finished 10 January 2027, 08:45",
        "Possible gaps still open 1 Open of 2 found, 1 filled by the export",
        "Playlists with no name 1 Information of 3 played from",
        "Playlist answers Behind last saved 10 January 2027, 03:30",
        "Sync status As of the last load, on 10 January 2027, 08:30, the sync was on schedule.",
        "Short days 2 short days in the days with a verdict.",
        "Playlists with no name 1 of the 3 playlists played from has no name.",
        "1 of the 2 playlists with an answer have one older than their own last play",
        "failed: 3 of its 7 models and tests failed.",
        # The lists, whose rows are ours and so in the file.
        "6 January 2027 Runs saved 35 Expected 36 Missing 1",
        "Open Run before 7 January 2027, 12:47 Run that found it 7 January 2027, 13:17 This run",
        # A screen reader hears one in the singular.
        "Passed 2 models and tests Failed 3 models and tests Warned 1 model or test "
        "Skipped 1 model or test",
        "dim_track Model Failed some_new_status Test Failed unique_dim_track_track_id Test Failed",
        "Plays From the site's rows 5 Counted again from the marts 5 Same",
    ):
        assert said in text, said
    # Nothing of dbt's messages, SQL or paths is in any file of the site.
    for path in sorted(build.rglob("*")):
        if path.is_file() and path.suffix in (".html", ".json", ".js", ".parquet"):
            held = path.read_bytes()
            for secret in (
                b"SECRET-MESSAGE",
                b"SECRET-SQL",
                b"SECRET-PATH",
                b"secret_schema",
                b"secret_table",
                b"secret_relation",
            ):
                assert secret not in held, f"{path.relative_to(build)}: {secret.decode()}"


@needs_node
def test_a_bad_column_in_any_query_is_named_by_the_build(tmp_path):
    result, _ = strict_build(
        tmp_path,
        PLAYS,
        LAST_DAY,
        change_page=lambda page: _planted(page, PLANTED),
        page=PAGE,
        first_day=FIRST_DAY,
        runs=RUNS,
        loaded_at=LOADED,
        gaps=GAPS,
    )

    # Evidence prints the line `make dashboard-build` looks for, naming each query. The
    # Makefile then fails and removes the site (tests/test_dashboard_make.py).
    printed = (result.stdout + result.stderr).splitlines()
    named = {line.strip().split(" |")[0] for line in printed if QUERY_FAILED in line}
    assert named >= set(PLANTED), (sorted(set(PLANTED) - named), printed[-40:])


@needs_node
def test_a_real_build_stops_at_the_source_step_when_the_results_file_is_not_there(tmp_path):
    # The Makefile's own look comes first (tests/test_dashboard_make.py). Even without
    # it, Evidence can't run the source query, and --strict stops there: no site.
    def results(path):
        path.parent.mkdir(parents=True, exist_ok=True)

    result, build = strict_build(tmp_path, [Play(LAST_DAY, "song-a")], LAST_DAY, results=results)

    assert result.returncode != 0
    assert not build.exists()
