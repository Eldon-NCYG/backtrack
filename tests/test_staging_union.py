"""The union in `stg_plays`: the API's plays and the export's records, one row per music play
(ADR 0032), and what the marts make of the export's three columns. And what the catalogue
makes of the track lookups' answers for the tracks only the export has (ADR 0033).

One warehouse is built here, once, in a temp folder, with no real play in it: a copy of the
fake warehouse whose raw.plays_api, raw.plays_export and raw.tracks are emptied and filled
with a few invented rows. Each edge has a track of its own, so no edge can lean on another:
a match is only ever looked for within one user and one track. Every ID, name and file
below is invented, and so is the day they are played on, in March 2031.

Timestamps are read as microseconds since 1970, so nothing a test compares depends on the
time zone of the machine running it.
"""

import json
import re
import shutil
from datetime import UTC, datetime, timedelta

import duckdb
import pytest
from dbt_runs import TRANSFORM, manifest, not_passed, run_dbt

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
DAY = "2031-03-10"
# A second day, so the skipped plays below are a session of their own.
NEXT_DAY = "2031-03-11"
# The one saved response every crafted API play is in, fetched after every play here.
RESPONSE = "crafted/dt=2031-03-20/000000.json"
FETCHED_AT = "2031-03-20T00:00:00Z"
# The export's files. EARLIER sorts before LATER by name.
EARLIER = "crafted/delivered=2031-03-19/Streaming_History_Audio_2031_0.json"
LATER = "crafted/delivered=2031-03-19/Streaming_History_Audio_2031_1.json"
DELIVERED = "2031-03-19"

PLAYLIST = {"type": "playlist", "uri": "spotify:playlist:playlist_invented"}
ALBUM = {"type": "album", "uri": "spotify:album:album_invented"}
ARTIST = {"type": "artist", "uri": "spotify:artist:artist_invented"}


def micros(moment):
    """An ISO time ending in Z, as microseconds since 1970: what DuckDB's epoch_us gives."""
    return (datetime.fromisoformat(moment.replace("Z", "+00:00")) - EPOCH) // timedelta(
        microseconds=1
    )


def at(clock, day=DAY):
    """A time on the crafted day, from a clock reading such as 10:00:00.400."""
    return f"{day}T{clock}Z"


# The API's plays: (user_id, played_at, track_id, context).
API_PLAYS = [
    # AC1: a play both sources have, a play only the API has.
    (1, at("10:00:00.400"), "t_both", PLAYLIST),
    (1, at("10:10:00.250"), "t_api_only", ALBUM),
    # AC2: one track played twice, minutes apart, in both sources.
    (1, at("11:00:00.300"), "t_twice", ALBUM),
    (1, at("11:04:00.700"), "t_twice", ARTIST),
    # AC2: the record of this track is five minutes after the play.
    (1, at("11:10:00.000"), "t_apart", ALBUM),
    # AC2, the tolerance: exactly a second matches, a millisecond more does not.
    (1, at("12:00:01.000"), "t_one_second", ALBUM),
    (1, at("12:10:01.001"), "t_just_outside", ALBUM),
    (1, at("12:20:01.500"), "t_one_and_a_half", ALBUM),
    # The play is a second before the record: the tolerance runs both ways.
    (1, at("12:30:00.000"), "t_play_first", ALBUM),
    # AC2: one record between two plays, 0.5 s after one and 0.4 s before the other.
    (1, at("13:00:00.500"), "t_between_plays", ALBUM),
    (1, at("13:00:01.400"), "t_between_plays", ARTIST),
    # A tie: the record is half a second from each play.
    (1, at("13:10:00.500"), "t_tied_plays", ALBUM),
    (1, at("13:10:01.500"), "t_tied_plays", ARTIST),
    # AC2: one play between two records, 0.6 s after one and 0.4 s before the other.
    (1, at("13:20:00.600"), "t_between_records", ALBUM),
    # A tie: the play is half a second from each record.
    (1, at("13:30:00.500"), "t_tied_records", ALBUM),
    # AC2: the same second on two different tracks.
    (1, at("14:00:00.200"), "t_same_time_api", ALBUM),
    # The same track and the same second, for two users.
    (2, at("14:10:00.300"), "t_two_users", ALBUM),
    # AC4: a play whose record is in the export twice, with two listen times.
    (1, at("15:40:00.300"), "t_repeat_and_play", PLAYLIST),
    # A play both sources have that was started from nowhere (no context), between two
    # plays of the same track that only the API has and that do have one.
    (1, at("17:00:00.300"), "t_no_context", PLAYLIST),
    (1, at("17:05:00.400"), "t_no_context", None),
    (1, at("17:08:00.200"), "t_no_context", ARTIST),
    # A play on the very second of its record: no distance at all.
    (1, at("17:30:00.000"), "t_same_instant", ALBUM),
    # A chain: two plays and two records of one track inside two seconds, each play 0.9 s
    # after one record and 0.1 s before the next.
    (1, at("17:40:00.900"), "t_chain", ALBUM),
    (1, at("17:40:01.900"), "t_chain", ARTIST),
]

# The export's records: (user_id, file, ts, track_id, ms_played, skipped). The position in
# the file is the record's place in this list among the records of its file. A track_id of
# None is a record with no track URI.
RECORDS = [
    (1, EARLIER, at("10:00:00"), "t_both", 200_000, False),
    # AC6: a track only the export has, under two names. This is its newest record, in
    # the earlier file and near the top of it. The older one is the last of this list.
    (1, EARLIER, at("16:30:00"), "t_renamed", 207_000, False),
    (1, EARLIER, at("10:05:00"), "t_export_only", 185_000, False),
    (1, EARLIER, at("11:00:00"), "t_twice", 190_000, False),
    (1, EARLIER, at("11:04:00"), "t_twice", 191_000, False),
    (1, EARLIER, at("11:15:00"), "t_apart", 192_000, False),
    (1, EARLIER, at("12:00:00"), "t_one_second", 193_000, False),
    (1, EARLIER, at("12:10:00"), "t_just_outside", 194_000, False),
    (1, EARLIER, at("12:20:00"), "t_one_and_a_half", 195_000, False),
    (1, EARLIER, at("12:30:01"), "t_play_first", 196_000, False),
    (1, EARLIER, at("13:00:01"), "t_between_plays", 197_000, False),
    (1, EARLIER, at("13:10:01"), "t_tied_plays", 198_000, False),
    (1, EARLIER, at("13:20:00"), "t_between_records", 100_000, False),
    (1, EARLIER, at("13:20:01"), "t_between_records", 150_000, False),
    (1, EARLIER, at("13:30:00"), "t_tied_records", 101_000, False),
    (1, EARLIER, at("13:30:01"), "t_tied_records", 151_000, False),
    (1, EARLIER, at("14:00:00"), "t_same_time_export", 199_000, False),
    (1, EARLIER, at("14:10:00"), "t_two_users", 201_000, False),
    # AC3: a podcast episode and an audiobook chapter have no track URI.
    (1, EARLIER, at("14:20:00"), None, 900_000, False),
    (1, EARLIER, at("14:30:00"), None, 800_000, False),
    # A record whose time can't be read can't be told apart from another play.
    (1, EARLIER, None, "t_no_time", 202_000, False),
    # AC4: a record written twice, every field the same.
    (1, EARLIER, at("15:00:00"), "t_written_twice", 203_000, False),
    (1, EARLIER, at("15:00:00"), "t_written_twice", 203_000, False),
    # AC4: the same time and track with two listen times. The longer one is the later
    # record, in the later file, so only its ms_played can be what keeps it.
    (1, EARLIER, at("15:10:00"), "t_two_listen_times", 40_000, True),
    (1, LATER, at("15:10:00"), "t_two_listen_times", 180_000, False),
    # AC4, a tie on ms_played inside one file: the earlier position is kept.
    (1, EARLIER, at("15:20:00"), "t_tied_in_a_file", 90_000, False),
    (1, EARLIER, at("15:20:00"), "t_tied_in_a_file", 90_000, True),
    # AC4, a tie on ms_played across two files: the earlier file name is kept, though the
    # record there sits at a later position than its twin does in the other file.
    (1, LATER, at("15:30:00"), "t_tied_across_files", 91_000, True),
    (1, EARLIER, at("15:30:00"), "t_tied_across_files", 91_000, False),
    (1, EARLIER, at("15:40:00"), "t_repeat_and_play", 30_000, True),
    (1, EARLIER, at("15:40:00"), "t_repeat_and_play", 204_000, False),
    # AC5: what counts. 30 seconds exactly is a stream, a millisecond less is not.
    (1, EARLIER, at("16:00:00"), "t_thirty_seconds", 30_000, False),
    (1, EARLIER, at("16:01:00"), "t_under_thirty", 29_999, False),
    (1, EARLIER, at("16:02:00"), "t_skipped_at_45", 45_000, True),
    # An old record can say nothing about a skip: null is not "skipped".
    (1, EARLIER, at("16:04:00"), "t_skip_unknown", 60_000, None),
    # A track counted once and played twice in the month.
    (1, EARLIER, at("16:10:00"), "t_counted_once", 205_000, False),
    (1, EARLIER, at("16:11:00"), "t_counted_once", 8_000, True),
    # AC5's edge: a session whose plays were all skipped, on a day of its own.
    (1, LATER, at("03:00:00", NEXT_DAY), "t_skipped_one", 5_000, True),
    (1, LATER, at("03:00:20", NEXT_DAY), "t_skipped_two", 6_000, True),
    # Three records of one track at one `ts`, each with a name of its own: the later file
    # and then the later position name the track.
    (1, EARLIER, at("16:40:00"), "t_same_ts_names", 210_000, False),
    (1, LATER, at("16:40:00"), "t_same_ts_names", 211_000, False),
    (1, LATER, at("16:40:00"), "t_same_ts_names", 212_000, False),
    # The record of the play with no context, of the play on its very second, and the
    # chain's two records.
    (1, EARLIER, at("17:05:00"), "t_no_context", 208_000, False),
    (1, EARLIER, at("17:30:00"), "t_same_instant", 209_000, False),
    (1, EARLIER, at("17:40:00"), "t_chain", 213_000, False),
    (1, EARLIER, at("17:40:01"), "t_chain", 214_000, False),
    # A record that says nothing about how long it played.
    (1, EARLIER, at("17:10:00"), "t_no_listen_time", None, False),
    # The same, with a second record at its `ts` that does say. The silent one is in the
    # earlier file, so only "a value beats none" can be what keeps the other.
    (1, EARLIER, at("17:15:00"), "t_null_and_value", None, False),
    (1, LATER, at("17:15:00"), "t_null_and_value", 35_000, False),
    # Two users' records of one track at one `ts`: two plays, not a repeat. User 1's
    # played longer, so a rule that forgot the user would keep that one alone.
    (1, EARLIER, at("17:20:00"), "t_two_users_export", 215_000, False),
    (2, LATER, at("17:20:00"), "t_two_users_export", 115_000, False),
    # Tracks only the export has that the lookups asked about (LOOKUPS, below): one
    # Spotify had, played once in full and once skipped, one it answered under another ID,
    # and one it didn't have.
    (1, EARLIER, at("18:00:00"), "t_looked_up", 216_000, False),
    (1, EARLIER, at("18:03:00"), "t_looked_up", 9_000, True),
    (1, EARLIER, at("18:05:00"), "t_relinked", 217_000, False),
    (1, EARLIER, at("18:10:00"), "t_not_found", 218_000, False),
    # AC6: the older record of the renamed track (its newer one is second in this list).
    # It is the last record of the later file, so it has the later file and the later
    # position, and only the other's `ts` can be what names the track.
    (1, LATER, at("16:20:00"), "t_renamed", 206_000, False),
]
# The name the export gives a track, where it isn't the plain one: by the record's `ts`,
# track and ms_played, which together tell every record here apart.
EXPORT_NAMES = {
    (at("16:20:00"), "t_renamed", 206_000): "Invented old name",
    (at("16:30:00"), "t_renamed", 207_000): "Invented new name",
    (at("16:40:00"), "t_same_ts_names", 210_000): "Invented name in the earlier file",
    (at("16:40:00"), "t_same_ts_names", 211_000): "Invented name earlier in the later file",
    (at("16:40:00"), "t_same_ts_names", 212_000): "Invented name later in the later file",
    # A record with a track URI and no track name: the export has no name to give.
    (at("16:01:00"), "t_under_thirty", 29_999): None,
}
PODCAST_AT = at("14:20:00")
AUDIOBOOK_AT = at("14:30:00")


def api_item(played_at, track_id, context):
    """A play as the API sends it, with the fields the models read."""
    artists = [
        {
            "id": "artist_invented",
            "name": "Invented artist",
            "uri": "spotify:artist:artist_invented",
        }
    ]
    return {
        "track": {
            "id": track_id,
            "name": f"Invented API name of {track_id}",
            "uri": f"spotify:track:{track_id}",
            "duration_ms": 210_000,
            "external_ids": {"isrc": "ZZINV3100001"},
            "artists": artists,
            "album": {
                "album_type": "album",
                "artists": artists,
                "id": "album_invented",
                "images": [],
                "name": "Invented album",
                "release_date": "2020-05-17",
                "release_date_precision": "day",
                "total_tracks": 10,
                "uri": "spotify:album:album_invented",
            },
        },
        "played_at": played_at,
        "context": context,
    }


def lookup_answer(track_id, album_id="album_looked_up"):
    """A found answer of the track lookups: a track as the API sends one, with an ID to give it."""
    return {
        "id": track_id,
        "name": f"Invented lookup name of {track_id}",
        "uri": f"spotify:track:{track_id}",
        "duration_ms": 222_000,
        "external_ids": {"isrc": "ZZINV3100002"},
        "artists": [
            {
                "id": "artist_looked_up",
                "name": "Invented looked-up artist",
                "uri": "spotify:artist:artist_looked_up",
            }
        ],
        "album": {
            "album_type": "single",
            "artists": [
                {
                    "id": "artist_on_looked_up_album",
                    "name": "Invented looked-up album artist",
                    "uri": "spotify:artist:artist_on_looked_up_album",
                }
            ],
            "id": album_id,
            "images": [],
            "name": f"Invented {album_id}",
            "release_date": "2011",
            "release_date_precision": "year",
            "total_tracks": 2,
            "uri": f"spotify:album:{album_id}",
        },
    }


def blank_answer(track_id, name):
    """A found answer with a blank name and no length: Spotify still answers for a track
    it has pulled, with some of its fields empty."""
    return {**lookup_answer(track_id), "name": name, "duration_ms": 0}


# The lookups' answers: (the track ID asked for, whether Spotify had it, the answer).
# t_export_only, and every other track only the export has that is not listed here, has
# not been looked up.
LOOKUPS = [
    # Three found answers with no name in them. The export names the first two tracks,
    # and has no name for the third.
    ("t_thirty_seconds", True, blank_answer("t_thirty_seconds", "")),
    ("t_skip_unknown", True, blank_answer("t_skip_unknown", None)),
    ("t_under_thirty", True, blank_answer("t_under_thirty", "")),
    ("t_looked_up", True, lookup_answer("t_looked_up")),
    # Relinked: the answer carries another ID than the one asked for.
    ("t_relinked", True, lookup_answer("t_relinked_answered_as")),
    ("t_not_found", False, {"error": {"status": 404, "message": "Resource not found"}}),
    # A track the API returned too. The lookups never ask about one, but an answer saved
    # before a later sync brought the track would look like this. The API wins.
    ("t_both", True, lookup_answer("t_both", album_id="album_a_lookup_gave_t_both")),
]


def export_record(ts, track_id, ms_played, skipped):
    """A record as the cleaned export holds it: every field a real one has but the dropped one."""
    record = {
        "ts": ts,
        "platform": "Invented Phone OS 1.0",
        "ms_played": ms_played,
        "conn_country": "NZ",
        "master_metadata_track_name": None,
        "master_metadata_album_artist_name": None,
        "master_metadata_album_album_name": None,
        "spotify_track_uri": None,
        "episode_name": None,
        "episode_show_name": None,
        "spotify_episode_uri": None,
        "audiobook_title": None,
        "audiobook_uri": None,
        "audiobook_chapter_uri": None,
        "audiobook_chapter_title": None,
        "reason_start": "trackdone",
        "reason_end": "fwdbtn" if skipped else "trackdone",
        "shuffle": False,
        "skipped": skipped,
        "offline": False,
        "offline_timestamp": None,
        "incognito_mode": False,
    }
    if track_id is not None:
        record.update(
            master_metadata_track_name=EXPORT_NAMES.get(
                (ts, track_id, ms_played), f"Invented export name of {track_id}"
            ),
            master_metadata_album_artist_name="Invented export artist",
            master_metadata_album_album_name="Invented export album",
            spotify_track_uri=f"spotify:track:{track_id}",
        )
    elif ts == PODCAST_AT:
        record.update(
            episode_name="Invented episode",
            episode_show_name="Invented show",
            spotify_episode_uri="spotify:episode:episode_invented",
        )
    else:
        record.update(
            audiobook_title="Invented audiobook",
            audiobook_uri="spotify:show:audiobook_invented",
            audiobook_chapter_uri="spotify:episode:chapter_invented",
            audiobook_chapter_title="Invented chapter",
        )
    return record


def fill_raw(con):
    """Empty the raw tables of plays and of answers, and fill them the way the loaders do."""
    con.execute("delete from raw.plays_api")
    con.execute("delete from raw.plays_export")
    con.execute("delete from raw.tracks")
    for track_id, found, answer in LOOKUPS:
        folder = "found" if found else "not_found"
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
            [
                track_id,
                found,
                json.dumps(answer),
                f"crafted/spotify_api/tracks/{folder}/{track_id}.json",
            ],
        )
    for position, (user_id, played_at, track_id, context) in enumerate(API_PLAYS):
        text = json.dumps(api_item(played_at, track_id, context))
        con.execute(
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
            [user_id, FETCHED_AT, position, text, text, text, RESPONSE],
        )
    positions = {EARLIER: 0, LATER: 0}
    for user_id, source_file, ts, track_id, ms_played, skipped in RECORDS:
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
            [user_id, DELIVERED, positions[source_file], text, text, text, source_file],
        )
        positions[source_file] += 1


def read(warehouse, sql):
    """A query's rows as dicts, read under UTC."""
    con = duckdb.connect(str(warehouse), read_only=True)
    con.execute("set TimeZone = 'UTC'")
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    rows = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
    con.close()
    return rows


STAGED = """
    select
        user_id,
        epoch_us(played_at) as played_at,
        track_id,
        album_id,
        context_type,
        context_uri,
        playlist_id,
        source,
        ms_played,
        skipped,
        is_stream,
        epoch_us(fetched_at) as fetched_at,
        source_file
    from staging.stg_plays
    order by
        user_id,
        played_at,
        track_id
"""
FACT = """
    select
        user_id,
        epoch_us(played_at) as played_at,
        track_id,
        album_id,
        session_id,
        source,
        ms_played,
        skipped,
        is_stream,
        is_counted
    from marts.fct_plays
    order by
        user_id,
        played_at,
        track_id
"""


def read_or_nothing(warehouse, sql):
    """A query's rows, or None when the build left nothing to read.

    A broken build must fail each test for its own reason, not stop the fixture:
    test_the_crafted_union_builds_and_passes_every_dbt_test says whether it passed.
    """
    try:
        return read(warehouse, sql)
    except duckdb.Error:
        return None


@pytest.fixture(scope="module")
def union(built, tmp_path_factory):
    """The crafted warehouse and one `dbt build` on it, which every test below reads."""
    work = tmp_path_factory.mktemp("crafted-union")
    warehouse = work / "crafted.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    fill_raw(con)
    # The copy came with the fake week's marts. Without them, a build that fails to make a
    # table leaves none, not the fake week's.
    for table in ("fct_plays", "fct_sessions", "mart_monthly_top", "dim_track", "dim_date"):
        con.execute(f"drop table if exists marts.{table}")
    con.close()
    result, target = run_dbt(work, warehouse, "union", time_zone="UTC")
    return {
        "warehouse": warehouse,
        "result": result,
        "target": target,
        "staged": read_or_nothing(warehouse, STAGED),
        "fact": read_or_nothing(warehouse, FACT),
    }


def plays_of(rows, track_id, user_id=None):
    """The rows of one track, oldest first."""
    return [
        row
        for row in rows
        if row["track_id"] == track_id and user_id in (None, row["user_id"])
    ]


def only(rows, track_id):
    """The one row of a track. Fails if the play is missing or there twice."""
    (row,) = plays_of(rows, track_id)
    return row


def test_the_crafted_union_builds_and_passes_every_dbt_test(union):
    assert union["result"].returncode == 0, union["result"].stdout
    assert not_passed(union["target"]) == {}


# AC1: each music play once. A play both sources have is the export's row with the API's
# context, a play only the export has has no context, and a play only the API has is as
# it was, with the three new columns null.


def test_a_play_both_sources_have_is_one_row_with_the_exports_time_and_the_apis_context(union):
    row = only(union["staged"], "t_both")

    assert row["source"] == "export"
    # The export's time, to the second, not the API's 10:00:00.400.
    assert row["played_at"] == micros(at("10:00:00"))
    assert (row["ms_played"], row["skipped"], row["is_stream"]) == (200_000, False, True)
    assert row["context_type"] == "playlist"
    assert row["context_uri"] == PLAYLIST["uri"]
    assert row["playlist_id"] == "playlist_invented"
    assert row["album_id"] == "album_invented"


def test_a_play_both_sources_have_says_when_the_sync_fetched_it_and_which_export_file_held_it(
    union,
):
    row = only(union["staged"], "t_both")

    assert row["fetched_at"] == micros(FETCHED_AT)
    assert row["source_file"] == EARLIER


def test_a_play_only_the_export_has_has_no_context_no_album_and_no_fetch_time(union):
    row = only(union["staged"], "t_export_only")

    assert row["source"] == "export"
    assert row["played_at"] == micros(at("10:05:00"))
    assert (row["ms_played"], row["skipped"], row["is_stream"]) == (185_000, False, True)
    for column in ("context_type", "context_uri", "playlist_id", "album_id", "fetched_at"):
        assert row[column] is None, column
    assert row["source_file"] == EARLIER


def test_a_play_only_the_api_has_is_as_it_was_with_the_three_new_columns_null(union):
    row = only(union["staged"], "t_api_only")

    assert row["source"] == "api"
    # The API's own time, to the millisecond.
    assert row["played_at"] == micros(at("10:10:00.250"))
    assert (row["context_type"], row["context_uri"]) == ("album", ALBUM["uri"])
    assert row["album_id"] == "album_invented"
    assert row["playlist_id"] is None
    assert (row["fetched_at"], row["source_file"]) == (micros(FETCHED_AT), RESPONSE)
    assert (row["ms_played"], row["skipped"], row["is_stream"]) == (None, None, None)


def test_no_play_is_in_stg_plays_twice(union):
    keys = [(row["user_id"], row["played_at"], row["track_id"]) for row in union["staged"]]

    assert keys
    assert len(keys) == len(set(keys))


# AC2: the same user and track, and times within a second of each other.


def test_two_plays_of_one_track_minutes_apart_are_two_rows(union):
    rows = plays_of(union["staged"], "t_twice")

    assert [row["played_at"] for row in rows] == [micros(at("11:00:00")), micros(at("11:04:00"))]
    assert [row["source"] for row in rows] == ["export", "export"]
    # Each record took the context of its own play, not of the other one.
    assert [row["context_type"] for row in rows] == ["album", "artist"]
    assert [row["ms_played"] for row in rows] == [190_000, 191_000]


def test_a_play_and_a_record_of_one_track_minutes_apart_are_not_matched(union):
    rows = plays_of(union["staged"], "t_apart")

    assert [(row["source"], row["played_at"]) for row in rows] == [
        ("api", micros(at("11:10:00.000"))),
        ("export", micros(at("11:15:00"))),
    ]
    # The record took nothing from the play it didn't match.
    for column in ("context_type", "context_uri", "playlist_id", "album_id", "fetched_at"):
        assert rows[1][column] is None, column


def test_a_play_exactly_one_second_after_the_record_is_matched(union):
    row = only(union["staged"], "t_one_second")

    assert (row["source"], row["played_at"]) == ("export", micros(at("12:00:00")))
    assert row["context_type"] == "album"


def test_a_play_one_second_and_a_millisecond_after_the_record_is_not_matched_and_both_are_kept(
    union,
):
    rows = plays_of(union["staged"], "t_just_outside")

    assert [(row["source"], row["played_at"]) for row in rows] == [
        ("export", micros(at("12:10:00"))),
        ("api", micros(at("12:10:01.001"))),
    ]
    assert [row["context_type"] for row in rows] == [None, "album"]
    assert [row["ms_played"] for row in rows] == [194_000, None]
    # The record took nothing from the play just outside its second: no album and no
    # fetch time, which only a play the API has carries.
    for column in ("context_uri", "playlist_id", "album_id", "fetched_at"):
        assert rows[0][column] is None, column
    assert (rows[1]["album_id"], rows[1]["fetched_at"]) == ("album_invented", micros(FETCHED_AT))


def test_a_play_one_and_a_half_seconds_after_the_record_is_not_matched(union):
    rows = plays_of(union["staged"], "t_one_and_a_half")

    assert [row["source"] for row in rows] == ["export", "api"]
    assert (rows[0]["album_id"], rows[0]["fetched_at"]) == (None, None)


def test_a_play_on_the_very_second_of_its_record_is_one_row(union):
    row = only(union["staged"], "t_same_instant")

    assert (row["source"], row["played_at"]) == ("export", micros(at("17:30:00")))
    assert (row["ms_played"], row["context_type"]) == (209_000, "album")
    assert (row["album_id"], row["fetched_at"]) == ("album_invented", micros(FETCHED_AT))


def test_a_matched_play_with_no_context_has_none_though_its_tracks_other_plays_have_one(union):
    rows = plays_of(union["staged"], "t_no_context")

    assert [(row["source"], row["played_at"]) for row in rows] == [
        ("api", micros(at("17:00:00.300"))),
        ("export", micros(at("17:05:00"))),
        ("api", micros(at("17:08:00.200"))),
    ]
    # The play in the middle was started from nowhere. Its row has no context: not the
    # older play's playlist and not the newer play's artist.
    assert [row["context_type"] for row in rows] == ["playlist", None, "artist"]
    assert [row["context_uri"] for row in rows] == [PLAYLIST["uri"], None, ARTIST["uri"]]
    assert [row["playlist_id"] for row in rows] == ["playlist_invented", None, None]
    # It is still the API's play: it has the album and the fetch time of its own copy.
    assert (rows[1]["album_id"], rows[1]["fetched_at"]) == ("album_invented", micros(FETCHED_AT))
    assert rows[1]["ms_played"] == 208_000


def test_one_round_of_nearest_picks_leaves_a_chain_of_two_plays_and_two_records_as_three_rows(
    union,
):
    # Records at 17:40:00 and 17:40:01, plays 0.9 s after each. Each play is nearer the
    # record after it than its own, so the first play and the second record pick each
    # other, and the first record and the second play are left without a partner. The
    # picking is not run again on what is left over (ADR 0032, a known limit).
    rows = plays_of(union["staged"], "t_chain")

    assert [(row["source"], row["played_at"]) for row in rows] == [
        ("export", micros(at("17:40:00"))),
        ("export", micros(at("17:40:01"))),
        ("api", micros(at("17:40:01.900"))),
    ]
    # The matched row carries the first play's context, and the row left over the second's.
    assert [row["context_type"] for row in rows] == [None, "album", "artist"]
    assert [row["ms_played"] for row in rows] == [213_000, 214_000, None]
    assert [row["fetched_at"] for row in rows] == [None, micros(FETCHED_AT), micros(FETCHED_AT)]


def test_a_play_one_second_before_the_record_is_matched_too(union):
    row = only(union["staged"], "t_play_first")

    assert (row["source"], row["played_at"]) == ("export", micros(at("12:30:01")))
    assert row["context_type"] == "album"


def test_one_record_between_two_plays_matches_the_nearer_play_and_the_other_play_is_kept(union):
    rows = plays_of(union["staged"], "t_between_plays")

    # The record at 13:00:01 is 0.5 s after the first play and 0.4 s before the second.
    assert [(row["source"], row["played_at"]) for row in rows] == [
        ("api", micros(at("13:00:00.500"))),
        ("export", micros(at("13:00:01"))),
    ]
    # The second play's context, so it is the second play the record matched.
    assert [row["context_type"] for row in rows] == ["album", "artist"]


def test_a_record_as_near_to_two_plays_matches_the_later_one(union):
    rows = plays_of(union["staged"], "t_tied_plays")

    assert [(row["source"], row["played_at"]) for row in rows] == [
        ("api", micros(at("13:10:00.500"))),
        ("export", micros(at("13:10:01"))),
    ]
    assert [row["context_type"] for row in rows] == ["album", "artist"]


def test_one_play_between_two_records_matches_the_nearer_record_and_the_other_is_kept(union):
    rows = plays_of(union["staged"], "t_between_records")

    # The play at 13:20:00.600 is 0.6 s after the first record and 0.4 s before the second.
    assert [(row["source"], row["played_at"]) for row in rows] == [
        ("export", micros(at("13:20:00"))),
        ("export", micros(at("13:20:01"))),
    ]
    assert [row["context_type"] for row in rows] == [None, "album"]
    assert [row["ms_played"] for row in rows] == [100_000, 150_000]


def test_a_play_as_near_to_two_records_matches_the_earlier_one(union):
    rows = plays_of(union["staged"], "t_tied_records")

    assert [(row["source"], row["played_at"]) for row in rows] == [
        ("export", micros(at("13:30:00"))),
        ("export", micros(at("13:30:01"))),
    ]
    assert [row["context_type"] for row in rows] == ["album", None]


def test_the_same_time_on_two_different_tracks_does_not_match(union):
    played = only(union["staged"], "t_same_time_api")
    recorded = only(union["staged"], "t_same_time_export")

    assert (played["source"], played["played_at"]) == ("api", micros(at("14:00:00.200")))
    assert played["ms_played"] is None
    assert (recorded["source"], recorded["played_at"]) == ("export", micros(at("14:00:00")))
    assert recorded["context_type"] is None


def test_the_same_track_and_time_for_two_users_does_not_match(union):
    rows = plays_of(union["staged"], "t_two_users")

    assert [(row["user_id"], row["source"]) for row in rows] == [(1, "export"), (2, "api")]
    assert rows[0]["context_type"] is None
    assert rows[1]["ms_played"] is None


# AC3: a record with no track URI is not a music play.


def test_a_podcast_episode_and_an_audiobook_chapter_are_not_in_stg_plays(union):
    times = {row["played_at"] for row in union["staged"]}

    assert micros(PODCAST_AT) not in times
    assert micros(AUDIOBOOK_AT) not in times
    assert all(row["track_id"] for row in union["staged"])


def test_a_record_whose_time_cant_be_read_is_not_in_stg_plays(union):
    assert plays_of(union["staged"], "t_no_time") == []


def test_stg_plays_has_exactly_the_crafted_music_plays(union):
    by_source = {}
    for row in union["staged"]:
        by_source[row["source"]] = by_source.get(row["source"], 0) + 1

    # 24 plays from the API, of which 13 have a record: 11 are left. 56 records: 2 have no
    # track URI and 1 no time, and 8 repeat another record's time and track, so 45 are kept.
    assert by_source == {"api": 11, "export": 45}


# AC4: a record that repeats another's time and track is one row.


def test_a_record_written_twice_is_one_row(union):
    row = only(union["staged"], "t_written_twice")

    assert (row["played_at"], row["ms_played"]) == (micros(at("15:00:00")), 203_000)


def test_of_two_records_at_one_time_the_one_with_the_larger_ms_played_is_kept(union):
    row = only(union["staged"], "t_two_listen_times")

    # The longer one, though it is in the later file.
    assert (row["ms_played"], row["skipped"], row["source_file"]) == (180_000, False, LATER)


def test_a_tie_on_ms_played_in_one_file_keeps_the_earlier_position(union):
    row = only(union["staged"], "t_tied_in_a_file")

    assert (row["ms_played"], row["skipped"]) == (90_000, False)


def test_a_tie_on_ms_played_across_two_files_keeps_the_earlier_file_name(union):
    row = only(union["staged"], "t_tied_across_files")

    assert (row["ms_played"], row["skipped"], row["source_file"]) == (91_000, False, EARLIER)


def test_a_play_with_two_records_inside_the_tolerance_is_still_one_row(union):
    row = only(union["staged"], "t_repeat_and_play")

    assert (row["source"], row["ms_played"], row["skipped"]) == ("export", 204_000, False)
    assert row["context_type"] == "playlist"


def test_a_record_with_no_ms_played_is_an_export_play_with_no_stream_flag(union):
    row = only(union["staged"], "t_no_listen_time")

    assert (row["source"], row["played_at"]) == ("export", micros(at("17:10:00")))
    assert (row["ms_played"], row["is_stream"], row["skipped"]) == (None, None, False)


def test_of_two_records_at_one_time_the_one_that_has_an_ms_played_is_kept(union):
    row = only(union["staged"], "t_null_and_value")

    # The one with a value, though the one without is in the earlier file.
    assert (row["ms_played"], row["is_stream"], row["source_file"]) == (35_000, True, LATER)


def test_two_users_records_of_one_track_at_one_time_are_two_plays(union):
    rows = plays_of(union["staged"], "t_two_users_export")

    assert [(row["user_id"], row["played_at"], row["ms_played"]) for row in rows] == [
        (1, micros(at("17:20:00")), 215_000),
        (2, micros(at("17:20:00")), 115_000),
    ]
    assert [row["source_file"] for row in rows] == [EARLIER, LATER]


def test_a_tie_is_broken_the_same_way_however_the_rows_are_read(union, tmp_path):
    # The same rows, loaded in the opposite order: nothing may depend on the order a table
    # hands its rows back in. Only the view is read, so no second dbt build is needed.
    warehouse = tmp_path / "reversed.duckdb"
    shutil.copy(union["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    for table, order in (
        ("plays_export", "source_file desc, position desc"),
        ("plays_api", "position desc"),
    ):
        con.execute(f"create table raw.reversed as select * from raw.{table} order by {order}")
        con.execute(f"delete from raw.{table}")
        con.execute(f"insert into raw.{table} select * from raw.reversed")
        con.execute("drop table raw.reversed")
    con.close()

    assert read(warehouse, STAGED) == union["staged"]


# AC5: the three columns reach fct_plays, and counts leave out what isn't counted.


def test_stg_plays_and_fct_plays_carry_the_three_columns_with_these_types(union):
    types = read(
        union["warehouse"],
        "select table_name, column_name, data_type from information_schema.columns "
        "where table_name in ('stg_plays', 'fct_plays') "
        "and column_name in ('ms_played', 'skipped', 'is_stream', 'is_counted') "
        "order by table_name, column_name",
    )

    assert [tuple(row.values()) for row in types] == [
        ("fct_plays", "is_counted", "BOOLEAN"),
        ("fct_plays", "is_stream", "BOOLEAN"),
        ("fct_plays", "ms_played", "INTEGER"),
        ("fct_plays", "skipped", "BOOLEAN"),
        ("stg_plays", "is_stream", "BOOLEAN"),
        ("stg_plays", "ms_played", "INTEGER"),
        ("stg_plays", "skipped", "BOOLEAN"),
    ]


def test_fct_plays_has_every_row_of_stg_plays_with_the_same_three_columns(union):
    columns = ("user_id", "played_at", "track_id", "source", "ms_played", "skipped", "is_stream")
    staged = [tuple(row[column] for column in columns) for row in union["staged"]]
    fact = [tuple(row[column] for column in columns) for row in union["fact"]]

    assert fact == staged
    assert len(fact) == 56


@pytest.mark.parametrize(
    ("track_id", "is_stream", "is_counted"),
    [
        # 30 seconds exactly, not skipped.
        ("t_thirty_seconds", True, True),
        # A millisecond under 30 seconds.
        ("t_under_thirty", False, False),
        # 45 seconds, and skipped: a stream, and not counted.
        ("t_skipped_at_45", True, False),
        # 60 seconds, with no word on a skip: null is not "skipped".
        ("t_skip_unknown", True, True),
        # A play both sources have follows the export's fields.
        ("t_both", True, True),
        # No ms_played at all: not known to be a stream, so not counted. is_counted is
        # false, not null.
        ("t_no_listen_time", None, False),
    ],
)
def test_a_play_the_export_has_is_counted_at_30_seconds_or_more_and_not_skipped(
    union, track_id, is_stream, is_counted
):
    row = only(union["fact"], track_id)

    assert (row["is_stream"], row["is_counted"]) == (is_stream, is_counted)


def test_a_play_only_the_api_has_is_counted(union):
    row = only(union["fact"], "t_api_only")

    assert (row["source"], row["is_stream"], row["skipped"]) == ("api", None, None)
    assert row["is_counted"] is True


def test_is_counted_is_never_null(union):
    assert {row["is_counted"] for row in union["fact"]} == {True, False}


def test_every_export_record_of_a_music_play_stays_in_fct_plays_counted_or_not(union):
    not_counted = sorted(row["track_id"] for row in union["fact"] if not row["is_counted"])

    assert not_counted == [
        "t_counted_once",
        # The skipped play of the track that was looked up: the lookups change what is
        # known of a track, never whether a play of it counts.
        "t_looked_up",
        "t_no_listen_time",
        "t_skipped_at_45",
        "t_skipped_one",
        "t_skipped_two",
        "t_under_thirty",
    ]


def sessions(union):
    return read(
        union["warehouse"],
        "select session_id, user_id, tracks_played, skips from marts.fct_sessions",
    )


def test_a_session_whose_plays_were_all_skipped_still_has_a_row_with_no_tracks_played(union):
    skipped = [only(union["fact"], track_id) for track_id in ("t_skipped_one", "t_skipped_two")]
    (session_id,) = {row["session_id"] for row in skipped}
    (session,) = [row for row in sessions(union) if row["session_id"] == session_id]

    assert (session["tracks_played"], session["skips"]) == (0, 2)


def test_every_play_in_fct_plays_has_its_session_in_fct_sessions(union):
    known = {row["session_id"] for row in sessions(union)}

    assert all(row["session_id"] in known for row in union["fact"])
    assert known == {row["session_id"] for row in union["fact"]}


def test_tracks_played_counts_the_counted_plays_of_each_session_and_skips_the_skipped_ones(union):
    counted, skipped, says = {}, {}, {}
    for row in union["fact"]:
        session_id = row["session_id"]
        counted[session_id] = counted.get(session_id, 0) + row["is_counted"]
        skipped[session_id] = skipped.get(session_id, 0) + (row["skipped"] is True)
        says[session_id] = says.get(session_id, False) or row["skipped"] is not None
    found = sessions(union)

    assert {row["session_id"]: row["tracks_played"] for row in found} == counted
    # A session none of whose plays says whether it was skipped has null, not 0.
    assert {row["session_id"]: row["skips"] for row in found} == {
        session_id: skipped[session_id] if says[session_id] else None for session_id in skipped
    }
    assert sum(counted.values()) == 49
    assert sum(skipped.values()) == 5


def test_a_session_of_plays_only_the_api_has_has_null_skips(union):
    # User 2's play of this track is a session by itself, and only the API has it. (User
    # 2's other play, hours later, is the export's and is another session.)
    (play,) = plays_of(union["fact"], "t_two_users", user_id=2)
    (session,) = [row for row in sessions(union) if row["session_id"] == play["session_id"]]

    assert play["source"] == "api"
    assert (session["user_id"], session["tracks_played"], session["skips"]) == (2, 1, None)


def monthly(union):
    return read(
        union["warehouse"],
        "select user_id, year_month, track_id, plays from marts.mart_monthly_top",
    )


def test_mart_monthly_top_counts_counted_plays_only(union):
    plays = {(row["user_id"], row["track_id"]): row["plays"] for row in monthly(union)}

    # Played twice in the month, counted once.
    assert plays[(1, "t_counted_once")] == 1
    # Two plays, both counted.
    assert plays[(1, "t_twice")] == 2
    assert {row["year_month"] for row in monthly(union)} == {"2031-03"}


def test_a_track_with_no_counted_play_in_the_month_has_no_row_in_mart_monthly_top(union):
    tracks = {row["track_id"] for row in monthly(union)}

    for track_id in ("t_under_thirty", "t_skipped_at_45", "t_skipped_one", "t_skipped_two"):
        assert track_id not in tracks, track_id
    assert "t_thirty_seconds" in tracks


def test_mart_monthly_top_adds_up_to_the_counted_plays_of_fct_plays(union):
    counted = {}
    for row in union["fact"]:
        counted[row["user_id"]] = counted.get(row["user_id"], 0) + row["is_counted"]
    added = {}
    for row in monthly(union):
        added[row["user_id"]] = added.get(row["user_id"], 0) + row["plays"]

    assert added == counted == {1: 47, 2: 2}


# AC6: every track a play points at is in dim_track.


def tracks(union):
    rows = read(
        union["warehouse"],
        "select track_id, track_uri, isrc, track_name, album_id, duration_ms from marts.dim_track",
    )
    return {row["track_id"]: row for row in rows}


def test_every_track_in_fct_plays_is_in_dim_track(union):
    assert {row["track_id"] for row in union["fact"]} == set(tracks(union))


def test_a_track_only_the_export_has_gets_a_row_from_its_name_with_no_isrc_and_no_album(union):
    assert tracks(union)["t_export_only"] == {
        "track_id": "t_export_only",
        "track_uri": "spotify:track:t_export_only",
        "isrc": None,
        "track_name": "Invented export name of t_export_only",
        "album_id": None,
        "duration_ms": None,
    }


def test_a_track_both_sources_have_keeps_what_the_api_says_of_it(union):
    row = tracks(union)["t_both"]

    assert row["track_name"] == "Invented API name of t_both"
    assert (row["isrc"], row["album_id"], row["duration_ms"]) == (
        "ZZINV3100001",
        "album_invented",
        210_000,
    )


def test_a_track_only_the_export_has_takes_the_name_of_its_newest_record(union):
    # The newest by `ts`: it is in the earlier file, at an earlier position than the older
    # record has in the later file, so neither the file nor the position picked it.
    assert tracks(union)["t_renamed"]["track_name"] == "Invented new name"


def test_of_a_tracks_names_at_one_ts_the_later_file_and_then_the_later_position_names_it(union):
    # Three records at one `ts`: one in the earlier file and two in the later one.
    assert tracks(union)["t_same_ts_names"]["track_name"] == "Invented name later in the later file"
    # They are one play in stg_plays: the one that played longest.
    assert only(union["staged"], "t_same_ts_names")["ms_played"] == 212_000


def key_of(row):
    return (row["user_id"], row["played_at"], row["track_id"])


def only_the_exports(union):
    """The keys of the plays only the export has: an export row with no fetch time."""
    return {
        key_of(row)
        for row in union["staged"]
        if row["source"] == "export" and row["fetched_at"] is None
    }


def test_a_play_only_the_export_has_carries_the_album_of_its_track_in_fct_plays(union):
    known = tracks(union)
    exports = only_the_exports(union)
    staged = {key_of(row): row for row in union["staged"]}
    fact = {key_of(row): row for row in union["fact"]}

    # stg_plays is as it was: the export gives no album ID, and staging has no joins.
    assert all(staged[key]["album_id"] is None for key in exports)
    # fct_plays gives each of those plays the album of its track, whatever that is.
    for key in sorted(exports):
        assert fact[key]["album_id"] == known[key[2]]["album_id"], key
    # Every other play keeps the album its own row says: the API's.
    for key in sorted(set(fact) - exports):
        assert fact[key]["album_id"] == staged[key]["album_id"], key
    assert len(fact) == len(staged)

    # A track a lookup answered: both of its plays, the counted one and the skipped one.
    looked_up = plays_of(union["fact"], "t_looked_up")
    assert [(row["album_id"], row["is_counted"]) for row in looked_up] == [
        ("album_looked_up", True),
        ("album_looked_up", False),
    ]
    # A relinked answer's album, under the ID the play carries.
    assert only(union["fact"], "t_relinked")["album_id"] == "album_looked_up"
    # A track the API has returned, played at a time the API never listed: the record
    # outside the tolerance is a play only the export has, and takes the API's album.
    outside = plays_of(union["fact"], "t_just_outside")
    assert [key_of(row) in exports for row in outside] == [True, False]
    assert [row["album_id"] for row in outside] == ["album_invented", "album_invented"]
    # A track with a not-found answer, and one with no answer: no album to take.
    for track_id in ("t_not_found", "t_export_only"):
        assert key_of(only(union["fact"], track_id)) in exports
        assert only(union["fact"], track_id)["album_id"] is None


def test_a_play_both_sources_have_keeps_the_apis_album_whatever_a_lookup_says(union):
    # t_both is played once, by both sources, and a lookup answered for it too, with
    # another album. The play's album is the API's, and so is its track's.
    row = only(union["fact"], "t_both")

    assert key_of(row) not in only_the_exports(union)
    assert row["source"] == "export"
    assert row["album_id"] == "album_invented"
    assert tracks(union)["t_both"]["album_id"] == "album_invented"
    albums = {
        row["album_id"]
        for row in read(union["warehouse"], "select album_id from marts.dim_album")
    }
    # The lookup's album is still an album: an answer's album is read whoever wins the track.
    assert "album_a_lookup_gave_t_both" in albums
    assert "album_a_lookup_gave_t_both" not in {row["album_id"] for row in union["fact"]}


@pytest.mark.parametrize(
    ("damage", "returned"),
    [
        # A play both sources have that lost the API's album.
        pytest.param(
            "update marts.fct_plays set album_id = null where track_id = 't_both'",
            [("t_both", None, "album_invented")],
            id="matched-play-lost-its-album",
        ),
        # A play only the export has that lost its track's album: the test excused every
        # such play until the lookups were read (ADR 0033). Both plays come back.
        pytest.param(
            "update marts.fct_plays set album_id = null where track_id = 't_looked_up'",
            [
                ("t_looked_up", None, "album_looked_up"),
                ("t_looked_up", None, "album_looked_up"),
            ],
            id="export-only-play-lost-its-album",
        ),
        # A play only the export has, of a track with no album, that carries one.
        pytest.param(
            "update marts.fct_plays set album_id = 'album_invented' "
            "where track_id = 't_export_only'",
            [("t_export_only", "album_invented", None)],
            id="export-only-play-with-an-album-its-track-lacks",
        ),
        # Another album than its track's.
        pytest.param(
            "update marts.fct_plays set album_id = 'album_invented' "
            "where track_id = 't_relinked'",
            [("t_relinked", "album_invented", "album_looked_up")],
            id="export-only-play-on-another-album",
        ),
    ],
)
def test_the_album_test_returns_a_play_whose_album_is_not_its_tracks_export_only_or_not(
    union, tmp_path, damage, returned
):
    # The album test's own SQL, as dbt compiled it for this warehouse, run by hand: no
    # second build is needed to see what it returns.
    test = "test.backtrack.assert_fct_plays_album_matches_dim_track"
    compiled = manifest(union["target"])["nodes"][test]["compiled_code"]

    # As built it returns nothing, and it has plays of each kind to read: plays only the
    # export has with an album and with none.
    exports = only_the_exports(union)
    albums = {row["album_id"] for row in union["fact"] if key_of(row) in exports}
    assert None in albums and len(albums) > 1
    assert read(union["warehouse"], compiled) == []

    damaged = tmp_path / union["warehouse"].name
    shutil.copy(union["warehouse"], damaged)
    con = duckdb.connect(str(damaged))
    con.execute(damage)
    con.close()

    found = sorted(
        (row["track_id"], row["album_id"], row["dim_track_album_id"])
        for row in read(damaged, compiled)
    )
    assert found == returned


def test_a_track_only_the_export_has_gets_no_rows_in_the_bridge(union):
    bridged = read(union["warehouse"], "select distinct track_id from marts.bridge_track_artist")

    assert "t_export_only" not in {row["track_id"] for row in bridged}
    assert "t_both" in {row["track_id"] for row in bridged}


# The lookups' answers (ADR 0033): a track only the export has, with a found answer, is a
# whole track, under the ID that was asked for. One with no answer, or a not-found one,
# stays a name.


def catalogue(union):
    """The bridges, the albums and the artists of the crafted union, as sets of tuples."""
    read_rows = {
        "on_tracks": "select track_id, artist_id, artist_position from marts.bridge_track_artist",
        "on_albums": "select album_id, artist_id, artist_position from marts.bridge_album_artist",
        "albums": "select album_id, album_name, album_type, release_year from marts.dim_album",
        "artists": "select artist_id, artist_name from marts.dim_artist",
    }
    return {
        name: {tuple(row.values()) for row in read(union["warehouse"], sql)}
        for name, sql in read_rows.items()
    }


def test_an_export_only_track_with_a_found_answer_is_a_whole_track_with_its_album_and_artists(
    union,
):
    # In dim_track: its ISRC, its length and its album, and the answer's name for it.
    assert tracks(union)["t_looked_up"] == {
        "track_id": "t_looked_up",
        "track_uri": "spotify:track:t_looked_up",
        "isrc": "ZZINV3100002",
        "track_name": "Invented lookup name of t_looked_up",
        "album_id": "album_looked_up",
        "duration_ms": 222_000,
    }
    found = catalogue(union)
    # Its album is a row of dim_album, its artists rows of dim_artist, and it is in both
    # bridges: the track's own artist on the track, and the album's own on the album.
    assert ("album_looked_up", "Invented album_looked_up", "single", 2011) in found["albums"]
    assert ("artist_looked_up", "Invented looked-up artist") in found["artists"]
    assert ("artist_on_looked_up_album", "Invented looked-up album artist") in found["artists"]
    assert ("t_looked_up", "artist_looked_up", 0) in found["on_tracks"]
    assert {row for row in found["on_albums"] if row[0] == "album_looked_up"} == {
        ("album_looked_up", "artist_on_looked_up_album", 0)
    }
    # It is the export's track all the same: no play of it is the API's.
    assert {row["fetched_at"] for row in plays_of(union["staged"], "t_looked_up")} == {None}
    staged = read(
        union["warehouse"],
        "select source, epoch_us(fetched_at) as fetched_at from staging.stg_tracks "
        "where track_id = 't_looked_up'",
    )
    assert staged == [{"source": "lookup", "fetched_at": None}]


def test_a_relinked_answer_describes_the_track_the_export_plays_and_nothing_is_keyed_on_its_id(
    union,
):
    known = tracks(union)
    found = catalogue(union)

    # The plays carry the ID that was asked for, and the track is under that ID.
    assert only(union["staged"], "t_relinked")["track_id"] == "t_relinked"
    assert known["t_relinked"] == {
        "track_id": "t_relinked",
        "track_uri": "spotify:track:t_relinked",
        "isrc": "ZZINV3100002",
        "track_name": "Invented lookup name of t_relinked_answered_as",
        "album_id": "album_looked_up",
        "duration_ms": 222_000,
    }
    assert ("t_relinked", "artist_looked_up", 0) in found["on_tracks"]
    # The answer's own ID is no track and is on no bridge row.
    assert "t_relinked_answered_as" not in known
    assert "t_relinked_answered_as" not in {row[0] for row in found["on_tracks"]}
    uris = {row["track_uri"] for row in known.values()}
    assert "spotify:track:t_relinked_answered_as" not in uris


def test_a_track_the_api_and_a_lookup_both_describe_keeps_what_the_api_says_and_its_credits(union):
    row = tracks(union)["t_both"]
    found = catalogue(union)

    assert row["track_name"] == "Invented API name of t_both"
    assert row["album_id"] == "album_invented"
    # Its credits are the API's too, from the same copy as its row.
    assert {credit for credit in found["on_tracks"] if credit[0] == "t_both"} == {
        ("t_both", "artist_invented", 0)
    }
    staged = read(
        union["warehouse"], "select source from staging.stg_tracks where track_id = 't_both'"
    )
    assert staged == [{"source": "api"}]


def staged_tracks(union):
    rows = read(
        union["warehouse"],
        "select track_id, track_name, source, duration_ms, source_file from staging.stg_tracks",
    )
    return {row["track_id"]: row for row in rows}


@pytest.mark.parametrize("track_id", ["t_thirty_seconds", "t_skip_unknown"])
def test_a_found_answer_with_a_blank_name_leaves_the_track_the_name_the_export_gives_it(
    union, track_id
):
    # The answer's name is empty for the first track and null for the second.
    answers = {asked: answer for asked, _found, answer in LOOKUPS}
    assert [answers[name]["name"] for name in ("t_thirty_seconds", "t_skip_unknown")] == ["", None]

    row = tracks(union)[track_id]

    # The name is the export's. Everything else is still the answer's: the row is a
    # lookup's, with its ISRC and its album, and its credits are on the bridge.
    assert row == {
        "track_id": track_id,
        "track_uri": f"spotify:track:{track_id}",
        "isrc": "ZZINV3100002",
        "track_name": f"Invented export name of {track_id}",
        "album_id": "album_looked_up",
        # A length of 0 is no length.
        "duration_ms": None,
    }
    staged = staged_tracks(union)[track_id]
    assert staged["source"] == "lookup"
    assert staged["source_file"] == f"crafted/spotify_api/tracks/found/{track_id}.json"
    assert (track_id, "artist_looked_up", 0) in catalogue(union)["on_tracks"]
    # And its play, which only the export has, has the answer's album.
    assert only(union["fact"], track_id)["album_id"] == "album_looked_up"


def test_a_found_answer_with_a_name_still_names_the_track_over_the_export(union):
    # The export names both tracks too, and the answer's name is the one kept.
    for track_id, name in (
        ("t_looked_up", "Invented lookup name of t_looked_up"),
        ("t_relinked", "Invented lookup name of t_relinked_answered_as"),
    ):
        assert tracks(union)[track_id]["track_name"] == name
        assert staged_tracks(union)[track_id]["duration_ms"] == 222_000
    # And so is the API's, for a track the API has returned.
    assert tracks(union)["t_both"]["track_name"] == "Invented API name of t_both"


def test_a_blank_name_answer_for_a_track_the_export_does_not_name_has_no_name_and_fails_no_test(
    union,
):
    # The track's one record has a track URI and no track name.
    names = read(
        union["warehouse"],
        "select record ->> 'master_metadata_track_name' as name from raw.plays_export "
        "where track_uri = 'spotify:track:t_under_thirty'",
    )
    assert names == [{"name": None}]

    row = tracks(union)["t_under_thirty"]

    # No name from either: null, not an empty text. The rest is the answer's.
    assert row["track_name"] is None
    assert (row["isrc"], row["album_id"], row["duration_ms"]) == (
        "ZZINV3100002",
        "album_looked_up",
        None,
    )
    assert staged_tracks(union)["t_under_thirty"]["source"] == "lookup"
    assert not_passed(union["target"]) == {}


def test_a_track_with_a_not_found_answer_or_none_stays_a_name_with_no_bridge_rows(union):
    known = tracks(union)
    found = catalogue(union)
    sources = {
        row["track_id"]: row["source"]
        for row in read(union["warehouse"], "select track_id, source from staging.stg_tracks")
    }

    # t_not_found has a not-found answer, and t_export_only has none yet.
    for track_id in ("t_not_found", "t_export_only"):
        assert known[track_id] == {
            "track_id": track_id,
            "track_uri": f"spotify:track:{track_id}",
            "isrc": None,
            "track_name": f"Invented export name of {track_id}",
            "album_id": None,
            "duration_ms": None,
        }
        assert sources[track_id] == "export"
        assert track_id not in {row[0] for row in found["on_tracks"]}
    # 'export' means exactly that: a name and nothing else. Every such track has no ISRC,
    # no album and no credit, and every other track is the API's or a lookup's.
    for track_id, source in sources.items():
        name_only = (
            known[track_id]["isrc"] is None
            and known[track_id]["album_id"] is None
            and track_id not in {row[0] for row in found["on_tracks"]}
        )
        assert name_only == (source == "export"), track_id
    assert set(sources.values()) == {"api", "lookup", "export"}
    # And no test fails on them: the build passed.
    assert not_passed(union["target"]) == {}


# Where the match lives: in stg_plays itself, as a union and window functions. Staging has
# no joins (the data model), and ADR 0032 says this model keeps to that.


def test_stg_plays_matches_with_a_union_and_window_functions_and_has_no_join():
    text = (TRANSFORM / "models" / "staging" / "stg_plays.sql").read_text(encoding="utf-8")
    # The SQL without its comments, which do say "join" when they explain why there is none.
    code = " ".join(line.partition("--")[0] for line in text.splitlines()).lower()
    words = re.findall(r"[a-z_]+", code)

    assert "join" not in words
    assert code.count("union all") >= 1
    assert " over " in code and "window" in words
    # It reads both raw tables itself: no other model does the matching for it.
    assert "source('raw', 'plays_api')" in code
    assert "source('raw', 'plays_export')" in code
    assert "ref(" not in code
