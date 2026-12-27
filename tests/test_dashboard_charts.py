"""What the source queries give the dashboard's Charts page.

As in tests/test_dashboard_pages.py, each test makes a small warehouse of plays whose
answer is worked out by hand and runs the source queries on it. Every test that involves a
day runs under three session time zones. None of this needs Node.
"""

import pytest
from dashboard_pages import ZONES, Play, crafted_warehouse, load_sources, source_queries
from test_dashboard import Table, _reads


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

    assert _columns(con, "albums") == ["album_id", "album_name", "artist_name", "image_url"]
    assert _rows(con, "albums") == [
        # Two artists are credited: one row all the same, under the first.
        ("duet", "The Duet", "Lead", "https://covers.example/duet.jpg"),
        # An album with no artist and no image is still an album.
        ("plain", "Plain", None, None),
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

    assert _rows(con, "albums") == [(None, None, None, None)]
    assert _rows(con, "monthly_top") == [(None, None, None)]
    assert _rows(con, "playlists") == [(None, None, None, None, None)]
