"""Look up the tracks only the export has: `make enrich`.

The export names a track by its URI and three names. It carries no ISRC, no album ID and
no artist IDs, so the models can't describe a track that only the export has. This asks
Spotify for each one, `GET /v1/tracks/{id}`, one request per track, and saves each answer.

Which tracks: the track IDs among the export's music plays (raw.plays_export) that the
API's plays (raw.plays_api) never carried, and that have no answer yet. That is the
cache. Nothing is asked twice, and a run that stops carries on from there when it is run
again. The most played tracks are asked for first, so a run that stops early has
answered the ones that matter most. It reads the warehouse `make load` built, read-only,
picked by the loader's own rule (ADR 0023).

It is a dry run unless told otherwise, like the export's upload: thousands of requests
deserve the same care as a bulk upload.

- `make enrich`: prints how many tracks have no answer yet and an estimate of the time.
  No request is made, not even for a token.
- `make enrich CONFIRM=1`: looks them up.

Where the answers land: in the raw zone on my laptop (RAW_ROOT), in the lookups' own
folder, and nowhere else (ADR 0031). No AWS client is made. Each answer is the response
body as Spotify sent it, in one file named for the ID that was asked for, at the place
ingestion/raw_zone.py gives. The ID in the answer can be another one, when Spotify has
relinked the track, so the name is the record of what was asked. A track Spotify no
longer has answers 404, and that is saved too, in the folder for tracks not found, so it
isn't asked for again. A file is written under another name and then given its own, so
there is never half an answer. `make load` reads the answers into raw.tracks.

It goes slowly, so the sync's share of the developer account's quota is left alone: a
fixed pause between requests. And it stops itself:

- A 429 with no `reason` in its body is a rate limit. It waits as long as `Retry-After`
  says, or a fixed time when the header is missing or isn't a whole number, and asks
  again. The wait is never shorter than the pause. After MAX_429S of them in a row it
  stops.
- A 429 whose body says `"reason": "QUOTA_EXCEEDED"` is the quota. It stops at once and
  never asks again by itself: Spotify's docs say not to. So does a 429 with any other
  reason, and one that asks for a longer wait than MAX_RETRY_AFTER. Each of these says
  how long Spotify asked for, when it said.
- A 401 gets one new token, and the same track is asked for again: an access token
  lasts an hour, and a laptop that slept can be past it without knowing. A second 401
  for that track stops the run.
- Any other answer than 200 or 404, and a request that gets no answer, stops it too.

Whatever stopped it, what was saved stays saved, the exit code is not 0, and running it
again carries on.

It is never part of the sync, and its code is not in the Lambda function's zip. It gets
its access token the way the sync does, from the same three settings in .env.

It prints counts only. No track name, track ID or ISRC is ever printed, and no
credential: not in a line of progress, and not in a failure, which gives a status or the
kind of error and never a response body.

The fake zone's tracks are invented, so there is nothing to ask Spotify about them.
`make fake` writes their answers. A dry run works on the fake zone, and `CONFIRM=1` is
refused there.
"""

import contextlib
import functools
import json
import math
import os
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import duckdb
import requests

from ingestion import load_api, warehouse_path
from ingestion.api.sync_recently_played import TIMEOUT_SECONDS, SyncError, get_access_token
from ingestion.lookups import load_tracks
from ingestion.raw_zone import track_path

TRACK_URL = "https://api.spotify.com/v1/tracks/"  # the track's ID goes on the end
# A track's URI in an export record. The ID goes into a URL and a file's name, so only
# the shape Spotify uses is taken: 22 plain letters and digits.
TRACK_URI = re.compile(rf"spotify:track:({load_tracks.TRACK_ID.pattern})")

PAUSE_SECONDS = 2  # between two requests, so the run is slow on purpose
DEFAULT_WAIT = 30  # after a 429 whose Retry-After is missing or isn't a whole number
MAX_RETRY_AFTER = 300  # a 429 asking for a longer wait than this stops the run
LONGEST_WAIT_SAID = 1_000_000  # seconds, over 11 days: a wait this long or longer gets no figure
MAX_429S = 3  # this many 429s in a row stop the run
TOKEN_SECONDS = 45 * 60  # an access token lasts an hour, so a new one is fetched before then
MAX_ANSWER_BYTES = 256 * 1024  # a real answer is a few kilobytes
PROGRESS_EVERY = 100  # lookups between two lines of progress
QUOTA_EXCEEDED = "QUOTA_EXCEEDED"

monotonic = time.monotonic  # a clock that only counts up; a name of its own so tests can swap it

# What a run prints. Counts only.
WANTED_LINE = "Tracks only the export has: {}"
PASSED_OVER_LINE = "Track URIs that are not a track's ID, passed over: {}"
ANSWERED_LINE = "Already answered: {} ({} found, {} not found)"
TO_ASK_LINE = "Still to look up: {}"
ESTIMATE_LINE = "Estimated time: at least {}, at one request every {} seconds."
NOTHING_LINE = "Nothing to look up."
DRY_LINE = "Dry run: no request was made. `make enrich CONFIRM=1` looks them up."
PROGRESS_LINE = "Looked up {} of {} so far."
DONE_LINE = "Looked up {} of {}: {} found, {} not found."

# How a stopped run ends its one line.
RESUME = "Run `make enrich CONFIRM=1` again to carry on: a saved answer is not asked for again."
LATER = "Run `make enrich CONFIRM=1` again later: it carries on from here."

FAKE_REFUSED = (
    "The fake zone's tracks are invented, so Spotify has none of them: `make fake` "
    "writes their answers. Nothing was looked up."
)
NO_TABLES = "The warehouse has no raw.plays_export or no raw.plays_api. Run `make load` first."
LOCKED = "The warehouse is open in another program. Close it, then run `make enrich` again."
SETTINGS = ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REFRESH_TOKEN")

Say = Callable[[str], None]


class EnrichError(Exception):
    """A run that could not start, with a reason short enough to print on one line."""


class Stopped(EnrichError):
    """A run that stopped part-way through its lookups. What it saved stays saved."""


@dataclass(frozen=True)
class Wanted:
    track_ids: list[str]  # the tracks only the export has, most played first
    passed_over: int  # track URIs in the export that are not a track's ID


@dataclass
class Saved:
    found: int = 0
    not_found: int = 0


def wait(seconds: float) -> None:
    """Wait. `time.sleep` is looked up on each call, so a test can swap it."""
    time.sleep(seconds)


def wanted_tracks(warehouse: Path) -> Wanted:
    """The tracks only the export has, read from the warehouse, which is never written to.

    A track is one the export played (a record with a track URI) that no play of the
    API's carried. A podcast episode or an audiobook chapter has no track URI, so it is
    never one. Each track comes once, the most played first, and two played as often in
    the order of their URIs, so every run asks in the same order.
    """
    try:
        con = duckdb.connect(str(warehouse), read_only=True)
    except duckdb.IOException as problem:
        # DuckDB allows one writer at a time (ADR 0002), and a reader none.
        if "lock" in str(problem).lower():
            raise EnrichError(LOCKED) from None
        raise EnrichError(f"Could not open the warehouse ({type(problem).__name__}).") from None
    try:
        rows = con.execute(
            """
            with export_tracks as (
                select
                    track_uri,
                    count(*) as plays
                from raw.plays_export
                where track_uri is not null
                group by track_uri
            ),
            api_tracks as (
                select distinct
                    'spotify:track:' || track_id as track_uri
                from raw.plays_api
                where track_id is not null
            )
            select
                export_tracks.track_uri
            from export_tracks
            left join api_tracks
                on api_tracks.track_uri = export_tracks.track_uri
            where api_tracks.track_uri is null
            order by
                export_tracks.plays desc,
                export_tracks.track_uri
            """
        ).fetchall()
    except duckdb.CatalogException:
        raise EnrichError(NO_TABLES) from None
    finally:
        con.close()
    matched = [TRACK_URI.fullmatch(track_uri) for (track_uri,) in rows]
    track_ids = [match[1] for match in matched if match]
    return Wanted(track_ids, len(rows) - len(track_ids))


def duration(seconds: float) -> str:
    """A length of time in whole minutes, rounded up, with hours once there is one."""
    minutes = max(1, math.ceil(seconds / 60))
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min"


def estimate(tracks: int) -> str:
    """The line that says how long a run takes at the least: its pauses alone."""
    return ESTIMATE_LINE.format(duration(tracks * PAUSE_SECONDS), PAUSE_SECONDS)


def require_env(name: str) -> str:
    """Read a setting that make exported from .env. Its value is never printed."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise EnrichError(
            f"{name} is not set. Fill it in .env and run this with `make enrich CONFIRM=1`."
        )
    return value


def not_a_number(constant: str):
    """Python's JSON reader takes NaN and Infinity. DuckDB's doesn't, so neither does this."""
    raise ValueError(constant)


def checked(body: bytes) -> bytes:
    """An answer's bytes, once they are something the load can read: one JSON object.

    Checked before the answer becomes a file, as the sync checks a response: a file
    that isn't one JSON object would stop every load after it. The load reads a file
    with DuckDB, which is stricter than Python: strict UTF-8, no byte order mark, and no
    half of a surrogate pair. So this takes only what DuckDB takes.
    """
    if len(body) > MAX_ANSWER_BYTES:
        limit_kb = MAX_ANSWER_BYTES // 1024
        raise Stopped(f"A track answer is over {limit_kb} KB. Not saving it. {RESUME}")
    try:
        # The bytes are read as the load reads them: as UTF-8, and nothing else. Handed
        # the bytes, Python's JSON reader would take UTF-16 or a byte order mark. Handed
        # text, it refuses a byte order mark itself.
        parsed = json.loads(body.decode("utf-8"), parse_constant=not_a_number)
        # Half a pair of surrogates, written as an escape, reads here and not in DuckDB.
        # It is text that can't be written back as UTF-8, so that is the check.
        json.dumps(parsed, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError):
        # ValueError covers bytes that aren't UTF-8, text that isn't JSON and text that
        # can't be encoded. RecursionError is an answer nested too deeply to read.
        parsed = None
    if not isinstance(parsed, dict):
        raise Stopped(f"A track answer is not one JSON object in UTF-8. Not saving it. {RESUME}")
    return body


def flush(path: Path) -> None:
    """Make the operating system write a file's bytes to the disk now (fsync)."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def save_answer(raw_root: Path, track_id: str, found: bool, body: bytes) -> None:
    """Write one answer to its place in the raw zone. Never overwrites, never half a file.

    It is written under another name first and then given its own, as the sync writes a
    response. A crash mid-write leaves a .partial file that nothing reads, not a broken
    .json. Nothing here is printed: the path holds the track's ID.
    """
    path = track_path(raw_root, track_id, found)
    partial = path.with_name(f"{path.name}.{os.getpid()}.partial")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        partial.write_bytes(body)
        # Flushed to the disk before it gets its name. Without this a power cut could
        # leave the name on an empty file, which would count as answered and stop every
        # load. A flush that fails is a failed save.
        flush(partial)
        # A hard link, not a rename: a rename replaces a file of the same name without a
        # word, and a link refuses to.
        os.link(partial, path)
    except FileExistsError:
        raise Stopped(f"An answer is already saved for a track. {RESUME}") from None
    except OSError as problem:
        # Only the kind of failure: its text holds the path, so the track's ID.
        raise Stopped(f"Could not save an answer ({type(problem).__name__}). {RESUME}") from None
    finally:
        # Clearing up must not hide the real failure, or turn a good save into a bad one.
        with contextlib.suppress(OSError):
            partial.unlink()


def reason_in(body) -> object:
    """The first `reason` anywhere in a parsed response body, or None if it holds none."""
    if isinstance(body, dict):
        if body.get("reason") is not None:
            return body["reason"]
        body = list(body.values())
    if isinstance(body, list):
        for inside in body:
            reason = reason_in(inside)
            if reason is not None:
                return reason
    return None


def retry_after(response: requests.Response) -> int | None:
    """The whole number of seconds a 429 asks for, or None if it doesn't say."""
    asked = response.headers.get("Retry-After", "").strip()
    if not (asked.isascii() and asked.isdigit()):
        # Missing, or a date. Dates aren't parsed: the fixed wait is used.
        return None
    if len(asked.lstrip("0")) > 6:
        return LONGEST_WAIT_SAID  # far too long, and too big to be worth turning into a number
    return int(asked)


def wait_in_words(seconds: int) -> str:
    """A wait Spotify asked for, to print: its seconds, and a rounded length once it is long.

    A number of seconds says nothing about a track, so it is safe to print.
    """
    if seconds >= LONGEST_WAIT_SAID:
        return f"more than {LONGEST_WAIT_SAID // 86400} days"
    words = f"{seconds} second" if seconds == 1 else f"{seconds} seconds"
    if seconds < 120:
        return words
    if seconds < 3600:
        return f"{words} (about {round(seconds / 60)} min)"
    if seconds < 2 * 86400:
        return f"{words} (about {round(seconds / 3600)} h)"
    return f"{words} (about {round(seconds / 86400)} days)"


def wait_after_429(response: requests.Response, in_a_row: int) -> int:
    """How long to wait before asking again after a 429, or Stopped if it must not be asked.

    A used-up quota and a rate limit both answer 429. The body tells them apart: a
    quota's holds `"reason": "QUOTA_EXCEEDED"`, and a rate limit's holds no `reason`.
    Only a rate limit is ever waited for. The body itself is never printed.
    """
    try:
        reason = reason_in(json.loads(response.content))
    except (ValueError, RecursionError):
        # No JSON, or JSON nested too deeply to read: no reason can be seen in it.
        reason = None
    asked = retry_after(response)
    # A stop says how long Spotify asked for, when it said: that is when to run again.
    said = "" if asked is None else f" Spotify said to wait {wait_in_words(asked)}."
    if reason == QUOTA_EXCEEDED:
        raise Stopped(
            "Spotify says the developer account's quota is used up "
            f"(HTTP 429, {QUOTA_EXCEEDED}). Nothing was asked again.{said} {LATER}"
        )
    if reason is not None:
        raise Stopped(
            "Spotify answered HTTP 429 with a reason that is not a rate limit. "
            f"Nothing was asked again.{said} {LATER}"
        )
    if in_a_row >= MAX_429S:
        raise Stopped(f"Spotify answered HTTP 429 {in_a_row} times in a row. {LATER}")
    if asked is None:
        return DEFAULT_WAIT
    if asked > MAX_RETRY_AFTER:
        raise Stopped(
            f"Spotify said to wait {wait_in_words(asked)}: longer than the "
            f"{MAX_RETRY_AFTER} seconds this run waits for (HTTP 429). {LATER}"
        )
    # Never shorter than the pause: `Retry-After: 0` must not put two requests back to back.
    return max(asked, PAUSE_SECONDS)


def ask(track_id: str, access_token: str) -> requests.Response:
    """One Get Track request. Returns whatever Spotify answered."""
    try:
        return requests.get(
            TRACK_URL + track_id,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=TIMEOUT_SECONDS,
        )
    except requests.RequestException as problem:
        # Only the kind of failure. Its text can carry the URL, so the track's ID, and
        # can quote a header, so the token.
        kind = type(problem).__name__
        raise Stopped(f"A track request got no answer ({kind}). {RESUME}") from None


def ask_each(
    track_ids: list[str], raw_root: Path, credentials: tuple[str, str, str], saved: Saved, say: Say
) -> None:
    """Ask for each track in turn and save its answer, pausing between requests.

    `saved` is counted up as answers land, so whoever called this can say how far it got
    whatever stopped it.
    """
    access_token = None
    fetched_at = 0.0
    in_a_row = 0  # 429s since the last answer that wasn't one
    for number, track_id in enumerate(track_ids):
        if number:
            wait(PAUSE_SECONDS)
        renewed = False  # whether a 401 has already got this track a new token
        while True:
            if access_token is None or monotonic() - fetched_at >= TOKEN_SECONDS:
                try:
                    # The sync's own way to a token. Its failures are safe to print.
                    access_token = get_access_token(*credentials)
                except SyncError as problem:
                    raise Stopped(str(problem)) from None
                fetched_at = monotonic()
            response = ask(track_id, access_token)
            if response.status_code == 429:
                in_a_row += 1
                wait(wait_after_429(response, in_a_row))
                continue
            in_a_row = 0
            if response.status_code == 401 and not renewed:
                # The token ran out early. The renewal above counts on a clock that
                # stands still while a laptop sleeps, so a run that slept past the hour
                # lands here. One new token, the usual pause, and the same track again.
                # A second 401 for it is not the token's age, and stops the run below.
                renewed = True
                access_token = None
                wait(PAUSE_SECONDS)
                continue
            break
        if response.status_code not in (200, 404):
            # The status only. Spotify's message could name the track.
            raise Stopped(f"A track request failed: HTTP {response.status_code}. {RESUME}")
        found = response.status_code == 200
        save_answer(raw_root, track_id, found, checked(response.content))
        if found:
            saved.found += 1
        else:
            saved.not_found += 1
        done = number + 1
        if done % PROGRESS_EVERY == 0 and done < len(track_ids):
            say(PROGRESS_LINE.format(done, len(track_ids)))


def run(say: Say) -> None:
    """One run, dry or not. Raises EnrichError if it can't start and Stopped if it can't finish."""
    confirm = load_api.read_flag("CONFIRM")
    zone = load_api.choose_zone()
    if confirm and zone.name == "fake":
        raise EnrichError(FAKE_REFUSED)
    warehouse = zone.warehouse.resolve()
    if not warehouse.is_file():
        raise EnrichError(
            warehouse_path.NO_FAKE_WAREHOUSE
            if zone.name == "fake"
            else warehouse_path.NO_WAREHOUSE
        )
    # The loader's own list of the answers here, so the two agree on what an answer is.
    answers = {answer.track_id: answer.found for answer in load_tracks.find(zone.raw_root)}
    wanted = wanted_tracks(warehouse)
    answered = [answers[track_id] for track_id in wanted.track_ids if track_id in answers]
    to_ask = [track_id for track_id in wanted.track_ids if track_id not in answers]

    say(WANTED_LINE.format(len(wanted.track_ids)))
    if wanted.passed_over:
        say(PASSED_OVER_LINE.format(wanted.passed_over))
    say(ANSWERED_LINE.format(len(answered), sum(answered), len(answered) - sum(answered)))
    say(TO_ASK_LINE.format(len(to_ask)))
    if not to_ask:
        say(NOTHING_LINE)
        return
    say(estimate(len(to_ask)))
    if not confirm:
        say(DRY_LINE)
        return

    # Every setting is read before the first request, so a missing one costs nothing.
    client_id, client_secret, refresh_token = (require_env(name) for name in SETTINGS)
    saved = Saved()
    try:
        ask_each(to_ask, zone.raw_root, (client_id, client_secret, refresh_token), saved, say)
    finally:
        # How far it got, whatever stopped it.
        say(
            DONE_LINE.format(
                saved.found + saved.not_found, len(to_ask), saved.found, saved.not_found
            )
        )


def main() -> None:
    try:
        run(functools.partial(print, flush=True))
    except Stopped as problem:
        print(f"Enrich stopped: {problem}", file=sys.stderr)
        sys.exit(1)
    except (EnrichError, load_api.LoadError) as problem:
        print(f"Enrich failed: {problem}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print(f"Enrich stopped: stopped by hand. {RESUME}", file=sys.stderr)
        sys.exit(130)
    except duckdb.Error as problem:
        # DuckDB's message can quote a row, so a track: only the kind of error is named.
        print(f"Enrich failed: DuckDB stopped with {type(problem).__name__}.", file=sys.stderr)
        sys.exit(1)
    except Exception as problem:
        # A bug, or something nobody planned for. Its text can't be vouched for: it could
        # hold a track's ID or the token. So only the kind of error is named.
        print(f"Enrich failed: unexpected {type(problem).__name__}.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
