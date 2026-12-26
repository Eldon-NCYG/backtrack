"""The bucket, from my laptop: what a call to AWS needs first, and the copy-down (ADR 0022).

RAW_ROOT is this laptop's copy of the bucket's files. `copy_down` brings one part of the
bucket into it: the files that aren't here yet, or are here with another size. It asks
S3 for two things only, a listing and an object, which is all the read role allows, and
it never deletes. A source says which part is its own with a `Part`: the keys to list,
where a key belongs here, and the most one file may be. `make load` copies the parts
down in turn (ingestion/load.py).

`require_aws` and `aws_errors` are what a call to AWS from this laptop starts with: a
setting that must be there, and boto3's errors turned into one line that never quotes
AWS. The export's uploader uses both, with its own words.

The sync doesn't use this file: it runs in AWS, and writes to the bucket by itself.
"""

import contextlib
import os
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    LoginRefreshRequired,
    LoginTokenLoadError,
    MissingDependencyException,
    NoCredentialsError,
    ProfileNotFound,
)

from ingestion.api.sync_recently_played import short
from ingestion.raw_zone import S3_ROOT
from ingestion.zones import LoadError, read_flag

# What every key of the raw zone starts with in the bucket.
KEY_ROOT = S3_ROOT.as_posix() + "/"

# The top-up's failures. None quotes AWS: its messages hold the bucket's name and the
# role's ARN, and both hold the account ID.
OUTSIDE_LAYOUT = "The bucket holds a key outside the raw zone's layout. Nothing was fetched."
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
