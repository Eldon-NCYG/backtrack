"""The catalogue's staging models: `stg_tracks`, `stg_albums`, `stg_track_artists` and
`stg_album_artists`. A track, an album and an artist credit are read out of the plays in
raw.plays_api, and each model keeps the newest copy of its own thing. All four read the
found answers of the track lookups too, in raw.tracks, for a track the API never returned
(ADR 0033). `stg_tracks` also reads raw.plays_export, for the name of a track only the
export has (ADR 0032).

Two warehouses are read here, both in temp folders and neither with a real play in it:

- the fake week (`built`, from conftest.py). Every copy of a fake track is the same, so it
  shows what the models read and not which copy they keep. What they should hold is worked
  out from the generator's own track objects, not from the warehouse. It has a fake export
  too, with a few tracks the fake API never returned, and fake answers for most of those.
- a crafted one (`crafted`): a copy of the fake warehouse whose raw.plays_api is emptied
  and filled with invented rows, one for each case the fake week doesn't have: a track or
  an album whose details differ between copies, ties, missing lists, a month-only date.
  Its raw.tracks is emptied and filled the same way, with a lookup answer for each case
  the fake answers don't have. Its raw.plays_export is emptied, so every track in it is
  one the API returned or one a lookup answer describes.

Timestamps are read as microseconds since 1970, so nothing a test compares depends on the
time zone of the machine running it.
"""

import json
import shutil
from datetime import UTC, datetime, timedelta

import duckdb
import pytest
from dbt_runs import TRANSFORM, manifest, not_passed, raw_snapshot, run_dbt, statuses

from ingestion.api import fake_api
from ingestion.export import fake_export
from ingestion.lookups import fake_tracks

# The four models, each with exactly the columns it should have, in order. stg_tracks
# gained `source` with the union (ADR 0032): it says which tracks only the export has.
COLUMNS = {
    "stg_tracks": [
        "track_id",
        "track_uri",
        "track_name",
        "isrc",
        "duration_ms",
        "album_id",
        "source",
        "fetched_at",
        "source_file",
    ],
    "stg_albums": [
        "album_id",
        "album_name",
        "album_type",
        "release_date",
        "release_date_precision",
        "release_year",
        "total_tracks",
        "album_image_url",
        "fetched_at",
        "source_file",
    ],
    "stg_track_artists": ["track_id", "artist_id", "artist_name", "artist_position", "fetched_at"],
    "stg_album_artists": ["album_id", "artist_id", "artist_name", "artist_position", "fetched_at"],
}
KEYS = {
    "stg_tracks": ["track_id"],
    "stg_albums": ["album_id"],
    "stg_track_artists": ["track_id", "artist_id"],
    "stg_album_artists": ["album_id", "artist_id"],
}
# What one row is, as each model's description must say it.
GRAINS = {
    "stg_tracks": "Grain: one row per track.",
    "stg_albums": "Grain: one row per album.",
    "stg_track_artists": "Grain: one row per artist credit on a track.",
    "stg_album_artists": "Grain: one row per artist credit on an album.",
}
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
ZONES = ["UTC", "America/Los_Angeles", "Pacific/Auckland", "Asia/Tokyo"]


def model_id(model):
    return f"model.backtrack.{model}"


def microseconds(moment):
    """An ISO time ending in Z, as microseconds since 1970: what DuckDB's epoch_us gives."""
    return (datetime.fromisoformat(moment.replace("Z", "+00:00")) - EPOCH) // timedelta(
        microseconds=1
    )


def query(warehouse, sql):
    con = duckdb.connect(str(warehouse), read_only=True)
    rows = con.execute(sql).fetchall()
    con.close()
    return rows


def staged(warehouse, model, time_zone="UTC"):
    """Every row of one model as a dict, read under the given session time zone."""
    con = duckdb.connect(str(warehouse), read_only=True)
    con.execute(f"set TimeZone = '{time_zone}'")
    cursor = con.execute(
        f"select * replace (epoch_us(fetched_at) as fetched_at) from staging.{model} order by all"
    )
    names = [column[0] for column in cursor.description]
    rows = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
    con.close()
    return rows


def staged_all(warehouse, time_zone="UTC"):
    return {model: staged(warehouse, model, time_zone) for model in COLUMNS}


def only(rows, **key):
    """The one row with these values. Fails if it is missing or there twice."""
    (row,) = [r for r in rows if all(r[name] == value for name, value in key.items())]
    return row


def credits(rows, **key):
    """One track's or album's credits as (artist_id, artist_name, position), in position order."""
    found = [r for r in rows if all(r[name] == value for name, value in key.items())]
    found.sort(key=lambda r: r["artist_position"])
    return [(r["artist_id"], r["artist_name"], r["artist_position"]) for r in found]


# The crafted rows. Every ID, name, URI and file name below is invented.

FIRST_FILE = "crafted/dt=2026-12-20/090000.json"
TIED_FILE_EARLIER_NAME = "crafted/dt=2026-12-20/100000_a.json"
TIED_FILE_LATER_NAME = "crafted/dt=2026-12-20/100000_b.json"
# Fetched after every other file, with a name that sorts before all of them. Real file names
# carry the fetch time, so name order and fetch order agree: here they are pulled apart, so
# a model that picked the kept copy by file name alone would pick the wrong one.
LAST_FETCH_EARLIEST_NAME = "crafted/dt=2026-12-20/000000_fetched_last.json"
FETCHED_AT = {
    FIRST_FILE: "2026-12-20T09:00:00Z",
    # Two files fetched at the same instant: only their names can break the tie.
    TIED_FILE_EARLIER_NAME: "2026-12-20T10:00:00Z",
    TIED_FILE_LATER_NAME: "2026-12-20T10:00:00Z",
    LAST_FETCH_EARLIEST_NAME: "2026-12-20T11:00:00Z",
}
MISSING = object()  # a key the object doesn't have at all


def artist(name):
    return {
        "id": f"artist_{name}",
        "name": f"Invented artist {name}",
        "uri": f"spotify:artist:artist_{name}",
    }


def images(album_id):
    """Three sizes, widest first. The first URL is neither the first nor the last by name."""
    return [
        {"height": 640, "url": f"https://images.example/{album_id}-m-640.jpg", "width": 640},
        {"height": 300, "url": f"https://images.example/{album_id}-a-300.jpg", "width": 300},
        {"height": 64, "url": f"https://images.example/{album_id}-z-64.jpg", "width": 64},
    ]


def changed(body, changes):
    body.update(changes)
    return {key: value for key, value in body.items() if value is not MISSING}


def album(album_id, **changes):
    """An album as the API sends it inside a track, with only the fields the models read."""
    return changed(
        {
            "album_type": "album",
            "artists": [artist("plain_singer")],
            "id": album_id,
            "images": images(album_id),
            "name": f"Invented {album_id}",
            "release_date": "2020-05-17",
            "release_date_precision": "day",
            "total_tracks": 10,
            "uri": f"spotify:album:{album_id}",
        },
        changes,
    )


def track(track_id, on=None, **changes):
    """A track as the API sends it inside a play. `on` is its album: album_plain if not given."""
    return changed(
        {
            "id": track_id,
            "name": f"Invented {track_id}",
            "uri": f"spotify:track:{track_id}",
            "duration_ms": 200_000,
            "external_ids": {"isrc": "ZZINV2600001"},
            "artists": [artist("plain_singer")],
            "album": album("album_plain") if on is None else on,
        },
        changes,
    )


def crafted_rows():
    """The rows as (user_id, source_file, position, item).

    A position is written out where it decides which copy is kept. Every other row takes
    the next free place in its file, from 100 up. Each row is a play of its own, a minute
    after the one before: the catalogue models don't care which play a copy came in.
    """
    rows = []
    free = dict.fromkeys(FETCHED_AT, 100)
    minutes = iter(range(10_000))

    def played_at():
        moment = datetime(2026, 12, 1, 8, tzinfo=UTC) + timedelta(minutes=next(minutes))
        return fake_api.to_iso(moment)

    def add(source_file, body, position=None, user_id=1, time=MISSING):
        if position is None:
            position = free[source_file]
            free[source_file] += 1
        item = {
            "track": body,
            "played_at": played_at() if time is MISSING else time,
            "context": None,
        }
        rows.append((user_id, source_file, position, item))

    # Unreadable: no played_at, and no track ID. Each carries an album and artists that no
    # other row has, so anything a model took from one of them would show.
    add(
        FIRST_FILE,
        track(
            "track_no_time",
            album("album_only_no_time", artists=[artist("only_on_album_no_time")]),
            artists=[artist("only_on_track_no_time")],
        ),
        position=0,
        time=None,
    )
    add(
        FIRST_FILE,
        track(
            None,
            album("album_only_no_track_id", artists=[artist("only_on_album_no_track_id")]),
            artists=[artist("only_on_track_no_track_id")],
        ),
        position=1,
    )

    # One plain track, to read every column of. Its album has three images.
    add(
        FIRST_FILE, track("track_plain", duration_ms=187_654, external_ids={"isrc": "ZZINV2600042"})
    )
    # One track played by two users: still one track.
    add(FIRST_FILE, track("track_two_users"), user_id=1)
    add(FIRST_FILE, track("track_two_users"), user_id=2)

    # A track in two responses with different details. The copy fetched last loses on both
    # tie-breakers: its file name sorts first and its position is lower. Only fetched_at
    # picks it. It moved albums too, so both albums are in stg_albums.
    add(
        TIED_FILE_LATER_NAME,
        track(
            "track_renamed",
            album("album_moved_from"),
            name="Name fetched earlier",
            uri="spotify:track:track_renamed_earlier",
            duration_ms=111_000,
            external_ids={"isrc": "ZZINV2600001"},
        ),
        position=9,
    )
    add(
        LAST_FETCH_EARLIEST_NAME,
        track(
            "track_renamed",
            album("album_moved_to"),
            name="Name fetched last",
            uri="spotify:track:track_renamed_last",
            duration_ms=222_000,
            external_ids={"isrc": "ZZINV2600002"},
        ),
        position=0,
    )
    # A track in three responses. The copy to keep is one of the two fetched last, the one
    # in the file with the later name. It has the lowest position of the three. Each copy
    # credits an artist of its own, so the credits say which copy they came from.
    add(
        FIRST_FILE,
        track(
            "track_tied_files",
            name="Name in the first file",
            artists=[artist("in_first_file")],
        ),
        position=6,
    )
    add(
        TIED_FILE_EARLIER_NAME,
        track(
            "track_tied_files",
            name="Name in the earlier-named file",
            artists=[artist("in_earlier_named_file")],
        ),
        position=7,
    )
    add(
        TIED_FILE_LATER_NAME,
        track(
            "track_tied_files",
            name="Name in the later-named file",
            artists=[artist("in_later_named_file")],
        ),
        position=1,
    )
    # A track three times in one file, which only position can tell apart. The copy to
    # keep is neither the first nor the last row here. Again each copy has its own artist.
    for position in (3, 4, 2):
        add(
            TIED_FILE_EARLIER_NAME,
            track(
                "track_same_file",
                name=f"Name at position {position}",
                artists=[artist(f"at_position_{position}")],
            ),
            position=position,
        )

    # The same three cases for an album. Each copy of the album sits inside a different
    # track's play: an album's newest copy is not its tracks' newest copy.
    add(
        TIED_FILE_LATER_NAME,
        track(
            "track_on_retitled_a",
            album(
                "album_retitled",
                name="Title fetched earlier",
                album_type="single",
                total_tracks=1,
                release_date="2001-02-03",
                images=[{"height": 640, "url": "https://images.example/earlier.jpg", "width": 640}],
            ),
        ),
        position=8,
    )
    add(
        LAST_FETCH_EARLIEST_NAME,
        track(
            "track_on_retitled_b",
            album(
                "album_retitled",
                name="Title fetched last",
                album_type="album",
                total_tracks=12,
                release_date="2002",
                release_date_precision="year",
                images=[{"height": 640, "url": "https://images.example/last.jpg", "width": 640}],
            ),
        ),
        position=1,
    )
    # Each copy of a tied album has an album artist of its own, as the tied tracks do.
    add(
        FIRST_FILE,
        track(
            "track_on_tied_a",
            album(
                "album_tied_files",
                name="Title in the first file",
                artists=[artist("album_in_first_file")],
            ),
        ),
        position=10,
    )
    add(
        TIED_FILE_EARLIER_NAME,
        track(
            "track_on_tied_b",
            album(
                "album_tied_files",
                name="Title in the earlier-named file",
                artists=[artist("album_in_earlier_named_file")],
            ),
        ),
        position=9,
    )
    add(
        TIED_FILE_LATER_NAME,
        track(
            "track_on_tied_c",
            album(
                "album_tied_files",
                name="Title in the later-named file",
                artists=[artist("album_in_later_named_file")],
            ),
        ),
        position=2,
    )
    for position in (13, 14, 12):
        add(
            TIED_FILE_EARLIER_NAME,
            track(
                f"track_on_same_file_{position}",
                album(
                    "album_same_file",
                    name=f"Title at position {position}",
                    artists=[artist(f"album_at_position_{position}")],
                ),
            ),
            position=position,
        )

    # Credits. Three artists on a track, in an order that is not the order of their IDs.
    # The track's album is a compilation: its own artist is on none of its tracks.
    add(
        FIRST_FILE,
        track(
            "track_three_artists",
            album("album_compilation", album_type="compilation", artists=[artist("various")]),
            artists=[artist("zed"), artist("alpha"), artist("mid")],
        ),
    )
    # Two artists on an album, and a third on its track.
    add(
        FIRST_FILE,
        track(
            "track_on_two_artist_album",
            album("album_two_artists", artists=[artist("zed"), artist("alpha")]),
            artists=[artist("mid")],
        ),
    )
    # No artists at all, three ways: no key, a null, and an empty list.
    for case, value in (("no_artists_key", MISSING), ("null_artists", None), ("empty_artists", [])):
        add(FIRST_FILE, track(f"track_{case}", artists=value))
        add(FIRST_FILE, track(f"track_on_album_{case}", album(f"album_{case}", artists=value)))

    # A track whose newest copy has a different artist list: none of the old credits stay.
    add(
        FIRST_FILE,
        track("track_recredited", artists=[artist("old_a"), artist("old_b")]),
        position=20,
    )
    add(LAST_FETCH_EARLIEST_NAME, track("track_recredited", artists=[artist("new_only")]))
    # And one whose newest copy has one more artist than the old one.
    add(FIRST_FILE, track("track_gained_artist", artists=[artist("solo")]))
    add(
        TIED_FILE_LATER_NAME,
        track("track_gained_artist", artists=[artist("solo"), artist("guest")]),
    )
    # The same for an album, whose two copies sit inside two different tracks.
    add(
        FIRST_FILE,
        track(
            "track_on_recredited_a",
            album("album_recredited", artists=[artist("old_a"), artist("old_b")]),
        ),
    )
    add(
        LAST_FETCH_EARLIEST_NAME,
        track("track_on_recredited_b", album("album_recredited", artists=[artist("new_only")])),
    )

    # Release dates: a year, a month and a full date (album_plain), then none and an empty one.
    for case, release_date, precision in RELEASE_DATES:
        add(
            FIRST_FILE,
            track(
                f"track_on_{case}",
                album(f"album_{case}", release_date=release_date, release_date_precision=precision),
            ),
        )
    # No images, three ways.
    for case, value in (("no_images_key", MISSING), ("null_images", None), ("empty_images", [])):
        add(FIRST_FILE, track(f"track_on_album_{case}", album(f"album_{case}", images=value)))

    # Two tracks, and their two albums, whose IDs and artist IDs spell the same text when
    # written one after the other: track_joined + r_credit, and track_joinedr + _credit.
    # They are two different keys, so a key test on the two halves glued together with
    # nothing between them would call them one.
    for end, credit in (("", "r_credit"), ("r", "_credit")):
        one_artist = [
            {"id": credit, "name": f"Invented artist {credit}", "uri": f"spotify:artist:{credit}"}
        ]
        add(
            FIRST_FILE,
            track(
                f"track_joined{end}",
                album(f"album_joined{end}", artists=one_artist),
                artists=one_artist,
            ),
        )

    # A track with no album (no key, or a null), and one whose album has no ID: a track
    # row, and no album row.
    add(FIRST_FILE, track("track_no_album_key", album=MISSING))
    add(FIRST_FILE, track("track_null_album", album=None))
    add(FIRST_FILE, track("track_null_album_id", album("placeholder", id=None)))
    return rows


# The crafted lookup answers: what `make enrich` would have saved, as raw.tracks holds it.
# An answer is a track as the API sends one, so track() and album() above build it.


def lookup_file(track_id, found=True):
    """Where an answer's file would be in the raw zone: named for the ID that was asked for."""
    return f"crafted/spotify_api/tracks/{'found' if found else 'not_found'}/{track_id}.json"


NOT_FOUND = {"error": {"status": 404, "message": "Resource not found"}}


def crafted_lookups():
    """The answers as (the track ID asked for, whether it was found, the answer)."""
    return [
        # One plain answer, to read every column of: a track the API never returned, on an
        # album no play carries, with two artists of its own and another on the album.
        (
            "lookup_plain",
            True,
            track(
                "lookup_plain",
                album("album_lookup_plain", artists=[artist("lookup_album_singer")]),
                artists=[artist("lookup_singer"), artist("lookup_guest")],
                duration_ms=234_567,
                external_ids={"isrc": "ZZINV2600077"},
            ),
        ),
        # A relinked track: Spotify answered with another ID than the one asked for. The
        # track is still the one asked for, and no row may carry the answer's own ID.
        (
            "lookup_asked_for",
            True,
            track(
                "lookup_answered_as",
                album("album_lookup_relinked"),
                name="Name of the relinked track",
            ),
        ),
        # A track the API returned too. The API wins: nothing below is kept, of the track,
        # of its credits, of the album (album_plain is the API's too) or of its credits.
        (
            "track_plain",
            True,
            track(
                "track_plain",
                album(
                    "album_plain",
                    name="Title a lookup gave",
                    artists=[artist("only_on_a_lookups_album")],
                ),
                name="Name a lookup gave",
                artists=[artist("only_on_a_lookup")],
                duration_ms=1,
                external_ids={"isrc": "ZZINV2600099"},
            ),
        ),
        # A track only a lookup describes, on an album the API describes too: the track is
        # the lookup's, and the album and its credits stay the API's.
        (
            "lookup_on_api_album",
            True,
            track(
                "lookup_on_api_album",
                album(
                    "album_plain",
                    name="Another title a lookup gave",
                    artists=[artist("only_on_a_lookups_album")],
                ),
            ),
        ),
        # One album in three answers, each with a title and an artist of its own. No fetch
        # time tells them apart, so the file name does, as it does for the API's ties: the
        # answer whose file sorts last, which is the one for the highest track ID. It is
        # neither the first nor the last of the three here.
        *(
            (
                f"lookup_on_shared_{letter}",
                True,
                track(
                    f"lookup_on_shared_{letter}",
                    album(
                        "album_lookup_shared",
                        name=f"Title in the answer for {letter}",
                        artists=[artist(f"shared_album_in_{letter}")],
                    ),
                ),
            )
            for letter in ("b", "c", "a")
        ),
        # A found answer with no album: a track row, and no album row.
        ("lookup_no_album", True, track("lookup_no_album", album=None)),
        # Not found: Spotify's error object. No row of any model comes from it.
        ("lookup_not_found", False, dict(NOT_FOUND)),
        # Not found, with a whole track for a body: only the folder says whether a track
        # was found, so nothing of this body may be read.
        (
            "lookup_not_found_with_a_body",
            False,
            track(
                "lookup_not_found_with_a_body",
                album("album_only_in_a_not_found", artists=[artist("only_on_not_found_album")]),
                artists=[artist("only_on_not_found")],
            ),
        ),
    ]


# (case, release_date as the API gives it, release_date_precision), and below the year each
# should give. A date that doesn't start with a year gives none.
RELEASE_DATES = [
    ("year_only", "1999", "year"),
    ("month", "2003-07", "month"),
    ("no_date", MISSING, MISSING),
    ("empty_date", "", "day"),
]
RELEASE_YEARS = {"year_only": 1999, "month": 2003, "no_date": None, "empty_date": None}

# The track IDs and album IDs the models should hold for the crafted rows: every one in a
# readable row or in a found answer, once. Written out by hand, not worked out from
# crafted_rows() or crafted_lookups().
LOOKUP_ONLY_TRACKS = [
    "lookup_plain",
    "lookup_asked_for",
    "lookup_on_api_album",
    "lookup_on_shared_a",
    "lookup_on_shared_b",
    "lookup_on_shared_c",
    "lookup_no_album",
]
CRAFTED_TRACKS = sorted(
    [
        *LOOKUP_ONLY_TRACKS,
        "track_plain",
        "track_two_users",
        "track_renamed",
        "track_tied_files",
        "track_same_file",
        "track_on_retitled_a",
        "track_on_retitled_b",
        "track_on_tied_a",
        "track_on_tied_b",
        "track_on_tied_c",
        "track_on_same_file_12",
        "track_on_same_file_13",
        "track_on_same_file_14",
        "track_three_artists",
        "track_on_two_artist_album",
        "track_no_artists_key",
        "track_null_artists",
        "track_empty_artists",
        "track_on_album_no_artists_key",
        "track_on_album_null_artists",
        "track_on_album_empty_artists",
        "track_recredited",
        "track_gained_artist",
        "track_on_recredited_a",
        "track_on_recredited_b",
        "track_on_year_only",
        "track_on_month",
        "track_on_no_date",
        "track_on_empty_date",
        "track_on_album_no_images_key",
        "track_on_album_null_images",
        "track_on_album_empty_images",
        "track_joined",
        "track_joinedr",
        "track_no_album_key",
        "track_null_album",
        "track_null_album_id",
    ]
)
CRAFTED_ALBUMS = sorted(
    [
        "album_lookup_plain",
        "album_lookup_relinked",
        "album_lookup_shared",
        "album_plain",
        "album_moved_from",
        "album_moved_to",
        "album_retitled",
        "album_tied_files",
        "album_same_file",
        "album_compilation",
        "album_two_artists",
        "album_no_artists_key",
        "album_null_artists",
        "album_empty_artists",
        "album_recredited",
        "album_year_only",
        "album_month",
        "album_no_date",
        "album_empty_date",
        "album_no_images_key",
        "album_null_images",
        "album_empty_images",
        "album_joined",
        "album_joinedr",
    ]
)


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


def add_lookups(con, lookups):
    """Insert crafted answers into raw.tracks, with the columns the loader gives it."""
    for track_id, found, answer in lookups:
        con.execute(
            """
            insert into raw.tracks
            select
                ? as track_id,
                cast(? as boolean) as found,
                cast(? as json) as answer,
                ? as source_file,
                now() as loaded_at
            """,
            [track_id, found, json.dumps(answer), lookup_file(track_id, found)],
        )


@pytest.fixture(scope="module")
def crafted(built, tmp_path_factory):
    """The crafted warehouse, built twice: under UTC, then under Los Angeles time."""
    work = tmp_path_factory.mktemp("crafted-catalogue")
    warehouse = work / "crafted.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute("delete from raw.plays_api")
    # The crafted plays are the API's alone. The fake export the copy came with is emptied
    # too, so stg_plays holds these plays and no others: tests/test_staging_union.py has
    # the two sources together.
    con.execute("delete from raw.plays_export")
    add_plays(con, crafted_rows())
    # The fake answers the copy came with go too, for the crafted ones.
    con.execute("delete from raw.tracks")
    add_lookups(con, crafted_lookups())
    con.close()
    raw_before = raw_snapshot(warehouse)

    first, first_target = run_dbt(work, warehouse, "utc", time_zone="UTC")
    rows_first = staged_or_nothing(warehouse, "UTC")
    second, second_target = run_dbt(work, warehouse, "los-angeles", time_zone="America/Los_Angeles")
    rows_second = staged_or_nothing(warehouse, "America/Los_Angeles")
    return {
        "work": work,
        "warehouse": warehouse,
        "raw_before": raw_before,
        "first": first,
        "first_target": first_target,
        "second": second,
        "second_target": second_target,
        "rows_second": rows_second,
        # Each model's rows from the first build, under the model's name.
        **rows_first,
    }


def staged_or_nothing(warehouse, time_zone):
    """Every model's rows, or None for each if a view is missing or can't be read.

    A broken build must fail the tests that read it, each for its own reason, not stop
    the fixture: so the fixture never raises, and
    test_the_crafted_build_fails_only_the_two_position_0_tests_both_times says how the
    builds went.
    """
    try:
        return staged_all(warehouse, time_zone)
    except duckdb.Error:
        return dict.fromkeys(COLUMNS)


def damaged_copy(crafted, folder, rows):
    """A copy of the crafted warehouse with more rows, and one dbt build on it."""
    warehouse = folder / "damaged.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    add_plays(con, rows)
    con.close()
    return run_dbt(folder, warehouse, "damaged")


def failed_tests(target):
    return sorted(uid.split(".")[2] for uid, status in statuses(target).items() if status == "fail")


# The crafted rows hold three tracks and three albums with no artists at all. Staging takes
# them: each has its row and no credit rows, and every staging model and test passes. The
# marts don't. Every track and album must have exactly one position-0 artist (ADR 0009), so
# on this warehouse these two tests fail, on purpose, and `dbt build` exits non-zero.
# test_marts_catalogue.py has a crafted warehouse of its own, which passes.
POSITION_0_TESTS = [
    "assert_dim_album_has_exactly_one_position_0_artist",
    "assert_dim_track_has_exactly_one_position_0_artist",
]
# The crafted rows also hold a track that moved albums: track_renamed was played once while
# it was on album_moved_from, and its newest copy is on album_moved_to. The play keeps the
# album it was played on and dim_track keeps the newest copy's, so the test that holds the
# two to one album (ADR 0007) fails too, on purpose. test_marts_sessions.py shows that test
# on rows of its own.
ALBUM_TEST = "assert_fct_plays_album_matches_dim_track"
EXPECTED_FAILURES = [*POSITION_0_TESTS, ALBUM_TEST]


def only_the_expected_tests_failed(target):
    """Whether everything in a build passed but the three tests the crafted rows must fail."""
    return not_passed(target) == {f"test.backtrack.{name}": "fail" for name in EXPECTED_FAILURES}


def extra_play(position, body):
    """One more readable row for a damaged copy, in a place no crafted row has."""
    item = {"track": body, "played_at": "2026-12-06T09:00:00.000Z", "context": None}
    return (1, FIRST_FILE, position, item)


# What the generator made, for the fake week: the default seed and days, as `make fake` uses.


@pytest.fixture(scope="module")
def fake_week():
    """Each fake track as the API "sent" it, by ID, and when each track and album was last seen.

    `named_only` is the tracks only the fake export has, by ID, each with the name its
    newest record gives it. `looked_up` is the found answers to the lookups of those
    tracks, by the ID that was asked for, and `lookup_albums` the albums in them, by ID.
    """
    tracks = {}
    last_seen = {}
    responses = fake_api.build_responses(seed=1, days=7)
    for fetched_at, response in responses:
        moment = (fetched_at - EPOCH) // timedelta(microseconds=1)
        for item in response["items"]:
            body = item["track"]
            # Every copy of a fake track is the same, so any one of them will do.
            assert tracks.setdefault(body["id"], body) == body
            # The responses come oldest first, so the last one to name a thing wins.
            last_seen[body["id"]] = moment
            last_seen[body["album"]["id"]] = moment
    albums = {body["album"]["id"]: body["album"] for body in tracks.values()}
    assert len(tracks) > 20 and len(albums) > 10

    named_only = {}
    export = fake_export.build_export(1, responses)
    # The files come oldest first, and so do their records, so the last name wins.
    for _, records in export:
        for record in records:
            uri = record["spotify_track_uri"]
            if uri is not None and uri.removeprefix("spotify:track:") not in tracks:
                named_only[uri.removeprefix("spotify:track:")] = record[
                    "master_metadata_track_name"
                ]
    assert len(named_only) == 6

    answers = fake_tracks.build_answers(1, export, responses)
    looked_up = {answer.track_id: answer.answer for answer in answers if answer.found}
    # Four of the six have a found answer, one of them under another ID than was asked
    # for. One of the other two was not found and one has no answer yet.
    assert len(looked_up) == 4 and set(looked_up) < set(named_only)
    assert len([asked for asked, body in looked_up.items() if body["id"] != asked]) == 1
    assert len([answer for answer in answers if not answer.found]) == 1
    lookup_albums = {body["album"]["id"]: body["album"] for body in looked_up.values()}
    # No lookup's album is one the fake API gave, so each album has one source here.
    assert lookup_albums and not set(lookup_albums) & set(albums)
    return {
        "tracks": tracks,
        "albums": albums,
        "last_seen": last_seen,
        "named_only": named_only,
        "looked_up": looked_up,
        "lookup_albums": lookup_albums,
    }


def source_files(warehouse):
    """Each response's file in the raw zone, by when it was fetched."""
    found = dict(
        query(warehouse, "select distinct epoch_us(fetched_at), source_file from raw.plays_api")
    )
    assert found
    return found


# AC1: one row for each track ID and each album ID in the readable rows, and no key twice.


def test_stg_tracks_has_one_row_for_each_track_in_the_fake_weeks_readable_rows(built, fake_week):
    assert built["result"].returncode == 0, built["result"].stdout
    readable = query(
        built["warehouse"],
        "select distinct track_id from raw.plays_api "
        "where played_at is not null and track_id is not null",
    )
    copies = query(built["warehouse"], "select count(*) from raw.plays_api")[0][0]
    found = [r["track_id"] for r in staged(built["warehouse"], "stg_tracks")]

    assert found
    assert len(found) == len(set(found))
    # Until the union the tracks were the API's alone. A track only the export has now
    # has a row too (ADR 0032), so every play in stg_plays finds its track.
    assert sorted(row[0] for row in readable) == sorted(fake_week["tracks"])
    assert sorted(found) == sorted([*fake_week["tracks"], *fake_week["named_only"]])
    # The fake week really has repeats to remove: far more copies than tracks.
    assert copies > 10 * len(found)


def test_a_fake_track_with_no_found_answer_is_a_row_with_its_uri_and_name_and_nothing_else(
    built, fake_week
):
    # Until the lookups were read, every track only the export has was such a row (ADR
    # 0032). Now 'export' means a name and nothing else: the track Spotify didn't have
    # and the track not looked up yet (ADR 0033).
    rows = [r for r in staged(built["warehouse"], "stg_tracks") if r["source"] == "export"]
    export_files = {
        row[0] for row in query(built["warehouse"], "select source_file from raw.plays_export")
    }
    name_only = {
        track_id: name
        for track_id, name in fake_week["named_only"].items()
        if track_id not in fake_week["looked_up"]
    }

    assert len(name_only) == 2
    assert {r["track_id"]: r["track_name"] for r in rows} == name_only
    for row in rows:
        assert row["track_uri"] == f"spotify:track:{row['track_id']}"
        assert (row["isrc"], row["duration_ms"], row["album_id"]) == (None, None, None)
        # No sync fetched it, and the file is the export's.
        assert row["fetched_at"] is None
        assert row["source_file"] in export_files
    # Neither has a credit: the export has no artist IDs.
    credited = {r["track_id"] for r in staged(built["warehouse"], "stg_track_artists")}
    assert not credited & set(name_only)
    # Every other track says 'api' or 'lookup'.
    others = [r for r in staged(built["warehouse"], "stg_tracks") if r["source"] != "export"]
    assert {r["source"] for r in others} == {"api", "lookup"}
    assert sorted(r["track_id"] for r in others if r["source"] == "api") == sorted(
        fake_week["tracks"]
    )


def test_a_fake_track_with_a_found_answer_holds_what_the_answer_says_under_the_id_asked_for(
    built, fake_week
):
    staged_tracks = staged(built["warehouse"], "stg_tracks")
    rows = {r["track_id"]: r for r in staged_tracks if r["source"] == "lookup"}
    answer_files = dict(
        query(built["warehouse"], "select track_id, source_file from raw.tracks where found")
    )

    assert sorted(rows) == sorted(fake_week["looked_up"])
    for asked, body in fake_week["looked_up"].items():
        assert rows[asked] == {
            "track_id": asked,
            # The URI the plays carry: the ID asked for, whatever the answer's own is.
            "track_uri": f"spotify:track:{asked}",
            "track_name": body["name"],
            "isrc": body["external_ids"]["isrc"],
            "duration_ms": body["duration_ms"],
            "album_id": body["album"]["id"],
            "source": "lookup",
            # An answer carries no fetch time, and the file is the answer's own.
            "fetched_at": None,
            "source_file": answer_files[asked],
        }


def test_no_row_of_the_fake_catalogue_is_keyed_on_a_relinked_answers_own_id(built, fake_week):
    (asked, body) = next(
        (asked, body) for asked, body in fake_week["looked_up"].items() if body["id"] != asked
    )
    everything = staged_all(built["warehouse"])
    values = {value for rows in everything.values() for row in rows for value in row.values()}

    # The track is there under the ID asked for, with its credits.
    assert only(everything["stg_tracks"], track_id=asked)["track_name"] == body["name"]
    assert credits(everything["stg_track_artists"], track_id=asked) == [
        (credited["id"], credited["name"], position)
        for position, credited in enumerate(body["artists"])
    ]
    # The answer's own ID is in no column of any of the four models, and neither is its URI.
    assert body["id"] not in values
    assert body["uri"] not in values


def test_a_track_both_sources_have_is_one_row_and_keeps_what_the_api_says(built, fake_week):
    # The fake export plays the fake API's tracks too, and names each as the API does.
    in_both = query(
        built["warehouse"],
        "select count(distinct track_uri) from raw.plays_export "
        "where replace(track_uri, 'spotify:track:', '') in "
        "(select track_id from raw.plays_api)",
    )[0][0]
    assert in_both > 20

    rows = {r["track_id"]: r for r in staged(built["warehouse"], "stg_tracks")}

    for track_id, body in fake_week["tracks"].items():
        assert rows[track_id]["source"] == "api"
        assert rows[track_id]["isrc"] == body["external_ids"]["isrc"]


def test_stg_albums_has_one_row_for_each_album_in_the_fake_weeks_readable_rows(built, fake_week):
    found = [r["album_id"] for r in staged(built["warehouse"], "stg_albums")]

    assert found
    assert len(found) == len(set(found))
    # The albums in the plays, and the albums in the lookups' found answers (ADR 0033).
    assert sorted(found) == sorted([*fake_week["albums"], *fake_week["lookup_albums"]])
    # Fewer albums than tracks: an album is kept once, not once per track on it.
    assert len(found) < len(fake_week["tracks"])


def test_stg_tracks_has_exactly_the_readable_tracks_of_the_crafted_rows(crafted):
    assert [r["track_id"] for r in crafted["stg_tracks"]] == CRAFTED_TRACKS


def test_stg_albums_has_exactly_the_readable_albums_of_the_crafted_rows(crafted):
    assert [r["album_id"] for r in crafted["stg_albums"]] == CRAFTED_ALBUMS


def test_the_crafted_build_fails_only_the_two_position_0_tests_and_the_album_test_both_times(
    crafted,
):
    for result, target in (
        (crafted["first"], crafted["first_target"]),
        (crafted["second"], crafted["second_target"]),
    ):
        # Every model is built and every other test passes, the marts' included. Nothing is
        # skipped or errors: the only results that aren't a pass are these three failures.
        assert result.returncode != 0
        for model in COLUMNS:
            assert statuses(target)[model_id(model)] == "success"
        assert only_the_expected_tests_failed(target), not_passed(target)
        assert "WARN=0" in result.stdout
    # What the album test found: the one play of the track that moved albums, and no other.
    moved = query(
        crafted["warehouse"],
        "select plays.track_id, plays.album_id, tracks.album_id "
        "from marts.fct_plays as plays "
        "inner join marts.dim_track as tracks on plays.track_id = tracks.track_id "
        "where plays.album_id is distinct from tracks.album_id",
    )
    assert moved == [("track_renamed", "album_moved_from", "album_moved_to")]
    # What the two tests found: the tracks and albums with no artists, three ways each, and
    # no other.
    for key, table, bridge, without in (
        ("track_id", "dim_track", "bridge_track_artist", "track"),
        ("album_id", "dim_album", "bridge_album_artist", "album"),
    ):
        found = query(
            crafted["warehouse"],
            f"select {key} from marts.{table} "
            f"where {key} not in (select {key} from marts.{bridge}) order by all",
        )
        assert [row[0] for row in found] == [
            f"{without}_empty_artists",
            f"{without}_no_artists_key",
            f"{without}_null_artists",
        ]


def test_a_track_two_users_played_is_one_track(crafted):
    users = query(
        crafted["warehouse"],
        "select distinct user_id from raw.plays_api where track_id = 'track_two_users'",
    )
    assert sorted(users) == [(1,), (2,)]
    assert only(crafted["stg_tracks"], track_id="track_two_users")


def everything_named(crafted):
    """Every ID in any of the four models, so a test can say something is in none of them."""
    named = set()
    for model in COLUMNS:
        for row in crafted[model]:
            named.update(
                row[column] for column in ("track_id", "album_id", "artist_id") if column in row
            )
    return named


# AC1's edge: a raw row with no played_at or no track ID adds no track, album or credit.


def test_a_raw_row_with_no_played_at_adds_no_track_album_or_credit(crafted):
    in_raw = query(
        crafted["warehouse"],
        "select count(*) from raw.plays_api where track_id = 'track_no_time' and played_at is null",
    )
    assert in_raw == [(1,)]
    named = everything_named(crafted)
    assert "track_plain" in named and "album_plain" in named and "artist_plain_singer" in named
    for unreadable in (
        "track_no_time",
        "album_only_no_time",
        "artist_only_on_track_no_time",
        "artist_only_on_album_no_time",
    ):
        assert unreadable not in named, unreadable


def test_a_raw_row_with_no_track_id_adds_no_track_album_or_credit(crafted):
    in_raw = query(
        crafted["warehouse"],
        "select count(*) from raw.plays_api where track_id is null and played_at is not null",
    )
    assert in_raw == [(1,)]
    named = everything_named(crafted)
    for unreadable in (
        "album_only_no_track_id",
        "artist_only_on_track_no_track_id",
        "artist_only_on_album_no_track_id",
    ):
        assert unreadable not in named, unreadable
    # And no row stands for "the track with no ID".
    for model in ("stg_tracks", "stg_track_artists"):
        assert None not in [r["track_id"] for r in crafted[model]], model


def test_a_track_with_no_album_has_a_row_with_no_album_id_and_adds_no_album(crafted):
    for track_id in ("track_no_album_key", "track_null_album", "track_null_album_id"):
        assert only(crafted["stg_tracks"], track_id=track_id)["album_id"] is None
    assert None not in [r["album_id"] for r in crafted["stg_albums"]]
    assert None not in [r["album_id"] for r in crafted["stg_album_artists"]]


# AC2: the kept copy of a track or an album is the one fetched last.


def test_a_track_seen_with_different_details_holds_the_details_fetched_last(crafted):
    # Fails if the kept copy is picked by file name or position before fetched_at.
    assert only(crafted["stg_tracks"], track_id="track_renamed") == {
        "track_id": "track_renamed",
        "track_uri": "spotify:track:track_renamed_last",
        "track_name": "Name fetched last",
        "isrc": "ZZINV2600002",
        "duration_ms": 222_000,
        "album_id": "album_moved_to",
        "source": "api",
        "fetched_at": microseconds(FETCHED_AT[LAST_FETCH_EARLIEST_NAME]),
        "source_file": LAST_FETCH_EARLIEST_NAME,
    }


def test_an_album_seen_with_different_details_holds_the_details_fetched_last(crafted):
    # The newest copy came inside another track's play than the older one.
    assert only(crafted["stg_albums"], album_id="album_retitled") == {
        "album_id": "album_retitled",
        "album_name": "Title fetched last",
        "album_type": "album",
        "release_date": "2002",
        "release_date_precision": "year",
        "release_year": 2002,
        "total_tracks": 12,
        "album_image_url": "https://images.example/last.jpg",
        "fetched_at": microseconds(FETCHED_AT[LAST_FETCH_EARLIEST_NAME]),
        "source_file": LAST_FETCH_EARLIEST_NAME,
    }
    # The track that carried the older copy keeps its own fetch time.
    earlier = only(crafted["stg_tracks"], track_id="track_on_retitled_a")
    assert earlier["fetched_at"] == microseconds(FETCHED_AT[TIED_FILE_LATER_NAME])


def test_track_copies_fetched_at_the_same_instant_keep_the_file_with_the_later_name(crafted):
    row = only(crafted["stg_tracks"], track_id="track_tied_files")
    assert row["track_name"] == "Name in the later-named file"
    assert row["source_file"] == TIED_FILE_LATER_NAME


def test_album_copies_fetched_at_the_same_instant_keep_the_file_with_the_later_name(crafted):
    row = only(crafted["stg_albums"], album_id="album_tied_files")
    assert row["album_name"] == "Title in the later-named file"
    assert row["source_file"] == TIED_FILE_LATER_NAME


def test_track_copies_in_one_file_keep_the_one_at_the_highest_position(crafted):
    row = only(crafted["stg_tracks"], track_id="track_same_file")
    assert row["track_name"] == "Name at position 4"
    assert row["source_file"] == TIED_FILE_EARLIER_NAME


def test_album_copies_in_one_file_keep_the_one_at_the_highest_position(crafted):
    row = only(crafted["stg_albums"], album_id="album_same_file")
    assert row["album_name"] == "Title at position 14"
    assert row["source_file"] == TIED_FILE_EARLIER_NAME


def test_every_fake_track_and_album_carries_the_fetch_time_and_file_of_its_last_response(
    built, fake_week
):
    files = source_files(built["warehouse"])
    for model, key in (("stg_tracks", "track_id"), ("stg_albums", "album_id")):
        # A track only the export has was in no response, and neither was a track or an
        # album read from a lookup's answer: each has a test of its own.
        rows = [r for r in staged(built["warehouse"], model) if r[key] in fake_week["last_seen"]]
        assert len(rows) == len(fake_week["tracks" if model == "stg_tracks" else "albums"])
        for row in rows:
            last = fake_week["last_seen"][row[key]]
            assert row["fetched_at"] == last, row[key]
            assert row["source_file"] == files[last], row[key]
    # The check has something to tell apart: not every track was last seen in the last response.
    assert len({r["fetched_at"] for r in staged(built["warehouse"], "stg_tracks")}) > 1


def test_every_staging_model_keeps_its_newest_copy_with_the_one_shared_macro(built):
    # The rule for which copy of the API's is kept is written once, in
    # macros/keep_newest_copy.sql, and every model that removes repeats calls it:
    # stg_plays and the four here.
    #
    # Until the union no model had a window of its own. Two now do, for the export's
    # records and for nothing else (ADR 0032): stg_plays keeps one record of each play,
    # the one that played longest, and stg_tracks keeps the newest record of each track
    # and then one row per track. Neither is the API's rule written again: neither
    # orders by fetched_at.
    #
    # The lookups' answers added no window (ADR 0033). The four catalogue models hand the
    # macro one more thing to order by, ahead of the fetch time: source_rank, which puts
    # a copy from the API before a lookup's answer. So the pick between the two is
    # written once too, and a track and its credits still come from one copy.
    own_windows = {"stg_plays": 1, "stg_tracks": 2}
    nodes = manifest(built["target"])["nodes"]
    for model in ("stg_plays", *COLUMNS):
        assert "macro.backtrack.keep_newest_copy" in nodes[model_id(model)]["depends_on"]["macros"]
        text = (TRANSFORM / "models" / "staging" / f"{model}.sql").read_text()
        code = "\n".join(line.split("--")[0] for line in text.splitlines())
        assert code.count("{{ keep_newest_copy(") == 1, model
        assert code.count("qualify") == code.count("row_number") == own_windows.get(model, 0)
        assert "fetched_at desc" not in code, model
        if model not in own_windows:
            assert "desc" not in code, model
        # The catalogue's four put the API first, each with the same words. stg_plays reads
        # no lookup, so it names no rank.
        key = KEYS[model][0] if model in COLUMNS else None
        if model in COLUMNS:
            assert f"keep_newest_copy(per=['{key}'], first=['source_rank'])" in code, model
            assert code.count("1 as source_rank") == code.count("2 as source_rank") == 1, model
        else:
            assert "source_rank" not in code
    macro = (TRANSFORM / "macros" / "keep_newest_copy.sql").read_text()
    order = [macro.index(part) for part in ("fetched_at desc", "source_file desc", "position desc")]
    assert order == sorted(order)
    # What a model puts first is written out ahead of the fetch time.
    written = macro.split("{% macro", 1)[1]
    assert written.index("for column in first") < written.index("fetched_at desc")


# AC3: one row per credit, in Spotify's order, with position 0 first.


def test_a_track_with_three_artists_has_three_credits_in_spotifys_order_from_position_0(crafted):
    assert credits(crafted["stg_track_artists"], track_id="track_three_artists") == [
        ("artist_zed", "Invented artist zed", 0),
        ("artist_alpha", "Invented artist alpha", 1),
        ("artist_mid", "Invented artist mid", 2),
    ]


def test_an_albums_credits_come_from_its_own_list_in_spotifys_order_from_position_0(crafted):
    assert credits(crafted["stg_album_artists"], album_id="album_two_artists") == [
        ("artist_zed", "Invented artist zed", 0),
        ("artist_alpha", "Invented artist alpha", 1),
    ]
    # Its track's one artist is not an album artist, and the album's two are not on the track.
    assert credits(crafted["stg_track_artists"], track_id="track_on_two_artist_album") == [
        ("artist_mid", "Invented artist mid", 0)
    ]


def test_a_crafted_compilations_album_artist_is_on_the_album_and_on_no_track(crafted):
    assert credits(crafted["stg_album_artists"], album_id="album_compilation") == [
        ("artist_various", "Invented artist various", 0)
    ]
    assert "artist_various" not in {r["artist_id"] for r in crafted["stg_track_artists"]}


def test_every_fake_tracks_credits_are_its_artists_in_order_from_position_0(built, fake_week):
    # A looked-up track's credits are under the ID asked for, like its row.
    expected = sorted(
        (track_id, credited["id"], credited["name"], position)
        for track_id, body in [*fake_week["tracks"].items(), *fake_week["looked_up"].items()]
        for position, credited in enumerate(body["artists"])
    )
    found = sorted(
        (r["track_id"], r["artist_id"], r["artist_name"], r["artist_position"])
        for r in staged(built["warehouse"], "stg_track_artists")
    )
    assert found == expected
    # A track with two artists has two rows: the fake week has some.
    assert [row for row in found if row[3] == 1]
    assert len(found) > len(fake_week["tracks"])


def test_every_fake_albums_credits_are_its_own_artists_in_order_from_position_0(built, fake_week):
    expected = sorted(
        (album_id, credited["id"], credited["name"], position)
        for album_id, body in [*fake_week["albums"].items(), *fake_week["lookup_albums"].items()]
        for position, credited in enumerate(body["artists"])
    )
    found = sorted(
        (r["album_id"], r["artist_id"], r["artist_name"], r["artist_position"])
        for r in staged(built["warehouse"], "stg_album_artists")
    )
    assert found == expected
    assert {row[3] for row in found} == {0}


def test_the_fake_compilations_album_artist_is_in_album_credits_and_in_no_track_credit(
    built, fake_week
):
    (compilation,) = [
        body for body in fake_week["albums"].values() if body["album_type"] == "compilation"
    ]
    various = fake_api.VARIOUS_ARTISTS
    assert compilation["artists"] == [various]
    assert credits(staged(built["warehouse"], "stg_album_artists"), album_id=compilation["id"]) == [
        (various["id"], various["name"], 0)
    ]
    track_artists = staged(built["warehouse"], "stg_track_artists")
    assert track_artists
    assert various["id"] not in {r["artist_id"] for r in track_artists}
    # The compilation's tracks are credited to someone, just not to the album's artist.
    on_it = [
        r["track_id"]
        for r in staged(built["warehouse"], "stg_tracks")
        if r["album_id"] == compilation["id"]
    ]
    assert on_it
    for track_id in on_it:
        assert credits(track_artists, track_id=track_id)


# AC3's edge: no artists gives no credit rows and no error.


@pytest.mark.parametrize("case", ["no_artists_key", "null_artists", "empty_artists"])
def test_a_track_with_no_artists_has_a_track_row_and_no_credit_rows(crafted, case):
    # Nothing in staging fails. The build as a whole does, at the marts' position-0 tests.
    assert only_the_expected_tests_failed(crafted["first_target"]), crafted["first"].stdout
    assert only(crafted["stg_tracks"], track_id=f"track_{case}")
    assert credits(crafted["stg_track_artists"], track_id=f"track_{case}") == []
    # Its album still has its own credit.
    assert credits(crafted["stg_album_artists"], album_id="album_plain") == [
        ("artist_plain_singer", "Invented artist plain_singer", 0)
    ]


@pytest.mark.parametrize("case", ["no_artists_key", "null_artists", "empty_artists"])
def test_an_album_with_no_artists_has_an_album_row_and_no_credit_rows(crafted, case):
    assert only_the_expected_tests_failed(crafted["first_target"]), crafted["first"].stdout
    assert only(crafted["stg_albums"], album_id=f"album_{case}")
    assert credits(crafted["stg_album_artists"], album_id=f"album_{case}") == []
    # Its track still has its own credit.
    assert credits(crafted["stg_track_artists"], track_id=f"track_on_album_{case}") == [
        ("artist_plain_singer", "Invented artist plain_singer", 0)
    ]


# AC4: a track and its credits come from the same copy, and so do an album and its credits.


def test_when_a_tracks_newest_copy_has_other_artists_the_old_credits_are_gone(crafted):
    assert credits(crafted["stg_track_artists"], track_id="track_recredited") == [
        ("artist_new_only", "Invented artist new_only", 0)
    ]
    credited = {r["artist_id"] for r in crafted["stg_track_artists"]}
    assert "artist_old_a" not in credited and "artist_old_b" not in credited


def test_when_a_tracks_newest_copy_gains_an_artist_both_credits_are_from_that_copy(crafted):
    assert credits(crafted["stg_track_artists"], track_id="track_gained_artist") == [
        ("artist_solo", "Invented artist solo", 0),
        ("artist_guest", "Invented artist guest", 1),
    ]
    times = {
        r["fetched_at"]
        for r in crafted["stg_track_artists"]
        if r["track_id"] == "track_gained_artist"
    }
    assert times == {microseconds(FETCHED_AT[TIED_FILE_LATER_NAME])}


def test_when_an_albums_newest_copy_has_other_artists_the_old_credits_are_gone(crafted):
    assert credits(crafted["stg_album_artists"], album_id="album_recredited") == [
        ("artist_new_only", "Invented artist new_only", 0)
    ]
    credited = {r["artist_id"] for r in crafted["stg_album_artists"]}
    assert "artist_old_a" not in credited and "artist_old_b" not in credited


def test_a_tracks_credits_come_from_the_copy_its_row_kept_when_copies_tie(crafted):
    # Each tied copy credits its own artist, so the credit names the copy it came from.
    # Fails if stg_track_artists breaks a tie another way than stg_tracks does: its copy
    # would then have the same fetched_at as the track's row, and other artists.
    tracks, track_credits = crafted["stg_tracks"], crafted["stg_track_artists"]
    # Fetched at the same instant in two files: the later file name wins.
    assert only(tracks, track_id="track_tied_files")["track_name"] == "Name in the later-named file"
    assert credits(track_credits, track_id="track_tied_files") == [
        ("artist_in_later_named_file", "Invented artist in_later_named_file", 0)
    ]
    # Three times in one file: the highest position wins.
    assert only(tracks, track_id="track_same_file")["track_name"] == "Name at position 4"
    assert credits(track_credits, track_id="track_same_file") == [
        ("artist_at_position_4", "Invented artist at_position_4", 0)
    ]


def test_an_albums_credits_come_from_the_copy_its_row_kept_when_copies_tie(crafted):
    albums, album_credits = crafted["stg_albums"], crafted["stg_album_artists"]
    assert (
        only(albums, album_id="album_tied_files")["album_name"] == "Title in the later-named file"
    )
    assert credits(album_credits, album_id="album_tied_files") == [
        ("artist_album_in_later_named_file", "Invented artist album_in_later_named_file", 0)
    ]
    assert only(albums, album_id="album_same_file")["album_name"] == "Title at position 14"
    assert credits(album_credits, album_id="album_same_file") == [
        ("artist_album_at_position_14", "Invented artist album_at_position_14", 0)
    ]


def same_copy(warehouse, parent, child, key):
    """(credits checked, credits whose fetch time is not their track's or album's)."""
    kept = {r[key]: r["fetched_at"] for r in staged(warehouse, parent)}
    rows = staged(warehouse, child)
    return len(rows), [r for r in rows if kept.get(r[key]) != r["fetched_at"]]


@pytest.mark.parametrize(
    ("parent", "child", "key"),
    [
        ("stg_tracks", "stg_track_artists", "track_id"),
        ("stg_albums", "stg_album_artists", "album_id"),
    ],
)
def test_every_credit_carries_the_fetch_time_of_its_tracks_or_albums_kept_copy(
    built, crafted, parent, child, key
):
    for warehouse in (crafted["warehouse"], built["warehouse"]):
        checked, wrong = same_copy(warehouse, parent, child, key)
        assert checked
        assert wrong == []


# AC5: release_year, release_date as given, and the first image.


def test_release_year_is_right_for_a_year_a_month_and_a_full_date(crafted):
    found = {
        r["album_id"]: (r["release_date"], r["release_date_precision"], r["release_year"])
        for r in crafted["stg_albums"]
    }
    assert found["album_year_only"] == ("1999", "year", 1999)
    assert found["album_month"] == ("2003-07", "month", 2003)
    assert found["album_plain"] == ("2020-05-17", "day", 2020)


def test_an_album_with_no_release_date_or_an_empty_one_has_no_release_year(crafted):
    assert only_the_expected_tests_failed(crafted["first_target"]), crafted["first"].stdout
    found = {
        r["album_id"]: (r["release_date"], r["release_date_precision"], r["release_year"])
        for r in crafted["stg_albums"]
    }
    assert found["album_no_date"] == (None, None, None)
    assert found["album_empty_date"] == ("", "day", None)
    assert RELEASE_YEARS == {case: found[f"album_{case}"][2] for case, _, _ in RELEASE_DATES}


def test_release_date_is_text_as_given_and_release_year_is_an_integer(built):
    types = dict(
        query(
            built["warehouse"],
            "select column_name, data_type from information_schema.columns "
            "where table_schema = 'staging' and table_name = 'stg_albums'",
        )
    )
    assert types["release_date"] == "VARCHAR"
    assert types["release_year"] == "INTEGER"


def test_album_image_url_is_the_first_image(crafted):
    row = only(crafted["stg_albums"], album_id="album_plain")
    assert row["album_image_url"] == "https://images.example/album_plain-m-640.jpg"
    assert row["album_image_url"] == images("album_plain")[0]["url"]


@pytest.mark.parametrize("case", ["no_images_key", "null_images", "empty_images"])
def test_an_album_with_no_images_has_a_null_album_image_url(crafted, case):
    assert only_the_expected_tests_failed(crafted["first_target"]), crafted["first"].stdout
    assert only(crafted["stg_albums"], album_id=f"album_{case}")["album_image_url"] is None


def test_every_fake_album_holds_what_the_generator_gave_it(built, fake_week):
    expected = {
        album_id: {
            "album_id": album_id,
            "album_name": body["name"],
            "album_type": body["album_type"],
            "release_date": body["release_date"],
            "release_date_precision": body["release_date_precision"],
            "release_year": int(body["release_date"][:4]),
            "total_tracks": body["total_tracks"],
            "album_image_url": body["images"][0]["url"] if body["images"] else None,
        }
        for album_id, body in [*fake_week["albums"].items(), *fake_week["lookup_albums"].items()]
    }
    found = {
        r["album_id"]: {name: r[name] for name in COLUMNS["stg_albums"][:8]}
        for r in staged(built["warehouse"], "stg_albums")
    }
    assert found == expected
    # The fake week has the three awkward albums, and each reads as it should.
    (year_only,) = [a for a in found.values() if a["release_date_precision"] == "year"]
    assert year_only["release_date"] == str(year_only["release_year"])
    assert 1990 <= year_only["release_year"] <= 2025
    (no_images,) = [a for a in found.values() if a["album_image_url"] is None]
    assert fake_week["albums"][no_images["album_id"]]["images"] == []
    # An album read from a lookup's answer has no fetch time, and its file is the answer's.
    answer_files = {
        row[0] for row in query(built["warehouse"], "select source_file from raw.tracks")
    }
    for row in staged(built["warehouse"], "stg_albums"):
        if row["album_id"] in fake_week["lookup_albums"]:
            assert row["fetched_at"] is None
            assert row["source_file"] in answer_files
    assert [a for a in found.values() if a["album_type"] == "compilation"]
    with_images = [a for a in found.values() if a["album_image_url"]]
    assert all(a["album_image_url"].endswith("-640.jpg") for a in with_images)


def test_every_fake_track_holds_what_the_generator_gave_it(built, fake_week):
    expected = {
        track_id: {
            "track_id": track_id,
            "track_uri": body["uri"],
            "track_name": body["name"],
            "isrc": body["external_ids"]["isrc"],
            "duration_ms": body["duration_ms"],
            "album_id": body["album"]["id"],
        }
        for track_id, body in fake_week["tracks"].items()
    }
    # The tracks the generator's API gave. A track only the fake export has was never
    # given one of these, and has its own test above.
    found = {
        r["track_id"]: {name: r[name] for name in COLUMNS["stg_tracks"][:6]}
        for r in staged(built["warehouse"], "stg_tracks")
        if r["source"] == "api"
    }
    assert found == expected


def test_the_plain_crafted_track_reads_every_column(crafted):
    assert only(crafted["stg_tracks"], track_id="track_plain") == {
        "track_id": "track_plain",
        "track_uri": "spotify:track:track_plain",
        "track_name": "Invented track_plain",
        "isrc": "ZZINV2600042",
        "duration_ms": 187_654,
        "album_id": "album_plain",
        "source": "api",
        "fetched_at": microseconds(FETCHED_AT[FIRST_FILE]),
        "source_file": FIRST_FILE,
    }


def test_every_tracks_album_is_in_stg_albums(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        albums = {r["album_id"] for r in staged(warehouse, "stg_albums")}
        on = {r["album_id"] for r in staged(warehouse, "stg_tracks")} - {None}
        assert on and on <= albums


def test_the_catalogue_is_read_from_the_same_rows_as_the_plays(built, crafted):
    # Every play's track is in stg_tracks. In the fake week every track there is one a
    # play points at too: the lookups only ever ask about a track the export plays.
    played = {row[0] for row in query(built["warehouse"], "select track_id from staging.stg_plays")}
    assert played == {r["track_id"] for r in staged(built["warehouse"], "stg_tracks")}
    # The crafted warehouse has no export, so no play points at a track only a lookup
    # describes. A found answer is a track all the same (ADR 0033): those are the only
    # tracks with no play.
    played = {
        row[0] for row in query(crafted["warehouse"], "select track_id from staging.stg_plays")
    }
    assert {r["track_id"] for r in crafted["stg_tracks"]} - played == set(LOOKUP_ONLY_TRACKS)
    assert played <= {r["track_id"] for r in crafted["stg_tracks"]}


# The lookups' answers (ADR 0033): a found answer in raw.tracks is a track as the API sends
# one. It is read under the ID that was asked for, and the API's copy wins over it.


def test_a_track_only_a_lookup_describes_reads_every_column_from_its_answer(crafted):
    assert only(crafted["stg_tracks"], track_id="lookup_plain") == {
        "track_id": "lookup_plain",
        "track_uri": "spotify:track:lookup_plain",
        "track_name": "Invented lookup_plain",
        "isrc": "ZZINV2600077",
        "duration_ms": 234_567,
        "album_id": "album_lookup_plain",
        "source": "lookup",
        # An answer carries no fetch time. The file is the answer's own.
        "fetched_at": None,
        "source_file": lookup_file("lookup_plain"),
    }
    assert credits(crafted["stg_track_artists"], track_id="lookup_plain") == [
        ("artist_lookup_singer", "Invented artist lookup_singer", 0),
        ("artist_lookup_guest", "Invented artist lookup_guest", 1),
    ]
    fetched = [
        r["fetched_at"] for r in crafted["stg_track_artists"] if r["track_id"] == "lookup_plain"
    ]
    assert fetched == [None, None]


def test_an_album_only_a_lookup_describes_reads_every_column_from_the_answers_album(crafted):
    assert only(crafted["stg_albums"], album_id="album_lookup_plain") == {
        "album_id": "album_lookup_plain",
        "album_name": "Invented album_lookup_plain",
        "album_type": "album",
        "release_date": "2020-05-17",
        "release_date_precision": "day",
        "release_year": 2020,
        "total_tracks": 10,
        "album_image_url": "https://images.example/album_lookup_plain-m-640.jpg",
        "fetched_at": None,
        "source_file": lookup_file("lookup_plain"),
    }
    # The album's own list, not the track's.
    assert credits(crafted["stg_album_artists"], album_id="album_lookup_plain") == [
        ("artist_lookup_album_singer", "Invented artist lookup_album_singer", 0)
    ]


def test_a_relinked_answer_describes_the_track_that_was_asked_for(crafted):
    in_raw = query(
        crafted["warehouse"],
        "select answer ->> 'id' from raw.tracks where track_id = 'lookup_asked_for'",
    )
    assert in_raw == [("lookup_answered_as",)]

    row = only(crafted["stg_tracks"], track_id="lookup_asked_for")

    assert row["track_name"] == "Name of the relinked track"
    assert row["track_uri"] == "spotify:track:lookup_asked_for"
    assert row["album_id"] == "album_lookup_relinked"
    assert credits(crafted["stg_track_artists"], track_id="lookup_asked_for") == [
        ("artist_plain_singer", "Invented artist plain_singer", 0)
    ]
    # No row of any of the four models is keyed on the answer's own ID, or holds it at all.
    values = {
        value for model in COLUMNS for row in crafted[model] for value in row.values()
    }
    assert "lookup_answered_as" not in values
    assert "spotify:track:lookup_answered_as" not in values


def test_a_track_the_api_and_a_lookup_both_describe_keeps_what_the_api_says(crafted):
    in_raw = query(
        crafted["warehouse"],
        "select found, answer ->> 'name' from raw.tracks where track_id = 'track_plain'",
    )
    assert in_raw == [(True, "Name a lookup gave")]

    # The row test_the_plain_crafted_track_reads_every_column holds whole: the API's.
    row = only(crafted["stg_tracks"], track_id="track_plain")
    assert (row["source"], row["track_name"], row["isrc"], row["duration_ms"]) == (
        "api",
        "Invented track_plain",
        "ZZINV2600042",
        187_654,
    )
    assert row["source_file"] == FIRST_FILE
    # Its credits are from the same copy: the API's artist, and not the lookup's.
    assert credits(crafted["stg_track_artists"], track_id="track_plain") == [
        ("artist_plain_singer", "Invented artist plain_singer", 0)
    ]
    assert "artist_only_on_a_lookup" not in everything_named(crafted)


def test_an_album_the_api_and_a_lookup_both_describe_is_one_row_and_keeps_what_the_api_says(
    crafted,
):
    # Two answers carry album_plain, each with a title of its own, and so do the API's plays.
    in_raw = query(
        crafted["warehouse"],
        "select count(*) from raw.tracks "
        "where found and answer -> 'album' ->> 'id' = 'album_plain'",
    )
    assert in_raw == [(2,)]

    row = only(crafted["stg_albums"], album_id="album_plain")

    assert row["album_name"] == "Invented album_plain"
    # The newest of the API's copies, from one of the crafted responses: it has a fetch
    # time, which no answer has.
    assert row["fetched_at"] in {microseconds(moment) for moment in FETCHED_AT.values()}
    assert row["source_file"] in FETCHED_AT
    # Its credits come from the copy its row came from: the API's.
    assert credits(crafted["stg_album_artists"], album_id="album_plain") == [
        ("artist_plain_singer", "Invented artist plain_singer", 0)
    ]
    assert "artist_only_on_a_lookups_album" not in everything_named(crafted)
    # The track only the lookup describes is the lookup's all the same, on that album.
    track_row = only(crafted["stg_tracks"], track_id="lookup_on_api_album")
    assert (track_row["source"], track_row["album_id"]) == ("lookup", "album_plain")


def test_an_album_in_several_answers_is_one_row_from_the_answer_whose_file_sorts_last(crafted):
    row = only(crafted["stg_albums"], album_id="album_lookup_shared")

    assert row["album_name"] == "Title in the answer for c"
    assert row["source_file"] == lookup_file("lookup_on_shared_c")
    # The credits come from the same answer, and from no other.
    assert credits(crafted["stg_album_artists"], album_id="album_lookup_shared") == [
        ("artist_shared_album_in_c", "Invented artist shared_album_in_c", 0)
    ]
    named = everything_named(crafted)
    assert "artist_shared_album_in_a" not in named and "artist_shared_album_in_b" not in named
    # Each of the three tracks is a row of its own, on the one album.
    for letter in ("a", "b", "c"):
        on = only(crafted["stg_tracks"], track_id=f"lookup_on_shared_{letter}")
        assert on["album_id"] == "album_lookup_shared"


def test_a_found_answer_with_no_album_is_a_track_with_no_album_id(crafted):
    row = only(crafted["stg_tracks"], track_id="lookup_no_album")
    assert (row["source"], row["album_id"]) == ("lookup", None)


def test_a_not_found_answer_adds_no_track_album_or_credit(crafted):
    in_raw = query(crafted["warehouse"], "select track_id from raw.tracks where not found")
    assert sorted(in_raw) == [("lookup_not_found",), ("lookup_not_found_with_a_body",)]
    named = everything_named(crafted)
    # Only the `found` column says whether Spotify had the track: a body that looks like
    # a track is not read when it says no.
    for unread in (
        "lookup_not_found",
        "lookup_not_found_with_a_body",
        "album_only_in_a_not_found",
        "artist_only_on_not_found",
        "artist_only_on_not_found_album",
    ):
        assert unread not in named, unread


def test_the_catalogue_reads_the_lookups_with_a_union_and_has_no_join():
    # Staging has no joins (the data model). Each of the four stacks the API's copies and
    # the lookups' answers with `union all` and reads raw.tracks itself.
    for model in COLUMNS:
        text = (TRANSFORM / "models" / "staging" / f"{model}.sql").read_text(encoding="utf-8")
        code = " ".join(line.partition("--")[0] for line in text.splitlines()).lower()
        assert "join" not in code.replace("| join(", ""), model
        assert code.count("union all") >= 1, model
        assert "source('raw', 'plays_api')" in code, model
        assert "source('raw', 'tracks')" in code, model
        assert "ref(" not in code, model
        # A lookup's row is keyed on the ID that was asked for: the answer's own `id` and
        # `uri` are never read.
        assert "answer ->> 'id'" not in code and "answer ->> 'uri'" not in code, model
        assert "where found" in code, model


# AC6: the tests on the models, as the manifest shows them, and that they bite.


def generic_tests(target, model, name):
    """The built-in generic tests of one kind that are attached to one model."""
    return [
        node
        for node in manifest(target)["nodes"].values()
        if node.get("test_metadata", {}).get("name") == name
        and node["test_metadata"].get("namespace") is None
        and node["depends_on"]["nodes"] == [model_id(model)]
    ]


@pytest.mark.parametrize(("model", "key"), [("stg_tracks", "track_id"), ("stg_albums", "album_id")])
def test_a_one_column_key_has_unique_and_not_null(built, model, key):
    (unique,) = generic_tests(built["target"], model, "unique")
    # stg_tracks has a second not_null, on `source`: the one on the key is the one meant.
    (not_null,) = [
        test
        for test in generic_tests(built["target"], model, "not_null")
        if test["column_name"] != "source"
    ]
    for test in (unique, not_null):
        assert test["column_name"] == key
        assert test["test_metadata"]["kwargs"]["column_name"] == key
        assert statuses(built["target"])[test["unique_id"]] == "pass"


@pytest.mark.parametrize("model", ["stg_track_artists", "stg_album_artists"])
def test_a_two_column_key_has_the_unique_test_on_one_expression_and_not_null_on_each(built, model):
    (unique,) = generic_tests(built["target"], model, "unique")
    expression = unique["test_metadata"]["kwargs"]["column_name"]
    for column in KEYS[model]:
        assert column in expression, column
    assert unique["name"] == f"{model}_key_is_unique"
    # Attached to the model, not to one column.
    assert unique["column_name"] is None
    assert statuses(built["target"])[unique["unique_id"]] == "pass"

    not_null = generic_tests(built["target"], model, "not_null")
    assert {t["test_metadata"]["kwargs"]["column_name"] for t in not_null} == set(KEYS[model])
    assert {t["column_name"] for t in not_null} == set(KEYS[model])
    for test in not_null:
        assert statuses(built["target"])[test["unique_id"]] == "pass"


@pytest.mark.parametrize("model", ["stg_track_artists", "stg_album_artists"])
def test_the_key_expression_gives_one_value_for_each_key_and_no_more(crafted, model):
    (unique,) = generic_tests(crafted["first_target"], model, "unique")
    expression = unique["test_metadata"]["kwargs"]["column_name"]
    first, second = KEYS[model]
    rows, values, keys = query(
        crafted["warehouse"],
        f"select count(*), count(distinct {expression}), count(distinct ({first}, {second})) "
        f"from staging.{model}",
    )[0]
    # The crafted rows hold two keys that are one text when their halves are run together
    # (track_joined + r_credit and track_joinedr + _credit), so an expression with nothing
    # between the two columns gives fewer values than there are keys.
    assert rows == values == keys > 5


def test_album_type_has_an_accepted_values_test_for_the_three_known_types(built):
    (accepted,) = generic_tests(built["target"], "stg_albums", "accepted_values")
    assert accepted["column_name"] == "album_type"
    assert accepted["test_metadata"]["kwargs"]["values"] == ["album", "single", "compilation"]
    assert statuses(built["target"])[accepted["unique_id"]] == "pass"
    # All three are in the fake week, so the test passed on each of them.
    assert {r["album_type"] for r in staged(built["warehouse"], "stg_albums")} == {
        "album",
        "single",
        "compilation",
    }


def test_the_catalogue_models_have_these_tests_and_no_others(built):
    # not_null is on the keys only: nothing else is promised until the real data proves it.
    # The one exception came with the union (ADR 0032): stg_tracks.source, which the model
    # writes itself, has not_null and its accepted values. So stg_tracks has 4 tests, not 2.
    attached = {
        model: sorted(
            (node["test_metadata"]["name"], node["test_metadata"]["kwargs"].get("column_name"))
            for node in manifest(built["target"])["nodes"].values()
            if node["resource_type"] == "test" and node["depends_on"]["nodes"] == [model_id(model)]
        )
        for model in COLUMNS
    }
    assert {model: len(tests) for model, tests in attached.items()} == {
        "stg_tracks": 4,
        "stg_albums": 3,
        "stg_track_artists": 3,
        "stg_album_artists": 3,
    }
    assert attached["stg_tracks"] == [
        ("accepted_values", "source"),
        ("not_null", "source"),
        ("not_null", "track_id"),
        ("unique", "track_id"),
    ]
    (accepted,) = generic_tests(built["target"], "stg_tracks", "accepted_values")
    # 'lookup' came when the catalogue began to read the lookups' answers (ADR 0033).
    assert accepted["test_metadata"]["kwargs"]["values"] == ["api", "lookup", "export"]
    assert attached["stg_albums"] == [
        ("accepted_values", "album_type"),
        ("not_null", "album_id"),
        ("unique", "album_id"),
    ]


def test_a_raw_row_with_an_unknown_album_type_makes_dbt_build_exit_non_zero(crafted, tmp_path):
    unknown = extra_play(900, track("track_on_an_ep", album("album_ep", album_type="ep")))

    result, target = damaged_copy(crafted, tmp_path, [unknown])

    assert result.returncode != 0
    # Beside whichever tests the crafted rows fail anyway: dbt skips the album's position-0
    # one here, because dim_album is not built once a test on stg_albums has failed.
    (failed,) = [name for name in failed_tests(target) if name not in EXPECTED_FAILURES]
    assert failed.startswith("accepted_values_stg_albums_album_type")


def test_an_artist_credited_twice_on_a_track_or_an_album_fails_that_models_key_test(
    crafted, tmp_path
):
    twice = extra_play(
        901,
        track(
            "track_credited_twice",
            album("album_credited_twice", artists=[artist("echo"), artist("echo")]),
            artists=[artist("repeat"), artist("other"), artist("repeat")],
        ),
    )

    result, target = damaged_copy(crafted, tmp_path, [twice])

    assert result.returncode != 0
    # The two key tests, beside the album test the crafted rows fail anyway: fct_plays and
    # dim_track read neither credits model, so both are still built and that test still runs.
    assert failed_tests(target) == [
        ALBUM_TEST,
        "stg_album_artists_key_is_unique",
        "stg_track_artists_key_is_unique",
    ]


# AC7: four views in `staging`, with exactly these columns and no user_id.


def test_the_four_models_are_views_in_the_staging_schema(built):
    found = query(
        built["warehouse"],
        "select table_schema, table_name, table_type from information_schema.tables",
    )
    ours = [relation for relation in found if relation[1] in COLUMNS]
    assert sorted(ours) == [("staging", model, "VIEW") for model in sorted(COLUMNS)]
    nodes = manifest(built["target"])["nodes"]
    for model in COLUMNS:
        assert nodes[model_id(model)]["config"]["materialized"] == "view"
        assert nodes[model_id(model)]["schema"] == "staging"


@pytest.mark.parametrize("model", list(COLUMNS))
def test_each_model_has_exactly_its_columns_and_no_user_id(built, model):
    actual = [row[0] for row in query(built["warehouse"], f"describe staging.{model}")]
    assert actual == COLUMNS[model]
    assert "user_id" not in actual


def test_the_columns_have_the_types_the_marts_will_read(built):
    types = {
        (table, column): data_type
        for table, column, data_type in query(
            built["warehouse"],
            "select table_name, column_name, data_type from information_schema.columns "
            "where table_schema = 'staging'",
        )
    }
    for model in COLUMNS:
        assert types[(model, "fetched_at")] == "TIMESTAMP WITH TIME ZONE"
    assert types[("stg_tracks", "duration_ms")] == "INTEGER"
    assert types[("stg_albums", "total_tracks")] == "INTEGER"
    assert types[("stg_track_artists", "artist_position")] == "INTEGER"
    assert types[("stg_album_artists", "artist_position")] == "INTEGER"
    text = {key for key, data_type in types.items() if data_type == "VARCHAR" and key[0] in COLUMNS}
    assert ("stg_tracks", "track_id") in text and ("stg_album_artists", "artist_id") in text


def test_the_build_leaves_the_raw_tables_rows_unchanged(crafted):
    assert set(crafted["raw_before"]) == {"plays_api", "playlists_api", "plays_export", "tracks"}
    assert raw_snapshot(crafted["warehouse"]) == crafted["raw_before"]


# AC8: the rows are the same whatever the session time zone.


def test_the_rows_are_the_same_built_under_utc_and_under_los_angeles(crafted):
    for model in COLUMNS:
        assert crafted[model]
        assert crafted["rows_second"][model] == crafted[model], model


@pytest.mark.parametrize("zone", ZONES)
def test_the_rows_are_the_same_read_under_any_session_time_zone(built, crafted, zone):
    # A view runs its query when it is read, so the reader's time zone counts too.
    assert staged_all(crafted["warehouse"], zone) == {model: crafted[model] for model in COLUMNS}
    assert staged_all(built["warehouse"], zone) == staged_all(built["warehouse"], "UTC")


# AC9: every model and column is described, and each model's description states its grain.


def test_every_catalogue_model_and_column_has_a_description(built):
    nodes = manifest(built["target"])["nodes"]
    for model, columns in COLUMNS.items():
        node = nodes[model_id(model)]
        assert node["description"].strip(), model
        # Every column the view has is documented, in the view's own order, and no other.
        assert list(node["columns"]) == columns, model
        for name, column in node["columns"].items():
            assert column["description"].strip(), f"{model}.{name}"


@pytest.mark.parametrize("model", list(COLUMNS))
def test_each_catalogue_models_description_states_its_grain_and_names_its_key(built, model):
    description = " ".join(
        manifest(built["target"])["nodes"][model_id(model)]["description"].split()
    )
    assert description.startswith(GRAINS[model]), description
    for column in KEYS[model]:
        assert f"`{column}`" in description, column
