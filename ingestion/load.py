"""Load the raw zone into the warehouse: `make load`.

It reads one raw zone folder and rebuilds five tables in a DuckDB file, in the schema
`raw`. Each source's part of the load is in that source's folder, and this file calls
them in turn: none has an entry point of its own.

- raw.plays_api: one row for every play in every saved response, raw.responses_api: one
  row for every saved response, an empty one included, and raw.playlists_api: one row for
  every saved playlist answer. Their code is in ingestion/api/load_api.py.
- raw.plays_export: one row for every record of the newest delivery of the export (ADR
  0003). Its code is in ingestion/export/load_export.py.
- raw.tracks: one row for every answer the track lookups have saved (`make enrich`). Its
  code is in ingestion/lookups/load_tracks.py.

Which raw zone it reads (ingestion/zones.py):

- fake: data/fake/raw into data/fake/listening.duckdb, when RAW_ROOT is not set (a fresh
  clone has no .env) or when FAKE=1 (`make load FAKE=1`). No AWS client is ever made.
- real: RAW_ROOT into WAREHOUSE, both inside data/ and neither in data/fake, so fake and
  real plays never meet.

The real plays are in the S3 bucket, where the sync lands them. RAW_ROOT is this laptop's
copy of the bucket's API files and of the export's (ADR 0022), and a real load tops it up
first (ingestion/raw_bucket.py):

- RAW_BUCKET set: the bucket's files that aren't in RAW_ROOT yet, or are here with another
  size, are downloaded to their places. Then the folder is loaded as before. It asks S3
  for two things only, a listing and an object, which is all the read role allows. It
  never deletes: a file only on this laptop stays, and loads. The API's files are topped
  up first, then the export's, each with its own size cap and its own line.
- RAW_BUCKET empty, or OFFLINE=1 (`make load OFFLINE=1`): no top-up and no AWS client. The
  copy already here is loaded, and the first line printed says so.

Both top-ups run before the warehouse is opened, so one that fails leaves the tables as
they were. Files it had already fetched stay, and the next run finds them here. A
delivery of the export that was only part copied is marked, and no load reads it until
a top-up has finished it (ingestion/export/load_export.py). The track lookups' answers are on
this laptop only (ADR 0031), so no top-up lists or fetches them.

Python finds the files and reads their names (ingestion/raw_files.py). DuckDB reads the
files and unpacks them, in the same JSON SQL that staging uses. All five tables are
replaced in one transaction, so a load that fails leaves them as they were, and a second
run gives the same rows apart from loaded_at.

A failure is one line and a non-zero exit, never a traceback.
"""

import contextlib
import functools
import os
import sys
from collections.abc import Callable
from pathlib import Path

import duckdb

from ingestion.api.load_api import (
    API_FILES,
    PLAYLIST_NAME,
    PLAYS_NAME,
    Summary,
    build_playlists,
    build_plays,
    build_responses,
    summarise,
)
from ingestion.api.sync_recently_played import s3_client
from ingestion.export import load_export
from ingestion.export.load_export import Profile
from ingestion.lookups import load_tracks
from ingestion.lookups.load_tracks import Counted
from ingestion.raw_bucket import aws_errors, copy_down, read_offline, require_aws
from ingestion.raw_files import check_json, find, read_files
from ingestion.raw_zone import PLAYLIST_DIR, SOURCE_DIR
from ingestion.zones import FAKE_RAW_ROOT, LoadError, Zone, choose_zone

# What a real load prints first when it doesn't top up.
OFFLINE_LINE = "Top-up skipped (OFFLINE=1): loading the local copy as it is."
NO_BUCKET_LINE = "No RAW_BUCKET set: loading the local copy only."


def top_up(zone: Zone, say: Callable[[str], None]) -> None:
    """Bring a real zone's RAW_ROOT up to date with the bucket, unless told not to.

    Two parts are copied down through one client: the API's files, then the export's.
    Each line is said as soon as there is one: what a part fetched, or why nothing was.
    So a line shows even if what comes after it fails. The fake zone has no bucket, and
    nothing is said for it.
    """
    offline = read_offline()
    if zone.name == "fake":
        return
    if offline:
        say(OFFLINE_LINE)
        return
    bucket = os.environ.get("RAW_BUCKET", "").strip()
    if not bucket:
        say(NO_BUCKET_LINE)
        return
    region = require_aws("AWS_REGION")
    # boto3 reads AWS_PROFILE itself. It must be set, so the load can never fall back to
    # another account's default sign-in.
    require_aws("AWS_PROFILE")
    with aws_errors():
        # Inside the handler: a profile that isn't set up fails here, before any call.
        client = s3_client(region)
    for part in (API_FILES, load_export.EXPORT_FILES):
        say(copy_down(client, bucket, zone.raw_root, part))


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


def load(zone: Zone) -> "tuple[Summary, Profile, Counted]":
    """Rebuild the five raw tables from the zone's files, in one transaction.

    Returns the API's summary, the export's profile and the track answers' count.
    """
    plays = find(zone.raw_root, SOURCE_DIR, PLAYS_NAME)
    if not plays:
        if zone.name == "fake":
            raise LoadError(f"No fake plays files in {FAKE_RAW_ROOT}. Run `make fake` first.")
        raise LoadError(
            "No plays files in the raw zone RAW_ROOT names. To try the loader on fake data, "
            "run `make fake`, then `make load FAKE=1`."
        )
    playlists = find(zone.raw_root, PLAYLIST_DIR, PLAYLIST_NAME)
    # The export's newest delivery, or None when the zone holds none yet. Found before
    # the warehouse is opened, as the API's files are.
    delivery = load_export.find(zone.raw_root)
    # The track lookups' answers, found before the warehouse is opened too.
    answers = load_tracks.find(zone.raw_root)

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
            # From the same files, so an empty response has its row too.
            build_responses(con, zone.user_id)
            read_files(con, playlists, "playlist_files")
            check_json(
                con,
                "playlist_files",
                "json_type(content) = 'OBJECT'",
                "is not a JSON object.",
            )
            build_playlists(con, zone.user_id)
            # Last, so a file the export's loader refuses rolls the API's tables back too.
            load_export.build(con, delivery, zone.user_id)
            # And an answer the lookups' loader refuses rolls back all the others.
            load_tracks.build(con, answers)
            summary = summarise(con, len(plays))
            profile = load_export.profile(con, delivery)
            counted = load_tracks.count(con)
            con.execute("commit")
        except BaseException:
            # Clearing up must not hide what went wrong.
            with contextlib.suppress(duckdb.Error):
                con.execute("rollback")
            raise
    finally:
        con.close()
    return summary, profile, counted


def report(zone: Zone, summary: Summary) -> list[str]:
    if summary.first_played is None:
        date_range = "no plays"
    else:
        date_range = f"{summary.first_played} to {summary.last_played}"
    lines = [
        f"Loaded the {zone.name} raw zone into {zone.warehouse}",
        f"Plays files read: {summary.files} ({summary.empty} empty)",
        f"Rows in raw.responses_api: {summary.responses}",
        f"Fetched (UTC): {summary.first_fetched} to {summary.last_fetched}",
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
        # Each line is printed before the load starts, so it shows even if the load then fails.
        top_up(zone, functools.partial(print, flush=True))
        summary, profile, counted = load(zone)
        lines = report(zone, summary) + load_export.report(profile) + load_tracks.report(counted)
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
