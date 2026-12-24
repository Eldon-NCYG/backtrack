"""The export's part of the load: `make load` builds raw.plays_export from the newest delivery.

It has no entry point of its own. `make load` runs the API's loader (ingestion/load_api.py),
which calls this file for the export's top-up, its table and its lines of the report. So
there is one load, with one rule for fake and real, and one transaction.

The table:

- raw.plays_export: one row for every record of every audio file in the newest delivery,
  with the record kept whole as JSON. Beside it are the file it came from, its position in
  that file, its `ts` as an instant and its track URI. A podcast episode or an audiobook
  chapter has no track URI and still gets its row: staging filters, the loader doesn't.

Only the newest delivery is read. A lifetime export holds everything the one before it
did, so reading two would count every older play twice (ADR 0003, ADR 0027). A delivery
is a folder named for the day it was delivered, and the newest is the latest day.

It is a full refresh: the table is replaced on every load, in the same transaction as the
API's two tables. With no delivery in the raw zone yet it is replaced by an empty table
with the same columns, and the report says so in one line.

A real load tops up the local copy of the export's files first, as the API's loader does
for its own (ADR 0022), through the same client and with the loader's own functions. The
export has its own size cap, since its files are far bigger than an API response.

A delivery is no use until all of its files are here, so the top-up marks a delivery's
folder while it copies that delivery down: a file named `incomplete.mark`, there before
the first file is fetched and gone once the last one is here. A top-up that stops in
between leaves the mark, and a load never reads a newest delivery that carries it. It
stops, and says to run `make load` again with the top-up on.

A raw zone never holds `ip_addr`: the uploader drops it before anything lands. The loader
checks all the same. A file that holds the text, in a field's name or in a value, in
capitals or not, stops the load, and so does a file that is not a JSON array of objects.
The transaction is then rolled back, so all three tables are what they were.
"""

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import duckdb

from ingestion import load_api
from ingestion.export import upload_export
from ingestion.raw_zone import EXPORT_DIR, S3_ROOT

# The part of the bucket the export's top-up lists: everything the upload role may write.
EXPORT_PREFIX = (S3_ROOT / EXPORT_DIR.parent).as_posix() + "/"
# The uploader's own cap on one file. An export's file is tens of megabytes at most.
MAX_BYTES = upload_export.MAX_FILE_BYTES

# How a delivery's folder is named, read off the layout (ingestion/raw_zone.py) and not
# spelled here: the name it gives for any one day, minus that day.
ANY_DAY = date(2000, 1, 1)
FOLDER_START = upload_export.folder_of(Path(), ANY_DAY).name.removesuffix(f"{ANY_DAY:%Y-%m-%d}")

# `ts` is printed as the export writes it: UTC, to the second.
TS = "%Y-%m-%dT%H:%M:%SZ"

TOP_UP_LINE = "Export top-up: {} files in the bucket, {} already here, {} fetched."
NO_EXPORT_LINE = "No export in the raw zone yet: raw.plays_export is empty."
# The top-up's failures. Neither names the key: it is a file's name.
TOO_BIG = (
    f"A file of the export in the bucket is over {MAX_BYTES // upload_export.MB} MB. "
    "Nothing was fetched."
)
NOT_AN_AUDIO_FILE = (
    "The bucket holds a .json file in the export's folders that is not an audio file of a "
    "delivery. Nothing was fetched."
)
HOLDS_DROPPED = (
    f"holds {upload_export.DROPPED}. A raw zone never holds it, so nothing was loaded."
)
# What `find` says of something in the raw zone it won't read. Each follows a path.
NOT_A_FOLDER = "is not a folder."
A_LINK = "is a link. The export is read from the raw zone's own folders and files only."

# The file a delivery's folder holds while the top-up is copying that delivery down. It
# is not a .json, so nothing reads it as a file of the export, and the top-up passes
# over a key of that name. A delivery that carries it is never loaded.
INCOMPLETE = "incomplete.mark"
INCOMPLETE_COPY = (
    "is an incomplete copy of a delivery: a top-up stopped part-way through it. "
    "Run `make load` again without OFFLINE=1."
)


@dataclass(frozen=True)
class ExportFile:
    path: Path  # where it is on this machine
    source_file: str  # where it is inside the raw zone, as the table gives it


@dataclass(frozen=True)
class Delivery:
    delivered: date  # the day its folder is named for
    files: list[ExportFile]  # its audio files, by name


@dataclass(frozen=True)
class Profile:
    """What the load found in the export. `delivered_on` is None when there is no delivery."""

    delivered_on: date | None
    files: int
    rows: int
    first_ts: str | None
    last_ts: str | None
    no_ts: int
    tracks: int
    podcasts: int
    audiobooks: int
    duplicates: int
    repeated: int
    nulls: list[tuple[str, int]]


def delivery_named(name: str) -> date | None:
    """The day a folder's name is a delivery of, or None if no day gives that name.

    The name is checked against the layout's own, both ways: the day is read from it, and
    the layout must then give the same name back for that day.
    """
    try:
        delivered = date.fromisoformat(name.removeprefix(FOLDER_START))
    except ValueError:
        return None
    return delivered if upload_export.folder_of(Path(), delivered).name == name else None


def named_like_a_delivery(name: str) -> bool:
    """True if a folder's name starts the way a delivery's does, in any letter case.

    Case is folded only to refuse, as the API's loader does: on a Mac a folder spelt in
    capitals is the same folder.
    """
    return name.casefold().startswith(FOLDER_START.casefold())


def place(raw_root: Path, key: str) -> Path | None:
    """Where a key of the export's part of the bucket belongs under RAW_ROOT, or None.

    The API loader's own rule for a key says where it goes and what is passed over. On top
    of it, a key that `find` would refuse once it was here stops the load: a folder named
    like a delivery that isn't one, a .json file named like a delivery where only its
    folder may be, or a .json file in a delivery's folder that isn't named as an audio
    file. Fetched, it would stop every later load until it was deleted by hand. A hidden
    file in a delivery's folder is passed over, as `find` passes one over. The key is
    never printed.
    """
    path = load_api.inside(raw_root, key, EXPORT_PREFIX)
    if path is None:
        return None
    parts = key.removeprefix(load_api.KEY_ROOT).split("/")
    depth = len(EXPORT_DIR.parts)
    beside_the_deliveries = len(parts) == depth + 1
    in_a_folder = len(parts) > depth + 1
    if load_api.folded(Path(*parts[:depth])) != load_api.folded(EXPORT_DIR):
        return path
    if not (beside_the_deliveries or in_a_folder) or not named_like_a_delivery(parts[depth]):
        return path
    # A file named like a delivery, where only a delivery's folder may be.
    if beside_the_deliveries or delivery_named(parts[depth]) is None:
        raise load_api.LoadError(NOT_AN_AUDIO_FILE)
    directly_inside = len(parts) == depth + 2
    # A hidden file is passed over here as `find` passes one over: it is not fetched.
    if directly_inside and parts[-1].startswith("."):
        return None
    if directly_inside and not upload_export.AUDIO_NAME.fullmatch(parts[-1]):
        raise load_api.LoadError(NOT_AN_AUDIO_FILE)
    return path


def mark(raw_root: Path, path: Path) -> Path | None:
    """The file that marks a delivery's copy as incomplete while `path` is still to come.

    None for a file of the export's part that is in no delivery's folder. A file further
    down a delivery's folder marks the delivery too: the bucket lists it for that delivery.
    """
    parts = path.relative_to(raw_root).parts
    depth = len(EXPORT_DIR.parts)
    in_the_exports_folder = load_api.folded(Path(*parts[:depth])) == load_api.folded(EXPORT_DIR)
    if not in_the_exports_folder or len(parts) < depth + 2:
        return None
    if delivery_named(parts[depth]) is None:
        return None
    return raw_root.joinpath(*parts[: depth + 1], INCOMPLETE)


# What the top-up copies down for the export, beside the API's files.
EXPORT_FILES = load_api.Part(
    prefix=EXPORT_PREFIX,
    place=place,
    max_bytes=MAX_BYTES,
    too_big=TOO_BIG,
    line=TOP_UP_LINE,
    mark=mark,
)


def find(raw_root: Path) -> Delivery | None:
    """The newest delivery in a raw zone, with its audio files. None if there is none yet.

    A delivery is a folder, directly inside the export's folder, named for the day it was
    delivered. Only the newest is read, and never the one before it: a newest delivery
    with no audio file stops the load, so an older one can't be loaded in its place
    without a word. Anything else named like a delivery stops the load too: a folder
    named for no real day, a file, a link. So does a .json file in the newest delivery
    that is not named as an audio file, or is a link, and so does a file standing where
    the export's folder should be. Nothing that could be a delivery or one of its files
    is skipped.

    A newest delivery that carries the top-up's mark stops the load as well. Its copy is
    incomplete: a top-up stopped part-way through it, and the files here are a fragment.

    What doesn't count: a `.partial` file, left by a download that stopped, a file that
    isn't .json, and a hidden file, one whose name starts with a dot, which the uploader
    leaves out too. A Mac writes `._<name>` beside a file it copies to some disks.

    The API's loader has no rule for a link it finds in a raw zone. This one refuses a
    delivery or an audio file that is a link, and the export's folder or the one above it
    being a link: the export is read from the zone itself.
    """
    folder = raw_root
    for part in EXPORT_DIR.parts:
        folder = folder / part
        if folder.is_symlink():
            raise load_api.LoadError(f"{folder.relative_to(raw_root).as_posix()} {A_LINK}")
        if folder.is_dir():
            continue
        if folder.exists():
            raise load_api.LoadError(f"{folder.relative_to(raw_root).as_posix()} {NOT_A_FOLDER}")
        return None
    deliveries = {}
    for inside in sorted(folder.iterdir()):
        if not named_like_a_delivery(inside.name):
            continue
        name = inside.relative_to(raw_root).as_posix()
        if inside.is_symlink():
            raise load_api.LoadError(f"{name} {A_LINK}")
        if not inside.is_dir():
            raise load_api.LoadError(f"{name} is named like a delivery and {NOT_A_FOLDER}")
        delivered = delivery_named(inside.name)
        if delivered is None:
            raise load_api.LoadError(f"{name} is not named for the day an export was delivered.")
        deliveries[delivered] = inside
    if not deliveries:
        return None
    delivered = max(deliveries)
    newest = deliveries[delivered].relative_to(raw_root).as_posix()
    mark = deliveries[delivered] / INCOMPLETE
    if mark.is_symlink() or mark.exists():
        raise load_api.LoadError(f"{newest} {INCOMPLETE_COPY}")
    files = []
    for path in sorted(deliveries[delivered].glob("*.json")):
        if path.name.startswith("."):
            continue
        source_file = path.relative_to(raw_root).as_posix()
        if path.is_symlink():
            raise load_api.LoadError(f"{source_file} {A_LINK}")
        if not path.is_file():
            continue
        if not upload_export.AUDIO_NAME.fullmatch(path.name):
            raise load_api.LoadError(f"{source_file} is not named as an audio file of the export.")
        files.append(ExportFile(path, source_file))
    if not files:
        raise load_api.LoadError(f"{newest} holds no audio file of the export.")
    return Delivery(delivered, files)


def refuse_dropped(con: duckdb.DuckDBPyConnection, table: str, text: str) -> None:
    """Stop at the first file with a record that holds `ip_addr`, in capitals or not."""
    bad = load_api.first_file_where(
        con, table, f"contains(lower({text}), '{upload_export.DROPPED}')"
    )
    if bad:
        raise load_api.LoadError(f"{bad} {HOLDS_DROPPED}")


def check_file(con: duckdb.DuckDBPyConnection, file: ExportFile) -> None:
    """Stop the load unless one file is a JSON array whose text holds no `ip_addr`.

    The API loader's checks for its own files, in the same order and the same words, made
    on the file itself and not on a table of its text.
    """
    path = os.path.abspath(file.path)
    files_read, files_named, is_json, is_array, holds_dropped = con.execute(
        """
        with file as (
            select
                filename,
                content,
                json_valid(content) as is_json
            from read_text($path)
        )
        select
            count(*) as files_read,
            count(*) filter (where filename = $path) as files_named,
            coalesce(bool_and(is_json), false) as is_json,
            coalesce(
                bool_and(case when is_json then json_type(content) = 'ARRAY' else false end),
                false
            ) as is_array,
            coalesce(bool_or(contains(lower(content), $dropped)), false) as holds_dropped
        from file
        """,
        {"path": path, "dropped": upload_export.DROPPED},
    ).fetchone()
    # DuckDB reads a path as a glob, as the API's loader says of its own files.
    if (files_read, files_named) != (1, 1):
        raise load_api.LoadError(load_api.OTHER_FILES)
    if not is_json:
        raise load_api.LoadError(f"{file.source_file} {load_api.NOT_JSON}")
    if not is_array:
        raise load_api.LoadError(f"{file.source_file} {upload_export.NOT_AN_ARRAY}")
    if holds_dropped:
        raise load_api.LoadError(f"{file.source_file} {HOLDS_DROPPED}")


def read(con: duckdb.DuckDBPyConnection, delivery: Delivery) -> None:
    """Add a delivery's records to the temporary table export_records, one row a record.

    Each file is read whole and checked before a record is taken from it: it is JSON, it
    is an array, and its text holds no `ip_addr`. Then the records are unpacked and
    checked again: each is an object, and none holds `ip_addr` once DuckDB has read it,
    which undoes a name written with an escape.

    One file at a time, in the order of their names, so the first file that fails a
    check of the whole file stops the load. The checks of the records come after every
    file is unpacked. And no file's text is put in a table. An export is hundreds of
    megabytes of text, and a table made inside a transaction is held until the commit
    even once it is dropped or replaced: read into tables as the API's files are, every
    file's text was held twice over, and checking them in one statement took gigabytes.
    Here a file's text is held only while one statement reads it.
    """
    for each in delivery.files:
        check_file(con, each)
        con.execute(
            """
            insert into export_records
            with listed as (
                select
                    cast(json_extract(content, '$') as json[]) as records
                from read_text($path)
            ),
            unpacked as (
                select
                    generate_subscripts(records, 1) - 1 as position,
                    unnest(records) as record
                from listed
            )
            select
                $source_file as source_file,
                cast(position as integer) as position,
                record
            from unpacked
            """,
            {"path": os.path.abspath(each.path), "source_file": each.source_file},
        )
    bad = load_api.first_file_where(
        con, "export_records", "json_type(record) is distinct from 'OBJECT'"
    )
    if bad:
        raise load_api.LoadError(f"{bad} {upload_export.NOT_AN_ARRAY}")
    refuse_dropped(con, "export_records", "cast(record as varchar)")


def build(con: duckdb.DuckDBPyConnection, delivery: Delivery | None, user_id: int) -> None:
    """Replace raw.plays_export with a delivery's records, or with no rows when there is none.

    Either way the table comes from the same statement, so its columns are the same.
    """
    con.execute(
        """
        create or replace temp table export_records (
            source_file varchar,
            position integer,
            record json
        )
        """
    )
    if delivery is not None:
        read(con, delivery)
    con.execute(
        """
        create or replace table raw.plays_export as
        select
            cast(? as integer) as user_id,
            cast(? as date) as delivery_date,
            position,
            try_cast(record ->> 'ts' as timestamptz) as ts,
            record ->> 'spotify_track_uri' as track_uri,
            record,
            source_file,
            now() as loaded_at
        from export_records
        order by
            source_file,
            position
        """,
        [user_id, delivery.delivered.isoformat() if delivery else None],
    )


def nulls_by_field(con: duckdb.DuckDBPyConnection) -> list[tuple[str, int]]:
    """Every field a record has, with the rows where it is null or not there at all.

    The fields come in the order they are first met, reading the files in order: for an
    export whose records all have the same fields, the order a record has them in.

    One file at a time, and the files' counts added up. Unpacking every record's fields
    in one statement takes gigabytes of memory for a whole export.
    """
    (rows,) = con.execute("select count(*) from raw.plays_export").fetchone()
    files = con.execute(
        "select distinct source_file from raw.plays_export order by source_file"
    ).fetchall()
    filled: dict[str, int] = {}
    first_met: dict[str, tuple[int, int, int]] = {}
    for number, (source_file,) in enumerate(files):
        fields = con.execute(
            """
            with fields as (
                select
                    plays.position,
                    field.key as name,
                    field.id as place,
                    field.type as kind
                from raw.plays_export as plays,
                    json_each(plays.record) as field
                where plays.source_file = ?
            )
            select
                name,
                min(position) as first_position,
                arg_min(place, (position, place)) as first_place,
                count(distinct position) filter (where kind <> 'NULL') as filled
            from fields
            group by name
            """,
            [source_file],
        ).fetchall()
        for name, position, place, records in fields:
            filled[name] = filled.get(name, 0) + records
            # The smallest wins: the first file that has the field, then the first
            # record in it, then the field's place in that record.
            met = (number, position, place)
            first_met[name] = min(met, first_met.get(name, met))
    return [(name, rows - filled[name]) for name in sorted(first_met, key=first_met.get)]


def profile(con: duckdb.DuckDBPyConnection, delivery: Delivery | None) -> Profile:
    """The export's counts, date range and profile, worked out on the new table.

    A row's kind is read off its URIs. A track has a track URI and no other. A podcast
    episode has an episode URI and no other. An audiobook chapter has one of the two
    audiobook URIs and neither of the others. Anything else is counted as other, so the
    profile shows whether the fields are filled the way their names suggest.
    """
    if delivery is None:
        return Profile(None, 0, 0, None, None, 0, 0, 0, 0, 0, 0, [])
    rows, first, last, no_ts, tracks, podcasts, audiobooks = con.execute(
        f"""
        with kinds as (
            select
                ts,
                track_uri is not null as track,
                record ->> 'spotify_episode_uri' is not null as episode,
                coalesce(
                    record ->> 'audiobook_uri',
                    record ->> 'audiobook_chapter_uri'
                ) is not null as audiobook
            from raw.plays_export
        )
        select
            count(*) as plays_rows,
            strftime(min(ts), '{TS}') as first_ts,
            strftime(max(ts), '{TS}') as last_ts,
            count(*) filter (where ts is null) as no_ts,
            count(*) filter (where track and not episode and not audiobook) as tracks,
            count(*) filter (where episode and not track and not audiobook) as podcasts,
            count(*) filter (where audiobook and not track and not episode) as audiobooks
        from kinds
        """
    ).fetchone()
    # A record written twice, every field the same: the rows beyond the first of each.
    (duplicates,) = con.execute(
        """
        with records as (
            select
                count(*) as copies
            from raw.plays_export
            group by cast(record as varchar)
        )
        select
            coalesce(sum(copies - 1), 0)
        from records
        """
    ).fetchone()
    # The same for a `ts` and a track URI alone, which is as near as the export comes to
    # a key for a play. Only rows that have both: two podcast episodes in one second, or
    # two records with no `ts`, repeat nothing.
    (repeated,) = con.execute(
        """
        with plays as (
            select
                count(*) as copies
            from raw.plays_export
            where ts is not null
                and track_uri is not null
            group by
                ts,
                track_uri
        )
        select
            coalesce(sum(copies - 1), 0)
        from plays
        """
    ).fetchone()
    return Profile(
        delivered_on=delivery.delivered,
        files=len(delivery.files),
        rows=rows,
        first_ts=first,
        last_ts=last,
        no_ts=no_ts,
        tracks=tracks,
        podcasts=podcasts,
        audiobooks=audiobooks,
        duplicates=int(duplicates),
        repeated=int(repeated),
        nulls=nulls_by_field(con),
    )


def report(found: Profile) -> list[str]:
    """The export's lines of the load's report, which come after the API's."""
    if found.delivered_on is None:
        return [NO_EXPORT_LINE]
    date_range = f"{found.first_ts} to {found.last_ts}" if found.first_ts else "no rows with a ts"
    other = found.rows - found.tracks - found.podcasts - found.audiobooks
    share = f"{100 * found.podcasts / found.rows:.1f}%" if found.rows else "no rows"
    lines = [
        f"Export files read: {found.files}, delivered {found.delivered_on:%Y-%m-%d}",
        f"Rows in raw.plays_export: {found.rows}",
        f"Export date range (UTC): {date_range}",
        f"Export rows with no ts: {found.no_ts}",
        f"Export rows by kind: {found.tracks} tracks, {found.podcasts} podcast episodes, "
        f"{found.audiobooks} audiobook chapters, {other} other",
        f"Export podcast share: {share}",
        f"Export exact duplicates: {found.duplicates}",
        f"Export rows repeating a ts and track URI: {found.repeated}",
        f"Export nulls by field: {len(found.nulls)} fields",
    ]
    return lines + [f"  {field}: {nulls}" for field, nulls in found.nulls]
