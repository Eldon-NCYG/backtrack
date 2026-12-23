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

A raw zone never holds `ip_addr`: the uploader drops it before anything lands. The loader
checks all the same. A file that holds the text, in a field's name or in a value, in
capitals or not, stops the load, and so does a file that is not a JSON array of objects.
The transaction is then rolled back, so all three tables are what they were.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from pathlib import Path

import duckdb

from ingestion import load_api, upload_export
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
    like a delivery that isn't one, or a .json file in a delivery's folder that isn't
    named as an audio file. Fetched, it would stop every later load until it was deleted
    by hand. The key is never printed.
    """
    path = load_api.inside(raw_root, key, EXPORT_PREFIX)
    if path is None:
        return None
    parts = key.removeprefix(load_api.KEY_ROOT).split("/")
    depth = len(EXPORT_DIR.parts)
    in_a_folder = len(parts) > depth + 1
    if load_api.folded(Path(*parts[:depth])) != load_api.folded(EXPORT_DIR) or not in_a_folder:
        return path
    if not named_like_a_delivery(parts[depth]):
        return path
    if delivery_named(parts[depth]) is None:
        raise load_api.LoadError(NOT_AN_AUDIO_FILE)
    directly_inside = len(parts) == depth + 2
    if directly_inside and not upload_export.AUDIO_NAME.fullmatch(parts[-1]):
        raise load_api.LoadError(NOT_AN_AUDIO_FILE)
    return path


# What the top-up copies down for the export, beside the API's files.
EXPORT_FILES = load_api.Part(
    prefix=EXPORT_PREFIX,
    place=place,
    max_bytes=MAX_BYTES,
    too_big=TOO_BIG,
    line=TOP_UP_LINE,
)


def find(raw_root: Path) -> Delivery | None:
    """The newest delivery in a raw zone, with its audio files. None if there is none yet.

    A delivery is a folder, directly inside the export's folder, named for the day it was
    delivered. Only the newest is read, and never the one before it: a newest delivery
    with no audio file stops the load, so an older one can't be loaded in its place
    without a word. A folder named like a delivery for no real day stops the load too,
    and so does a .json file not named as an audio file. Nothing is skipped. A `.partial`
    file, left by a download that stopped, or a file that isn't .json, doesn't count.
    """
    folder = raw_root / EXPORT_DIR
    if not folder.is_dir():
        return None
    deliveries = {}
    for inside in sorted(folder.iterdir()):
        if not inside.is_dir() or not named_like_a_delivery(inside.name):
            continue
        delivered = delivery_named(inside.name)
        if delivered is None:
            raise load_api.LoadError(
                f"{inside.relative_to(raw_root).as_posix()} is not named for the day an "
                "export was delivered."
            )
        deliveries[delivered] = inside
    if not deliveries:
        return None
    delivered = max(deliveries)
    files = []
    for path in sorted(deliveries[delivered].glob("*.json")):
        if not path.is_file():
            continue
        source_file = path.relative_to(raw_root).as_posix()
        if not upload_export.AUDIO_NAME.fullmatch(path.name):
            raise load_api.LoadError(f"{source_file} is not named as an audio file of the export.")
        files.append(ExportFile(path, source_file))
    if not files:
        raise load_api.LoadError(
            f"{deliveries[delivered].relative_to(raw_root).as_posix()} holds no audio file "
            "of the export."
        )
    return Delivery(delivered, files)


def refuse_dropped(con: duckdb.DuckDBPyConnection, table: str, text: str) -> None:
    """Stop at the first file whose text holds `ip_addr`, in capitals or not."""
    bad = load_api.first_file_where(
        con, table, f"contains(lower({text}), '{upload_export.DROPPED}')"
    )
    if bad:
        raise load_api.LoadError(f"{bad} {HOLDS_DROPPED}")


def read(con: duckdb.DuckDBPyConnection, delivery: Delivery) -> None:
    """Add a delivery's records to the temporary table export_records, one row a record.

    Each file is read whole, by the loader's own function, and checked before a record is
    taken from it: it is JSON, it is an array, and its text holds no `ip_addr`. Then the
    records are unpacked and checked again: each is an object, and none holds `ip_addr`
    once DuckDB has read it, which undoes a name written with an escape.
    """
    # The loader's function asks for a fetch time, and an export's file has none. The
    # delivery's day stands in. It only puts the files in order, and is never stored.
    day = datetime.combine(delivery.delivered, time(), tzinfo=UTC)
    files = [load_api.RawFile(each.path, each.source_file, day, None) for each in delivery.files]
    load_api.read_files(con, files, "export_files")
    load_api.check_json(
        con, "export_files", "json_type(content) = 'ARRAY'", upload_export.NOT_AN_ARRAY
    )
    refuse_dropped(con, "export_files", "content")
    # One file at a time. A file is thousands of records in one piece of text, and
    # unpacking a whole export's files in one statement takes gigabytes of memory.
    for each in delivery.files:
        con.execute(
            """
            insert into export_records
            with listed as (
                select
                    source_file,
                    cast(json_extract(content, '$') as json[]) as records
                from export_files
                where source_file = ?
            ),
            unpacked as (
                select
                    source_file,
                    generate_subscripts(records, 1) - 1 as position,
                    unnest(records) as record
                from listed
            )
            select
                source_file,
                cast(position as integer) as position,
                record
            from unpacked
            """,
            [each.source_file],
        )
    # The files' text has been unpacked, and an export is hundreds of megabytes of it.
    con.execute("drop table export_files")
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
    """
    return con.execute(
        """
        with fields as (
            select
                plays.source_file,
                plays.position,
                field.key as name,
                field.id as place,
                field.type as kind
            from raw.plays_export as plays,
                json_each(plays.record) as field
        ),
        counted as (
            select
                name,
                min((source_file, position, place)) as first_met,
                count(distinct (source_file, position)) filter (where kind <> 'NULL') as filled
            from fields
            group by name
        ),
        total as (
            select
                count(*) as plays_rows
            from raw.plays_export
        )
        select
            counted.name,
            total.plays_rows - counted.filled as nulls
        from counted
        cross join total
        order by counted.first_met
        """
    ).fetchall()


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
    # a key for a play.
    (repeated,) = con.execute(
        """
        with plays as (
            select
                count(*) as copies
            from raw.plays_export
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
