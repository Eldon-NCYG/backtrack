"""What the dashboard's Habits page counts.

As in tests/test_dashboard_pages.py, each test makes a small warehouse of plays whose
answer is worked out by hand, runs the source queries on it, then runs the page's own
queries with the period picker's values filled in. Every test that involves a day runs
under three session time zones.

None of this needs Node. The real builds at the end do, and are skipped without it.
"""

import pytest
from dashboard_pages import (
    PAGES,
    ROOT,
    ZONES,
    Play,
    crafted_warehouse,
    load_sources,
    picked,
    run_page_query,
)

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
    ]
    con = _site(plays, "2026-03-10", zone)

    columns = [column for column, *_ in con.execute("describe backtrack.sessions").fetchall()]
    assert columns == ["session_id", "date_nz", "tracks_played", "minutes"]
    assert con.execute("select * from backtrack.sessions order by date_nz").fetchall() == [
        ("exactly-15", "2026-03-02", 2, 15),
        ("just-under-15", "2026-03-03", 2, 14),
        ("one-play", "2026-03-04", 1, 0),
        ("overnight", "2026-03-05", 1, 185),
    ]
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

    rows = con.execute(
        "select day, day_label, day_number, day_of_week, weekday, week_start_number, "
        "week_label, held from backtrack.calendar order by day_number"
    ).fetchall()
    days = [row[0] for row in rows]
    assert (days[0], days[-1]) == ("2025-03-01", "2026-03-10")
    # 365 days back to the same date a year before, and the 10 the warehouse holds, each
    # once and with no day left out: the day numbers go up by one.
    assert len(rows) == 365 + 10 == len(set(days))
    numbers = [int(row[2]) for row in rows]
    assert numbers == list(range(numbers[0], numbers[0] + len(rows)))
    assert [row[0] for row in rows if row[7]] == [f"2026-03-{day:02d}" for day in range(1, 11)]

    by_day = {row[0]: row for row in rows}
    # 1 March 2026 is a Sunday, the last day of the week that starts on Monday 23 February.
    assert by_day["2026-03-01"][1:] == (
        "1 Mar 2026",
        by_day["2026-03-02"][2] - 1,
        7,
        "Sun",
        by_day["2026-02-23"][2],
        "Week of 23 Feb 2026",
        True,
    )
    assert by_day["2026-03-02"][3:7] == (1, "Mon", by_day["2026-03-02"][2], "Week of 2 Mar 2026")
    assert by_day["2025-03-01"][7] is False
    # Every day's number is the days query's own, so a page can match the two.
    held = con.execute("select day, day_number from backtrack.days order by day").fetchall()
    assert held == [(row[0], row[2]) for row in rows if row[7]]
    # A weekday's short name goes with its number, Monday first.
    assert sorted({(row[3], row[4]) for row in rows}) == list(enumerate(WEEKDAYS, start=1))
    # A week is seven days from a Monday: each day's week starts 0 to 6 days before it.
    assert {row[2] - row[5] for row in rows} == set(range(7))
    assert all(row[2] - row[5] == row[3] - 1 for row in rows)


def test_the_calendar_goes_back_to_the_28th_when_the_first_day_is_a_29_february(zone):
    con = _site([Play("2028-02-29")], "2028-03-01", zone)

    first, last, days = con.execute(
        "select min(day), max(day), count(*) from backtrack.calendar"
    ).fetchall()[0]
    assert (first, last, days) == ("2027-02-28", "2028-03-01", 368)
