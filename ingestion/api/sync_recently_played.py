"""Pull my recently played tracks from the Spotify Web API into the raw zone.

Run it with `make sync`, which loads .env first. Each run:

1. swaps the refresh token for an access token, which lasts an hour
2. asks Spotify for the last 50 plays
3. saves the response, byte for byte, as one new file in the raw zone
4. asks for the details of each playlist those plays were started from, and saves each
   answer as its own file (ADR 0008)

The raw zone is a local folder (RAW_ROOT) unless SYNC_TARGET=s3, which only the sync's
Lambda function sets. Then each file is uploaded to the S3 bucket instead, as delivered,
with a write that can add an object but never replace one (ADR 0012).

It keeps no cursor and never looks at earlier files (ADR 0006). Consecutive responses
overlap, and the loader drops the repeats.

Step 4 can never cost a play. The plays are saved first, and a playlist that can't be
fetched is left for the next run: the run still succeeds.

This same script runs in a Lambda function (ADR 0016). The function's logs are private,
and still it prints nothing about plays or playlists: no names, no IDs, no counts, no
play times. It never prints a credential either. To see what a run fetched, open the
files it saved.
On my laptop, a bug also prints where it happened, but never the error's message.
"""

import contextlib
import json
import os
import re
import sys
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import boto3
import requests
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from ingestion.api.auth import PLAYLIST_URL, RECENTLY_PLAYED_URL, TOKEN_URL, error_name
from ingestion.raw_zone import S3_ROOT, playlist_path, raw_path

PAGE_SIZE = 50  # the most plays the API will return
TIMEOUT_SECONDS = 20  # how long to wait for Spotify to answer one request

# Retry rules. One first attempt, then up to MAX_RETRIES more, so four at most.
MAX_RETRIES = 3
WAITS = (2, 4, 8)  # seconds to wait before the first, second and third retry
MAX_RETRY_AFTER = 60  # a 429 asking for a longer wait than this is not worth waiting for

MAX_BYTES = 5 * 1024 * 1024  # a cost guard: a real response is far smaller

# A playlist's details, and never its track list. Measured on 2026-11-30: one answer is
# about 700 bytes with this filter and 218 KB without it.
PLAYLIST_FIELDS = (
    "id,name,description,owner,images,public,collaborative,snapshot_id,uri,external_urls"
)
MAX_PLAYLIST_BYTES = 64 * 1024  # so a filter Spotify ignored can't fill the bucket
# A playlist's URI in a play's context. The ID goes into a URL and a file name, so only
# the shape Spotify uses is accepted: 22 plain letters and digits.
PLAYLIST_URI = re.compile(r"spotify:(?:user:[^:]*:)?playlist:([A-Za-z0-9]{22})")
# Answers that mean "this app can't read that playlist". Playlists made by Spotify give
# 404 to an app in development mode. Not a failure, and no retry would change it.
UNREADABLE = (403, 404)
# All the lookups in one run share this long. The rest are left for the next run, so a
# slow hour can't run into the one after it.
PLAYLIST_SECONDS = 120

# Where a run saves what it fetched. `local` is a folder, RAW_ROOT. `s3` is the bucket.
TARGETS = ("local", "s3")

# Upload rules. boto3 does the retrying: it knows which AWS errors are worth another try.
S3_ATTEMPTS = 3  # the first try and up to two more
S3_CONNECT_SECONDS = 5
S3_READ_SECONDS = 20

ALREADY_SAVED = "A response is already saved for this second. Not overwriting it."

# Saves one file of the raw zone, given its place in the layout and its bytes.
Save = Callable[[Path, bytes], None]

monotonic = time.monotonic  # a clock that only counts up; a name of its own so tests can swap it

# The fake raw zone, as `make fake` sees it (relative to where it runs) and as a fixed
# place in this repo. Real plays are refused in both.
FAKE_ZONE = Path("data/fake")
# The only folder a local raw zone may be in, relative to where the sync runs. Git ignores
# it, so real plays can't be committed from there.
DATA_ZONE = Path("data")
REPO_FAKE_ZONE = Path(__file__).resolve().parents[2] / "data" / "fake"

# Heads the frames printed for a bug on my laptop.
WHERE = "Where it happened (most recent call last):"
# Any of these in the environment means this run is not on my laptop: the first two are
# set by CI systems, the third by the Lambda runtime. No frames are printed there.
NOT_MY_LAPTOP = ("CI", "GITHUB_ACTIONS", "AWS_LAMBDA_FUNCTION_NAME")

# Failures that mean Spotify didn't answer, or stopped part-way through answering.
NO_ANSWER = (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError)


class SyncError(Exception):
    """A failed sync, with a short reason that is safe to print in any log, even a public one."""


class PlaylistProblem(SyncError):
    """One playlist's answer was no good. The other playlists can still be asked about."""


def retry_after(response: requests.Response) -> int | None:
    """The whole number of seconds a 429 asks us to wait, or None if it doesn't say."""
    asked = response.headers.get("Retry-After", "").strip()
    if not (asked.isascii() and asked.isdigit()):
        # Missing, or a date. Dates aren't parsed: the usual wait is used.
        return None
    if len(asked) > 6:
        return MAX_RETRY_AFTER + 1  # far too long, and too big to be worth turning into a number
    return int(asked)


def send_with_retries(
    send: Callable[[], requests.Response],
    sleep: Callable[[float], None] | None = None,
) -> requests.Response:
    """Call send() until Spotify gives an answer worth keeping, or the retries run out.

    `send` makes one HTTP request and returns the response. `sleep` waits a number of
    seconds: `time.sleep` unless a test passes a fake that records the waits.

    The rules:

    1. A response that is not 429 and not 5xx is returned straight away. That includes
       200, and it includes 400 and 401: those won't fix themselves, so retrying them
       would only waste time. The caller decides what they mean.
    2. A 5xx response, or no answer (one of NO_ANSWER raised by send()), is worth
       another try. Before retry number n (counting from 0), wait WAITS[n] seconds.
    3. A 429 response is also worth another try. If it has a `Retry-After` header that
       is a whole number of seconds, wait that long, not WAITS[n]. If the header is
       missing or isn't a number, wait WAITS[n].
    4. A 429 whose `Retry-After` is more than MAX_RETRY_AFTER is not worth waiting for:
       raise SyncError at once, without sleeping. The next scheduled run is the retry.
    5. Any other failure to send (a malformed header, too many redirects) won't fix
       itself either: raise SyncError at once.
    6. After MAX_RETRIES retries have also failed, give up: raise SyncError. Say what
       happened last, such as "HTTP 503" or "no answer from Spotify", and how many
       attempts were made. Never put a response body or a header in the message.

    Raises SyncError. Returns a requests.Response otherwise.
    """
    if sleep is None:
        sleep = time.sleep  # looked up on each call, so a test can swap time.sleep
    attempts = MAX_RETRIES + 1
    for attempt in range(attempts):
        wait: float = WAITS[min(attempt, len(WAITS) - 1)]
        try:
            response = send()
        except NO_ANSWER:
            # Don't keep the exception's text: it can carry the URL and its parameters.
            last = "no answer from Spotify"
        except requests.RequestException as problem:
            # Only the kind of failure is named. Its text can quote a header, so a token.
            kind = type(problem).__name__
            raise SyncError(f"The request could not be sent ({kind}).") from None
        else:
            status = response.status_code
            if status != 429 and status < 500:
                return response
            last = f"HTTP {status}"
            asked = retry_after(response) if status == 429 else None
            if asked is not None:
                if asked > MAX_RETRY_AFTER:
                    raise SyncError(
                        f"Spotify said to wait more than {MAX_RETRY_AFTER} seconds (HTTP 429). "
                        "Leaving it for the next run."
                    )
                wait = asked
        if attempt < MAX_RETRIES:
            sleep(wait)
    raise SyncError(f"Gave up after {attempts} attempts. Last result: {last}.")


def show_where_on_my_laptop(problem: BaseException) -> None:
    """Print where an unplanned error happened, unless this run isn't on my laptop.

    GitHub Actions sets both CI and GITHUB_ACTIONS, and most other CI systems set CI: a
    CI log might be public. The Lambda runtime sets AWS_LAMBDA_FUNCTION_NAME (ADR 0016):
    the function's log is private, but it is kept for weeks and is no place for frames
    either. When any of the three is set, to any value, nothing is printed. Even on my
    laptop the error's message is left out: it's the one part made at run time, so it can
    quote the access token or a play. Nor are the frames of a chained error, or any local
    variables.

    What's printed is only file names, line numbers, function names and lines of code,
    read from the source files. So even if a public run ever had none of the variables
    set, it would print nothing about plays or credentials, as long as no credential or
    play is ever written into the code. The file names include my home folder, so this
    output is for my terminal, not for pasting anywhere public.
    """
    if any(name in os.environ for name in NOT_MY_LAPTOP):
        return
    frames = traceback.extract_tb(problem.__traceback__).format()
    print(WHERE, file=sys.stderr)
    print("".join(frames), end="", file=sys.stderr)


def short(text: str) -> str:
    """Trim an error name from Spotify to something safe to print: plain characters only."""
    kept = "".join(ch for ch in text if ch.isascii() and (ch.isalnum() or ch in " _.-"))
    return kept[:80] or "unknown"


def require_env(name: str) -> str:
    """Read a setting that make exported from .env, or fail with a clear reason."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise SyncError(f"{name} is not set. Fill it in .env and run this with `make sync`.")
    return value


def check_raw_root(raw_root: str) -> Path:
    """The local raw zone to write to: inside data/, and never the fake one."""
    root = Path(raw_root)
    resolved = root.resolve()
    if resolved.is_relative_to(FAKE_ZONE.resolve()) or resolved.is_relative_to(REPO_FAKE_ZONE):
        raise SyncError("RAW_ROOT points into data/fake. Real plays can't go in the fake raw zone.")
    if not resolved.is_relative_to(DATA_ZONE.resolve()):
        # The value itself is never printed. A mistyped one can be anything, such as the
        # bucket's name, and the success line would print it as part of the path.
        raise SyncError(
            "RAW_ROOT must be a folder inside data/. "
            "Git ignores data/, so real plays saved there can't be committed."
        )
    return root


def get_access_token(client_id: str, client_secret: str, refresh_token: str) -> str:
    """Swap the long-lived refresh token for an access token that works for an hour."""
    response = send_with_retries(
        lambda: requests.post(
            TOKEN_URL,
            data={"grant_type": "refresh_token", "refresh_token": refresh_token},
            auth=(client_id, client_secret),
            timeout=TIMEOUT_SECONDS,
        )
    )
    if response.status_code != 200:
        name = short(error_name(response))
        if name == "invalid_grant":
            # The token has expired or been revoked. No retry can fix that.
            raise SyncError("Spotify refused the refresh token (invalid_grant). Run `make auth`.")
        raise SyncError(f"Token refresh failed: HTTP {response.status_code} ({name})")
    try:
        token = response.json().get("access_token")
    except (ValueError, AttributeError):
        token = None
    if not token or not isinstance(token, str):
        raise SyncError("Token refresh returned no access token.")
    return token


def fetch_recently_played(access_token: str) -> bytes:
    """Ask for the last 50 plays. Returns the response body exactly as Spotify sent it."""
    response = send_with_retries(
        lambda: requests.get(
            RECENTLY_PLAYED_URL,
            params={"limit": PAGE_SIZE},
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=TIMEOUT_SECONDS,
        )
    )
    if response.status_code != 200:
        name = short(error_name(response))
        raise SyncError(f"Recently played request failed: HTTP {response.status_code} ({name})")

    # Check the body is what the loader expects before it becomes a permanent raw file.
    body = response.content
    if len(body) > MAX_BYTES:
        raise SyncError(f"The response is over {MAX_BYTES // (1024 * 1024)} MB. Not saving it.")
    try:
        parsed = json.loads(body)
    except (ValueError, RecursionError):
        raise SyncError("The response is not JSON. Not saving it.") from None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("items"), list):
        raise SyncError("The response has no list of plays. Not saving it.")
    return body


def playlist_ids(plays_body: bytes) -> list[str]:
    """The playlists the plays in a response were started from: each once, first seen first."""
    found: list[str] = []
    for item in json.loads(plays_body)["items"]:
        context = item.get("context") if isinstance(item, dict) else None
        uri = context.get("uri") if isinstance(context, dict) else None
        # The URI says what kind of thing it is, so the context's "type" isn't needed.
        matched = PLAYLIST_URI.fullmatch(uri) if isinstance(uri, str) else None
        if matched and matched[1] not in found:
            found.append(matched[1])
    return found


def fetch_playlist(access_token: str, playlist_id: str) -> bytes | None:
    """Ask for one playlist's details. Returns the body as sent, or None if it can't be read."""
    response = send_with_retries(
        lambda: requests.get(
            PLAYLIST_URL + playlist_id,
            params={"fields": PLAYLIST_FIELDS},
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=TIMEOUT_SECONDS,
        )
    )
    if response.status_code in UNREADABLE:
        return None
    if response.status_code != 200:
        # The status only. Spotify's message could name the playlist.
        raise PlaylistProblem(f"Playlist request failed: HTTP {response.status_code}.")

    body = response.content
    if len(body) > MAX_PLAYLIST_BYTES:
        limit_kb = MAX_PLAYLIST_BYTES // 1024
        raise PlaylistProblem(f"A playlist answer is over {limit_kb} KB. Not saving it.")
    try:
        parsed = json.loads(body)
    except (ValueError, RecursionError):
        parsed = None
    if not isinstance(parsed, dict):
        raise PlaylistProblem("A playlist answer is not a JSON object. Not saving it.")
    return body


def publish(path: Path, body: bytes) -> None:
    """Write one file in the raw zone. Never overwrites, never leaves half a file."""
    if path.exists():
        raise SyncError(ALREADY_SAVED)
    # Write under another name first, then give the finished file its real name. A crash
    # mid-write then leaves a .partial file the loader ignores, not a broken .json.
    partial = path.with_name(f"{path.name}.{os.getpid()}.partial")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        partial.write_bytes(body)
        # A hard link, not a rename: a rename silently replaces a file of the same name,
        # and a link refuses to. So two runs in the same second can't overwrite each other.
        os.link(partial, path)
    except FileExistsError:
        raise SyncError(ALREADY_SAVED) from None
    except OSError as problem:
        # Only the kind of failure: its text holds the full path on this machine.
        raise SyncError(f"Could not save the response ({type(problem).__name__}).") from None
    finally:
        # Clearing up must not hide the real failure, or turn a good save into a bad one.
        with contextlib.suppress(OSError):
            partial.unlink()


def s3_client(region: str):
    """An S3 client for the uploads.

    It finds its own sign-in. In the Lambda function that is the short-lived credentials
    of the function's role, which Lambda hands it. No credential passes through this code.
    """
    config = Config(
        retries={"mode": "standard", "total_max_attempts": S3_ATTEMPTS},
        connect_timeout=S3_CONNECT_SECONDS,
        read_timeout=S3_READ_SECONDS,
    )
    return boto3.client("s3", region_name=region, config=config)


def upload(client, bucket: str, key: str, body: bytes) -> None:
    """Add one object to the raw zone in S3. Never overwrites.

    One PutObject with If-None-Match: S3 refuses it with a 412 if the name is taken. The
    function's role is allowed nothing else, so the sync can't check first or read back.
    """
    try:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
            IfNoneMatch="*",
        )
    except ClientError as problem:
        answered = problem.response.get("ResponseMetadata", {})
        if answered.get("HTTPStatusCode") == 412:
            # The name is taken. If boto3 had already retried, it was taken by this
            # upload's own earlier try: S3 saved it and the answer never arrived. Runs
            # start 30 minutes apart and none lasts past 15 (ADR 0016), so no other run
            # should be writing this name.
            if answered.get("RetryAttempts", 0) > 0:
                return
            raise SyncError(ALREADY_SAVED) from None
        # Only AWS's short code, such as AccessDenied. Its message quotes the bucket's
        # name and the role's ARN, and both hold the account ID.
        code = short(str(problem.response.get("Error", {}).get("Code", "")))
        raise SyncError(f"Could not upload the response ({code}).") from None
    except BotoCoreError as problem:
        # No sign-in, or no answer. Only the kind: its text can hold the bucket's address.
        raise SyncError(f"Could not upload the response ({type(problem).__name__}).") from None


def uploader(client, bucket: str) -> Save:
    """A save function that uploads to the bucket. A file's place in the layout is its key."""

    def save(path: Path, body: bytes) -> None:
        upload(client, bucket, path.as_posix(), body)

    return save


def land(root: Path, fetched_at: datetime, body: bytes, save: Save | None = None) -> Path:
    """Save one plays response in the raw zone. Returns the place it was saved at."""
    path = raw_path(root, fetched_at)
    (save or publish)(path, body)
    return path


def save_playlists(
    root: Path, access_token: str, plays_body: bytes, save: Save | None = None
) -> str | None:
    """Save the details of each playlist the plays were started from.

    Returns None when nothing went wrong, or a short reason that is safe to print. It
    never raises: by now the plays are saved, and nothing here may turn that into a
    failed run.

    A bad answer for one playlist skips that playlist only. Anything else ends the
    lookups: a request or an upload that gave up after its retries means Spotify or S3 is
    limiting or down, and the next scheduled run asks again anyway.
    """
    first_problem: str | None = None
    deadline = monotonic() + PLAYLIST_SECONDS
    try:
        for playlist_id in playlist_ids(plays_body):
            if monotonic() > deadline:
                raise SyncError("The lookups ran out of time.")
            try:
                body = fetch_playlist(access_token, playlist_id)
            except PlaylistProblem as problem:
                first_problem = first_problem or str(problem)
                continue
            if body is None:
                continue
            # Each file is named for the moment its own answer arrived.
            fetched_at = datetime.now(UTC).replace(microsecond=0)
            (save or publish)(playlist_path(root, fetched_at, playlist_id), body)
    except SyncError as problem:
        return str(problem)
    except Exception as problem:
        # Only the kind of error, as in main(): its text can't be vouched for.
        show_where_on_my_laptop(problem)
        return f"Unexpected {type(problem).__name__}."
    return first_problem


def run() -> tuple[Path | None, str | None]:
    """One sync, start to finish.

    Returns the plays file, or None when it went to S3, and what went wrong with playlists.
    """
    client_id = require_env("SPOTIFY_CLIENT_ID")
    client_secret = require_env("SPOTIFY_CLIENT_SECRET")
    refresh_token = require_env("SPOTIFY_REFRESH_TOKEN")
    # Every setting is read before the first request, so a missing one costs nothing.
    target = os.environ.get("SYNC_TARGET", "").strip() or "local"
    if target not in TARGETS:
        raise SyncError("SYNC_TARGET must be `local` or `s3`.")
    save: Save | None = None
    if target == "s3":
        bucket = require_env("RAW_BUCKET")
        root, save = S3_ROOT, uploader(s3_client(require_env("AWS_REGION")), bucket)
    else:
        root = check_raw_root(require_env("RAW_ROOT"))

    access_token = get_access_token(client_id, client_secret, refresh_token)
    body = fetch_recently_played(access_token)
    # Taken once Spotify has answered. Retries can take over a minute, and the file is
    # named for the moment the plays were fetched, not the moment the run began.
    fetched_at = datetime.now(UTC).replace(microsecond=0)
    path = land(root, fetched_at, body, save)
    # Only now, with the plays saved.
    playlist_problem = save_playlists(root, access_token, body, save)
    # Where an upload went is never printed: the bucket's name holds the account ID.
    return (None if target == "s3" else path), playlist_problem


def main() -> None:
    try:
        path, playlist_problem = run()
    except SyncError as problem:
        # A non-zero exit is what fails the run: the function's handler turns it into
        # an error, and the alarm on the function's errors sends the email.
        print(f"Sync failed: {problem}", file=sys.stderr)
        sys.exit(1)
    except Exception as problem:
        # A bug, or something nobody planned for. A traceback would go into the
        # function's log and its text can't be vouched for, so only the kind of error is
        # named. On my laptop, where it happened is printed first.
        show_where_on_my_laptop(problem)
        print(f"Sync failed: unexpected {type(problem).__name__}.", file=sys.stderr)
        sys.exit(1)
    print(f"Sync ok: saved 1 response to {path}" if path else "Sync ok: saved 1 response.")
    if playlist_problem:
        # A warning, not a failure: plays can't be fetched again and playlists can.
        print(
            f"Playlists: not all details were saved. {playlist_problem} The next run tries again.",
            file=sys.stderr,
        )


if __name__ == "__main__":
    main()
