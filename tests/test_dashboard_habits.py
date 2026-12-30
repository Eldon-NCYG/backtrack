"""What the dashboard's Habits page counts.

As in tests/test_dashboard_pages.py, each test makes a small warehouse of plays whose
answer is worked out by hand, runs the source queries on it, then runs the page's own
queries with the period picker's values filled in. Every test that involves a day runs
under three session time zones.

None of this needs Node. The real builds at the end do, and are skipped without it.
"""

import datetime
import json
import re
import shutil
from pathlib import Path

import duckdb
import pytest
from dashboard_pages import (
    PAGES,
    QUERY_FAILED,
    ROOT,
    THOUSANDS_FIRST_DAY,
    THOUSANDS_LAST_DAY,
    ZONES,
    Play,
    bare_figures,
    built_text,
    compiled,
    crafted_warehouse,
    load_sources,
    needs_node,
    page_queries,
    picked,
    run_page_query,
    strict_build,
    thousands_picked,
)
from test_dashboard import Table, _reads

HABITS = "habits.md"
OVERVIEW = "index.md"
PERIODS = ["7d", "30d", "month", "12m", "all", "custom"]
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


@pytest.fixture(params=ZONES)
def zone(request):
    return request.param


def _site(plays, last_day, zone, **more):
    """The source queries' rows for a crafted warehouse, ready for a page query."""
    return load_sources(crafted_warehouse(plays, last_day, time_zone=zone, **more))


def _q(con, name, inputs):
    return run_page_query(con, HABITS, name, inputs)


def _one(con, name, inputs):
    (row,) = _q(con, name, inputs)
    return row


def _page_text(page):
    return (PAGES / page).read_text(encoding="utf-8")


def at(day, time, track="song-a", **more):
    """A play at an exact time of day, with the hour the page reads set to match."""
    return Play(day, track, hour=int(time[:2]), at=time, **more)


def _custom(first, last):
    return picked("custom", custom_from=first, custom_to=last)


# What the warehouse hands the page: each session's length, and the calendar a year is
# drawn on.


def test_a_sessions_length_is_handed_over_in_whole_minutes_by_the_warehouse(zone):
    plays = [
        # Exactly 15 minutes, and a second short of it.
        at("2026-03-02", "09:00:00", session="exactly-15"),
        at("2026-03-02", "09:15:00", session="exactly-15"),
        at("2026-03-03", "09:00:00", session="just-under-15"),
        at("2026-03-03", "09:14:59", session="just-under-15"),
        # One play: it starts and ends at the same instant.
        at("2026-03-04", "09:00:00", session="one-play"),
        # Past midnight: 23:30 to 02:35 the next day is 3 hours and 5 minutes, on the day
        # it started. Its last play was skipped, and the session still runs to it.
        at("2026-03-05", "23:30:00", session="overnight"),
        at("2026-03-06", "02:35:00", session="overnight", counted=False, skipped=True),
        # More than a day, across the night New Zealand's clocks go back: in 2026 that is
        # 14:00 UTC on 4 April. From 08:00 UTC on the 4th to 10:00 UTC on the 5th is 26
        # hours, though Auckland's calendar calls it a day and an hour.
        at("2026-04-04", "08:00:00", session="clocks-go-back"),
        at("2026-04-05", "10:00:00", session="clocks-go-back"),
        # And across the night they go forward, 14:00 UTC on 26 September: from 02:00 UTC
        # on the 26th to 01:30 UTC on the 27th is 23 and a half hours, though Auckland's
        # calendar calls it a day and half an hour.
        at("2026-09-26", "02:00:00", session="clocks-go-forward"),
        at("2026-09-27", "01:30:00", session="clocks-go-forward"),
    ]
    con = _site(plays, "2026-09-30", zone)

    columns = [column for column, *_ in con.execute("describe backtrack.sessions").fetchall()]
    assert columns == ["session_id", "date_nz", "tracks_played", "minutes"]
    # The same rows whichever zone the site is built in: a length is the time that passed
    # between two instants, and no zone's calendar has a say in it.
    assert con.execute("select * from backtrack.sessions order by date_nz").fetchall() == [
        ("exactly-15", "2026-03-02", 2, 15),
        ("just-under-15", "2026-03-03", 2, 14),
        ("one-play", "2026-03-04", 1, 0),
        ("overnight", "2026-03-05", 1, 185),
        ("clocks-go-back", "2026-04-04", 2, 26 * 60),
        ("clocks-go-forward", "2026-09-26", 2, 23 * 60 + 30),
    ]
    # And so the page's longest session, for the day each of the two started on.
    for day, longest in (("2026-04-04", "26h 00m"), ("2026-09-26", "23h 30m")):
        assert _one(con, "session_totals", _custom(day, day))["longest"] == longest, day
    # A whole number, worked out from the session's two ends by the warehouse. Neither end
    # is handed over: no page can work a length, a day or an hour out of an instant.
    sql = (ROOT / "dashboard/sources/backtrack/sessions.sql").read_text(encoding="utf-8")
    kinds = dict(
        (column, kind)
        for column, kind, *_ in con.execute(f"describe select * from (\n{sql}\n)").fetchall()
    )
    assert kinds == {
        "session_id": "VARCHAR",
        "date_nz": "VARCHAR",
        "tracks_played": "INTEGER",
        "minutes": "INTEGER",
    }


def test_the_calendar_has_every_day_from_a_year_before_the_first_day_to_the_last(zone):
    # The warehouse holds 1 to 10 March 2026. A year that ends on one of those days starts
    # before the warehouse does, so the calendar reaches a year further back.
    con = _site([Play("2026-03-01")], "2026-03-10", zone)

    # Every column is one the page reads. A weekday's name is not among them: the page
    # names the seven itself, as the listening clock does.
    described = con.execute("select * from backtrack.calendar limit 0").description
    assert [column[0] for column in described] == [
        "day",
        "day_label",
        "day_number",
        "day_of_week",
        "week_start_number",
        "week_label",
        "held",
    ]
    page = _page_text(HABITS)
    for name in ("day", "day_number", "day_of_week", "week_start_number", "week_label", "held"):
        assert f"calendar.{name}" in page, name
    # The year's note reads the label, of the first and last days it names.
    assert "first_days.day_label" in page and "calendar.weekday" not in page
    rows = con.execute("select * from backtrack.calendar order by day_number").fetchall()
    days = [row[0] for row in rows]
    assert (days[0], days[-1]) == ("2025-03-01", "2026-03-10")
    # 365 days back to the same date a year before, and the 10 the warehouse holds, each
    # once and with no day left out: the day numbers go up by one.
    assert len(rows) == 365 + 10 == len(set(days))
    numbers = [int(row[2]) for row in rows]
    assert numbers == list(range(numbers[0], numbers[0] + len(rows)))
    assert [row[0] for row in rows if row[6]] == [f"2026-03-{day:02d}" for day in range(1, 11)]

    by_day = {row[0]: row for row in rows}
    # 1 March 2026 is a Sunday, the last day of the week that starts on Monday 23 February.
    assert by_day["2026-03-01"][1:] == (
        "1 Mar 2026",
        by_day["2026-03-02"][2] - 1,
        7,
        by_day["2026-02-23"][2],
        "Week of 23 Feb 2026",
        True,
    )
    assert by_day["2026-03-02"][3:6] == (1, by_day["2026-03-02"][2], "Week of 2 Mar 2026")
    assert by_day["2025-03-01"][6] is False
    # Every day's number is the days query's own, so a page can match the two.
    held = con.execute("select day, day_number from backtrack.days order by day").fetchall()
    assert held == [(row[0], row[2]) for row in rows if row[6]]
    # A day's number in the week is its own, Monday first.
    assert all(
        row[3] == datetime.date.fromisoformat(row[0]).isoweekday() for row in rows
    )
    # A week is seven days from a Monday: each day's week starts 0 to 6 days before it.
    assert {row[2] - row[4] for row in rows} == set(range(7))
    assert all(row[2] - row[4] == row[3] - 1 for row in rows)


def test_the_calendar_goes_back_to_the_28th_when_the_first_day_is_a_29_february(zone):
    con = _site([Play("2028-02-29")], "2028-03-01", zone)

    first, last, days = con.execute(
        "select min(day), max(day), count(*) from backtrack.calendar"
    ).fetchall()[0]
    assert (first, last, days) == ("2027-02-28", "2028-03-01", 368)


# The period picker: the Overview's own, word for word, and no grain picker.

SHARED_QUERIES = ["freshness", "months", "period"]
GRAIN_PICKER = '<ButtonGroup name=grain title="Group by">'
SHOWING = "Showing **<Value data={period} column=range_label />**"


def _period_picker(page):
    """A page's period picker: from the freshness line to the custom range's note."""
    text = _page_text(page)
    start = text.index("Data as of <Value data={freshness}")
    note = text.index("{#if inputs.period === 'custom'}", start)
    return text[start : text.index("{/if}\n", note) + len("{/if}\n")]


def test_the_habits_page_carries_the_overviews_period_picker_word_for_word():
    # Done the Charts page's way: a copy, held equal here. A query shared through a file
    # would be one the rule tests could not see and the tests could not run.
    overview, habits = page_queries(OVERVIEW), page_queries(HABITS)
    for name in SHARED_QUERIES:
        assert habits[name] == overview[name], name
    assert _period_picker(HABITS) == _period_picker(OVERVIEW)
    # The copy is the picker itself, and not an empty stretch of page.
    for held in (
        '<ButtonGroup name=period title="Period">',
        "<div style=\"display: {inputs.period === 'month' ? 'contents' : 'none'}\">",
        "<Dropdown name=month ",
        "<div style=\"display: {inputs.period === 'custom' ? 'contents' : 'none'}\">",
        "<TextInput name=custom_from ",
        "<TextInput name=custom_to ",
    ):
        assert _period_picker(HABITS).count(held) == 1, held
    # On the Overview the grain picker comes next. Here the line that says what is shown
    # does: nothing stands between the picker and it.
    overview_text, habits_text = _page_text(OVERVIEW), _page_text(HABITS)
    after = overview_text.split(_period_picker(OVERVIEW), 1)[1]
    assert after.startswith(f"\n{GRAIN_PICKER}\n")
    after = habits_text.split(_period_picker(HABITS), 1)[1]
    (showing,) = [line for line in habits_text.splitlines() if SHOWING in line]
    assert after.startswith(f"\n{showing}\n")
    assert showing.endswith(SHOWING)


def test_the_page_has_no_grain_picker_and_no_query_reads_a_grain():
    text = _page_text(HABITS)
    assert "name=grain" not in text and "grain" not in text
    # One row of buttons, the period's, and every picker is outside any `{#if}`: a picker
    # inside one that is off stops every query that reads it.
    assert text.count("<ButtonGroup ") == 1
    assert (text.count("<Dropdown "), text.count("<TextInput ")) == (1, 2)
    for picker in ("<ButtonGroup", "<Dropdown", "<TextInput"):
        assert picker not in text.split(_period_picker(HABITS), 1)[1], picker
    # The page's queries read the period picker's four values and nothing else, so each
    # runs with those alone.
    names = set(re.findall(r"\$\{inputs\.([\w.]+)\}", text))
    assert names == {"custom_from", "custom_to", "month.value", "period"}
    queries = page_queries(HABITS)
    inputs = {"period": "7d", "month.value": "", "custom_from": "", "custom_to": ""}
    for name in queries:
        assert "${" not in compiled(queries, name, inputs), name


def test_each_of_the_six_periods_picks_the_overviews_own_days(zone):
    con = _site([], "2026-11-08", zone, first_day="2024-01-01")
    seen = set()
    for period in PERIODS:
        inputs = picked(period, month="2026-03", custom_from="2026-05-01", custom_to="2026-05-02")
        habits = _one(con, "period", inputs)
        (overview,) = run_page_query(con, OVERVIEW, "period", inputs)
        assert habits == overview, period
        assert habits["start_day"] is not None, period
        seen.add(tuple(habits[edge] for edge in ("start_day", "end_day", "previous_start_day")))
    # Six periods, six different stretches of days: none fell back on another's.
    assert len(seen) == 6


# Sessions. The period is Monday 2 to Sunday 8 March 2026, the 7 days before it are 23
# February to 1 March, and the warehouse runs from 1 February to 20 March.
FIRST_DAY = "2026-02-01"
LAST_DAY = "2026-03-20"
WEEK = _custom("2026-03-02", "2026-03-08")
SESSION_PLAYS = [
    # The 7 days before. 25 minutes and 2 plays.
    at("2026-02-23", "10:00:00", session="before-a"),
    at("2026-02-23", "10:25:00", session="before-a"),
    # 20 minutes and 2 plays. It starts on the last of the 7 days before and runs past
    # midnight into the period: a session of the days before, with a play in the period.
    at("2026-03-01", "23:50:00", session="before-b"),
    at("2026-03-02", "00:10:00", session="before-b"),
    # The period. 10 minutes and 2 plays, on its first day.
    at("2026-03-02", "09:00:00", session="a"),
    at("2026-03-02", "09:10:00", session="a"),
    # 40 minutes and 4 plays.
    at("2026-03-03", "20:00:00", session="b"),
    at("2026-03-03", "20:15:00", session="b"),
    # A short play in the middle of it: not skipped, and too short to count.
    at("2026-03-03", "20:20:00", session="b", counted=False, skipped=False),
    at("2026-03-03", "20:30:00", session="b"),
    at("2026-03-03", "20:40:00", session="b"),
    # Every play of it skipped: it has no counted play, so it is no session on the page.
    at("2026-03-04", "08:00:00", session="skipped-only", counted=False, skipped=True),
    at("2026-03-04", "08:05:00", session="skipped-only", counted=False, skipped=True),
    # 3 hours 5 minutes and 7 counted plays. It starts on the period's last day and runs
    # past midnight, out of the period. One play in the middle of it was skipped.
    at("2026-03-08", "23:30:00", session="c"),
    at("2026-03-08", "23:59:00", session="c"),
    at("2026-03-09", "00:28:00", session="c"),
    at("2026-03-09", "00:57:00", session="c", counted=False, skipped=True),
    at("2026-03-09", "01:26:00", session="c"),
    at("2026-03-09", "01:55:00", session="c"),
    at("2026-03-09", "02:24:00", session="c"),
    at("2026-03-09", "02:35:00", session="c"),
]


def _session_site(zone, plays=SESSION_PLAYS, **more):
    return _site(plays, LAST_DAY, zone, **{"first_day": FIRST_DAY, **more})


def test_the_session_totals_are_the_hand_worked_ones(zone):
    con = _session_site(zone)

    # Three sessions started in the period and have a counted play: 10 minutes with 2
    # plays, 40 with 4, and 185 with 7. The one that ran in from the day before is not the
    # period's, the one that runs out past midnight is, and the one of skips alone is none.
    # The 7 days before had two: 25 minutes and 20, with 2 plays each.
    assert _one(con, "session_totals", WEEK) == {
        "sessions": 3,
        "sessions_change": "▲ 50% vs the 7 days before",
        # The median of 10, 40 and 185, against the median of 20 and 25: halfway between
        # them, 22 in whole minutes. 18 more than 22 is 82%.
        "typical": "40 min",
        "typical_change": "▲ 82% vs the 7 days before",
        # 185 minutes against 25.
        "longest": "3h 05m",
        "longest_change": "▲ 640% vs the 7 days before",
        # 13 plays in 3 sessions is 4.3, against 2.0.
        "plays_per_session": "4.3",
        "plays_per_session_change": "▲ 115% vs the 7 days before",
    }
    # The days before, picked on their own: the session that runs into the period counts
    # here, once.
    before = _one(con, "session_totals", _custom("2026-02-23", "2026-03-01"))
    assert [before[name] for name in ("sessions", "typical", "longest", "plays_per_session")] == [
        2,
        "22 min",
        "25 min",
        "2.0",
    ]
    # 1 to 3 March: 8 plays in 3 sessions is 2.67, which to one decimal is the nearer
    # tenth, 2.7, and not 2.6.
    nearer = _one(con, "session_totals", _custom("2026-03-01", "2026-03-03"))
    assert (nearer["sessions"], nearer["plays_per_session"]) == (3, "2.7")
    # All time: every session with a counted play, and the same figures whichever the
    # comparison would be.
    whole = _one(con, "session_totals", picked("all"))
    assert [whole[name] for name in ("sessions", "typical", "longest", "plays_per_session")] == [
        5,
        "25 min",
        "3h 05m",
        "3.4",
    ]


def test_the_sessions_figure_and_its_words_are_the_overviews_for_every_period(zone):
    con = _session_site(zone)
    for period in PERIODS:
        inputs = picked(
            period, month="2026-03", custom_from="2026-03-02", custom_to="2026-03-08"
        )
        habits = _one(con, "session_totals", inputs)
        (overview,) = run_page_query(con, OVERVIEW, "totals", inputs)
        assert (habits["sessions"], habits["sessions_change"]) == (
            overview["sessions"],
            overview["sessions_change"],
        ), period
    # A period with no session at all, after one that had some: still the Overview's.
    quiet = _custom("2026-03-10", "2026-03-16")
    (overview,) = run_page_query(con, OVERVIEW, "totals", quiet)
    assert (overview["sessions"], overview["sessions_change"]) == (0, "▼ 100% vs the 7 days before")
    assert _one(con, "session_totals", quiet) == {
        "sessions": 0,
        "sessions_change": "▼ 100% vs the 7 days before",
        "typical": None,
        "typical_change": None,
        "longest": None,
        "longest_change": None,
        "plays_per_session": None,
        "plays_per_session_change": None,
    }


def _day_of_sessions(day, lengths):
    """Sessions of these lengths, in minutes, all started on one day, each with two plays."""
    plays = []
    for index, minutes in enumerate(lengths):
        hours, rest = divmod(minutes, 60)
        name = f"{day}-{index}"
        plays += [
            at(day, "01:00:00", session=name),
            at(day, f"{1 + hours:02d}:{rest:02d}:00", session=name),
        ]
    return plays


def _one_session_a_day(lengths):
    """A session of each length, one a day from Monday 2 March 2026."""
    return [
        play
        for offset, minutes in enumerate(lengths)
        for play in _day_of_sessions(f"2026-03-{2 + offset:02d}", [minutes])
    ]


def test_a_length_shows_as_minutes_under_an_hour_and_as_hours_and_minutes_from_an_hour_up(zone):
    lengths = [0, 9, 59, 60, 61, 125, 600]
    con = _session_site(zone, _one_session_a_day(lengths))

    shown = []
    for offset in range(len(lengths)):
        day = f"2026-03-{2 + offset:02d}"
        totals = _one(con, "session_totals", _custom(day, day))
        assert totals["typical"] == totals["longest"]
        shown.append(totals["longest"])
    assert shown == ["0 min", "9 min", "59 min", "1h 00m", "1h 01m", "2h 05m", "10h 00m"]


def test_the_typical_session_is_the_median_in_whole_minutes(zone):
    # Four sessions of 10, 20, 25 and 300 minutes: the median is halfway between the two
    # in the middle, 22.5, and shows as 22. An average would say 88.
    con = _session_site(zone, _one_session_a_day([10, 20, 25, 300]))
    totals = _one(con, "session_totals", _custom("2026-03-02", "2026-03-05"))
    assert (totals["typical"], totals["longest"]) == ("22 min", "5h 00m")
    # Three: the one in the middle.
    totals = _one(con, "session_totals", _custom("2026-03-02", "2026-03-04"))
    assert totals["typical"] == "20 min"


CHANGES = ("sessions_change", "typical_change", "longest_change", "plays_per_session_change")


def _changes(zone, before, now, first_day=FIRST_DAY):
    """The four comparisons for 3 March's sessions against those of the day before."""
    plays = _day_of_sessions("2026-03-02", before) + _day_of_sessions("2026-03-03", now)
    con = _session_site(zone, plays, first_day=first_day)
    totals = _one(con, "session_totals", _custom("2026-03-03", "2026-03-03"))
    return [totals[name] for name in CHANGES]


def test_each_session_total_is_compared_in_words_as_the_overviews_totals_are(zone):
    day = "the day before"
    # The same sessions on both days.
    assert _changes(zone, [30, 40], [30, 40]) == [f"Same as {day}"] * 4
    # Down: one session of 30 minutes after two of 60.
    assert _changes(zone, [60, 60], [30]) == [
        f"▼ 50% vs {day}",
        f"▼ 50% vs {day}",
        f"▼ 50% vs {day}",
        f"Same as {day}",
    ]
    # 301 minutes after 300 is a third of a percent: about the same, with no arrow.
    assert _changes(zone, [300], [301])[1:3] == [f"About the same as {day}"] * 2
    # No session the day before: the count is up from none, and there is no length and no
    # average to compare with, which is not the same as a length of nothing.
    assert _changes(zone, [], [30]) == [
        f"Up from none in {day}",
        f"No sessions in {day}",
        f"No sessions in {day}",
        f"No sessions in {day}",
    ]
    # A session of one play is 0 minutes long, so the day before can have a typical length
    # of 0: up from 0 minutes, and no percentage of nothing.
    assert _changes(zone, [0], [30])[:3] == [
        f"Same as {day}",
        f"Up from 0 min in {day}",
        f"Up from 0 min in {day}",
    ]
    # The warehouse starts on the day picked, so it does not hold the day before.
    assert _changes(zone, [], [30], first_day="2026-03-03") == [
        "No whole period before this one"
    ] * 4


def _sessions_of(day, counted):
    """A session for each number, started on one day, with that many counted plays."""
    return [
        at(day, f"{1 + index:02d}:{minute:02d}:00", session=f"{day}-{index}")
        for index, plays in enumerate(counted)
        for minute in range(plays)
    ]


# Every period that has one before it. The warehouse ends on 20 March 2026 and starts in
# 2024, so each of these holds its whole period before. Twelve days have something on them,
# and each period before has it on its first day and on its last:
#
#   the last 7 days   14 to 20 Mar 2026        before: 7 to 13 Mar 2026
#   the last 30 days  19 Feb to 20 Mar 2026    before: 20 Jan to 18 Feb 2026
#   March 2026                                 before: February 2026
#   the last 12 months, from 21 Mar 2025       before: 21 Mar 2024 to 20 Mar 2025
PERIODS_START = "2024-01-01"
COMPARED = {
    "the 7 days before": picked("7d"),
    "the 30 days before": picked("30d"),
    "February 2026": picked("month", month="2026-03"),
    "the 12 months before": picked("12m"),
}
# One session a day: its length in minutes and its counted plays.
PERIOD_SESSIONS = {
    "2024-03-21": (10, 2),
    "2025-03-20": (30, 2),
    "2025-03-21": (100, 4),
    "2026-01-20": (20, 2),
    "2026-02-01": (45, 3),
    "2026-02-18": (60, 2),
    "2026-02-19": (80, 5),
    "2026-02-28": (120, 2),
    "2026-03-07": (50, 2),
    "2026-03-13": (150, 4),
    "2026-03-14": (25, 3),
    "2026-03-20": (75, 5),
}
# A day's plays that say whether they were skipped: how many were, and how many were not.
PERIOD_SKIPS = {
    "2024-03-21": (1, 3),
    "2025-03-20": (1, 1),
    "2025-03-21": (2, 2),
    "2026-01-20": (1, 4),
    "2026-02-01": (2, 3),
    "2026-02-18": (1, 1),
    "2026-02-19": (3, 1),
    "2026-02-28": (1, 5),
    "2026-03-07": (2, 2),
    "2026-03-13": (1, 5),
    "2026-03-14": (4, 1),
    "2026-03-20": (2, 3),
}


def _session_of(day, minutes, counted):
    """One session that starts at 01:00 on a day, this long, with this many counted plays."""
    hours, rest = divmod(minutes, 60)
    times = [f"01:00:{second:02d}" for second in range(counted - 1)]
    times.append(f"{1 + hours:02d}:{rest:02d}:00")
    return [at(day, time, session=day) for time in times]


def test_the_session_totals_are_compared_for_every_period_that_has_one_before_it(zone):
    plays = [
        play
        for day, (minutes, counted) in PERIOD_SESSIONS.items()
        for play in _session_of(day, minutes, counted)
    ]
    con = _session_site(zone, plays, first_day=PERIODS_START)
    names = ("sessions", "typical", "longest", "plays_per_session")

    def totals(before):
        found = _one(con, "session_totals", COMPARED[before])
        return [(found[name], found[f"{name}_change"]) for name in names]

    # 25 and 75 minutes with 8 plays, after 50 and 150 with 6. The middle of two lengths
    # is halfway between them: 50 after 100.
    before = "the 7 days before"
    assert totals(before) == [
        (2, f"Same as {before}"),
        ("50 min", f"▼ 50% vs {before}"),
        ("1h 15m", f"▼ 50% vs {before}"),
        ("4.0", f"▲ 33% vs {before}"),
    ]
    # Six sessions, of 25, 50, 75, 80, 120 and 150 minutes with 21 plays: the middle is
    # 77.5, rounded down. Before: 20, 45 and 60 minutes with 7 plays, which is 2.3 each.
    before = "the 30 days before"
    assert totals(before) == [
        (6, f"▲ 100% vs {before}"),
        ("1h 17m", f"▲ 71% vs {before}"),
        ("2h 30m", f"▲ 150% vs {before}"),
        ("3.5", f"▲ 52% vs {before}"),
    ]
    # March: 25, 50, 75 and 150 minutes with 14 plays, so 62.5 rounded down. February:
    # 45, 60, 80 and 120 minutes with 12 plays, so 70.
    before = "February 2026"
    assert totals(before) == [
        (4, f"Same as {before}"),
        ("1h 02m", f"▼ 11% vs {before}"),
        ("2h 30m", f"▲ 25% vs {before}"),
        ("3.5", f"▲ 17% vs {before}"),
    ]
    # Ten sessions with 32 plays, the middle two of 60 and 75 minutes. Before: 10 and 30
    # minutes with 4 plays.
    before = "the 12 months before"
    assert totals(before) == [
        (10, f"▲ 400% vs {before}"),
        ("1h 07m", f"▲ 235% vs {before}"),
        ("2h 30m", f"▲ 400% vs {before}"),
        ("3.2", f"▲ 60% vs {before}"),
    ]


def test_skips_are_compared_for_every_period_that_has_one_before_it(zone):
    # Every play says whether it was skipped, so the count is compared as well as the share.
    plays = []
    for day, (skipped, kept) in PERIOD_SKIPS.items():
        plays += [Play(day, counted=False, skipped=True)] * skipped
        plays += [Play(day, skipped=False)] * kept
    con = _session_site(zone, plays, first_day=PERIODS_START)

    def skips(before):
        found = _one(con, "skips", COMPARED[before])
        return [found[name] for name in ("skipped", "share", "skipped_change", "share_change")]

    # 6 of 10, after 3 of 10.
    before = "the 7 days before"
    assert skips(before) == [6, "60.0%", f"▲ 100% vs {before}", f"Up from 30.0% in {before}"]
    # 13 of 30, after 4 of 12.
    before = "the 30 days before"
    assert skips(before) == [13, "43.3%", f"▲ 225% vs {before}", f"Up from 33.3% in {before}"]
    # March has 9 of 20, and February 7 of 17.
    before = "February 2026"
    assert skips(before) == [9, "45.0%", f"▲ 29% vs {before}", f"Up from 41.2% in {before}"]
    # 19 of 46, after 2 of 6.
    before = "the 12 months before"
    assert skips(before) == [19, "41.3%", f"▲ 850% vs {before}", f"Up from 33.3% in {before}"]


def test_plays_per_session_takes_a_half_up_to_the_next_tenth(zone):
    # 9 counted plays in 4 sessions is 2.25, which shows as 2.3, not 2.2. The day before
    # has 7 in 3, which is 2.33 and shows as 2.3 too: the same, compared as it is shown.
    plays = _sessions_of("2026-03-02", [2, 2, 3]) + _sessions_of("2026-03-03", [2, 2, 2, 3])
    con = _session_site(zone, plays)
    totals = _one(con, "session_totals", _custom("2026-03-03", "2026-03-03"))
    assert (totals["sessions"], totals["plays_per_session"]) == (4, "2.3")
    assert totals["plays_per_session_change"] == "Same as the day before"
    # 43 in 20 is 2.15, which shows as 2.2, and 3 in 2 is 1.5 exactly.
    more = _session_site(zone, _sessions_of("2026-03-03", [2] * 17 + [3] * 3))
    one_day = _custom("2026-03-03", "2026-03-03")
    assert _one(more, "session_totals", one_day)["plays_per_session"] == "2.2"
    fewer = _session_site(zone, _sessions_of("2026-03-03", [1, 2]))
    assert _one(fewer, "session_totals", one_day)["plays_per_session"] == "1.5"


# The busiest hour and day.


def test_the_busiest_hour_and_day_are_those_with_the_most_counted_plays(zone):
    con = _session_site(zone)

    # The period's 9 counted plays: 1 in hour 0 and 2 in hour 9 on the Monday, 4 in hour 20
    # on the Tuesday, 2 in hour 23 on the Sunday. The skipped plays on the Wednesday are in
    # no count, and the plays after midnight on the 9th are outside the period.
    assert _one(con, "busiest", WEEK) == {
        "plays": 9,
        "hour": "20:00",
        "hour_plays": 4,
        "day": "Tuesday",
        "day_plays": 4,
        "day_share": "44.4% of plays",
    }


def test_a_tie_goes_to_the_earlier_hour_and_to_the_earlier_weekday_from_monday(zone):
    # Sunday 8 March and Monday 9 March 2026 have two plays each, and so do hours 7 and 21.
    # Sunday is the earlier date and the later weekday: Monday wins. Hour 7 wins.
    plays = [
        Play("2026-03-08", hour=21),
        Play("2026-03-08", hour=7),
        Play("2026-03-09", hour=21),
        Play("2026-03-09", hour=7),
    ]
    con = _session_site(zone, plays)
    busiest = _one(con, "busiest", _custom("2026-03-08", "2026-03-09"))
    assert (busiest["hour"], busiest["hour_plays"]) == ("07:00", 2)
    assert (busiest["day"], busiest["day_plays"], busiest["day_share"]) == (
        "Monday",
        2,
        "50.0% of plays",
    )
    # One more play on the Sunday at 21:00 and the tie is gone.
    con = _session_site(zone, [*plays, Play("2026-03-08", hour=21)])
    busiest = _one(con, "busiest", _custom("2026-03-08", "2026-03-09"))
    assert (busiest["hour"], busiest["day"], busiest["day_share"]) == (
        "21:00",
        "Sunday",
        "60.0% of plays",
    )


def test_every_weekday_has_its_name_and_every_hour_its_two_digits(zone):
    # One play a day from Monday 2 to Sunday 8 March, at hours 0, 4, 8, 12, 16, 20 and 23.
    hours = [0, 4, 8, 12, 16, 20, 23]
    plays = [Play(f"2026-03-{2 + index:02d}", hour=hour) for index, hour in enumerate(hours)]
    con = _session_site(zone, plays)
    seen = []
    for index in range(7):
        day = f"2026-03-{2 + index:02d}"
        busiest = _one(con, "busiest", _custom(day, day))
        seen.append((busiest["day"], busiest["hour"], busiest["day_share"]))
    assert seen == [
        ("Monday", "00:00", "100.0% of plays"),
        ("Tuesday", "04:00", "100.0% of plays"),
        ("Wednesday", "08:00", "100.0% of plays"),
        ("Thursday", "12:00", "100.0% of plays"),
        ("Friday", "16:00", "100.0% of plays"),
        ("Saturday", "20:00", "100.0% of plays"),
        ("Sunday", "23:00", "100.0% of plays"),
    ]


# The listening clock.


def test_the_listening_clock_is_the_overviews_query_and_gives_its_counts(zone):
    # One query, kept on both pages: a copy, held equal here.
    assert page_queries(HABITS)["listening_clock"] == page_queries(OVERVIEW)["listening_clock"]

    con = _session_site(zone)
    cells = _q(con, "listening_clock", WEEK)
    assert cells == run_page_query(con, OVERVIEW, "listening_clock", WEEK)
    # All 7 by 24 cells, Monday first and each day's hours in order, whatever was played.
    assert [(cell["weekday"], cell["hour"]) for cell in cells] == [
        (weekday, f"{hour:02d}") for weekday in WEEKDAYS for hour in range(24)
    ]
    assert {
        (cell["weekday"], cell["hour"]): cell["plays"] for cell in cells if cell["plays"]
    } == {("Mon", "00"): 1, ("Mon", "09"): 2, ("Tue", "20"): 4, ("Sun", "23"): 2}
    # A period with no play at all still has every cell, at zero.
    quiet = _q(con, "listening_clock", _custom("2026-03-10", "2026-03-16"))
    assert len(quiet) == 168
    assert {cell["plays"] for cell in quiet} == {0}


# Every day for a year. The warehouse runs from 1 June 2023 to 31 December 2026.
YEAR_FIRST_DAY = "2023-06-01"
YEAR_LAST_DAY = "2026-12-31"
YEAR_PLAYS = [
    Play("2024-02-29"),
    # The day before the year that ends on 8 March 2026 starts, and its first day.
    *[Play("2025-03-08")] * 5,
    Play("2025-03-09"),
    # The day before the week of 2 to 8 March 2026, its first day and its last.
    *[Play("2026-03-01")] * 2,
    Play("2026-03-02"),
    # A short play, not skipped and not counted: 2 March still has one play.
    Play("2026-03-02", counted=False, skipped=False),
    Play("2026-03-03", counted=False, skipped=True),
    *[Play("2026-03-08")] * 3,
    # The two days New Zealand's clocks change in 2026.
    *[Play("2026-04-05")] * 2,
    *[Play("2026-09-27")] * 4,
]
GAP = "The period starts"
IN_THE_PERIOD = ", in the period"


def _year_site(zone):
    return _site(YEAR_PLAYS, YEAR_LAST_DAY, zone, first_day=YEAR_FIRST_DAY)


def _every_day(first, last):
    first, last = datetime.date.fromisoformat(first), datetime.date.fromisoformat(last)
    return [
        (first + datetime.timedelta(days=offset)).isoformat()
        for offset in range((last - first).days + 1)
    ]


def _grid(con, inputs):
    """The year's rows, checked for the shape every grid has, and its days in date order."""
    rows = _q(con, "year_days", inputs)
    # Whole columns of seven, Monday first, in the order the page draws them: each row
    # names its column and its weekday, and the two never repeat.
    order = [(row["column_order"], row["day_of_week"]) for row in rows]
    assert order == sorted(order)
    assert len(set(order)) == len(rows)
    columns = list(dict.fromkeys(row["week"] for row in rows))
    assert len(rows) == 7 * len(columns)
    assert len({row["column_order"] for row in rows}) == len(columns)
    assert [row["weekday"] for row in rows] == WEEKDAYS * len(columns)
    assert [row["day_of_week"] for row in rows] == [1, 2, 3, 4, 5, 6, 7] * len(columns)
    assert len({(row["week"], row["weekday"]) for row in rows}) == len(rows)
    # A square that is no day of the year has no count, and is in no period.
    for row in rows:
        if row["day"] is None:
            assert (row["plays"], row["in_period"]) == (None, None), row
    days = sorted((row for row in rows if row["day"]), key=lambda row: row["day"])
    # A day sits on its own weekday's row.
    for row in days:
        assert row["day_of_week"] == datetime.date.fromisoformat(row["day"]).isoweekday(), row
    return rows, columns, days


def test_the_year_is_the_periods_last_day_and_the_364_days_before_it_each_once(zone):
    con = _year_site(zone)
    rows, columns, days = _grid(con, WEEK)

    # 9 March 2025 to 8 March 2026: 365 days, none missing and none twice.
    assert [row["day"] for row in days] == _every_day("2025-03-09", "2026-03-08")
    # Each with its counted plays, zero included. The 5 plays on the day before the year
    # starts are not in it, and the skipped play on 3 March is no play.
    assert {row["day"]: row["plays"] for row in days if row["plays"] != 0} == {
        "2025-03-09": 1,
        "2026-03-01": 2,
        "2026-03-02": 1,
        "2026-03-08": 3,
    }
    assert sum(row["plays"] for row in days) == 7
    # The days of the period picked, and only they, are marked as in it.
    assert [row["day"] for row in days if row["in_period"]] == _every_day(
        "2026-03-02", "2026-03-08"
    )
    # 53 weeks, from the week of 3 March 2025, whose Sunday is the year's first day, to the
    # week the period fills. The period starts on a Monday, so no week is cut in two. One
    # empty column stands between the days outside the period and the days in it.
    assert len(columns) == 54
    assert (columns[0], columns[-3], columns[-2], columns[-1]) == (
        "Week of 3 Mar 2025",
        "Week of 23 Feb 2026",
        GAP,
        f"Week of 2 Mar 2026{IN_THE_PERIOD}",
    )
    assert [column for column in columns if column.endswith(IN_THE_PERIOD)] == columns[-1:]
    assert [row["day"] for row in rows if row["week"] == GAP] == [None] * 7
    # The first week's Monday to Saturday are before the year: six squares that are no day.
    assert [row["day"] for row in rows[:7]] == [None] * 6 + ["2025-03-09"]
    assert len([row for row in rows if row["day"] is None]) == 6 + 7


def test_a_period_that_starts_midweek_cuts_its_first_week_in_two_columns(zone):
    con = _year_site(zone)
    rows, columns, days = _grid(con, _custom("2026-03-04", "2026-03-08"))

    assert [row["day"] for row in days] == _every_day("2025-03-09", "2026-03-08")
    assert [row["day"] for row in days if row["in_period"]] == _every_day(
        "2026-03-04", "2026-03-08"
    )
    # The week of 2 March is two columns: its Monday and Tuesday, outside the period, then
    # the empty column, then its Wednesday to Sunday, in the period.
    assert columns[-3:] == ["Week of 2 Mar 2026", GAP, f"Week of 2 Mar 2026{IN_THE_PERIOD}"]
    assert len(columns) == 55
    by_column = {
        column: [row["day"] for row in rows if row["week"] == column] for column in columns[-3:]
    }
    assert by_column == {
        "Week of 2 Mar 2026": ["2026-03-02", "2026-03-03", None, None, None, None, None],
        GAP: [None] * 7,
        f"Week of 2 Mar 2026{IN_THE_PERIOD}": [
            None,
            None,
            "2026-03-04",
            "2026-03-05",
            "2026-03-06",
            "2026-03-07",
            "2026-03-08",
        ],
    }
    # A day is still drawn once, with its own count.
    assert {row["day"]: row["plays"] for row in days if row["plays"] != 0} == {
        "2025-03-09": 1,
        "2026-03-01": 2,
        "2026-03-02": 1,
        "2026-03-08": 3,
    }


def test_a_period_of_a_year_or_more_has_every_day_in_it_and_no_empty_column(zone):
    con = _year_site(zone)
    for inputs in (picked("12m"), picked("all")):
        rows, columns, days = _grid(con, inputs)
        # The year to 31 December 2026 is the calendar year.
        assert [row["day"] for row in days] == _every_day("2026-01-01", "2026-12-31")
        assert all(row["in_period"] for row in days)
        assert GAP not in columns
        # With nothing to tell the period's days from, no column says it is in the period:
        # the sentence above the grid says every day is, and a short name fits the axis.
        assert not any(column.endswith(IN_THE_PERIOD) for column in columns)
        assert (columns[0], columns[-1]) == ("Week of 29 Dec 2025", "Week of 28 Dec 2026")
        # 1 January 2026 is a Thursday and 31 December a Thursday: 53 weeks.
        assert len(columns) == 53
        # The two days the clocks change in New Zealand each have one square, with that
        # day's plays, whichever zone the queries run in.
        changes = [row for row in days if row["day"] in ("2026-04-05", "2026-09-27")]
        assert [(row["day"], row["weekday"], row["plays"]) for row in changes] == [
            ("2026-04-05", "Sun", 2),
            ("2026-09-27", "Sun", 4),
        ]
        assert sum(row["plays"] for row in days) == 3 + 1 + 2 + 2 + 4


def test_a_leap_years_29_february_is_in_the_year_which_is_then_366_days(zone):
    con = _year_site(zone)

    # The year to 31 December 2024 is all of 2024: 366 days.
    _, _, days = _grid(con, _custom("2024-12-31", "2024-12-31"))
    assert [row["day"] for row in days] == _every_day("2024-01-01", "2024-12-31")
    assert len(days) == 366
    assert {row["day"]: row["plays"] for row in days if row["plays"]} == {"2024-02-29": 1}
    # The year to 28 February 2025 starts the day after 28 February 2024: it has the 29th.
    _, _, days = _grid(con, _custom("2025-02-28", "2025-02-28"))
    assert [row["day"] for row in days] == _every_day("2024-02-29", "2025-02-28")
    assert len(days) == 366
    # The year to 28 February 2024 is 365 days, and ends before the 29th.
    _, _, days = _grid(con, _custom("2024-02-28", "2024-02-28"))
    assert [row["day"] for row in days] == _every_day("2023-03-01", "2024-02-28")


def test_a_year_that_starts_before_the_warehouse_leaves_those_days_blank(zone):
    con = _year_site(zone)

    # The year to 29 February 2024 starts on 1 March 2023, and the warehouse on 1 June.
    _, _, days = _grid(con, _custom("2024-02-29", "2024-02-29"))
    assert [row["day"] for row in days] == _every_day("2023-03-01", "2024-02-29")
    before = [row for row in days if row["day"] < YEAR_FIRST_DAY]
    assert len(before) == 31 + 30 + 31
    # No count for a day the warehouse does not hold: blank, and not a zero.
    assert {row["plays"] for row in before} == {None}
    held = [row for row in days if row["day"] >= YEAR_FIRST_DAY]
    assert {row["plays"] for row in held} == {0, 1}
    assert [row["day"] for row in held if row["plays"]] == ["2024-02-29"]


def test_the_note_above_the_year_says_which_days_it_shows_and_which_are_the_periods(zone):
    con = _year_site(zone)

    def note(inputs):
        return _one(con, "year_note", inputs)

    assert note(WEEK) == {
        "days": 365,
        "note": (
            "The 365 days from 9 Mar 2025 to 8 Mar 2026, the period's last day. Each column "
            "is a week, with Monday at the top. The days right of the gap are in the period, "
            "which starts on 2 Mar 2026."
        ),
    }
    assert note(picked("12m")) == {
        "days": 365,
        "note": (
            "The 365 days from 1 Jan 2026 to 31 Dec 2026, the period's last day. Each column "
            "is a week, with Monday at the top. Every day shown is in the period."
        ),
    }
    # All time starts before the year does: every day shown is in the period here too.
    assert note(picked("all")) == note(picked("12m"))
    assert note(_custom("2024-02-29", "2024-02-29")) == {
        "days": 366,
        "note": (
            "The 366 days from 1 Mar 2023 to 29 Feb 2024, the period's last day. Each column "
            "is a week, with Monday at the top. The days right of the gap are in the period, "
            "which starts on 29 Feb 2024. The data starts on 1 Jun 2023, so the days before "
            "it are blank."
        ),
    }
    # A period with no days has no last day, so there is no year: no rows for the chart,
    # which then says so, and the note says only what the chart is.
    nothing = picked("month", month="1999-01")
    assert _q(con, "year", nothing) == []
    assert _q(con, "year_days", nothing) == []
    assert note(nothing) == {"days": 0, "note": "The year that ends on the period's last day."}


def test_the_years_first_day_is_the_day_after_the_same_date_a_year_before(zone):
    con = _year_site(zone)

    def year(first, last):
        (row,) = _q(con, "year", _custom(first, last))
        numbers = {
            int(number): day
            for day, number in con.execute(
                "select day, day_number from backtrack.calendar"
            ).fetchall()
        }
        return tuple(
            numbers[int(row[edge])]
            for edge in ("start_number", "end_number", "period_start_number")
        )

    assert year("2026-03-02", "2026-03-08") == ("2025-03-09", "2026-03-08", "2026-03-02")
    # The rule the last 12 months follow: from the day after the same date a year before.
    assert year("2024-02-29", "2024-02-29") == ("2023-03-01", "2024-02-29", "2024-02-29")
    assert year("2025-02-28", "2025-02-28") == ("2024-02-29", "2025-02-28", "2025-02-28")
    (twelve,) = _q(con, "year", picked("12m"))
    period = _one(con, "period", picked("12m"))
    assert (period["start_day"], period["end_day"]) == ("2026-01-01", "2026-12-31")
    assert twelve["start_number"] == twelve["period_start_number"]


# Where plays start. The first play that says where it was started from is on 3 March.
STARTS_PLAYS = [
    Play("2026-02-10"),
    Play("2026-03-02"),
    *[Play("2026-03-03", playlist="mine")] * 3,
    Play("2026-03-04", playlist="made-by-spotify"),
    *[Play("2026-03-04", context="album")] * 2,
    Play("2026-03-05", context="artist"),
    # No context: the API gave none, or only the export has the play.
    Play("2026-03-05"),
    *[Play("2026-03-06")] * 2,
    # Skipped: started from a playlist, and no play.
    Play("2026-03-06", playlist="mine", counted=False, skipped=True),
    # Short: started from an album, not skipped, and too short to be a play.
    Play("2026-03-05", context="album", counted=False, skipped=False),
    # After the period.
    Play("2026-03-09", context="album"),
]
STARTS_PLAYLISTS = {"mine": "Mine", "made-by-spotify": None}
GROUPS = ["Playlists", "Albums", "Artist pages", "Spotify-made playlists", "Not recorded"]


def _starts_site(zone, plays=STARTS_PLAYS):
    return _session_site(zone, plays, playlists=STARTS_PLAYLISTS)


def _starts(con, inputs):
    rows = _q(con, "starts", inputs)
    assert [row["position"] for row in rows] == list(range(1, len(rows) + 1))
    return [(row["started_from"], row["plays"], round(row["share"], 4)) for row in rows]


def test_each_counted_play_since_the_first_sync_is_in_one_of_five_groups(zone):
    con = _starts_site(zone)

    # The period's 10 counted plays from 3 March on. The play on 2 March is before the
    # first play that says where it was started from, and is in no group.
    assert _starts(con, WEEK) == [
        ("Playlists", 3, 0.3),
        ("Albums", 2, 0.2),
        ("Artist pages", 1, 0.1),
        ("Spotify-made playlists", 1, 0.1),
        ("Not recorded", 3, 0.3),
    ]
    # All five are listed, in that order, when a group has no play. On 3 March every play
    # is from a playlist with a name.
    assert _starts(con, _custom("2026-03-03", "2026-03-03")) == [
        ("Playlists", 3, 1),
        ("Albums", 0, 0),
        ("Artist pages", 0, 0),
        ("Spotify-made playlists", 0, 0),
        ("Not recorded", 0, 0),
    ]
    assert [name for name, _, _ in _starts(con, picked("all"))] == GROUPS
    # The five counts add up to the counted plays in the period since the first sync,
    # counted here straight from the play rows.
    for inputs in (WEEK, picked("all"), _custom("2026-03-05", "2026-03-09")):
        period = _one(con, "period", inputs)
        (counted,) = con.execute(
            "select count(*) from backtrack.plays where is_counted "
            "and date_nz between ? and ? and date_nz >= '2026-03-03'",
            [period["start_day"], period["end_day"]],
        ).fetchall()[0]
        found = _starts(con, inputs)
        assert sum(plays for _, plays, _ in found) == counted > 0
        # Each share is the group's part of that count, so the five are the whole of it.
        assert [share for _, _, share in found] == [
            round(plays / counted, 4) for _, plays, _ in found
        ]


def test_a_period_with_no_counted_play_since_the_first_sync_has_no_group_at_all(zone):
    con = _starts_site(zone)
    # 7 March has no play, and 10 to 16 March none either: no rows, and so no zero.
    assert _starts(con, _custom("2026-03-07", "2026-03-07")) == []
    assert _starts(con, _custom("2026-03-10", "2026-03-16")) == []
    assert _starts(con, picked("month", month="1999-01")) == []


def _accepted_context_types():
    """The values `stg_plays` accepts as `context_type`, read from its dbt tests."""
    text = (ROOT / "transform/models/staging/_staging.yml").read_text(encoding="utf-8")
    column = text.split("      - name: context_type\n", 1)[1].split("      - name: ", 1)[0]
    (values,) = re.findall(r"- accepted_values:\n\s+arguments:\n\s+values: (\[.*\])\n", column)
    return json.loads(values)


def test_every_context_type_staging_accepts_has_a_group_of_its_own(zone):
    accepted = _accepted_context_types()
    assert sorted(accepted) == ["album", "artist", "playlist"]
    # One play of each type, on a day of its own. A type the page has no group for would
    # be counted under "Not recorded", as if Spotify had said nothing.
    found = {}
    for kind in accepted:
        play = Play("2026-03-03", playlist="mine") if kind == "playlist" else None
        con = _starts_site(zone, [play or Play("2026-03-03", context=kind)])
        (group,) = [name for name, plays, _ in _starts(con, picked("all")) if plays]
        found[kind] = group
    assert found == {"playlist": "Playlists", "album": "Albums", "artist": "Artist pages"}
    assert "Not recorded" not in found.values()
    # And the check does catch a type with no group: a made-up one is "Not recorded".
    con = _starts_site(zone, [Play("2026-03-03", context="album"), Play("2026-03-03")])
    con.execute("update backtrack.plays set context_type = 'made_up' where context_type is null")
    assert _starts(con, picked("all"))[-1] == ("Not recorded", 1, 0.5)


def test_a_playlist_is_spotify_made_when_the_warehouse_has_no_name_for_it(zone):
    con = _starts_site(zone)

    def groups():
        return {name: plays for name, plays, _ in _starts(con, WEEK)}

    assert (groups()["Playlists"], groups()["Spotify-made playlists"]) == (3, 1)
    # No share comes from a join that could repeat a play: the same playlist listed twice
    # leaves every count as it was.
    con.execute("insert into backtrack.playlists select * from backtrack.playlists")
    assert groups() == {
        "Playlists": 3,
        "Albums": 2,
        "Artist pages": 1,
        "Spotify-made playlists": 1,
        "Not recorded": 3,
    }
    # Or drop one: with no row at all for a playlist, its plays are still counted, under
    # the playlists with no name.
    con.execute("delete from backtrack.playlists")
    assert groups() == {
        "Playlists": 0,
        "Albums": 2,
        "Artist pages": 1,
        "Spotify-made playlists": 4,
        "Not recorded": 3,
    }


def test_where_plays_start_counts_only_since_the_first_sync_and_says_so(zone):
    con = _starts_site(zone)

    def state(first, last):
        return _one(con, "start_state", _custom(first, last))

    # The period ends before the first play that says where it was started from: a
    # sentence, and no rows, so never a zero.
    assert state("2026-02-10", "2026-03-02") == {
        "state": "before",
        "note": (
            "Only the sync records what a play was started from, and the first play that "
            "says is on 3 Mar 2026."
        ),
    }
    assert _starts(con, _custom("2026-02-10", "2026-03-02")) == []
    # It starts before that day and ends on or after it: counted in part, and it says
    # since when.
    assert state("2026-03-02", "2026-03-08") == {
        "state": "partly",
        "note": (
            "Counted since the first play that says what it was started from, on 3 Mar 2026. "
            "Older plays don't say."
        ),
    }
    assert state("2026-02-10", "2026-03-03")["state"] == "partly"
    # It starts on that day or later: nothing to add.
    assert state("2026-03-03", "2026-03-08") == {"state": "since", "note": ""}
    # A period with no days is not before anything.
    assert _one(con, "start_state", picked("month", month="1999-01"))["state"] == "since"

    # A warehouse where no play says where it was started from, as before the first sync.
    never = _session_site(zone, [Play("2026-03-03"), Play("2026-03-04")])
    assert _one(never, "start_state", picked("all")) == {
        "state": "before",
        "note": "Only the sync records what a play was started from, and no play here says yet.",
    }
    assert _starts(never, picked("all")) == []


def test_the_first_sync_day_is_the_first_play_with_a_context_counted_or_not(zone):
    # The Overview's rule: the first play that says where it was started from, whatever
    # it was started from and whether or not it counts.
    plays = [
        Play("2026-03-02"),
        Play("2026-03-03", context="album", counted=False, skipped=True),
        # A counted play of that same day, with no context.
        Play("2026-03-03"),
        Play("2026-03-04", context="artist"),
        Play("2026-03-05", playlist="mine"),
    ]
    con = _starts_site(zone, plays)
    assert "on 3 Mar 2026" in _one(con, "start_state", picked("all"))["note"]
    (overview,) = run_page_query(con, OVERVIEW, "playlist_state", picked("all"))
    assert "on 3 Mar 2026" in overview["note"]
    # The skipped play sets the day and is in no group. The table starts on the day the
    # note names: the play with no context on 3 March is in it, under "Not recorded", and
    # the one on the 2nd is not. A table that started on the first counted play with a
    # context, the 4th, would leave both out.
    assert [(name, plays) for name, plays, _ in _starts(con, picked("all")) if plays] == [
        ("Playlists", 1),
        ("Artist pages", 1),
        ("Not recorded", 1),
    ]


# How long sessions last.
LENGTHS = ["Under 15 min", "15 to 30 min", "30 to 60 min", "1 to 2 hours", "2 hours or more"]


def _lengths(con, inputs):
    rows = _q(con, "session_lengths", inputs)
    assert [row["position"] for row in rows] == list(range(1, len(rows) + 1))
    return [(row["length"], row["sessions"]) for row in rows]


def test_the_periods_sessions_are_counted_in_five_lengths(zone):
    con = _session_site(zone)

    # 10 minutes, 40 minutes, and 3 hours 5 minutes. All five bars are there, in order,
    # zero included.
    assert _lengths(con, WEEK) == [
        ("Under 15 min", 1),
        ("15 to 30 min", 0),
        ("30 to 60 min", 1),
        ("1 to 2 hours", 0),
        ("2 hours or more", 1),
    ]
    # The five counts add up to the Sessions total, for every period. The last 7 days, 14
    # to 20 March, have no session, and so no bars.
    totals = {}
    for period in PERIODS:
        inputs = picked(
            period, month="2026-03", custom_from="2026-02-23", custom_to="2026-03-01"
        )
        totals[period] = _one(con, "session_totals", inputs)["sessions"]
        assert sum(count for _, count in _lengths(con, inputs)) == totals[period], period
    assert totals == {"7d": 0, "30d": 5, "month": 4, "12m": 5, "all": 5, "custom": 2}
    # A period with no session has no bars, and the page says so in their place.
    assert _lengths(con, _custom("2026-03-10", "2026-03-16")) == []
    # The session of skips alone, on 4 March, is no session: no bars for that day either.
    assert _lengths(con, _custom("2026-03-04", "2026-03-04")) == []


def test_a_session_of_exactly_15_30_60_or_120_minutes_is_in_the_longer_length(zone):
    lengths = [0, 14, 15, 29, 30, 59, 60, 119, 120, 500]
    con = _session_site(zone, _one_session_a_day(lengths))

    found = {}
    for offset, minutes in enumerate(lengths):
        day = f"2026-03-{2 + offset:02d}"
        ((length,),) = [[name for name, count in _lengths(con, _custom(day, day)) if count]]
        found[minutes] = length
    assert found == {
        0: "Under 15 min",
        14: "Under 15 min",
        15: "15 to 30 min",
        29: "15 to 30 min",
        30: "30 to 60 min",
        59: "30 to 60 min",
        60: "1 to 2 hours",
        119: "1 to 2 hours",
        120: "2 hours or more",
        500: "2 hours or more",
    }
    assert _lengths(con, _custom("2026-03-02", "2026-03-11")) == [(name, 2) for name in LENGTHS]


# Skips. The period is again 2 to 8 March 2026.
SKIP_PLAYS = [
    # The 7 days before: 4 plays say whether they were skipped, and 1 was. One does not.
    *[Play("2026-02-24", skipped=False)] * 3,
    Play("2026-02-25", counted=False, skipped=True),
    Play("2026-02-26"),
    # The period: 8 say, and 3 were skipped. One was too short to count and not skipped.
    *[Play("2026-03-02", skipped=False)] * 4,
    Play("2026-03-03", counted=False, skipped=False),
    *[Play("2026-03-04", counted=False, skipped=True)] * 3,
    *[Play("2026-03-08")] * 2,
    # After it. The last play that was skipped is on the 10th, and the last that says
    # whether it was is on the 11th. The two on the 12th don't say.
    Play("2026-03-10", counted=False, skipped=True),
    Play("2026-03-11", skipped=False),
    *[Play("2026-03-12")] * 2,
]
# The page says "Only the export says whether a play was skipped." and then this.
SKIPS_NOTE = "The last play that says is on 11 Mar 2026."


def test_skips_are_counted_out_of_the_plays_that_say_whether_they_were_skipped(zone):
    con = _session_site(zone, SKIP_PLAYS)

    assert _one(con, "skips", WEEK) == {
        "recorded": 8,
        "skipped": 3,
        # 3 of 8, against 1 of 4: the share is out of the plays that say, so it is compared.
        "share": "37.5%",
        # The count is not: two of the period's plays don't say, so 3 is not all of its
        # skips for sure, and 3 against 1 would compare a part with a part.
        "skipped_change": "Not compared: not every play in this period says",
        "share_change": "Up from 25.0% in the 7 days before",
        # The page says "The share is" and then this.
        "out_of": "out of the 8 plays in this period that say whether they were skipped.",
        # The last day a play says, read from the plays: a day after the period, and the
        # day after the last skip.
        "note": SKIPS_NOTE,
    }
    # All time: 14 plays say, and 5 were skipped. The 5 that don't say are left out.
    whole = _one(con, "skips", picked("all"))
    assert (whole["recorded"], whole["skipped"], whole["share"]) == (14, 5, "35.7%")
    assert whole["out_of"] == (
        "out of the 14 plays in this period that say whether they were skipped."
    )
    # One play that says, and it was skipped.
    one = _one(con, "skips", _custom("2026-03-10", "2026-03-10"))
    assert (one["recorded"], one["skipped"], one["share"]) == (1, 1, "100.0%")
    assert one["out_of"] == "out of the 1 play in this period that says whether it was skipped."
    # One that says, and it was not: none skipped is a figure here, of a play that says.
    none = _one(con, "skips", _custom("2026-03-11", "2026-03-11"))
    assert (none["recorded"], none["skipped"], none["share"]) == (1, 0, "0.0%")


def test_the_last_day_a_play_says_is_named_when_that_play_was_itself_skipped(zone):
    # The last play that says whether it was skipped is one that was, on 5 March. The day
    # is the last with an answer, yes or no, and not the last with a "no".
    plays = [
        Play("2026-03-03", skipped=False),
        Play("2026-03-05", counted=False, skipped=True),
        Play("2026-03-07"),
    ]
    skips = _one(_session_site(zone, plays), "skips", picked("all"))
    assert skips["note"] == "The last play that says is on 5 Mar 2026."
    assert (skips["recorded"], skips["skipped"], skips["share"]) == (2, 1, "50.0%")


def test_a_share_and_a_percentage_go_to_the_nearest_and_are_not_cut_short(zone):
    # Two in three is 66.67: 66.7% to one decimal and 67% as a whole number. Cut short
    # they would read 66.6% and 66%.
    day = "the day before"
    one_day = _custom("2026-03-03", "2026-03-03")

    def skips(before, now):
        plays = []
        for on, (skipped, kept) in (("2026-03-02", before), ("2026-03-03", now)):
            plays += [Play(on, counted=False, skipped=True)] * skipped
            plays += [Play(on, skipped=False)] * kept
        found = _one(_session_site(zone, plays), "skips", one_day)
        return [found[name] for name in ("share", "skipped_change", "share_change")]

    # The share now: 2 of 3, after 1 of 3.
    assert skips((1, 2), (2, 1)) == ["66.7%", f"▲ 100% vs {day}", f"Up from 33.3% in {day}"]
    # The share before: 1 of 3, after 2 of 3.
    assert skips((2, 1), (1, 2)) == ["33.3%", f"▼ 50% vs {day}", f"Down from 66.7% in {day}"]
    # The percentage: 5 skipped after 3 is two thirds more.
    assert skips((3, 3), (5, 1))[1] == f"▲ 67% vs {day}"
    # The busiest day's share: 2 of the 3 plays of 2 and 3 March.
    con = _session_site(zone, [Play("2026-03-02")] * 2 + [Play("2026-03-03")])
    busiest = _one(con, "busiest", _custom("2026-03-02", "2026-03-03"))
    assert (busiest["plays"], busiest["day_plays"]) == (3, 2)
    assert busiest["day_share"] == "66.7% of plays"
    # A session total's percentage: sessions of 50 minutes after sessions of 30.
    assert _changes(zone, [30], [50])[1:3] == [f"▲ 67% vs {day}"] * 2


def test_a_period_with_no_play_that_says_has_neither_a_zero_nor_a_share(zone):
    con = _session_site(zone, SKIP_PLAYS)

    # 8 March's two plays don't say, and 12 to 16 March has two more that don't.
    for inputs in (_custom("2026-03-08", "2026-03-08"), _custom("2026-03-12", "2026-03-16")):
        skips = _one(con, "skips", inputs)
        assert skips["recorded"] == 0
        for column in ("skipped", "share", "skipped_change", "share_change", "out_of"):
            assert skips[column] is None, column
        # The sentence about where skips come from is still there.
        assert skips["note"] == SKIPS_NOTE
    # A period with no days at all.
    skips = _one(con, "skips", picked("month", month="1999-01"))
    assert (skips["recorded"], skips["skipped"], skips["share"]) == (0, None, None)
    # A warehouse where no play says at all, as one the export has not reached.
    never = _session_site(zone, [Play("2026-03-03"), Play("2026-03-04")])
    skips = _one(never, "skips", picked("all"))
    assert (skips["recorded"], skips["skipped"], skips["share"]) == (0, None, None)
    assert skips["note"] == "No play here says yet."


def _skip_changes(zone, before, now, first_day=FIRST_DAY):
    """The two comparisons for 3 March against the day before. Each day is (skipped, not).

    Every play of both days says whether it was skipped, so the count is compared too.
    """
    plays = []
    for day, (skipped, kept) in (("2026-03-02", before), ("2026-03-03", now)):
        plays += [Play(day, counted=False, skipped=True)] * skipped
        plays += [Play(day, skipped=False)] * kept
    con = _session_site(zone, plays, first_day=first_day)
    skips = _one(con, "skips", _custom("2026-03-03", "2026-03-03"))
    return skips["skipped_change"], skips["share_change"]


def _same_listening(says):
    """Fourteen days of the same listening, 2 to 15 March: 8 plays kept and 2 skipped a day.

    `says` is the days whose plays say whether they were skipped, as the export's do. A
    play of any other day says nothing, as one only the sync has.
    """
    plays = []
    for number in range(2, 16):
        day = f"2026-03-{number:02d}"
        said = day in says
        plays += [Play(day, skipped=False if said else None)] * 8
        plays += [Play(day, counted=False, skipped=True if said else None)] * 2
    return plays


def test_the_count_of_skips_is_compared_only_when_every_play_of_both_periods_says(zone):
    # Only the export says whether a play was skipped, and it stops while the sync carries
    # on. The period is 9 to 15 March, against 2 to 8 March, and the listening is the same
    # on every one of the 14 days.
    week = _custom("2026-03-09", "2026-03-15")
    before = "the 7 days before"
    days = [f"2026-03-{number:02d}" for number in range(2, 16)]

    def skips(says):
        found = _one(_session_site(zone, _same_listening(says)), "skips", week)
        return [found[name] for name in ("skipped", "share", "skipped_change", "share_change")]

    # Every play of both periods says: 14 skips after 14, and 20% after 20%.
    assert skips(days) == [14, "20.0%", f"Same as {before}", f"Same as {before}"]
    # The export stops inside the period, after the 12th. The 8 skips it has are those of
    # four days, and the period before has seven days' worth: nothing changed, and the
    # count would read "▼ 43%". It is not compared, and its line says why. The share is
    # out of the plays that say, so it still is: 8 of 40 after 14 of 70.
    assert skips(days[:11]) == [
        8,
        "20.0%",
        "Not compared: not every play in this period says",
        f"Same as {before}",
    ]
    # The export stops inside the period before, after the 5th: no play of the period
    # says, so there is no count, no share and nothing compared.
    assert skips(days[:4]) == [None, None, None, None]
    # The period is whole and the period before is not: its first two days' plays don't
    # say, as an old export's may not. 14 against the 10 it has would read "▲ 40%".
    assert skips(days[2:]) == [
        14,
        "20.0%",
        f"Not compared: not every play in {before} says",
        f"Same as {before}",
    ]
    # No play at all in the period before says: that is said first, of both figures.
    nothing_before = f"No play in {before} says whether it was skipped"
    assert skips(days[7:]) == [14, "20.0%", nothing_before, nothing_before]


def test_one_play_that_does_not_say_is_enough_to_leave_the_count_of_skips_uncompared(zone):
    # Every play of 2 and 3 March says, but for one: 1 skip of 4 on each day. The share is
    # still compared, out of the plays that say.
    day = "the day before"
    says = [
        play
        for date in ("2026-03-02", "2026-03-03")
        for play in [Play(date, counted=False, skipped=True)] + [Play(date, skipped=False)] * 3
    ]
    now = "Not compared: not every play in this period says"
    before = f"Not compared: not every play in {day} says"
    for silent, expected in (
        ([], f"Same as {day}"),
        ([Play("2026-03-03")], now),
        ([Play("2026-03-02")], before),
        # A play too short to count is a play all the same.
        ([Play("2026-03-03", counted=False)], now),
        ([Play("2026-03-02", counted=False)], before),
    ):
        con = _session_site(zone, says + silent)
        skips = _one(con, "skips", _custom("2026-03-03", "2026-03-03"))
        assert (skips["skipped_change"], skips["share_change"]) == (expected, f"Same as {day}")


def test_skips_are_compared_with_the_period_before_in_words(zone):
    day = "the day before"
    # 2 of 4 after 2 of 4.
    assert _skip_changes(zone, (2, 2), (2, 2)) == (f"Same as {day}", f"Same as {day}")
    # 1 of 10 after 2 of 4: fewer, and a smaller share.
    assert _skip_changes(zone, (2, 2), (1, 9)) == (f"▼ 50% vs {day}", f"Down from 50.0% in {day}")
    # 3 of 4 after none of 4: up from none, and from a share of 0.
    assert _skip_changes(zone, (0, 4), (3, 1)) == (
        f"Up from none in {day}",
        f"Up from 0.0% in {day}",
    )
    # 300 of 600 after 301 of 602: about the same number, and the same share.
    assert _skip_changes(zone, (301, 301), (300, 300)) == (
        f"About the same as {day}",
        f"Same as {day}",
    )
    # No play the day before says whether it was skipped: nothing to compare with, which is
    # not the same as no skips.
    assert _skip_changes(zone, (0, 0), (1, 1)) == (
        f"No play in {day} says whether it was skipped",
        f"No play in {day} says whether it was skipped",
    )
    # The warehouse starts on the day picked.
    assert _skip_changes(zone, (0, 0), (1, 1), first_day="2026-03-03") == (
        "No whole period before this one",
        "No whole period before this one",
    )


OTHER_FIGURES = [
    "session_totals",
    "busiest",
    "listening_clock",
    "year",
    "year_days",
    "year_note",
    "start_state",
    "starts",
    "session_lengths",
]


def test_a_skipped_play_is_in_no_count_of_plays_and_one_inside_a_session_changes_no_figure(zone):
    # The sessions' plays, each started from an album, and then the same with skipped plays
    # put in: one in the middle of each session the period has, two of them from a
    # playlist, and two in sessions of their own on days with no other play. Every figure
    # but the skips is as it was. A skipped play at a session's edge is another matter: the
    # two tests after this one.
    plays = [
        Play(play.day, hour=play.hour, at=play.at, session=play.session, context="album")
        for play in SESSION_PLAYS
        if play.counted
    ]
    skipped = [
        at("2026-03-02", "09:05:00", session="a", counted=False, skipped=True),
        at("2026-03-03", "20:10:00", session="b", counted=False, skipped=True, playlist="mine"),
        at("2026-03-09", "01:00:00", session="c", counted=False, skipped=True),
        at("2026-03-05", "12:00:00", session="skips", counted=False, skipped=True, playlist="mine"),
        at("2026-03-06", "12:00:00", session="skips-too", counted=False, skipped=True),
    ]
    without = _starts_site(zone, plays)
    with_skips = _starts_site(zone, plays + skipped)
    for inputs in (WEEK, picked("all"), _custom("2026-03-05", "2026-03-06")):
        for name in OTHER_FIGURES:
            assert _q(with_skips, name, inputs) == _q(without, name, inputs), name
    # And the skips do see them: 5 plays say, and all 5 were skipped.
    assert _one(without, "skips", picked("all"))["recorded"] == 0
    skips = _one(with_skips, "skips", picked("all"))
    assert (skips["recorded"], skips["skipped"]) == (5, 5)


def test_a_skipped_play_at_the_end_of_a_session_still_stretches_its_length(zone):
    # A session is made of every play, counted or not, and runs from its first play to its
    # last (fct_sessions, ADR 0032). So a skipped play at either end is in no count, and
    # the session is still as long as it was: 10 minutes here, not 5.
    plays = [
        at("2026-03-02", "09:00:00", session="a"),
        at("2026-03-02", "09:05:00", session="a"),
        at("2026-03-02", "09:10:00", session="a", counted=False, skipped=True),
    ]
    totals = _one(_session_site(zone, plays), "session_totals", _custom("2026-03-02", "2026-03-02"))
    assert (totals["sessions"], totals["longest"], totals["plays_per_session"]) == (
        1,
        "10 min",
        "2.0",
    )


def test_a_skipped_play_that_opens_a_session_puts_it_on_the_day_it_was_skipped(zone):
    # A session belongs to the day of its first play, counted or not. One skipped play late
    # on 1 March opens it, and its two counted plays are early on the 2nd: the plays are
    # the 2nd's, and the session and its 20 minutes are the 1st's.
    plays = [
        at("2026-03-01", "23:50:00", session="a", counted=False, skipped=True),
        at("2026-03-02", "00:05:00", session="a"),
        at("2026-03-02", "00:10:00", session="a"),
    ]
    con = _session_site(zone, plays)
    first = _one(con, "session_totals", _custom("2026-03-01", "2026-03-01"))
    assert (first["sessions"], first["longest"], first["plays_per_session"]) == (1, "20 min", "2.0")
    assert _one(con, "session_totals", _custom("2026-03-02", "2026-03-02"))["sessions"] == 0
    assert _one(con, "busiest", _custom("2026-03-01", "2026-03-01"))["plays"] == 0
    assert _one(con, "busiest", _custom("2026-03-02", "2026-03-02"))["plays"] == 2


# Every figure at once, at the period's two edges.


def test_every_query_counts_the_periods_first_and_last_day_and_none_outside(zone):
    # The period is Monday 2 to Sunday 8 March 2026 and the 7 days before it are 23
    # February to 1 March. A session starts on the day before each of the two, on the first
    # and the last day of each, and on the day after the period. Each has its own length,
    # hour and starting place, so a day too many or too few at either end of either would
    # change a figure below.
    def session(day, start, end, **more):
        return [at(day, start, session=day, **more), at(day, end, session=day, **more)]

    plays = [
        # The first play that says what it was started from: every day below is after it.
        Play("2026-02-01", context="album"),
        # The day before the 7 days before: 100 minutes, and three skipped plays.
        *session("2026-02-22", "03:00:00", "04:40:00", playlist="mine", skipped=False),
        *[Play("2026-02-22", counted=False, skipped=True, session="2026-02-22")] * 3,
        # The 7 days before: 20 minutes on the first day and 40 on the last, with one skip.
        *session("2026-02-23", "09:00:00", "09:20:00", playlist="mine", skipped=False),
        *session("2026-03-01", "09:00:00", "09:40:00", playlist="mine", skipped=False),
        at("2026-03-01", "09:10:00", session="2026-03-01", counted=False, skipped=True),
        # The period: 10 minutes on the first day and 50 on the last, with one skip.
        *session("2026-03-02", "05:00:00", "05:10:00", context="album", skipped=False),
        *session("2026-03-08", "05:00:00", "05:50:00", context="artist", skipped=False),
        at("2026-03-08", "05:20:00", session="2026-03-08", counted=False, skipped=True),
        # The day after: 200 minutes and five plays in one hour, two more of them skipped.
        *session("2026-03-09", "07:00:00", "10:20:00", playlist="mine", skipped=False),
        *[at("2026-03-09", "07:30:00", session="2026-03-09", playlist="mine")] * 3,
        *[at("2026-03-09", "07:40:00", session="2026-03-09", counted=False, skipped=True)] * 2,
    ]
    con = _site(plays, LAST_DAY, zone, first_day=FIRST_DAY, playlists=STARTS_PLAYLISTS)
    seven = "the 7 days before"

    # Two sessions against two: 10 and 50 minutes against 20 and 40.
    assert _one(con, "session_totals", WEEK) == {
        "sessions": 2,
        "sessions_change": f"Same as {seven}",
        "typical": "30 min",
        "typical_change": f"Same as {seven}",
        "longest": "50 min",
        "longest_change": f"▲ 25% vs {seven}",
        "plays_per_session": "2.0",
        "plays_per_session_change": f"Same as {seven}",
    }
    # Four counted plays, all in hour 5: two on the Monday and two on the Sunday.
    assert _one(con, "busiest", WEEK) == {
        "plays": 4,
        "hour": "05:00",
        "hour_plays": 4,
        "day": "Monday",
        "day_plays": 2,
        "day_share": "50.0% of plays",
    }
    clock = {
        (cell["weekday"], cell["hour"]): cell["plays"]
        for cell in _q(con, "listening_clock", WEEK)
        if cell["plays"]
    }
    assert clock == {("Mon", "05"): 2, ("Sun", "05"): 2}
    # The year ends on the period's last day, and the period's days are marked from its
    # first: the day before has its plays, and is not in the period.
    days = [row for row in _q(con, "year_days", WEEK) if row["day"]]
    assert max(row["day"] for row in days) == "2026-03-08"
    assert [row["day"] for row in days if row["in_period"]] == _every_day(
        "2026-03-02", "2026-03-08"
    )
    assert {row["day"]: row["plays"] for row in days if row["plays"]} == {
        "2026-02-01": 1,
        "2026-02-22": 2,
        "2026-02-23": 2,
        "2026-03-01": 2,
        "2026-03-02": 2,
        "2026-03-08": 2,
    }
    # Two plays from an album and two from an artist's page. Every play outside the period
    # is from a playlist.
    assert _starts(con, WEEK) == [
        ("Playlists", 0, 0),
        ("Albums", 2, 0.5),
        ("Artist pages", 2, 0.5),
        ("Spotify-made playlists", 0, 0),
        ("Not recorded", 0, 0),
    ]
    assert _one(con, "start_state", WEEK)["state"] == "since"
    assert _lengths(con, WEEK) == [
        ("Under 15 min", 1),
        ("15 to 30 min", 0),
        ("30 to 60 min", 1),
        ("1 to 2 hours", 0),
        ("2 hours or more", 0),
    ]
    # Five plays say whether they were skipped and one was, as in the 7 days before.
    skips = _one(con, "skips", WEEK)
    assert (skips["recorded"], skips["skipped"], skips["share"]) == (5, 1, "20.0%")
    assert (skips["skipped_change"], skips["share_change"]) == (f"Same as {seven}",) * 2


# What the page draws, and with what.

# Each figure's column, its title, and its format when it is a count. The other figures
# are text the query has already put in the form it shows.
SESSION_VALUES = [
    ("sessions", "Sessions", " fmt=num0"),
    ("typical", "Typical session", ""),
    ("longest", "Longest session", ""),
    ("plays_per_session", "Plays per session", ""),
]
SKIP_VALUES = [("skipped", "Skipped plays", " fmt=num0"), ("share", "Share skipped", "")]
WORDS = 'comparisonDelta=false comparisonTitle=""'
CLOCK = (
    "<Heatmap data={listening_clock} x=hour y=weekday value=plays valueFmt=num0 "
    'title="Plays by weekday and hour, New Zealand time" valueLabels=false '
    'emptySet=pass emptyMessage="No plays in this period." />\n'
)
YEAR = (
    "<Value data={year_note} column=note />\n"
    "\n"
    "<Heatmap data={year_days} x=week y=weekday value=plays xSort=column_order "
    "ySort=day_of_week nullsZero=false zeroDisplay=0 valueLabels=false valueFmt=num0 "
    'cellHeight=20 leftPadding=24 title="Plays on each day" emptySet=pass '
    'emptyMessage="No days in this period." />\n'
)
STARTS = (
    "<DataTable data={starts} rows=5 downloadable=false sortable=false emptySet=pass "
    'emptyMessage="No plays to count in this period.">\n'
    '    <Column id=started_from title="Started from" />\n'
    '    <Column id=plays title="Plays" contentType=bar fmt=num0 />\n'
    '    <Column id=share title="Share" fmt=pct1 />\n'
    "</DataTable>\n"
    "\n"
    "{#if start_state[0]?.state !== 'since'}\n"
    "\n"
    "<Value data={start_state} column=note />\n"
    "\n"
    "{/if}\n"
)
# The bars lie on their sides, so the axis that counts sessions is the chart library's x
# axis. Left alone it splits a count of one into fifths and labels them "0 0 0 1 1 1", so
# the chart's own `echartsOptions` hands it the one option that keeps its steps whole.
LENGTHS_CHART = (
    "<BarChart data={session_lengths} x=length y=sessions sort=false labels=true swapXY=true "
    'title="Sessions by length" yAxisTitle="Sessions" yFmt=num0 '
    "echartsOptions={{xAxis: {minInterval: 1}}} emptySet=pass "
    'emptyMessage="No session started in this period." />\n'
)
NOT_RECORDED = (
    "Spotify gives no starting place for Liked Songs, radio, search or the queue, so those "
    'plays are under "Not recorded".'
)


def _sections(page=HABITS):
    """The page's sections by heading, each as the text under it."""
    _, *parts = re.split(r"^## (.+)\n", _page_text(page), flags=re.MULTILINE)
    return dict(zip(parts[::2], parts[1::2], strict=True))


def _big_values(branch):
    return [line for line in branch.splitlines() if line.startswith("<BigValue ")]


def test_the_page_has_six_sections_in_the_order_of_the_spec():
    assert list(_sections()) == [
        "Sessions",
        "When I listen",
        "Every day for a year",
        "Where plays start",
        "How long sessions last",
        "Skips",
    ]
    # One line above them says what a day and a play are here, and which days are shown.
    text = _page_text(HABITS)
    (showing,) = [line for line in text.splitlines() if SHOWING in line]
    assert showing == (
        "Every day and hour is New Zealand's. A play is one that counts: a skipped or a "
        f"short play is not one, and is counted only under Skips. {SHOWING}"
    )
    assert text.index(showing) < text.index("## Sessions")


def test_the_session_totals_are_four_big_values_or_one_sentence():
    section = _sections()["Sessions"]
    # With no session in the period there is no typical or longest one to show: one
    # sentence stands in place of all four.
    (shown, sentence) = re.findall(
        r"^\{#if session_totals\[0\]\?\.sessions > 0\}\n(.*)"
        r"^\{:else if session_totals\.dataLoaded\}\n(.*?)^\{/if\}\n",
        section,
        re.MULTILINE | re.DOTALL,
    )[0]
    assert sentence.strip() == "No session started in this period."
    # All time has no period before it, so no comparison. Otherwise each figure has its
    # own line of words, the query's own: Evidence adds no arrow or colour to them.
    ((all_time, compared),) = re.findall(
        r"^\{#if inputs\.period === 'all'\}\n(.*?)^\{:else\}\n(.*?)^\{/if\}\n",
        shown,
        re.MULTILINE | re.DOTALL,
    )
    assert _big_values(all_time) == [
        f'<BigValue data={{session_totals}} value={name} title="{title}"{fmt} />'
        for name, title, fmt in SESSION_VALUES
    ]
    assert _big_values(compared) == [
        f'<BigValue data={{session_totals}} value={name} title="{title}"{fmt} '
        f"comparison={name}_change {WORDS} />"
        for name, title, fmt in SESSION_VALUES
    ]
    assert section.count("<BigValue ") == 8
    # Each column they read is one the query gives.
    totals = _one(_site([], LAST_DAY, "UTC"), "session_totals", picked("all"))
    assert list(totals) == [
        column for name, _, _ in SESSION_VALUES for column in (name, f"{name}_change")
    ]
    # The page says what a session and its length are, where the README says it too.
    assert (
        "A session is a run of plays with no more than 30 minutes between one and the next."
        in section
    )
    assert "so a session of one play is 0 minutes long." in section
    assert "The typical session is the median" in shown


def test_the_busiest_hour_and_day_stand_above_the_overviews_clock():
    section = _sections()["When I listen"]
    ((shown, sentence),) = re.findall(
        r"^\{#if busiest\[0\]\?\.plays > 0\}\n(.*?)^\{:else if busiest\.dataLoaded\}\n(.*?)"
        r"^\{/if\}\n",
        section,
        re.MULTILINE | re.DOTALL,
    )
    # The day's share of the period's plays is the line under it. It is words, and no
    # comparison with anything.
    assert _big_values(shown) == [
        '<BigValue data={busiest} value=hour title="Busiest hour" />',
        f'<BigValue data={{busiest}} value=day title="Busiest day" comparison=day_share {WORDS} />',
    ]
    assert sentence.strip() == "No plays in this period."
    # The clock is outside the `{#if}`: it is drawn, and its query run, whatever the period
    # holds. It is drawn as the Overview draws it.
    assert section.endswith("{/if}\n\n" + CLOCK + "\n")
    assert _page_text(OVERVIEW).rstrip("\n").endswith(CLOCK.rstrip("\n"))
    assert _page_text(HABITS).count("<Heatmap ") == 2


def test_the_year_the_starts_and_the_lengths_are_each_one_stock_component():
    sections = _sections()
    assert sections["Every day for a year"] == f"\n{YEAR}\n"
    assert sections["How long sessions last"] == f"\n{LENGTHS_CHART}\n"
    # Where plays start: what the table counts, the sentence about what Spotify does not
    # say, the table, and the note for a period that starts before the first sync day.
    assert sections["Where plays start"] == (
        f"\nWhat each counted play was started from. {NOT_RECORDED}\n\n{STARTS}\n"
    )
    # The table's rows are in the query's order, and stay in it: its columns can't be
    # sorted. Each column is one the query gives.
    con = _starts_site("UTC")
    assert list(_q(con, "starts", WEEK)[0]) == ["position", "started_from", "plays", "share"]
    assert list(_q(con, "session_lengths", WEEK)[0]) == ["position", "length", "sessions"]
    assert list(_q(con, "year_days", WEEK)[0]) == [
        "week",
        "column_order",
        "weekday",
        "day_of_week",
        "day",
        "plays",
        "in_period",
    ]


def test_the_skips_are_two_big_values_or_one_sentence_and_always_say_where_they_come_from():
    section = _sections()["Skips"]
    ((shown, sentence),) = re.findall(
        r"^\{#if skips\[0\]\?\.recorded > 0\}\n(.*)^\{:else if skips\.dataLoaded\}\n(.*?)"
        r"^\{/if\}\n",
        section,
        re.MULTILINE | re.DOTALL,
    )
    # A period with no play that says whether it was skipped has a sentence: no zero and
    # no share.
    assert sentence.strip() == "No play in this period says whether it was skipped."
    ((all_time, compared),) = re.findall(
        r"^\{#if inputs\.period === 'all'\}\n(.*?)^\{:else\}\n(.*?)^\{/if\}\n",
        shown,
        re.MULTILINE | re.DOTALL,
    )
    assert _big_values(all_time) == [
        f'<BigValue data={{skips}} value={name} title="{title}"{fmt} />'
        for name, title, fmt in SKIP_VALUES
    ]
    assert _big_values(compared) == [
        f'<BigValue data={{skips}} value={name} title="{title}"{fmt} '
        f"comparison={name}_change {WORDS} />"
        for name, title, fmt in SKIP_VALUES
    ]
    # What the share is out of, under the two figures. The line starts with words, so it
    # is a paragraph of its own and not run on after the figures.
    assert shown.rstrip().endswith("\n\nThe share is <Value data={skips} column=out_of />")
    # Where skips come from, and the last day a play says, is outside the `{#if}`.
    assert section.endswith(
        "{/if}\n\nOnly the export says whether a play was skipped. "
        "<Value data={skips} column=note />\n"
    )
    assert _page_text(HABITS).count("<BigValue ") == 8 + 2 + 4


# A count is a whole number with a comma at each thousand, whatever its size. That every
# number this page's components draw names its format is held by the rule the Overview and
# the Charts page share, `test_every_number_a_page_shows_names_its_format` in
# tests/test_dashboard_pages.py, which lists this page's figures too. A count inside a
# sentence is text by the time a component has it, so its query writes the commas: the two
# tests here.


def test_a_figure_in_one_of_the_pages_sentences_has_its_thousands_separated():
    # A custom period of 1,201 days with as many days before it (tests/dashboard_pages.py).
    # 1,500 sessions of one play and 1,200 skipped plays in it, after 1 session and 1 skip,
    # and every play says whether it was skipped. One zone: the warehouse takes seconds to
    # make, and the tests of the period hold its days under all three.
    plays = [
        Play("2023-07-01", session="before", skipped=False),
        Play("2023-07-01", session="before", counted=False, skipped=True),
    ]
    plays += [Play("2026-11-01", session=f"now-{number}", skipped=False) for number in range(1500)]
    plays += [Play("2026-11-01", session="now-0", counted=False, skipped=True)] * 1200
    con = _site(plays, THOUSANDS_LAST_DAY, "UTC", first_day=THOUSANDS_FIRST_DAY)
    inputs = thousands_picked()
    before = "the 1,201 days before"
    assert _one(con, "period", inputs)["compared_with"] == before
    # 1,499 more sessions than 1 is 149,900% of it, and 1,199 more skips is 119,900%.
    totals = _one(con, "session_totals", inputs)
    assert (totals["sessions"], totals["sessions_change"]) == (1500, f"▲ 149,900% vs {before}")
    skips = _one(con, "skips", inputs)
    assert (skips["skipped"], skips["skipped_change"]) == (1200, f"▲ 119,900% vs {before}")
    assert skips["out_of"] == (
        "out of the 2,700 plays in this period that say whether they were skipped."
    )
    # And no text any of the page's queries gives holds four digits in a row but a year.
    assert bare_figures(con, HABITS, inputs) == []


def test_a_count_in_a_sentence_has_a_comma_at_each_thousand(zone):
    # 1,234 plays say whether they were skipped, and 1,000 of them were.
    plays = [Play("2026-03-03", counted=False, skipped=True)] * 1000
    plays += [Play("2026-03-03", skipped=False)] * 234
    skips = _one(_session_site(zone, plays), "skips", picked("all"))
    assert (skips["recorded"], skips["skipped"]) == (1234, 1000)
    assert skips["out_of"] == (
        "out of the 1,234 plays in this period that say whether they were skipped."
    )
    # Under a thousand there is none.
    few = _one(_session_site(zone, plays[:999]), "skips", picked("all"))
    assert few["out_of"] == (
        "out of the 999 plays in this period that say whether they were skipped."
    )


def test_no_query_is_read_only_inside_a_block_that_can_be_off():
    # A query that nothing on the page reads as it first loads is never run by the build,
    # and a mistake in it would pass. Each query here is read by a component or by an
    # `{#if}` that is outside every other `{#if}`: at the top level of the page.
    # What the page draws starts with the warning every page holds, whose `{#if}` reads
    # its query, and then the freshness line.
    text = _page_text(HABITS).rpartition("\n```\n")[2]
    assert text.startswith("\n{#if build_warning[0]?.failed > 0}\n")
    assert "{/if}\n\nData as of <Value data={freshness} " in text
    depth = 0
    read_at_top = set()
    values_at_top = set()
    for line in text.splitlines():
        if line.startswith("{/if}"):
            depth -= 1
        if depth == 0:
            read_at_top.update(re.findall(r"data=\{(\w+)\}", line))
            read_at_top.update(re.findall(r"^\{#if (\w+)\[0\]", line))
            values_at_top.update(re.findall(r"<Value data=\{(\w+)\}", line))
        if line.startswith("{#if "):
            depth += 1
    assert depth == 0
    # `year` is the one query no component reads: the two queries that draw the year do.
    assert read_at_top == set(page_queries(HABITS)) - {"year"}
    # A `<Value>` reads the day the data ends and the period there, so a mistake in either
    # of those two queries stops the strict build by itself: they are the two the build of
    # planted mistakes below leaves out.
    assert {"freshness", "period"} <= values_at_top
    # The warning's query gets its planted mistake on every page at once, in
    # tests/test_dashboard_pages.py.
    planted = set(PLANTED) | set(PLANTED_IN_THE_MONTH_LIST)
    assert set(page_queries(HABITS)) - planted == {"build_warning", "freshness", "period", "year"}
    assert "${year}" in page_queries(HABITS)["year_days"]
    assert "${year}" in page_queries(HABITS)["year_note"]


def test_the_nav_lists_habits_after_charts_and_before_data_health():
    def front_matter(page):
        _, front, _ = _page_text(page).split("---\n", 2)
        return dict(line.split(": ", 1) for line in front.splitlines())

    # Evidence's nav has the index page first and then the others by `sidebar_position`.
    # The three detail pages are not in it (tests/test_dashboard_details.py).
    assert sorted(path.name for path in PAGES.glob("*.md")) == [
        "artist.md",
        "charts.md",
        "data-health.md",
        HABITS,
        OVERVIEW,
        "playlist.md",
        "song.md",
    ]
    assert front_matter(OVERVIEW) == {"title": "Overview"}
    assert front_matter("charts.md") == {"title": "Charts", "sidebar_position": "1"}
    assert front_matter(HABITS) == {"title": "Habits", "sidebar_position": "2"}
    assert front_matter("data-health.md") == {"title": "Data health", "sidebar_position": "3"}


# Nothing on the page can be handed no rows without something to show for it.

ONE_ROW = ["session_totals", "busiest", "year_note", "start_state", "skips"]
NO_ROWS = ["starts", "session_lengths"]


def test_the_queries_behind_a_figure_or_a_sentence_always_give_one_row(zone):
    # A warehouse of one day with no play at all, then one with plays, whichever period is
    # picked, a month the warehouse does not hold included.
    for con in (_site([], LAST_DAY, zone), _starts_site(zone), _session_site(zone, SKIP_PLAYS)):
        for period in PERIODS:
            for month in ("2026-03", "1999-01"):
                inputs = picked(period, month=month, custom_from=LAST_DAY, custom_to=LAST_DAY)
                for name in ONE_ROW:
                    assert len(_q(con, name, inputs)) == 1, (name, period, month)
                assert len(_q(con, "listening_clock", inputs)) == 168, (period, month)
    assert len(_q(con, "freshness", {})) == 1
    # The warning every page holds: one row, and no failure in the default results file.
    assert _q(con, "build_warning", {})[0]["failed"] == 0
    assert len(_q(con, "months", {})) >= 1


def test_a_period_with_no_plays_has_a_sentence_for_every_section(zone):
    # A warehouse of one day with no play at all: every figure the page shows only when
    # there is one is off, and every card that takes rows has none or draws nothing played.
    con = _site([], LAST_DAY, zone)
    for period in PERIODS:
        inputs = picked(period, month="2026-03", custom_from=LAST_DAY, custom_to=LAST_DAY)
        assert _one(con, "session_totals", inputs)["sessions"] == 0, period
        assert _one(con, "busiest", inputs) == {
            "plays": 0,
            "hour": None,
            "hour_plays": None,
            "day": None,
            "day_plays": None,
            "day_share": None,
        }, period
        assert {cell["plays"] for cell in _q(con, "listening_clock", inputs)} == {0}, period
        for name in NO_ROWS:
            assert _q(con, name, inputs) == [], (name, period)
        assert _one(con, "start_state", inputs)["state"] == "before", period
        assert _one(con, "skips", inputs)["recorded"] == 0, period
        # The year is still drawn: the one day the warehouse holds, with no plays, and the
        # days before it blank.
        days = [row for row in _q(con, "year_days", inputs) if row["day"]]
        assert {row["plays"] for row in days} == {0, None}, period
        assert [row["day"] for row in days if row["plays"] == 0] == [LAST_DAY], period
    # A month the warehouse does not hold picks no days: no year either, and its card says so.
    nothing = picked("month", month="1999-01")
    assert _q(con, "year_days", nothing) == []
    assert _one(con, "year_note", nothing)["days"] == 0


# The whole page on the warehouse dbt builds from the fake data.


def test_on_the_fake_warehouse_every_habits_figure_is_the_marts_own(built, tmp_path):
    # The `built` warehouse is made by the fake generator, the loader and dbt. It is read
    # here from a copy, since the source step's rows are written beside the marts.
    copy = tmp_path / "listening.duckdb"
    shutil.copy(built["warehouse"], copy)
    con = duckdb.connect(str(copy))
    load_sources(con)

    def count(sql, *values):
        return con.execute(sql, list(values)).fetchall()[0][0]

    (last_day,) = con.execute("select max(date_day) from marts.dim_date").fetchall()[0]
    last = last_day.isoformat()
    for period in PERIODS:
        inputs = picked(period, month=last[:7], custom_from=last[:7], custom_to=last)
        found = _one(con, "period", inputs)
        first, end = found["start_day"], found["end_day"]
        assert first is not None, period
        within = "cast(date_nz as varchar) between ? and ?"

        # Sessions, straight from the mart: the count, the median and the longest length in
        # whole minutes, and the plays per session. Each length is worked out here, from the
        # session's two instants: both are moved to UTC first, since Python takes one time
        # from another by the clock on the wall when the two are in one zone.
        lengths = sorted(
            (ended.astimezone(datetime.UTC) - started.astimezone(datetime.UTC))
            // datetime.timedelta(minutes=1)
            for started, ended in con.execute(
                "select started_at, ended_at from marts.fct_sessions "
                f"where tracks_played > 0 and {within}",
                [first, end],
            ).fetchall()
        )
        totals = _one(con, "session_totals", inputs)
        assert totals["sessions"] == len(lengths) > 0, period
        middle = (lengths[(len(lengths) - 1) // 2] + lengths[len(lengths) // 2]) // 2
        assert totals["typical"] == _minutes(middle), period
        assert totals["longest"] == _minutes(lengths[-1]), period
        counted_in_sessions = count(
            f"select sum(tracks_played) from marts.fct_sessions where {within}", first, end
        )
        # A half goes up, as the page's does: Python's own `round` takes a half to the even
        # number, so 2.25 would read "2.2" here and "2.3" on the page.
        tenths = (20 * counted_in_sessions + len(lengths)) // (2 * len(lengths))
        assert totals["plays_per_session"] == f"{tenths // 10}.{tenths % 10}", period
        assert sum(count_ for _, count_ in _lengths(con, inputs)) == len(lengths), period

        # The clock, the busiest hour and day and the year, against the counted plays.
        counted = count(
            f"select count(*) from marts.fct_plays where is_counted and {within}", first, end
        )
        busiest = _one(con, "busiest", inputs)
        cells = _q(con, "listening_clock", inputs)
        assert busiest["plays"] == sum(cell["plays"] for cell in cells) == counted > 0, period
        assert busiest["hour_plays"] == max(
            sum(cell["plays"] for cell in cells if cell["hour"] == f"{hour:02d}")
            for hour in range(24)
        ), period
        assert busiest["day_plays"] == max(
            sum(cell["plays"] for cell in cells if cell["weekday"] == weekday)
            for weekday in WEEKDAYS
        ), period
        days = sorted(
            (row for row in _q(con, "year_days", inputs) if row["day"]),
            key=lambda row: row["day"],
        )
        assert days[-1]["day"] == end and len(days) in (365, 366), period
        assert len({row["day"] for row in days}) == len(days), period
        # The year's days in the period hold the period's plays, as far back as the year
        # goes: all time is longer than a year.
        assert sum(row["plays"] for row in days if row["in_period"]) == count(
            f"select count(*) from marts.fct_plays where is_counted and {within}",
            max(first, days[0]["day"]),
            end,
        ), period
        assert sum(row["plays"] or 0 for row in days) == count(
            f"select count(*) from marts.fct_plays where is_counted and {within}",
            days[0]["day"],
            end,
        ), period

        # Where plays start: the five counts are the counted plays since the first play
        # with a context, and the plays with no context are the last group's.
        first_sync = count(
            "select cast(min(date_nz) as varchar) from marts.fct_plays "
            "where context_type is not null"
        )
        since = (
            f"from marts.fct_plays where is_counted and {within} "
            "and cast(date_nz as varchar) >= ?"
        )
        starts = dict((name, plays) for name, plays, _ in _starts(con, inputs))
        assert sum(starts.values()) == count(f"select count(*) {since}", first, end, first_sync)
        assert starts.get("Not recorded", 0) == count(
            f"select count(*) {since} and context_type is null", first, end, first_sync
        ), period

        # Skips: the plays that say, and those of them that were skipped.
        skips = _one(con, "skips", inputs)
        assert skips["recorded"] == count(
            f"select count(*) from marts.fct_plays where skipped is not null and {within}",
            first,
            end,
        ), period
        if skips["recorded"]:
            assert skips["skipped"] == count(
                f"select count(*) from marts.fct_plays where skipped and {within}", first, end
            ), period
    # The fake data has plays that were skipped, plays with and without a starting place,
    # and a playlist with no name, so each rule above was tried on something.
    whole = picked("all")
    assert _one(con, "skips", whole)["skipped"] > 0
    assert all(plays > 0 for _, plays, _ in _starts(con, whole))


def _minutes(minutes):
    """A length as the page shows it."""
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60}h {minutes % 60:02d}m"


def test_every_query_of_the_habits_page_is_one_this_file_runs():
    # A query added to the page with no test here would count unchecked. Each one is named
    # here, and each is run above by its name.
    queries = sorted(page_queries(HABITS))
    assert queries == [
        "build_warning",
        "busiest",
        "freshness",
        "listening_clock",
        "months",
        "period",
        "session_lengths",
        "session_totals",
        "skips",
        "start_state",
        "starts",
        "year",
        "year_days",
        "year_note",
    ]
    this_file = Path(__file__).read_text(encoding="utf-8")
    for name in queries:
        assert re.search(rf'_(?:q|one)\(\s*\w+,\s*"{name}"', this_file), name
    # Each compiles with the period picker alone: none reads a value the page has no
    # picker for.
    for name in queries:
        assert "${" not in compiled(page_queries(HABITS), name, picked("7d"))
    # Each reads the site's own rows, or another query of the page, and nothing else.
    for name, sql in page_queries(HABITS).items():
        tables, refused = _reads(re.sub(r"\$\{[^}]*\}", "a_value", sql))
        assert refused == [], name
        assert {table.schema for table in tables if table.name != "a_value"} <= {"backtrack"}, name
    reads = {
        table.name
        for sql in page_queries(HABITS).values()
        for table in _reads(re.sub(r"\$\{[^}]*\}", "a_value", sql))[0]
    }
    assert reads - {"a_value"} == {
        "build_results",
        "freshness",
        "days",
        "calendar",
        "plays",
        "sessions",
        "playlists",
    }
    # Only the year reads the calendar, and only where plays start reads the playlists.
    for name, sql in page_queries(HABITS).items():
        tables = _reads(re.sub(r"\$\{[^}]*\}", "a_value", sql))[0]
        assert (Table("", "backtrack", "calendar") in tables) == (name.startswith("year_")), name
        assert (Table("", "backtrack", "playlists") in tables) == (name == "starts"), name


# Real builds, with Evidence itself, on crafted warehouses. They need Node and the installed
# packages, so they run on the laptop and are skipped in CI's `test` job, which has neither.

# Nothing was played in the 30 days before 8 November 2026, no play says where it was
# started from, and none says whether it was skipped.
QUIET_LAST_DAY = "2026-11-08"
QUIET_PLAYS = [Play(f"2026-0{month}-01", "song-a") for month in range(1, 9)]


@needs_node
def test_the_strict_build_draws_the_habits_page_on_a_period_with_no_plays_at_all(tmp_path):
    result, build = strict_build(tmp_path, QUIET_PLAYS, QUIET_LAST_DAY)

    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    # No query of any page failed: the build printed no line that says one did.
    assert QUERY_FAILED not in result.stdout + result.stderr
    habits = built_text(build, "habits").replace("&#39;", "'").replace("&quot;", '"')
    # The page as it first loads, on the last 30 days: a sentence in every section. A chart
    # is drawn in the browser, so the built file holds a card only when it is empty.
    assert "Data as of 8 November 2026" in habits
    assert "Showing 10 Oct 2026 to 8 Nov 2026" in habits
    # Sessions, and how long they last: the sentence, and the chart's own.
    assert habits.count("No session started in this period.") == 2
    # When I listen. The clock is drawn all the same, with nothing played in any cell.
    assert "No plays in this period." in habits
    # Every day for a year: the year is drawn, and the sentence above it says which days.
    assert (
        "The 365 days from 9 Nov 2025 to 8 Nov 2026, the period's last day. Each column is a "
        "week, with Monday at the top. The days right of the gap are in the period, which "
        "starts on 10 Oct 2026. The data starts on 1 Jan 2026, so the days before it are blank."
    ) in habits
    assert "No days in this period." not in habits
    # Where plays start: no rows and so no zero, and why.
    assert "No plays to count in this period." in habits
    assert (
        "Only the sync records what a play was started from, and no play here says yet."
    ) in habits
    assert NOT_RECORDED in habits
    # Skips.
    assert "No play in this period says whether it was skipped." in habits
    assert "Only the export says whether a play was skipped. No play here says yet." in habits
    # No figure is drawn for a period with nothing in it.
    for title in ("Typical session", "Busiest hour", "Skipped plays", "Share skipped"):
        assert title not in habits, title

    # The nav lists the four pages in order. Evidence names the first after its place and
    # not after its title: the Overview is "Home" there.
    home = (build / "index.html").read_text(encoding="utf-8")
    links = re.findall(
        r'<a [^>]*href="(/|/charts|/habits|/data-health)"[^>]*>\s*([^<]*?)\s*</a>', home
    )
    assert list(dict.fromkeys(links)) == [
        ("/", "Home"),
        ("/charts", "Charts"),
        ("/habits", "Habits"),
        ("/data-health", "Data health"),
    ]


# A column that is not there, planted in each query of the page's own. `year` is read by
# the two queries that draw the year, so its mistake is theirs.
PLANTED = {
    "session_totals": ("median(sessions.minutes)", "median(sessions.minutess)"),
    "busiest": ("cast(plays.hour_nz as integer)", "cast(plays.hour_nzz as integer)"),
    "listening_clock": ("lpad(cast(hours.hour_nz as", "lpad(cast(hours.hour_nzz as"),
    "year_days": ("last_days.year_before_number + 1", "last_days.year_before_numberr + 1"),
    "year_note": ("first_days.held as first_is_held", "first_days.heldd as first_is_held"),
    "start_state": ("when labelled.first_day is null", "when labelled.first_dayy is null"),
    "starts": ("plays.date_nz >= first_sync.first_day", "plays.date_nz >= first_sync.first_dayy"),
    "session_lengths": ("found.minutes >= lengths.at_least", "found.minutes >= lengths.at_leastt"),
    "skips": ("count(plays.skipped) as recorded", "count(plays.skippedd) as recorded"),
}
# The month list's query has a build of its own. When it fails the month has no value, so
# no query that reads the period is run, and the build names this one alone: planted with
# the rest, it would hide them.
PLANTED_IN_THE_MONTH_LIST = {
    "months": ("    month_label\nfrom backtrack.days", "    month_labell\nfrom backtrack.days"),
}
# The two queries left are `freshness` and `period`. A `<Value>` reads each, and a failed
# query a Value reads stops Evidence's strict build by itself (tests/test_dashboard_pages.py).


@needs_node
@pytest.mark.parametrize(
    "planted", [PLANTED, PLANTED_IN_THE_MONTH_LIST], ids=["its own queries", "the month list"]
)
def test_a_bad_column_in_any_habits_query_is_named_by_the_build(tmp_path, planted):
    def plant(page):
        for good, bad in planted.values():
            assert page.count(good) == 1, good
            page = page.replace(good, bad)
        return page

    result, _ = strict_build(
        tmp_path, SKIP_PLAYS, LAST_DAY, change_page=plant, page=HABITS, first_day=FIRST_DAY
    )

    # Evidence prints the line `make dashboard-build` looks for, naming the query: every
    # query of the page is run by the build, whatever the period holds. The Makefile then
    # fails and removes the site (tests/test_dashboard_make.py).
    printed = (result.stdout + result.stderr).splitlines()
    named = {line.strip().split(" |")[0] for line in printed if QUERY_FAILED in line}
    assert named >= set(planted), (sorted(set(planted) - named), printed[-40:])
