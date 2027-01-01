"""What the dashboard's pages count: the Overview and the Data health page.

Each test makes a small warehouse of plays whose answer is worked out by hand, runs the
source queries on it, then runs a page's own query with the pickers' values filled in, as
tests/dashboard_pages.py explains. Every test that involves a day or an hour runs under
three session time zones: a day reaches a page as text and an hour as a whole number, so
the zone must change nothing.

None of this needs Node. The eight real builds at the end do, and are skipped without it.
"""

import re
import shutil
from datetime import date, timedelta
from html.parser import HTMLParser
from urllib.parse import quote

import duckdb
import pytest
from dashboard_pages import (
    DASHBOARD,
    PAGES,
    QUERY_BLOCK,
    QUERY_FAILED,
    THOUSANDS_FIRST_DAY,
    THOUSANDS_LAST_DAY,
    WARNING,
    WARNING_BLOCK,
    ZONES,
    Play,
    _is_a_number,
    asked,
    bare_figures,
    built_text,
    compiled,
    crafted_warehouse,
    frame_problems,
    load_sources,
    needs_node,
    page_queries,
    picked,
    run_page_query,
    source_queries,
    source_sql,
    strict_build,
    thousands_of_plays,
    thousands_picked,
    write_results,
)
from test_dashboard import Table, _reads

OVERVIEW = "index.md"
DATA_HEALTH = "data-health.md"
CHARTS = "charts.md"
DETAILS = ["artist.md", "playlist.md", "song.md"]
HABITS = "habits.md"


@pytest.fixture(params=ZONES)
def zone(request):
    return request.param


def _site(plays, last_day, zone, **more):
    """The source step done on a crafted warehouse: `backtrack.<query>` is ready to read."""
    return load_sources(crafted_warehouse(plays, last_day, time_zone=zone, **more))


def _one(con, name, inputs=None, page=OVERVIEW):
    (row,) = run_page_query(con, page, name, inputs)
    return row


def _count(con, sql):
    ((count,),) = con.execute(sql).fetchall()
    return count


# The source queries.

PLAY_COLUMNS = [
    "date_nz",
    "hour_nz",
    "day_of_week",
    "track_id",
    "track_name",
    "album_id",
    "artist_id",
    "artist_name",
    "session_id",
    "playlist_id",
    "context_type",
    "is_counted",
    "skipped",
    "ms_played",
]


def test_the_play_grain_query_has_exactly_the_rows_of_fct_plays(zone):
    # One row per play, joined to the primary artist only. A track with three artists is
    # still one row per play, and a track with no artist keeps its plays.
    plays = [
        Play("2026-11-07", "trio", hour=23, ms_played=200_000, skipped=False),
        Play("2026-11-08", "trio", hour=0, counted=False, ms_played=2_000, skipped=True),
        Play("2026-11-08", "solo", hour=7, playlist="road-trip"),
        Play("2026-11-08", "nameless", hour=8, context="album"),
    ]
    con = _site(
        plays, "2026-11-08", zone, artists={"trio": ["first", "second", "third"], "nameless": []}
    )

    rows = con.execute("select * from backtrack.plays order by date_nz, hour_nz").fetchall()
    columns = [column[0] for column in con.description]

    assert columns == PLAY_COLUMNS
    assert len(rows) == _count(con, "select count(*) from marts.fct_plays") == 4
    assert rows == [
        # date_nz is text, hour_nz a whole number, and Saturday is day 6 of a Monday week.
        # The album is the track's own in dim_track (the Charts page ranks albums by it).
        ("2026-11-07", 23, 6, "trio", "Trio", "trio-album", "first", "First")
        + ("session-2026-11-07", None, None, True, False, 200_000),
        ("2026-11-08", 0, 7, "trio", "Trio", "trio-album", "first", "First")
        + ("session-2026-11-08", None, None, False, True, 2_000),
        ("2026-11-08", 7, 7, "solo", "Solo", "solo-album", "solo-artist", "Solo Artist")
        + ("session-2026-11-08", "road-trip", "playlist", True, None, None),
        ("2026-11-08", 8, 7, "nameless", "Nameless", "nameless-album", None, None)
        + ("session-2026-11-08", None, "album", True, None, None),
    ]


def test_the_play_grain_query_keeps_a_play_whose_track_or_day_has_no_row_of_its_own(zone):
    # dbt's tests hold every play to a track in dim_track and a day in dim_date. The query
    # still joins both from the left: a play that lost either would be a play all the same,
    # and the Data health page's count would differ if the query dropped it.
    plays = [
        Play("2026-11-06", "song-kept"),
        Play("2026-11-07", "song-with-no-row"),
        Play("2026-11-08", "song-kept"),
    ]
    con = crafted_warehouse(plays, "2026-11-08", time_zone=zone)
    con.execute("delete from marts.dim_track where track_id = 'song-with-no-row'")
    con.execute("delete from marts.dim_date where date_day = date '2026-11-08'")
    load_sources(con)

    rows = con.execute(
        "select date_nz, day_of_week, track_id, track_name from backtrack.plays order by date_nz"
    ).fetchall()

    assert len(rows) == _count(con, "select count(*) from marts.fct_plays") == 3
    assert rows == [
        ("2026-11-06", 5, "song-kept", "Song Kept"),
        ("2026-11-07", 6, "song-with-no-row", None),
        ("2026-11-08", None, "song-kept", "Song Kept"),
    ]


def test_no_source_query_hands_a_page_a_date_or_a_timestamp(zone, tmp_path):
    # A DATE reaches the browser as a timestamp at midnight UTC and can show as the day
    # before, and a timestamp loses its zone. So a day is handed over as text and an hour
    # as a whole number, in every source query.
    con = _site([Play("2026-11-08", playlist="road-trip")], "2026-11-08", zone)
    # The results query reads a file, so it is described on one the test wrote.
    results = write_results(tmp_path / "run_results.json")
    types = [
        (name, column, kind)
        for name, sql in source_queries().items()
        for column, kind, *_ in con.execute(
            f"describe select * from (\n{source_sql(name, sql, results)}\n)"
        ).fetchall()
    ]

    assert {table for table, _, _ in types} == set(source_queries())
    for table, column, kind in types:
        assert kind in ("VARCHAR", "INTEGER", "BIGINT", "BOOLEAN"), f"{table}.{column}: {kind}"
    # The play's own instant is not handed over at all: no page can work a day out of it.
    assert "played_at" not in {column for _, column, _ in types}
    # What the pages get, as Evidence saves it: text, true or false, and every number as a
    # double.
    saved = con.execute(
        "select distinct data_type from information_schema.columns "
        "where table_schema = 'backtrack' order by data_type"
    ).fetchall()
    assert saved == [("BOOLEAN",), ("DOUBLE",), ("VARCHAR",)]


def test_the_days_query_gives_each_day_as_text_with_its_month_and_number(zone):
    con = _site([], "2027-01-03", zone, first_day="2026-12-27")

    rows = con.execute(
        "select day, day_label, day_number, year_month, month_label, day_of_week "
        "from backtrack.days order by day"
    ).fetchall()

    assert rows[0] == ("2026-12-27", "27 Dec 2026", 20814, "2026-12", "December 2026", 7)
    assert rows[-1] == ("2027-01-03", "3 Jan 2027", 20821, "2027-01", "January 2027", 7)
    # Day numbers count days, so they run on across the year's end with no gap.
    assert [number for _, _, number, *_ in rows] == list(range(20814, 20822))


def test_the_days_query_gives_the_calendars_own_month_and_year_whatever_is_held(zone):
    # This warehouse starts on 27 December and ends on 3 January. Its months and years are
    # whole all the same: a page has to know that a month is not over.
    con = _site([], "2027-01-03", zone, first_day="2026-12-27")
    rows = con.execute(
        "select day, day_number - month_start_number, month_end_number - day_number, "
        "day_number - year_start_number, year_end_number - day_number, "
        "month_number - january_number from backtrack.days order by day"
    ).fetchall()
    assert rows[0] == ("2026-12-27", 26, 4, 360, 4, 11)
    assert rows[-1] == ("2027-01-03", 2, 28, 2, 362, 0)
    # Month numbers run on across the year's end.
    ((months,),) = con.execute(
        "select max(month_number) - min(month_number) from backtrack.days"
    ).fetchall()
    assert months == 1
    # February of a leap year ends on the 29th, and the year has 366 days.
    con = _site([], "2024-02-29", zone, first_day="2024-02-28")
    assert con.execute(
        "select month_end_number - month_start_number + 1, year_end_number - year_start_number + 1 "
        "from backtrack.days limit 1"
    ).fetchall() == [(29, 366)]


def test_the_days_query_counts_a_year_back_to_the_same_date(zone):
    # "Last 12 months" needs the same date a year before. 29 February has none, and takes
    # the 28th.
    con = _site([], "2024-03-01", zone, first_day="2024-02-28")

    rows = con.execute(
        "select day, day_number - year_before_number, day_number - two_years_before_number "
        "from backtrack.days order by day"
    ).fetchall()

    assert rows == [
        ("2024-02-28", 365, 730),
        ("2024-02-29", 366, 731),
        ("2024-03-01", 366, 731),
    ]


def test_the_other_source_queries_carry_the_first_plays_the_sessions_and_the_playlists(zone):
    plays = [
        Play("2026-11-06", "song-a", counted=False, session="skipped-only"),
        Play("2026-11-07", "song-a", hour=23, session="late", playlist="mine"),
        Play("2026-11-08", "song-a", hour=0, session="late", playlist="theirs"),
    ]
    con = _site(plays, "2026-11-08", zone, playlists={"mine": "Mine", "theirs": None})

    def rows(table):
        return con.execute(f"select * from backtrack.{table} order by all").fetchall()

    # The first play is the first counted one, and its day is the mart's own.
    assert rows("first_plays") == [("song-a", "2026-11-07")]
    # A session is on the day it started, with how many of its plays count and how many
    # whole minutes it ran: 23:00 to midnight is 60, and one play alone is 0. The Habits
    # page reads the minutes (tests/test_dashboard_habits.py).
    assert rows("sessions") == [
        ("late", "2026-11-07", 2, 60),
        ("skipped-only", "2026-11-06", 0, 0),
    ]
    # A playlist Spotify made has no name the sync could read. Each row ends with the
    # playlist's owner and cover, which the Charts page shows and neither playlist has here.
    assert rows("playlists") == [
        ("mine", "Mine", True, None, None),
        ("theirs", "Spotify-made playlist", False, None, None),
    ]


def test_every_source_query_gives_a_row_even_with_no_playlist_and_no_counted_play(zone):
    # Evidence saves a source query with no rows as a file the pages can't read, and the
    # build fails. A warehouse whose one play was skipped has no playlist and no first play.
    con = _site([Play("2026-11-08", counted=False, skipped=True)], "2026-11-08", zone)

    for name in source_queries():
        assert _count(con, f"select count(*) from backtrack.{name}") >= 1, name
    assert con.execute("select * from backtrack.playlists").fetchall() == [(None,) * 5]
    assert con.execute("select * from backtrack.first_plays").fetchall() == [(None, None)]

    # The stand-in rows are no playlist and no song: every figure is still zero.
    totals = _one(con, "totals", picked("all"))
    assert [totals[name] for name in ("plays", "songs", "artists", "new_songs", "sessions")] == [
        0,
        0,
        0,
        0,
        0,
    ]
    assert run_page_query(con, OVERVIEW, "new_favourites", picked("all")) == []
    assert run_page_query(con, OVERVIEW, "top_playlists", picked("all")) == []
    assert [row["result"] for row in run_page_query(con, DATA_HEALTH, "checks")] == ["✓ Same"] * 3


# The period, for each kind the filter has. The address, its bad forms and the months' rules
# are in tests/test_dashboard_filter.py.

# 8 November 2026 is a Sunday. The warehouse starts on 1 January 2025.
LAST_DAY = "2026-11-08"


def _period(zone, inputs, *, first_day="2025-01-01", last_day=LAST_DAY):
    con = _site([], last_day, zone, first_day=first_day)
    row = _one(con, "period", inputs)
    return (
        row["start_day"],
        row["end_day"],
        row["previous_start_day"],
        row["previous_end_day"],
        row["compared_with"],
    )


def test_last_7_and_last_30_days_end_on_the_last_day_the_warehouse_holds(zone):
    assert _period(zone, picked("7d")) == (
        "2026-11-02",
        "2026-11-08",
        "2026-10-26",
        "2026-11-01",
        "the 7 days before",
    )
    assert _period(zone, picked("30d")) == (
        "2026-10-10",
        "2026-11-08",
        "2026-09-10",
        "2026-10-09",
        "the 30 days before",
    )


def test_last_12_months_runs_from_the_day_after_the_same_date_a_year_before(zone):
    # The 12 months before start on 9 November 2024, before this warehouse does. A part of
    # a period is never compared with, so there is no period before at all.
    assert _period(zone, picked("12m")) == (
        "2025-11-09",
        "2026-11-08",
        None,
        None,
        None,
    )
    # A warehouse that starts on that day holds them all.
    assert _period(zone, picked("12m"), first_day="2024-11-09") == (
        "2025-11-09",
        "2026-11-08",
        "2024-11-09",
        "2025-11-08",
        "the 12 months before",
    )
    # From a leap day, a year back is 28 February, so the 12 months start on 1 March.
    assert _period(zone, picked("12m"), first_day="2020-01-01", last_day="2024-02-29") == (
        "2023-03-01",
        "2024-02-29",
        "2022-03-01",
        "2023-02-28",
        "the 12 months before",
    )


def test_a_calendar_month_is_exactly_its_days_and_is_compared_with_the_month_before(zone):
    assert _period(zone, picked("month", month="2026-10")) == (
        "2026-10-01",
        "2026-10-31",
        "2026-09-01",
        "2026-09-30",
        "September 2026",
    )
    # February of a leap year, compared across the year's end.
    assert _period(
        zone, picked("month", month="2024-01"), first_day="2023-01-01", last_day="2024-03-05"
    ) == ("2024-01-01", "2024-01-31", "2023-12-01", "2023-12-31", "December 2023")
    assert _period(
        zone, picked("month", month="2024-02"), first_day="2023-01-01", last_day="2024-03-05"
    )[:2] == ("2024-02-01", "2024-02-29")
    # The month still running holds the days so far, and is compared with as many days
    # (tests/test_dashboard_filter.py has every case of it).
    assert _period(zone, picked("month", month="2026-11")) == (
        "2026-11-01",
        "2026-11-08",
        "2026-10-01",
        "2026-10-08",
        "1 to 8 Oct 2026",
    )
    # The warehouse's first month has no month before it.
    assert _period(zone, picked("month", month="2025-01")) == (
        "2025-01-01",
        "2025-01-31",
        None,
        None,
        None,
    )


# The month of the last day held: what a period with no form, or with no day held, gives.
CURRENT_MONTH = ("2026-12-01", "2026-12-31")


def _custom(zone, custom_from, custom_to):
    """The first and last day a custom range picks, and of the days it is compared with."""
    return _period(zone, picked("custom", custom_from=custom_from, custom_to=custom_to))[:4]


def test_a_custom_range_is_two_typed_days_compared_with_the_same_number_just_before(zone):
    # The two ends are typed, as text, and compared with the warehouse's days as text.
    assert _period(zone, picked("custom", custom_from="2026-03-10", custom_to="2026-03-19")) == (
        "2026-03-10",
        "2026-03-19",
        "2026-02-28",
        "2026-03-09",
        "the 10 days before",
    )
    assert _period(zone, picked("custom", custom_from="2026-03-01", custom_to="2026-03-01")) == (
        "2026-03-01",
        "2026-03-01",
        "2026-02-28",
        "2026-02-28",
        "the day before",
    )
    # A month or a year typed in place of a day is all of it, at either end.
    assert _custom(zone, "2026-02", "2026-03") == (
        "2026-02-01",
        "2026-03-31",
        "2025-12-04",
        "2026-01-31",
    )
    assert _custom(zone, "2026", "2026")[:2] == ("2026-01-01", "2026-11-08")
    assert _custom(zone, "2025-12-30", "2026")[:2] == ("2025-12-30", "2026-11-08")
    # An empty box is the warehouse's first day, or its last. Both empty is every day.
    assert _custom(zone, "", "2025-01-03") == ("2025-01-01", "2025-01-03", None, None)
    assert _custom(zone, "2026-11-07", "")[:2] == ("2026-11-07", "2026-11-08")
    assert _custom(zone, "", "")[:2] == ("2025-01-01", "2026-11-08")


def test_a_custom_range_takes_a_whole_day_month_or_year_in_each_box_and_nothing_else(zone):
    # The warehouse here runs from 1 January 2025 to 31 December 2026.
    con = _site([], "2026-12-31", zone, first_day="2025-01-01")

    def typed(custom_from, custom_to):
        row = _one(con, "period", picked("custom", custom_from=custom_from, custom_to=custom_to))
        return row["start_day"], row["end_day"], row["range_label"]

    # The four forms the From box takes: empty, a year, a month and a day.
    for custom_from, start_day in (
        ("", "2025-01-01"),
        ("2026", "2026-01-01"),
        ("2026-12", "2026-12-01"),
        ("2026-12-05", "2026-12-05"),
    ):
        assert typed(custom_from, "")[:2] == (start_day, "2026-12-31"), custom_from
    # And the To box: a year or a month runs to its last day.
    for custom_to, end_day in (
        ("", "2026-12-31"),
        ("2025", "2025-12-31"),
        ("2026-02", "2026-02-28"),
        ("2026-12-05", "2026-12-05"),
    ):
        assert typed("", custom_to)[:2] == ("2025-01-01", end_day), custom_to

    # In the From box, text that is no whole form and sorts before some of the warehouse's
    # days would pick every day after it, if it were compared: a day half typed in an
    # earlier year, a month half typed, and digits with no dashes. Each is no range, and
    # gives the current month.
    sorts_before = ("2025-12-5", "2025-1", "20251205")
    assert {custom_from: typed(custom_from, "") for custom_from in sorts_before} == dict.fromkeys(
        sorts_before, (*CURRENT_MONTH, "1 to 31 Dec 2026")
    )

    # Anything else in either box is no range, whatever the other box holds. As text,
    # `2026-12-5` in the To box would sort after every day of December and pick them all.
    for not_whole in ("2026-12-5", "2026-1", "20261205", "2026-12-05x", "-"):
        for custom_from, custom_to in (
            (not_whole, ""),
            ("", not_whole),
            (not_whole, "2026-12-31"),
            ("2025-01-01", not_whole),
        ):
            assert typed(custom_from, custom_to)[:2] == CURRENT_MONTH, (custom_from, custom_to)
    # The line under the two boxes says so.
    boxes = (DASHBOARD / "components" / "PeriodFilter.svelte").read_text(encoding="utf-8")
    assert (
        "Type each end as a day, like 2026-12-25, and press Enter. A month (2026-12) or a year "
        "(2026) stands for all of it, and an empty box is the first or the last day."
    ) in " ".join(boxes.split())


def test_a_custom_range_refuses_a_month_or_a_day_that_no_calendar_has(zone):
    # The warehouse here runs from 1 January 2025 to 31 December 2026.
    con = _site([], "2026-12-31", zone, first_day="2025-01-01")

    def typed(custom_from, custom_to):
        row = _one(con, "period", picked("custom", custom_from=custom_from, custom_to=custom_to))
        return row["start_day"], row["end_day"]

    # Month 13 and month 0, day 0 and day 32. As text, `2026-13` in the To box would sort
    # after every day of 2026 and pick them all.
    for no_such in ("2026-13", "2026-00", "2026-12-00", "2026-12-32"):
        for custom_from, custom_to in (
            (no_such, ""),
            ("", no_such),
            (no_such, "2026-12-31"),
            ("2025-01-01", no_such),
        ):
            assert typed(custom_from, custom_to) == CURRENT_MONTH, (custom_from, custom_to)
    # The first and the last month and day there are do pick.
    assert typed("2026-01", "2026-12") == ("2026-01-01", "2026-12-31")
    assert typed("2026-10-01", "2026-10-31") == ("2026-10-01", "2026-10-31")
    assert typed("2026-09-10", "2026-09-29") == ("2026-09-10", "2026-09-29")

    # A day that is well formed but that its month does not have is not refused: it is
    # compared as text, like any day. 31 February sorts after every day of February, so a
    # range from it starts on 1 March and a range to it ends on 28 February.
    assert typed("2026-02-31", "") == ("2026-03-01", "2026-12-31")
    assert typed("", "2026-02-31") == ("2025-01-01", "2026-02-28")
    assert typed("2026-02-31", "2026-03-02") == ("2026-03-01", "2026-03-02")
    assert typed("2026-02-27", "2026-02-31") == ("2026-02-27", "2026-02-28")


def test_a_quote_in_either_end_of_a_custom_range_gives_the_current_month(zone):
    # components/period.js lets no quote through. `picked` hands the query one all the same,
    # doubled so that it stays a character of the text, and that text is no range.
    assert picked("custom", custom_from="2026'")["stamp"] == "period=custom&from=2026''&to="
    con = _site([Play("2026-10-08")], LAST_DAY, zone, first_day="2025-01-01")

    for custom_from, custom_to in (
        ("2026'", ""),
        ("", "2026'"),
        ("'", "'"),
        ("2026-10-01' or '1' = '1", ""),
    ):
        inputs = picked("custom", custom_from=custom_from, custom_to=custom_to)
        period = _one(con, "period", inputs)
        assert (period["start_day"], period["end_day"], period["range_label"]) == (
            "2026-11-01",
            "2026-11-08",
            "1 to 8 Nov 2026",
        ), (custom_from, custom_to)
        assert _one(con, "totals", inputs)["plays"] == 0
    # The same range with no quote holds the play.
    assert _one(con, "totals", picked("custom", custom_from="2026", custom_to=""))["plays"] == 1


def test_a_custom_range_that_holds_no_day_gives_the_current_month(zone):
    # Ends the wrong way round, text that is no day, and days the warehouse doesn't hold.
    for custom_from, custom_to in (
        ("2026-03-19", "2026-03-10"),
        ("next week", ""),
        ("", "soon"),
        ("2027", ""),
        ("", "2024"),
        ("2026-02-30", "2026-02-31"),
    ):
        assert _custom(zone, custom_from, custom_to) == _custom(zone, "x", "x"), custom_from
    con = _site([Play("2026-03-12")], LAST_DAY, zone, first_day="2025-01-01")
    nothing = picked("custom", custom_from="2026-03-19", custom_to="2026-03-10")
    period = _one(con, "period", nothing)
    assert (period["kind"], period["days"], period["range_label"]) == (
        "months",
        8,
        "1 to 8 Nov 2026",
    )
    assert _one(con, "totals", nothing)["plays"] == 0
    # The same range typed the right way round holds the play.
    found = picked("custom", custom_from="2026-03-10", custom_to="2026-03-19")
    assert _one(con, "period", found)["range_label"] == "10 to 19 Mar 2026"
    assert _one(con, "totals", found)["plays"] == 1


def test_all_time_is_every_day_the_warehouse_holds_and_has_no_period_before(zone):
    con = _site([], LAST_DAY, zone, first_day="2025-01-01")
    row = _one(con, "period", picked("all"))

    assert (row["start_day"], row["end_day"]) == ("2025-01-01", "2026-11-08")
    assert (row["previous_start_day"], row["previous_end_day"]) == (None, None)
    assert row["has_comparison"] is False
    assert row["range_label"] == "1 Jan 2025 to 8 Nov 2026"
    assert row["days"] == _count(con, "select count(*) from marts.dim_date") == 677
    # Any other period that has days before it is compared.
    assert _one(con, "period", picked("7d"))["has_comparison"] is True
    assert _one(con, "period", picked("7d"))["range_label"] == "2 to 8 Nov 2026"
    assert _one(con, "period", picked("7d"))["days"] == 7


def test_a_period_longer_than_the_warehouse_is_cut_to_it_and_compared_with_nothing(zone):
    # Four days of history: the last 7 and the last 30 days are those four, and there is
    # nothing before them to compare with.
    for period in ("7d", "30d", "12m"):
        start, end, previous_start, previous_end, _ = _period(
            zone, picked(period), first_day="2026-11-05"
        )
        assert (start, end, previous_start, previous_end) == (
            "2026-11-05",
            "2026-11-08",
            None,
            None,
        )
    con = _site([], LAST_DAY, zone, first_day="2026-11-05")
    assert _one(con, "period", picked("7d"))["has_comparison"] is False


# A period is compared only with a whole period before it. A warehouse that holds a part
# of the days before would compare seven days with three and call it a rise.


def _compared(plays, zone, inputs, first_day):
    """What the period query says of the period before, and the plays total's words."""
    con = _site(plays, LAST_DAY, zone, first_day=first_day)
    period = _one(con, "period", inputs)
    totals = _one(con, "totals", inputs)
    return (
        period["has_comparison"],
        period["previous_start_day"],
        period["previous_end_day"],
        period["compared_with"],
        totals["plays"],
        totals["plays_change"],
    )


NOT_COMPARED = (False, None, None, None)
NO_WHOLE_PERIOD = "No whole period before this one"


def test_the_last_7_days_are_compared_only_when_all_7_days_before_are_held(zone):
    # A play a day from 30 October to 8 November 2026. The last 7 days, 2 to 8 November,
    # have 7 plays. The 7 days before them are 26 October to 1 November, with 3 plays.
    plays = [Play(f"2026-10-{day}") for day in (30, 31)]
    plays += [Play(f"2026-11-0{day}") for day in range(1, 9)]

    # Ten days of history: three of the seven days before. Not "▲ 133%".
    assert _compared(plays, zone, picked("7d"), "2026-10-30") == (*NOT_COMPARED, 7, NO_WHOLE_PERIOD)
    # One day short of all seven.
    assert _compared(plays, zone, picked("7d"), "2026-10-27") == (*NOT_COMPARED, 7, NO_WHOLE_PERIOD)
    # All seven: 7 plays against 3 is 4 more, 133%.
    assert _compared(plays, zone, picked("7d"), "2026-10-26") == (
        True,
        "2026-10-26",
        "2026-11-01",
        "the 7 days before",
        7,
        "▲ 133% vs the 7 days before",
    )


def test_the_last_30_days_are_compared_only_when_all_30_days_before_are_held(zone):
    # The last 30 days are 10 October to 8 November, with 2 plays. The 30 days before are
    # 10 September to 9 October, with 1.
    plays = [Play("2026-10-09"), Play("2026-10-10"), Play("2026-11-08")]

    # 59 days of history: the 30 days before lack their first day.
    assert _compared(plays, zone, picked("30d"), "2026-09-11") == (
        *NOT_COMPARED,
        2,
        NO_WHOLE_PERIOD,
    )
    # 60 days.
    assert _compared(plays, zone, picked("30d"), "2026-09-10") == (
        True,
        "2026-09-10",
        "2026-10-09",
        "the 30 days before",
        2,
        "▲ 100% vs the 30 days before",
    )


def test_a_custom_range_is_compared_only_when_the_days_before_it_are_all_held(zone):
    # 27 to 31 October has 2 plays. The 5 days before are 22 to 26 October, with 3.
    plays = [Play("2026-10-25"), Play("2026-10-26"), Play("2026-10-26")]
    plays += [Play("2026-10-27"), Play("2026-10-31")]
    custom = picked("custom", custom_from="2026-10-27", custom_to="2026-10-31")

    # The warehouse starts on the 25th: the days before straddle its first day.
    assert _compared(plays, zone, custom, "2026-10-25") == (*NOT_COMPARED, 2, NO_WHOLE_PERIOD)
    assert _compared(plays, zone, custom, "2026-10-23") == (*NOT_COMPARED, 2, NO_WHOLE_PERIOD)
    # It starts on the 22nd: 2 plays against 3 is a third fewer.
    assert _compared(plays, zone, custom, "2026-10-22") == (
        True,
        "2026-10-22",
        "2026-10-26",
        "the 5 days before",
        2,
        "▼ 33% vs the 5 days before",
    )


def test_a_month_is_compared_only_with_a_whole_calendar_month_before(zone):
    # September has 4 plays, October 2 and November, so far, 3.
    plays = [Play("2026-09-20")] * 4 + [Play("2026-10-05")] * 2 + [Play("2026-11-03")] * 3
    october = picked("month", month="2026-10")
    november = picked("month", month="2026-11")

    # The warehouse starts on 15 September: September is not whole, so October is compared
    # with nothing. November so far is 8 days, and 1 to 8 October are all held: 3 against 2.
    assert _compared(plays, zone, october, "2026-09-15") == (*NOT_COMPARED, 2, NO_WHOLE_PERIOD)
    assert _compared(plays, zone, november, "2026-09-15") == (
        True,
        "2026-10-01",
        "2026-10-08",
        "1 to 8 Oct 2026",
        3,
        "▲ 50% vs 1 to 8 Oct 2026",
    )
    # A warehouse that lacks only 1 September still has no whole September.
    assert _compared(plays, zone, october, "2026-09-02") == (*NOT_COMPARED, 2, NO_WHOLE_PERIOD)
    # From 1 September it does: 2 plays against 4.
    assert _compared(plays, zone, october, "2026-09-01") == (
        True,
        "2026-09-01",
        "2026-09-30",
        "September 2026",
        2,
        "▼ 50% vs September 2026",
    )
    # The warehouse's first month, cut or whole, has no month before it.
    september = picked("month", month="2026-09")
    assert _compared(plays, zone, september, "2026-09-15") == (*NOT_COMPARED, 4, NO_WHOLE_PERIOD)
    assert _compared(plays, zone, september, "2026-09-01") == (*NOT_COMPARED, 4, NO_WHOLE_PERIOD)


def test_the_filter_is_handed_every_month_the_warehouse_holds_with_its_days(zone):
    con = _site([], "2027-01-03", zone, first_day="2026-11-29")

    assert run_page_query(con, OVERVIEW, "months") == [
        {"year_month": "2027-01", "first_day": "2027-01-01", "last_day": "2027-01-03"},
        {"year_month": "2026-12", "first_day": "2026-12-01", "last_day": "2026-12-31"},
        {"year_month": "2026-11", "first_day": "2026-11-29", "last_day": "2026-11-30"},
    ]


# The five totals.

# The last 7 days are 2 to 8 November, and the 7 days before are 26 October to 1 November.
TOTALS_PLAYS = [
    # Before both periods.
    *[Play("2026-10-25", "song-f")] * 5,
    # The 7 days before: its first day and its last.
    Play("2026-10-26", "song-e"),
    Play("2026-11-01", "song-a"),
    Play("2026-11-01", "song-e"),
    # A session that starts at 11 pm on the last day before the period and runs past
    # midnight into it: it belongs to the day it started.
    Play("2026-11-01", "song-a", hour=23, session="late"),
    Play("2026-11-02", "song-a", hour=0, session="late"),
    # The period: its first day and its last, which is the warehouse's last.
    Play("2026-11-02", "song-a"),
    Play("2026-11-08", "song-a"),
    Play("2026-11-08", "song-a"),
    Play("2026-11-08", "song-b"),
    # A skip and a short play, in a session of their own: a song, an artist and a session
    # that never count.
    Play("2026-11-05", "song-c", counted=False, skipped=True, ms_played=900),
    Play("2026-11-05", "song-b", counted=False, skipped=False, ms_played=12_000),
]
# song-a has two artists and song-b one, the same primary artist.
TOTALS_ARTISTS = {"song-a": ["x", "y"], "song-b": ["x"]}


def _totals(zone, inputs, *, first_day=None):
    """The five totals. The warehouse starts on the first play's day, 25 October, or earlier."""
    con = _site(TOTALS_PLAYS, LAST_DAY, zone, artists=TOTALS_ARTISTS, first_day=first_day)
    return _one(con, "totals", inputs)


def test_the_five_totals_count_counted_plays_and_compare_with_the_period_before(zone):
    totals = _totals(zone, picked("7d"))

    assert totals == {
        # Five counted plays, two of them on the warehouse's last day, against four.
        "plays": 5,
        "plays_change": "▲ 25% vs the 7 days before",
        # song-a and song-b. song-c was only skipped. Before: song-a and song-e.
        "songs": 2,
        "songs_change": "Same as the 7 days before",
        # Both songs have the same primary artist. Before: x and song-e's artist.
        "artists": 1,
        "artists_change": "▼ 50% vs the 7 days before",
        # song-b's first counted play is in the period. song-a's and song-e's were before.
        "new_songs": 1,
        "new_songs_change": "▼ 50% vs the 7 days before",
        # 2 and 8 November. The late session started before, and the skipped one never
        # counts. Before: 26 October, 1 November and the late one.
        "sessions": 2,
        "sessions_change": "▼ 33% vs the 7 days before",
    }


def test_all_time_totals_are_every_counted_play(zone):
    totals = _totals(zone, picked("all"))

    assert {name: value for name, value in totals.items() if not name.endswith("_change")} == {
        "plays": 14,
        "songs": 4,
        "artists": 3,
        "new_songs": 4,
        "sessions": 6,
    }
    con = _site(TOTALS_PLAYS, LAST_DAY, zone, artists=TOTALS_ARTISTS)
    assert totals["plays"] == _count(con, "select count(*) from marts.fct_plays where is_counted")


def test_different_songs_and_artists_are_counted_by_id_and_not_by_name(zone):
    # Two songs share a name, as a song and its live version do, and so do two artists.
    plays = [Play("2026-11-07", "song-1"), Play("2026-11-08", "song-2")]
    con = _site(
        plays,
        LAST_DAY,
        zone,
        track_names={"song-1": "Same Name", "song-2": "Same Name"},
        artists={"song-1": ["artist-1"], "song-2": ["artist-2"]},
        artist_names={"artist-1": "Same Artist", "artist-2": "Same Artist"},
    )
    assert con.execute(
        "select distinct track_name, artist_name from backtrack.plays"
    ).fetchall() == [("Same Name", "Same Artist")]

    for period in ("7d", "all"):
        totals = _one(con, "totals", picked(period))
        assert (totals["songs"], totals["artists"]) == (2, 2), period
    # The Data health page's own count of songs is by ID too.
    assert _checks(con)[1] == ("Different songs", 2, 2, "✓ Same")


def test_a_percentage_is_rounded_to_the_nearest_whole_number(zone):
    # 9 plays on 5 November, then 3, 5 and 3.
    plays = (
        [Play("2026-11-05")] * 9
        + [Play("2026-11-06")] * 3
        + [Play("2026-11-07")] * 5
        + [Play("2026-11-08")] * 3
    )
    con = _site(plays, LAST_DAY, zone)

    def plays_change(day):
        return _one(con, "totals", picked("custom", custom_from=day, custom_to=day))["plays_change"]

    # 3 against 9 is 6 fewer, 66.67%: 67 and not 66.
    assert plays_change("2026-11-06") == "▼ 67% vs the day before"
    # 5 against 3 is 2 more, 66.67% again.
    assert plays_change("2026-11-07") == "▲ 67% vs the day before"
    # 3 against 5 is 2 fewer, 40%.
    assert plays_change("2026-11-08") == "▼ 40% vs the day before"


def test_a_session_counts_once_in_the_period_it_started_in(zone):
    # The late session has a play on each side of midnight, 1 and 2 November. Whichever
    # way the days are cut, each session is in exactly one period.
    def sessions(custom_from, custom_to):
        inputs = picked("custom", custom_from=custom_from, custom_to=custom_to)
        return _totals(zone, inputs)["sessions"]

    assert sessions("2026-11-01", "2026-11-01") == 2
    assert sessions("2026-11-02", "2026-11-02") == 1
    assert sessions("2026-11-01", "2026-11-02") == 3
    # The session of a skip and a short play alone is in no period.
    assert sessions("2026-11-05", "2026-11-05") == 0
    assert sessions("2026-10-25", "2026-11-08") == _totals(zone, picked("all"))["sessions"] == 6


def test_a_period_with_no_plays_gives_zeros_and_says_so(zone):
    # Nothing was played from 27 to 31 October. The warehouse here starts on the 20th, so
    # it holds all five days before them.
    quiet = picked("custom", custom_from="2026-10-27", custom_to="2026-10-31")
    totals = _totals(zone, quiet, first_day="2026-10-20")

    assert [totals[name] for name in ("plays", "songs", "artists", "new_songs", "sessions")] == [
        0,
        0,
        0,
        0,
        0,
    ]
    # The five days before, 22 to 26 October, had six plays of two songs.
    assert totals["plays_change"] == "▼ 100% vs the 5 days before"
    assert totals["songs_change"] == "▼ 100% vs the 5 days before"
    # A warehouse that starts on the 25th holds two of those five days: no comparison.
    assert _totals(zone, quiet)["plays_change"] == "No whole period before this one"


def test_a_total_that_was_zero_before_is_not_given_a_percentage(zone):
    # 3 to 4 November had nothing, and 5 November only a skip.
    quiet = _totals(zone, picked("custom", custom_from="2026-11-05", custom_to="2026-11-05"))
    assert (quiet["plays"], quiet["plays_change"]) == (0, "Same as the day before")
    # 8 November is compared with the 7th, which had no plays.
    busy = _totals(zone, picked("custom", custom_from="2026-11-08", custom_to="2026-11-08"))
    assert (busy["plays"], busy["plays_change"]) == (3, "Up from none in the day before")
    # The warehouse's first day has nothing before it.
    first = _totals(zone, picked("custom", custom_from="2026-10-25", custom_to="2026-10-25"))
    assert (first["plays"], first["plays_change"]) == (5, "No whole period before this one")


def test_a_change_that_rounds_to_0_percent_is_about_the_same_and_has_no_arrow(zone):
    # 202 plays on 4 November, then 201, 202, 204 and 204.
    plays = [
        Play(f"2026-11-0{day}")
        for day, count in ((4, 202), (5, 201), (6, 202), (7, 204), (8, 204))
        for _ in range(count)
    ]
    con = _site(plays, LAST_DAY, zone)

    def change(day):
        return _one(con, "totals", picked("custom", custom_from=day, custom_to=day))["plays_change"]

    # One play fewer than 202 is 0.495% down, and one more than 201 is 0.498% up. Neither
    # is "▼ 0%" or "▲ 0%": the two amounts differ, by less than the page shows.
    assert change("2026-11-05") == "About the same as the day before"
    assert change("2026-11-06") == "About the same as the day before"
    # Two more than 202 is 0.99%, which rounds to 1.
    assert change("2026-11-07") == "▲ 1% vs the day before"
    # "Same as" is kept for amounts that are the same.
    assert change("2026-11-08") == "Same as the day before"


# New favourites.

# The warehouse ends on 30 November 2026. A song's 14 days are its first day and the 13
# after it.
FAVOURITES_LAST_DAY = "2026-11-30"
FAVOURITES_PLAYS = [
    # Found long before, and played 20 times in its first two weeks.
    *[Play("2026-09-01", "song-old")] * 20,
    *[Play("2026-09-10", "song-nine")] * 9,
    # Exactly 3, all on one day: it's plays that count, not different days.
    *[Play("2026-09-15", "song-three")] * 3,
    # Exactly 3: on its first day, its fifth and its fourteenth. The four on its fifteenth
    # day are outside its two weeks.
    Play("2026-10-01", "song-hit"),
    Play("2026-10-05", "song-hit"),
    Play("2026-10-14", "song-hit"),
    *[Play("2026-10-15", "song-hit")] * 4,
    # Two in its two weeks, then five more from its fifteenth day: never a favourite.
    *[Play("2026-10-02", "song-two")] * 2,
    *[Play("2026-10-16", "song-two")] * 5,
    # Two counted plays and three skips.
    *[Play("2026-10-03", "song-skipped")] * 2,
    *[Play("2026-10-04", "song-skipped", counted=False, skipped=True)] * 3,
    # Found on October's last day, with its other two plays in November.
    Play("2026-10-31", "song-edge"),
    *[Play("2026-11-01", "song-edge")] * 2,
    # Found 10 days before the warehouse's last day, and already at 3.
    *[Play("2026-11-20", "song-new")] * 2,
    Play("2026-11-30", "song-new"),
    # Found 5 days before the last day, and at 2 so far.
    *[Play("2026-11-25", "song-young")] * 2,
]


def _favourites(zone, inputs):
    con = _site(FAVOURITES_PLAYS, FAVOURITES_LAST_DAY, zone)
    return run_page_query(con, OVERVIEW, "new_favourites", inputs)


def test_a_new_favourite_needs_3_plays_in_the_14_days_from_its_first_play(zone):
    october = _favourites(zone, picked("month", month="2026-10"))

    # song-two and song-skipped stopped at 2. song-edge was found on the period's last
    # day and its plays after the period count. Both have 3, and the earlier find is first.
    assert [(song["rank"], song["track_id"], song["plays"]) for song in october] == [
        (1, "song-hit", 3),
        (2, "song-edge", 3),
    ]
    assert october[0] == {
        "rank": 1,
        "track_id": "song-hit",
        "song": "Song Hit",
        "artist": "Song Hit Artist",
        "song_link": "/song/?id=song-hit",
        "artist_link": "/artist/?id=song-hit-artist",
        "plays": 3,
        "plays_label": "plays in its first two weeks",
        "first_day_label": "1 Oct 2026",
        "still_counting": False,
        "first_number": october[0]["first_number"],
        "cover_kind": "album",
        "cover_id": "song-hit-album",
        "cover_image": "https://covers.example/song-hit-album.jpg",
    }


def test_a_song_still_inside_its_14_days_needs_3_plays_too(zone):
    last_30_days = _favourites(zone, picked("30d"))

    # song-new and song-young were both found less than 14 days before the last day.
    # song-new has 3 and is marked. song-young has 2 and shows nowhere.
    assert [song["track_id"] for song in last_30_days] == ["song-new"]
    (song,) = last_30_days
    assert song["still_counting"] is True
    assert (song["plays"], song["plays_label"]) == (3, "plays in its first 11 days")
    assert song["first_day_label"] == "20 Nov 2026"


def test_a_song_found_exactly_14_days_before_the_last_day_is_no_longer_counting(zone):
    plays = [Play("2026-11-16", "fourteen")] * 3 + [Play("2026-11-17", "thirteen")] * 3
    con = _site(plays, FAVOURITES_LAST_DAY, zone)

    songs = run_page_query(con, OVERVIEW, "new_favourites", picked("all"))

    assert [(song["track_id"], song["still_counting"]) for song in songs] == [
        ("fourteen", False),
        ("thirteen", True),
    ]
    # Found 13 days ago, all 14 days are in the warehouse, the last of them still running:
    # the card must not say both "first two weeks" and "Still counting".
    assert songs[1]["plays_label"] == "plays in its first 14 days"
    assert songs[0]["plays_label"] == "plays in its first two weeks"
    # A song found on the last day itself has had one day.
    con = _site([Play(FAVOURITES_LAST_DAY, "today")] * 3, FAVOURITES_LAST_DAY, zone)
    (today,) = run_page_query(con, OVERVIEW, "new_favourites", picked("7d"))
    assert (today["still_counting"], today["plays_label"]) == (True, "plays in its first day")


@pytest.mark.parametrize(
    ("first_day", "label", "still_counting"),
    [
        # Found 12 days before the last day, 30 November: the last day is its 13th.
        ("2026-11-18", "plays in its first 13 days", True),
        # 13 days before: the last day is its 14th, and that day may not be over.
        ("2026-11-17", "plays in its first 14 days", True),
        # 14 days before: its 14 days ended the day before the last day.
        ("2026-11-16", "plays in its first two weeks", False),
    ],
)
def test_a_card_says_two_weeks_only_when_the_song_is_no_longer_counting(
    zone, first_day, label, still_counting
):
    con = _site([Play(first_day, "found")] * 3, FAVOURITES_LAST_DAY, zone)

    (song,) = run_page_query(con, OVERVIEW, "new_favourites", picked("all"))

    assert (song["plays_label"], song["still_counting"]) == (label, still_counting)


def test_only_the_top_five_new_favourites_show_in_order(zone):
    all_time = _favourites(zone, picked("all"))

    # Most plays first. Four songs have 3: the earlier find comes first, and song-new, the
    # latest, is the sixth and is left out.
    assert [(song["rank"], song["track_id"], song["plays"]) for song in all_time] == [
        (1, "song-old", 20),
        (2, "song-nine", 9),
        (3, "song-three", 3),
        (4, "song-hit", 3),
        (5, "song-edge", 3),
    ]


def test_a_period_with_no_new_favourite_gives_no_rows(zone):
    assert (
        _favourites(zone, picked("custom", custom_from="2026-10-02", custom_to="2026-10-30")) == []
    )
    assert _favourites(zone, picked("7d")) == []


def test_each_card_has_a_bar_for_each_of_its_14_days(zone):
    con = _site(FAVOURITES_PLAYS, FAVOURITES_LAST_DAY, zone)

    october = run_page_query(con, OVERVIEW, "new_favourite_days", picked("month", month="2026-10"))

    def bars(track):
        return [(day["day_of_14"], day["plays"]) for day in october if day["track_id"] == track]

    assert bars("song-hit") == list(enumerate([1, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 1], start=1))
    assert bars("song-edge") == list(enumerate([1, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0], start=1))
    assert len(october) == 28
    # One scale for every card: the busiest day of any of them is 100.
    heights = {(day["track_id"], day["day_of_14"]): day["height"] for day in october}
    assert heights[("song-edge", 2)] == 100
    assert heights[("song-hit", 1)] == 50
    assert heights[("song-hit", 2)] == 0
    # What a bar says when pointed at: one play is "1 play", and never "1 plays".
    titles = {(day["track_id"], day["day_of_14"]): day["title"] for day in october}
    assert titles[("song-edge", 1)] == "Day 1: 1 play"
    assert titles[("song-edge", 2)] == "Day 2: 2 plays"
    assert titles[("song-edge", 3)] == "Day 3: 0 plays"
    assert titles[("song-hit", 14)] == "Day 14: 1 play"

    # A song still counting has no figure for a day that has not happened yet.
    recent = run_page_query(con, OVERVIEW, "new_favourite_days", picked("30d"))
    assert [(day["day_of_14"], day["plays"]) for day in recent] == [
        (1, 2),
        *[(day, 0) for day in range(2, 11)],
        (11, 1),
        (12, None),
        (13, None),
        (14, None),
    ]
    assert [day["title"] for day in recent[10:]] == [
        "Day 11: 1 play",
        "Day 12: still to come",
        "Day 13: still to come",
        "Day 14: still to come",
    ]


def test_a_skipped_play_is_in_no_bar_of_a_new_favourites_card(zone):
    # Eight plays on 1 October make the song a favourite. Two skips on the 3rd, and a play
    # and a skip on the 4th, are inside its 14 days.
    plays = [
        *[Play("2026-10-01", "found")] * 8,
        *[Play("2026-10-03", "found", counted=False, skipped=True)] * 2,
        Play("2026-10-04", "found"),
        Play("2026-10-04", "found", counted=False, skipped=True),
    ]
    con = _site(plays, FAVOURITES_LAST_DAY, zone)

    (song,) = run_page_query(con, OVERVIEW, "new_favourites", picked("all"))
    bars = run_page_query(con, OVERVIEW, "new_favourite_days", picked("all"))

    assert song["plays"] == 9
    assert [(day["day_of_14"], day["plays"]) for day in bars] == [
        (1, 8),
        (2, 0),
        (3, 0),
        (4, 1),
        *[(day, 0) for day in range(5, 15)],
    ]
    assert [day["title"] for day in bars[2:4]] == ["Day 3: 0 plays", "Day 4: 1 play"]
    # The bars of a card add up to the plays on it.
    assert sum(day["plays"] for day in bars) == song["plays"]


# The top songs, artists and playlists.

TOP_PLAYS = [
    *[Play("2026-11-03", "song-b", playlist="made-by-spotify")] * 3,
    *[Play("2026-11-04", "song-a", playlist="road-trip")] * 2,
    Play("2026-11-04", "song-a"),
    *[Play("2026-11-05", "song-c", context="album")] * 3,
    Play("2026-11-05", "song-d", playlist="road-trip"),
    # Skips: of a song with counted plays, and of a song with none.
    *[Play("2026-11-06", "song-d", counted=False, skipped=True, playlist="road-trip")] * 9,
    *[Play("2026-11-06", "song-e", counted=False, skipped=True)] * 9,
    # Outside the last 7 days.
    *[Play("2026-10-20", "song-old")] * 30,
]
TOP_ARTISTS = {
    "song-a": ["x", "guest"],
    "song-b": ["y"],
    "song-c": ["x"],
    # A track only the export has, with no lookup answer: no artist.
    "song-d": [],
}
TOP_PLAYLISTS = {"road-trip": "Road trip", "made-by-spotify": None}


def _top(zone, name, inputs):
    con = _site(
        TOP_PLAYS,
        LAST_DAY,
        zone,
        artists=TOP_ARTISTS,
        playlists=TOP_PLAYLISTS,
        playlist_owners={"road-trip": "Someone"},
        track_names={"song-d": None},
    )
    return run_page_query(con, OVERVIEW, name, inputs)


def _unlinked(rows):
    """A list's rows without their IDs, their links and their covers.

    Each link is made from the row's ID. The covers have a test of their own below.
    """
    for row in rows:
        assert [column for column in row if column.endswith("_link")], row
        assert [column for column in row if column.startswith("cover_")] == COVER_COLUMNS, row
    return [
        {
            column: value
            for column, value in row.items()
            if not column.endswith(("_link", "_id")) and not column.startswith("cover_")
        }
        for row in rows
    ]


# What the Overview's component draws a cover from, in each query that has covers.
COVER_COLUMNS = ["cover_kind", "cover_id", "cover_image"]


def test_each_song_artist_and_playlist_on_the_overview_has_its_own_cover(zone):
    plays = [
        *[Play("2026-11-01", "song-a", playlist="mine")] * 9,
        *[Play("2026-11-02", "song-b", playlist="made")] * 8,
        Play("2026-11-03", "song-c"),
    ]
    con = _site(
        plays,
        LAST_DAY,
        zone,
        artists={"song-c": []},
        albums={"song-b": "bare", "song-c": None},
        covers={"bare": None, "mine": "https://covers.example/mine.jpg"},
        playlists={"made": None},
        playlist_owners={"mine": "Me"},
    )

    def covers(name, *also):
        return [
            tuple(row[column] for column in (*also, *COVER_COLUMNS))
            for row in run_page_query(con, OVERVIEW, name, picked("all"))
        ]

    a_cover = ("album", "song-a-album", "https://covers.example/song-a-album.jpg")
    songs = [
        ("song-a", *a_cover),
        # An album with no image is still what the cover opens, and a song with no album
        # opens nothing.
        ("song-b", "album", "bare", None),
        ("song-c", "album", None, None),
    ]
    assert covers("top_songs", "track_id") == songs
    # A song has the same cover on its card.
    assert covers("new_favourites", "track_id") == songs[:2]
    # No album of song-b's artist has an image, so there is none to show.
    assert covers("top_artists", "artist_id") == [
        ("song-a-artist", *a_cover),
        ("song-b-artist", "album", None, None),
    ]
    # A playlist Spotify made has no owner and no image the sync could read.
    assert covers("top_playlists", "playlist_id", "owner") == [
        ("mine", "Me", "playlist", "mine", "https://covers.example/mine.jpg"),
        ("made", "", "playlist", "made", None),
    ]


def test_no_cover_is_joined_before_the_plays_are_counted_and_ranked():
    # Each query that has covers counts and ranks in its own steps, and joins the covers in
    # its last select, to the rows it will show. So no cover can add, drop or move a row.
    with_covers = {
        name: sql for name, sql in page_queries(OVERVIEW).items() if "backtrack.covers" in sql
    }
    assert sorted(with_covers) == [
        "last_year",
        "new_favourites",
        "top_artists",
        "top_playlists",
        "top_songs",
    ]
    for name, sql in with_covers.items():
        steps, last = sql.rsplit("\n)\n\nselect\n", 1)
        assert "covers" not in "\n".join(
            line for line in steps.splitlines() if not line.startswith("--")
        ), name
        assert "row_number() over (" in steps and "count(*)" in steps, name
        assert "\nfrom ranked\nleft join " in last, name
        assert "count(" not in last and "over (" not in last and "distinct" not in last, name
        # A list has one kind of thing, and last year's three rows are of three.
        kind = "ranked.kind\n" if name == "last_year" else "'"
        joined = f"left join backtrack.covers as covers\n    on covers.kind = {kind}"
        assert last.count(joined) == 1, name


def test_top_songs_rank_the_periods_counted_plays(zone):
    # Three songs tie on 3: the name decides. song-d has no name and no artist.
    # Each row links its song and its artist to their pages by ID: tests/
    # test_dashboard_details.py holds the links, so they are left out of the rows here.
    assert _unlinked(_top(zone, "top_songs", picked("7d"))) == [
        {"rank": 1, "song": "Song A", "artist": "X", "plays": 3},
        {"rank": 2, "song": "Song B", "artist": "Y", "plays": 3},
        {"rank": 3, "song": "Song C", "artist": "X", "plays": 3},
        {"rank": 4, "song": "(no name)", "artist": "(no artist yet)", "plays": 1},
    ]
    assert _unlinked(_top(zone, "top_songs", picked("all")))[0] == {
        "rank": 1,
        "song": "Song Old",
        "artist": "Song Old Artist",
        "plays": 30,
    }


def test_top_artists_count_a_play_under_its_primary_artist_only(zone):
    # song-a's guest gets nothing, and song-d's play has no artist to go under.
    assert _unlinked(_top(zone, "top_artists", picked("7d"))) == [
        {"rank": 1, "artist": "X", "plays": 6},
        {"rank": 2, "artist": "Y", "plays": 3},
    ]


def test_top_artists_rank_by_plays_first_and_a_tie_goes_to_the_name_that_sorts_first(zone):
    # Zulu out-plays Alpha, whose name sorts first. Mike and November tie on 3, and the
    # artist whose name sorts first has the ID that sorts last.
    plays = (
        [Play("2026-11-08", "song-1")] * 2
        + [Play("2026-11-08", "song-2")] * 5
        + [Play("2026-11-08", "song-3")] * 3
        + [Play("2026-11-08", "song-4")] * 3
    )
    con = _site(
        plays,
        LAST_DAY,
        zone,
        artists={"song-1": ["a"], "song-2": ["b"], "song-3": ["c"], "song-4": ["d"]},
        artist_names={"a": "Alpha", "b": "Zulu", "c": "November", "d": "Mike"},
    )

    assert _unlinked(run_page_query(con, OVERVIEW, "top_artists", picked("7d"))) == [
        {"rank": 1, "artist": "Zulu", "plays": 5},
        {"rank": 2, "artist": "Mike", "plays": 3},
        {"rank": 3, "artist": "November", "plays": 3},
        {"rank": 4, "artist": "Alpha", "plays": 2},
    ]


def test_a_tie_in_the_top_songs_goes_to_the_name_that_sorts_first_and_not_to_the_id(zone):
    # Two songs tie on 2 plays. The one whose name sorts first has the ID that sorts last.
    plays = [Play("2026-11-08", "song-1")] * 2 + [Play("2026-11-08", "song-2")] * 2
    con = _site(plays, LAST_DAY, zone, track_names={"song-1": "Zebra", "song-2": "Apple"})

    songs = run_page_query(con, OVERVIEW, "top_songs", picked("7d"))

    assert [(song["rank"], song["song"], song["plays"]) for song in songs] == [
        (1, "Apple", 2),
        (2, "Zebra", 2),
    ]


def test_top_playlists_count_the_plays_started_from_a_playlist(zone):
    # The 9 skips from the road trip playlist don't count, nor do plays from an album.
    assert _unlinked(_top(zone, "top_playlists", picked("7d"))) == [
        {"rank": 1, "playlist": "Road trip", "owner": "Someone", "plays": 3},
        {"rank": 2, "playlist": "Spotify-made playlist", "owner": "", "plays": 3},
    ]
    one_day = picked("custom", custom_from="2026-11-05", custom_to="2026-11-05")
    assert _unlinked(_top(zone, "top_playlists", one_day)) == [
        {"rank": 1, "playlist": "Road trip", "owner": "Someone", "plays": 1},
    ]


@pytest.mark.parametrize("held", [14, 15, 17])
def test_a_top_list_shows_fifteen_rows_at_most(held):
    # Two leaders, and a tie for every place after them. The IDs sort the other way round from
    # the names, so the rows left out are the last ones by name.
    items = [f"{held - place:02}" for place in range(held)]
    names = {item: f"Name {place:02}" for place, item in enumerate(items)}
    plays = [Play("2026-11-08", f"song-{item}", playlist=f"list-{item}") for item in items]
    plays += [plays[4], plays[4], plays[9]]
    con = _site(
        plays,
        LAST_DAY,
        "UTC",
        track_names={f"song-{item}": name for item, name in names.items()},
        artist_names={f"song-{item}-artist": name for item, name in names.items()},
        playlists={f"list-{item}": name for item, name in names.items()},
    )
    order = [4, 9, *(place for place in range(held) if place not in (4, 9))][:15]
    for column in ("song", "artist", "playlist"):
        name = f"top_{column}s"
        rows = run_page_query(con, OVERVIEW, name, picked("7d"))
        assert [(row["rank"], row[column], row["plays"]) for row in rows] == [
            (rank, f"Name {place:02}", {4: 3, 9: 2}.get(place, 1))
            for rank, place in enumerate(order, start=1)
        ], name


def test_every_list_and_chart_counts_the_periods_first_and_last_day_and_none_outside(zone):
    # Monday 2 to Friday 6 November 2026, with a play on each edge and one just past each.
    plays = [
        Play("2026-11-01", "song-before", hour=4, playlist="list-before"),
        Play("2026-11-02", "song-first", hour=6, playlist="list-first"),
        Play("2026-11-06", "song-last", hour=7, playlist="list-last"),
        Play("2026-11-07", "song-after", hour=9, playlist="list-after"),
    ]
    names = {f"list-{edge}": f"List {edge}" for edge in ("before", "first", "last", "after")}
    con = _site(plays, LAST_DAY, zone, playlists=names)
    inputs = picked("custom", custom_from="2026-11-02", custom_to="2026-11-06")

    def rows(name):
        return run_page_query(con, OVERVIEW, name, inputs)

    totals = _one(con, "totals", inputs)
    assert [totals[name] for name in ("plays", "songs", "artists", "new_songs", "sessions")] == [
        2,
        2,
        2,
        2,
        2,
    ]
    assert [row["song"] for row in rows("top_songs")] == ["Song First", "Song Last"]
    assert [row["artist"] for row in rows("top_artists")] == [
        "Song First Artist",
        "Song Last Artist",
    ]
    assert [row["playlist"] for row in rows("top_playlists")] == ["List first", "List last"]
    # The most played song is the first of the two, by its name.
    over_time = rows("number_one_over_time")
    assert [(row["label"], row["plays"]) for row in over_time] == [
        ("2 Nov 2026", 1),
        ("3 Nov 2026", 0),
        ("4 Nov 2026", 0),
        ("5 Nov 2026", 0),
        ("6 Nov 2026", 0),
    ]
    clock = {
        (cell["weekday"], cell["hour"]): cell["plays"]
        for cell in run_page_query(con, HABITS, "listening_clock", inputs)
        if cell["plays"]
    }
    assert clock == {("Mon", "06"): 1, ("Fri", "07"): 1}


def test_a_period_before_the_first_sync_has_no_playlist_figures_at_all(zone):
    # Only the sync says where a play was started from. Here the first play that says so
    # is on 3 November 2026.
    def state(inputs):
        row = _one(
            _site(TOP_PLAYS, LAST_DAY, zone, playlists=TOP_PLAYLISTS), "playlist_state", inputs
        )
        return row["state"], row["note"]

    before = state(picked("custom", custom_from="2026-10-20", custom_to="2026-11-02"))
    assert before == (
        "before",
        "No playlist figures for this period. Only the sync records which playlist a play "
        "came from, and the first play that says where it was started from is on 3 Nov 2026.",
    )
    assert state(picked("7d")) == (
        "partly",
        "Counted since the first play that says where it was started from, on 3 Nov 2026. "
        "Older plays don't say which playlist they came from.",
    )
    assert state(picked("custom", custom_from="2026-11-03", custom_to="2026-11-08")) == (
        "since",
        "",
    )
    # And the table has no rows to show as a zero for the period before.
    assert (
        _top(
            zone,
            "top_playlists",
            picked("custom", custom_from="2026-10-20", custom_to="2026-11-02"),
        )
        == []
    )


# The first play that says where it was started from here is from an album, on 1 November
# 2026. The first from a playlist is four days later. `Play(playlist=...)` alone sets both
# the context and the playlist, so with it the two days are always the same day.
FIRST_CONTEXT_PLAYS = [
    Play("2026-10-28", "song-a"),
    Play("2026-11-01", "song-a", context="album"),
    Play("2026-11-05", "song-a", playlist="road-trip"),
]


def _playlist_state(zone, custom_from, custom_to):
    con = _site(FIRST_CONTEXT_PLAYS, LAST_DAY, zone)
    inputs = picked("custom", custom_from=custom_from, custom_to=custom_to)
    row = _one(con, "playlist_state", inputs)
    return row["state"], row["note"]


def test_the_first_sync_day_is_the_first_play_with_a_context_and_not_the_first_from_a_playlist(
    zone,
):
    # A play from an album has a context and no playlist: only the sync records either.
    con = _site(FIRST_CONTEXT_PLAYS, LAST_DAY, zone)
    assert con.execute(
        "select date_nz, context_type, playlist_id from backtrack.plays "
        "where context_type is not null order by date_nz"
    ).fetchall() == [("2026-11-01", "album", None), ("2026-11-05", "playlist", "road-trip")]

    # 2 to 4 November is after the album play and before the playlist play: the playlists
    # are counted for all of it, and there are none.
    assert _playlist_state(zone, "2026-11-02", "2026-11-04") == ("since", "")
    # The notes name 1 November, not the 5th.
    assert _playlist_state(zone, "2026-10-28", "2026-10-31") == (
        "before",
        "No playlist figures for this period. Only the sync records which playlist a play "
        "came from, and the first play that says where it was started from is on 1 Nov 2026.",
    )
    assert _playlist_state(zone, "2026-10-28", "2026-11-08") == (
        "partly",
        "Counted since the first play that says where it was started from, on 1 Nov 2026. "
        "Older plays don't say which playlist they came from.",
    )


def test_a_period_that_ends_on_the_first_sync_day_is_counted_in_part(zone):
    # The first sync day is 1 November. A period that ends on it holds that day's plays.
    assert _playlist_state(zone, "2026-10-28", "2026-11-01")[0] == "partly"
    # One that ends the day before holds none, and one that starts on it holds only days
    # the sync has reached.
    assert _playlist_state(zone, "2026-10-28", "2026-10-31")[0] == "before"
    assert _playlist_state(zone, "2026-11-01", "2026-11-01")[0] == "since"
    assert _playlist_state(zone, "2026-11-01", "2026-11-08")[0] == "since"


def test_a_warehouse_the_sync_has_not_reached_has_no_playlist_figures(zone):
    con = _site([Play("2026-11-08")], LAST_DAY, zone)

    row = _one(con, "playlist_state", picked("all"))

    assert row == {
        "state": "before",
        "note": "No playlist figures yet. Only the sync records which playlist a play came "
        "from, and no play here says where it was started from.",
    }


# The most played song's card: its facts and its small chart.

NUMBER_ONE_PLAYS = [
    # A short play is no first play.
    Play("2026-02-01", "song-a", counted=False),
    Play("2026-03-05", "song-a"),
    # Two days with 2 plays each, and between them more plays than that, all skipped.
    *[Play("2026-11-02", "song-a")] * 2,
    *[Play("2026-11-03", "song-a", counted=False, skipped=True)] * 5,
    *[Play("2026-11-05", "song-a")] * 2,
    Play("2026-11-08", "song-a"),
    # Another song's days are not the number one's, though one is bigger than any of them.
    *[Play("2026-11-04", "song-b")] * 3,
]


def _number_one(con, inputs):
    """The card's facts and its bars, checked against row 1 of the top songs."""
    first, *_ = run_page_query(con, OVERVIEW, "top_songs", inputs)
    facts = _one(con, "number_one", inputs)
    bars = run_page_query(con, OVERVIEW, "number_one_over_time", inputs)
    assert facts["track_id"] == first["track_id"]
    assert sum(bar["plays"] for bar in bars) == first["plays"]
    # A bar for every day of the period, or every month of it, in order.
    period = _one(con, "period", inputs)
    column, label = {"day": ("day", "day_label"), "month": ("year_month", "month_label")}[
        period["grain"]
    ]
    assert [(bar["bucket"], bar["label"]) for bar in bars] == con.execute(
        f"select distinct {column}, {label} from backtrack.days where day between ? and ? "
        "order by 1",
        [period["start_day"], period["end_day"]],
    ).fetchall()
    return facts, bars


def test_the_number_ones_facts_count_only_its_counted_plays_of_the_period(zone):
    con = _site(NUMBER_ONE_PLAYS, LAST_DAY, zone, first_day="2026-01-01")
    facts, bars = _number_one(con, picked("2026-11"))
    assert facts == {
        "track_id": "song-a",
        "share": 5 / 8,
        # 2 plays on 2 and on 5 November: the earlier day.
        "biggest_day_label": "2 Nov 2026",
        "biggest_day_plays": 2,
        "first_day_label": "5 Mar 2026",
        "is_new": False,
    }
    # A bar for each day of the month held, the ones with no play of the song at 0.
    assert [(bar["label"], bar["plays"]) for bar in bars] == [
        (f"{day} Nov 2026", {2: 2, 5: 2, 8: 1}.get(day, 0)) for day in range(1, 9)
    ]


def test_the_number_ones_bars_are_months_for_a_long_period(zone):
    con = _site(NUMBER_ONE_PLAYS, LAST_DAY, zone, first_day="2026-01-01")
    facts, bars = _number_one(con, picked("2026"))
    assert facts["share"] == 6 / 9
    assert [bar["plays"] for bar in bars] == [0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 5]
    assert (bars[0]["label"], bars[-1]["label"]) == ("January 2026", "November 2026")


def test_a_number_one_is_new_only_when_its_first_play_is_in_the_period(zone):
    con = _site(NUMBER_ONE_PLAYS, LAST_DAY, zone, first_day="2026-01-01")

    def is_new(*period, **ends):
        facts, _ = _number_one(con, picked(*period, **ends))
        assert (facts["track_id"], facts["first_day_label"]) == ("song-a", "5 Mar 2026")
        return facts["is_new"]

    assert is_new("2026-03")
    # The first and the last day of the period are in it, and the day either side is not.
    assert is_new("custom", custom_from="2026-03-05", custom_to="2026-03-20")
    assert is_new("custom", custom_from="2026-02-01", custom_to="2026-03-05")
    assert is_new("custom", custom_from="2026-03-05", custom_to="2026-03-05")
    assert not is_new("custom", custom_from="2026-03-06", custom_to="2026-11-08")
    # Every song's first play is in all time, so there the word would say nothing.
    assert is_new("2026")
    assert not is_new("all")


def test_the_number_ones_facts_stop_at_the_periods_end(zone):
    # The period is over, and the song and others have more plays after it than in it.
    con = _site(NUMBER_ONE_PLAYS, LAST_DAY, zone, first_day="2026-01-01")
    facts, bars = _number_one(con, picked("2026-03"))
    assert (facts["share"], facts["biggest_day_label"]) == (1, "5 Mar 2026")
    assert facts["biggest_day_plays"] == sum(bar["plays"] for bar in bars) == 1


def test_a_number_ones_biggest_day_is_the_one_with_the_most_plays_and_not_the_first(zone):
    days = ("2026-11-02", 2), ("2026-11-06", 5), ("2026-11-07", 1)
    plays = [Play(day, "a") for day, times in days for _ in range(times)]
    facts, _ = _number_one(_site(plays, LAST_DAY, zone), picked("2026-11"))
    assert (facts["biggest_day_label"], facts["biggest_day_plays"]) == ("6 Nov 2026", 5)


def test_a_number_one_of_one_day_and_of_one_play_among_many(zone):
    con = _site(NUMBER_ONE_PLAYS, LAST_DAY, zone, first_day="2026-01-01")
    facts, bars = _number_one(con, picked("custom", custom_from=LAST_DAY, custom_to=LAST_DAY))
    assert (facts["share"], facts["biggest_day_plays"], len(bars)) == (1, 1, 1)
    # One play each: the name decides, and the share is a number as small as it is.
    con = _site([Play(LAST_DAY, f"song-{n:04}") for n in range(2001)], LAST_DAY, zone)
    facts, _ = _number_one(con, picked("7d"))
    assert facts["track_id"] == "song-0000"
    assert facts["share"] == 1 / 2001


def test_a_tie_for_number_one_gives_the_facts_of_the_song_the_list_puts_first(zone):
    # The ID sorts last and the name first, so a card that ranked for itself would show here.
    plays = [Play("2026-11-03", "z"), Play("2026-11-04", "a")]
    con = _site(plays, LAST_DAY, zone, track_names={"z": "Alpha", "a": "Zulu"})
    facts, _ = _number_one(con, picked("2026-11"))
    assert (facts["track_id"], facts["biggest_day_label"]) == ("z", "3 Nov 2026")


def test_a_period_with_no_plays_has_no_number_one():
    con = _site(NUMBER_ONE_PLAYS, LAST_DAY, "UTC", first_day="2026-01-01")
    inputs = picked("2026-06")
    assert run_page_query(con, OVERVIEW, "top_songs", inputs) == []
    assert run_page_query(con, OVERVIEW, "number_one", inputs) == []
    bars = run_page_query(con, OVERVIEW, "number_one_over_time", inputs)
    assert [bar["plays"] for bar in bars] == [0] * 30


def test_twelve_years_of_months_are_a_bar_each():
    plays = [Play("2014-11-09", "song-a"), Play(LAST_DAY, "song-a")]
    _, bars = _number_one(_site(plays, LAST_DAY, "UTC"), picked("all"))
    assert len(bars) == 145
    assert [bars[0]["plays"], bars[-1]["plays"]] == [1, 1]


# This time last year: the number one song, artist and album of the period a year earlier.


def _last_year(con, inputs):
    """(the days the card names, its rows as (what, name, the song's artist, plays))."""
    rows = run_page_query(con, OVERVIEW, "last_year", inputs)
    labels = {row["range_label"] for row in rows}
    assert len(labels) == (1 if rows else 0)
    return (
        labels.pop() if rows else None,
        [(row["label"], row["name"], row["artist"], row["plays"]) for row in rows],
    )


def test_last_year_has_the_number_one_song_artist_and_album_of_the_same_days(zone):
    plays = [
        # Before and after November 2025.
        *[Play("2025-10-31", "song-out")] * 20,
        *[Play("2025-12-01", "song-out")] * 20,
        # Its first and last day. Two songs of one artist and one album beat every other
        # artist and album, and neither is the number one song.
        *[Play("2025-11-01", "duo-1")] * 3,
        *[Play("2025-11-30", "duo-2")] * 3,
        *[Play("2025-11-20", "solo", playlist="mix")] * 4,
        # The most played of all has no artist and no album yet: it is a song and no more.
        *[Play("2025-11-20", "bare")] * 7,
        # Skipped more than any other is played.
        *[Play("2025-11-20", "skipped", counted=False, skipped=True)] * 30,
        # This year's plays are no part of it.
        *[Play("2026-11-03", "song-now")] * 40,
    ]
    con = _site(
        plays,
        LAST_DAY,
        zone,
        artists={"duo-1": ["duo", "guest"], "duo-2": ["duo"], "bare": []},
        albums={"duo-1": "pair", "duo-2": "pair", "bare": None},
        covers={"pair": "https://covers.example/pair.jpg"},
    )

    rows = run_page_query(con, OVERVIEW, "last_year", picked(""))

    pair = ("album", "pair", "https://covers.example/pair.jpg")
    assert [tuple(row.values()) for row in rows] == [
        ("song", "Song", "bare", "Bare", "(no artist yet)", "/song/?id=bare", None, 7)
        + ("1 to 30 Nov 2025", "album", None, None),
        ("artist", "Artist", "duo", "Duo", "", "/artist/?id=duo", None, 6)
        + ("1 to 30 Nov 2025", *pair),
        ("album", "Album", "pair", "Pair", "", None, None, 6) + ("1 to 30 Nov 2025", *pair),
    ]
    # A song nobody is named for yet leaves the two other places empty when it is alone.
    alone = _site(
        [Play("2025-11-05", "bare")],
        LAST_DAY,
        zone,
        artists={"bare": []},
        albums={"bare": None},
    )
    assert _last_year(alone, picked("")) == (
        "5 to 30 Nov 2025",
        [("Song", "Bare", "(no artist yet)", 1)],
    )


def test_last_years_ties_go_to_the_name_that_sorts_first_and_not_to_the_id():
    # Every ID sorts the other way round from its name, and each pair ties.
    con = _site(
        [Play("2025-11-05", "a"), Play("2025-11-06", "z")],
        LAST_DAY,
        "UTC",
        track_names={"a": "Zulu", "z": "Alpha"},
        artist_names={"a-artist": "Zed", "z-artist": "Abe"},
        album_names={"a-album": "Zoo", "z-album": "Ark"},
    )
    assert _last_year(con, picked(""))[1] == [
        ("Song", "Alpha", "Abe", 1),
        ("Artist", "Abe", "", 1),
        ("Album", "Ark", "", 1),
    ]
    # A missing name is ordered as "(no name)", before the letters, and an empty one before
    # any other: both show the word.
    con = _site(
        [Play("2025-11-05", song) for song in ("s-b", "s-a", "s-none")],
        LAST_DAY,
        "UTC",
        track_names={"s-b": "Same", "s-a": "Same", "s-none": None},
        album_names={"s-b-album": "", "s-a-album": "!"},
    )
    rows = run_page_query(con, OVERVIEW, "last_year", picked(""))
    assert [(row["item_id"], row["name"]) for row in rows] == [
        ("s-none", "(no name)"),
        ("s-a-artist", "S A Artist"),
        ("s-b-album", "(no name)"),
    ]


@pytest.mark.parametrize(
    ("names", "winner"),
    [
        # One name for all of them: the ID that sorts first decides.
        ({"b": "Same", "a": "Same", "c": "Same"}, "a"),
        # An empty name sorts before "!", which sorts before "(no name)".
        ({"b": "", "a": "!", "c": "Same"}, "b"),
    ],
)
def test_last_years_ties_of_one_name_go_to_the_id_and_an_empty_name_sorts_first(names, winner):
    con = _site(
        [Play("2025-11-05", song) for song in names],
        LAST_DAY,
        "UTC",
        track_names=names,
        artist_names={f"{song}-artist": name for song, name in names.items()},
        album_names={f"{song}-album": name for song, name in names.items()},
    )
    rows = run_page_query(con, OVERVIEW, "last_year", picked(""))
    assert [row["item_id"] for row in rows] == [winner, f"{winner}-artist", f"{winner}-album"]


# The day before each period's twin, its days and the day after are all played: one song,
# once a day, so its plays are the days counted.
EVERY_DAY = "every-day"


def _every_day(first_day, last_day, zone="UTC"):
    first, last = date.fromisoformat(first_day), date.fromisoformat(last_day)
    days = [first + timedelta(days=after) for after in range((last - first).days + 1)]
    return _site([Play(day.isoformat(), EVERY_DAY) for day in days], last_day, zone)


def _days_counted(con, period, **ends):
    label, rows = _last_year(con, picked(period, **ends))
    return (label, rows[0][3]) if rows else None


def test_last_year_is_the_whole_month_or_year_or_the_same_dates(zone):
    con = _every_day("2022-01-01", LAST_DAY, zone)
    for period, wanted in {
        # Whole, though this November and this year are not over.
        "": ("1 to 30 Nov 2025", 30),
        "2026-11": ("1 to 30 Nov 2025", 30),
        "2026-09_2026-11": ("1 Sep to 30 Nov 2025", 91),
        "2026": ("1 Jan to 31 Dec 2025", 365),
        "2026-10": ("1 to 31 Oct 2025", 31),
        "2025-02": ("1 to 29 Feb 2024", 29),
        "2024-02": ("1 to 28 Feb 2023", 28),
        "2025": ("1 Jan to 31 Dec 2024", 366),
        # The same dates.
        "7d": ("2 to 8 Nov 2025", 7),
        "30d": ("10 Oct to 8 Nov 2025", 30),
        "12m": ("9 Nov 2024 to 8 Nov 2025", 365),
        # The first year held has none before it, and all time has none ever.
        "2022": None,
        "2022-03": None,
        "all": None,
    }.items():
        assert _days_counted(con, period) == wanted, period


def test_last_year_of_a_custom_range_is_its_dates_unless_it_is_longer_than_a_year():
    con = _every_day("2022-01-01", LAST_DAY)
    for (custom_from, custom_to), wanted in {
        # Across New Year, one day, and a month typed as one: its dates, as far as it goes.
        ("2025-12-20", "2026-01-05"): ("20 Dec 2024 to 5 Jan 2025", 17),
        (LAST_DAY, LAST_DAY): ("8 Nov 2025", 1),
        ("2026-11", ""): ("1 to 8 Nov 2025", 8),
        # 29 February takes the 28th, at either end.
        ("2024-02-29", "2024-02-29"): ("28 Feb 2023", 1),
        ("2024-02-29", "2024-03-02"): ("28 Feb to 2 Mar 2023", 3),
        ("2024-02-20", "2024-02-29"): ("20 to 28 Feb 2023", 9),
        # A year to the day, a leap one too, and then one day more.
        ("2025-01-01", "2025-12-31"): ("1 Jan to 31 Dec 2024", 366),
        ("2024-01-01", "2024-12-31"): ("1 Jan to 31 Dec 2023", 365),
        ("2025-01-01", "2026-01-01"): None,
        ("2024-02-29", "2025-02-28"): ("28 Feb 2023 to 28 Feb 2024", 366),
        ("2024-02-28", "2025-02-28"): None,
        ("", ""): None,
    }.items():
        ends = {"custom_from": custom_from, "custom_to": custom_to}
        assert _days_counted(con, "custom", **ends) == wanted, ends


@pytest.mark.parametrize(
    ("last_day", "wanted"),
    [
        (
            "2026-03-31",
            {
                "": ("1 to 31 Mar 2025", 31),
                "30d": ("2 to 31 Mar 2025", 30),
                "12m": ("1 Apr 2024 to 31 Mar 2025", 365),
            },
        ),
        (
            "2024-02-29",
            {
                "": ("1 to 28 Feb 2023", 28),
                "7d": ("23 to 28 Feb 2023", 6),
                "12m": ("1 Mar 2022 to 28 Feb 2023", 365),
            },
        ),
        # The first day of a month and of a year: the whole of both.
        (
            "2026-01-01",
            {
                "": ("1 to 31 Jan 2025", 31),
                "2026": ("1 Jan to 31 Dec 2025", 365),
                "7d": ("26 Dec 2024 to 1 Jan 2025", 7),
            },
        ),
    ],
)
def test_last_year_follows_the_last_day_held(last_day, wanted):
    con = _every_day("2022-01-01", last_day)
    assert {period: _days_counted(con, period) for period in wanted} == wanted


def test_last_year_names_only_the_days_held_and_is_empty_with_no_counted_play():
    # The data starts partway through last November.
    con = _every_day("2025-11-20", LAST_DAY)
    assert _days_counted(con, "") == ("20 to 30 Nov 2025", 11)
    assert _days_counted(con, "2026") == ("20 Nov to 31 Dec 2025", 42)
    assert _days_counted(con, "7d") is None
    assert _days_counted(con, "2026-10") is None
    # The days are held, and nothing counted was played on them.
    quiet = [
        *[Play("2025-11-08", "song-a", counted=False, skipped=True)] * 5,
        Play(LAST_DAY, "song-a"),
    ]
    con = _site(quiet, LAST_DAY, "UTC", first_day="2025-01-01")
    for period in ("", "7d", "12m", "2026"):
        assert _days_counted(con, period) is None, period


def test_last_year_agrees_with_the_lists_when_that_period_is_picked():
    # The card ranks for itself, so its three are held to the first rows of the Overview's
    # lists and of the Charts page's Albums tab for the same days, with plenty of ties.
    songs = [(number * 7919) % 40 for number in range(700)]
    plays = [
        Play(
            (date(2024, 1, 1) + timedelta(days=(number * 37) % 1043)).isoformat(),
            f"song-{song:02}",
            counted=number % 6 != 0,
        )
        for number, song in enumerate(songs)
    ]
    con = _site(
        sorted(plays, key=lambda play: play.day),
        LAST_DAY,
        "UTC",
        first_day="2024-01-01",
        artists={f"song-{n:02}": [f"artist-{n % 9}"] if n % 5 else [] for n in range(40)},
        albums={f"song-{n:02}": f"album-{n % 13}" if n % 7 else None for n in range(40)},
        track_names={f"song-{n:02}": f"Name {40 - n:02}" for n in range(40)},
    )
    twins = {"2026": "2025", "2025": "2024", "2026-02_2026-06": "2025-02_2025-06"}
    twins |= {f"2026-{month:02}": f"2025-{month:02}" for month in range(1, 12)}
    twins |= {f"2025-{month:02}": f"2024-{month:02}" for month in range(1, 13)}
    for period, twin in twins.items():
        first = {}
        for name in ("top_songs", "top_artists"):
            first[name] = run_page_query(con, OVERVIEW, name, picked(twin))[0]
        album = run_page_query(con, CHARTS, "top", picked(twin, tab="albums"))[0]
        song, artist = first["top_songs"], first["top_artists"]
        rows = run_page_query(con, OVERVIEW, "last_year", picked(period))
        assert [(row["name"], row["artist"], row["plays"]) for row in rows] == [
            (song["song"], song["artist"], song["plays"]),
            (artist["artist"], "", artist["plays"]),
            (album["name"], "", album["plays"]),
        ], period
        for row, listed, link in ((rows[0], song, "song_link"), (rows[1], artist, "artist_link")):
            assert row["name_link"] == listed[link], period
            assert [row[name] for name in COVER_COLUMNS] == [listed[name] for name in COVER_COLUMNS]
        assert rows[0]["artist_link"] == song["artist_link"], period
        assert rows[2]["cover_id"] == rows[2]["item_id"], period


def test_last_years_links_are_made_from_the_ids_and_an_album_has_none():
    song, artist = "s 1&b=2#c+d%", "a/1?x='y'"
    con = _site(
        [Play("2025-11-05", song)], LAST_DAY, "UTC", artists={song: [artist]}, albums={song: "al"}
    )
    rows = run_page_query(con, OVERVIEW, "last_year", picked(""))
    assert [(row["name_link"], row["artist_link"]) for row in rows] == [
        (f"/song/?id={quote(song, safe='')}", f"/artist/?id={quote(artist, safe='')}"),
        (f"/artist/?id={quote(artist, safe='')}", None),
        (None, None),
    ]


# The Data health page's check block.


def _checks(con):
    return [
        (row["figure"], row["from_the_sites_rows"], row["in_the_marts"], row["result"])
        for row in run_page_query(con, DATA_HEALTH, "checks")
    ]


def test_the_check_block_recounts_plays_songs_and_sessions_from_the_marts(zone):
    con = _site(TOTALS_PLAYS, LAST_DAY, zone, artists=TOTALS_ARTISTS)

    assert _checks(con) == [
        ("Plays", 14, 14, "✓ Same"),
        ("Different songs", 4, 4, "✓ Same"),
        ("Sessions", 6, 6, "✓ Same"),
    ]
    # The figures on the left are the ones the Overview shows for all time.
    totals = _one(con, "totals", picked("all"))
    assert (totals["plays"], totals["songs"], totals["sessions"]) == (14, 4, 6)
    # The recount is the marts' own: counted plays, and sessions with one.
    assert _count(con, "select count(*) from marts.fct_plays where is_counted") == 14
    assert _count(con, "select count(*) from marts.fct_sessions where tracks_played > 0") == 6
    assert _count(con, "select count(*) from marts.fct_sessions") == 7


def test_the_check_block_says_so_when_a_figure_differs(zone):
    con = _site(TOTALS_PLAYS, LAST_DAY, zone, artists=TOTALS_ARTISTS)
    # A play repeated on its way to the pages, as a join to every artist would do.
    con.execute(
        "insert into backtrack.plays "
        "select * from backtrack.plays where track_id = 'song-b' and is_counted"
    )
    assert _checks(con) == [
        ("Plays", 15, 14, "✗ Different"),
        ("Different songs", 4, 4, "✓ Same"),
        ("Sessions", 6, 6, "✓ Same"),
    ]

    # A song and a session lost on the way.
    con = _site(TOTALS_PLAYS, LAST_DAY, zone, artists=TOTALS_ARTISTS)
    con.execute("delete from backtrack.plays where track_id = 'song-f'")
    con.execute("delete from backtrack.sessions where session_id = 'late'")
    assert _checks(con) == [
        ("Plays", 9, 14, "✗ Different"),
        ("Different songs", 3, 4, "✗ Different"),
        ("Sessions", 5, 6, "✗ Different"),
    ]

    # A recount that is missing is a difference, not a pass.
    con = _site(TOTALS_PLAYS, LAST_DAY, zone, artists=TOTALS_ARTISTS)
    con.execute("update backtrack.check_totals set plays = null")
    assert _checks(con)[0] == ("Plays", 14, None, "✗ Different")


# What the check proves, as the page says it: that the rows the site was built with match
# the marts. It does not prove that each page's own queries are right, and the page must
# not say the other pages can be trusted on the strength of it.
WHAT_THE_CHECK_PROVES = (
    "Each figure under The site's rows against the marts is counted twice, for all time: once "
    "in the browser, from the rows the site was built with, counted the way the pages count, "
    "and once by the warehouse, straight from the marts.",
    "A difference means the site's rows don't match the marts.",
    "It is not a check of each page's own queries.",
)


def test_the_data_health_page_says_what_its_check_proves_and_no_more():
    text = _page_text(DATA_HEALTH)

    assert f"\n{' '.join(WHAT_THE_CHECK_PROVES)}\n" in text
    assert "Can the other pages be trusted?" not in text
    assert "trusted" not in text


# The queries on the warehouse dbt builds from the fake data.


def test_on_the_fake_warehouse_the_pages_figures_are_the_marts_own(built, tmp_path, zone):
    # The `built` warehouse is made by the fake generator, the loader and dbt. It is read
    # here from a copy, since the source step's rows are written beside the marts.
    copy = tmp_path / "listening.duckdb"
    shutil.copy(built["warehouse"], copy)
    con = duckdb.connect(str(copy))
    con.execute(f"set TimeZone = '{zone}'")
    load_sources(con)

    plays = _count(con, "select count(*) from marts.fct_plays")
    counted = _count(con, "select count(*) from marts.fct_plays where is_counted")
    # The fake data has tracks with two artists and skipped plays, so both rules are tried.
    assert _count(
        con,
        "select count(*) from (select track_id from marts.bridge_track_artist "
        "group by track_id having count(*) > 1)",
    )
    assert 0 < counted < plays

    assert _count(con, "select count(*) from backtrack.plays") == plays
    totals = _one(con, "totals", picked("all"))
    assert totals["plays"] == counted
    assert totals["new_songs"] == _count(con, "select count(*) from marts.mart_track_first_play")
    assert [result for *_, result in _checks(con)] == ["✓ Same"] * 3
    # Every play is on a day of the clock, and the clock's cells add up to the plays.
    cells = run_page_query(con, HABITS, "listening_clock", picked("all"))
    assert len(cells) == 168
    assert sum(cell["plays"] for cell in cells) == counted
    for period in ("all", "", "7d"):
        _number_one(con, picked(period))


def test_every_query_of_both_pages_is_one_this_file_runs():
    # A query added to a page with no test here would count unchecked.
    assert sorted(page_queries(OVERVIEW)) == [
        "asked",
        "build_warning",
        "last_year",
        "months",
        "new_favourite_days",
        "new_favourites",
        "number_one",
        "number_one_over_time",
        "period",
        "playlist_state",
        "top_artists",
        "top_playlists",
        "top_songs",
        "totals",
    ]
    # The Data health page has more queries than this one since it was finished. The
    # rest are run by tests/test_dashboard_data_health.py, which lists every one.
    assert "checks" in page_queries(DATA_HEALTH)
    assert "test_every_query_of_the_page_is_one_this_file_runs" in (
        PAGES.parents[1] / "tests" / "test_dashboard_data_health.py"
    ).read_text(encoding="utf-8")
    # The Charts page's queries are run by tests/test_dashboard_charts.py, the Habits
    # page's by tests/test_dashboard_habits.py and the three detail pages' by
    # tests/test_dashboard_details.py, each with the same test of its own. No other page
    # is there to go unchecked.
    assert sorted(path.name for path in PAGES.rglob("*.md")) == [
        *DETAILS[:1],
        CHARTS,
        DATA_HEALTH,
        HABITS,
        OVERVIEW,
        *DETAILS[1:],
    ]


# What the pages' own text holds, and the empty states.


def _page_text(page):
    return (PAGES / page).read_text(encoding="utf-8")


def _all_pages():
    return sorted(path.name for path in PAGES.glob("*.md"))


FIVE_TOTALS = [
    ("plays", "Plays"),
    ("songs", "Different songs"),
    ("artists", "Different artists"),
    ("new_songs", "Songs new to me"),
    ("sessions", "Sessions"),
]


def test_the_five_totals_are_drawn_with_no_comparison_for_all_time_and_with_words_otherwise():
    # The totals query is held above. This holds what draws it: five big values, with no
    # comparison when all time is picked (there is no period before all time), and each
    # with its own line of words otherwise.
    page = _page_text(OVERVIEW)
    branches = re.findall(
        r"^\{#if period\[0\]\?\.kind === 'all'\}\n(.*?)^\{:else\}\n(.*?)^\{/if\}\n",
        page,
        re.MULTILINE | re.DOTALL,
    )
    ((all_time, compared),) = branches

    # Five cards in one row, each with one figure in it.
    def drawn(branch):
        lines = [line for line in branch.splitlines() if line]
        assert (lines[0], lines[-1]) == ('<div class="stat-cards">', "</div>")
        for line in lines[1:-1]:
            assert line.startswith("<Card><BigValue ") and line.endswith("</Card>"), line
        return [line.removeprefix("<Card>").removesuffix("</Card>") for line in lines[1:-1]]

    # Each is a count, shown whole (`fmt=num0`): left alone, Evidence gives a figure from
    # 5,000 to 99,999 a decimal.
    assert drawn(all_time) == [
        f'<BigValue data={{totals}} value={name} title="{title}" fmt=num0 />'
        for name, title in FIVE_TOTALS
    ]
    # The words are the query's own (`comparisonDelta=false`): Evidence draws no arrow or
    # colour of its own beside them, and gives them no title.
    assert drawn(compared) == [
        f'<BigValue data={{totals}} value={name} title="{title}" fmt=num0 '
        f'comparison={name}_change comparisonDelta=false comparisonTitle="" />'
        for name, title in FIVE_TOTALS
    ]
    # No other big value, and each column they read is one the query gives.
    assert page.count("<BigValue ") == 10
    totals = _one(_site([], LAST_DAY, "UTC"), "totals", picked("all"))
    assert list(totals) == [
        column for name, _ in FIVE_TOTALS for column in (name, f"{name}_change")
    ]

    # The new favourites' rule, as the page says it and as the query has it.
    assert " A song needs 3 plays to make the list.\n" in page
    assert "\nNo song first played in this period reached 3 plays in its first 14 days.\n" in page
    assert "    where first_14_days.plays >= 3\n" in page_queries(OVERVIEW)["new_favourites"]


def test_the_overviews_explanations_are_in_one_section_that_starts_closed():
    page = _page_text(OVERVIEW)
    # Evidence's own section, which opens on a click, and is not open to begin with.
    ((attributes, inside),) = re.findall(r"<Details\b([^>]*)>\n(.*?)</Details>", page, re.DOTALL)
    assert attributes == ' title="How this is counted"'
    # It holds every sentence that says how a figure is worked out.
    for said in (
        "Every figure counts plays in New Zealand days, and a skipped or a short play is not one.",
        "New favourites are the songs first played in this period, ranked by their plays in the "
        "14 days from that first play. A song needs 3 plays to make the list.",
        "The most played song's share is out of every play in the period. When two of its days "
        "tie, its biggest day is the earlier one.",
        "An artist's plays are the plays of the songs they are the primary artist of. A featured "
        "artist gets no play for the feature.",
        "An artist's cover is the cover of one of their albums: the warehouse holds no photo of "
        "an artist.",
    ):
        assert inside.count(said) == page.count(said) == 1, said
    # What changes how the figures on screen are read stays in sight: the days shown, the
    # playlists' note on the first sync, and what each part says when it is empty.
    in_sight = page.replace(inside, "")
    assert in_sight.count("Showing **<Value data={period} column=range_label />**") == 1
    assert in_sight.count("<Value data={playlist_state} column=note />") == 2
    for empty in (
        "\nNo song first played in this period reached 3 plays in its first 14 days.\n",
        'empty="No plays in this period."',
        'empty="No plays from a playlist in this period."',
        'emptyMessage="No days in this period."',
    ):
        assert empty in in_sight, empty


def _if_block(page, first_line):
    """The branches of the one `{#if}` block with this first line: each its condition, and
    what it draws. A line of the block's own is at the start of its line, and an `{#if}`
    inside a line of markup is part of the branch."""
    depth, branches = 0, []
    after = page.split(f"\n{first_line}\n")
    assert len(after) == 2, first_line
    for line in f"{first_line}\n{after[1]}".splitlines():
        if line.startswith("{#if ") and not line.endswith("{/if}"):
            depth += 1
        if depth == 1 and re.match(r"\{(#if |:else)", line):
            branches.append([line, ""])
            continue
        if line == "{/if}":
            depth -= 1
            if depth == 0:
                return [(condition, " ".join(drawn.split())) for condition, drawn in branches]
        branches[-1][1] += line + "\n"
    raise AssertionError(f"{first_line} is never closed")


def test_the_number_one_is_always_the_first_of_the_top_songs():
    # The banner reads the first row of the list it stands over, and two queries that each
    # start from that row, so they can't disagree. With no row there is no banner, and with
    # a failed list none either: the list under it says so. It needs no word for "on its
    # way": a page draws a period's figures only once every query has answered
    # (components/Settled.svelte).
    page = _page_text(OVERVIEW)
    (banner,) = _if_block(page, "{#if !top_songs.error && top_songs.length > 0}")
    assert "Most played song" in banner[1] and "size={200}" in banner[1]
    reads = set(re.findall(r"\b(\w+)(?:\[(\d+)\])\??\.", banner[1]))
    assert reads == {("top_songs", "0"), ("number_one", "0"), ("period", "0")}
    assert re.findall(r"data=\{(\w+)\}", banner[1]) == ["number_one_over_time"]
    for query in ("top_songs[", "number_one[", "{number_one_over_time}"):
        assert page.count(query) == banner[1].count(query) > 0, query
    queries = page_queries(OVERVIEW)
    for name in ("number_one", "number_one_over_time"):
        assert queries[name].count("from ${top_songs}\n    where rank = 1\n") == 1, name
        assert "row_number" not in queries[name], name
        # They read the list, the period and nothing else of the page: no other chart's rows.
        assert sorted(re.findall(r"\$\{(\w+)\}", queries[name])) == ["period", "top_songs"], name


def test_the_number_ones_card_says_its_facts_and_titles_its_chart():
    page = _page_text(OVERVIEW)
    (banner,) = _if_block(page, "{#if !top_songs.error && top_songs.length > 0}")
    # A failed query has answered with no rows, and says so in the words of the top lists.
    failed, facts = _if_block(page, "{#if number_one.error}")
    assert re.findall(r'role="alert">([^<]+)</p>', failed[1]) == [
        "These figures could not be read."
    ]
    # No row is read before there is one, as while the page opens.
    assert facts[0] == "{:else if number_one.length > 0}"
    assert facts[1] == (
        '<div class="facts"> '
        "<span>Share of plays</span> <div>{fmt(number_one[0].share, 'pct1')}</div> "
        "<span>Biggest day</span> <div>{number_one[0].biggest_day_label}{' · '}"
        "{fmt(number_one[0].biggest_day_plays, 'num0')} "
        "{#if number_one[0].biggest_day_plays === 1}play{:else}plays{/if}</div> "
        "<span>First played</span> <div>{number_one[0].first_day_label}"
        "{#if number_one[0].is_new}{' '}<b class=\"tag\">New to you</b>{/if}</div> "
        "</div>"
    )
    # The chart is the last thing in the row, after the words, so it goes under them on a
    # phone. Its title says what a bar is. Its first and last labels point inwards, or the
    # chart's edge would cut them: "December 202".
    assert banner[1].endswith(
        '</div> <div class="number-one-chart"> '
        '<div class="text-[13px] text-base-content-muted">This song\'s plays per '
        "{period[0]?.grain}</div> "
        "<BarChart data={number_one_over_time} x=label y=plays yFmt=num0 sort=false "
        "showAllXAxisLabels=false chartAreaHeight=150 echartsOptions={{backgroundColor: "
        "'transparent', xAxis: {axisLabel: {alignMinLabel: 'left', alignMaxLabel: 'right'}}, "
        "yAxis: {minInterval: 1}}} emptySet=pass "
        'emptyMessage="No days in this period." /> </div> </div> </Card>'
    )


def test_new_favourites_say_when_they_failed_and_when_there_are_none():
    page = _page_text(OVERVIEW)
    failed, cards, none = _if_block(
        page, "{#if new_favourites.error || new_favourite_days.error}"
    )
    # A query that failed has answered too, with no rows, and "no song reached 3 plays" would
    # be a wrong answer. So the failure comes first, in the words of the top lists.
    (sentence,) = re.findall(r'<p [^>]*role="alert">([^<]+)</p>', failed[1])
    assert sentence == "These figures could not be read."
    lists = (PAGES.parent / "components" / "RankedList.svelte").read_text(encoding="utf-8")
    assert f'role="alert">{sentence}</p>' in lists
    assert cards[0] == "{:else if new_favourites.length > 0}"
    assert cards[1].startswith("<Grid ") and cards[1].endswith("</Grid>")
    assert none == (
        "{:else}",
        "No song first played in this period reached 3 plays in its first 14 days.",
    )
    # Nowhere else does the page draw from either query.
    for query in ("new_favourites as song", "new_favourite_days.filter("):
        assert page.count(query) == cards[1].count(query) == 1, query


def test_a_period_before_the_first_sync_has_a_sentence_in_place_of_the_top_playlists():
    # No play says where it was started from until the sync began, so a list of none, or a
    # sentence that says none was played, would be wrong.
    before, since = _if_block(
        _page_text(OVERVIEW), "{#if playlist_state[0]?.state === 'before'}"
    )
    assert before[1] == (
        '<Card title="Top playlists"> <Value data={playlist_state} column=note /> </Card>'
    )
    assert since[0] == "{:else}"
    assert since[1].startswith("<RankedList data={top_playlists} ")
    # A period that starts before that day has the list, and under it since when it counts.
    assert since[1].endswith(
        "{#if playlist_state[0]?.state === 'partly'} "
        '<div class="list-note"><Value data={playlist_state} column=note /></div> '
        "{/if} </RankedList>"
    )


def test_last_year_is_one_slim_card_above_the_lists_and_is_not_there_when_it_has_no_rows():
    page = _page_text(OVERVIEW)
    failed, card = _if_block(page, "{#if last_year.error}")
    # With no rows there is no card: no other branch says anything.
    assert card[0] == "{:else if last_year.length > 0}"
    # A failed query has no rows either, so it says so, in the words of the top lists.
    assert failed[1] == (
        '<Card title="This time last year"> '
        '<p class="text-[13px] text-base-content-muted" role="alert">'
        "These figures could not be read.</p> </Card>"
    )
    # Its title and the days it is of, then the three: a cover, a name, what it is with the
    # song's artist, and its plays. No comparison and no other words.
    assert card[1] == (
        '<div class="last-year"> '
        '<Card title="This time last year" note={last_year[0].range_label}> '
        '<div class="three"> {#each last_year as item} <div class="one"> '
        "<Cover id={item.item_id} name={item.name} linkKind={item.cover_kind} "
        "linkId={item.cover_id} image={item.cover_image} /> "
        '<div class="names"> '
        '<div class="two-lines font-medium" title={item.name}>{#if item.name_link}'
        "<a href={item.name_link}>{item.name}</a>{:else}{item.name}{/if}</div> "
        '<div class="one-line second-line" title={item.artist}>{item.label}'
        "{#if item.artist}{' · '}{#if item.artist_link}"
        "<a href={item.artist_link}>{item.artist}</a>{:else}{item.artist}{/if}{/if}</div> "
        '</div> <div class="flex-none">{fmt(item.plays, \'num0\')} '
        "{#if item.plays === 1}play{:else}plays{/if}</div> "
        "</div> {/each} </div> </Card> </div>"
    )
    # Straight above the three lists, which are outside it: hiding it changes none of them.
    lists = '<div class="grid grid-cols-1 gap-6 lg:grid-cols-3">\n\n<RankedList data={top_songs} '
    assert f"</Card>\n</div>\n\n{{/if}}\n\n{lists}" in page
    # Nowhere else does the page draw from it, but for the list of what is held together.
    drawn = failed[0] + card[0] + card[1]
    outside = re.sub(r"<Settled [^>]*>", "", QUERY_BLOCK.sub("", page))
    assert outside.count("last_year") == drawn.count("last_year") == 4


def test_the_overview_has_no_chart_of_all_the_plays_and_no_listening_clock():
    # Both were on the page until the owner took them off. The clock is on the Habits page.
    page = _page_text(OVERVIEW)
    for gone in (
        "plays_over_time",
        "listening_clock",
        "Plays per ",
        "Heatmap",
        "istening clock",
        "hour_nz",
        "weekday",
    ):
        assert gone not in page, gone
    assert page.count("<BarChart ") == 1
    # What is left of the page after the three lists is the one closed section.
    after = page.split("<RankedList data={top_playlists} ", 1)[1]
    assert re.findall(r"^<(\w+)", after, re.MULTILINE) == ["div", "Details"]
    # And no query is left that nothing draws or reads.
    queries = page_queries(OVERVIEW)
    markup = QUERY_BLOCK.sub("", page)
    drawn = re.sub(r"<Settled [^>]*>", "", markup)
    for name in queries:
        read = any(f"${{{name}}}" in sql for sql in queries.values())
        assert read or re.search(rf"\b{name}\b", drawn), name


# The warning on every page: the last dbt build had a failure, so what the page shows may
# be wrong. Its query and its block are written once here and in tests/dashboard_pages.py,
# and every page's copy is held to them.
WARNING_QUERY = """with counted as (
    select
        count(*) as results,
        count(*) filter (where outcome = 'failed') as failed
    from backtrack.build_results
)

select
    failed,
    printf('%,d', cast(failed as integer)) || ' of its '
        || printf('%,d', cast(results as integer)) || ' models and tests failed.'
        as what_failed
from counted"""
WARNING_SAYS = (
    "⚠ The last dbt build failed: {} What this page shows may be wrong or out of date. Data "
    "health names what failed."
)
ROUTES = {
    OVERVIEW: "",
    CHARTS: "charts",
    HABITS: "habits",
    DATA_HEALTH: "data-health",
    "artist.md": "artist",
    "song.md": "song",
    "playlist.md": "playlist",
}


def test_every_page_holds_the_same_warning_above_everything_else_it_draws():
    assert _all_pages() == sorted(ROUTES) and len(ROUTES) == 7
    for page in _all_pages():
        text = _page_text(page)
        # The same query, word for word, and the same block.
        assert page_queries(page)[WARNING].strip() == WARNING_QUERY, page
        assert text.count(WARNING_BLOCK) == 1, page
        # The block is the first thing the page draws: straight after the page's last
        # query. So it is above every figure and inside no other block: not the pickers, and
        # not a detail page's wrapper or its `{#if}`, which only an item that is found
        # opens. It shows with an item and without one.
        drawn = text.rpartition("\n```\n")[2]
        assert drawn.startswith(f"\n{WARNING_BLOCK}\n"), page
        # Nothing else on the page reads the query: its name is in its own block's first
        # line, in the `{#if}` and in the `<Value>`.
        assert text.count(WARNING) == 3, page
        # It reads the build's results and nothing else, and no picker and no address.
        assert _reads(WARNING_QUERY) == ([Table("", "backtrack", "build_results")], []), page
        assert "${" not in WARNING_QUERY
    # The block is drawn when the query counts a failure, and only then. It is Evidence's
    # own alert, with one line in it: an icon and words, what failed, and a link to the
    # Data health page.
    opened, _, alert, _, line, _, closed, _, ended = WARNING_BLOCK.splitlines()
    assert (opened, ended) == ("{#if build_warning[0]?.failed > 0}", "{/if}")
    assert (alert, closed) == ("<Alert status=warning>", "</Alert>")
    assert line.startswith("⚠ The last dbt build failed: <Value data={build_warning} column=")
    assert line.endswith(" [Data health](/data-health/) names what failed.")
    assert (PAGES / DATA_HEALTH).is_file() and ROUTES[DATA_HEALTH] == "data-health"


@pytest.mark.parametrize(
    ("outcomes", "failed", "said"),
    [
        # A build that passed: a model and a test.
        (
            {"model.backtrack.fct_plays": "success", "test.backtrack.unique_plays.abc": "pass"},
            0,
            "0 of its 2 models and tests failed.",
        ),
        # A warning alone is not a failure.
        (
            {"model.backtrack.fct_plays": "success", "test.backtrack.unique_plays.abc": "warn"},
            0,
            "0 of its 2 models and tests failed.",
        ),
        # A test that failed.
        (
            {
                "model.backtrack.fct_plays": "success",
                "test.backtrack.unique_plays.abc": "pass",
                "test.backtrack.not_null_plays.abc": "fail",
            },
            1,
            "1 of its 3 models and tests failed.",
        ),
        # A model that ended in an error, and the test after it that was skipped: the
        # skipped one did not fail, and is one of the build's models and tests.
        (
            {"model.backtrack.fct_plays": "error", "test.backtrack.unique_plays.abc": "skipped"},
            1,
            "1 of its 2 models and tests failed.",
        ),
        # A status this dbt does not have is never taken for a pass.
        (
            {"model.backtrack.fct_plays": "success", "test.backtrack.unique_plays.abc": "new"},
            1,
            "1 of its 2 models and tests failed.",
        ),
        # Thousands have their separators: the sentence is text, so no format reaches it.
        (
            {
                **{f"test.backtrack.passed_{number}.abc": "pass" for number in range(1300)},
                **{f"test.backtrack.failed_{number}.abc": "fail" for number in range(1200)},
            },
            1200,
            "1,200 of its 2,500 models and tests failed.",
        ),
    ],
    ids=["passed", "warned", "a test failed", "a model failed", "unknown status", "thousands"],
)
def test_every_pages_warning_counts_the_failures_of_the_last_build(
    tmp_path, outcomes, failed, said
):
    results = write_results(tmp_path / "run_results.json", outcomes)
    con = load_sources(crafted_warehouse([Play(LAST_DAY)], LAST_DAY), results)
    for page in _all_pages():
        # The block is drawn when `failed` is more than 0, and its sentence is `what_failed`.
        assert run_page_query(con, page, WARNING) == [{"failed": failed, "what_failed": said}], page


# What would let a browser's time zone or today's date into a figure. A page compares days
# as text and counts with whole numbers, and the warehouse does every date sum.
WORKED_OUT_IN_THE_BROWSER = (
    "played_at",
    "current_date",
    "current_timestamp",
    "now()",
    "today()",
    "interval",
    "date_trunc",
    "date_add",
    "date_diff",
    "datediff",
    "strftime",
    "strptime",
    "epoch",
    "timezone",
    " as date",
    " as timestamp",
    "::",
    # Evidence's own date pickers hand a query a day worked out in the browser's zone: in
    # Auckland the range they give ends a day early.
    "DateRange",
    "DateInput",
)


def test_no_page_works_a_day_or_an_hour_out_in_the_browser():
    # The year on the Habits page tells its labels how far apart to stand, in the chart
    # library's word for it, which is SQL's word for a length of time too.
    spacing = "axisLabel: {interval: 'auto', "
    assert _page_text(HABITS).count(spacing) == 1
    for page in _all_pages():
        text = _page_text(page)
        if page == HABITS:
            text = text.replace(spacing, "")
        for worked_out in WORKED_OUT_IN_THE_BROWSER:
            assert worked_out not in text, f"{page}: {worked_out}"
    # A source query runs in the warehouse and may do date sums. It still never reads the
    # clock, the session's time zone or a play's own instant. One names a time zone: the
    # results query, whose instant comes from a file dbt writes after its last model, so
    # no model can make its text (ADR 0037). It names New Zealand's and never the
    # session's, once, and tests/test_dashboard_data_health.py holds it to that.
    for name, sql in source_queries().items():
        for worked_out in WORKED_OUT_IN_THE_BROWSER[:5] + ("timezone", "at time zone"):
            if (name, worked_out) == ("build_results", "at time zone"):
                assert sql.lower().count("at time zone") == 1
                assert sql.lower().count("at time zone 'pacific/auckland'") == 1
                continue
            assert worked_out not in sql.lower(), f"{name}: {worked_out}"


def test_a_songs_first_play_comes_from_the_mart_and_no_total_from_a_join_to_dim_playlist():
    sources = {name: set(_reads(sql)[0]) for name, sql in source_queries().items()}
    # The first play: one source query reads the mart, and no other works one out.
    assert sources["first_plays"] == {Table("", "marts", "mart_track_first_play")}
    for name, sql in source_queries().items():
        if name != "first_plays":
            assert "first_play" not in sql, name
    # The play-grain query, which every total is counted from, never joins dim_playlist.
    assert sources["plays"] == {
        Table("", "marts", "fct_plays"),
        Table("", "marts", "dim_date"),
        Table("", "marts", "dim_track"),
        Table("", "marts", "bridge_track_artist"),
        Table("", "marts", "dim_artist"),
    }
    assert sources["playlists"] == {Table("", "marts", "dim_playlist")}
    # The covers read it too, for a playlist's image, and hand a page no count: a page joins
    # them to rows it has counted and ranked.
    assert "plays" not in {
        column[0]
        for column in load_sources(crafted_warehouse([], LAST_DAY))
        .execute("describe backtrack.covers")
        .fetchall()
    }
    assert sources["check_totals"] == {
        Table("", "marts", "fct_plays"),
        Table("", "marts", "fct_sessions"),
    }
    # On the pages, only the Overview's top playlists list, the Charts page's list of items
    # and the Habits page's starting places read the playlists' names, and only the new
    # favourites, the number one and the totals read the first plays. The Data health page reads the
    # playlists too, to count the ones with no name, and joins them to nothing. The Charts
    # page counts its plays before it joins that list of items
    # (tests/test_dashboard_charts.py), and the Habits page looks a play's playlist up in a
    # list that has each one once
    # (tests/test_dashboard_habits.py).
    #
    # The detail pages read both. Each reads the playlists' covers in its `covers` query.
    # The artist's and the song's pages look a play's playlist up for their starting
    # places, and the playlist's page looks each playlist's name up for its list, after
    # the plays are counted. The first day of an artist, of a song and of each of an
    # artist's songs is the first-play mart's (tests/test_dashboard_details.py).
    reading = {"playlists": set(), "first_plays": set()}
    for page in _all_pages():
        for name, sql in page_queries(page).items():
            for table in _reads(re.sub(r"\$\{[^}]*\}", "a_value", sql))[0]:
                if table.name in reading:
                    reading[table.name].add((page, name))
    assert reading == {
        "playlists": {
            (OVERVIEW, "top_playlists"),
            (CHARTS, "items"),
            (HABITS, "starts"),
            (DATA_HEALTH, "nameless"),
            ("artist.md", "places"),
            ("song.md", "places"),
            ("playlist.md", "playlists"),
        },
        "first_plays": {
            (OVERVIEW, "new_favourites"),
            (OVERVIEW, "number_one"),
            (OVERVIEW, "totals"),
            ("artist.md", "figures"),
            ("artist.md", "songs"),
            ("song.md", "figures"),
        },
    }


# A component handed no rows is an error in the strict build unless it says what to show
# then. These queries always give a row, whatever the warehouse holds, so their components
# need no empty state. Every other component that takes rows has one. Five are the Habits
# page's, the next three the detail pages', and the next seven the Data health page's.
# The last is every page's: the warning's query counts the build's results, and a count
# is one row whatever there is to count.
ALWAYS_A_ROW = (
    "period",
    "totals",
    "playlist_state",
    "notes",
    "session_totals",
    "busiest",
    "year_note",
    "start_state",
    "skips",
    "chosen",
    "figures",
    "place_state",
    "sync",
    "expected_line",
    "runs_note",
    "gap_totals",
    "nameless",
    "answers",
    "build",
    WARNING,
)
COMPONENT = re.compile(r"<([A-Z]\w*)\b([^>]*?)data=\{(\w+)\}([^>]*)>")


def test_every_component_that_can_be_handed_no_rows_says_what_to_show_then(zone):
    seen = set()
    for page in _all_pages():
        queries = page_queries(page)
        for component, before, query, after in COMPONENT.findall(_page_text(page)):
            assert query in queries, f"{page}: <{component}> reads {query}, which is no query"
            seen.add(query)
            if query in ALWAYS_A_ROW:
                continue
            attributes = before + after
            if component in ("RankedList", "BarList", "StatusList"):
                # Our own lists, whose `empty` is the sentence they show then.
                assert re.search(r' empty="[^"]+"', attributes), f"{page}: {component} {query}"
                continue
            assert "emptySet=pass" in attributes, f"{page}: <{component} data={{{query}}}>"
            assert re.search(r'emptyMessage="[^"]+"', attributes), f"{page}: {component} {query}"
        # A card's note reads its query's one row, and is empty with none.
        notes = set(re.findall(r" note=\{(\w+)\[0\]\?\.\w+\}", _page_text(page)))
        assert notes <= set(ALWAYS_A_ROW), page
        seen |= notes
        # No other setting than `pass`: `warn` and `error` are for a build that should stop.
        assert set(re.findall(r"emptySet=(\S+)", _page_text(page))) <= {"pass"}, page
    assert set(ALWAYS_A_ROW) <= seen

    # And those queries do give a row on a warehouse of one day with no play at all,
    # whichever period is picked.
    con = _site([], LAST_DAY, zone)
    for period in ("7d", "30d", "month", "12m", "all", "custom"):
        inputs = picked(period, month="2026-11", custom_from=LAST_DAY, custom_to=LAST_DAY)
        assert len(run_page_query(con, OVERVIEW, "period", inputs)) == 1, period
        assert len(run_page_query(con, OVERVIEW, "totals", inputs)) == 1, period
        assert len(run_page_query(con, OVERVIEW, "playlist_state", inputs)) == 1, period
    assert len(run_page_query(con, OVERVIEW, "months")) == 1
    assert len(run_page_query(con, DATA_HEALTH, "checks")) == 3
    # `notes` is the Charts page's: tests/test_dashboard_charts.py shows it always gives a
    # row, on every tab.
    assert "notes" not in page_queries(OVERVIEW) and "notes" in page_queries(CHARTS)
    # Five are the Habits page's alone: tests/test_dashboard_habits.py shows each always
    # gives one row, whichever period is picked.
    for name in ALWAYS_A_ROW[4:9]:
        assert name in page_queries(HABITS), name
        assert name not in page_queries(OVERVIEW) and name not in page_queries(CHARTS), name
    # The next three are the detail pages' alone: tests/test_dashboard_details.py shows
    # each gives one row whatever the address asks for, and with nothing to show.
    for name in ALWAYS_A_ROW[9:12]:
        assert any(name in page_queries(page) for page in DETAILS), name
        for page in (OVERVIEW, CHARTS, HABITS, DATA_HEALTH):
            assert name not in page_queries(page), f"{page}: {name}"
    # The next seven are the Data health page's alone: tests/test_dashboard_data_health.py
    # shows each gives one row whatever the warehouse and the results file hold.
    assert len(ALWAYS_A_ROW) == 20
    for name in ALWAYS_A_ROW[12:19]:
        assert name in page_queries(DATA_HEALTH), name
        for other in (OVERVIEW, CHARTS, HABITS, *DETAILS):
            assert name not in page_queries(other), f"{other}: {name}"
    # The last is the warning's, on every page, and it gives its one row here too.
    assert ALWAYS_A_ROW[19] == WARNING
    for page in _all_pages():
        assert len(run_page_query(con, page, WARNING)) == 1, page
    # A month the warehouse doesn't hold gives the current one: still a row.
    assert _one(con, "period", picked("1999-01"))["start_day"] == LAST_DAY


# The components of ours a page may use, and what draws each: dashboard/components/.
OUR_COMPONENTS = {
    "BackToCharts",
    "BarList",
    "Card",
    "Cover",
    "Header",
    "PeriodFilter",
    "RankedList",
    "Settled",
    "Status",
    "StatusList",
    "StatusTile",
}
# The two every page with a period has: the filter, and what holds its figures together.
PERIOD_COMPONENTS = {"PeriodFilter", "Settled"}
# What else of ours the two pages laid out like the Overview are made of.
OUR_PARTS = {CHARTS: {"Card", "RankedList"}, HABITS: {"Card", "BarList"}}
# What the detail pages are made of: the same parts, with the way back when there is nothing
# to show. A playlist's page has no starting places.
DETAIL_PARTS = {"BackToCharts", "Card", "Cover", "RankedList", "Settled"}
# And the Data health page: a status is an icon and its words, in a tile, a list or a line.
HEALTH_PARTS = {"Card", "Status", "StatusList", "StatusTile"}
# The one script a page may hold: the import of the function that reads the address, and
# nothing that runs. A detail page's reads an item and not a period.
IMPORT = "<script>\n\timport { stampAt } from '$lib/period.js';\n</script>\n"
ITEM_IMPORT = "<script>\n\timport { idAt } from '$lib/item.js';\n</script>\n"
# Script written into a page's markup: a handler such as `on:click={...}` or `onclick="..."`,
# or Svelte's other ways to hand an element a function or a variable.
HANDLER = re.compile(r"\son:?\w+=|\s(?:on|bind|use):\w+")


def test_only_our_cards_and_the_covers_are_written_by_hand():
    # Every other part of a page is one of Evidence's own components (ADR 0038). Every page is
    # laid out by hand, in our cards.
    assert {path.stem for path in (DASHBOARD / "components").glob("*.svelte")} == OUR_COMPONENTS
    for page in _all_pages():
        text = _page_text(page)
        with_a_period = page in (OVERVIEW, CHARTS, HABITS)
        assert text.count(IMPORT) == with_a_period, page
        assert text.count(ITEM_IMPORT) == (page in DETAILS), page
        text = text.replace(IMPORT, "").replace(ITEM_IMPORT, "")
        assert "<script" not in text and "<style" not in text, page
        assert HANDLER.findall(QUERY_BLOCK.sub("", text)) == [], page
        if page == OVERVIEW:
            # Its only loops are the new favourites, the days of each, and last year's three.
            # Its plain tags are boxes, words and links: nothing that runs or that asks for a
            # file.
            assert text.count("{#each") == 3
            assert "{@html" not in text
            markup = QUERY_BLOCK.sub("", text)
            assert set(re.findall(r"<([a-z]\w*)", markup)) == {"div", "span", "a", "b", "p"}
            # And they have these attributes and no other.
            tags = re.findall(r"<[a-z]\w*((?:\s+[\w:-]+=(?:\"[^\"]*\"|\{[^}]*\}))*)\s*>", markup)
            assert len(tags) == len(re.findall(r"<[a-z]", markup))
            names = {name for tag in tags for name in re.findall(r"([\w:-]+)=[\"{]", tag)}
            assert names == {"class", "style", "title", "href", "role"}
            # A name reaches the page as text, and an address only from a column that is a
            # link to one of the site's own pages.
            assert set(re.findall(r"href=(\S+?)>", markup)) == {
                "{top_songs[0].song_link}",
                "{top_songs[0].artist_link}",
                "{song.song_link}",
                "{song.artist_link}",
                "{item.name_link}",
                "{item.artist_link}",
            }
            continue
        used = {component for component, _ in TAG.findall(QUERY_BLOCK.sub("", text))}
        if page in OUR_PARTS:
            # Laid out in our cards, with boxes alone around them: no loop, no link of its own,
            # and nothing drawn as markup. The Habits page's two facts have a label each.
            assert used & OUR_COMPONENTS == PERIOD_COMPONENTS | OUR_PARTS[page], page
            assert "{#each" not in text and "{@html" not in text, page
            tags = re.findall(r"<[a-z][^>]*>", text)
            boxes = [tag for tag in tags if not re.fullmatch(r'<div class="[\w :.-]+">', tag)]
            assert boxes == (["<span>", "<div>"] * 2 if page == HABITS else []), page
            continue
        assert "{#each" not in text and "{@html" not in text, page
        if page in DETAILS:
            bars = {"BarList"} if page != "playlist.md" else set()
            assert used & OUR_COMPONENTS == DETAIL_PARTS | bars, page
            # Its plain tags are boxes, words and a link, with these attributes and no other.
            markup = QUERY_BLOCK.sub("", text)
            tags = {"div", "span", "p", "h2"} | ({"a"} if page == "song.md" else set())
            assert set(re.findall(r"<([a-z]\w*)", markup)) == tags, page
            plain = re.findall(r"<[a-z]\w*((?:\s+[\w:-]+=(?:\"[^\"]*\"|\{[^}]*\}))*)\s*>", markup)
            assert len(plain) == len(re.findall(r"<[a-z]", markup)), page
            names = {name for tag in plain for name in re.findall(r"([\w:-]+)=[\"{]", tag)}
            assert names == {"class", "role", "slot"} | ({"href"} if "a" in tags else set()), page
            # The one address written by hand is the song's artist's page, by ID.
            links = ["{figures[0].artist_link}"] if page == "song.md" else []
            assert re.findall(r"href=(\S+?)>", markup) == links, page
            continue
        assert page == DATA_HEALTH
        assert used & OUR_COMPONENTS == HEALTH_PARTS
        # Boxes alone around them, and the label over each of four sentences.
        tags = re.findall(r"<[a-z][^>]*>", QUERY_BLOCK.sub("", text))
        boxes = [tag for tag in tags if not re.fullmatch(r'<div class="[\w :.\[\]-]+">', tag)]
        assert boxes == ['<h3 class="sentence-title">'] * 4
    # No query of a page writes markup.
    for page in (CHARTS, *DETAILS):
        for name, sql in page_queries(page).items():
            assert re.findall(r"<[a-z][^>]*>", sql) == [], f"{page}: {name}"


# A count is shown as a whole number with separators, at any size. Left alone, Evidence
# picks a format from a column's own values: a big figure from 5,000 to 99,999 gains a
# decimal ("13,138.0"), and a table column or an axis is cut to thousands once its middle
# value reaches 5,000 ("6.00k"). The fake week is too small to show either, so the rule is
# held on the pages' text: every number a component or the cards show names its format.
# `num0` is Evidence's own for a whole number with separators, and `pct1` the share's.
COUNT_PAGES = (OVERVIEW, CHARTS, HABITS, DATA_HEALTH, *DETAILS)
# The components that draw numbers along an axis or in cells, and the setting that formats
# them. Another kind of chart is a problem until it is listed here with its own.
CHART_FORMAT = {"BarChart": "yFmt", "Chart": "yFmt", "Heatmap": "valueFmt"}
TAG = re.compile(r"<([A-Z]\w*)\b([^>]*)>")
WRITTEN_OUT = re.compile(r"\{([^{}#:/@][^{}]*)\}")


def _number_columns(con, page, inputs):
    """Each of a page's queries with the columns of it that are numbers."""
    queries = page_queries(page)
    numbers = {}
    for name in queries:
        columns = con.execute(
            f"describe select * from (\n{compiled(queries, name, inputs)}\n)"
        ).fetchall()
        numbers[name] = {column for column, kind, *_ in columns if _is_a_number(kind)}
    return numbers


def _setting(attributes, name):
    found = re.search(rf"\b{name}=(\S+)", attributes)
    return found.group(1).strip("{}") if found else None


def _numbers_shown(markup, numbers):
    """(every number a page's markup shows, those of them with no format).

    `markup` is the page without its queries and `numbers` its queries' number columns.
    """
    shown, bare = [], []

    def figure(what, format_given):
        shown.append(what)
        # A share is a part of a hundred, to one decimal. Every other number is whole.
        if format_given != ("pct1" if what.endswith((".share>", ".share}")) else "num0"):
            bare.append(what)

    table = None
    for component, attributes in TAG.findall(markup):
        query = _setting(attributes, "data")
        if component == "DataTable":
            table = query
        elif component == "Column":
            column = _setting(attributes, "id")
            if column in numbers[table]:
                figure(f"<Column {table}.{column}>", _setting(attributes, "fmt"))
        elif component == "Value":
            column = _setting(attributes, "column")
            if column in numbers[query]:
                figure(f"<Value {query}.{column}>", _setting(attributes, "fmt"))
        elif component == "BigValue":
            for column, setting in (("value", "fmt"), ("comparison", "comparisonFmt")):
                column = _setting(attributes, column)
                if column in numbers[query]:
                    figure(f"<BigValue {query}.{column}>", _setting(attributes, setting))
        elif component == "RankedList":
            # Our own list writes the plays, the rank unless a text column stands in for it,
            # and the share when it is handed one. What it writes them with is read from the
            # component itself, below.
            written = [column for column in ("rank", "plays") if column in numbers[query]]
            for column in written:
                figure(f"<RankedList {query}.{column}>", "num0")
            if share := _setting(attributes, "share"):
                figure(f"<RankedList {query}.{share}>", "pct1" if share == "share" else None)
            for name in ("above", "name", "detail"):
                if _setting(attributes, name) in numbers[query]:
                    figure(f"<RankedList {query}.{_setting(attributes, name)}>", None)
        elif component == "BarList":
            # Rows of our own too, whose plays and share the component writes.
            figure(f"<BarList {query}.plays>", "num0")
            figure(f"<BarList {query}.share>", "pct1")
        elif component == "StatusTile":
            # Ours: its figure is written by the component when it is a number, and its word
            # and its note as they are.
            if _setting(attributes, "value") in numbers[query]:
                figure(f"<StatusTile {query}.{_setting(attributes, 'value')}>", "num0")
            for name in ("state", "note"):
                if _setting(attributes, name) in numbers[query]:
                    figure(f"<StatusTile {query}.{_setting(attributes, name)}>", None)
        elif component == "StatusList":
            # Ours too: it writes its count, and each figure that has words beside it.
            facts = "".join(re.findall(r"facts=\{\{(.*?)\}\}", attributes))
            for column in [*re.findall(r"(\w+): ['\"]", facts), _setting(attributes, "count")]:
                if column in numbers[query]:
                    figure(f"<StatusList {query}.{column}>", "num0")
            for name in ("name", "detail", "status"):
                if _setting(attributes, name) in numbers[query]:
                    figure(f"<StatusList {query}.{_setting(attributes, name)}>", None)
        elif component == "Status" and query:
            if _setting(attributes, "column") in numbers[query]:
                figure(f"<Status {query}.{_setting(attributes, 'column')}>", None)
        elif component in CHART_FORMAT:
            figure(f"<{component} {query}>", _setting(attributes, CHART_FORMAT[component]))
        elif component == "ReferenceLine":
            # A line across a chart writes its value beside its label, and has no setting
            # that formats it: so it shows a number unless it hides the value.
            # The label is written as it is too, so it must be a text column.
            is_bare = _setting(attributes, "hideValue") != "true"
            if is_bare or _setting(attributes, "label") in numbers.get(query, ()):
                figure(f"<ReferenceLine {query}>", None)
        elif component == "Sparkline" and _setting(attributes, "interactive") == "false":
            # A small line that stands still has no axis, no label and no tooltip.
            continue
        elif query and component != "Dropdown":
            figure(f"<{component} {query}>", None)

    # What the cards write out themselves: `{song.plays}` is a number as the browser has
    # it, so Evidence's own `fmt` is called on it. A number inside a style, or
    # one that sets where a chart's scale ends, is not shown.
    each = {
        variable: re.match(r"\w+", source).group()
        for source, variable in re.findall(r"\{#each (.+?) as (\w+)(?: \([^)]*\))?\}", markup)
    }
    for found in WRITTEN_OUT.finditer(markup):
        expression = found.group(1)
        if re.search(r'(?:style="[^"]*| max=)$', markup[: found.start()].rsplit("\n", 1)[-1]):
            continue
        read = [
            (f"{variable}.{column}", each.get(variable), column)
            for variable, column in re.findall(r"\b(\w+)\.(\w+)\b", expression)
        ] + [
            (f"{query}[{row}].{column}", query, column)
            for query, row, column in re.findall(r"\b(\w+)\[(\d+)\]\??\.(\w+)\b", expression)
        ]
        for written, query, column in read:
            if column in numbers.get(query, ()):
                used = re.findall(rf"\bfmt\({re.escape(written)}, '(\w+)'\)", expression)
                figure(f"{{{written}}}", used[0] if used else None)
    return shown, bare


def test_every_number_a_page_shows_names_its_format():
    con = _site([Play(LAST_DAY)], LAST_DAY, "UTC")
    shown = {}
    # A detail page has no picker: its queries read the address, here one that names no ID.
    inputs = {**picked("all"), **asked()}
    for page in COUNT_PAGES:
        markup = QUERY_BLOCK.sub("", _page_text(page))
        shown[page], bare = _numbers_shown(markup, _number_columns(con, page, inputs))
        assert bare == [], page
    # What was looked at, so a rule that saw nothing does not pass: the Overview's five
    # totals twice over (with and without a comparison), the banner's plays, share, biggest
    # day and chart, a card's rank and plays, the plays of last year's three, and the rank
    # and the plays of its three lists.
    # The Charts
    # page's list, its chart, and the plays of its number ones.
    totals = [f"<BigValue totals.{name}>" for name, _ in FIVE_TOTALS]
    assert sorted(shown[OVERVIEW]) == sorted(
        [
            *totals,
            *totals,
            "{top_songs[0].plays}",
            "{number_one[0].share}",
            "{number_one[0].biggest_day_plays}",
            "<BarChart number_one_over_time>",
            "{song.rank}",
            "{song.plays}",
            "{item.plays}",
            *(
                f"<RankedList {table}.{column}>"
                for table in ("top_songs", "top_artists", "top_playlists")
                for column in ("rank", "plays")
            ),
        ]
    )
    assert shown[CHARTS] == [
        "<RankedList top.rank>",
        "<RankedList top.plays>",
        "<RankedList top.share>",
        "<Chart top_over_time>",
        "<RankedList number_ones.plays>",
    ]
    # The Habits page: the sessions and the skipped plays, each twice over as the totals
    # are, its two grids, the starting places' plays and share, and the lengths' sessions.
    # Its other figures (a length, plays per session, the skips' share, a comparison) are
    # text its queries have already put in the form they show.
    assert shown[HABITS] == [
        "<BigValue session_totals.sessions>",
        "<BigValue session_totals.sessions>",
        "<Heatmap listening_clock>",
        "<Heatmap year_days>",
        "<BarList starts.plays>",
        "<BarList starts.share>",
        "<BarChart session_lengths>",
        "<BigValue skips.skipped>",
        "<BigValue skips.skipped>",
    ]
    # The Data health page: the open gaps and the playlists with no name, the chart of
    # the runs, and each count in its lists. The line across the chart hides its value,
    # so it shows no number. Every other figure is text its queries have already written.
    assert shown[DATA_HEALTH] == [
        "<StatusTile gap_totals.open_gaps>",
        "<StatusTile nameless.no_name>",
        "<BarChart run_days>",
        "<StatusList short_days.runs>",
        "<StatusList short_days.expected>",
        "<StatusList short_days.missing>",
        "<StatusList result_counts.models_and_tests>",
        "<StatusList checks.from_the_sites_rows>",
        "<StatusList checks.in_the_marts>",
    ]
    assert "<ReferenceLine data={expected_line} y=runs hideValue=true />" in (
        _page_text(DATA_HEALTH)
    )
    # A detail page: the plays under its name, the chart of its months, its plays and its
    # different songs, the place and the plays of each list, and the plays and the share of the
    # starting places. Its rank, its share of all plays and its most played month are text its
    # queries have already put in the form they show.
    def of_a_list(name):
        return [f"<RankedList {name}.rank>", f"<RankedList {name}.plays>"]

    top = ["{chosen[0].plays}", "<BarChart months>", "<BigValue figures.plays>"]
    songs = "<BigValue figures.songs>"
    places = ["<BarList places.plays>", "<BarList places.share>"]
    for page, wanted in {
        "artist.md": [
            *top, songs, *of_a_list("songs"), *of_a_list("albums"), *places, *of_a_list("matches"),
        ],
        "song.md": [*top, *of_a_list("more"), *places, *of_a_list("matches")],
        "playlist.md": [*top, songs, *of_a_list("songs"), *of_a_list("matches")],
    }.items():
        assert sorted(shown[page]) == sorted(wanted), page
    # The components: the list writes a row's rank, plays and share with their format, and no other
    # component of ours is handed a number to write.
    for component in sorted((DASHBOARD / "components").glob("*.svelte")):
        markup = component.read_text(encoding="utf-8").rsplit("</script>", 1)[1]
        shown_by_it, bare = _numbers_shown(markup, {"loaded": {"rank", "plays", "share"}})
        assert bare == [], component.name
        assert shown_by_it == (
            {
                "RankedList": ["{row.rank}", "{row.plays}"],
                "BarList": ["{row.plays}", "{row.share}"],
            }.get(component.stem, [])
        ), component.name
        if component.stem == "RankedList":
            # The share's column is named by the page, so it is read by its prop.
            assert markup.count("row[share]") == markup.count("fmt(row[share], 'pct1')") == 1
        if component.stem == "StatusList":
            # So are the figures and the count here. A fact can be text, which is left as it is.
            # The count is read once more, to pick the word a screen reader hears.
            assert markup.count("row[count]") == 2
            assert markup.count("fmt(row[count], 'num0')") == 1
            assert markup.count("{row[count] === 1 ? ") == 1
            assert markup.count("row[column]") == markup.count("written(row[column])") == 1
        if component.stem == "StatusTile":
            assert markup.count("[value]") == markup.count("written(loaded[0]?.[value])") == 1
    # What both write a figure with: a number whole, with separators, and text as it is.
    for name in ("StatusList", "StatusTile"):
        script = (DASHBOARD / "components" / f"{name}.svelte").read_text(encoding="utf-8")
        assert (
            "\tconst written = (value) => "
            "(typeof value === 'number' ? fmt(value, 'num0') : value);\n"
        ) in script, name
    # One format is not `num0`: the share, to one decimal.
    formats = {
        page: re.findall(r"\b\w*[fF]mt=(\S+)", QUERY_BLOCK.sub("", _page_text(page)))
        for page in COUNT_PAGES
    }
    assert set(formats[OVERVIEW]) == {"num0"}
    assert formats[CHARTS] == ["num0"]
    assert formats[HABITS] == ["num0"] * 7
    # The Data health page's chart names the format of its bars' labels too.
    assert formats[DATA_HEALTH] == ["num0"] * 2
    assert " yFmt=num0 " in _page_text(DATA_HEALTH) and " labelFmt=num0 " in _page_text(DATA_HEALTH)
    assert formats["artist.md"] == formats["playlist.md"] == ["num0"] * 3
    assert formats["song.md"] == ["num0"] * 2


@pytest.mark.parametrize(
    ("markup", "bare"),
    [
        ('<BigValue data={top} value=plays title="Plays" />', ["<BigValue top.plays>"]),
        ("<BigValue data={top} value=plays fmt=num0 comparison=rank />", ["<BigValue top.rank>"]),
        ("<Value data={top} column=plays />", ["<Value top.plays>"]),
        ("<DataTable data={top}>\n<Column id=plays />\n</DataTable>", ["<Column top.plays>"]),
        # A format that keeps a decimal, or cuts to thousands, is not one of the two.
        ("<DataTable data={top}>\n<Column id=plays fmt=num1 />\n", ["<Column top.plays>"]),
        ("<DataTable data={top}>\n<Column id=plays fmt=num0k />\n", ["<Column top.plays>"]),
        # Each number has its own of the two: a count is no share, and a share no count.
        ("<DataTable data={top}>\n<Column id=plays fmt=pct1 />\n", ["<Column top.plays>"]),
        ("<b>{fmt(top[0].share, 'num0')}</b>", ["{top[0].share}"]),
        ("<BarChart data={top} x=name y=plays />", ["<BarChart top>"]),
        ("<Chart data={top} x=name y=plays>", ["<Chart top>"]),
        ("<Sparkline data={top} />", ["<Sparkline top>"]),
        ("<Heatmap data={top} x=name y=name value=plays />", ["<Heatmap top>"]),
        # A chart the rule has no setting for is refused, format or not.
        ("<AreaChart data={top} x=name y=plays yFmt=num0 />", ["<AreaChart top>"]),
        # A line across a chart shows its value unless it hides it.
        ("<ReferenceLine data={top} y=plays label=name />", ["<ReferenceLine top>"]),
        ("<ReferenceLine data={top} y=plays hideValue=false />", ["<ReferenceLine top>"]),
        # A label that is a number column is a bare number, though the value is hidden.
        (
            "<ReferenceLine data={top} y=plays label=plays hideValue=true />",
            ["<ReferenceLine top>"],
        ),
        ("{#each top as row}\n<b>{row.plays}</b>\n{/each}", ["{row.plays}"]),
        ("{#each top as row}\n<b title={row.plays}></b>\n{/each}", ["{row.plays}"]),
        ("{#each top as row}\n<b>{fmt(row.plays, 'num1')}</b>\n{/each}", ["{row.plays}"]),
        ("{#each top.filter((row) => row.rank < 3) as row}\n#{row.rank}\n{/each}", ["{row.rank}"]),
        ("<b>{top[0].plays}</b>", ["{top[0].plays}"]),
        ("<b>{fmt(top[0].plays, 'num1')}</b>", ["{top[0].plays}"]),
        ("{#each top as row (row[id])}\n<b>{row.plays}</b>\n{/each}", ["{row.plays}"]),
        # Our list writes the share it is handed as one, and a name as it is.
        ("<RankedList data={top} name=name share=plays />", ["<RankedList top.plays>"]),
        ("<RankedList data={top} name=plays />", ["<RankedList top.plays>"]),
    ],
)
def test_a_number_shown_with_no_format_is_caught(markup, bare):
    assert _numbers_shown(markup, {"top": {"plays", "rank", "share"}})[1] == bare


@pytest.mark.parametrize(
    "markup",
    [
        '<BigValue data={top} value=plays title="Plays" fmt=num0 comparison=name />',
        "<Value data={top} column=name />",
        "<DataTable data={top}>\n<Column id=name />\n<Column id=plays fmt=num0 />\n</DataTable>",
        "<DataTable data={top}>\n<Column id=share fmt=pct1 />\n</DataTable>",
        "<b>{fmt(top[0].share, 'pct1')}</b>",
        "<BarChart data={top} x=name y=plays yFmt=num0 />",
        "<Heatmap data={top} x=name y=name value=plays valueFmt=num0 />",
        "<ReferenceLine data={top} y=plays label=name hideValue=true />",
        "<Dropdown data={top} name=month value=name />",
        "{#each top as row}\n<b>{fmt(row.plays, 'num0')}</b> {row.name}\n{/each}",
        # A number in a style is a size, and one in a condition is not written out.
        '{#each top as row}\n<div style="height: {row.plays}%" title={row.name}></div>\n{/each}',
        "{#each top as row}\n{#if row.plays === null}\nNone\n{/if}\n{/each}",
    ],
)
def test_a_number_shown_with_its_format_and_a_text_are_let_through(markup):
    assert _numbers_shown(markup, {"top": {"plays", "rank", "share"}})[1] == []


def test_a_change_of_a_thousand_percent_has_its_thousands_separated(zone):
    # One play in the 7 days before and 15 in the last 7: 14 more, which is 1,400% of one.
    plays = [Play("2026-10-31"), *[Play(LAST_DAY)] * 15]
    totals = _one(_site(plays, LAST_DAY, zone, first_day="2026-10-01"), "totals", picked("7d"))
    assert (totals["plays"], totals["plays_change"]) == (15, "▲ 1,400% vs the 7 days before")


def test_a_figure_in_one_of_the_overviews_sentences_has_its_thousands_separated():
    # A number a query glues into a sentence is text when the page has it, so the query
    # writes the separators: DuckDB's `format('{:,}', ...)`. tests/dashboard_pages.py says
    # what these plays are: a period of 1,201 days, 2,604 plays against 1,103 before, and
    # a new song with 1,500 plays on its first day. One zone: the crafted warehouse takes
    # seconds to make, and the tests of the period hold its days under all three.
    con = _site(thousands_of_plays(), THOUSANDS_LAST_DAY, "UTC", first_day=THOUSANDS_FIRST_DAY)
    inputs = thousands_picked()
    assert _one(con, "period", inputs)["compared_with"] == "the 1,201 days before"
    totals = _one(con, "totals", inputs)
    assert (totals["plays"], totals["plays_change"]) == (
        2604,
        "▲ 136% vs the 1,201 days before",
    )
    card = _one(con, "new_favourites", inputs)
    assert (card["song"], card["rank"], card["plays"]) == ("Fresh", 1, 1500)
    first_day, *rest = run_page_query(con, OVERVIEW, "new_favourite_days", inputs)
    assert first_day["title"] == "Day 1: 1,500 plays"
    assert len(rest) == 13
    # And no other text of the page's queries holds a bare run of four digits.
    assert bare_figures(con, OVERVIEW, inputs) == []


# Five real builds, with Evidence itself, on crafted warehouses. They need Node and the
# installed packages (`make dashboard-build` installs them), so they run on the laptop and
# are skipped in CI's unit tests, which have neither. CI's `dashboard` job builds the site
# from the default fake data. `strict_build` is in tests/dashboard_pages.py, where the
# Charts page's real builds find it too.


# Nothing was played in the 30 days before 8 November 2026, no play says where it was
# started from, and the one song's 8 plays are spread over a month.
QUIET_PLAYS = [Play(f"2026-0{month}-01", "song-a") for month in range(1, 9)]


@needs_node
def test_the_strict_build_passes_on_a_period_with_no_plays_at_all(tmp_path):
    result, build = strict_build(tmp_path, QUIET_PLAYS, LAST_DAY)

    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    # No query of either page failed: the build printed no line that says one did.
    assert QUERY_FAILED not in result.stdout + result.stderr
    overview = built_text(build)
    # The page as it first loads: the month of the last day, with zeros and each empty state.
    # A chart is drawn in the browser, so the built file holds one only when it is empty.
    assert "Data to 8 November 2026 Overview" in overview
    assert "Showing 1 to 8 Nov 2026" in overview
    for total in ("Plays", "Different songs", "Different artists", "Songs new to me", "Sessions"):
        assert f"{total} 0 Same as 1 to 8 Oct 2026" in overview, total
    assert "No song first played in this period reached 3 plays in its first 14 days." in overview
    assert overview.count("No plays in this period.") == 2
    assert "Top playlists No playlist figures yet." in overview
    # No song was played, so none is the most played one.
    assert "Most played song" not in overview and "New to you" not in overview
    # The warehouse holds no day of last November, so there is nothing to say of it.
    assert "This time last year" not in overview
    # And no list has a title over numbers that are not there.
    assert "Top songs No plays in this period." in overview
    assert "Top artists No plays in this period." in overview
    # The explanations are a closed section: its title is there and what it holds is not.
    assert "How this is counted" in overview
    assert "A featured artist gets no play" not in overview
    # The Data health page is built too.
    health = built_text(build, "data-health").replace("&#39;", "'")
    assert "Data to 8 November 2026 Data health" in health
    # What its check proves is in the closed section, like every page's explanations.
    assert "How this is counted" in health
    for sentence in WHAT_THE_CHECK_PROVES:
        assert sentence not in health, sentence
    assert "Can the other pages be trusted?" not in health


@needs_node
def test_the_strict_build_draws_the_new_favourites_cards_and_the_playlists(tmp_path):
    # The page as it first loads is on the month of the last day, so all of it is in November.
    last_day = "2026-11-28"
    plays = [
        # Two plays a year earlier, from ten days into that November.
        *[Play("2025-11-10", "song-then")] * 2,
        # An older play, from before any play said where it was started from.
        Play("2026-11-01", "song-old"),
        # Found 20 days before the last day: its two weeks are over.
        *[Play("2026-11-08", "song-done", playlist="road-trip")] * 9,
        # Found 3 days before the last day, and already at 3: two that day and one the next.
        *[Play("2026-11-25", "song-fresh", playlist="made-by-spotify")] * 2,
        Play("2026-11-26", "song-fresh", playlist="made-by-spotify"),
        *[Play("2026-11-26", "song-two")] * 2,
    ]
    # Two names a browser would read as markup, and an address that would end the style it
    # is put in.
    result, build = strict_build(
        tmp_path,
        plays,
        last_day,
        playlists={"road-trip": "Road trip", "made-by-spotify": None},
        playlist_owners={"road-trip": "<i>Me</i>"},
        track_names={"song-two": "<b>Two</b> \"&'", "song-then": "<u>Then</u>"},
        artist_names={"song-then-artist": "<s>Them</s>"},
        album_names={"song-then-album": "<q>Those</q>"},
        covers={"song-two-album": "https://covers.example/a (1)'\"<x>\\5.jpg?a=1&b=2"},
    )

    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    overview = built_text(build)
    cards = overview.split("New favourites", 1)[1].split("Top songs")[0]
    # Each with its cover's initials, which lie behind the image.
    assert "SD Song Done Song Done Artist #1 9 plays in its first two weeks" in cards
    assert "SF Song Fresh Song Fresh Artist #2 3 plays in its first 4 days" in cards
    assert cards.count("Still counting") == 1
    assert "Two" not in cards
    # The banner is the first of the top songs, and the lists' rows are in the file.
    assert (
        "SD Most played song Song Done Song Done Artist 9 plays in this period "
        "Share of plays 60.0% Biggest day 8 Nov 2026 · 9 plays "
        "First played 8 Nov 2026 New to you This song's plays per day"
    ) in overview.replace("&#39;", "'")
    assert "Top songs Plays 1 SD Song Done Song Done Artist 9 plays 2 SF Song Fresh" in overview
    assert "Top playlists Plays 1 " in overview
    assert "Top artists Plays 1 SA Song Done Artist 9 plays" in overview.replace(
        "SD Song Done A", "SA Song Done A", 1
    )
    assert "First played 8 Nov 2026" in cards and "First played 25 Nov 2026" in cards
    # The dot stands between two spaces, and not against the year. The built file has it
    # so either way. The browser then draws the card again from the page's script, where
    # a space that opens an {#if} is dropped, and "2026· Still counting" is what shows.
    # So the script must hold the dot with both its spaces.
    assert "First played 25 Nov 2026 · Still counting" in cards
    scripts = [
        script.read_text(encoding="utf-8")
        for script in sorted((build / "_app").rglob("*.js"))
        if "Still counting" in script.read_text(encoding="utf-8")
    ]
    assert scripts
    for script in scripts:
        assert '" · "' in script
        assert '"· "' not in script
    # Each bar says its day and its plays when pointed at: "1 play", never "1 plays".
    html = (build / "index.html").read_text(encoding="utf-8")
    bars = re.findall(r'title="(Day \d+: [^"]*)"', html)
    assert len(bars) == 28
    assert bars[14:] == [
        "Day 1: 2 plays",
        "Day 2: 1 play",
        "Day 3: 0 plays",
        "Day 4: 0 plays",
        *[f"Day {day}: still to come" for day in range(5, 15)],
    ]
    # Every cover opens its album or playlist, holds no image element, and has the image's
    # address in its style with nothing in it that could end it there.
    covers = re.findall(r'<a class="cover[^"]*" (.*?)</a>', html, re.DOTALL)
    assert len(covers) == 1 + 2 + 3 + 4 + 4 + 2
    for cover in covers:
        assert re.match(r'href="https://open\.spotify\.com/(album|playlist)/[\w-]+" ', cover), cover
        assert "<img" not in cover
    assert html.count("<img ") == 1  # Spotify's logo, under the page.
    (written,) = set(re.findall(r"background-image: ?url\('([^']*covers\.example/a[^']*)'\)", html))
    assert written.replace("&amp;", "&") == (
        "https://covers.example/a%20%281%29%27%22%3Cx%3E%5C5.jpg?a=1&b=2"
    )
    # A name is text wherever it is written, its cover's label included.
    in_the_page = html.split("<article", 1)[1].split("</article>", 1)[0]
    assert "<b>Two" not in in_the_page and "<i>Me" not in in_the_page
    assert "&lt;b>Two&lt;/b>" in in_the_page and "&lt;i>Me&lt;/i>" in in_the_page
    # Last year's card, between the new favourites and the lists. Its three names are text,
    # and the album's has no page to open. It is read as a browser reads it: each name is in
    # a title too, where its ">" would end a tag for `built_text`.
    words = []
    reader = HTMLParser()
    reader.handle_data = words.append
    reader.feed(in_the_page)
    said = " ".join(" ".join(words).split())
    assert said.split("This time last year ")[1].split(" Top songs ")[0] == (
        "10 to 30 Nov 2025 "
        "U <u>Then</u> Song · <s>Them</s> 2 plays "
        "S <s>Them</s> Artist 2 plays "
        "Q <q>Those</q> Album 2 plays"
    )
    for tag in ("<u>", "<s>", "<q>"):
        assert tag not in in_the_page, tag
    assert '<a href="/song/?id=song-then">' in in_the_page
    assert in_the_page.count('<a href="/artist/?id=song-then-artist">') == 2
    # The note beside the playlists says since when they count:
    # the period starts before the first play that says where it was started from.
    assert (
        "Counted since the first play that says where it was started from, on 8 Nov 2026. "
        "Older plays don't say which playlist they came from."
    ) in overview.replace("&#39;", "'")


@needs_node
def test_the_strict_build_fails_when_a_component_has_no_rows_and_no_empty_state(tmp_path):
    # The same quiet warehouse, with the empty state of the Habits page's lengths taken away.
    def without_the_empty_state(page):
        (chart,) = re.findall(r"<BarChart data=\{session_lengths\} [^>]*>", page)
        assert " emptySet=pass" in chart
        return page.replace(chart, chart.replace(" emptySet=pass", ""))

    result, build = strict_build(
        tmp_path, QUIET_PLAYS, LAST_DAY, change_page=without_the_empty_state, page=HABITS
    )

    assert result.returncode != 0
    assert not (build / "index.html").exists()


# One play, started from a playlist, so every page has something to show: the Overview,
# and a detail page for the artist, the song and the playlist.
WARNED_PLAYS = [Play(LAST_DAY, "song-a", playlist="mine")]


def _alerts(build, route):
    """Each alert a built page holds, as (its text, the addresses it links to)."""
    html = (build / route / "index.html").read_text(encoding="utf-8")
    found = re.findall(r'<div class="alert [^"]*" role="alert">(.*?)</div></div>', html, re.DOTALL)
    return [
        (
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", alert)).strip(),
            re.findall(r'<a href="([^"]*)"', alert),
        )
        for alert in found
    ]


@needs_node
def test_a_real_build_after_a_dbt_build_with_a_failure_warns_on_every_page(tmp_path):
    def one_failed(path):
        write_results(
            path,
            {
                "model.backtrack.fct_plays": "success",
                "test.backtrack.unique_plays.abc": "pass",
                "test.backtrack.not_null_plays.abc": "fail",
            },
        )

    result, build = strict_build(
        tmp_path, WARNED_PLAYS, LAST_DAY, playlists={"mine": "Mine"}, results=one_failed
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert QUERY_FAILED not in result.stdout + result.stderr
    said = WARNING_SAYS.format("1 of its 3 models and tests failed.")
    for page, route in ROUTES.items():
        # One alert, with the icon, the words and what failed, and its link to Data health.
        assert _alerts(build, route) == [(said, ["/data-health/"])], page
        # It is the first thing under the header and the page's title, above every figure.
        text = built_text(build, route)
        assert text.count(said) == 1, page
        (title,) = re.findall(r"^title: (.+)$", _page_text(page), re.MULTILINE)
        assert f"Data to 8 November 2026 {title} {said}" in text, page
    # Each detail page was built with an item to show: the alert is there above it.
    assert f"{said} SA Song Song A Song A Artist · " in built_text(build, "song")
    assert f"{said} SA Artist Song A Artist " in built_text(build, "artist")
    assert f"{said} M Playlist Mine " in built_text(build, "playlist")


@needs_node
def test_a_real_build_after_a_dbt_build_with_no_failure_warns_on_no_page(tmp_path):
    def one_warned(path):
        write_results(
            path,
            {
                "model.backtrack.fct_plays": "success",
                "test.backtrack.unique_plays.abc": "pass",
                "test.backtrack.not_null_plays.abc": "warn",
            },
        )

    result, build = strict_build(
        tmp_path, WARNED_PLAYS, LAST_DAY, playlists={"mine": "Mine"}, results=one_warned
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert QUERY_FAILED not in result.stdout + result.stderr
    for page, route in ROUTES.items():
        assert _alerts(build, route) == [], page
        text = built_text(build, route)
        assert "The last dbt build failed" not in text, page
        assert "Data to 8 November 2026" in text, page
        # The frame round it is ours. The build passes without it, in Evidence's own look.
        html = (build / route / "index.html").read_text(encoding="utf-8")
        assert frame_problems(html, route, "8 November 2026") == [], page
        # The one outside address on the page is a cover's link: no font, script or style
        # comes from another server, and no image but a cover's, which is in its style.
        asked_for = re.findall(r'<(?:script|link|img|iframe)\b[^>]*?(?:src|href)="([^"]*)"', html)
        assert [address for address in asked_for if re.match(r"(https?:)?//", address)] == [], page
    assert (build / "spotify-logo.svg").is_file()
    # The Data health page says of the same build that it passed and that one warned.
    assert "passed: no model or test failed, and 1 warned." in built_text(build, "data-health")


@needs_node
def test_a_mistake_in_the_warnings_query_is_named_by_the_build_for_every_page(tmp_path):
    # The build that passed draws no warning, so nothing but the `{#if}` reads the query.
    # A mistake in it must still be caught: Evidence prints the line `make dashboard-build`
    # looks for, and the Makefile then writes no site (tests/test_dashboard_make.py). The
    # line names the query and not its page, so each page's copy gets a mistake of its own:
    # a column named after the page.
    good = "        count(*) filter (where outcome = 'failed') as failed\n"

    def planted(text):
        (title,) = re.findall(r"^title: (.+)$", text, re.MULTILINE)
        column = "outcome_" + title.lower().replace(" ", "_")
        assert text.count(good) == 1
        return text.replace(good, good.replace("outcome", column))

    result, _ = strict_build(
        tmp_path,
        WARNED_PLAYS,
        LAST_DAY,
        playlists={"mine": "Mine"},
        change_page=planted,
        page=sorted(ROUTES),
    )

    printed = result.stdout + result.stderr
    failed = {
        column
        for line in printed.splitlines()
        if line.startswith(f"{WARNING} | {QUERY_FAILED}")
        for column in re.findall(r'Referenced column "(outcome_\w+)" not found', line)
    }
    assert failed == {
        "outcome_overview",
        "outcome_charts",
        "outcome_habits",
        "outcome_data_health",
        "outcome_artist",
        "outcome_song",
        "outcome_playlist",
    }, printed[-3000:]


@needs_node
def test_a_header_query_that_fails_stops_the_build_and_leaves_no_page(tmp_path):
    # The layout runs the header's query itself, so no component stands between a mistake in
    # it and the build. tests/test_dashboard_look.py holds the query with no Node.
    def with_a_column_that_is_not_there(layout):
        assert layout.count("'select last_day_long from backtrack.freshness'") == 1
        return layout.replace("select last_day_long from", "select last_day_longg from")

    result, build = strict_build(
        tmp_path,
        QUIET_PLAYS,
        LAST_DAY,
        change_page=with_a_column_that_is_not_there,
        page="+layout.svelte",
    )

    assert result.returncode != 0
    # Evidence's words for it, which don't name the query.
    assert "Internal Error | / " in result.stdout + result.stderr
    assert not list(build.rglob("*.html"))


@needs_node
def test_evidences_strict_build_passes_a_query_that_fails_behind_a_table(tmp_path):
    """Why `make dashboard-build` reads the build's output and does not trust its exit.

    Evidence's strict build stops for a component that shows an error: an empty one with
    no empty state (the test above), or a `<Value>` whose query failed. A query that fails
    behind a table, a list of ours, a chart, a big value, a dropdown or an `{#each}` only
    draws an error box: Evidence exits 0 and writes the site. All it does is print a line
    that names the query, with the marker the Makefile looks for. The marker is read out of
    the Makefile here, so if Evidence ever words the line another way this test fails, and not the
    Makefile's check quietly.
    """

    def with_a_column_that_is_not_there(page):
        # The top artists query, which only our own list reads.
        column = "    '/artist/?id=' || url_encode(ranked.artist_id) as artist_link,\n"
        before, query = page.split("```sql top_artists\n", 1)
        assert query.split("\n```\n", 1)[0].count(column) == 1
        return before + "```sql top_artists\n" + query.replace(column, column.replace(
            "ranked.artist_id", "ranked.artist_idd"), 1)

    result, build = strict_build(
        tmp_path, QUIET_PLAYS, LAST_DAY, change_page=with_a_column_that_is_not_there
    )

    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert (build / "index.html").is_file()
    printed = (result.stdout + result.stderr).splitlines()
    named = [line for line in printed if QUERY_FAILED in line]
    assert named and all("top_artists" in line for line in named), printed[-40:]


@needs_node
def test_evidences_strict_build_fails_when_a_query_a_value_reads_fails(tmp_path):
    """The other half of what the docs say of the strict build: a `<Value>` stops it.

    The same kind of fault as in the test above, a column that is not there, planted in
    the period query. A `<Value>` reads that query (the "Showing ..." line), and a `<Value>`
    whose query failed shows an error, which the strict build does stop for: Evidence
    itself exits non-zero and writes no page.
    """

    def with_a_column_that_is_not_there(page):
        # The last select of the period query.
        grain = "    case when days <= 92 then 'day' else 'month' end as grain,\n"
        assert page.count(grain) == 1
        assert "<Value data={period} column=range_label />" in page
        return page.replace(grain, grain.replace("when days <=", "when days_held <="))

    result, build = strict_build(
        tmp_path, QUIET_PLAYS, LAST_DAY, change_page=with_a_column_that_is_not_there
    )

    assert result.returncode != 0
    assert not (build / "index.html").exists()
    # Evidence names the query here too, on a line with the same marker.
    printed = (result.stdout + result.stderr).splitlines()
    assert [line for line in printed if QUERY_FAILED in line and "period" in line], printed[-40:]
