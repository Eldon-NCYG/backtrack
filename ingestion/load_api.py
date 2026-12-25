"""Load the raw zone into the warehouse: `make load`.

It reads one raw zone folder and rebuilds four tables in a DuckDB file, in the schema `raw`:

- raw.plays_api: one row for every play in every saved response. The sync keeps no cursor
  (ADR 0006), so a play is in each response until 50 newer plays push it out. Every copy
  is kept here, with the file it came from, and stg_plays removes the repeats (ADR 0021).
- raw.playlists_api: one row for every saved playlist answer (ADR 0008).
- raw.plays_export: one row for every record of the newest delivery of the export (ADR
  0003). Its code is in ingestion/export/load_export.py, which this file calls: the export has
  no entry point of its own.
- raw.tracks: one row for every answer the track lookups have saved (`make enrich`). Its
  code is in ingestion/lookups/load_tracks.py, which this file calls too.

Which raw zone it reads:

- fake: data/fake/raw into data/fake/listening.duckdb, when RAW_ROOT is not set (a fresh
  clone has no .env) or when FAKE=1 (`make load FAKE=1`). No AWS client is ever made.
- real: RAW_ROOT into WAREHOUSE, both inside data/ and neither in data/fake, so fake and
  real plays never meet.

The real plays are in the S3 bucket, where the sync lands them. RAW_ROOT is this laptop's
copy of the bucket's API files and of the export's (ADR 0022), and a real load tops it up
first:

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

Python finds the files and reads their names. DuckDB reads the files and unpacks them, in
the same JSON SQL that staging uses. All four tables are replaced in one transaction, so
a load that fails leaves them as they were, and a second run gives the same rows apart
from loaded_at.

A failure is one line and a non-zero exit, never a traceback.
"""

import contextlib
import functools
import os
import re
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    LoginRefreshRequired,
    LoginTokenLoadError,
    MissingDependencyException,
    NoCredentialsError,
    ProfileNotFound,
)

from ingestion.api.sync_recently_played import (
    DATA_ZONE,
    FAKE_ZONE,
    MAX_BYTES,
    PAGE_SIZE,
    REPO_FAKE_ZONE,
    s3_client,
    short,
)
from ingestion.fake_api import FAKE_RAW_ROOT
from ingestion.raw_zone import PLAYLIST_DIR, S3_ROOT, SOURCE_DIR, TRACK_DIR

if TYPE_CHECKING:
    # For the annotations only. At run time the export's loader and the lookups' import
    # this file, so this file imports them inside the functions that call them.
    from ingestion.export.load_export import Profile
    from ingestion.lookups.load_tracks import Counted

FAKE_WAREHOUSE = FAKE_ZONE / "listening.duckdb"
MAX_USER_ID = 2**31 - 1

# The names ingestion/raw_zone.py gives the files: the fetch time, then for a playlist
# answer the playlist's ID.
STAMP = "%Y%m%dT%H%M%SZ"
PLAYS_NAME = re.compile(r"(\d{8}T\d{6}Z)\.json")
PLAYLIST_NAME = re.compile(r"(\d{8}T\d{6}Z)_([A-Za-z0-9]+)\.json")
# The two folders the loader reads, each with the names its files must have.
READ_FOLDERS = ((SOURCE_DIR, PLAYS_NAME), (PLAYLIST_DIR, PLAYLIST_NAME))
DAY_FOLDER = "dt="

# Times are printed in UTC: played_at in Spotify's own format, fetch times to the second.
PLAYED = "%Y-%m-%dT%H:%M:%S.%gZ"
FETCHED = "%Y-%m-%dT%H:%M:%SZ"

# The part of the bucket the API's top-up lists: the folder the API's two folders share,
# not all of raw/. The export is under raw/ too, and far larger: its own top-up lists it
# (ingestion/export/load_export.py), with its own size cap.
API_PREFIX = (S3_ROOT / SOURCE_DIR.parent).as_posix() + "/"
KEY_ROOT = S3_ROOT.as_posix() + "/"

# What a real load prints first when it doesn't top up.
OFFLINE_LINE = "Top-up skipped (OFFLINE=1): loading the local copy as it is."
NO_BUCKET_LINE = "No RAW_BUCKET set: loading the local copy only."
# What the API's top-up prints when it has finished, with its three counts.
TOP_UP_LINE = "Top-up: {} files in the bucket, {} already here, {} fetched."

# The top-up's failures. None quotes AWS: its messages hold the bucket's name and the
# role's ARN, and both hold the account ID.
OUTSIDE_LAYOUT = "The bucket holds a key outside the raw zone's layout. Nothing was fetched."
NOT_A_FETCH = "The bucket holds a .json file not named for the fetch it holds. Nothing was fetched."
TOO_BIG = f"A file in the bucket is over {MAX_BYTES // (1024 * 1024)} MB. Nothing was fetched."
WRONG_SIZE = "A download was not the size the bucket listed. Run `make load` again."
NO_AWSCRT = "boto3 can't read the `aws login` sign-in without the awscrt package. Run `make setup`."
# Each of the next three is in two parts. The first part is shared with the export's
# uploader (ingestion/export/upload_export.py), which ends the line in its own words.
SIGNED_OUT = (
    "The AWS sign-in has expired or is missing. Run `aws login --profile backtrack-admin`, "
)
SIGN_IN = f"{SIGNED_OUT}then `make load` again. `make load OFFLINE=1` loads the copy already here."
NOT_SET_UP = "names a profile that isn't set up on this machine. See docs/runbooks/aws-setup.md."
NO_PROFILE = f"AWS_PROFILE {NOT_SET_UP}"
OR_OFFLINE = ", or run `make load OFFLINE=1` to load the copy already here."
# What S3 and STS each call a sign-in that has run out.
EXPIRED_CODES = ("ExpiredToken", "ExpiredTokenException")

# Two of the load's own failures, which the export's loader gives in the same words.
OTHER_FILES = (
    "DuckDB read other files than the ones found: a file went missing during the load, or "
    "RAW_ROOT has a glob character such as * or ?."
)
NOT_JSON = "is not valid JSON."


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
class Listed:
    key: str  # its name in the bucket
    size: int  # in bytes, as the bucket lists it
    path: Path  # its place on this machine, under RAW_ROOT


@dataclass(frozen=True)
class Part:
    """One part of the bucket a top-up copies down: the API's files, or the export's."""

    prefix: str  # the keys it lists
    place: Callable[[Path, str], Path | None]  # where a key belongs here, or None to pass it over
    max_bytes: int  # the most one file may be
    too_big: str  # the line for a file over that
    line: str  # what it prints when it has finished, with its three counts
    # The file that marks a folder's copy as incomplete while one of its files, at this
    # place here, is still to come. None for a file whose folder is never marked, and
    # None for a part that marks nothing: the API's.
    mark: Callable[[Path, Path], Path | None] | None = None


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


def read_flag(name: str) -> bool:
    """A switch given on the command line, such as FAKE=1: on at 1, off when empty."""
    value = os.environ.get(name, "").strip()
    if value not in ("", "1"):
        raise LoadError(f"{name} must be 1 or left empty.")
    return bool(value)


def choose_zone() -> Zone:
    """Fake when FAKE=1 or RAW_ROOT is not set, real otherwise. .env decides (make loads it)."""
    fake = read_flag("FAKE")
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


def read_offline() -> bool:
    return read_flag("OFFLINE")


def require_aws(name: str, otherwise: str = OR_OFFLINE) -> str:
    """A setting a call to AWS needs. Its value is never printed.

    `otherwise` ends the line: for the top-up, how to load without the bucket.
    """
    value = os.environ.get(name, "").strip()
    if not value:
        raise LoadError(
            f"{name} is not set. Fill it in .env (see docs/runbooks/aws-setup.md){otherwise}"
        )
    return value


@contextlib.contextmanager
def aws_errors(
    doing: str = "read the bucket", sign_in: str = SIGN_IN, no_profile: str = NO_PROFILE
):
    """Turn what boto3 raises into one line that says what to do, never AWS's own text.

    The top-up uses it as it is. The export's uploader gives its own words for what it
    was doing, and for a sign-in or a profile that is missing.
    """
    try:
        yield
    except MissingDependencyException:
        raise LoadError(NO_AWSCRT) from None
    except (LoginRefreshRequired, LoginTokenLoadError, NoCredentialsError):
        # The `aws login` session behind the profile ran out, or was never started.
        raise LoadError(sign_in) from None
    except ProfileNotFound:
        raise LoadError(no_profile) from None
    except ClientError as problem:
        # AWS answered with an error. Only its short code, such as AccessDenied.
        code = str(problem.response.get("Error", {}).get("Code", ""))
        if code in EXPIRED_CODES:
            raise LoadError(sign_in) from None
        raise LoadError(f"Could not {doing} ({short(code)}).") from None
    except BotoCoreError as problem:
        # No answer, or a download that stopped part-way. Only the kind of error.
        raise LoadError(f"Could not {doing} ({type(problem).__name__}).") from None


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


def inside(raw_root: Path, key: str, prefix: str) -> Path | None:
    """Where a key under one prefix of the bucket belongs under RAW_ROOT: the key minus `raw/`.

    None for a key no loader has a use for: a folder marker, or a file that isn't .json.
    A key that would land anywhere but inside RAW_ROOT stops the load. The key is never
    printed: it is a file's name. Nothing but a LoadError comes out of here. Both
    top-ups place their keys with it, the API's and the export's.
    """
    # Only what was asked for. The listing's Prefix is not the only thing keeping the
    # rest of raw/ out.
    if not key.startswith(prefix):
        raise LoadError(OUTSIDE_LAYOUT)
    if key.endswith("/") or not key.endswith(".json"):
        return None
    parts = key.removeprefix(KEY_ROOT).split("/")
    # A control character, such as a NUL, is in no name the sync gives, and a path can't
    # be made of one.
    control = any(ord(ch) < 32 or ord(ch) == 127 for ch in key)
    if control or "\\" in key or any(part in ("", ".", "..") for part in parts):
        raise LoadError(OUTSIDE_LAYOUT)
    path = raw_root.joinpath(*parts)
    try:
        # A link inside RAW_ROOT could still lead a well-formed key out of it.
        stays_inside = path.resolve().is_relative_to(raw_root.resolve())
    except (ValueError, OSError, RuntimeError):
        # A place that can't be followed to its end, such as a link that loops.
        stays_inside = False
    if not stays_inside:
        raise LoadError(OUTSIDE_LAYOUT)
    return path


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


def list_bucket(client, bucket: str, raw_root: Path, part: Part) -> list[Listed]:
    """Every .json file the bucket holds in one part, each with its place here.

    The whole listing is read and checked before anything is downloaded, so a key that
    is refused, or a file over the part's size cap, stops the load with nothing written.
    """
    with aws_errors():
        pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=part.prefix)
        objects = [
            (each["Key"], each["Size"]) for page in pages for each in page.get("Contents", [])
        ]
    listed = []
    for key, size in objects:
        path = part.place(raw_root, key)
        if path is None:
            continue
        if size > part.max_bytes:
            raise LoadError(part.too_big)
        listed.append(Listed(key, size, path))
    return listed


def save(path: Path, data: bytes) -> None:
    """Write one downloaded file under a .partial name, then rename it into place.

    A write that stops part-way leaves no broken .json: `find` never reads a .partial.
    """
    partial = path.with_name(f"{path.name}.{os.getpid()}.partial")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        partial.write_bytes(data)
        os.replace(partial, path)
    except OSError as problem:
        raise LoadError(
            f"Could not save a file from the bucket ({type(problem).__name__})."
        ) from None
    finally:
        # Clearing up must not hide the real failure, or turn a good save into a bad one.
        with contextlib.suppress(OSError):
            partial.unlink()


def fetch(client, bucket: str, wanted: Listed) -> None:
    """Download one object to its place, with GetObject and nothing else.

    boto3's own file download asks HeadObject first, which the read role isn't written for.
    """
    with aws_errors():
        answer = client.get_object(Bucket=bucket, Key=wanted.key)
        # closing(), not `with answer["Body"] as body`: that hands back the stream
        # underneath, which skips botocore's length check and raises errors that aren't
        # botocore's, so a download that stopped part-way would miss its line.
        with contextlib.closing(answer["Body"]) as body:
            data = body.read()
    if len(data) != wanted.size:
        raise LoadError(WRONG_SIZE)
    save(wanted.path, data)


def set_mark(mark: Path) -> None:
    """Leave the file that says a folder's copy is incomplete, making the folder if need be."""
    try:
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.touch()
    except OSError as problem:
        raise LoadError(
            f"Could not mark a copy as incomplete ({type(problem).__name__})."
        ) from None


def clear_mark(mark: Path) -> None:
    """Take the mark off a folder whose copy is whole. No mark there is no failure."""
    try:
        mark.unlink(missing_ok=True)
    except OSError as problem:
        raise LoadError(
            f"Could not take the mark off a copy that is whole ({type(problem).__name__})."
        ) from None


def copy_down(client, bucket: str, raw_root: Path, part: Part) -> str:
    """Fetch one part's files that aren't in RAW_ROOT yet. Returns the line to print.

    A file here with the listed size is left alone. One that is missing, or here with
    another size, is fetched: the bucket is write-once (ADR 0012), so its copy is the true
    one. Nothing of the bucket's here is ever deleted, and a file the bucket doesn't list
    isn't touched.

    A part may mark a folder while files of it are still to come: the export's marks a
    delivery, whose files are no use until all of them are here. The mark is a file in
    that folder. Every folder with a file to come is marked before anything is fetched,
    and a mark goes once the last of its folder's files is here, so a top-up that stops
    in between leaves it behind, and the load refuses the folder. The API's part marks
    nothing.
    """
    listed = list_bucket(client, bucket, raw_root, part)
    missing = [
        each
        for each in listed
        if not (each.path.is_file() and each.path.stat().st_size == each.size)
    ]
    marks = {each.key: part.mark(raw_root, each.path) for each in listed} if part.mark else {}
    # How many files each mark is still waiting for.
    waiting = Counter(marks[each.key] for each in missing if marks.get(each.key))
    # A copy that is whole carries no mark, whatever an earlier run left on it.
    for mark in dict.fromkeys(marks.values()):
        if mark is not None and mark not in waiting:
            clear_mark(mark)
    # Every folder with a file still to come is marked before the first download, so a
    # top-up that stops anywhere leaves none of them looking whole.
    for mark in waiting:
        set_mark(mark)
    for each in missing:
        fetch(client, bucket, each)
        mark = marks.get(each.key)
        if mark is not None:
            waiting[mark] -= 1
            if not waiting[mark]:
                clear_mark(mark)
    return part.line.format(len(listed), len(listed) - len(missing), len(missing))


def top_up(zone: Zone, say: Callable[[str], None]) -> None:
    """Bring a real zone's RAW_ROOT up to date with the bucket, unless told not to.

    Two parts are copied down through one client: the API's files, then the export's.
    Each line is said as soon as there is one: what a part fetched, or why nothing was.
    So a line shows even if what comes after it fails. The fake zone has no bucket, and
    nothing is said for it.
    """
    # Imported here, not at the top: the export's loader is built on this file's helpers.
    from ingestion.export import load_export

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


def load(zone: Zone) -> "tuple[Summary, Profile, Counted]":
    """Rebuild the four raw tables from the zone's files, in one transaction.

    Returns the API's summary, the export's profile and the track answers' count.
    """
    # Imported here, as in `top_up`.
    from ingestion.export import load_export
    from ingestion.lookups import load_tracks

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
    # Imported here, as in `top_up`.
    from ingestion.export import load_export
    from ingestion.lookups import load_tracks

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
    # `python -m` runs this file under the name __main__, and the export's loader imports
    # it as ingestion.load_api: two copies, each with a LoadError of its own. So the copy
    # everything else imports is the one that runs, and a failure it raises is one it catches.
    from ingestion.load_api import main as run

    run()
