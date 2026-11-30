"""Pull my recently played tracks from the Spotify Web API into the raw zone.

Run it with `make sync`, which loads .env first. Each run:

1. swaps the refresh token for an access token, which lasts an hour
2. asks Spotify for the last 50 plays
3. saves the response, byte for byte, as one new file in the raw zone

It keeps no cursor and never looks at earlier files (ADR 0006). Consecutive responses
overlap, and the loader drops the repeats.

This same script will run in a GitHub Actions workflow whose logs are public. So it
prints nothing about plays: no track names, no counts, no play times. It never prints
a credential either. To see what a run fetched, open the file it saved.
"""

import contextlib
import json
import os
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import requests

from ingestion.auth import RECENTLY_PLAYED_URL, TOKEN_URL, error_name
from ingestion.raw_zone import raw_path

PAGE_SIZE = 50  # the most plays the API will return
TIMEOUT_SECONDS = 20  # how long to wait for Spotify to answer one request

# Retry rules. One first attempt, then up to MAX_RETRIES more, so four at most.
MAX_RETRIES = 3
WAITS = (2, 4, 8)  # seconds to wait before the first, second and third retry
MAX_RETRY_AFTER = 60  # a 429 asking for a longer wait than this is not worth waiting for

MAX_BYTES = 5 * 1024 * 1024  # a cost guard: a real response is far smaller

# The fake raw zone, as `make fake` sees it (relative to where it runs) and as a fixed
# place in this repo. Real plays are refused in both.
FAKE_ZONE = Path("data/fake")
REPO_FAKE_ZONE = Path(__file__).resolve().parents[1] / "data" / "fake"

# Failures that mean Spotify didn't answer, or stopped part-way through answering.
NO_ANSWER = (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError)


class SyncError(Exception):
    """A failed sync, with a short reason that is safe to print in a public log."""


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
       raise SyncError at once, without sleeping. The next hourly run is the retry.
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
    """The raw zone to write to. Real plays must never land in the fake one."""
    root = Path(raw_root)
    resolved = root.resolve()
    if resolved.is_relative_to(FAKE_ZONE.resolve()) or resolved.is_relative_to(REPO_FAKE_ZONE):
        raise SyncError("RAW_ROOT points into data/fake. Real plays can't go in the fake raw zone.")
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


def land(root: Path, fetched_at: datetime, body: bytes) -> Path:
    """Save one response in the raw zone. Never overwrites, never leaves half a file."""
    path = raw_path(root, fetched_at)
    if path.exists():
        raise SyncError("A response is already saved for this second. Not overwriting it.")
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
        raise SyncError(
            "A response is already saved for this second. Not overwriting it."
        ) from None
    except OSError as problem:
        # Only the kind of failure: its text holds the full path on this machine.
        raise SyncError(f"Could not save the response ({type(problem).__name__}).") from None
    finally:
        # Clearing up must not hide the real failure, or turn a good save into a bad one.
        with contextlib.suppress(OSError):
            partial.unlink()
    return path


def run() -> Path:
    """One sync, start to finish. Returns the file it saved."""
    client_id = require_env("SPOTIFY_CLIENT_ID")
    client_secret = require_env("SPOTIFY_CLIENT_SECRET")
    refresh_token = require_env("SPOTIFY_REFRESH_TOKEN")
    root = check_raw_root(require_env("RAW_ROOT"))

    access_token = get_access_token(client_id, client_secret, refresh_token)
    body = fetch_recently_played(access_token)
    # Taken once Spotify has answered. Retries can take over a minute, and the file is
    # named for the moment the plays were fetched, not the moment the run began.
    fetched_at = datetime.now(UTC).replace(microsecond=0)
    return land(root, fetched_at, body)


def main() -> None:
    try:
        path = run()
    except SyncError as problem:
        # A non-zero exit is what turns the workflow run red and sends the email.
        print(f"Sync failed: {problem}", file=sys.stderr)
        sys.exit(1)
    except Exception as problem:
        # A bug, or something nobody planned for. A traceback would go into a public log
        # and its text can't be vouched for, so only the kind of error is named.
        print(f"Sync failed: unexpected {type(problem).__name__}.", file=sys.stderr)
        sys.exit(1)
    print(f"Sync ok: saved 1 response to {path}")


if __name__ == "__main__":
    main()
