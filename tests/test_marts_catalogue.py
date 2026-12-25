"""The catalogue's marts: `dim_track`, `dim_album`, `dim_artist`, `bridge_track_artist` and
`bridge_album_artist`. Five tables in schema `marts`, each read from the catalogue's staging
views. Four of them hold their staging model's rows as they are. `dim_artist` is the one with
a rule of its own: every artist in either credits list, once, named as on the credit fetched
last.

Two warehouses are read here, both in temp folders and neither with a real play in it:

- the fake week (`built`, from conftest.py). Every copy of a fake track is the same, so an
  artist has one name everywhere and it can't show which credit `dim_artist` keeps. Its
  fake export has a few tracks the fake API never returned. Most have a found answer from
  the fake track lookups, and each of those is a whole row of `dim_track`, with its album
  in `dim_album` and its rows in both bridges (ADR 0033). The other two are rows of
  `dim_track` with a name and nothing else, and no row in a bridge (ADR 0032).
- a crafted one (`crafted`): a copy of the fake warehouse whose raw.plays_api is emptied and
  filled with invented rows. An artist is credited under a different name on each credit, so
  the name in `dim_artist` says which credit it came from. Its raw.tracks is emptied and
  filled the same way, with a few invented answers. Its raw.plays_export is emptied.

Every crafted track and album has at least one artist, so the crafted build passes. The
tracks and albums with none are added one at a time, to copies, to show the build stop.
"""

import itertools
import json
import shutil
from datetime import UTC, datetime, timedelta

import duckdb
import pytest
from dbt_runs import (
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
from ingestion.lookups import fake_tracks

# The five tables, each with exactly the columns it should have, in order.
COLUMNS = {
    "dim_track": ["track_id", "track_uri", "isrc", "track_name", "album_id", "duration_ms"],
    "dim_album": [
        "album_id",
        "album_name",
        "album_type",
        "release_year",
        "total_tracks",
        "album_image_url",
    ],
    "dim_artist": ["artist_id", "artist_name"],
    "bridge_track_artist": ["track_id", "artist_id", "artist_position"],
    "bridge_album_artist": ["album_id", "artist_id", "artist_position"],
}
KEYS = {
    "dim_track": ["track_id"],
    "dim_album": ["album_id"],
    "dim_artist": ["artist_id"],
    "bridge_track_artist": ["track_id", "artist_id"],
    "bridge_album_artist": ["album_id", "artist_id"],
}
# What one row is, as each model's description must say it.
GRAINS = {
    "dim_track": "Grain: one row per track.",
    "dim_album": "Grain: one row per album release.",
    "dim_artist": "Grain: one row per artist.",
    "bridge_track_artist": "Grain: one row per track–artist pair.",
    "bridge_album_artist": "Grain: one row per album–artist pair.",
}
# The staging view each table takes its rows from. dim_artist reads two, and is not here.
READS = {
    "dim_track": "stg_tracks",
    "dim_album": "stg_albums",
    "bridge_track_artist": "stg_track_artists",
    "bridge_album_artist": "stg_album_artists",
}
# The two singular tests, by the model each one holds to one position-0 credit.
POSITION_0_TESTS = {
    "dim_track": "assert_dim_track_has_exactly_one_position_0_artist",
    "dim_album": "assert_dim_album_has_exactly_one_position_0_artist",
}
BRIDGES = {"dim_track": "bridge_track_artist", "dim_album": "bridge_album_artist"}


def model_id(model):
    return f"model.backtrack.{model}"


def query(warehouse, sql):
    con = duckdb.connect(str(warehouse), read_only=True)
    rows = con.execute(sql).fetchall()
    con.close()
    return rows


def rows_of(warehouse, relation, columns):
    """These columns of every row of one table or view, sorted."""
    return query(warehouse, f"select {', '.join(columns)} from {relation} order by all")


def marts(warehouse):
    """Every row of each of the five tables, by table name."""
    return {
        model: rows_of(warehouse, f"marts.{model}", columns) for model, columns in COLUMNS.items()
    }


# The crafted rows. Every ID, name, URI and file name below is invented.

FIRST_FILE = "crafted/dt=2026-12-20/090000.json"
TIED_FILE_A = "crafted/dt=2026-12-20/100000_a.json"
TIED_FILE_B = "crafted/dt=2026-12-20/100000_b.json"
# Fetched after every other file, with a name that sorts before all of them.
LAST_FILE = "crafted/dt=2026-12-20/000000_fetched_last.json"
FETCHED_AT = {
    FIRST_FILE: "2026-12-20T09:00:00Z",
    # Two files fetched at the same instant: a credit in one ties with a credit in the other.
    TIED_FILE_A: "2026-12-20T10:00:00Z",
    TIED_FILE_B: "2026-12-20T10:00:00Z",
    LAST_FILE: "2026-12-20T11:00:00Z",
}
MISSING = object()  # a key the object doesn't have at all


def artist(name, shown=None):
    """An artist as a credit names it. `shown` is the name on this one credit."""
    return {
        "id": f"artist_{name}",
        "name": f"Invented artist {name}" if shown is None else shown,
        "uri": f"spotify:artist:artist_{name}",
    }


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
            "images": [
                {"height": 640, "url": f"https://images.example/{album_id}-640.jpg", "width": 640},
                {"height": 64, "url": f"https://images.example/{album_id}-64.jpg", "width": 64},
            ],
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

    Each row is a play of its own, a minute after the one before, in the next free place in
    its file. What matters to the marts is which file a credit is in, because the file
    decides its fetched_at.
    """
    rows = []
    free = dict.fromkeys(FETCHED_AT, 0)
    minutes = iter(range(10_000))

    def add(source_file, body, time=MISSING):
        moment = datetime(2026, 12, 1, 8, tzinfo=UTC) + timedelta(minutes=next(minutes))
        item = {
            "track": body,
            "played_at": fake_api.to_iso(moment) if time is MISSING else time,
            "context": None,
        }
        rows.append((1, source_file, free[source_file], item))
        free[source_file] += 1

    # Unreadable: no played_at, and no track ID. Each credits artists no other row has, in
    # the newest file, so an artist taken from one of them would show.
    add(
        LAST_FILE,
        track(
            "track_no_time",
            album("album_only_no_time", artists=[artist("only_on_album_no_time")]),
            artists=[artist("only_on_track_no_time")],
        ),
        time=None,
    )
    add(
        LAST_FILE,
        track(
            None,
            album("album_only_no_track_id", artists=[artist("only_on_album_no_track_id")]),
            artists=[artist("only_on_track_no_track_id")],
        ),
    )

    # One track and one album to read every column of: no value here is a default.
    add(
        FIRST_FILE,
        track(
            "track_every_column",
            album(
                "album_every_column",
                album_type="single",
                release_date="1987-06-05",
                total_tracks=7,
            ),
            duration_ms=187_654,
            external_ids={"isrc": "ZZINV2600042"},
        ),
    )
    # A track with no album: a row in dim_track with a null album_id.
    add(FIRST_FILE, track("track_no_album", album=None))

    # Three artists on a track, in an order that is not the order of their IDs. Its album
    # is a compilation: the album's own artist is on none of its tracks.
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

    # Two tracks, and their two albums, whose IDs and artist IDs spell the same text when
    # written one after the other: track_joined + r_credit, and track_joinedr + _credit.
    # A key test on the two halves with nothing between them would call them one key.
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

    # A track whose newest copy credits someone else. The old artist is on nothing now.
    add(FIRST_FILE, track("track_recredited", artists=[artist("old_only")]))
    add(LAST_FILE, track("track_recredited", artists=[artist("new_only")]))

    # An artist under three names, each fetched at its own time. The credit fetched last
    # loses every tie-break: it is an album's credit, on the album with the lowest ID, and
    # its name is neither the first nor the last of the three. Only fetched_at picks it.
    add(
        FIRST_FILE,
        track(
            "zz_track_renamed_first",
            artists=[artist("renamed", "Aaa name fetched first")],
        ),
    )
    add(
        TIED_FILE_B,
        track(
            "zy_track_renamed_second",
            artists=[artist("renamed", "Zzz name fetched second")],
        ),
    )
    add(
        LAST_FILE,
        track(
            "track_on_renamed_album",
            album("aa_album_renamed_last", artists=[artist("renamed", "Mmm name fetched last")]),
        ),
    )

    # The normal tie: one play credits an artist on the track and on its album, at one
    # fetched_at. A second album, in a file fetched at the same instant, ties too. The
    # track's credit is the one to keep. Its parent's ID is neither the first nor the last
    # of the three, and neither is its name, so a tie broken on either alone picks another.
    add(
        TIED_FILE_A,
        track(
            "track_tied_lists",
            album(
                "zz_album_tied_lists",
                artists=[artist("tied_lists", "Zzz name on the play's album")],
            ),
            artists=[artist("tied_lists", "Mmm name on the track")],
        ),
    )
    add(
        TIED_FILE_B,
        track(
            "track_on_other_tied_album",
            album(
                "aa_album_tied_lists_other",
                artists=[artist("tied_lists", "Bbb name on another album")],
            ),
        ),
    )
    # And an older credit on a track with a higher ID: a rule that forgot fetched_at and
    # went straight to "a track's credit, highest track ID" would keep this one.
    add(
        FIRST_FILE,
        track(
            "zzz_track_tied_lists_older",
            artists=[artist("tied_lists", "Aaa name fetched earlier")],
        ),
    )

    # A tie inside one list: three tracks, fetched at the same instant, credit one artist.
    # The track with the highest ID is the one to keep. It is not the first or the last
    # added, and its name is neither the first nor the last of the three.
    for letter, source_file, shown in (
        ("a", TIED_FILE_A, "Zzz name on track a"),
        ("c", TIED_FILE_B, "Mmm name on track c"),
        ("b", TIED_FILE_A, "Aaa name on track b"),
    ):
        add(
            source_file,
            track(f"track_tied_{letter}", artists=[artist("tied_tracks", shown)]),
        )
    # The same for three albums.
    for letter, source_file, shown in (
        ("a", TIED_FILE_B, "Zzz name on album a"),
        ("c", TIED_FILE_A, "Mmm name on album c"),
        ("b", TIED_FILE_B, "Aaa name on album b"),
    ):
        add(
            source_file,
            track(
                f"track_on_album_tied_{letter}",
                album(f"album_tied_{letter}", artists=[artist("tied_albums", shown)]),
            ),
        )

    # An artist the API credits once, on an album, and a lookup's answer credits on a track
    # (crafted_lookups, below). The API's credit loses every tie-break: it is an album's,
    # on the lower ID, under the lower name. Only having a fetch time picks it.
    add(
        FIRST_FILE,
        track(
            "track_on_album_known_to_both",
            album(
                "aa_album_known_to_both",
                artists=[artist("known_to_both", "Mmm name the API gave")],
            ),
        ),
    )
    return rows


def lookup_file(track_id):
    """Where a found answer's file would be in the raw zone: named for the ID asked for."""
    return f"crafted/spotify_api/tracks/found/{track_id}.json"


def crafted_lookups():
    """The found answers of the track lookups, as (the track ID asked for, the answer).

    An answer is a track as the API sends one, so track() and album() build it.
    """
    return [
        # One track only a lookup describes, and its album, to read every column of.
        (
            "lookup_every_column",
            track(
                "lookup_every_column",
                album(
                    "album_lookup_every_column",
                    album_type="compilation",
                    release_date="1991",
                    release_date_precision="year",
                    total_tracks=3,
                    artists=[artist("lookup_album_singer")],
                ),
                artists=[artist("lookup_singer"), artist("lookup_guest")],
                duration_ms=198_765,
                external_ids={"isrc": "ZZINV2600088"},
            ),
        ),
        # The lookup's side of the artist both sources name: a track's credit, on the
        # highest ID there is, under the highest name. It has no fetch time, so it loses.
        (
            "zzzz_lookup_known_to_both",
            track(
                "zzzz_lookup_known_to_both",
                artists=[artist("known_to_both", "Zzz name a lookup gave")],
            ),
        ),
        # An artist only the lookups name, under a name of its own in each of two answers.
        # Neither credit has a fetch time, so the rest of the order decides, as it does for
        # the API's ties: the track with the highest ID, which has the lower name.
        (
            "lookup_names_a",
            track("lookup_names_a", artists=[artist("only_in_lookups", "Mmm name in lookup a")]),
        ),
        (
            "lookup_names_b",
            track("lookup_names_b", artists=[artist("only_in_lookups", "Aaa name in lookup b")]),
        ),
    ]


# What dim_artist should hold for the crafted rows: every artist on a kept credit, once, with
# the name to keep. Written out by hand, not worked out from crafted_rows().
CRAFTED_ARTISTS = sorted(
    [
        ("artist_plain_singer", "Invented artist plain_singer"),
        ("artist_various", "Invented artist various"),
        ("artist_zed", "Invented artist zed"),
        ("artist_alpha", "Invented artist alpha"),
        ("artist_mid", "Invented artist mid"),
        ("r_credit", "Invented artist r_credit"),
        ("_credit", "Invented artist _credit"),
        ("artist_new_only", "Invented artist new_only"),
        ("artist_renamed", "Mmm name fetched last"),
        ("artist_tied_lists", "Mmm name on the track"),
        ("artist_tied_tracks", "Mmm name on track c"),
        ("artist_tied_albums", "Mmm name on album c"),
        # Named by the lookups' answers (ADR 0033).
        ("artist_lookup_singer", "Invented artist lookup_singer"),
        ("artist_lookup_guest", "Invented artist lookup_guest"),
        ("artist_lookup_album_singer", "Invented artist lookup_album_singer"),
        ("artist_known_to_both", "Mmm name the API gave"),
        ("artist_only_in_lookups", "Aaa name in lookup b"),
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


def marts_or_nothing(warehouse):
    """Every table's rows, or None for each if a table is missing.

    A broken build must fail the tests that read it, each for its own reason, not stop the
    fixture: test_the_crafted_build_passes_every_test_both_times says whether it passed.
    """
    try:
        return marts(warehouse)
    except duckdb.Error:
        return dict.fromkeys(COLUMNS)


@pytest.fixture(scope="module")
def crafted(built, tmp_path_factory):
    """The crafted warehouse, built twice: under UTC, then under Los Angeles time."""
    work = tmp_path_factory.mktemp("crafted-marts")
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
    for track_id, answer in crafted_lookups():
        con.execute(
            """
            insert into raw.tracks
            select
                ? as track_id,
                true as found,
                cast(? as json) as answer,
                ? as source_file,
                now() as loaded_at
            """,
            [track_id, json.dumps(answer), lookup_file(track_id)],
        )
    con.close()
    raw_before = raw_snapshot(warehouse)

    first, first_target = run_dbt(work, warehouse, "utc", time_zone="UTC")
    rows_first = marts_or_nothing(warehouse)
    second, second_target = run_dbt(work, warehouse, "los-angeles", time_zone="America/Los_Angeles")
    rows_second = marts_or_nothing(warehouse)
    return {
        "work": work,
        "warehouse": warehouse,
        "raw_before": raw_before,
        "first": first,
        "first_target": first_target,
        "second": second,
        "second_target": second_target,
        "rows_second": rows_second,
        # Each table's rows from the first build, under the table's name.
        **rows_first,
    }


def damaged_copy(crafted, folder, body):
    """A copy of the crafted warehouse with one more play, and one dbt build on it."""
    warehouse = folder / "damaged.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    item = {"track": body, "played_at": "2026-12-06T09:00:00.000Z", "context": None}
    con = duckdb.connect(str(warehouse))
    add_plays(con, [(1, FIRST_FILE, 900, item)])
    con.close()
    return run_dbt(folder, warehouse, "damaged")


def failed_tests(target):
    return sorted(uid.split(".")[2] for uid, status in statuses(target).items() if status == "fail")


@pytest.fixture(scope="module")
def fake_week():
    """Each fake track as the API "sent" it, by ID. Every copy of a fake track is the same.

    `named_only` is the tracks only the fake export has, by ID, each with the name its
    newest record gives it. `looked_up` is the found answers to the lookups of those
    tracks, by the ID that was asked for, and `lookup_albums` the albums in them, by ID.
    """
    tracks = {}
    responses = fake_api.build_responses(seed=1, days=7)
    for _, response in responses:
        for item in response["items"]:
            body = item["track"]
            assert tracks.setdefault(body["id"], body) == body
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
    # for. One of the other two was not found, and one has no answer yet.
    assert len(looked_up) == 4 and set(looked_up) < set(named_only)
    assert len([asked for asked, body in looked_up.items() if body["id"] != asked]) == 1
    assert len([answer for answer in answers if not answer.found]) == 1
    lookup_albums = {body["album"]["id"]: body["album"] for body in looked_up.values()}
    assert lookup_albums and not set(lookup_albums) & set(albums)
    return {
        "tracks": tracks,
        "albums": albums,
        "named_only": named_only,
        "looked_up": looked_up,
        "lookup_albums": lookup_albums,
    }


# AC1: five tables in `marts`, with exactly these columns, no user_id, and the rows of the
# staging model each one reads.


def test_the_five_models_are_tables_in_the_marts_schema(built):
    assert built["result"].returncode == 0, built["result"].stdout
    found = query(
        built["warehouse"],
        "select table_schema, table_name, table_type from information_schema.tables",
    )
    ours = [relation for relation in found if relation[1] in COLUMNS]
    assert sorted(ours) == [("marts", model, "BASE TABLE") for model in sorted(COLUMNS)]
    nodes = manifest(built["target"])["nodes"]
    for model in COLUMNS:
        assert nodes[model_id(model)]["config"]["materialized"] == "table"
        assert nodes[model_id(model)]["schema"] == "marts"
        assert statuses(built["target"])[model_id(model)] == "success"


def test_no_main_marts_schema_is_made(built):
    schemas = {r[0] for r in query(built["warehouse"], "select schema_name from duckdb_schemas()")}
    assert "marts" in schemas
    assert "main_marts" not in schemas
    assert not [name for name in schemas if name.startswith("main_")]


@pytest.mark.parametrize("model", list(COLUMNS))
def test_each_table_has_exactly_its_columns_and_no_user_id(built, model):
    actual = [row[0] for row in query(built["warehouse"], f"describe marts.{model}")]
    assert actual == COLUMNS[model]
    assert "user_id" not in actual


def test_the_columns_keep_the_types_staging_gave_them(built):
    types = {
        (table, column): data_type
        for table, column, data_type in query(
            built["warehouse"],
            # The catalogue's five only: the marts schema holds other tables too, each with
            # a test file of its own.
            "select table_name, column_name, data_type from information_schema.columns "
            f"where table_schema = 'marts' and table_name in ({', '.join(map(repr, COLUMNS))})",
        )
    }
    assert set(types) == {
        (model, column) for model, columns in COLUMNS.items() for column in columns
    }
    whole_numbers = {
        ("dim_track", "duration_ms"),
        ("dim_album", "release_year"),
        ("dim_album", "total_tracks"),
        ("bridge_track_artist", "artist_position"),
        ("bridge_album_artist", "artist_position"),
    }
    for key, data_type in types.items():
        assert data_type == ("INTEGER" if key in whole_numbers else "VARCHAR"), key


@pytest.mark.parametrize("model", list(READS))
def test_each_dimension_and_bridge_has_exactly_the_rows_of_its_staging_model(built, crafted, model):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        in_staging = rows_of(warehouse, f"staging.{READS[model]}", COLUMNS[model])
        in_marts = rows_of(warehouse, f"marts.{model}", COLUMNS[model])
        assert in_marts == in_staging
        assert len(in_marts) > 5


def test_the_crafted_track_and_album_read_every_column(crafted):
    assert [row for row in crafted["dim_track"] if row[0] == "track_every_column"] == [
        (
            "track_every_column",
            "spotify:track:track_every_column",
            "ZZINV2600042",
            "Invented track_every_column",
            "album_every_column",
            187_654,
        )
    ]
    assert [row for row in crafted["dim_album"] if row[0] == "album_every_column"] == [
        (
            "album_every_column",
            "Invented album_every_column",
            "single",
            1987,
            7,
            "https://images.example/album_every_column-640.jpg",
        )
    ]


def test_every_fake_track_and_album_holds_what_the_generator_gave_it(built, fake_week):
    # Until the union dim_track held the API's tracks alone. A track only the fake export
    # has is a row too since (ADR 0032). With a found answer it holds what the answer
    # says, under the ID that was asked for (ADR 0033). With none it holds its ID, its URI
    # and its name, and nothing else.
    tracks = sorted(
        [
            *(
                (
                    body["id"],
                    body["uri"],
                    body["external_ids"]["isrc"],
                    body["name"],
                    body["album"]["id"],
                    body["duration_ms"],
                )
                for body in fake_week["tracks"].values()
            ),
            *(
                (
                    asked,
                    f"spotify:track:{asked}",
                    body["external_ids"]["isrc"],
                    body["name"],
                    body["album"]["id"],
                    body["duration_ms"],
                )
                for asked, body in fake_week["looked_up"].items()
            ),
            *(
                (track_id, f"spotify:track:{track_id}", None, name, None, None)
                for track_id, name in fake_week["named_only"].items()
                if track_id not in fake_week["looked_up"]
            ),
        ],
        # A track ID is there once, so nothing after it is compared: a None can't be.
        key=lambda row: row[0],
    )
    albums = sorted(
        (
            body["id"],
            body["name"],
            body["album_type"],
            int(body["release_date"][:4]),
            body["total_tracks"],
            body["images"][0]["url"] if body["images"] else None,
        )
        for body in [*fake_week["albums"].values(), *fake_week["lookup_albums"].values()]
    )
    assert rows_of(built["warehouse"], "marts.dim_track", COLUMNS["dim_track"]) == tracks
    found = rows_of(built["warehouse"], "marts.dim_album", COLUMNS["dim_album"])
    # A null sorts last in DuckDB and can't be sorted in Python, so compare as sets.
    assert len(found) == len(albums)
    assert set(found) == set(albums)
    # The week's three awkward albums are in the table: a compilation, and one with no cover.
    assert [row for row in found if row[2] == "compilation"]
    assert [row for row in found if row[5] is None]


def test_a_fake_track_only_the_export_has_is_in_dim_track_and_one_with_no_answer_in_no_bridge(
    built, fake_week
):
    only_export = sorted(fake_week["named_only"])
    listed = ", ".join(f"'{track_id}'" for track_id in only_export)
    name_only = sorted(set(only_export) - set(fake_week["looked_up"]))

    # One row each in dim_track, so every play of one finds its track.
    assert query(
        built["warehouse"],
        f"select track_id from marts.dim_track where track_id in ({listed}) order by track_id",
    ) == [(track_id,) for track_id in only_export]
    played = query(
        built["warehouse"],
        f"select count(*) from marts.fct_plays where track_id in ({listed})",
    )
    assert played[0][0] >= len(only_export)
    # The track Spotify didn't have and the track not looked up yet: the export has no
    # artist IDs, so the bridge has no row for either (ADR 0032). The four with a found
    # answer are the only ones of the six in the bridge.
    assert len(name_only) == 2
    bridged = query(
        built["warehouse"],
        "select distinct track_id from marts.bridge_track_artist "
        f"where track_id in ({listed}) order by track_id",
    )
    assert [row[0] for row in bridged] == sorted(fake_week["looked_up"])
    # dim_artist holds the artists the fake API credited and the ones the answers credit,
    # and no one else.
    credited = {
        artist["id"]
        for body in [*fake_week["tracks"].values(), *fake_week["looked_up"].values()]
        for artist in [*body["artists"], *body["album"]["artists"]]
    }
    assert {
        row[0] for row in query(built["warehouse"], "select artist_id from marts.dim_artist")
    } == credited


def test_a_fake_track_with_a_found_answer_has_its_album_its_artists_and_both_bridges(
    built, fake_week
):
    # AC1, in the marts: what the answer says, under the ID that was asked for.
    tracks = {
        row[0]: row for row in rows_of(built["warehouse"], "marts.dim_track", COLUMNS["dim_track"])
    }
    albums = {row[0] for row in query(built["warehouse"], "select album_id from marts.dim_album")}
    artists = dict(rows_of(built["warehouse"], "marts.dim_artist", COLUMNS["dim_artist"]))
    on_tracks = rows_of(
        built["warehouse"], "marts.bridge_track_artist", COLUMNS["bridge_track_artist"]
    )
    on_albums = rows_of(
        built["warehouse"], "marts.bridge_album_artist", COLUMNS["bridge_album_artist"]
    )

    for asked, body in fake_week["looked_up"].items():
        assert tracks[asked] == (
            asked,
            f"spotify:track:{asked}",
            body["external_ids"]["isrc"],
            body["name"],
            body["album"]["id"],
            body["duration_ms"],
        )
        assert body["album"]["id"] in albums
        assert sorted(row for row in on_tracks if row[0] == asked) == sorted(
            (asked, credited["id"], position) for position, credited in enumerate(body["artists"])
        )
        assert sorted(row for row in on_albums if row[0] == body["album"]["id"]) == sorted(
            (body["album"]["id"], credited["id"], position)
            for position, credited in enumerate(body["album"]["artists"])
        )
        for credited in [*body["artists"], *body["album"]["artists"]]:
            assert artists[credited["id"]] == credited["name"]
    # The relinked answer's own ID is a key of nothing: not a track, and on no bridge row.
    (answered_as,) = [
        body["id"] for asked, body in fake_week["looked_up"].items() if body["id"] != asked
    ]
    assert answered_as not in tracks
    assert answered_as not in {row[0] for row in on_tracks}


def test_a_crafted_track_only_a_lookup_describes_is_in_every_table_it_should_be(crafted):
    assert [row for row in crafted["dim_track"] if row[0] == "lookup_every_column"] == [
        (
            "lookup_every_column",
            "spotify:track:lookup_every_column",
            "ZZINV2600088",
            "Invented lookup_every_column",
            "album_lookup_every_column",
            198_765,
        )
    ]
    assert [row for row in crafted["dim_album"] if row[0] == "album_lookup_every_column"] == [
        (
            "album_lookup_every_column",
            "Invented album_lookup_every_column",
            "compilation",
            1991,
            3,
            "https://images.example/album_lookup_every_column-640.jpg",
        )
    ]
    assert [row for row in crafted["bridge_track_artist"] if row[0] == "lookup_every_column"] == [
        ("lookup_every_column", "artist_lookup_guest", 1),
        ("lookup_every_column", "artist_lookup_singer", 0),
    ]
    assert [
        row for row in crafted["bridge_album_artist"] if row[0] == "album_lookup_every_column"
    ] == [("album_lookup_every_column", "artist_lookup_album_singer", 0)]
    named = dict(crafted["dim_artist"])
    for name in ("lookup_singer", "lookup_guest", "lookup_album_singer"):
        assert named[f"artist_{name}"] == f"Invented artist {name}"


def test_a_bridge_holds_a_tracks_artists_in_spotifys_order_from_position_0(crafted):
    assert [row for row in crafted["bridge_track_artist"] if row[0] == "track_three_artists"] == [
        ("track_three_artists", "artist_alpha", 1),
        ("track_three_artists", "artist_mid", 2),
        ("track_three_artists", "artist_zed", 0),
    ]
    assert [row for row in crafted["bridge_album_artist"] if row[0] == "album_two_artists"] == [
        ("album_two_artists", "artist_alpha", 1),
        ("album_two_artists", "artist_zed", 0),
    ]


def test_the_crafted_build_passes_every_test_both_times(crafted):
    for result, target in (
        (crafted["first"], crafted["first_target"]),
        (crafted["second"], crafted["second_target"]),
    ):
        assert result.returncode == 0, result.stdout
        for model in COLUMNS:
            assert statuses(target)[model_id(model)] == "success"
        assert not_passed(target) == {}
        assert "WARN=0" in result.stdout


def test_the_build_leaves_the_raw_tables_rows_unchanged(crafted):
    assert set(crafted["raw_before"]) == {"plays_api", "playlists_api", "plays_export", "tracks"}
    assert raw_snapshot(crafted["warehouse"]) == crafted["raw_before"]


# AC2: dim_artist has every artist from either credits list, once, named as on the credit
# fetched last, with a total tie-break.


def test_dim_artist_has_every_fake_artist_from_either_list_once(built, fake_week):
    # The fake API's credits and the ones in the lookups' found answers.
    on_tracks = {
        credited["id"]: credited["name"]
        for body in [*fake_week["tracks"].values(), *fake_week["looked_up"].values()]
        for credited in body["artists"]
    }
    on_albums = {
        credited["id"]: credited["name"]
        for body in [*fake_week["albums"].values(), *fake_week["lookup_albums"].values()]
        for credited in body["artists"]
    }
    found = rows_of(built["warehouse"], "marts.dim_artist", COLUMNS["dim_artist"])

    assert found == sorted({**on_tracks, **on_albums}.items())
    assert len({artist_id for artist_id, _ in found}) == len(found)
    # Both lists add someone: an artist on a track and on no album, and the other way round.
    assert set(on_tracks) - set(on_albums)
    assert set(on_albums) - set(on_tracks)


def test_the_fake_compilations_album_artist_is_in_dim_artist_and_on_no_track(built):
    various = fake_api.VARIOUS_ARTISTS
    artists = rows_of(built["warehouse"], "marts.dim_artist", COLUMNS["dim_artist"])
    on_tracks = query(
        built["warehouse"], "select distinct artist_id from marts.bridge_track_artist"
    )
    on_albums = query(
        built["warehouse"], "select distinct artist_id from marts.bridge_album_artist"
    )

    assert (various["id"], various["name"]) in artists
    assert on_tracks
    assert (various["id"],) not in on_tracks
    assert (various["id"],) in on_albums


def test_dim_artist_has_exactly_the_artists_on_the_crafted_credits_once_each(crafted):
    assert [artist_id for artist_id, _ in crafted["dim_artist"]] == [
        artist_id for artist_id, _ in CRAFTED_ARTISTS
    ]
    # The same artists as the two bridges name, and no one else.
    credited = query(
        crafted["warehouse"],
        "select artist_id from marts.bridge_track_artist "
        "union select artist_id from marts.bridge_album_artist order by all",
    )
    assert [row[0] for row in credited] == [artist_id for artist_id, _ in CRAFTED_ARTISTS]


def test_a_crafted_compilations_album_artist_is_in_dim_artist_and_on_no_track(crafted):
    assert ("artist_various", "Invented artist various") in crafted["dim_artist"]
    assert ("album_compilation", "artist_various", 0) in crafted["bridge_album_artist"]
    assert "artist_various" not in {row[1] for row in crafted["bridge_track_artist"]}


def test_an_artist_on_no_kept_credit_is_not_in_dim_artist(crafted):
    named = {artist_id for artist_id, _ in crafted["dim_artist"]}
    assert named
    # Only on an older copy of a track, whose newest copy credits someone else.
    assert "artist_old_only" not in named
    assert "artist_new_only" in named
    # Only on a raw row with no played_at, or with no track ID.
    for unreadable in ("no_time", "no_track_id"):
        assert f"artist_only_on_track_{unreadable}" not in named
        assert f"artist_only_on_album_{unreadable}" not in named


def name_of(crafted, artist_id):
    """The one name dim_artist holds for an artist. Fails if the artist is missing or twice."""
    (name,) = [name for found, name in crafted["dim_artist"] if found == artist_id]
    return name


def test_an_artists_name_is_the_one_on_the_credit_fetched_last(crafted):
    # The credit fetched last is an album's, on the lowest album ID, with the middle name:
    # it loses every tie-break, so only fetched_at picks it.
    assert name_of(crafted, "artist_renamed") == "Mmm name fetched last"


def test_a_tie_between_a_tracks_credit_and_an_albums_keeps_the_tracks(crafted):
    # One play credits the artist on the track and on its album at the same fetched_at.
    # Broken on the parent's ID alone, or on the name alone, the tie goes to an album.
    assert name_of(crafted, "artist_tied_lists") == "Mmm name on the track"


def test_a_tie_between_credits_in_one_list_keeps_the_parent_with_the_highest_id(crafted):
    assert name_of(crafted, "artist_tied_tracks") == "Mmm name on track c"
    assert name_of(crafted, "artist_tied_albums") == "Mmm name on album c"


def test_an_artist_the_api_and_a_lookup_both_name_keeps_the_apis_name(crafted):
    # The lookup's credit would win every tie-break. It has no fetch time, and that alone
    # puts it after the API's (ADR 0033).
    credits = query(
        crafted["warehouse"],
        "select artist_name, fetched_at is null from staging.stg_track_artists "
        "where artist_id = 'artist_known_to_both' "
        "union all "
        "select artist_name, fetched_at is null from staging.stg_album_artists "
        "where artist_id = 'artist_known_to_both' order by all",
    )
    assert credits == [("Mmm name the API gave", False), ("Zzz name a lookup gave", True)]
    assert name_of(crafted, "artist_known_to_both") == "Mmm name the API gave"


def test_an_artist_only_lookups_name_keeps_the_name_on_the_track_with_the_highest_id(crafted):
    # No fetch time on either credit, so they tie there, and the track's ID decides.
    assert name_of(crafted, "artist_only_in_lookups") == "Aaa name in lookup b"


def test_the_crafted_ties_really_are_ties_on_fetched_at(crafted):
    # Every credit the three tie tests choose between was fetched at the same instant.
    for artist_id, tied in (
        ("artist_tied_lists", 3),
        ("artist_tied_tracks", 3),
        ("artist_tied_albums", 3),
    ):
        newest = query(
            crafted["warehouse"],
            f"""
            with credits as (
                select artist_name, fetched_at
                from staging.stg_track_artists
                where artist_id = '{artist_id}'
                union all
                select artist_name, fetched_at
                from staging.stg_album_artists
                where artist_id = '{artist_id}'
            )
            select count(*), count(distinct artist_name)
            from credits
            where fetched_at = (select max(fetched_at) from credits)
            """,
        )
        assert newest == [(tied, tied)], artist_id


def test_dim_artists_tie_break_never_depends_on_the_order_of_the_rows():
    # The model's own query, run on stand-in tables with ref() swapped for their names. All
    # four credits tie on fetched_at. Two are on one track under two names, which staging's
    # key test would fail: here it reaches the last tie-break, the name.
    text = (TRANSFORM / "models" / "marts" / "dim_artist.sql").read_text()
    assert text.count("{{") == 2
    sql = text.replace("{{ ref('stg_track_artists') }}", "track_credits_stand_in").replace(
        "{{ ref('stg_album_artists') }}", "album_credits_stand_in"
    )
    assert "{{" not in sql
    credits = [
        ("track", "track_a", "Zzz name on track a"),
        ("track", "track_b", "Mmm name on track b"),
        ("track", "track_b", "Aaa other name on track b"),
        ("album", "zz_album", "Zzz name on the album"),
    ]
    kept = set()
    for order in itertools.permutations(credits):
        con = duckdb.connect()
        for kind in ("track", "album"):
            con.execute(
                f"create table {kind}_credits_stand_in ({kind}_id varchar, artist_id varchar, "
                "artist_name varchar, artist_position integer, fetched_at timestamptz)"
            )
        for kind, parent, name in order:
            con.execute(
                f"insert into {kind}_credits_stand_in values "
                "(?, 'artist_x', ?, 0, timestamptz '2026-12-20 10:00:00+00')",
                [parent, name],
            )
        kept.add(tuple(con.execute(sql).fetchall()))
        con.close()

    # A track's credit before an album's, then the highest track ID, then the highest name.
    assert kept == {(("artist_x", "Mmm name on track b"),)}


# AC3: the tests on the models, as the manifest shows them.


def attached(target, model):
    """The generic tests written under one model in the .yml, as (kind, column or expression)."""
    return sorted(
        (node["test_metadata"]["name"], node["test_metadata"]["kwargs"]["column_name"])
        for node in manifest(target)["nodes"].values()
        if node["resource_type"] == "test" and node.get("attached_node") == model_id(model)
    )


def generic_tests(target, model, name):
    return [
        node
        for node in manifest(target)["nodes"].values()
        if node["resource_type"] == "test"
        and node.get("attached_node") == model_id(model)
        and node["test_metadata"]["name"] == name
        and node["test_metadata"].get("namespace") is None
    ]


def test_the_marts_have_these_tests_and_no_others(built):
    # not_null is on the keys only: nothing else is promised until the real data proves it.
    assert {model: attached(built["target"], model) for model in COLUMNS} == {
        "dim_track": [
            ("not_null", "track_id"),
            ("relationships", "album_id"),
            ("unique", "track_id"),
        ],
        "dim_album": [("not_null", "album_id"), ("unique", "album_id")],
        "dim_artist": [("not_null", "artist_id"), ("unique", "artist_id")],
        "bridge_track_artist": [
            ("not_null", "artist_id"),
            ("not_null", "track_id"),
            ("relationships", "artist_id"),
            ("relationships", "track_id"),
            ("unique", "track_id || '|' || artist_id"),
        ],
        "bridge_album_artist": [
            ("not_null", "album_id"),
            ("not_null", "artist_id"),
            ("relationships", "album_id"),
            ("relationships", "artist_id"),
            ("unique", "album_id || '|' || artist_id"),
        ],
    }
    # Every one of them passed on the fake week.
    found = statuses(built["target"])
    for node in manifest(built["target"])["nodes"].values():
        if node.get("attached_node") in {model_id(model) for model in COLUMNS}:
            assert found[node["unique_id"]] == "pass", node["unique_id"]


@pytest.mark.parametrize("model", ["dim_track", "dim_album", "dim_artist"])
def test_a_one_column_key_has_unique_and_not_null(built, model):
    (key,) = KEYS[model]
    (unique,) = generic_tests(built["target"], model, "unique")
    (not_null,) = generic_tests(built["target"], model, "not_null")
    for test in (unique, not_null):
        assert test["column_name"] == key
        assert test["test_metadata"]["kwargs"]["column_name"] == key
        assert statuses(built["target"])[test["unique_id"]] == "pass"


@pytest.mark.parametrize("model", ["bridge_track_artist", "bridge_album_artist"])
def test_a_bridge_key_has_the_unique_test_on_one_expression_and_not_null_on_each(built, model):
    (unique,) = generic_tests(built["target"], model, "unique")
    expression = unique["test_metadata"]["kwargs"]["column_name"]
    for column in KEYS[model]:
        assert column in expression, column
    assert unique["name"] == f"{model}_key_is_unique"
    # Attached to the model, not to one column.
    assert unique["column_name"] is None
    assert statuses(built["target"])[unique["unique_id"]] == "pass"

    not_null = generic_tests(built["target"], model, "not_null")
    assert sorted(t["column_name"] for t in not_null) == sorted(KEYS[model])
    for test in not_null:
        assert statuses(built["target"])[test["unique_id"]] == "pass"


@pytest.mark.parametrize("model", ["bridge_track_artist", "bridge_album_artist"])
def test_the_bridge_key_expression_gives_one_value_for_each_key_and_no_more(crafted, model):
    (unique,) = generic_tests(crafted["first_target"], model, "unique")
    expression = unique["test_metadata"]["kwargs"]["column_name"]
    first, second = KEYS[model]
    rows, values, keys = query(
        crafted["warehouse"],
        f"select count(*), count(distinct {expression}), count(distinct ({first}, {second})) "
        f"from marts.{model}",
    )[0]
    # The crafted rows hold two keys that are one text when their halves are run together
    # (track_joined + r_credit and track_joinedr + _credit), so an expression with nothing
    # between the two columns gives fewer values than there are keys.
    joined = query(
        crafted["warehouse"],
        f"select count(*), count(distinct {first} || {second}) from marts.{model} "
        f"where {second} in ('r_credit', '_credit')",
    )
    assert joined == [(2, 1)]
    assert rows == values == keys > 5


@pytest.mark.parametrize(
    ("model", "column", "to", "field"),
    [
        ("bridge_track_artist", "artist_id", "dim_artist", "artist_id"),
        ("bridge_album_artist", "artist_id", "dim_artist", "artist_id"),
        ("bridge_track_artist", "track_id", "dim_track", "track_id"),
        ("bridge_album_artist", "album_id", "dim_album", "album_id"),
        ("dim_track", "album_id", "dim_album", "album_id"),
    ],
)
def test_a_relationships_test_stands_in_for_each_foreign_key(
    built, crafted, model, column, to, field
):
    (test,) = [
        node
        for node in generic_tests(built["target"], model, "relationships")
        if node["column_name"] == column
    ]
    assert test["test_metadata"]["kwargs"]["to"] == f"ref('{to}')"
    assert test["test_metadata"]["kwargs"]["field"] == field
    assert sorted(test["depends_on"]["nodes"]) == sorted({model_id(model), model_id(to)})
    for target in (built["target"], crafted["first_target"]):
        assert statuses(target)[test["unique_id"]] == "pass"


def test_a_track_with_no_album_passes_the_relationship_test(crafted):
    # A relationships test skips nulls: a track with no album has nothing to look up.
    assert [row for row in crafted["dim_track"] if row[0] == "track_no_album"] == [
        (
            "track_no_album",
            "spotify:track:track_no_album",
            "ZZINV2600001",
            "Invented track_no_album",
            None,
            200_000,
        )
    ]
    (test,) = [
        node
        for node in generic_tests(crafted["first_target"], "dim_track", "relationships")
        if node["column_name"] == "album_id"
    ]
    assert statuses(crafted["first_target"])[test["unique_id"]] == "pass"
    # Every other track's album is in dim_album.
    albums = {row[0] for row in crafted["dim_album"]}
    on = {row[4] for row in crafted["dim_track"]} - {None}
    assert on and on <= albums


# AC4: a track, or an album, that doesn't have exactly one position-0 row fails the build.


@pytest.mark.parametrize("model", list(POSITION_0_TESTS))
def test_each_position_0_test_reads_its_dimension_and_its_bridge_and_passes(built, crafted, model):
    name = POSITION_0_TESTS[model]
    node = manifest(built["target"])["nodes"][f"test.backtrack.{name}"]
    assert "test_metadata" not in node  # a singular test: a .sql file, not a generic test
    # The track's test reads stg_tracks too since the union (ADR 0032): its source column
    # says which tracks only the export has, and those have no credits to count.
    also_reads = [model_id("stg_tracks")] if model == "dim_track" else []
    assert sorted(node["depends_on"]["nodes"]) == sorted(
        [model_id(model), model_id(BRIDGES[model]), *also_reads]
    )
    for target in (built["target"], crafted["first_target"]):
        assert statuses(target)[f"test.backtrack.{name}"] == "pass"


def test_a_track_with_no_artists_makes_dbt_build_exit_non_zero(crafted, tmp_path):
    # Its album has an artist, so only the track's test fails.
    result, target = damaged_copy(crafted, tmp_path, track("track_without_artists", artists=[]))

    assert result.returncode != 0
    assert failed_tests(target) == [POSITION_0_TESTS["dim_track"]]
    assert f"FAIL 1 {POSITION_0_TESTS['dim_track']}" in result.stdout
    # The track is in dim_track, with no row in the bridge: that is what the test found.
    assert query(
        tmp_path / "damaged.duckdb",
        "select count(*) from marts.dim_track where track_id = 'track_without_artists'",
    ) == [(1,)]
    assert query(
        tmp_path / "damaged.duckdb",
        "select count(*) from marts.bridge_track_artist where track_id = 'track_without_artists'",
    ) == [(0,)]


def test_an_album_with_no_artists_makes_dbt_build_exit_non_zero(crafted, tmp_path):
    # Its track has an artist, so only the album's test fails.
    lone = track("track_on_album_without_artists", album("album_without_artists", artists=MISSING))

    result, target = damaged_copy(crafted, tmp_path, lone)

    assert result.returncode != 0
    assert failed_tests(target) == [POSITION_0_TESTS["dim_album"]]
    assert f"FAIL 1 {POSITION_0_TESTS['dim_album']}" in result.stdout
    assert query(
        tmp_path / "damaged.duckdb",
        "select count(*) from marts.dim_album where album_id = 'album_without_artists'",
    ) == [(1,)]


@pytest.mark.parametrize(("model", "key"), [("dim_track", "track_id"), ("dim_album", "album_id")])
def test_each_position_0_test_returns_too_few_and_too_many_and_nothing_else(model, key):
    # The staging models can only break the rule one way: a list with no artists. The
    # test's own query is run here on rows that break it every way, with ref() swapped
    # for stand-in tables.
    bridge = BRIDGES[model]
    text = (TRANSFORM / "tests" / f"{POSITION_0_TESTS[model]}.sql").read_text()
    # The track's test has a third ref since the union, to stg_tracks (ADR 0032). Here no
    # track is the export's, so the stand-in is empty and the test is as strict as it was:
    # the tracks it leaves out are in the test after this one.
    assert text.count("{{") == (3 if model == "dim_track" else 2)
    sql = (
        text.replace(f"{{{{ ref('{model}') }}}}", "dimension_stand_in")
        .replace(f"{{{{ ref('{bridge}') }}}}", "bridge_stand_in")
        .replace("{{ ref('stg_tracks') }}", "staging_stand_in")
    )
    assert "{{" not in sql
    con = duckdb.connect()
    con.execute("create table staging_stand_in (track_id varchar, source varchar)")
    con.execute(f"create table dimension_stand_in ({key} varchar)")
    con.execute(
        f"create table bridge_stand_in ({key} varchar, artist_id varchar, artist_position integer)"
    )
    con.execute(
        """
        insert into dimension_stand_in values
            ('ok_one_artist'), ('ok_three_artists'), ('no_credits'),
            ('only_later_positions'), ('two_at_position_0')
        """
    )
    con.execute(
        """
        insert into bridge_stand_in values
            ('ok_one_artist', 'artist_a', 0),
            ('ok_three_artists', 'artist_b', 1),
            ('ok_three_artists', 'artist_a', 0),
            ('ok_three_artists', 'artist_c', 2),
            ('only_later_positions', 'artist_a', 1),
            ('only_later_positions', 'artist_b', 2),
            ('two_at_position_0', 'artist_a', 0),
            ('two_at_position_0', 'artist_b', 0),
            ('two_at_position_0', 'artist_c', 1)
        """
    )

    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    returned = sorted(dict(zip(names, row, strict=True))[key] for row in cursor.fetchall())
    con.close()

    assert returned == ["no_credits", "only_later_positions", "two_at_position_0"]


def test_the_tracks_position_0_test_leaves_out_only_an_export_track_with_no_credits_at_all():
    # A track known only by the export's name has no artist IDs, so no row in the bridge
    # (ADR 0032). It is left out of the check while that is so, and no longer: an export
    # track with any credit, and an API track with none, are held to the rule. So is a
    # track a lookup's answer describes (ADR 0033): its answer should carry its artists,
    # and one with none stops the build as the API's does.
    text = (TRANSFORM / "tests" / f"{POSITION_0_TESTS['dim_track']}.sql").read_text()
    sql = (
        text.replace("{{ ref('dim_track') }}", "dimension_stand_in")
        .replace("{{ ref('bridge_track_artist') }}", "bridge_stand_in")
        .replace("{{ ref('stg_tracks') }}", "staging_stand_in")
    )
    assert "{{" not in sql
    con = duckdb.connect()
    con.execute("create table staging_stand_in (track_id varchar, source varchar)")
    con.execute("create table dimension_stand_in (track_id varchar)")
    con.execute(
        "create table bridge_stand_in (track_id varchar, artist_id varchar, "
        "artist_position integer)"
    )
    con.execute(
        """
        insert into staging_stand_in values
            ('export_no_credits', 'export'),
            ('export_one_artist', 'export'),
            ('export_only_later_positions', 'export'),
            ('export_two_at_position_0', 'export'),
            ('api_no_credits', 'api'),
            ('api_one_artist', 'api'),
            ('lookup_no_credits', 'lookup'),
            ('lookup_one_artist', 'lookup'),
            ('lookup_only_later_positions', 'lookup')
        """
    )
    con.execute("insert into dimension_stand_in select track_id from staging_stand_in")
    con.execute(
        """
        insert into bridge_stand_in values
            ('export_one_artist', 'artist_a', 0),
            ('export_only_later_positions', 'artist_a', 1),
            ('export_two_at_position_0', 'artist_a', 0),
            ('export_two_at_position_0', 'artist_b', 0),
            ('api_one_artist', 'artist_a', 0),
            ('lookup_one_artist', 'artist_a', 0),
            ('lookup_only_later_positions', 'artist_a', 1)
        """
    )

    returned = sorted(row[0] for row in con.execute(sql).fetchall())
    con.close()

    assert returned == [
        "api_no_credits",
        "export_only_later_positions",
        "export_two_at_position_0",
        "lookup_no_credits",
        "lookup_only_later_positions",
    ]


# AC5: building twice gives the same rows, and `make all` twice in a row passes.


def test_building_twice_gives_the_same_rows(crafted):
    # The second build ran over the first one's tables, under another session time zone.
    for model in COLUMNS:
        assert crafted[model]
        assert crafted["rows_second"][model] == crafted[model], model


def test_make_all_twice_passes_and_the_marts_follow_the_second_load(tmp_path):
    project_copy(tmp_path)
    for target in ("fake", "all"):
        result = run_make(tmp_path, target)
        assert result.returncode == 0, result.stdout + result.stderr
    warehouse = tmp_path / "data" / "fake" / "listening.duckdb"
    first = marts(warehouse)
    assert all(first.values())

    # The same again: the load replaces the raw tables while the marts exist, and the same
    # raw rows give the same tables.
    result = run_make(tmp_path, "all")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not_passed(tmp_path / "transform" / "target") == {}
    assert marts(warehouse) == first

    # One more response lands in the fake raw zone: a new track by a new artist, on a new
    # album with an artist of its own. A table is rebuilt whole, so the next build has them.
    fetched_at = fake_api.FIRST_FETCH + timedelta(days=30)
    new_play = {
        "played_at": fetched_at - timedelta(minutes=5),
        "track": track(
            "track_second_load",
            album("album_second_load", artists=[artist("on_second_album")]),
            artists=[artist("on_second_track")],
        ),
        "context": None,
    }
    fake_api.write_responses(
        tmp_path / "data" / "fake" / "raw",
        [(fetched_at, fake_api.build_response([new_play], fetched_at))],
    )
    result = run_make(tmp_path, "all")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not_passed(tmp_path / "transform" / "target") == {}
    for model in COLUMNS:
        assert statuses(tmp_path / "transform" / "target")[model_id(model)] == "success"
    second = marts(warehouse)
    added = {model: sorted(set(second[model]) - set(first[model])) for model in COLUMNS}
    assert added == {
        "dim_track": [
            (
                "track_second_load",
                "spotify:track:track_second_load",
                "ZZINV2600001",
                "Invented track_second_load",
                "album_second_load",
                200_000,
            )
        ],
        "dim_album": [
            (
                "album_second_load",
                "Invented album_second_load",
                "album",
                2020,
                10,
                "https://images.example/album_second_load-640.jpg",
            )
        ],
        "dim_artist": [
            ("artist_on_second_album", "Invented artist on_second_album"),
            ("artist_on_second_track", "Invented artist on_second_track"),
        ],
        "bridge_track_artist": [("track_second_load", "artist_on_second_track", 0)],
        "bridge_album_artist": [("album_second_load", "artist_on_second_album", 0)],
    }
    # Nothing the first load built is gone.
    for model in COLUMNS:
        assert set(first[model]) <= set(second[model]), model
    assert duckdb_files_under(tmp_path) == {warehouse}


# AC6: every model and column is described, and each model's description states its grain.


def test_every_mart_and_column_has_a_description(built):
    nodes = manifest(built["target"])["nodes"]
    for model, columns in COLUMNS.items():
        node = nodes[model_id(model)]
        assert node["description"].strip(), model
        # Every column the table has is documented, in the table's own order, and no other.
        assert list(node["columns"]) == columns, model
        for name, column in node["columns"].items():
            assert column["description"].strip(), f"{model}.{name}"


def description_of(built, model):
    return " ".join(manifest(built["target"])["nodes"][model_id(model)]["description"].split())


@pytest.mark.parametrize("model", list(COLUMNS))
def test_each_marts_description_states_its_grain_and_names_its_key(built, model):
    description = description_of(built, model)
    assert description.startswith(GRAINS[model]), description
    for column in KEYS[model]:
        assert f"`{column}`" in description, column


def test_dim_artists_description_says_which_name_is_kept_and_how_a_tie_is_broken(built):
    description = description_of(built, "dim_artist")
    for said in (
        "`stg_track_artists`",
        "`stg_album_artists`",
        "the credit fetched last",
        "a track's credit before an album's",
        "the highest track or album ID",
    ):
        assert said in description, said


def test_every_mart_reads_staging_with_ref_and_never_a_raw_table(built):
    nodes = manifest(built["target"])["nodes"]
    for model in COLUMNS:
        parents = nodes[model_id(model)]["depends_on"]["nodes"]
        expected = (
            ["stg_album_artists", "stg_track_artists"] if model == "dim_artist" else [READS[model]]
        )
        assert sorted(parents) == [model_id(parent) for parent in expected], model
