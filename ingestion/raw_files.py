"""Raw files on this machine: find them, read them into the warehouse, check them.

What a load does with a folder of saved files before a raw table is built from them:

- `find` lists the files in one folder of a raw zone, by the names the sync gives them
  (ingestion/raw_zone.py), oldest first. A .json file not named for its fetch stops the
  load.
- `read_files` has DuckDB read each file's text into a temporary table, beside what its
  name says.
- `check_json` and `first_file_where` stop the load at the first file that isn't what it
  should be, and name it.

`make load` uses all of it on the API's two folders (ingestion/load.py). The export's
loader and the lookups' find and read their own files, and share `first_file_where` and
the two lines a failed read gives.
"""

import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from ingestion.zones import LoadError

# The fetch time in a file's name, as ingestion/raw_zone.py writes it.
STAMP = "%Y%m%dT%H%M%SZ"
# What a day's folder is named: `dt=` and the date.
DAY_FOLDER = "dt="

# Two of the load's own failures, which the export's loader gives in the same words.
OTHER_FILES = (
    "DuckDB read other files than the ones found: a file went missing during the load, or "
    "RAW_ROOT has a glob character such as * or ?."
)
NOT_JSON = "is not valid JSON."


@dataclass(frozen=True)
class RawFile:
    path: Path  # where it is on this machine
    source_file: str  # where it is inside the raw zone, as the tables give it
    fetched_at: datetime
    playlist_id: str | None


def fetch_time(stamp: str) -> datetime | None:
    try:
        return datetime.strptime(stamp, STAMP).replace(tzinfo=UTC)
    except ValueError:
        return None


def fetch_named(name: re.Pattern, file_name: str) -> tuple[datetime, str | None] | None:
    """What a file's name says: when it was fetched, and for a playlist answer its ID.

    None if the name is not one the sync gives a file of this kind. `find` stops the load
    at such a file, and the top-up refuses to fetch one.
    """
    matched = name.fullmatch(file_name)
    fetched_at = fetch_time(matched[1]) if matched else None
    if fetched_at is None:
        return None
    return fetched_at, (matched[2] if name.groups > 1 else None)


def find(raw_root: Path, folder: Path, name: re.Pattern) -> list[RawFile]:
    """Every saved file in one folder of the raw zone, oldest first.

    Only a file at `dt=<date>/<name>.json` counts. A `.partial` file, left by a sync that
    stopped mid-write, a file that isn't .json, or a folder, doesn't. A .json file not named
    for its fetch stops the load: nothing is skipped.
    """
    found = []
    for path in sorted((raw_root / folder).glob(f"{DAY_FOLDER}*/*.json")):
        if not path.is_file():
            continue
        source_file = path.relative_to(raw_root).as_posix()
        named = fetch_named(name, path.name)
        if named is None:
            raise LoadError(f"{source_file} is not named for the fetch it holds.")
        fetched_at, playlist_id = named
        found.append(RawFile(path, source_file, fetched_at, playlist_id))
    return found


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
        raise LoadError(OTHER_FILES)


def first_file_where(con: duckdb.DuckDBPyConnection, table: str, condition: str) -> str | None:
    row = con.execute(
        f"select source_file from {table} where {condition} order by source_file limit 1"
    ).fetchone()
    return row[0] if row else None


def check_json(con: duckdb.DuckDBPyConnection, table: str, shape: str, problem: str) -> None:
    """Stop at the first file that isn't valid JSON, or isn't the shape it should be."""
    bad = first_file_where(con, table, "not json_valid(content)")
    if bad:
        raise LoadError(f"{bad} {NOT_JSON}")
    bad = first_file_where(con, table, f"({shape}) is distinct from true")
    if bad:
        raise LoadError(f"{bad} {problem}")
