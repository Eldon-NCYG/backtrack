"""The API's part of the load: `make load` builds raw.plays_api, raw.responses_api and
raw.playlists_api.

It has no entry point of its own. `make load` runs ingestion/load.py, which finds and
reads the API's files and calls this file for the three tables and the numbers of the
report, as it calls the export's loader and the lookups'.

The tables:

- raw.plays_api: one row for every play in every saved response. The sync keeps no cursor
  (ADR 0006), so a play is in each response until 50 newer plays push it out. Every copy
  is kept here, with the file it came from, and stg_plays removes the repeats (ADR 0021).
- raw.responses_api: one row for every saved response, with how many plays it held. A
  response with no plays has no row in raw.plays_api, so that table can't say the sync
  ran then. This one can: it is what the dashboard's Data health page counts the sync's
  runs from (ADR 0037). It is a second table from the same files, not a new kind of file.
- raw.playlists_api: one row for every saved playlist answer (ADR 0008).

It also says what the API's files are named, and which part of the bucket is the API's
for the top-up (`API_FILES`): the keys to list, and where each belongs under RAW_ROOT.

It is in the sync's folder and is not in the Lambda function's zip: only my laptop runs it.
"""

import re
from dataclasses import dataclass
from pathlib import Path

import duckdb

from ingestion.api.sync_recently_played import MAX_BYTES, PAGE_SIZE
from ingestion.raw_bucket import KEY_ROOT, Part, inside
from ingestion.raw_files import DAY_FOLDER, fetch_named
from ingestion.raw_zone import PLAYLIST_DIR, S3_ROOT, SOURCE_DIR, TRACK_DIR
from ingestion.zones import LoadError, folded

# The names ingestion/raw_zone.py gives the files: the fetch time, then for a playlist
# answer the playlist's ID.
PLAYS_NAME = re.compile(r"(\d{8}T\d{6}Z)\.json")
PLAYLIST_NAME = re.compile(r"(\d{8}T\d{6}Z)_([A-Za-z0-9]+)\.json")
# The two folders the loader reads, each with the names its files must have.
READ_FOLDERS = ((SOURCE_DIR, PLAYS_NAME), (PLAYLIST_DIR, PLAYLIST_NAME))

# Times are printed in UTC: played_at in Spotify's own format, fetch times to the second.
PLAYED = "%Y-%m-%dT%H:%M:%S.%gZ"
FETCHED = "%Y-%m-%dT%H:%M:%SZ"

# The part of the bucket the API's top-up lists: the folder the API's two folders share,
# not all of raw/. The export is under raw/ too, and far larger: its own top-up lists it
# (ingestion/export/load_export.py), with its own size cap.
API_PREFIX = (S3_ROOT / SOURCE_DIR.parent).as_posix() + "/"

# What the API's top-up prints when it has finished, with its three counts.
TOP_UP_LINE = "Top-up: {} files in the bucket, {} already here, {} fetched."

# Two failures of the API's top-up. Neither quotes AWS, or names a file.
NOT_A_FETCH = "The bucket holds a .json file not named for the fetch it holds. Nothing was fetched."
TOO_BIG = f"A file in the bucket is over {MAX_BYTES // (1024 * 1024)} MB. Nothing was fetched."


@dataclass(frozen=True)
class Summary:
    files: int
    empty: int
    responses: int
    first_fetched: str | None
    last_fetched: str | None
    rows: int
    different: int
    first_played: str | None
    last_played: str | None
    no_played_at: int
    no_track_id: int
    answers: int
    playlists: int
    gaps: list[tuple[str, str]]
    repeated: int


def read_by_find(parts: list[str]) -> re.Pattern | None:
    """The names `find` asks of a file at this place in a raw zone, or None if it never reads it.

    `find` reads the files directly inside a day folder (`dt=...`) of each of the two
    folders. Case is folded only to refuse, as in `in_fake_zone`: on a Mac a key spelt
    `Recently_Played` or `DT=` lands in the folder `find` reads.
    """
    for folder, name in READ_FOLDERS:
        in_folder = folded(Path(*parts[:-2])) == folded(folder)
        if in_folder and parts[-2].casefold().startswith(DAY_FOLDER):
            return name
    return None


def in_lookups_folder(parts: list[str]) -> bool:
    """True if a file at this place in a raw zone is in the track lookups' folder.

    Case is folded as in `read_by_find`: on a Mac a key spelt `Tracks` lands in that folder.
    """
    depth = len(TRACK_DIR.parts)
    return len(parts) > depth and folded(Path(*parts[:depth])) == folded(TRACK_DIR)


def place(raw_root: Path, key: str) -> Path | None:
    """Where a key of the API's part of the bucket belongs under RAW_ROOT, or None.

    As `inside` says, and two things more. A key that `find` would refuse once it was
    here stops the load. Fetched, it would stop every later load, OFFLINE=1 too, until it
    was deleted by hand. The key is never printed: its name holds a fetch time.

    And a key in the track lookups' folder is passed over. The lookups' answers are on
    this laptop only (ADR 0031): the bucket should hold none, and one it did hold is
    never fetched, so nothing from the bucket can become an answer.
    """
    path = inside(raw_root, key, API_PREFIX)
    if path is None:
        return None
    parts = key.removeprefix(KEY_ROOT).split("/")
    if in_lookups_folder(parts):
        return None
    name = read_by_find(parts)
    if name is not None and fetch_named(name, parts[-1]) is None:
        raise LoadError(NOT_A_FETCH)
    return path


# What the top-up copies down for the API. Its cap is the sync's own cost guard: a real
# response is far smaller.
API_FILES = Part(
    prefix=API_PREFIX, place=place, max_bytes=MAX_BYTES, too_big=TOO_BIG, line=TOP_UP_LINE
)


def build_plays(con: duckdb.DuckDBPyConnection, user_id: int) -> None:
    con.execute(
        """
        create or replace table raw.plays_api as
        with responses as (
            select
                source_file,
                fetched_at,
                cast(json_extract(content, '$.items') as json[]) as items
            from plays_files
        ),
        items as (
            select
                source_file,
                fetched_at,
                generate_subscripts(items, 1) - 1 as position,
                unnest(items) as item
            from responses
        )
        select
            cast(? as integer) as user_id,
            fetched_at,
            cast(position as integer) as position,
            try_cast(item ->> 'played_at' as timestamptz) as played_at,
            item -> 'track' ->> 'id' as track_id,
            item,
            source_file,
            now() as loaded_at
        from items
        order by
            fetched_at,
            position
        """,
        [user_id],
    )


def build_responses(con: duckdb.DuckDBPyConnection, user_id: int) -> None:
    """One row for every saved response: when it was fetched and how many plays it held.

    `plays` counts the items the response held, readable or not, and is 0 for an empty
    response. The files are the ones raw.plays_api is built from, read once.
    """
    con.execute(
        """
        create or replace table raw.responses_api as
        select
            cast(? as integer) as user_id,
            fetched_at,
            source_file,
            cast(json_array_length(content, '$.items') as integer) as plays,
            now() as loaded_at
        from plays_files
        order by
            fetched_at,
            source_file
        """,
        [user_id],
    )


def build_playlists(con: duckdb.DuckDBPyConnection, user_id: int) -> None:
    con.execute(
        """
        create or replace table raw.playlists_api as
        select
            cast(? as integer) as user_id,
            fetched_at,
            playlist_id,
            cast(content as json) as answer,
            source_file,
            now() as loaded_at
        from playlist_files
        order by
            fetched_at,
            playlist_id
        """,
        [user_id],
    )


def possible_gaps(con: duckdb.DuckDBPyConnection) -> list[tuple[str, str]]:
    """Responses after the first holding a full page of plays, none seen in an earlier one.

    Up to 50 plays come back, so a full page of new ones means some may have been missed
    since the fetch before. That fetch comes from the file list, so an empty response
    counts as the fetch before too.
    """
    return con.execute(
        f"""
        with responses as (
            select
                source_file,
                fetched_at,
                lag(fetched_at) over (order by fetched_at, source_file) as previous_fetch
            from plays_files
        ),
        plays as (
            select
                source_file,
                fetched_at,
                min(fetched_at) over (partition by played_at, track_id) as first_fetch
            from raw.plays_api
        ),
        per_response as (
            select
                source_file,
                count(*) as plays,
                count(*) filter (where first_fetch < fetched_at) as seen_before
            from plays
            group by source_file
        )
        select
            strftime(responses.previous_fetch, '{FETCHED}') as previous_fetch,
            strftime(responses.fetched_at, '{FETCHED}') as fetched_at
        from responses
        inner join per_response
            on per_response.source_file = responses.source_file
        where responses.previous_fetch is not null
            and per_response.plays >= ?
            and per_response.seen_before = 0
        order by responses.fetched_at
        """,
        [PAGE_SIZE],
    ).fetchall()


def summarise(con: duckdb.DuckDBPyConnection, files: int) -> Summary:
    """The counts, the date range, the gaps and the key check, worked out on the new tables."""
    (empty,) = con.execute(
        "select count(*) from plays_files where json_array_length(content, '$.items') = 0"
    ).fetchone()
    responses, first_fetched, last_fetched = con.execute(
        f"""
        select
            count(*),
            strftime(min(fetched_at), '{FETCHED}'),
            strftime(max(fetched_at), '{FETCHED}')
        from raw.responses_api
        """
    ).fetchone()
    rows, different, first, last, no_played_at, no_track_id = con.execute(
        f"""
        with different as (
            select distinct
                played_at,
                track_id
            from raw.plays_api
        ),
        different_count as (
            select
                count(*) as plays
            from different
        ),
        counted as (
            select
                count(*) as plays_rows,
                strftime(min(played_at), '{PLAYED}') as first_played,
                strftime(max(played_at), '{PLAYED}') as last_played,
                count(*) filter (where played_at is null) as no_played_at,
                count(*) filter (where track_id is null) as no_track_id
            from raw.plays_api
        )
        select
            counted.plays_rows,
            different_count.plays,
            counted.first_played,
            counted.last_played,
            counted.no_played_at,
            counted.no_track_id
        from counted
        cross join different_count
        """
    ).fetchone()
    answers, playlists = con.execute(
        """
        select
            count(*),
            count(distinct playlist_id)
        from raw.playlists_api
        """
    ).fetchone()
    # The key check: a response holding the same played_at and track ID twice would mean
    # the two together don't name one play.
    (repeated,) = con.execute(
        """
        with repeated as (
            select
                source_file
            from raw.plays_api
            group by
                source_file,
                played_at,
                track_id
            having count(*) > 1
        )
        select
            count(distinct source_file)
        from repeated
        """
    ).fetchone()
    return Summary(
        files=files,
        empty=empty,
        responses=responses,
        first_fetched=first_fetched,
        last_fetched=last_fetched,
        rows=rows,
        different=different,
        first_played=first,
        last_played=last,
        no_played_at=no_played_at,
        no_track_id=no_track_id,
        answers=answers,
        playlists=playlists,
        gaps=possible_gaps(con),
        repeated=repeated,
    )
