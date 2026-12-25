"""Put the Spotify export in a raw zone, with `ip_addr` dropped: `make upload`.

The export is the download Spotify delivers: a folder of JSON files, each an array of
records, and every record carries the IP address it was played from. A raw zone never
holds that field. So each audio file is cleaned here, on my laptop, before anything
leaves it: `ip_addr` is taken off every record and nothing else changes.

    make upload              a dry run: reads, cleans, proves, prints, sends nothing
    make upload CONFIRM=1    the upload: one write-once PutObject per file
    make upload CHECK=1      reads the delivery's folder back and compares it

Which export, and where it lands:

- real: the files EXPORT_GLOB names (the audio files in data/export by default), into
  the S3 bucket, under the folder for the day EXPORT_DELIVERED gives. That date is typed,
  never guessed: there is no default. A date earlier than the newest play in the files
  stops the run, since the folder it names can't be renamed once it is written.
- fake: with FAKE=1, the fake download `make fake` wrote, under the generator's own fixed
  date, into the fake raw zone. No AWS client is ever made, and no setting can point a
  fake run anywhere else.

The two can't mix. A real run refuses files in data/fake, by the one rule for what the
fake zone is (`zones.in_fake_zone`), and a fake run refuses a link that leads out of it.

Only the audio files go up (ADR 0027). Video files, the PDF and anything else beside
them are left out and counted. A hidden file, one whose name starts with a dot, is left
out and not counted: a Mac puts its own in any folder it has shown.

Every run proves the cleaning before it does anything else, on every file: the cleaned
copy, parsed, is the original, parsed, minus `ip_addr`, and the bytes that would be sent
don't hold the text `ip_addr`, in capitals or not. One file that fails stops the whole
run before any AWS call. The bytes proved are the bytes sent: they are kept, not made a
second time.

The bucket is write-once (ADR 0012). Each file is one PutObject with If-None-Match, never
boto3's managed transfer, which becomes a multipart upload above 8 MB. S3 refuses a name
that is taken with a 412, and here that means "already there": it is counted and the run
goes on, so a run that stopped part-way is finished by running it again. What proves the
result is the check, not the exit code. The fake raw zone is write-once the same way.

The upload signs in with the profile UPLOAD_PROFILE names, which may only add objects
under the export's prefix. The check signs in with the read profile, AWS_PROFILE, as
`make load` does. Each is named to boto3 directly, so a run can't fall back to another
sign-in.

What it prints is for my terminal: file names, the row count and the date range. It
keeps no log and is never part of the sync's Lambda function, and a real run refuses to
start in CI. A failure is one line and a non-zero exit, never a traceback, and never
AWS's own words: those hold the bucket's name and the account ID.
"""

import contextlib
import functools
import glob
import json
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from ingestion import raw_bucket, zones
from ingestion.api.sync_recently_played import (
    DATA_ZONE,
    FAKE_ZONE,
    NOT_MY_LAPTOP,
    S3_ATTEMPTS,
    S3_CONNECT_SECONDS,
    S3_READ_SECONDS,
    show_where_on_my_laptop,
)
from ingestion.export import fake_export
from ingestion.raw_zone import S3_ROOT, export_path
from ingestion.zones import FAKE_RAW_ROOT

# The one field that never leaves the laptop.
DROPPED = "ip_addr"

# The files that go up, and the default place to find them.
AUDIO_GLOB = "Streaming_History_Audio_*.json"
DEFAULT_GLOB = f"data/export/{AUDIO_GLOB}"
# A name becomes part of an object's key, so only the plain characters Spotify uses are
# taken. A copy a browser made, such as `..._2030 (1).json`, is left out.
AUDIO_NAME = re.compile(r"Streaming_History_Audio_[A-Za-z0-9_-]+\.json")
VIDEO_NAME = re.compile(r"Streaming_History_Video_.*\.json")
DELIVERED_FORMAT = re.compile(r"\d{4}-\d{2}-\d{2}")

# Guards against a wrong EXPORT_GLOB. A real export is far inside all three.
MB = 1024 * 1024
GB = 1024 * MB
MAX_FILE_BYTES = 50 * MB
MAX_FILES = 200
MAX_TOTAL_BYTES = GB

# S3 Standard's list price for storage, in US dollars. An estimate: a region's own price
# is a little above or below it.
PRICE_PER_GB_MONTH = 0.025

NOT_AN_ARRAY = "is not a JSON array of objects."
NOT_HERE = (
    "The real export is read on my laptop only, never in CI or a Lambda function. "
    "`make upload FAKE=1` works anywhere."
)
NO_DATE = (
    "EXPORT_DELIVERED is not set. It is the day Spotify's email delivered the export: run "
    "`make upload EXPORT_DELIVERED=YYYY-MM-DD`, or `make upload FAKE=1` for the fake export."
)
BAD_DATE = "EXPORT_DELIVERED must be a real date written YYYY-MM-DD."
FUTURE_DATE = (
    "EXPORT_DELIVERED is a day that hasn't come yet. It is the day the export arrived."
)
# Neither date is in it: not the one typed, and not a play's.
TOO_EARLY = (
    "EXPORT_DELIVERED is earlier than the newest play in the files, and an export can't "
    "hold a play from after it arrived. Check the date, and its year. Nothing was uploaded."
)
# A `ts` is UTC and the delivery date is the day it was where I am, so the two can be a
# day apart with nothing wrong.
DELIVERED_SLACK = timedelta(days=1)
NO_AUDIO = (
    f"EXPORT_GLOB matches no audio file ({AUDIO_GLOB}). Copy the export's audio files into "
    "data/export/ first."
)
SAME_NAME = "EXPORT_GLOB matches two files with the same name. Nothing was read."
IN_FAKE = (
    "EXPORT_GLOB points into data/fake. The fake export can't go in the real bucket: run "
    "`make upload FAKE=1` for it."
)
OUTSIDE_DATA = (
    "EXPORT_GLOB must match files inside data/. Git ignores data/, so the export there "
    "can't be committed."
)
FAKE_LINKED = (
    "The fake export and the fake raw zone must be folders inside data/fake, not links "
    "out of it."
)
BOTH = "CONFIRM=1 and CHECK=1 can't go together. Upload first, then check."
WRONG_GLOB = "EXPORT_GLOB is probably wrong. Nothing was uploaded."
# The loader's line for a sign-in that ran out, ending in this run's own words.
SIGN_IN = f"{raw_bucket.SIGNED_OUT}then run this again."
CHECK_PASSED = (
    f"Check passed: every file is there, byte for byte as cleaned here, and none holds {DROPPED}."
)
CHECK_FAILED = "The raw zone's copy is not the cleaned export. The counts above say how."

# Prints one line on my terminal.
Say = Callable[[str], None]


class UploadError(Exception):
    """A run that stopped, with a reason short enough to print on one line."""


class CheckFailed(UploadError):
    """The check ran, and what the raw zone holds is not the cleaned export."""


class NotCopyable(Exception):
    """A file the uploader won't clean, with what is wrong with it. The caller names the file."""


class RepeatedField(Exception):
    """A record names one field twice."""


@dataclass(frozen=True)
class Source:
    kind: str  # "fake" or "real"
    files: list[Path]  # the audio files to upload, by name
    left_out: list[Path]  # what sits beside them and stays on the laptop
    delivered: date
    root: Path  # the raw zone's root: the fake raw zone, or `raw` inside the bucket


@dataclass(frozen=True)
class Cleaned:
    name: str  # the file's name, as Spotify sent it
    body: bytes  # the cleaned file: proved, and sent as it is
    rows: int
    no_ts: int  # rows with no `ts` to read
    first_ts: str | None
    last_ts: str | None


def today() -> date:
    """Today on this machine. A name of its own so tests can swap it."""
    return date.today()


def folder_of(root: Path, delivered: date) -> Path:
    """A delivery's folder under a raw zone's root. The layout itself is raw_zone's."""
    return export_path(root, delivered, "name").parent


def s3_for(profile: str, region: str):
    """An S3 client signed in with one named profile, retrying as the sync's does.

    The profile is named to boto3 here, not left to AWS_PROFILE. A profile named this way
    is the only place boto3 looks for a sign-in: keys in the environment are passed over.
    """
    config = Config(
        retries={"mode": "standard", "total_max_attempts": S3_ATTEMPTS},
        connect_timeout=S3_CONNECT_SECONDS,
        read_timeout=S3_READ_SECONDS,
    )
    return boto3.Session(profile_name=profile).client("s3", region_name=region, config=config)


def aws(setting: str, doing: str):
    """The loader's reading of what boto3 raises, in this run's words. Never AWS's own."""
    return raw_bucket.aws_errors(
        doing=doing, sign_in=SIGN_IN, no_profile=f"{setting} {raw_bucket.NOT_SET_UP}"
    )


class Folder:
    """A delivery's folder in a raw zone on this machine: the fake one."""

    def __init__(self, root: Path, delivered: date):
        self.folder = folder_of(root, delivered)
        self.where = f"{self.folder.as_posix()}/"

    def add(self, name: str, body: bytes) -> bool:
        """Save one file. False if the name was taken: it is left as it is."""
        path = self.folder / name
        if path.exists():
            return False
        # Written under another name first, then linked to its real one: a link refuses
        # a name that is taken, where a rename would replace it. As the sync's save does.
        partial = path.with_name(f"{path.name}.{os.getpid()}.partial")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            partial.write_bytes(body)
            os.link(partial, path)
        except FileExistsError:
            return False
        except OSError as problem:
            # Only the kind of failure: its text holds the full path on this machine.
            raise UploadError(f"Could not save a file ({type(problem).__name__}).") from None
        finally:
            with contextlib.suppress(OSError):
                partial.unlink()
        return True

    def sizes(self) -> dict[str, int]:
        """Every file in the folder, and below it, by its name from the folder."""
        return {
            path.relative_to(self.folder).as_posix(): path.stat().st_size
            for path in sorted(self.folder.rglob("*"))
            if path.is_file()
        }

    def read(self, name: str) -> bytes:
        return (self.folder / name).read_bytes()


class Bucket:
    """The same folder in the S3 raw zone, through one client.

    It asks S3 for three things only: to add an object, to list the folder, and to read
    an object. The upload role allows the first, the read role the other two.
    """

    def __init__(self, client, bucket: str, delivered: date, setting: str):
        self.client = client
        self.bucket = bucket
        self.root = S3_ROOT
        self.delivered = delivered
        self.setting = setting  # the setting that named the profile, for a failure's line
        self.where = f"{folder_of(S3_ROOT, delivered).as_posix()}/"

    def add(self, name: str, body: bytes) -> bool:
        """Upload one file. False if the name was taken: S3 leaves the object as it is.

        One PutObject with If-None-Match, so S3 refuses a taken name with a 412. That is
        "already there" whether or not boto3 had retried: either this run's own earlier
        try landed it, or an earlier run did. The check says whether it is the right file.
        """
        with aws(self.setting, "upload a file"):
            try:
                self.client.put_object(
                    Bucket=self.bucket,
                    Key=export_path(self.root, self.delivered, name).as_posix(),
                    Body=body,
                    ContentType="application/json",
                    IfNoneMatch="*",
                )
            except ClientError as problem:
                if problem.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 412:
                    return False
                raise
        return True

    def sizes(self) -> dict[str, int]:
        """Every object under the delivery's folder, by its key from the folder."""
        with aws(self.setting, "read the bucket"):
            pages = self.client.get_paginator("list_objects_v2").paginate(
                Bucket=self.bucket, Prefix=self.where
            )
            return {
                each["Key"].removeprefix(self.where): each["Size"]
                for page in pages
                for each in page.get("Contents", [])
            }

    def read(self, name: str) -> bytes:
        with aws(self.setting, "read the bucket"):
            answer = self.client.get_object(Bucket=self.bucket, Key=self.where + name)
            # closing(), as the copy-down does (`raw_bucket.fetch`): it keeps botocore's
            # own length check.
            with contextlib.closing(answer["Body"]) as body:
                return body.read()


def read_delivered() -> date:
    """The day Spotify delivered the export, from EXPORT_DELIVERED. Its value is never printed."""
    value = os.environ.get("EXPORT_DELIVERED", "").strip()
    if not value:
        raise UploadError(NO_DATE)
    try:
        # The shape is checked first: Python alone would also take 20310203 and week dates.
        delivered = date.fromisoformat(value) if DELIVERED_FORMAT.fullmatch(value) else None
    except ValueError:
        delivered = None
    if delivered is None:
        raise UploadError(BAD_DATE)
    if delivered > today():
        raise UploadError(FUTURE_DATE)
    return delivered


def find(pattern: str) -> tuple[list[Path], list[Path]]:
    """The audio files a pattern matches, and what is left out, each by name.

    Left out is every other file the pattern matched, and every other file in a folder
    it matched in: the video files, the PDF, anything else. A hidden file, such as the
    .DS_Store a Mac leaves, is not one of them: it is never uploaded and never counted.
    """
    matched = [Path(found) for found in glob.glob(pattern)]
    matched = [path for path in matched if path.is_file()]
    audio = sorted(
        (path for path in matched if AUDIO_NAME.fullmatch(path.name)), key=lambda path: path.name
    )
    if len({path.name for path in audio}) != len(audio):
        # They would be one object in the bucket.
        raise UploadError(SAME_NAME)
    beside = {
        path for folder in {path.parent for path in matched} for path in folder.iterdir()
    }
    left_out = sorted(
        path
        for path in beside | set(matched)
        if path.is_file() and not path.name.startswith(".")
    )
    return audio, [path for path in left_out if path not in audio]


def real_source() -> Source:
    """The real export: what EXPORT_GLOB matches, inside data/ and never in data/fake."""
    if any(name in os.environ for name in NOT_MY_LAPTOP):
        raise UploadError(NOT_HERE)
    delivered = read_delivered()
    files, left_out = find(os.environ.get("EXPORT_GLOB", "").strip() or DEFAULT_GLOB)
    if not files:
        raise UploadError(NO_AUDIO)
    for path in files:
        # The loader's rule for what the fake zone is. Where a link leads is what counts.
        if zones.in_fake_zone(path):
            raise UploadError(IN_FAKE)
        if not path.resolve().is_relative_to(DATA_ZONE.resolve()):
            # The setting itself is never printed: a mistyped one can be anything.
            raise UploadError(OUTSIDE_DATA)
    return Source("real", files, left_out, delivered, S3_ROOT)


def fake_source() -> Source:
    """The fake export: the fake download into the fake raw zone, and nowhere else.

    Nothing in the environment moves either place. A link on the way that leads out of
    data/fake stops the run: it could bring real records in, or send fake ones out.
    """
    delivered = fake_export.FAKE_DELIVERED
    places = (fake_export.FAKE_EXPORT_DIR, FAKE_RAW_ROOT, folder_of(FAKE_RAW_ROOT, delivered))
    if FAKE_ZONE.is_symlink() or not all(zones.in_fake_zone(place) for place in places):
        raise UploadError(FAKE_LINKED)
    download = fake_export.FAKE_EXPORT_DIR
    files, left_out = find(str(download / AUDIO_GLOB))
    if not files:
        raise UploadError(f"No fake export in {download}. Run `make fake` first.")
    if not all(zones.in_fake_zone(path) for path in files):
        raise UploadError(FAKE_LINKED)
    return Source("fake", files, left_out, delivered, FAKE_RAW_ROOT)


def guard(sizes: list[int]) -> None:
    """Stop a run that is too big to be an export: a wrong EXPORT_GLOB, most likely."""
    if len(sizes) > MAX_FILES:
        raise UploadError(f"More than {MAX_FILES} files match. {WRONG_GLOB}")
    if any(size > MAX_FILE_BYTES for size in sizes):
        raise UploadError(f"A file is over {MAX_FILE_BYTES // MB} MB. {WRONG_GLOB}")
    if sum(sizes) > MAX_TOTAL_BYTES:
        raise UploadError(f"The files are over {MAX_TOTAL_BYTES // GB} GB in all. {WRONG_GLOB}")


def no_repeats(pairs: list[tuple[str, object]]) -> dict:
    """One JSON object as a dict, unless it names a field twice.

    Python would keep the last of the two and drop the first without a word, and the
    cleaned copy would then be missing something the proof can't see.
    """
    record = dict(pairs)
    if len(record) != len(pairs):
        raise RepeatedField
    return record


def not_a_number(constant: str):
    """NaN and Infinity are not JSON. Python reads them, and would write them back."""
    raise ValueError(constant)


def read_records(raw: bytes) -> list[dict]:
    """A file's records, if it is a JSON array of objects that can be copied exactly."""
    try:
        records = json.loads(raw, object_pairs_hook=no_repeats, parse_constant=not_a_number)
    except RepeatedField:
        raise NotCopyable("holds a record with the same field twice.") from None
    except (ValueError, RecursionError):
        # Not JSON, or not text. A decoding error is a ValueError too.
        raise NotCopyable(NOT_AN_ARRAY) from None
    if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
        raise NotCopyable(NOT_AN_ARRAY)
    return records


def without_dropped(record: dict) -> dict:
    """One record with `ip_addr` taken off, and its other fields in the order they came."""
    return {field: value for field, value in record.items() if field != DROPPED}


def clean(raw: bytes) -> bytes:
    """A file's bytes with `ip_addr` taken off every record, and nothing else changed.

    The file is parsed and written back: the records in their order, each one's fields
    in their order, and text that isn't ASCII left as text, in UTF-8. It is written
    compactly, with nothing after the array.
    """
    kept = [without_dropped(record) for record in read_records(raw)]
    try:
        text = json.dumps(kept, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return text.encode("utf-8")
    except UnicodeEncodeError:
        # Half of a pair of \u escapes, which is no character at all.
        raise NotCopyable("holds text that is not valid Unicode.") from None
    except ValueError:
        # A number such as 1e400. Python reads it as infinity, which is not JSON to write.
        raise NotCopyable("holds a number too big to copy.") from None


def identical(one, other) -> bool:
    """True if two parsed JSON values are the same, to the type and the order of fields.

    Python's == is too kind for this: it calls 1, 1.0 and true equal, and two objects
    equal whatever order their fields are in.
    """
    if type(one) is not type(other):
        return False
    if isinstance(one, dict):
        return list(one) == list(other) and all(identical(one[key], other[key]) for key in one)
    if isinstance(one, list):
        return len(one) == len(other) and all(map(identical, one, other))
    return one == other


def prove(name: str, original: bytes, body: bytes) -> None:
    """Stop the run unless `body` is the original minus `ip_addr`, and nothing but.

    It doesn't trust the cleaner, and shares no code with it. It parses both files
    itself, takes `ip_addr` off the original's records in its own way, and compares. It
    refuses a record that names a field twice by itself, since Python would keep the last
    of the two and the comparison would never see the first. And it reads the bytes as
    they would be sent: the text `ip_addr` must be nowhere in them, as a field or inside
    a value, in capitals or not. The cleaner drops the exact field only, so a field named
    `IP_ADDR` is still in the cleaned copy, and it stops the run here.
    """
    if DROPPED.encode() in body.lower():
        how = "" if DROPPED.encode() in body else " in another letter case"
        raise UploadError(
            f"{name}: the cleaned copy still holds the text {DROPPED}{how}. Nothing was uploaded."
        )
    twice = []  # one entry for each field a record names again, in either file

    def each_field(pairs: list[tuple[str, object]]) -> dict:
        record = {}
        for field, value in pairs:
            if field in record:
                twice.append(None)
            record[field] = value
        return record

    try:
        records = json.loads(original, object_pairs_hook=each_field)
        if twice:
            raise UploadError(
                f"{name}: the original holds a record with the same field twice. "
                "Nothing was uploaded."
            )
        expected = []
        for record in records:
            fields = [field for field in record if field != DROPPED]
            expected.append({field: record[field] for field in fields})
        same = identical(expected, json.loads(body, object_pairs_hook=each_field)) and not twice
    except (ValueError, RecursionError, AttributeError, TypeError):
        same = False
    if not same:
        raise UploadError(
            f"{name}: the cleaned copy is not the original minus {DROPPED}. Nothing was uploaded."
        )


def measure(name: str, body: bytes) -> Cleaned:
    """Count a cleaned file's rows and read its date range, from the bytes that go up."""
    records = json.loads(body)
    stamps = [record.get("ts") for record in records]
    # `ts` is UTC in one fixed format, so the earliest and the latest sort as text.
    read = sorted(stamp for stamp in stamps if isinstance(stamp, str))
    return Cleaned(
        name=name,
        body=body,
        rows=len(records),
        no_ts=len(records) - len(read),
        first_ts=read[0] if read else None,
        last_ts=read[-1] if read else None,
    )


def not_before_the_plays(delivered: date, cleaned: list[Cleaned]) -> None:
    """Stop a run whose delivery date is earlier than the plays it would file under it.

    The delivery's folder is write-once, so a mistyped year would keep the whole export
    under the wrong date for good. The newest `ts` of each file is read as a day. One
    that can't be says nothing either way and is passed over: the dry run prints the
    date range to be read.
    """
    days = []
    for each in cleaned:
        with contextlib.suppress(ValueError):
            days.append(date.fromisoformat((each.last_ts or "")[:10]))
    if days and delivered < max(days) - DELIVERED_SLACK:
        raise UploadError(TOO_EARLY)


def prepare(source: Source) -> list[Cleaned]:
    """Read, clean and prove every file. Nothing is sent, and no AWS client exists yet.

    The sizes are checked before a file is opened, and again once the files are cleaned.
    Last, the delivery date is checked against the plays, before anything is printed.
    """
    guard([path.stat().st_size for path in source.files])
    cleaned = []
    for path in source.files:
        original = path.read_bytes()
        try:
            body = clean(original)
        except NotCopyable as problem:
            raise UploadError(f"{path.name} {problem} Nothing was uploaded.") from None
        prove(path.name, original, body)
        cleaned.append(measure(path.name, body))
    guard([len(each.body) for each in cleaned])
    not_before_the_plays(source.delivered, cleaned)
    return cleaned


def cost(size: int) -> str:
    """What storing this many bytes costs a month, as the dry run words it."""
    dollars = size / GB * PRICE_PER_GB_MONTH
    amount = "under US$0.01" if dollars < 0.01 else f"about US${dollars:.2f}"
    return f"{amount} a month to store, at US${PRICE_PER_GB_MONTH} per GB a month"


def report(source: Source, cleaned: list[Cleaned], where: str) -> list[str]:
    """What a run would upload: the dry run's lines, printed by every run."""
    size = sum(len(each.body) for each in cleaned)
    video = sum(1 for path in source.left_out if VIDEO_NAME.fullmatch(path.name))
    left_out = str(len(source.left_out))
    if source.left_out:
        left_out += f" ({video} video, {len(source.left_out) - video} other)"
    first = min((each.first_ts for each in cleaned if each.first_ts), default=None)
    last = max((each.last_ts for each in cleaned if each.last_ts), default=None)
    no_ts = sum(each.no_ts for each in cleaned)
    lines = [
        f"The {source.kind} export, delivered {source.delivered:%Y-%m-%d}",
        f"Files to upload: {len(cleaned)}",
        f"Files left out: {left_out}",
        f"Total size after cleaning: {size / MB:.2f} MB ({size:,} bytes)",
        f"Estimated cost: {cost(size)}",
        # The folder inside the raw zone. Never the bucket: its name holds the account ID.
        f"Destination: {where}",
        f"Rows: {sum(each.rows for each in cleaned)}",
        f"Date range (UTC): {f'{first} to {last}' if first else 'no rows with a ts'}",
    ]
    if no_ts:
        lines.append(f"Rows with no ts: {no_ts}")
    return lines


def land(store: Folder | Bucket, cleaned: list[Cleaned], say: Say | None = None) -> tuple[int, int]:
    """Add each cleaned file to the delivery's folder. Returns how many were new, and taken.

    One code path for both raw zones: they differ only in the store. A failure stops the
    run where it is. What landed before it stays, and the next run counts it as taken.
    """
    new = taken = 0
    for each in cleaned:
        try:
            added = store.add(each.name, each.body)
        except (UploadError, zones.LoadError) as problem:
            raise UploadError(
                f"{problem} {new} new, {taken} already there before it stopped. "
                "Run it again to finish."
            ) from None
        new += added
        taken += not added
        if say:
            say(f"  {'new' if added else 'already there'}: {each.name}")
    return new, taken


def check(store: Folder | Bucket, cleaned: list[Cleaned]) -> tuple[list[str], bool]:
    """Read the delivery's folder back and compare it with the files cleaned here.

    The names must match both ways. Every object in the folder is downloaded and read for
    the text `ip_addr`, in capitals or not: one with no file here too, which is extra and
    fails the check whatever it holds. An object with a file here is also compared with
    the cleaned file, byte for byte.

    An object over the size cap is not downloaded. It is counted as not read, so the
    count of objects holding `ip_addr` never speaks for it, and it fails the check: it is
    either extra, or different from a cleaned file that is inside the cap.
    """
    here = {each.name: each.body for each in cleaned}
    there = store.sizes()
    different = holding = unread = 0
    for name in sorted(there):
        if there[name] > MAX_FILE_BYTES:
            # Too big to be a cleaned file, and not worth the download to say so.
            unread += 1
            different += name in here
            continue
        body = store.read(name)
        different += name in here and body != here[name]
        holding += DROPPED.encode() in body.lower()
    missing = len(here.keys() - there.keys())
    extra = len(there.keys() - here.keys())
    lines = [
        f"Checked {store.where}",
        f"Files here: {len(here)}, in the raw zone: {len(there)}",
        f"Missing: {missing}, extra: {extra}, different: {different}, "
        f"holding {DROPPED}: {holding}",
    ]
    if unread:
        lines.append(
            f"Not read: {unread} (over {MAX_FILE_BYTES // MB} MB, so not looked in for {DROPPED})"
        )
    return lines, not (missing or extra or different or holding)


def land_fake() -> tuple[Path, int, int]:
    """Land the cleaned fake export in the fake raw zone: what `make fake` calls.

    The same finding, cleaning, proving and landing a `make upload FAKE=1 CONFIRM=1` does.
    Returns the delivery's folder, and how many files were new and already there.
    """
    source = fake_source()
    store = Folder(source.root, source.delivered)
    new, taken = land(store, prepare(source))
    return store.folder, new, taken


def aws_settings(profile_setting: str) -> tuple[str, str, str]:
    """The bucket, its region and the profile to sign in with. None is ever printed.

    The profile must be named: the loader's rule, so a run can never fall back to another
    account's default sign-in.
    """
    bucket, region, profile = (
        raw_bucket.require_aws(name, otherwise=".")
        for name in ("RAW_BUCKET", "AWS_REGION", profile_setting)
    )
    return bucket, region, profile


def run(say: Say) -> None:
    """One run, start to finish: a dry run, an upload or a check."""
    fake = zones.read_flag("FAKE")
    confirm = zones.read_flag("CONFIRM")
    checking = zones.read_flag("CHECK")
    if confirm and checking:
        raise UploadError(BOTH)
    source = fake_source() if fake else real_source()
    # Every setting is read before a file is, so a missing one costs nothing.
    profile_setting = "UPLOAD_PROFILE" if confirm else "AWS_PROFILE"
    settings = aws_settings(profile_setting) if (confirm or checking) and not fake else None

    # Cleaned and proved on every run, the dry run too, before anything else happens.
    cleaned = prepare(source)
    for line in report(source, cleaned, f"{folder_of(source.root, source.delivered).as_posix()}/"):
        say(line)
    make = "make upload FAKE=1" if fake else "make upload"
    if not (confirm or checking):
        say(f"Dry run: nothing was uploaded. To upload, run `{make} CONFIRM=1`.")
        return

    if settings is None:
        store: Folder | Bucket = Folder(source.root, source.delivered)
    else:
        bucket, region, profile = settings
        with aws(profile_setting, "upload a file" if confirm else "read the bucket"):
            # Inside the handler: a profile that isn't set up fails here, before any call.
            client = s3_for(profile, region)
        store = Bucket(client, bucket, source.delivered, profile_setting)

    if confirm:
        new, taken = land(store, cleaned, say)
        say(f"Landed: {new} new, {taken} already there.")
        say(f"To check it, run `{make} CHECK=1`.")
        return
    lines, passed = check(store, cleaned)
    for line in lines:
        say(line)
    if not passed:
        raise CheckFailed(CHECK_FAILED)
    say(CHECK_PASSED)


def main() -> None:
    try:
        # Each line as it comes: an upload takes a while, and a pipe would hold them back.
        run(functools.partial(print, flush=True))
    except CheckFailed as problem:
        print(f"Check failed: {problem}", file=sys.stderr)
        sys.exit(1)
    except (UploadError, zones.LoadError) as problem:
        print(f"Upload failed: {problem}", file=sys.stderr)
        sys.exit(1)
    except Exception as problem:
        # A bug, or something nobody planned for. Its text can quote a record, so only
        # the kind of error is named. On my laptop, where it happened is printed first.
        show_where_on_my_laptop(problem)
        print(f"Upload failed: unexpected {type(problem).__name__}.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
