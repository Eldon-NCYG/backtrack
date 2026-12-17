"""Load the raw zone into the warehouse: `make load`.

It reads one raw zone folder and rebuilds two tables in a DuckDB file, in the schema `raw`:

- raw.plays_api: one row for every play in every saved response. The sync keeps no cursor
  (ADR 0006), so a play is in each response until 50 newer plays push it out. Every copy
  is kept here, with the file it came from, and stg_plays removes the repeats (ADR 0021).
- raw.playlists_api: one row for every saved playlist answer (ADR 0008).

Which raw zone it reads:

- fake: data/fake/raw into data/fake/listening.duckdb, when RAW_ROOT is not set (a fresh
  clone has no .env) or when FAKE=1 (`make load FAKE=1`).
- real: RAW_ROOT into WAREHOUSE, both inside data/ and neither in data/fake, so fake and
  real plays never meet.

Python finds the files and reads their names. DuckDB reads the files and unpacks them, in
the same JSON SQL that staging uses. Both tables are replaced in one transaction, so a
load that fails leaves them as they were, and a second run gives the same rows apart from
loaded_at.

A failure is one line and a non-zero exit, never a traceback.
"""

import contextlib
import os
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from ingestion.fake_api import FAKE_RAW_ROOT
from ingestion.raw_zone import PLAYLIST_DIR, SOURCE_DIR
from ingestion.sync_recently_played import DATA_ZONE, FAKE_ZONE, PAGE_SIZE, REPO_FAKE_ZONE

FAKE_WAREHOUSE = FAKE_ZONE / "listening.duckdb"
MAX_USER_ID = 2**31 - 1

# The names ingestion/raw_zone.py gives the files: the fetch time, then for a playlist
# answer the playlist's ID.
STAMP = "%Y%m%dT%H%M%SZ"
PLAYS_NAME = re.compile(r"(\d{8}T\d{6}Z)\.json")
PLAYLIST_NAME = re.compile(r"(\d{8}T\d{6}Z)_([A-Za-z0-9]+)\.json")

# Times are printed in UTC: played_at in Spotify's own format, fetch times to the second.
PLAYED = "%Y-%m-%dT%H:%M:%S.%gZ"
FETCHED = "%Y-%m-%dT%H:%M:%SZ"


class LoadError(Exception):
    """A failed load, with a reason short enough to print on one line."""


@dataclass(frozen=True)
class Zone:
    name: str  # "fake" or "real"
    raw_root: Path
    warehouse: Path
    user_id: int


@dataclass(frozen=True)
class RawFile:
    path: Path  # where it is on this machine
    source_file: str  # where it is inside the raw zone, as the tables give it
    fetched_at: datetime
    playlist_id: str | None


@dataclass(frozen=True)
class Summary:
    files: int
    empty: int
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


def folded(path: Path) -> tuple[str, ...]:
    return tuple(part.casefold() for part in path.parts)


def in_fake_zone(path: Path) -> bool:
    """True if the path leads into data/fake, here or in this repo, in any case.

    A Mac's folders ignore case, so data/FAKE is the fake zone there. Case is folded only
    to refuse: on Linux data/FAKE is another folder, and refusing it too is only stricter.
    """
    resolved = folded(path.resolve())
    for zone in (FAKE_ZONE.resolve(), REPO_FAKE_ZONE):
        if resolved[: len(zone.parts)] == folded(zone):
            return True
    return False


def check_real(name: str, value: str) -> Path:
    """A real zone's RAW_ROOT or WAREHOUSE: inside data/, and never in data/fake.

    The value itself is never printed. A mistyped one can be anything, such as the
    bucket's name.
    """
    path = Path(value)
    if in_fake_zone(path):
        if name == "WAREHOUSE":
            raise LoadError(
                "WAREHOUSE points into data/fake. Real plays can't go in the fake warehouse."
            )
        raise LoadError(
            "RAW_ROOT points into data/fake. Fake plays can't go in the real warehouse: "
            "run `make load FAKE=1` for them."
        )
    if not path.resolve().is_relative_to(DATA_ZONE.resolve()):
        raise LoadError(
            f"{name} must be inside data/. Git ignores data/, so real plays there can't be "
            "committed."
        )
    return path


def check_fake_warehouse() -> Path:
    """The fake warehouse, unless a link would send fake plays somewhere else."""
    inside = FAKE_WAREHOUSE.resolve().is_relative_to(FAKE_ZONE.resolve())
    if FAKE_ZONE.is_symlink() or not inside:
        raise LoadError("The fake warehouse must be a file inside data/fake, not a link out of it.")
    return FAKE_WAREHOUSE


def read_user_id() -> int:
    value = os.environ.get("USER_ID", "").strip() or "1"
    # The column is an INTEGER, so the largest it holds is 2**31 - 1.
    if not (value.isascii() and value.isdigit()) or not 1 <= int(value) <= MAX_USER_ID:
        raise LoadError("USER_ID must be a whole number, 1 or more.")
    return int(value)


def choose_zone() -> Zone:
    """Fake when FAKE=1 or RAW_ROOT is not set, real otherwise. .env decides (make loads it)."""
    fake = os.environ.get("FAKE", "").strip()
    if fake not in ("", "1"):
        raise LoadError("FAKE must be 1 or left empty.")
    user_id = read_user_id()
    raw_root = os.environ.get("RAW_ROOT", "").strip()
    if fake or not raw_root:
        return Zone("fake", FAKE_RAW_ROOT, check_fake_warehouse(), user_id)
    warehouse = os.environ.get("WAREHOUSE", "").strip()
    if not warehouse:
        raise LoadError(
            "WAREHOUSE is not set. Fill it in .env, or run `make load FAKE=1` for fake data."
        )
    return Zone(
        "real", check_real("RAW_ROOT", raw_root), check_real("WAREHOUSE", warehouse), user_id
    )


def fetch_time(stamp: str) -> datetime | None:
    try:
        return datetime.strptime(stamp, STAMP).replace(tzinfo=UTC)
    except ValueError:
        return None


def find(raw_root: Path, folder: Path, name: re.Pattern) -> list[RawFile]:
    """Every saved file in one folder of the raw zone, oldest first.

    Only a file at `dt=<date>/<name>.json` counts. A `.partial` file, left by a sync that
    stopped mid-write, a file that isn't .json, or a folder, doesn't. A .json file not named
    for its fetch stops the load: nothing is skipped.
    """
    found = []
    for path in sorted((raw_root / folder).glob("dt=*/*.json")):
        if not path.is_file():
            continue
        source_file = path.relative_to(raw_root).as_posix()
        matched = name.fullmatch(path.name)
        fetched_at = fetch_time(matched[1]) if matched else None
        if fetched_at is None:
            raise LoadError(f"{source_file} is not named for the fetch it holds.")
        playlist_id = matched[2] if name.groups > 1 else None
        found.append(RawFile(path, source_file, fetched_at, playlist_id))
    return found


def connect(warehouse: Path) -> duckdb.DuckDBPyConnection:
    warehouse.parent.mkdir(parents=True, exist_ok=True)
    try:
        return duckdb.connect(str(warehouse.absolute()))
    except duckdb.IOException as problem:
        # DuckDB allows one writer at a time (ADR 0002).
        if "lock" in str(problem).lower():
            raise LoadError(
                "The warehouse is open in another program. Close it, then run `make load` again."
            ) from None
        raise LoadError(f"Could not open the warehouse ({type(problem).__name__}).") from None


def read_files(con: duckdb.DuckDBPyConnection, files: list[RawFile], table: str) -> None:
    """Read each file's text into a temporary table, beside what its name says."""
    paths = [os.path.abspath(raw.path) for raw in files]
    con.execute(
        """
        create or replace temp table delivered as
        select
            filename,
            content
        from read_text(?)
        """,
        [paths],
    )
    con.execute(
        f"""
        create or replace temp table {table} as
        with listed as (
            select
                unnest(?::varchar[]) as path,
                unnest(?::varchar[]) as source_file,
                unnest(?::varchar[])::timestamptz as fetched_at,
                unnest(?::varchar[]) as playlist_id
        )
        select
            listed.source_file,
            listed.fetched_at,
            listed.playlist_id,
            delivered.content
        from listed
        inner join delivered
            on delivered.filename = listed.path
        order by
            listed.fetched_at,
            listed.source_file
        """,
        [
            paths,
            [raw.source_file for raw in files],
            [raw.fetched_at.isoformat() for raw in files],
            [raw.playlist_id for raw in files],
        ],
    )
    # DuckDB reads a path as a glob. If one read other files, or a file went missing
    # since it was found, the counts differ.
    (delivered,) = con.execute("select count(*) from delivered").fetchone()
    (matched,) = con.execute(f"select count(*) from {table}").fetchone()
    if delivered != len(files) or matched != len(files):
        raise LoadError(
            "DuckDB read other files than the ones found: a file went missing during the "
            "load, or RAW_ROOT has a glob character such as * or ?."
        )


def first_file_where(con: duckdb.DuckDBPyConnection, table: str, condition: str) -> str | None:
    row = con.execute(
        f"select source_file from {table} where {condition} order by source_file limit 1"
    ).fetchone()
    return row[0] if row else None


def check_json(con: duckdb.DuckDBPyConnection, table: str, shape: str, problem: str) -> None:
    """Stop at the first file that isn't valid JSON, or isn't the shape it should be."""
    bad = first_file_where(con, table, "not json_valid(content)")
    if bad:
        raise LoadError(f"{bad} is not valid JSON.")
    bad = first_file_where(con, table, f"({shape}) is distinct from true")
    if bad:
        raise LoadError(f"{bad} {problem}")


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


def load(zone: Zone) -> Summary:
    """Rebuild both raw tables from the zone's files, in one transaction."""
    plays = find(zone.raw_root, SOURCE_DIR, PLAYS_NAME)
    if not plays:
        if zone.name == "fake":
            raise LoadError(f"No fake plays files in {FAKE_RAW_ROOT}. Run `make fake` first.")
        raise LoadError(
            "No plays files in the raw zone RAW_ROOT names. To try the loader on fake data, "
            "run `make fake`, then `make load FAKE=1`."
        )
    playlists = find(zone.raw_root, PLAYLIST_DIR, PLAYLIST_NAME)

    con = connect(zone.warehouse)
    try:
        # Printed times are UTC whatever this machine's time zone. Stored ones are instants.
        con.execute("set TimeZone = 'UTC'")
        con.execute("begin")
        try:
            con.execute("create schema if not exists raw")
            read_files(con, plays, "plays_files")
            check_json(
                con,
                "plays_files",
                "json_type(content, '$.items') = 'ARRAY'",
                "has no list of plays (items).",
            )
            build_plays(con, zone.user_id)
            read_files(con, playlists, "playlist_files")
            check_json(
                con,
                "playlist_files",
                "json_type(content) = 'OBJECT'",
                "is not a JSON object.",
            )
            build_playlists(con, zone.user_id)
            summary = summarise(con, len(plays))
            con.execute("commit")
        except BaseException:
            # Clearing up must not hide what went wrong.
            with contextlib.suppress(duckdb.Error):
                con.execute("rollback")
            raise
    finally:
        con.close()
    return summary


def report(zone: Zone, summary: Summary) -> list[str]:
    if summary.first_played is None:
        date_range = "no plays"
    else:
        date_range = f"{summary.first_played} to {summary.last_played}"
    lines = [
        f"Loaded the {zone.name} raw zone into {zone.warehouse}",
        f"Plays files read: {summary.files} ({summary.empty} empty)",
        f"Rows in raw.plays_api: {summary.rows}",
        f"Different plays: {summary.different}",
        f"Date range (UTC): {date_range}",
        f"Rows with no played_at: {summary.no_played_at}",
        f"Rows with no track ID: {summary.no_track_id}",
        f"Playlist answers in raw.playlists_api: {summary.answers}, "
        f"from {summary.playlists} different playlists",
        f"Possible gaps: {len(summary.gaps)}",
    ]
    lines += [f"  between {before} and {after}" for before, after in summary.gaps]
    lines.append(
        f"Key check, responses with the same played_at and track ID twice: {summary.repeated}"
    )
    return lines


def main() -> None:
    try:
        zone = choose_zone()
        lines = report(zone, load(zone))
    except LoadError as problem:
        print(f"Load failed: {problem}", file=sys.stderr)
        sys.exit(1)
    except duckdb.Error as problem:
        # DuckDB's message can quote a file, so a play: only the kind of error is named.
        print(f"Load failed: DuckDB stopped with {type(problem).__name__}.", file=sys.stderr)
        sys.exit(1)
    except Exception as problem:
        print(f"Load failed: unexpected {type(problem).__name__}.", file=sys.stderr)
        sys.exit(1)
    print("\n".join(lines))


if __name__ == "__main__":
    main()
