"""The track lookups' part of the load: `make load` builds raw.tracks from the answers.

It has no entry point of its own. `make load` runs the one loader (ingestion/load.py),
which calls this file for the lookups' table and its line of the report, as it calls the
export's loader. So there is one load and one transaction.

The table:

- raw.tracks: one row for every answer `make enrich` has saved, with the answer kept
  whole as JSON. Beside it are the track ID that was asked for, whether Spotify had the
  track, and the file the answer came from. The ID is the file's name, not the `id` in
  the answer: Spotify can answer with another one. Whether the track was found is the
  file's folder, so the answer is never read to tell.

The answers are in the raw zone on my laptop and nowhere else (ADR 0031). There is no
top-up for them: nothing in the bucket is listed or fetched for this table, and a key in
the bucket that would land in the lookups' folder is passed over (ingestion/api/load_api.py).

It is a full refresh: the table is replaced on every load, in the same transaction as the
other three raw tables. With no answers yet it is replaced by an empty table with the
same columns, and the report says so in one line.

An answer that is not one JSON object stops the load, and so does a .json file not named
for a track, or a track with an answer in both folders. The transaction is then rolled
back, so all four tables are what they were. No failure names the file: its name is a
track's ID.
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path

import duckdb

from ingestion import raw_files, zones
from ingestion.raw_zone import track_path

# A track's ID as Spotify writes one: 22 plain letters and digits. It is a file's name
# here and part of a URL in the lookups, so no other shape is taken.
TRACK_ID = re.compile(r"[A-Za-z0-9]{22}")

# How an answer's file is named, read off the layout (ingestion/raw_zone.py) and not
# spelled here: the name it gives for any one ID, minus that ID.
ANY_ID = "0" * 22
NAME_END = track_path(Path(), ANY_ID, found=True).name.removeprefix(ANY_ID)

NO_TRACKS_LINE = "No track answers in the raw zone yet: raw.tracks is empty."
TRACKS_LINE = "Rows in raw.tracks: {} ({} found, {} not found)"
# The load's failures. Each follows the folder, and none names the file.
NOT_NAMED = "is not named for the track it answers."
NOT_AN_OBJECT = "is not one JSON object."
NOT_UTF8 = "is not UTF-8 text."
IN_BOTH = "A track has an answer in both {} and {}. One track has one answer."


@dataclass(frozen=True)
class Answer:
    path: Path  # where it is on this machine
    source_file: str  # where it is inside the raw zone, as the table gives it
    track_id: str  # the ID that was asked for: the file's name
    found: bool  # whether Spotify had the track: the file's folder


@dataclass(frozen=True)
class Counted:
    rows: int
    not_found: int


def folder_of(raw_root: Path, found: bool) -> Path:
    """The folder a raw zone keeps one kind of answer in: found, or not found."""
    return track_path(raw_root, ANY_ID, found).parent


def inside_zone(raw_root: Path, found: bool) -> str:
    """One of the two folders as a failure names it: its place inside the raw zone."""
    return folder_of(raw_root, found).relative_to(raw_root).as_posix()


def track_named(file_name: str) -> str | None:
    """The track ID a file's name is an answer for, or None if no ID gives that name."""
    track_id = file_name.removesuffix(NAME_END)
    if not file_name.endswith(NAME_END) or not TRACK_ID.fullmatch(track_id):
        return None
    return track_id


def find(raw_root: Path) -> list[Answer]:
    """Every saved answer in a raw zone, by track ID. None yet is an empty list.

    Only a file directly inside one of the two folders counts, named `<track ID>.json`.
    A `.partial` file, left by a save that stopped part-way, a file that isn't .json, a
    hidden file and a folder don't. A .json file not named for a track stops the load,
    and so does a track with an answer in both folders: nothing is skipped, and nothing
    is picked between.

    `make enrich` asks this for the tracks already answered, so the lookups and the load
    can't disagree about what an answer is.
    """
    found_at: dict[str, Answer] = {}
    for found in (True, False):
        folder = folder_of(raw_root, found)
        for path in sorted(folder.glob(f"*{NAME_END}")):
            if path.name.startswith(".") or not path.is_file():
                continue
            track_id = track_named(path.name)
            if track_id is None:
                raise zones.LoadError(
                    f"A .json file in {inside_zone(raw_root, found)} {NOT_NAMED}"
                )
            if track_id in found_at:
                raise zones.LoadError(
                    IN_BOTH.format(inside_zone(raw_root, True), inside_zone(raw_root, False))
                )
            source_file = path.relative_to(raw_root).as_posix()
            found_at[track_id] = Answer(path, source_file, track_id, found)
    return [found_at[track_id] for track_id in sorted(found_at)]


def read_text_of(con: duckdb.DuckDBPyConnection, paths: list[str]) -> None:
    """Read every answer's text into the temporary table track_text, in one statement."""
    con.execute(
        """
        create or replace temp table track_text as
        select
            filename,
            content
        from read_text(?)
        """,
        [paths],
    )


def first_not_utf8(answers: list[Answer]) -> Answer | None:
    """The first answer whose bytes are not UTF-8, or None if every one is."""
    for answer in answers:
        try:
            answer.path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            return answer
        except OSError:
            # A file that can't be read is not this check's to explain.
            return None
    return None


def read(con: duckdb.DuckDBPyConnection, answers: list[Answer]) -> None:
    """Add the answers' text to the temporary table track_files, one row a file.

    Then stop at the first file that isn't UTF-8, isn't valid JSON, or isn't one JSON
    object, naming its folder only. An answer is a few kilobytes, so they are all read in
    one statement.
    """
    paths = [os.path.abspath(answer.path) for answer in answers]
    try:
        read_text_of(con, paths)
    except duckdb.InvalidInputException:
        # DuckDB stops on a file that isn't UTF-8, and its message names the file, so a
        # track's ID. The files are looked through here for the one it met. If every
        # file is UTF-8 it was something else, and the load says the kind of error only.
        bad = first_not_utf8(answers)
        if bad is None:
            raise
        folder = Path(bad.source_file).parent.as_posix()
        raise zones.LoadError(f"A track answer in {folder} {NOT_UTF8}") from None
    con.execute(
        """
        insert into track_files
        with listed as (
            select
                unnest(?::varchar[]) as path,
                unnest(?::varchar[]) as source_file,
                unnest(?::varchar[]) as track_id,
                unnest(?::boolean[]) as found
        )
        select
            listed.source_file,
            listed.track_id,
            listed.found,
            track_text.content
        from listed
        inner join track_text
            on track_text.filename = listed.path
        """,
        [
            paths,
            [answer.source_file for answer in answers],
            [answer.track_id for answer in answers],
            [answer.found for answer in answers],
        ],
    )
    # DuckDB reads a path as a glob, as `raw_files.read_files` says of the API's files. If
    # one read other files, or a file went missing since it was found, the counts differ.
    (delivered,) = con.execute("select count(*) from track_text").fetchone()
    (matched,) = con.execute("select count(*) from track_files").fetchone()
    if delivered != len(answers) or matched != len(answers):
        raise zones.LoadError(raw_files.OTHER_FILES)
    for condition, problem in (
        ("not json_valid(content)", raw_files.NOT_JSON),
        ("json_type(content) is distinct from 'OBJECT'", NOT_AN_OBJECT),
    ):
        bad = raw_files.first_file_where(con, "track_files", condition)
        if bad:
            # The folder only: the file's name is a track's ID.
            raise zones.LoadError(f"A track answer in {Path(bad).parent.as_posix()} {problem}")


def build(con: duckdb.DuckDBPyConnection, answers: list[Answer]) -> None:
    """Replace raw.tracks with the answers, or with no rows when there are none.

    Either way the table comes from the same statement, so its columns are the same.
    """
    con.execute(
        """
        create or replace temp table track_files (
            source_file varchar,
            track_id varchar,
            found boolean,
            content varchar
        )
        """
    )
    if answers:
        read(con, answers)
    con.execute(
        """
        create or replace table raw.tracks as
        select
            track_id,
            found,
            cast(content as json) as answer,
            source_file,
            now() as loaded_at
        from track_files
        order by track_id
        """
    )


def count(con: duckdb.DuckDBPyConnection) -> Counted:
    """The new table's row count, and how many of its tracks Spotify didn't have."""
    rows, not_found = con.execute(
        """
        select
            count(*),
            count(*) filter (where not found)
        from raw.tracks
        """
    ).fetchone()
    return Counted(rows, not_found)


def report(counted: Counted) -> list[str]:
    """The lookups' line of the load's report, which comes after the export's."""
    if not counted.rows:
        return [NO_TRACKS_LINE]
    found = counted.rows - counted.not_found
    return [TRACKS_LINE.format(counted.rows, found, counted.not_found)]
