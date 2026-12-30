"""What the dashboard's Charts page counts.

As in tests/test_dashboard_pages.py, each test makes a small warehouse of plays whose
answer is worked out by hand, runs the source queries on it, then runs the page's own
queries with the pickers' values filled in: the period, the grain and the tab. Every test
that involves a day runs under three session time zones.

None of this needs Node. The real builds at the end do, and are skipped without it.
"""

import datetime
import os
import random
import re
import shutil
import time
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path

import duckdb
import pytest
from dashboard_pages import (
    PAGES,
    QUERY_FAILED,
    THOUSANDS_FIRST_DAY,
    THOUSANDS_LAST_DAY,
    ZONES,
    Play,
    bare_figures,
    build_site,
    built_text,
    compiled,
    crafted_warehouse,
    load_sources,
    needs_node,
    page_queries,
    picked,
    run_page_query,
    source_queries,
    strict_build,
    thousands_of_plays,
    thousands_picked,
)
from test_dashboard import PAGES_WITH_COVERS, Table, _reads

CHARTS = "charts.md"
OVERVIEW = "index.md"
TABS = ["songs", "artists", "albums", "playlists"]
PERIODS = ["7d", "30d", "month", "12m", "all", "custom"]


@pytest.fixture(params=ZONES)
def zone(request):
    return request.param


def _site(plays, last_day, zone, **more):
    """The source queries' rows for a crafted warehouse, ready for a page query."""
    return load_sources(crafted_warehouse(plays, last_day, time_zone=zone, **more))


def _rows(con, table):
    return con.execute(f"select * from backtrack.{table} order by all").fetchall()


def _columns(con, table):
    return [column for column, *_ in con.execute(f"describe backtrack.{table}").fetchall()]


# The source queries the Charts page added or widened.


def test_a_plays_album_is_its_tracks_album_and_not_the_plays_own(zone):
    # The crafted fct_plays has no album on any play, as a play only the export has would
    # have none of its own. dim_track says which album a track is on.
    plays = [
        Play("2026-11-07", "song-a"),
        Play("2026-11-08", "song-b"),
        Play("2026-11-08", "song-with-no-album"),
    ]
    con = _site(
        plays,
        "2026-11-08",
        zone,
        albums={"song-a": "shared", "song-b": "shared", "song-with-no-album": None},
    )

    assert con.execute("select count(album_id) from marts.fct_plays").fetchall() == [(0,)]
    assert con.execute(
        "select date_nz, track_id, album_id from backtrack.plays order by all"
    ).fetchall() == [
        ("2026-11-07", "song-a", "shared"),
        ("2026-11-08", "song-b", "shared"),
        ("2026-11-08", "song-with-no-album", None),
    ]


def test_the_albums_query_has_each_album_once_with_its_cover_and_primary_artist(zone):
    plays = [
        Play("2026-11-07", "song-a"),
        Play("2026-11-08", "song-b"),
        Play("2026-11-08", "song-c"),
    ]
    con = _site(
        plays,
        "2026-11-08",
        zone,
        albums={"song-a": "duet", "song-b": "duet", "song-c": "plain"},
        album_names={"duet": "The Duet"},
        album_artists={"duet": ["lead", "guest"], "plain": []},
        covers={"plain": None},
    )

    assert _columns(con, "albums") == [
        "album_id",
        "album_name",
        "artist_id",
        "artist_name",
        "image_url",
    ]
    assert _rows(con, "albums") == [
        # Two artists are credited: one row all the same, under the first, by ID and by name.
        ("duet", "The Duet", "lead", "Lead", "https://covers.example/duet.jpg"),
        # An album with no artist and no image is still an album.
        ("plain", "Plain", None, None, None),
    ]
    tables, refused = _reads(source_queries()["albums"])
    assert refused == []
    assert set(tables) == {
        Table("", "marts", "dim_album"),
        Table("", "marts", "bridge_album_artist"),
        Table("", "marts", "dim_artist"),
    }


def test_the_playlists_query_carries_each_playlists_owner_and_cover(zone):
    plays = [
        Play("2026-11-07", "song-a", playlist="mine"),
        Play("2026-11-08", "song-a", playlist="theirs"),
    ]
    con = _site(
        plays,
        "2026-11-08",
        zone,
        playlists={"mine": "Mine", "theirs": None},
        playlist_owners={"mine": "Fake Listener"},
        covers={"mine": "https://covers.example/mine.jpg"},
    )

    assert _columns(con, "playlists") == [
        "playlist_id",
        "playlist_name",
        "has_name",
        "owner_name",
        "image_url",
    ]
    assert _rows(con, "playlists") == [
        ("mine", "Mine", True, "Fake Listener", "https://covers.example/mine.jpg"),
        # A playlist Spotify made has no name, no owner and no cover the sync could read.
        ("theirs", "Spotify-made playlist", False, None, None),
    ]


def test_the_monthly_top_query_is_the_marts_rank_one_rows_ties_and_all(zone):
    plays = [
        # October: song-b twice, song-a once and a skipped play that counts for nothing.
        Play("2026-10-30", "song-a"),
        Play("2026-10-31", "song-b"),
        Play("2026-10-31", "song-b"),
        Play("2026-10-31", "song-a", counted=False, skipped=True),
        # November: both once, so the mart gives both rank 1.
        Play("2026-11-01", "song-a"),
        Play("2026-11-02", "song-b"),
    ]
    con = _site(plays, "2026-11-08", zone)

    assert _columns(con, "monthly_top") == ["year_month", "track_id", "plays"]
    assert _rows(con, "monthly_top") == [
        ("2026-10", "song-b", 2),
        ("2026-11", "song-a", 1),
        ("2026-11", "song-b", 1),
    ]
    assert con.execute(
        "select year_month, track_id, plays from marts.mart_monthly_top where rank = 1 "
        "order by all"
    ).fetchall() == _rows(con, "monthly_top")
    # The mart is the only table it reads: the ranking is dbt's, not the source query's.
    tables, refused = _reads(source_queries()["monthly_top"])
    assert (set(tables), refused) == ({Table("", "marts", "mart_monthly_top")}, [])
    assert "rank = 1" in source_queries()["monthly_top"]


def test_the_new_source_queries_give_a_row_on_a_warehouse_with_nothing_to_show(zone):
    # Evidence saves a source query with no rows as a file the pages can't read. A
    # warehouse whose one play was skipped and has no album has no album and no number one.
    con = _site(
        [Play("2026-11-08", counted=False, skipped=True)],
        "2026-11-08",
        zone,
        albums={"song-a": None},
    )

    assert _rows(con, "albums") == [(None, None, None, None, None)]
    assert _rows(con, "monthly_top") == [(None, None, None)]
    assert _rows(con, "playlists") == [(None, None, None, None, None)]


# The page's own queries. 8 November 2026 is a Sunday: the last 7 days are 2 to 8 November
# and the 7 days before them 26 October to 1 November. The warehouse starts on 1 October,
# so those 7 days before are all held and the 30 days before the last 30 are not.
LAST_DAY = "2026-11-08"
CHART_PLAYS = [
    # The first play that says where it was started from: 20 October is the first sync day.
    Play("2026-10-20", "echo", context="album"),
    # The 7 days before: Echo 3, Anthem 2, Chant 1 and Drone 1.
    Play("2026-10-26", "echo"),
    Play("2026-10-26", "echo"),
    Play("2026-10-28", "echo"),
    Play("2026-10-28", "anthem"),
    Play("2026-10-30", "anthem"),
    Play("2026-10-30", "chant", playlist="road-trip"),
    Play("2026-11-01", "drone"),
    # The last 7 days: Drone 4, Anthem 3, Ballad 2, Chant 2 and Echo 1. 12 plays count, and
    # a fourth play of Anthem was skipped.
    Play("2026-11-02", "drone"),
    Play("2026-11-02", "drone"),
    Play("2026-11-02", "anthem", playlist="road-trip"),
    Play("2026-11-03", "anthem", counted=False, skipped=True),
    Play("2026-11-03", "ballad"),
    Play("2026-11-04", "chant", playlist="road-trip"),
    Play("2026-11-04", "chant", playlist="road-trip"),
    Play("2026-11-05", "anthem", playlist="mix"),
    Play("2026-11-05", "drone", playlist="mix"),
    Play("2026-11-06", "ballad"),
    Play("2026-11-07", "echo"),
    Play("2026-11-07", "drone"),
    Play("2026-11-08", "anthem"),
]
CHART_SITE = {
    "first_day": "2026-10-01",
    # Anthem is Ada's with Guest featured. Drone has no artist and no album yet, as a track
    # only the export has. Guest is the primary artist of Echo alone.
    "artists": {
        "anthem": ["ada", "guest"],
        "ballad": ["ada"],
        "chant": ["bo"],
        "drone": [],
        "echo": ["guest"],
    },
    "albums": {
        "anthem": "debut",
        "ballad": "debut",
        "chant": "second",
        "drone": None,
        "echo": "single",
    },
    # "mix" is a playlist Spotify made: no name, no owner and no cover.
    "playlists": {"road-trip": "Road Trip", "mix": None},
    "playlist_owners": {"road-trip": "Fake Listener"},
    "covers": {"road-trip": "https://covers.example/road-trip.jpg"},
}


def _chart_site(zone, plays=CHART_PLAYS, **changes):
    return _site(plays, LAST_DAY, zone, **{**CHART_SITE, **changes})


def _q(con, name, inputs):
    return run_page_query(con, CHARTS, name, inputs)


def _ranked(con, inputs):
    return [
        (row["rank"], row["name"], row["detail"], row["plays"], row["moved"])
        for row in _q(con, "ranking", inputs)
    ]


def _table(con, inputs):
    """The table's rows as it shows them, but for the cover: the trend is its figures."""
    return [
        (row["rank"], row["moved"], row["name"], row["detail"], row["plays"])
        + ([point["plays"] for point in row["trend"]],)
        for row in _q(con, "top", inputs)
    ]


def _lines(con, inputs):
    """The chart's lines: each one's figures, bucket by bucket, in the order drawn."""
    lines = {}
    for row in _q(con, "top_over_time", inputs):
        lines.setdefault(row["line"], []).append(row["plays"])
    return lines


def _note(con, inputs, column):
    (row,) = _q(con, "notes", inputs)
    return row[column]


def _page_text(page):
    return (PAGES / page).read_text(encoding="utf-8")


# The pickers: the Overview's own, word for word.

SHARED_QUERIES = ["freshness", "months", "period", "playlist_state"]


def _pickers(page):
    """A page's pickers: from the freshness line to the line that says what is shown."""
    text = _page_text(page)
    start = text.index("Data as of <Value data={freshness}")
    end = text.index("\n", text.index("Showing **<Value data={period} column=range_label />**"))
    return text[start:end]


def test_the_charts_page_carries_the_overviews_pickers_word_for_word():
    # Evidence can share a query through a file in dashboard/queries/. The rule test that
    # every query a page reads is a source query or one of the page's own blocks would not
    # see such a file, so the Charts page holds a copy, and this fails when the two differ.
    overview, charts = page_queries(OVERVIEW), page_queries(CHARTS)
    for name in SHARED_QUERIES:
        assert charts[name] == overview[name], name
    assert _pickers(CHARTS) == _pickers(OVERVIEW)
    # The copy is the pickers themselves, and not an empty stretch of page.
    for held in (
        '<ButtonGroup name=period title="Period">',
        "<Dropdown name=month ",
        "<TextInput name=custom_from ",
        "<TextInput name=custom_to ",
        '<ButtonGroup name=grain title="Group by">',
    ):
        assert held in _pickers(CHARTS), held
    # The page's queries read those pickers and one more of the page's own: the tab.
    names = set(re.findall(r"\$\{inputs\.([\w.]+)\}", _page_text(CHARTS)))
    assert names == {"custom_from", "custom_to", "grain", "month.value", "period", "tab"}


def test_each_of_the_six_periods_picks_the_overviews_own_days(zone):
    con = _site([], LAST_DAY, zone, first_day="2024-01-01")
    seen = set()
    for period in PERIODS:
        inputs = picked(period, month="2026-03", custom_from="2026-05-01", custom_to="2026-05-02")
        (charts,) = _q(con, "period", inputs)
        (overview,) = run_page_query(con, OVERVIEW, "period", inputs)
        assert charts == overview, period
        assert charts["start_day"] is not None, period
        seen.add(tuple(charts[edge] for edge in ("start_day", "end_day", "previous_start_day")))
    # Six periods, six different stretches of days: none fell back on another's.
    assert len(seen) == 6


def test_every_query_counts_the_periods_first_and_last_day_and_none_outside(zone):
    # The period is Monday 2 to Sunday 8 March 2026 and the 7 days before it are 23
    # February to 1 March. song-a is played on the day before the period, on its first and
    # last day and on the day after. song-y is played twice on the first day of the 7 days
    # before, and song-z three times on the day before that.
    days = {
        "song-z": ["2026-02-22"] * 3,
        "song-y": ["2026-02-23"] * 2,
        "song-a": ["2026-03-01", "2026-03-02", "2026-03-08", "2026-03-09"],
    }
    plays = [Play("2026-02-01", "song-b", context="album")] + [
        Play(day, track, playlist=f"list-of-{track}") for track, on in days.items() for day in on
    ]
    con = _site(plays, "2026-03-20", zone, first_day="2026-02-01")
    inputs = picked("custom", custom_from="2026-03-02", custom_to="2026-03-08")

    for tab in TABS:
        tabbed = {**inputs, "tab": tab}
        # 2 plays, on the first and the last day. They are all the period's counted plays,
        # so the share is the whole: a play from outside would make it less.
        (ranked,) = _q(con, "ranking", tabbed)
        assert (ranked["plays"], ranked["share"]) == (2, 1), tab
        # Before, song-y's 2 plays were first and song-a's 1 second. A day more at the
        # start would put song-z first, and a day less at either end would change the move.
        assert ranked["moved"] == "▲ 1", tab
        (shown,) = _table(con, tabbed)
        assert shown[4:] == (2, [1, 0, 0, 0, 0, 0, 1]), tab
        assert list(_lines(con, tabbed).values()) == [[1, 0, 0, 0, 0, 0, 1]], tab


# What each tab ranks.


def test_the_songs_tab_ranks_the_periods_counted_plays_with_the_skipped_play_left_out(zone):
    con = _chart_site(zone)
    inputs = picked("7d", tab="songs")

    assert _table(con, inputs) == [
        # Drone has no artist and no album yet, and is ranked all the same. It was 4th of
        # the 7 days before, behind Chant on the name.
        (1, "▲ 3", "Drone", "(no artist yet)", 4, [2, 0, 0, 1, 0, 1, 0]),
        # Anthem was played 4 times and one of them was skipped: 3 count.
        (2, "Same", "Anthem", "Ada", 3, [1, 0, 0, 1, 0, 0, 1]),
        # Ballad and Chant tie on 2: the name that sorts first is ranked first.
        (3, "NEW", "Ballad", "Ada", 2, [0, 1, 0, 0, 1, 0, 0]),
        (4, "▼ 1", "Chant", "Bo", 2, [0, 0, 2, 0, 0, 0, 0]),
        (5, "▼ 4", "Echo", "Guest", 1, [0, 0, 0, 0, 0, 1, 0]),
    ]
    assert _ranked(con, inputs) == [
        (rank, name, detail, plays, moved)
        for rank, moved, name, detail, plays, _ in _table(con, inputs)
    ]
    # Every song's share is out of the 12 plays that count, and together they are all of it.
    shares = [row["share"] for row in _q(con, "ranking", inputs)]
    assert shares == pytest.approx([4 / 12, 3 / 12, 2 / 12, 2 / 12, 1 / 12])
    assert sum(shares) == pytest.approx(1)
    assert [row["share"] for row in _q(con, "top", inputs)] == pytest.approx(shares)


def test_the_artists_tab_counts_a_play_under_its_songs_primary_artist_only(zone):
    con = _chart_site(zone)
    inputs = picked("7d", tab="artists")

    assert _table(con, inputs) == [
        # Ada: Anthem 3 and Ballad 2. Guest is featured on Anthem and gets nothing for it.
        (1, "▲ 1", "Ada", "", 5, [1, 1, 0, 1, 1, 0, 1]),
        (2, "▲ 1", "Bo", "", 2, [0, 0, 2, 0, 0, 0, 0]),
        # Guest's one play is Echo, the one song they are the primary artist of.
        (3, "▼ 2", "Guest", "", 1, [0, 0, 0, 0, 0, 1, 0]),
    ]
    # Drone, the most played song, has no artist yet: it is in no artist's row. Its 4 plays
    # are still plays of the period, so the artists' shares stop short of the whole.
    assert "Drone" in [row[2] for row in _table(con, {**inputs, "tab": "songs"})]
    shares = [row["share"] for row in _q(con, "ranking", inputs)]
    assert shares == pytest.approx([5 / 12, 2 / 12, 1 / 12])


def test_the_albums_tab_counts_a_play_under_its_tracks_album(zone):
    con = _chart_site(zone)
    inputs = picked("7d", tab="albums")

    # No play in the crafted fct_plays has an album of its own: these are the tracks'.
    assert con.execute("select count(album_id) from marts.fct_plays").fetchall() == [(0,)]
    assert _table(con, inputs) == [
        # Debut holds Anthem and Ballad. The line beside it is the album's primary artist.
        (1, "▲ 1", "Debut", "Ada", 5, [1, 1, 0, 1, 1, 0, 1]),
        (2, "▲ 1", "Second", "Bo", 2, [0, 0, 2, 0, 0, 0, 0]),
        (3, "▼ 2", "Single", "Guest", 1, [0, 0, 0, 0, 0, 1, 0]),
    ]
    # Drone has no album yet: no album's row has its 4 plays, and the Songs tab has it
    # with no cover.
    shares = [row["share"] for row in _q(con, "ranking", inputs)]
    assert shares == pytest.approx([5 / 12, 2 / 12, 1 / 12])
    (drone,) = [row for row in _q(con, "top", {**inputs, "tab": "songs"}) if row["name"] == "Drone"]
    assert drone["cover"] == NO_COVER


def test_the_playlists_tab_counts_the_plays_started_from_a_playlist(zone):
    con = _chart_site(zone)
    inputs = picked("7d", tab="playlists")

    assert _table(con, inputs) == [
        (1, "Same", "Road Trip", "Fake Listener", 3, [1, 0, 2, 0, 0, 0, 0]),
        # A playlist Spotify made has no name the sync could read, and no owner.
        (2, "NEW", "Spotify-made playlist", "", 2, [0, 0, 0, 2, 0, 0, 0]),
    ]
    # The period is all since the first sync day, so a share is out of all 12 plays that
    # count in it, from a playlist or not.
    shares = [row["share"] for row in _q(con, "ranking", inputs)]
    assert shares == pytest.approx([3 / 12, 2 / 12])


def test_the_item_plays_query_has_every_counted_play_once_under_the_tabs_item(zone):
    con = _chart_site(zone)
    counted = [play for play in CHART_PLAYS if play.counted]

    def items(tab):
        return sorted(
            (row["date_nz"], str(row["item_id"])) for row in _q(con, "item_plays", {"tab": tab})
        )

    def expected(item_of):
        return sorted((play.day, str(item_of(play))) for play in counted)

    primary = {track: (credited or [None])[0] for track, credited in CHART_SITE["artists"].items()}
    assert len(counted) == 20
    assert items("songs") == expected(lambda play: play.track)
    # A play with no artist or no album, or not from a playlist, is a row with no item.
    assert items("artists") == expected(lambda play: primary[play.track])
    assert items("albums") == expected(lambda play: CHART_SITE["albums"][play.track])
    assert items("playlists") == expected(lambda play: play.playlist)
    # A tab the page doesn't have counts nothing under anything.
    assert {row["item_id"] for row in _q(con, "item_plays", {"tab": "genres"})} == {None}


def test_the_items_query_names_each_item_of_the_tab_once(zone):
    con = _chart_site(zone)

    def named(tab):
        return sorted(
            (row["item_id"], row["name"], row["detail"]) for row in _q(con, "items", {"tab": tab})
        )

    assert named("songs") == [
        ("anthem", "Anthem", "Ada"),
        ("ballad", "Ballad", "Ada"),
        ("chant", "Chant", "Bo"),
        ("drone", "Drone", "(no artist yet)"),
        ("echo", "Echo", "Guest"),
    ]
    # Guest is in the list once, as the primary artist of Echo.
    assert named("artists") == [("ada", "Ada", ""), ("bo", "Bo", ""), ("guest", "Guest", "")]
    assert named("albums") == [
        ("debut", "Debut", "Ada"),
        ("second", "Second", "Bo"),
        ("single", "Single", "Guest"),
    ]
    assert named("playlists") == [
        ("mix", "Spotify-made playlist", ""),
        ("road-trip", "Road Trip", "Fake Listener"),
    ]


def test_a_song_with_no_name_is_ranked_and_listed_as_no_name(zone):
    plays = [Play(LAST_DAY, "song-a")] * 2 + [Play(LAST_DAY, "song-b")]
    con = _site(plays, LAST_DAY, zone, track_names={"song-a": None})
    assert con.execute(
        "select track_id, track_name from backtrack.plays group by all order by all"
    ).fetchall() == [("song-a", None), ("song-b", "Song B")]

    inputs = picked("all", tab="songs")
    assert [(row["rank"], row["name"], row["plays"]) for row in _q(con, "top", inputs)] == [
        (1, "(no name)", 2),
        (2, "Song B", 1),
    ]
    assert _ranked(con, inputs)[0] == (1, "(no name)", "Song A Artist", 2, "")
    assert list(_lines(con, inputs)) == ["#1 (no name)", "#2 Song B"]
    assert [(row["name"], row["plays"]) for row in _q(con, "number_ones", {"tab": "songs"})] == [
        ("(no name)", 2)
    ]
    # It is sorted by the words shown for it: "(no name)" comes before "Song B" in a tie.
    con = _site([plays[0], plays[2]], LAST_DAY, zone, track_names={"song-a": None})
    assert [row["name"] for row in _q(con, "ranking", inputs)] == ["(no name)", "Song B"]
    assert [row["name"] for row in _q(con, "number_ones", {"tab": "songs"})] == ["(no name)"]


def test_each_tab_says_what_it_counts_and_what_its_number_ones_are(zone):
    con = _chart_site(zone)
    most_played = "The most played {} of each New Zealand month, whichever period is picked."
    sentences = {
        "songs": (
            "A song's plays are its counted plays in the period.",
            most_played.format("song"),
        ),
        "artists": (
            "An artist's plays are the plays of the songs they are the primary artist of. "
            "A featured artist gets no play for the feature, and a song with no artist yet "
            "is in no row.",
            most_played.format("artist"),
        ),
        "albums": (
            "An album's plays are the plays of the songs on it. A song with no album yet is "
            "in no row.",
            most_played.format("album"),
        ),
        "playlists": (
            "A playlist's plays are the plays started from it.",
            most_played.format("playlist")
            + " The months start with the first play that says where it was started from, "
            "on 20 Oct 2026.",
        ),
    }
    assert list(sentences) == TABS
    for tab, (rule, months) in sentences.items():
        for period in PERIODS:
            inputs = picked(period, month="2026-11", custom_from="2026-11-02", tab=tab)
            assert _note(con, inputs, "rule") == rule, (tab, period)
            assert _note(con, inputs, "months") == months, (tab, period)


def test_a_tie_goes_to_the_name_that_sorts_first_and_then_to_the_id(zone):
    # Four items of each kind with one play each. Their IDs sort the other way round from
    # their names, and two of them share a name.
    names = {"z-id": "Alpha", "a-id": "Beta", "m-id-1": "Gamma", "m-id-2": "Gamma"}
    plays = [Play(LAST_DAY, track, playlist=f"list-{track}") for track in names]
    con = _site(
        plays,
        LAST_DAY,
        zone,
        track_names=names,
        artists={track: [f"artist-{track}"] for track in names},
        artist_names={f"artist-{track}": name for track, name in names.items()},
        albums={track: f"album-{track}" for track in names},
        album_names={f"album-{track}": name for track, name in names.items()},
        playlists={f"list-{track}": name for track, name in names.items()},
    )

    prefixes = {"songs": "", "artists": "artist-", "albums": "album-", "playlists": "list-"}
    for tab in TABS:
        inputs = picked("all", tab=tab)
        rows = _q(con, "ranking", inputs)
        assert [(row["rank"], row["name"]) for row in rows] == [
            (1, "Alpha"),
            (2, "Beta"),
            (3, "Gamma"),
            (4, "Gamma"),
        ], tab
        assert [row["item_id"] for row in rows] == [
            prefixes[tab] + track for track in ("z-id", "a-id", "m-id-1", "m-id-2")
        ], tab
        # Two items of one name are two lines of the chart: the rank tells them apart.
        assert list(_lines(con, inputs)) == ["#1 Alpha", "#2 Beta", "#3 Gamma", "#4 Gamma"], tab


def test_the_table_shows_15_rows_at_most_and_every_row_when_there_are_fewer(zone):
    plays = [
        Play(LAST_DAY, f"song-{number:02d}", playlist=f"list-{number:02d}")
        for number in range(1, 17)
    ]
    con = _site(plays, LAST_DAY, zone)
    for tab in TABS:
        inputs = picked("all", tab=tab)
        # 16 are ranked and 15 shown.
        assert len(_q(con, "ranking", inputs)) == 16, tab
        assert [row["rank"] for row in _q(con, "top", inputs)] == list(range(1, 16)), tab
        assert len(_lines(con, inputs)) == 4, tab

    con = _site(plays[:14], LAST_DAY, zone)
    for tab in TABS:
        assert [row["rank"] for row in _q(con, "top", picked("all", tab=tab))] == list(
            range(1, 15)
        ), tab


def test_no_figure_goes_through_a_list_of_names(zone):
    # dbt's tests hold every album and playlist a play names to a row of its own. A figure
    # still never depends on one: the plays are counted first, and a name is joined after.
    con = _chart_site(zone)
    before = {tab: _q(con, "ranking", picked("7d", tab=tab)) for tab in TABS}
    con.execute("delete from backtrack.playlists")
    con.execute("delete from backtrack.albums")

    for tab in TABS:
        after = _q(con, "ranking", picked("7d", tab=tab))
        figures = ("rank", "item_id", "plays", "share", "moved")
        assert [[row[figure] for figure in figures] for row in after] == [
            [row[figure] for figure in figures] for row in before[tab]
        ], tab
    assert {row["name"] for row in _q(con, "ranking", picked("7d", tab="albums"))} == {"(no name)"}

    # And only the list of items reads the albums' and the playlists' names at all.
    reading = {}
    for name, sql in page_queries(CHARTS).items():
        tables, _ = _reads(re.sub(r"\$\{[^}]*\}", "a_value", sql))
        reading[name] = sorted({table.name for table in tables if table.schema == "backtrack"})
    assert reading == {
        # The warning every page holds reads the build's results and no name.
        "build_warning": ["build_results"],
        "freshness": ["freshness"],
        "months": ["days"],
        "period": ["days"],
        "playlist_state": ["days", "plays"],
        "first_sync": ["days", "plays"],
        "item_plays": ["plays"],
        "items": ["albums", "playlists", "plays"],
        "ranking": [],
        "top": ["days"],
        "notes": [],
        "top_over_time": ["days"],
        "number_ones": ["days", "monthly_top", "plays"],
    }


# Rank movement.


def test_an_item_ranked_outside_the_top_15_before_still_shows_how_far_it_moved(zone):
    # The 7 days before: song-01 is played 17 times, song-02 16 times, and so on down to
    # song-17, once. The last 7 days: song-01 twice and song-17 once.
    before = [
        Play("2026-10-28", f"song-{number:02d}")
        for number in range(1, 18)
        for _ in range(18 - number)
    ]
    now = [Play("2026-11-05", "song-01")] * 2 + [Play("2026-11-06", "song-17")]
    con = _site(before + now, LAST_DAY, zone, first_day="2026-10-01")

    assert _ranked(con, picked("7d", tab="songs")) == [
        (1, "Song 01", "Song 01 Artist", 2, "Same"),
        (2, "Song 17", "Song 17 Artist", 1, "▲ 15"),
    ]


def test_a_tie_in_the_period_before_goes_to_the_name_that_sorts_first_too(zone):
    # The 7 days before: Alpha and Beta have one play each. Alpha was first on its name,
    # though its ID sorts second. In the last 7 days Alpha has 2 plays and Beta 1.
    names = {"z-id": "Alpha", "a-id": "Beta"}
    plays = [
        Play("2026-10-28", "z-id", playlist="list-z-id"),
        Play("2026-10-28", "a-id", playlist="list-a-id"),
        Play("2026-11-05", "z-id", playlist="list-z-id"),
        Play("2026-11-05", "z-id", playlist="list-z-id"),
        Play("2026-11-06", "a-id", playlist="list-a-id"),
    ]
    con = _site(
        [Play("2026-10-01", "other", context="album"), *plays],
        LAST_DAY,
        zone,
        first_day="2026-10-01",
        track_names=names,
        artists={track: [f"artist-{track}"] for track in names},
        artist_names={f"artist-{track}": name for track, name in names.items()},
        albums={track: f"album-{track}" for track in names},
        album_names={f"album-{track}": name for track, name in names.items()},
        playlists={f"list-{track}": name for track, name in names.items()},
    )

    for tab in TABS:
        rows = _q(con, "ranking", picked("7d", tab=tab))
        assert [(row["rank"], row["name"], row["plays"], row["moved"]) for row in rows] == [
            (1, "Alpha", 2, "Same"),
            (2, "Beta", 1, "Same"),
        ], tab


def test_a_calendar_month_is_compared_with_the_whole_month_before_it(zone):
    con = _chart_site(zone)
    # November, as far as the warehouse holds it, against all of October. October: Echo 4,
    # Anthem 2 and Chant 1. November: Drone 5, Anthem 3, Ballad 2, Chant 2 and Echo 1.
    month = picked("month", month="2026-11", tab="songs")
    assert _ranked(con, month) == [
        (1, "Drone", "(no artist yet)", 5, "NEW"),
        (2, "Anthem", "Ada", 3, "Same"),
        (3, "Ballad", "Ada", 2, "NEW"),
        (4, "Chant", "Bo", 2, "▼ 1"),
        (5, "Echo", "Guest", 1, "▼ 4"),
    ]
    # October's artists: Guest 4, Ada 2 and Bo 1. November's: Ada 5, Bo 2 and Guest 1.
    assert _ranked(con, {**month, "tab": "artists"}) == [
        (1, "Ada", "", 5, "▲ 1"),
        (2, "Bo", "", 2, "▲ 1"),
        (3, "Guest", "", 1, "▼ 2"),
    ]
    assert _ranked(con, {**month, "tab": "albums"}) == [
        (1, "Debut", "Ada", 5, "▲ 1"),
        (2, "Second", "Bo", 2, "▲ 1"),
        (3, "Single", "Guest", 1, "▼ 2"),
    ]
    assert _note(con, month, "moves") == (
        "Moved is each row's rank against its rank in October 2026: "
        "▲ up, ▼ down, Same, or NEW when it had no counted play then."
    )
    # The table shows the same markers.
    assert [row["moved"] for row in _q(con, "top", month)] == ["NEW", "Same", "NEW", "▼ 1", "▼ 4"]

    # October has no whole month before it: the warehouse starts on 1 October.
    october = picked("month", month="2026-10", tab="songs")
    assert [(row["name"], row["plays"], row["moved"]) for row in _q(con, "ranking", october)] == [
        ("Echo", 4, ""),
        ("Anthem", 2, ""),
        ("Chant", 1, ""),
    ]
    assert _note(con, october, "moves") == (
        "No whole period before this one, so no row shows how far it moved."
    )


def test_the_last_12_months_are_compared_with_the_12_months_before_them(zone):
    # The last 12 months are 9 November 2025 to 8 November 2026, and the 12 before them
    # 9 November 2024 to 8 November 2025.
    plays = [
        # The day before the 12 months before: part of neither ranking.
        *[Play("2024-11-08", "gamma")] * 3,
        # The 12 months before: Alpha twice, on their first day and their last, and Beta once.
        Play("2024-11-09", "alpha"),
        Play("2025-11-08", "alpha"),
        Play("2025-06-01", "beta"),
        # The last 12 months: Beta 3 times, on their first day and their last and between,
        # Alpha once and Gamma once.
        Play("2025-11-09", "beta"),
        Play("2026-02-01", "beta"),
        Play("2026-11-08", "beta"),
        Play("2026-05-01", "alpha"),
        Play("2026-05-02", "gamma"),
    ]
    # A warehouse that starts on 1 November 2024 holds every day of the 12 months before.
    con = _site(plays, LAST_DAY, zone, first_day="2024-11-01")
    inputs = picked("12m", tab="songs")
    (period,) = _q(con, "period", inputs)
    assert (period["start_day"], period["end_day"]) == ("2025-11-09", "2026-11-08")
    assert (period["previous_start_day"], period["previous_end_day"]) == (
        "2024-11-09",
        "2025-11-08",
    )
    assert _ranked(con, inputs) == [
        (1, "Beta", "Beta Artist", 3, "▲ 1"),
        (2, "Alpha", "Alpha Artist", 1, "▼ 1"),
        # Gamma's 3 plays of 8 November 2024 would have made it first then. They are a day
        # too early, so it had no counted play in the 12 months before: new.
        (3, "Gamma", "Gamma Artist", 1, "NEW"),
    ]
    assert _note(con, inputs, "moves") == (
        "Moved is each row's rank against its rank in the 12 months before: "
        "▲ up, ▼ down, Same, or NEW when it had no counted play then."
    )
    assert [row["moved"] for row in _q(con, "top", inputs)] == ["▲ 1", "▼ 1", "NEW"]

    # A warehouse that starts a day into the 12 months before does not hold all of them: no
    # row has a marker, and the page says so.
    con = _site(plays[4:], LAST_DAY, zone, first_day="2024-11-10")
    assert [(row["name"], row["plays"], row["moved"]) for row in _q(con, "ranking", inputs)] == [
        ("Beta", 3, ""),
        ("Alpha", 1, ""),
        ("Gamma", 1, ""),
    ]
    assert _note(con, inputs, "moves") == (
        "No whole period before this one, so no row shows how far it moved."
    )


def test_no_row_has_a_marker_when_there_is_no_whole_period_before(zone):
    con = _chart_site(zone)
    for tab in TABS:
        # The 30 days before the last 30 start on 10 September, and the warehouse on
        # 1 October.
        inputs = picked("30d", tab=tab)
        assert {row["moved"] for row in _q(con, "ranking", inputs)} == {""}, tab
        assert _note(con, inputs, "moves") == (
            "No whole period before this one, so no row shows how far it moved."
        ), tab
        inputs = picked("all", tab=tab)
        assert {row["moved"] for row in _q(con, "ranking", inputs)} == {""}, tab
        assert _note(con, inputs, "moves") == (
            "All time has no period before it, so no row is compared with an earlier rank."
        ), tab
    # A period that is compared says with what.
    assert _note(con, picked("7d"), "moves") == (
        "Moved is each row's rank against its rank in the 7 days before: "
        "▲ up, ▼ down, Same, or NEW when it had no counted play then."
    )
    month = picked("month", month="2026-11")
    assert _note(con, month, "moves").startswith(
        "Moved is each row's rank against its rank in October 2026: "
    )


def test_playlists_are_compared_only_with_a_period_before_that_is_all_since_the_first_sync(zone):
    con = _chart_site(zone)
    # 27 October to 8 November is 13 days, and the 13 before them start on 14 October:
    # before the first sync day, 20 October. The warehouse holds every one of them.
    inputs = picked("custom", custom_from="2026-10-27", custom_to="2026-11-08", tab="playlists")
    assert [(row["name"], row["moved"]) for row in _q(con, "ranking", inputs)] == [
        ("Road Trip", ""),
        ("Spotify-made playlist", ""),
    ]
    assert _note(con, inputs, "moves") == (
        "No whole period before this one since the first play that says where it was "
        "started from, so no row shows how far it moved."
    )
    # The songs of the same period are compared.
    songs = {**inputs, "tab": "songs"}
    assert "" not in {row["moved"] for row in _q(con, "ranking", songs)}
    assert _note(con, songs, "moves").startswith("Moved is each row's rank against its rank in ")

    # 30 October to 8 November is 10 days, and the 10 before them start on the first sync
    # day itself: a whole period. No play came from a playlist in it, so both are new.
    inputs = picked("custom", custom_from="2026-10-30", custom_to="2026-11-08", tab="playlists")
    assert [(row["name"], row["plays"], row["moved"]) for row in _q(con, "ranking", inputs)] == [
        ("Road Trip", 4, "NEW"),
        ("Spotify-made playlist", 2, "NEW"),
    ]


def test_every_marker_is_an_arrow_or_a_word_and_never_a_colour_alone(zone):
    con = _chart_site(zone)
    seen = set()
    for tab in TABS:
        for period in ("7d", "30d", "all"):
            seen |= {row["moved"] for row in _q(con, "ranking", picked(period, tab=tab))}

    assert seen == {"", "NEW", "Same", "▲ 1", "▲ 3", "▼ 1", "▼ 2", "▼ 4"}
    for marker in seen:
        assert re.fullmatch(r"|NEW|Same|[▲▼] [1-9][0-9]*", marker), marker
    # The column is the marker's text as it is: nothing colours it or draws it another way.
    assert '    <Column id=moved title="Moved" />\n' in _page_text(CHARTS)


def test_a_move_of_a_thousand_places_has_its_thousands_separated():
    # The marker is text the query writes, so no format on the column reaches its number:
    # the query writes the separators. tests/dashboard_pages.py says what these plays are:
    # 1,103 songs in a period of 1,201 days, one up 1,100 places and one down 1,102. Each
    # song is the one song of its artist and of its album, so those two tabs rank alike.
    # One zone: the crafted warehouse takes seconds to make.
    con = _site(
        thousands_of_plays(), THOUSANDS_LAST_DAY, "Pacific/Auckland", first_day=THOUSANDS_FIRST_DAY
    )
    for tab in ("songs", "artists", "albums"):
        inputs = thousands_picked(tab=tab)
        ranking = _q(con, "ranking", inputs)
        assert [(row["rank"], row["plays"], row["moved"]) for row in ranking[:3]] == [
            (1, 1500, "NEW"),
            (2, 3, "▲ 1,100"),
            (3, 1, "▼ 1"),
        ], tab
        assert (ranking[-1]["rank"], ranking[-1]["moved"]) == (1103, "▼ 1,102"), tab
        assert _table(con, inputs)[1][:2] == (2, "▲ 1,100"), tab
        assert "its rank in the 1,201 days before: " in _note(con, inputs, "moves"), tab
    # And no other text of the page's queries holds a bare run of four digits, on any tab.
    for tab in TABS:
        assert bare_figures(con, CHARTS, thousands_picked(tab=tab, grain="month")) == [], tab


def test_the_counts_and_the_ranks_of_both_tables_and_the_charts_scale_are_whole_numbers():
    # `num0` is Evidence's own format for a whole number with separators. Left alone,
    # Evidence picks one from the column's values: a column whose middle value reaches
    # 5,000 is cut to thousands ("9.07k"), and so is the chart's scale. The rule test in
    # tests/test_dashboard_pages.py holds that every number the page shows names a format.
    text = _page_text(CHARTS)
    for line in (
        '    <Column id=rank title="#" align=left fmt=num0 />\n',
        '    <Column id=plays title="Plays" fmt=num0 />\n',
        "<Chart data={top_over_time} x=label y=plays yFmt=num0 series=line ",
    ):
        assert line in text, line
    assert text.count('<Column id=plays title="Plays" fmt=num0 />') == 2
    assert text.count("=num0") == 4
    # The line names of the chart hold a rank from 1 to 4, which needs none.
    assert "where rank <= 4" in page_queries(CHARTS)["top_over_time"]


# Share.


def test_a_playlists_share_is_of_the_counted_plays_since_the_first_sync(zone):
    # One more play than the others have, four days before the first sync day.
    con = _chart_site(zone, plays=[Play("2026-10-16", "ballad"), *CHART_PLAYS])
    inputs = picked("custom", custom_from="2026-10-15", custom_to="2026-11-08", tab="playlists")

    # 21 plays count in the period, and 20 of them since 20 October.
    rows = _q(con, "ranking", inputs)
    assert [(row["name"], row["plays"]) for row in rows] == [
        ("Road Trip", 4),
        ("Spotify-made playlist", 2),
    ]
    assert [row["share"] for row in rows] == pytest.approx([4 / 20, 2 / 20])
    assert _note(con, inputs, "share") == (
        "Share is each playlist's part of the period's counted plays since 20 Oct 2026, "
        "from a playlist or not."
    )
    # The songs of the same period are out of all 21.
    songs = _q(con, "ranking", {**inputs, "tab": "songs"})
    assert sum(row["plays"] for row in songs) == 21
    assert sum(row["share"] for row in songs) == pytest.approx(1)
    assert _note(con, {**inputs, "tab": "songs"}, "share") == (
        "Share is each row's part of all the period's counted plays."
    )
    # A period all since the first sync day is out of all its counted plays.
    assert _note(con, picked("7d", tab="playlists"), "share") == (
        "Share is each playlist's part of all the period's counted plays, from a playlist or not."
    )

    # The share is counted from the play rows: with no list of playlists it is the same.
    con.execute("delete from backtrack.playlists")
    assert [row["share"] for row in _q(con, "ranking", inputs)] == pytest.approx([4 / 20, 2 / 20])


def test_the_share_column_shows_a_percentage_to_one_decimal():
    assert '    <Column id=share title="Share" fmt=pct1 />\n' in _page_text(CHARTS)


# Trend.


def test_the_trend_cuts_the_period_into_12_parts_as_equal_as_whole_days_allow(zone):
    con = _chart_site(zone)

    # 16 October to 8 November is 24 days: 12 parts of 2 days.
    inputs = picked("custom", custom_from="2026-10-16", custom_to="2026-11-08", tab="songs")
    trends = {name: trend for _, _, name, _, _, trend in _table(con, inputs)}
    assert trends["Anthem"] == [0, 0, 0, 0, 0, 0, 1, 1, 1, 0, 1, 1]
    assert trends["Drone"] == [0, 0, 0, 0, 0, 0, 0, 0, 3, 0, 1, 1]

    # The last 30 days: parts of 3 days and 2 days in turn.
    trends = {name: trend for _, _, name, _, _, trend in _table(con, picked("30d", tab="songs"))}
    assert trends["Anthem"] == [0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1]
    assert trends["Drone"] == [0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 1, 1]

    # Whatever the period and the tab, a row's parts add up to its plays, and every part
    # has a figure.
    for tab in TABS:
        for period in ("7d", "30d", "all"):
            for *_, plays, trend in _table(con, picked(period, tab=tab)):
                assert None not in trend, (tab, period)
                assert sum(trend) == plays, (tab, period)


def test_a_playlists_trend_covers_the_period_from_the_first_sync_day_on(zone):
    con = _chart_site(zone)
    # The first sync day is 20 October, and no playlist figure counts a day before it. So a
    # period that starts before it has its 12 parts cut from the 20th on: 20 October to
    # 8 November is 20 days, parts of 2 days and 1 day in turn. No part lies before the
    # first sync, and each has a figure.
    since = [
        (1, "", "Road Trip", "Fake Listener", 4, [0, 0, 0, 0, 0, 0, 1, 1, 0, 2, 0, 0]),
        (2, "", "Spotify-made playlist", "", 2, [0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0]),
    ]
    inputs = picked("custom", custom_from="2026-10-01", custom_to="2026-11-08", tab="playlists")
    assert _table(con, inputs) == since
    for row in _q(con, "top", inputs):
        assert [point["part"] for point in row["trend"]] == [
            datetime.date(2000, 1, day) for day in range(1, 13)
        ]
    # All time starts on 1 October here: the same parts.
    assert _table(con, picked("all", tab="playlists")) == since
    # A period that starts on the first sync day is cut as it always was.
    from_the_sync = picked(
        "custom", custom_from="2026-10-20", custom_to="2026-11-08", tab="playlists"
    )
    assert _table(con, from_the_sync) == since
    # The other tabs cut the whole period, 1 October to 8 November: 39 days, parts of 4 days
    # and 3 days. Anthem's five plays are in the last four parts.
    songs = {name: trend for _, _, name, _, _, trend in _table(con, {**inputs, "tab": "songs"})}
    assert songs["Anthem"] == [0, 0, 0, 0, 0, 0, 0, 0, 2, 1, 1, 1]
    for tab in ("songs", "artists", "albums"):
        assert {len(trend) for *_, trend in _table(con, {**inputs, "tab": tab})} == {12}, tab

    # Fewer than 12 days since the first sync day are one part a day, as a short period is on
    # every tab: 19 to 30 October holds 11 of them.
    short = picked("custom", custom_from="2026-10-19", custom_to="2026-10-30", tab="playlists")
    assert [trend for *_, trend in _table(con, short)] == [[0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1]]
    # A period that ends on the first sync day holds one day of figures: one part.
    con = _chart_site(
        zone, plays=[Play("2026-10-20", "ballad", playlist="road-trip"), *CHART_PLAYS]
    )
    one_day = picked("custom", custom_from="2026-10-05", custom_to="2026-10-20", tab="playlists")
    assert [(name, plays, trend) for _, _, name, _, plays, trend in _table(con, one_day)] == [
        ("Road Trip", 1, [1])
    ]


def test_a_sync_of_two_weeks_after_two_years_of_plays_still_has_a_playlists_trend(zone):
    # Two years of plays that say nothing of where they were started from, one a month, and
    # then a sync whose first day is 25 October 2026.
    months = [(2024, 11), (2024, 12)] + [
        (year, month)
        for year in (2025, 2026)
        for month in range(1, 13)
        if (year, month) < (2026, 10)
    ]
    plays = [Play(f"{year}-{month:02d}-15", "song-a") for year, month in months] + [
        Play("2026-10-25", "song-a", playlist="mix-a"),
        Play("2026-10-30", "song-b", playlist="mix-b"),
        Play("2026-10-30", "song-b", playlist="mix-b"),
        Play("2026-11-01", "song-a", playlist="mix-a"),
        Play("2026-11-08", "song-a", playlist="mix-a"),
    ]
    assert len(months) == 23
    con = _site(
        plays,
        LAST_DAY,
        zone,
        first_day="2024-11-01",
        playlists={"mix-a": "Mix A", "mix-b": "Mix B"},
    )

    def trends(period, tab="playlists", **more):
        return [
            (name, plays, trend)
            for _, _, name, _, plays, trend in _table(con, picked(period, tab=tab, **more))
        ]

    # 25 October to 8 November is 15 days: 12 parts of 1 day and 2 days. Whichever period
    # holds all 15, of two years, of 12 months or of 30 days, a playlist's trend is those 12
    # figures, and they add up to its plays in the period. Cut over the whole of the two
    # years, all of them would be in the last part, and a line of one figure is not drawn.
    for period in ("all", "12m", "30d"):
        assert trends(period) == [
            ("Mix A", 3, [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1]),
            ("Mix B", 2, [0, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 0]),
        ], period
    # The last 7 days are all since the first sync day: a part a day, as on every tab.
    assert trends("7d") == [("Mix A", 1, [0, 0, 0, 0, 0, 0, 1])]
    assert trends("7d", tab="songs") == [("Song A", 1, [0, 0, 0, 0, 0, 0, 1])]

    # The songs are cut over the whole period. All time is 738 days, parts of 61 or 62 days:
    # the first holds the plays of November and December 2024.
    (song_a, song_b) = trends("all", tab="songs")
    assert song_a[:2] == ("Song A", 26)
    assert len(song_a[2]) == 12 and sum(song_a[2]) == 26 and song_a[2][0] == 2
    assert song_b == ("Song B", 2, [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2])

    # A period that ends before the first sync day has the tab's sentence and no row.
    before = picked("custom", custom_from="2025-01-01", custom_to="2025-12-31", tab="playlists")
    (state,) = _q(con, "playlist_state", before)
    assert state["state"] == "before"
    assert _q(con, "top", before) == []


def test_a_period_shorter_than_12_days_has_one_part_per_day(zone):
    con = _chart_site(zone)
    last = datetime.date.fromisoformat(LAST_DAY)
    for days, parts in ((2, 2), (11, 11), (12, 12), (13, 12), (23, 12)):
        start = last - datetime.timedelta(days=days - 1)
        rows = _q(con, "top", picked("custom", custom_from=start.isoformat(), custom_to=LAST_DAY))
        assert rows, days
        assert {len(row["trend"]) for row in rows} == {parts}, days

    # A period of one day is one part, and one bucket of the chart.
    one_day = picked("custom", custom_from="2026-11-02", custom_to="2026-11-02")
    assert _table(con, one_day) == [
        # Drone was the one song of the day before.
        (1, "Same", "Drone", "(no artist yet)", 2, [2]),
        (2, "NEW", "Anthem", "Ada", 1, [1]),
    ]
    assert _lines(con, one_day) == {"#1 Drone": [2], "#2 Anthem": [1]}


def test_each_part_of_a_trend_has_a_made_up_date_that_only_puts_it_in_order(zone):
    con = _chart_site(zone)
    for row in _q(con, "top", picked("30d")):
        assert [point["part"] for point in row["trend"]] == [
            datetime.date(2000, 1, day) for day in range(1, 13)
        ]
    # The table reads the dates as the trend's order and the plays as its height.
    assert (
        '    <Column id=trend title="Trend" contentType=sparkline sparkX=part sparkY=plays />\n'
        in _page_text(CHARTS)
    )


# The top 4 over time.


def test_the_chart_has_a_line_for_each_of_the_first_four_rows_and_every_day_of_the_period(zone):
    con = _chart_site(zone)
    inputs = picked("7d", tab="songs", grain="day")

    assert _lines(con, inputs) == {
        "#1 Drone": [2, 0, 0, 1, 0, 1, 0],
        "#2 Anthem": [1, 0, 0, 1, 0, 0, 1],
        "#3 Ballad": [0, 1, 0, 0, 1, 0, 0],
        "#4 Chant": [0, 0, 2, 0, 0, 0, 0],
    }
    rows = _q(con, "top_over_time", inputs)
    assert [row["label"] for row in rows[:7]] == [
        "2 Nov 2026",
        "3 Nov 2026",
        "4 Nov 2026",
        "5 Nov 2026",
        "6 Nov 2026",
        "7 Nov 2026",
        "8 Nov 2026",
    ]
    # The rows come by rank and then by bucket: the chart draws its lines, and colours
    # them, in the order they come.
    order = [(row["rank"], row["bucket"]) for row in rows]
    assert order == sorted(order)
    assert len(order) == len(set(order)) == 28


def test_the_charts_lines_follow_the_grain_picked(zone):
    con = _chart_site(zone)
    # 20 October to 8 November: Anthem, Drone and Echo have 5 plays each and Chant 3.
    inputs = picked("custom", custom_from="2026-10-20", custom_to="2026-11-08", tab="songs")

    weeks = {**inputs, "grain": "week"}
    assert [(row["bucket"], row["label"]) for row in _q(con, "top_over_time", weeks)[:3]] == [
        # A week starts on Monday. The first holds only the 20th to the 25th of the period.
        ("2026-10-19", "Week of 19 Oct 2026"),
        ("2026-10-26", "Week of 26 Oct 2026"),
        ("2026-11-02", "Week of 2 Nov 2026"),
    ]
    assert _lines(con, weeks) == {
        "#1 Anthem": [0, 2, 3],
        "#2 Drone": [0, 1, 4],
        "#3 Echo": [1, 3, 1],
        "#4 Chant": [0, 1, 2],
    }
    months = {**inputs, "grain": "month"}
    assert [(row["bucket"], row["label"]) for row in _q(con, "top_over_time", months)[:2]] == [
        ("2026-10", "October 2026"),
        ("2026-11", "November 2026"),
    ]
    assert _lines(con, months) == {
        "#1 Anthem": [2, 3],
        "#2 Drone": [0, 5],
        "#3 Echo": [4, 1],
        "#4 Chant": [1, 2],
    }


def test_on_the_playlists_tab_no_line_has_a_point_before_the_first_sync(zone):
    con = _chart_site(zone)
    inputs = picked(
        "custom", custom_from="2026-10-15", custom_to="2026-11-08", tab="playlists", grain="week"
    )

    # The week of 12 October ends on the 18th, before the first sync day (the 20th): no
    # figure. The week of 19 October holds the first sync day: a figure, which is 0.
    assert _lines(con, inputs) == {
        "#1 Road Trip": [None, 0, 1, 3],
        "#2 Spotify-made playlist": [None, 0, 0, 2],
    }
    # By day: the 15th to the 19th have no figure, and all 25 days are still on the axis.
    for line in _lines(con, {**inputs, "grain": "day"}).values():
        assert len(line) == 25
        assert line[:5] == [None] * 5
        assert None not in line[5:]
    # Every other tab has a figure for every bucket of the same period.
    for tab in ("songs", "artists", "albums"):
        for grain in ("day", "week", "month"):
            for line in _lines(con, {**inputs, "tab": tab, "grain": grain}).values():
                assert None not in line, (tab, grain)


def test_fewer_than_four_of_a_kind_draws_as_many_lines_as_there_are(zone):
    con = _chart_site(zone)
    assert list(_lines(con, picked("7d", tab="artists"))) == ["#1 Ada", "#2 Bo", "#3 Guest"]
    assert list(_lines(con, picked("7d", tab="playlists"))) == [
        "#1 Road Trip",
        "#2 Spotify-made playlist",
    ]


# The number one of every month.

# The warehouse's days run from December 2025 to May 2026 and its plays from January to
# April. January's one play was skipped. Nothing was played in February. In March Zeta
# (track t1) and Alpha (track t2) tie on 2 plays, one of Alpha's in the last hour of the
# month. April's one play is in its first hour. Alpha has no artist and no album yet, and
# the first play that says where it was started from is on 1 March.
ONES_LAST_DAY = "2026-05-20"
ONES_PLAYS = [
    Play("2026-01-15", "t0", counted=False, skipped=True),
    Play("2026-03-01", "t1", playlist="mix-a"),
    Play("2026-03-02", "t1"),
    Play("2026-03-03", "t2"),
    Play("2026-03-31", "t2", hour=23),
    Play("2026-04-01", "t2", hour=0),
]
ONES_SITE = {
    "first_day": "2025-12-01",
    "track_names": {"t1": "Zeta", "t2": "Alpha"},
    "artists": {"t1": ["zed"], "t2": []},
    "albums": {"t1": "lp", "t2": None},
}
NO_PLAY = "No counted play this month"


def _ones_site(zone):
    return _site(ONES_PLAYS, ONES_LAST_DAY, zone, **ONES_SITE)


def _ones(con, tab):
    """The number ones as the table shows them, but for the cover. Only the tab is picked."""
    return [
        (row["year_month"], row["month_label"], row["name"], row["detail"], row["plays"])
        for row in _q(con, "number_ones", {"tab": tab})
    ]


def test_the_number_ones_are_each_months_most_played_newest_first(zone):
    con = _chart_site(zone)

    assert _ones(con, "songs") == [
        # November: Drone's 4 plays of the last 7 days and one on the 1st.
        ("2026-11", "November 2026", "Drone", "(no artist yet)", 5),
        ("2026-10", "October 2026", "Echo", "Guest", 4),
    ]
    assert _ones(con, "artists") == [
        ("2026-11", "November 2026", "Ada", "", 5),
        ("2026-10", "October 2026", "Guest", "", 4),
    ]
    assert _ones(con, "albums") == [
        ("2026-11", "November 2026", "Debut", "Ada", 5),
        ("2026-10", "October 2026", "Single", "Guest", 4),
    ]
    assert _ones(con, "playlists") == [
        ("2026-11", "November 2026", "Road Trip", "Fake Listener", 3),
        ("2026-10", "October 2026", "Road Trip", "Fake Listener", 1),
    ]
    assert _note(con, picked("7d", tab="songs"), "months") == (
        "The most played song of each New Zealand month, whichever period is picked."
    )


def test_a_month_with_no_counted_play_has_a_row_that_says_so(zone):
    con = _ones_site(zone)

    assert _ones(con, "songs") == [
        ("2026-04", "April 2026", "Alpha", "(no artist yet)", 1),
        # A tie on 2 plays: the name that sorts first, though its ID sorts second.
        ("2026-03", "March 2026", "Alpha", "(no artist yet)", 2),
        # February has no play, and January's one play was skipped.
        ("2026-02", "February 2026", NO_PLAY, "", None),
        ("2026-01", "January 2026", NO_PLAY, "", None),
    ]
    # A month whose plays have no item of the tab's kind says that, and not that it had
    # no counted play.
    assert _ones(con, "artists") == [
        ("2026-04", "April 2026", "No counted play this month has an artist yet", "", None),
        ("2026-03", "March 2026", "Zed", "", 2),
        ("2026-02", "February 2026", NO_PLAY, "", None),
        ("2026-01", "January 2026", NO_PLAY, "", None),
    ]
    assert _ones(con, "albums") == [
        ("2026-04", "April 2026", "No counted play this month has an album yet", "", None),
        ("2026-03", "March 2026", "Lp", "Zed", 2),
        ("2026-02", "February 2026", NO_PLAY, "", None),
        ("2026-01", "January 2026", NO_PLAY, "", None),
    ]
    # A month's row with no item has no cover, and one with an item has the item's.
    covers = [row["cover"] for row in _q(con, "number_ones", {"tab": "albums"})]
    assert covers == ["", _cover("album", "lp", "https://covers.example/lp.jpg"), "", ""]


def test_a_months_tie_goes_to_the_name_that_sorts_first_and_then_to_the_id_on_every_tab(zone):
    # October: four items of each kind with one play each. Their IDs sort the other way
    # round from their names, and two of them share a name. November: the two that share a
    # name, one play each, the one whose ID sorts second played first.
    names = {"z-id": "Alpha", "a-id": "Beta", "m-id-1": "Gamma", "m-id-2": "Gamma"}
    plays = [Play("2026-10-15", track, playlist=f"list-{track}") for track in names] + [
        Play("2026-11-05", track, playlist=f"list-{track}") for track in ("m-id-2", "m-id-1")
    ]
    con = _site(
        plays,
        LAST_DAY,
        zone,
        track_names=names,
        artists={track: [f"artist-{track}"] for track in names},
        artist_names={f"artist-{track}": name for track, name in names.items()},
        albums={track: f"album-{track}" for track in names},
        album_names={f"album-{track}": name for track, name in names.items()},
        playlists={f"list-{track}": name for track, name in names.items()},
        covers={f"list-{track}": f"https://covers.example/list-{track}.jpg" for track in names},
    )
    # The songs' rows are the mart's, which ranks all four of October first.
    assert _rows(con, "monthly_top") == [
        ("2026-10", "a-id", 1),
        ("2026-10", "m-id-1", 1),
        ("2026-10", "m-id-2", 1),
        ("2026-10", "z-id", 1),
        ("2026-11", "m-id-1", 1),
        ("2026-11", "m-id-2", 1),
    ]

    for tab in TABS:
        ones = _q(con, "number_ones", {"tab": tab})
        assert [(row["year_month"], row["name"], row["plays"]) for row in ones] == [
            ("2026-11", "Gamma", 1),
            # Alpha, whose ID sorts last of the four.
            ("2026-10", "Alpha", 1),
        ], tab
        # A row's cover says which item it is: a playlist's own, and for the other three
        # kinds the cover of the one album it is on. Of the two named Gamma, November's
        # number one is the one whose ID sorts first.
        kind, prefix = ("playlist", "list-") if tab == "playlists" else ("album", "album-")
        assert [row["cover"] for row in ones] == [
            _cover(kind, f"{prefix}{track}", f"https://covers.example/{prefix}{track}.jpg")
            for track in ("m-id-1", "z-id")
        ], tab


def test_the_months_run_from_the_first_plays_month_to_the_last_plays(zone):
    con = _ones_site(zone)
    # The warehouse holds the days of December 2025 and of May 2026, and no play on them.
    held = {month for (month,) in con.execute("select year_month from backtrack.days").fetchall()}
    assert {"2025-12", "2026-05"} <= held
    for tab in ("songs", "artists", "albums"):
        assert [month for month, *_ in _ones(con, tab)] == [
            "2026-04",
            "2026-03",
            "2026-02",
            "2026-01",
        ], tab


def test_the_playlists_months_start_at_the_month_of_the_first_sync(zone):
    con = _ones_site(zone)

    assert _ones(con, "playlists") == [
        ("2026-04", "April 2026", "No counted play this month came from a playlist", "", None),
        ("2026-03", "March 2026", "Mix A", "", 1),
    ]
    assert _note(con, picked("all", tab="playlists"), "months") == (
        "The most played playlist of each New Zealand month, whichever period is picked. "
        "The months start with the first play that says where it was started from, "
        "on 1 Mar 2026."
    )
    # A warehouse the sync has not reached has no month to show.
    con = _site([Play("2026-03-01", "t1")], ONES_LAST_DAY, zone)
    assert _ones(con, "playlists") == []
    assert _ones(con, "songs") == [("2026-03", "March 2026", "T1", "T1 Artist", 1)]


def test_the_number_ones_do_not_follow_the_period_picker(zone):
    con = _chart_site(zone)
    for tab in TABS:
        # `_ones` gives the query the tab and no other picker, so it reads no other. And
        # whatever the period, the rows are those.
        rows = _ones(con, tab)
        assert len(rows) == 2, tab
        for period in PERIODS:
            inputs = picked(period, month="2026-10", custom_from="2026-11-02", tab=tab)
            assert [
                (row["year_month"], row["month_label"], row["name"], row["detail"], row["plays"])
                for row in _q(con, "number_ones", inputs)
            ] == rows, (tab, period)


def test_the_songs_number_ones_are_the_marts_and_the_other_kinds_are_counted_from_the_plays(zone):
    con = crafted_warehouse(ONES_PLAYS, ONES_LAST_DAY, time_zone=zone, **ONES_SITE)
    # The mart is changed by hand, so what the page shows can be told from a recount.
    con.execute("update marts.mart_monthly_top set plays = 99 where year_month = '2026-04'")
    con.execute(
        "delete from marts.mart_monthly_top where year_month = '2026-03' and track_id = 't2'"
    )
    load_sources(con)

    assert [(month, name, plays) for month, _, name, _, plays in _ones(con, "songs")] == [
        ("2026-04", "Alpha", 99),
        ("2026-03", "Zeta", 2),
        ("2026-02", NO_PLAY, None),
        ("2026-01", NO_PLAY, None),
    ]
    # The other three kinds don't read the mart: they are as before.
    assert [(month, name, plays) for month, _, name, _, plays in _ones(con, "albums")][:2] == [
        ("2026-04", "No counted play this month has an album yet", None),
        ("2026-03", "Lp", 2),
    ]
    reading = {name for name, sql in page_queries(CHARTS).items() if "monthly_top" in sql}
    assert reading == {"number_ones"}

    # A month the mart has no row for, though plays count in it, which can't happen while
    # the mart is right. The Songs tab then says the month has no number one, and nothing
    # of a playlist: that sentence is the Playlists tab's alone.
    con = crafted_warehouse(ONES_PLAYS, ONES_LAST_DAY, time_zone=zone, **ONES_SITE)
    con.execute("delete from marts.mart_monthly_top where year_month = '2026-03'")
    load_sources(con)
    assert [(month, name, plays) for month, _, name, _, plays in _ones(con, "songs")][:2] == [
        ("2026-04", "Alpha", 1),
        ("2026-03", NO_PLAY, None),
    ]
    assert [name for _, _, name, _, _ in _ones(con, "playlists")] == [
        "No counted play this month came from a playlist",
        "Mix A",
    ]


def test_on_the_fake_warehouse_the_songs_number_ones_are_those_counted_from_the_plays(
    built, tmp_path, zone
):
    # The `built` warehouse is made by the fake generator, the loader and dbt. It is read
    # here from a copy, since the source step's rows are written beside the marts.
    copy = tmp_path / "listening.duckdb"
    shutil.copy(built["warehouse"], copy)
    con = duckdb.connect(str(copy))
    con.execute(f"set TimeZone = '{zone}'")
    load_sources(con)

    # Each month's most played song, counted here from the play rows: the most plays, then
    # the name that sorts first, then the ID.
    counted = con.execute(
        """
        with per_song as (
            select
                days.year_month,
                plays.track_id,
                coalesce(plays.track_name, '(no name)') as name,
                count(*) as plays
            from backtrack.plays as plays
            inner join backtrack.days as days
                on plays.date_nz = days.day
            where plays.is_counted
            group by all
        )

        select
            year_month,
            arg_min(name, (-plays, name, track_id)) as name,
            cast(max(plays) as integer) as plays
        from per_song
        group by year_month
        order by year_month desc
        """
    ).fetchall()
    ones = _q(con, "number_ones", {"tab": "songs"})
    assert [
        (row["year_month"], row["name"], row["plays"]) for row in ones if row["plays"] is not None
    ] == counted
    # The fake history has months with a number one and months with no counted play, and
    # they run from the first play's month to the last play's with none left out.
    assert len(counted) >= 2
    assert {row["name"] for row in ones if row["plays"] is None} == {NO_PLAY}
    first, last = con.execute(
        "select min(date_nz)[:7], max(date_nz)[:7] from backtrack.plays"
    ).fetchall()[0]
    months = [row["year_month"] for row in ones]
    assert (months[-1], months[0]) == (first, last)
    assert months == sorted(set(months), reverse=True)
    assert len(months) == con.execute(
        "select count(distinct year_month) from backtrack.days where year_month between ? and ?",
        [first, last],
    ).fetchall()[0][0]

    # On every tab the ranking of all time holds each counted play with an item once.
    for tab in TABS:
        ranked = _q(con, "ranking", picked("all", tab=tab))
        with_an_item = [row for row in _q(con, "item_plays", {"tab": tab}) if row["item_id"]]
        assert sum(row["plays"] for row in ranked) == len(with_an_item) > 0, tab
        assert len(_q(con, "top", picked("all", tab=tab))) == min(15, len(ranked)), tab


def test_every_charts_query_runs_on_the_fake_warehouse_behind_every_tab(built, tmp_path):
    # Evidence builds the page with its first tab picked. Every query has the tab's name in
    # its own text, and DuckDB checks the columns of every branch whichever one is picked,
    # so a bad column behind another tab fails the build too: two real builds below show
    # it. A fault that only shows when a branch runs, such as a value that can't be cast,
    # the build would not meet. So each query is run here on the fake warehouse behind each
    # tab, for each period and each grain.
    copy = tmp_path / "listening.duckdb"
    shutil.copy(built["warehouse"], copy)
    con = load_sources(duckdb.connect(str(copy)))
    first, last = con.execute(
        "select min(date_nz), max(date_nz) from backtrack.plays"
    ).fetchall()[0]
    queries = sorted(page_queries(CHARTS))

    ran = 0
    for tab in TABS:
        for period in PERIODS:
            for grain in ("day", "week", "month"):
                inputs = picked(
                    period,
                    month=str(last)[:7],
                    custom_from=str(first),
                    custom_to=str(last),
                    grain=grain,
                    tab=tab,
                )
                for name in queries:
                    rows = _q(con, name, inputs)
                    ran += 1
                    if name in (
                        "build_warning",
                        "first_sync",
                        "freshness",
                        "notes",
                        "period",
                        "playlist_state",
                    ):
                        assert len(rows) == 1, (name, tab, period, grain)
                # The fake history has plays of every kind, so in all time each card of
                # each tab has rows.
                if period in ("all", "custom"):
                    for name in ("top", "top_over_time", "number_ones"):
                        assert _q(con, name, inputs), (name, tab, period, grain)
    assert ran == len(TABS) * len(PERIODS) * 3 * len(queries) == 936


# Playlists, only since the first sync.


def test_a_period_before_the_first_sync_has_a_sentence_and_no_playlist_figure(zone):
    con = _chart_site(zone)

    def state(custom_from, custom_to, site=con):
        inputs = picked("custom", custom_from=custom_from, custom_to=custom_to, tab="playlists")
        (row,) = _q(site, "playlist_state", inputs)
        # The Overview says the same of the same period.
        assert run_page_query(site, OVERVIEW, "playlist_state", inputs) == [row]
        return row, inputs

    # A period that ends the day before the first sync day: a sentence, and no row that
    # could show as a zero.
    before, inputs = state("2026-10-01", "2026-10-19")
    assert before == {
        "state": "before",
        "note": "No playlist figures for this period. Only the sync records which playlist a "
        "play came from, and the first play that says where it was started from is on "
        "20 Oct 2026.",
    }
    for name in ("ranking", "top", "top_over_time"):
        assert _q(con, name, inputs) == [], name
    # The number ones never follow the period: with that period picked they are the rows
    # they always are, from the month of the first sync day on.
    ones = _q(con, "number_ones", inputs)
    assert [(row["year_month"], row["name"], row["plays"]) for row in ones] == [
        ("2026-11", "Road Trip", 3),
        ("2026-10", "Road Trip", 1),
    ]
    assert ones == _q(con, "number_ones", {"tab": "playlists"})

    # A period that starts before it and ends on it says since when it counts.
    partly, _ = state("2026-10-01", "2026-10-20")
    assert partly == {
        "state": "partly",
        "note": "Counted since the first play that says where it was started from, on "
        "20 Oct 2026. Older plays don't say which playlist they came from.",
    }
    since, _ = state("2026-10-20", "2026-11-08")
    assert since == {"state": "since", "note": ""}
    assert _q(con, "first_sync", {}) == [
        {"first_day": "2026-10-20", "first_day_label": "20 Oct 2026"}
    ]

    # A warehouse the sync has not reached: the same sentence stands for every period.
    unsynced = _site([Play(LAST_DAY, "song-a")], LAST_DAY, zone)
    never, inputs = state(LAST_DAY, LAST_DAY, unsynced)
    assert never == {
        "state": "before",
        "note": "No playlist figures yet. Only the sync records which playlist a play came "
        "from, and no play here says where it was started from.",
    }
    assert _q(unsynced, "first_sync", {}) == [{"first_day": None, "first_day_label": None}]
    assert _q(unsynced, "ranking", inputs) == []
    # The number ones stay on the page there too. No month has one, and the sentence above
    # them says why: it names no day, and does not say the warehouse has no plays.
    assert _q(unsynced, "number_ones", inputs) == []
    assert _note(unsynced, inputs, "months") == (
        "The most played playlist of each New Zealand month, whichever period is picked. "
        "No play here says where it was started from, so no month has a number one yet."
    )
    assert len(_q(unsynced, "number_ones", {**inputs, "tab": "songs"})) == 1


def test_the_first_sync_day_is_the_first_play_with_a_context_and_not_the_first_from_a_playlist(
    zone,
):
    # The Overview's rule. Here the first play from a playlist is 10 days after the first
    # play that says where it was started from.
    assert CHART_PLAYS[0] == Play("2026-10-20", "echo", context="album")
    assert min(play.day for play in CHART_PLAYS if play.playlist) == "2026-10-30"
    con = _chart_site(zone)
    assert _q(con, "first_sync", {})[0]["first_day"] == "2026-10-20"
    # A skipped play that says where it was started from sets the day too, as on the
    # Overview: the sync recorded it.
    skipped = Play("2026-10-05", "echo", counted=False, context="album")
    con = _chart_site(zone, plays=[skipped, *CHART_PLAYS])
    assert _q(con, "first_sync", {})[0]["first_day"] == "2026-10-05"


# Covers.

NO_COVER = (
    '<span title="No cover" style="display: block; width: 40px; height: 40px; '
    'background: rgba(128, 128, 128, 0.25)"></span>'
)


# A cover is the background of the square a row with no cover shows, and there is no image
# element. A background whose address does not load is not drawn, in any browser, so a dead
# cover leaves the plain square: nothing is there for a browser to mark as broken. An image
# element that fails is drawn by Chrome as a box with a broken-image icon when it has a
# size, and by WebKit as a question-mark icon whatever its size.
SQUARE = "width: 40px; height: 40px; background: rgba(128, 128, 128, 0.25)"


def _cover_style(address):
    """The square with the cover as its background: whole, in the middle, drawn once."""
    return f"display: block; {SQUARE} url('{address}') center / contain no-repeat"


def _cover(kind, link_id, image):
    """The cover's markup: a link to its album or playlist, with the image as its background."""
    return (
        f'<a href="https://open.spotify.com/{kind}/{link_id}" target="_blank" '
        f'rel="noopener noreferrer" title="Open on Spotify" '
        f'aria-label="Cover: open on Spotify" style="{_cover_style(image)}"></a>'
    )


def _album_cover(album):
    return _cover("album", album, f"https://covers.example/{album}.jpg")


def test_a_cover_is_the_warehouses_image_whole_and_linked_to_its_album_or_playlist(zone):
    con = _chart_site(zone)

    def covers(tab):
        return {row["name"]: row["cover"] for row in _q(con, "top", picked("7d", tab=tab))}

    assert covers("songs") == {
        # A song's cover is its album's. Drone has no album yet: a plain square, no link.
        "Drone": NO_COVER,
        "Anthem": _album_cover("debut"),
        "Ballad": _album_cover("debut"),
        "Chant": _album_cover("second"),
        "Echo": _album_cover("single"),
    }
    assert covers("albums") == {
        "Debut": _album_cover("debut"),
        "Second": _album_cover("second"),
        "Single": _album_cover("single"),
    }
    assert covers("playlists") == {
        "Road Trip": _cover("playlist", "road-trip", "https://covers.example/road-trip.jpg"),
        # A playlist Spotify made has no image the sync could read.
        "Spotify-made playlist": NO_COVER,
    }
    # Read from the rows the page's query gave, not from this file's own markup. A cover is
    # one link and nothing in it: no image element, so nothing a browser could draw as a
    # broken image when the address does not load.
    tags = _Tags()
    tags.feed(covers("songs")["Anthem"])
    ((tag, link),) = tags.tags
    assert tag == "a"
    assert covers("songs")["Anthem"].endswith('"></a>')
    assert link["href"] == "https://open.spotify.com/album/debut"
    # The link has words for what it is, since it holds no text.
    assert (link["title"], link["aria-label"]) == ("Open on Spotify", "Cover: open on Spotify")
    # The link is the square of a row with no cover, with the image as its background: whole
    # (`contain` scales it to fit and never crops), in the middle, drawn once, with nothing
    # over it. An address that does not load leaves the square as it is.
    assert link["style"] == (
        "display: block; width: 40px; height: 40px; background: rgba(128, 128, 128, 0.25) "
        "url('https://covers.example/debut.jpg') center / contain no-repeat"
    )
    assert covers("songs")["Drone"] == (
        '<span title="No cover" style="display: block; width: 40px; height: 40px; '
        'background: rgba(128, 128, 128, 0.25)"></span>'
    )
    for tab in TABS:
        for name in ("top", "number_ones"):
            for row in _q(con, name, picked("all", tab=tab)):
                assert "<img" not in row["cover"], (tab, name)
                assert row["cover"].count("<") == 2, (tab, name)
    # The number ones show the same covers.
    assert [row["cover"] for row in _q(con, "number_ones", {"tab": "songs"})] == [
        NO_COVER,
        _album_cover("single"),
    ]
    assert [row["cover"] for row in _q(con, "number_ones", {"tab": "playlists"})] == [
        _cover("playlist", "road-trip", "https://covers.example/road-trip.jpg")
    ] * 2


def test_an_artists_cover_is_the_cover_of_their_most_played_album(zone):
    # Ada: one counted play and four skipped ones on "early", three plays on "hit", and
    # five on "bare", an album with no image. Bea: two plays each on two albums whose
    # names sort the other way round from their IDs.
    plays = (
        [Play("2026-01-05", "on-early")]
        + [Play("2026-01-06", "on-hit")] * 3
        + [Play("2026-01-07", "on-early", counted=False, skipped=True)] * 4
        + [Play("2026-01-08", "on-bare")] * 5
        + [Play("2026-01-09", "on-zulu")] * 2
        + [Play("2026-01-10", "on-alfa")] * 2
    )
    on = {"on-early": "early", "on-hit": "hit", "on-bare": "bare", "on-zulu": "zulu"}
    on["on-alfa"] = "alfa"
    by = {"zulu": "bea", "alfa": "bea"}
    con = _site(
        plays,
        "2026-01-31",
        zone,
        artists={track: [by.get(album, "ada")] for track, album in on.items()},
        albums=on,
        album_names={"zulu": "Alpha LP", "alfa": "Zebra LP"},
        covers={"bare": None},
    )

    def covers(inputs):
        return {row["name"]: row["cover"] for row in _q(con, "top", {**inputs, "tab": "artists"})}

    assert covers(picked("all")) == {
        # The most counted plays among the albums that have an image.
        "Ada": _album_cover("hit"),
        # A tie goes to the album name that sorts first.
        "Bea": _album_cover("zulu"),
    }
    # It is the artist's picture, whatever period is picked: on 5 January only "early" was
    # played.
    one_day = picked("custom", custom_from="2026-01-05", custom_to="2026-01-05")
    assert covers(one_day) == {"Ada": _album_cover("hit")}
    assert [row["cover"] for row in _q(con, "number_ones", {"tab": "artists"})] == [
        _album_cover("hit")
    ]


def test_an_artists_cover_is_an_album_of_their_own_before_one_they_are_only_on(zone):
    # "various" is a compilation by someone else, Vee, who has no song on it. Cy's song on
    # it has 3 plays and the one on Cy's own album 2. Dee and Eve have a song on it and one
    # on an album of their own that has no image: Dee's has an empty address, Eve's none.
    # Fay's two own albums tie on a play each, and the compilation has 2 plays of hers.
    plays = (
        [Play("2026-01-05", "cy-on-various")] * 3
        + [Play("2026-01-06", "cy-on-own")] * 2
        + [Play("2026-01-07", "dee-on-various")]
        + [Play("2026-01-08", "dee-on-bare")] * 4
        + [Play("2026-01-09", "eve-on-various")]
        + [Play("2026-01-10", "eve-on-none")] * 4
        + [Play("2026-01-11", "fay-on-various")] * 2
        + [Play("2026-01-12", "fay-on-zulu"), Play("2026-01-13", "fay-on-alfa")]
    )
    on = {
        "cy-on-various": "various",
        "cy-on-own": "cy-own",
        "dee-on-various": "various",
        "dee-on-bare": "dee-bare",
        "eve-on-various": "various",
        "eve-on-none": "eve-none",
        "fay-on-various": "various",
        "fay-on-zulu": "fay-zulu",
        "fay-on-alfa": "fay-alfa",
    }
    con = _site(
        plays,
        "2026-01-31",
        zone,
        artists={track: [track.split("-")[0]] for track in on},
        albums=on,
        album_names={"fay-zulu": "Alpha LP", "fay-alfa": "Zebra LP"},
        album_artists={
            "various": ["vee"],
            "cy-own": ["cy"],
            "dee-bare": ["dee"],
            "eve-none": ["eve"],
            "fay-zulu": ["fay"],
            "fay-alfa": ["fay"],
        },
        covers={"dee-bare": "", "eve-none": None},
    )
    # The albums' own artists are as crafted: the compilation is Vee's alone.
    assert con.execute(
        "select album_id, artist_id from backtrack.albums order by all"
    ).fetchall() == [
        ("cy-own", "cy"),
        ("dee-bare", "dee"),
        ("eve-none", "eve"),
        ("fay-alfa", "fay"),
        ("fay-zulu", "fay"),
        ("various", "vee"),
    ]

    rows = _q(con, "top", picked("all", tab="artists"))
    assert {row["name"]: row["cover"] for row in rows} == {
        # Cy's own album, though the compilation has more plays of Cy's.
        "Cy": _album_cover("cy-own"),
        # No album of their own has an image, whether its address is empty or not there:
        # the most played album their songs are on that has one.
        "Dee": _album_cover("various"),
        "Eve": _album_cover("various"),
        # Two own albums tie: the album name that sorts first, though its ID sorts second,
        # and not the compilation, which has more plays of hers than either.
        "Fay": _album_cover("fay-zulu"),
    }
    # Vee is the primary artist of no song, so Vee has no row, and the compilation's plays
    # are its songs' artists' plays.
    assert [(row["name"], row["plays"]) for row in rows] == [
        ("Cy", 5),
        ("Dee", 5),
        ("Eve", 5),
        ("Fay", 4),
    ]
    assert [row["cover"] for row in _q(con, "number_ones", {"tab": "artists"})] == [
        _album_cover("cy-own")
    ]


class _Tags(HTMLParser):
    """Every tag of a piece of markup with its attributes, as a browser would read them."""

    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def test_the_cover_writes_out_every_character_that_could_end_an_attribute(zone):
    hostile_id = """al"bum<1>&'x'"""
    # An address with a space, round and angle brackets, both quotes, a backslash, and a
    # new line followed by what would be a style of its own.
    hostile_url = """https://covers.example/a (1).jpg?x=1&y="2"<3>'4'""" + "\\5\n;top:0\t\r\f"
    plays = [
        Play(LAST_DAY, "song-a", playlist=hostile_id),
        Play(LAST_DAY, "song-b"),
        Play(LAST_DAY, "song-c"),
    ]
    con = _site(
        plays,
        LAST_DAY,
        zone,
        albums={"song-a": hostile_id, "song-b": "no-image", "song-c": "empty-image"},
        covers={hostile_id: hostile_url, "no-image": None, "empty-image": ""},
    )

    covers = {row["name"]: row["cover"] for row in _q(con, "top", picked("all", tab="songs"))}
    written_id = "al&quot;bum&lt;1&gt;&amp;&#39;x&#39;"
    # The address sits in a style, inside `url('…')`, so it is read twice: as an attribute
    # and then as a style. `&` is written as its entity. Every character that could end the
    # address there, or that a style reads as something else, is written as its percent
    # code, which an address may hold in place of the character.
    written_url = (
        "https://covers.example/a%20%281%29.jpg?x=1&amp;y=%222%22%3C3%3E%274%27"
        "%5C5%0A;top:0%09%0D%0C"
    )
    assert covers["Song A"] == _cover("album", written_id, written_url)
    (playlist,) = _q(con, "top", picked("all", tab="playlists"))
    assert playlist["cover"] == _cover("playlist", written_id, written_url)

    # Read as a browser reads it, the markup is still one link, with the warehouse's own ID
    # in its address and one style that is the square with one address in it.
    in_the_style = written_url.replace("&amp;", "&")
    for kind, cover in (("album", covers["Song A"]), ("playlist", playlist["cover"])):
        tags = _Tags()
        tags.feed(cover)
        assert tags.tags == [
            (
                "a",
                {
                    "href": f"https://open.spotify.com/{kind}/{hostile_id}",
                    "target": "_blank",
                    "rel": "noopener noreferrer",
                    "title": "Open on Spotify",
                    "aria-label": "Cover: open on Spotify",
                    "style": _cover_style(in_the_style),
                },
            )
        ]
    # Nothing in the address as the style reads it can end the quoted address, start an
    # escape or break the line, and it is still the warehouse's address.
    assert not re.search(r"""['"\\()<>\s]""", in_the_style)
    assert urllib.parse.unquote(in_the_style) == hostile_url
    # No address, or an empty one, is no image: the plain square, and never an image
    # with nothing to show.
    assert covers["Song B"] == covers["Song C"] == NO_COVER


def test_each_page_with_covers_tells_the_browser_to_send_no_referrer():
    # A browser that asks another server for a picture says, by default, which site asked:
    # the site's address, which with `make dashboard PHONE=1` is the laptop's own on the home
    # network. A cover drawn as a background can't carry a policy of its own, as an image
    # element could, so the page sets one for everything it asks for, with one tag.
    #
    # The tag is written straight on the page and so lands in the page's body. A page can't
    # put it in the head: Evidence writes each page's one `<svelte:head>` itself, and the
    # build stops at a second ("A component can only have one <svelte:head> tag"). Chrome
    # follows the tag where it is: a look at a built site shows no Referer on a cover's
    # request.
    #
    # The three detail pages show covers too, so each holds the same tag in the same place.
    with_covers = [CHARTS, "artist.md", "playlist.md", "song.md"]
    policy = '<meta name="referrer" content="no-referrer" />\n'
    for page in with_covers:
        text = _page_text(page)
        assert text.count(policy) == 1, page
        assert text.count("<meta") == 1, page
        assert "svelte:head" not in text, page
        # It stands before the first query, on a line of its own, and in no block that
        # could leave it out: it is read before any cover is asked for.
        before = text.split("```sql", 1)[0]
        assert before.endswith("---\n\n" + policy + "\n"), page
        assert "{#if" not in before, page
        # And the page is one of those the no-address rule lets a cover's link through on.
        assert f"dashboard/pages/{page}" in PAGES_WITH_COVERS, page
    # No other page asks another server for anything, so no other page has the tag.
    others = [path.name for path in sorted(PAGES.glob("*.md")) if path.name not in with_covers]
    assert others
    for page in others:
        assert "<meta" not in _page_text(page), page
        assert "svelte:head" not in _page_text(page), page


HOSTILE ="<b>Bold</b> & \"quoted\" 'single' <img src=x onerror=alert(1)>"


def test_a_name_reaches_the_page_as_its_own_text_and_is_in_no_markup(zone):
    con = _site(
        [Play(LAST_DAY, "song-a", playlist="mix-a")],
        LAST_DAY,
        zone,
        track_names={"song-a": HOSTILE},
        artists={"song-a": ["someone"]},
        artist_names={"someone": HOSTILE},
        albums={"song-a": "an-album"},
        album_names={"an-album": HOSTILE},
        playlists={"mix-a": HOSTILE},
        playlist_owners={"mix-a": HOSTILE},
        covers={"mix-a": "https://covers.example/mix-a.jpg"},
    )

    for tab in TABS:
        inputs = picked("all", tab=tab)
        # The queries hand the name over untouched: the table and the chart show a value as
        # text. The one column shown as markup, the cover, holds no part of any name.
        (row,) = _q(con, "top", inputs)
        assert row["name"] == HOSTILE, tab
        assert row["detail"] == ("" if tab == "artists" else HOSTILE), tab
        assert list(_lines(con, inputs)) == [f"#1 {HOSTILE}"], tab
        (one,) = _q(con, "number_ones", {"tab": tab})
        assert one["name"] == HOSTILE, tab
        for cover in (row["cover"], one["cover"]):
            assert cover.startswith('<a href="https://open.spotify.com/'), tab
            for part in ("Bold", "quoted", "single", "onerror"):
                assert part not in cover, (tab, part)
    # Only the cover is drawn as markup, in both tables, and the chart's tooltip is
    # Evidence's chart library's own, which writes a name as text. Evidence's tooltip puts
    # a line's name into markup as it is.
    text = _page_text(CHARTS)
    assert text.count("contentType=html") == text.count("<Column id=cover ") == 2
    assert text.count("echartsOptions={{tooltip: {formatter: null}, ") == 1
    assert text.count("echartsOptions=") == 1


# What the page holds besides its queries.

# The two columns of names, as both tables have them. A name is a link to its own page
# where its kind has one: a song's, an artist's and a playlist's name, and the artist
# beside a song or an album. An album has no page and a playlist's owner is no artist, so
# on those tabs the column is plain text: Evidence's link column would draw every cell of
# it in the link's colour. A column put in by an `{#if}` after the table is drawn would
# go to the table's far end, so each table is inside a `{#key}` on the tab: picking a tab
# draws it afresh, with its columns in the order written.
NAME_COLUMNS = """{#if inputs.tab === 'albums'}
    <Column id=name title="Name" wrap=true />
{:else}
    <Column id=name_link title="Name" contentType=link linkLabel=name wrap=true />
{/if}
{#if inputs.tab === 'songs' || inputs.tab === 'albums'}
    <Column id=detail_link title="By" contentType=link linkLabel=detail wrap=true />
{:else}
    <Column id=detail title="By" wrap=true />
{/if}
"""
TOP_TABLE = (
    "{#key inputs.tab}\n"
    "<DataTable data={top} rows=15 downloadable=false sortable=false emptySet=pass "
    'emptyMessage="No {inputs.tab} to rank in this period.">'
    """
    <Column id=rank title="#" align=left fmt=num0 />
    <Column id=moved title="Moved" />
    <Column id=cover title="Cover" contentType=html />
"""
    + NAME_COLUMNS
    + """    <Column id=plays title="Plays" fmt=num0 />
    <Column id=share title="Share" fmt=pct1 />
    <Column id=trend title="Trend" contentType=sparkline sparkX=part sparkY=plays />
</DataTable>
{/key}
"""
)
# A line chart, written as the two components Evidence's own LineChart is made of. LineChart
# does not hand `showAllXAxisLabels` on, and without it an axis of text draws every label,
# each cut down to a letter or two: 30 days read "1… 1… 1…". The Chart takes it, as the
# Overview's bar chart does, and then shows only the labels that fit. A line's first and
# last points sit on the chart's edges, where a label centred on them is cut in half, so
# those two labels are lined up inwards. The tooltip is the chart library's own, which
# writes a name as text: Evidence's puts a line's name into markup as it is. A count of
# plays is a whole number, so the scale steps in whole plays: left alone, a chart of two
# or three plays a day steps in halves and rounds their labels, and reads 0, 1, 1, 2, 2, 3.
CHART_OPTIONS = (
    "{{tooltip: {formatter: null}, "
    "xAxis: {axisLabel: {alignMinLabel: 'left', alignMaxLabel: 'right'}}, "
    "yAxis: {minInterval: 1}}}"
)
CHART = (
    "<Chart data={top_over_time} x=label y=plays yFmt=num0 series=line sort=false legend=true "
    'showAllXAxisLabels=false chartType="Line Chart" title="The top 4 {inputs.tab}, plays per '
    f'{{inputs.grain}}" yAxisTitle="Plays" echartsOptions={CHART_OPTIONS} '
    'emptySet=pass emptyMessage="No {inputs.tab} to draw in this period.">\n'
    "    <Line markers=true />\n"
    "</Chart>\n"
)
# The table has no rows on the Playlists tab of a warehouse the sync has not reached, which
# has plays all the same: its empty state says nothing of plays.
ONES_TABLE = (
    "{#key inputs.tab}\n"
    "<DataTable data={number_ones} rows=12 downloadable=false sortable=false emptySet=pass "
    'emptyMessage="No month has a number one yet.">'
    """
    <Column id=month_label title="Month" />
    <Column id=cover title="Cover" contentType=html />
"""
    + NAME_COLUMNS
    + """    <Column id=plays title="Plays" fmt=num0 />
</DataTable>
{/key}
"""
)
BEFORE_THE_FIRST_SYNC = (
    "{#if inputs.tab === 'playlists' && playlist_state[0]?.state === 'before'}\n"
    "\n"
    "<Value data={playlist_state} column=note />\n"
    "\n"
    "{:else}\n"
)


def test_the_page_has_four_tabs_with_songs_first_and_one_set_of_three_cards():
    text = _page_text(CHARTS)
    (group,) = re.findall(
        r"<ButtonGroup name=tab display=tabs>\n(.*?)</ButtonGroup>", text, re.DOTALL
    )
    assert re.findall(
        r'<ButtonGroupItem valueLabel="([^"]+)" value="([^"]+)"( default)? />', group
    ) == [
        ("Songs", "songs", " default"),
        ("Artists", "artists", ""),
        ("Albums", "albums", ""),
        ("Playlists", "playlists", ""),
    ]
    # The tabs are a picker that every card's query reads, and not four copies of the
    # cards: each card is on the page once, and so is each picker. A picker inside an
    # `{#if}` that is off would stop every query that reads it, so none is in one.
    tabs, cards = text[text.index("<ButtonGroup name=tab") :].split(BEFORE_THE_FIRST_SYNC, 1)
    assert tabs.strip().endswith("</ButtonGroup>")
    for picker in ("<ButtonGroup", "<Dropdown", "<TextInput"):
        assert picker not in cards, picker
    assert text.count("<ButtonGroup ") == 3
    # In place of the top 15 and of the top 4 over time, the Playlists tab has one sentence
    # when the period ends before the first sync day. Otherwise those two cards, in order.
    of_the_period, closed, always = cards.partition(
        "\n{/if}\n\n## The number one of every month\n"
    )
    assert closed
    assert [of_the_period.count(card) for card in (TOP_TABLE, CHART)] == [1, 1]
    assert of_the_period.index(TOP_TABLE) < of_the_period.index(CHART)
    # The `{/if}` comes straight after the chart.
    assert of_the_period.endswith(CHART)
    # The number ones never follow the period, so no `{#if}` holds them: they are on the
    # page whatever is picked, the period before the first sync day included.
    assert always.count(ONES_TABLE) == 1
    assert always.rstrip().endswith(ONES_TABLE.rstrip())
    # The only `{#if}` after the heading is inside the table, around its two columns of
    # names: none holds the table itself.
    around = always.replace(ONES_TABLE, "")
    assert "{#if" not in around and "{/if}" not in around and "{:else}" not in around
    assert ONES_TABLE.count("{#if") == TOP_TABLE.count("{#if") == NAME_COLUMNS.count("{#if") == 2
    # A `{#key}` holds each table and nothing else, and no other is on the page.
    assert text.count("{#key ") == text.count("{#key inputs.tab}\n<DataTable ") == 2
    assert text.count("{/key}") == text.count("</DataTable>\n{/key}\n") == 2
    assert ONES_TABLE not in of_the_period
    assert "The number one of every month" not in of_the_period
    assert (cards.count("<DataTable "), cards.count("<Chart "), cards.count("<Line ")) == (2, 1, 1)
    assert text.count("<DataTable ") == 2
    # A period that starts before the first sync day says since when the tab counts.
    assert (
        "{#if inputs.tab === 'playlists' && playlist_state[0]?.state === 'partly'}\n"
        "\n"
        "<Value data={playlist_state} column=note />\n"
        "\n"
        "{/if}\n"
    ) in of_the_period
    # Each sentence the notes query writes is shown: the three about the period with its
    # cards, and the one about the number ones with them.
    for column in ("rule", "moves", "share"):
        assert of_the_period.count(f"<Value data={{notes}} column={column} />") == 1, column
        assert f"column={column} " not in always, column
    assert always.count("<Value data={notes} column=months />") == 1
    assert "column=months " not in of_the_period


def test_the_nav_lists_the_overview_then_charts_then_data_health():
    # Evidence's nav has the index page first, whatever it holds, and then the other pages
    # by their `sidebar_position`. A page with none comes after those with one, by its
    # title, so every page but the index says its place. The built nav is read in the real
    # build below.
    def front_matter(page):
        _, front, _ = _page_text(page).split("---\n", 2)
        return dict(line.split(": ", 1) for line in front.splitlines())

    # The Habits page came after this one, between it and Data health
    # (tests/test_dashboard_habits.py). The three detail pages are not in the nav: each
    # says so (tests/test_dashboard_details.py).
    pages = sorted(path.name for path in PAGES.glob("*.md"))
    assert pages == [
        "artist.md",
        CHARTS,
        "data-health.md",
        "habits.md",
        OVERVIEW,
        "playlist.md",
        "song.md",
    ]
    assert front_matter(OVERVIEW) == {"title": "Overview"}
    assert front_matter(CHARTS) == {"title": "Charts", "sidebar_position": "1"}
    assert front_matter("data-health.md") == {"title": "Data health", "sidebar_position": "3"}


def test_the_queries_behind_a_sentence_always_give_a_row_and_the_cards_none_with_no_play(zone):
    # A component handed no rows is an error in the strict build unless it says what to
    # show then. The three cards do (tests/test_dashboard_pages.py holds every component of
    # every page to it). The queries a sentence reads give a row whatever is picked.
    con = _site([], LAST_DAY, zone)
    for tab in TABS:
        for period in PERIODS:
            inputs = picked(
                period, month="2026-11", custom_from=LAST_DAY, custom_to=LAST_DAY, tab=tab
            )
            for name in ("period", "playlist_state", "first_sync"):
                assert len(_q(con, name, inputs)) == 1, (name, tab, period)
            (notes,) = _q(con, "notes", inputs)
            assert all(isinstance(note, str) and note for note in notes.values()), (tab, period)
            for name in ("item_plays", "items", "ranking", "top", "top_over_time", "number_ones"):
                assert _q(con, name, inputs) == [], (name, tab, period)
    assert len(_q(con, "freshness", {})) == 1
    # The warning every page holds: one row, and no failure in the default results file.
    assert _q(con, "build_warning", {})[0]["failed"] == 0
    assert len(_q(con, "months", {})) == 1

    # A month the warehouse doesn't hold picks no days: sentences still, and no card rows.
    con = _chart_site(zone)
    for tab in TABS:
        nothing = picked("month", month="1999-01", tab=tab)
        (notes,) = _q(con, "notes", nothing)
        assert all(isinstance(note, str) and note for note in notes.values()), tab
        assert _q(con, "top", nothing) == [], tab
        assert _q(con, "top_over_time", nothing) == [], tab
        # The number ones don't follow the period: they are still there.
        assert len(_q(con, "number_ones", nothing)) == 2, tab


def test_every_query_of_the_charts_page_is_one_this_file_runs():
    # A query added to the page with no test here would count unchecked. Each one is named
    # here, and each is run above by its name.
    queries = sorted(page_queries(CHARTS))
    assert queries == [
        "build_warning",
        "first_sync",
        "freshness",
        "item_plays",
        "items",
        "months",
        "notes",
        "number_ones",
        "period",
        "playlist_state",
        "ranking",
        "top",
        "top_over_time",
    ]
    this_file = Path(__file__).read_text(encoding="utf-8")
    for name in queries:
        assert re.search(rf'_q\(\s*\w+,\s*"{name}"', this_file), name
    # Each compiles with the pickers alone: none reads a value the page has no picker for.
    for name in queries:
        assert "${" not in compiled(page_queries(CHARTS), name, picked("7d"))


# Real builds, with Evidence itself, on crafted warehouses. They need Node and the installed
# packages, so they run on the laptop and are skipped in CI's `test` job, which has neither.

# Nothing was played in the 30 days before 8 November 2026, and no play says where it was
# started from.
QUIET_PLAYS = [Play(f"2026-0{month}-01", "song-a") for month in range(1, 9)]


@needs_node
def test_the_strict_build_draws_the_charts_page_on_a_period_with_no_plays_at_all(tmp_path):
    result, build = strict_build(tmp_path, QUIET_PLAYS, LAST_DAY)

    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    # No query of any page failed: the build printed no line that says one did.
    assert QUERY_FAILED not in result.stdout + result.stderr
    charts = built_text(build, "charts").replace("&#39;", "'")
    # The page as it first loads: the Songs tab on the last 30 days. A table's rows and a
    # chart are drawn in the browser, so the built file holds a card only when it is empty.
    assert "Data as of 8 November 2026" in charts
    assert "Showing 10 Oct 2026 to 8 Nov 2026" in charts
    assert "A song's plays are its counted plays in the period." in charts
    assert "No songs to rank in this period." in charts
    assert "No songs to draw in this period." in charts
    assert "Moved is each row's rank against its rank in the 30 days before:" in charts
    assert "Share is each row's part of all the period's counted plays." in charts
    assert "The most played song of each New Zealand month, whichever period is picked." in charts
    # The number ones are not the period's: the table is drawn, with no empty state.
    assert "No month has a number one yet." not in charts

    # The nav lists the pages in order. Evidence names the first after its place and not
    # after its title: the Overview is "Home" there.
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


@needs_node
def test_the_strict_build_passes_on_a_warehouse_whose_names_look_like_markup(tmp_path):
    """The build takes such names: it passes, and no query fails on them.

    This test does not show that a name is drawn as text and never as markup, and it can't.
    A table's rows and the chart are drawn in the browser, so the built files hold no name
    at all, whichever way the page would draw one. That a name is text is held by two
    other things. One is the pin in
    `test_a_name_reaches_the_page_as_its_own_text_and_is_in_no_markup`: only the two cover
    columns are drawn as markup, no part of a name is in a cover, and the chart's tooltip is
    the chart library's own, which writes text. The other is a look with a real browser at
    a site built from names like these, on all four tabs, in the number ones, the legend
    and the tooltip.
    """
    result, build = strict_build(
        tmp_path,
        [Play(LAST_DAY, "song-a", playlist="mix-a")],
        LAST_DAY,
        track_names={"song-a": HOSTILE},
        artists={"song-a": ["someone"]},
        artist_names={"someone": HOSTILE},
        albums={"song-a": "an-album"},
        album_names={"an-album": HOSTILE},
        playlists={"mix-a": HOSTILE},
        playlist_owners={"mix-a": HOSTILE},
    )

    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert QUERY_FAILED not in result.stdout + result.stderr
    # The built files hold none of a name's tags. That is so because they hold no row, and
    # it would still be so if the Name column were drawn as markup.
    for page in ("", "charts"):
        html = (build / page / "index.html").read_text(encoding="utf-8")
        assert "<b>Bold</b>" not in html, page
        assert "<img src=x" not in html, page


@needs_node
@pytest.mark.parametrize(
    ("query", "good", "bad"),
    [
        # Behind the Playlists tab: the build draws the Songs tab and never reads it.
        ("item_plays", "when 'playlists' then playlist_id", "when 'playlists' then playlist_idd"),
        # Behind the Albums tab.
        (
            "items",
            "coalesce(nullif(albums.artist_name, ''), '(no name)')",
            "coalesce(nullif(albums.artist_named, ''), '(no name)')",
        ),
    ],
)
def test_a_bad_column_behind_a_tab_the_build_does_not_draw_still_fails_its_query(
    tmp_path, query, good, bad
):
    def plant(page):
        assert page.count(good) == 1
        return page.replace(good, bad)

    result, _ = strict_build(
        tmp_path, CHART_PLAYS, LAST_DAY, change_page=plant, page=CHARTS, **CHART_SITE
    )

    # Evidence prints the line `make dashboard-build` looks for, naming the query. The
    # Makefile then fails and removes the site (tests/test_dashboard_make.py).
    printed = (result.stdout + result.stderr).splitlines()
    named = [line for line in printed if QUERY_FAILED in line]
    assert any(line.strip().startswith(f"{query} |") for line in named), printed[-40:]


# A long history, on the laptop and only when asked for:
#   BACKTRACK_LONG_HISTORY=1 .venv/bin/python -m pytest tests/test_dashboard_charts.py -k long -s
LONG_FIRST_DAY = datetime.date(2015, 1, 1)
LONG_LAST_DAY = datetime.date(2026, 12, 31)
LONG_PLAYS = 250_000


def long_history(path):
    """A crafted warehouse of 12 years and about 250,000 plays, in a file at `path`.

    About 57 plays a day over 6,000 tracks, a few of them played far more than the rest,
    on 1,500 albums by 800 artists. One play in ten is skipped. The sync starts on
    1 November 2026: from then on a play says where it was started from, half of them one
    of 40 playlists. The plays are made from a fixed seed, so every run has the same ones.
    """
    rng = random.Random(6)
    days = (LONG_LAST_DAY - LONG_FIRST_DAY).days + 1
    first_sync = datetime.date(2026, 11, 1)
    tracks = [f"track-{number:04d}" for number in range(6_000)]
    weights = [1 / (rank + 10) for rank in range(len(tracks))]
    plays = []
    for track, day_number in zip(
        rng.choices(tracks, weights=weights, k=LONG_PLAYS),
        sorted(rng.randrange(days) for _ in range(LONG_PLAYS)),
        strict=True,
    ):
        day = LONG_FIRST_DAY + datetime.timedelta(days=day_number)
        synced = day >= first_sync
        plays.append(
            Play(
                day.isoformat(),
                track,
                hour=rng.randrange(24),
                counted=rng.random() >= 0.1,
                playlist=f"list-{rng.randrange(40):02d}" if synced and rng.random() < 0.5 else None,
                context="album" if synced else None,
            )
        )
    numbers = {track: number for number, track in enumerate(tracks)}
    crafted_warehouse(
        plays,
        LONG_LAST_DAY.isoformat(),
        first_day=LONG_FIRST_DAY.isoformat(),
        artists={track: [f"artist-{number % 800:03d}"] for track, number in numbers.items()},
        albums={track: f"album-{number % 1_500:04d}" for track, number in numbers.items()},
        path=path,
    ).close()
    return path


@needs_node
@pytest.mark.skipif(
    os.environ.get("BACKTRACK_LONG_HISTORY") != "1",
    reason="a laptop-only check of some minutes: set BACKTRACK_LONG_HISTORY=1 to run it",
)
def test_a_history_of_12_years_and_250_000_plays_builds_in_under_five_minutes(tmp_path):
    warehouse = long_history(tmp_path / "listening.duckdb")
    con = duckdb.connect(str(warehouse), read_only=True)
    (plays, first, last) = con.execute(
        "select count(*), min(date_nz), max(date_nz) from marts.fct_plays"
    ).fetchall()[0]
    con.close()
    assert plays == LONG_PLAYS
    assert (last - first).days > 11.9 * 365

    started = time.monotonic()
    result, build = build_site(tmp_path, warehouse)
    seconds = time.monotonic() - started

    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert QUERY_FAILED not in result.stdout + result.stderr
    assert (build / "charts" / "index.html").is_file()
    print(f"\nlong history: {plays} plays from {first} to {last} built in {seconds:.0f} s")
    assert seconds < 300
