"""Run the sync as a Lambda function (ADR 0016).

Only Lambda calls this: `handler`, below, is the entry point of the function ADR 0016
moves the scheduled sync to. `make sync` on my laptop never comes through here: it reads
.env as before, and it never pings the heartbeat. Each invocation:

1. reads four SecureString parameters from Parameter Store in one call, and puts the
   three Spotify values where the sync looks for them
2. runs the sync: the same main() that `make sync` runs, unchanged
3. sends the heartbeat ping (ADR 0015), only if the sync saved the plays

The function's log is private, but it is kept, and the Lambda runtime writes the message
and the frames of any error that leaves the handler into it. So every error raised here
is one of this file's own, in words fixed in the code. It may hold a parameter's name,
AWS's short error code, an HTTP status or the kind of an exception. It never holds a
parameter's value, the heartbeat URL (a secret: whoever has it can send the ping) or
anything about plays. On a good run this file prints nothing, and the one line in the log
is the sync's.
"""

import os
import time

import boto3
import requests
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from ingestion.api import sync_recently_played as sync

# The function setting that says where its parameters live in Parameter Store, such as
# /backtrack/sync. Each parameter's own name goes on the end, after a slash.
PREFIX_SETTING = "PARAMETER_PREFIX"
# Each Spotify parameter, and the setting the sync reads its value from.
SPOTIFY_SETTINGS = {
    "spotify_client_id": "SPOTIFY_CLIENT_ID",
    "spotify_client_secret": "SPOTIFY_CLIENT_SECRET",
    "spotify_refresh_token": "SPOTIFY_REFRESH_TOKEN",
}
HEARTBEAT_PARAMETER = "heartbeat_url"
PARAMETERS = (*SPOTIFY_SETTINGS, HEARTBEAT_PARAMETER)

# Parameter Store rules, like the sync's for S3: boto3 does the retrying, and no call
# waits long enough to eat the run.
SSM_ATTEMPTS = 3  # the first try and up to two more
SSM_CONNECT_SECONDS = 5
SSM_READ_SECONDS = 10

# Heartbeat rules. The ping is one small GET, so a slow answer is a failed one.
PING_ATTEMPTS = 3
PING_TIMEOUT_SECONDS = 10
PING_WAIT_SECONDS = 2  # between one try and the next

SYNC_FAILED = "The sync failed. Its own line, just above this one in the log, says why."


class HandlerError(Exception):
    """A failed invocation, in fixed words that are safe in the function's log."""


class SettingsError(HandlerError):
    """The settings could not be loaded, so the sync was never started."""


class SyncFailed(HandlerError):
    """The sync ran and failed. It has already printed why."""


class HeartbeatError(HandlerError):
    """The plays are saved, but the heartbeat service could not be told."""


def require_env(name: str) -> str:
    """Read one of the function's own settings, or fail naming it."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise SettingsError(f"{name} is not set on the function.")
    return value


def ssm_client(region: str):
    """A Parameter Store client.

    It finds its own sign-in: in Lambda, the short-lived credentials of the function's
    role. No credential passes through this code.
    """
    config = Config(
        retries={"mode": "standard", "total_max_attempts": SSM_ATTEMPTS},
        connect_timeout=SSM_CONNECT_SECONDS,
        read_timeout=SSM_READ_SECONDS,
    )
    return boto3.client("ssm", region_name=region, config=config)


def load_settings() -> str:
    """Read the four parameters, hand the sync its three, and return the heartbeat URL.

    The URL is returned, not put in the environment: the sync has no use for it, and a
    value that is only ever a local variable can't be printed by anything else.

    Nothing is kept between invocations. Every run asks again, so a changed parameter is
    used by the next run.
    """
    # Trailing slashes are dropped, so /backtrack/sync and /backtrack/sync/ mean the same.
    prefix = require_env(PREFIX_SETTING).rstrip("/")
    region = require_env("AWS_REGION")  # the Lambda runtime sets this one
    names = {f"{prefix}/{parameter}": parameter for parameter in PARAMETERS}
    try:
        # One call for all four. WithDecryption is what turns a SecureString back into
        # its value: without it AWS answers with the encrypted text.
        answer = ssm_client(region).get_parameters(Names=list(names), WithDecryption=True)
    except ClientError as problem:
        # Only AWS's short code, such as AccessDeniedException. Its message quotes the
        # parameter's ARN and the role's, and both hold the account ID.
        code = sync.short(str(problem.response.get("Error", {}).get("Code", "")))
        raise SettingsError(f"Could not read the parameters ({code}).") from None
    except BotoCoreError as problem:
        # No sign-in, or no answer. Only the kind: its text can hold an address.
        raise SettingsError(f"Could not read the parameters ({type(problem).__name__}).") from None

    # A name AWS doesn't have comes back under InvalidParameters, not as an error. It is
    # found here the same way as an empty value: by not being among the answers.
    values: dict[str, str] = {}
    for found in answer.get("Parameters", []):
        parameter = names.get(found.get("Name"))
        if parameter is not None:
            values[parameter] = str(found.get("Value") or "").strip()
    missing = [parameter for parameter in PARAMETERS if not values.get(parameter)]
    if missing:
        # The names only. They are fixed in this file; the prefix and the values are not.
        raise SettingsError(f"Missing or empty in Parameter Store: {', '.join(missing)}.")

    for parameter, setting in SPOTIFY_SETTINGS.items():
        os.environ[setting] = values[parameter]
    return values[HEARTBEAT_PARAMETER]


def run_sync() -> None:
    """Run the sync exactly as `make sync` does, and turn a failed one into an error."""
    try:
        sync.main()
    except SystemExit as stopped:
        if stopped.code not in (0, None):
            # main() has printed one safe line saying why. Raising is what makes Lambda
            # count the invocation as failed, which the alarm watches for.
            raise SyncFailed(SYNC_FAILED) from None


def send_heartbeat(url: str) -> None:
    """Tell the heartbeat service that this run saved its plays.

    requests' own logging names the path of each URL it fetches, at DEBUG level only. The
    function's log level must stay above DEBUG, which is where Lambda leaves it.
    """
    last = "nothing was tried"
    for attempt in range(PING_ATTEMPTS):
        if attempt:
            time.sleep(PING_WAIT_SECONDS)
        try:
            response = requests.get(url, timeout=PING_TIMEOUT_SECONDS)
        except requests.RequestException as problem:
            # Only the kind of failure. Its text holds the URL.
            last = type(problem).__name__
            continue
        if 200 <= response.status_code < 300:
            return
        last = f"HTTP {response.status_code}"
    # Raised out here, not inside the `except`, so the requests error is not attached to
    # this one. The runtime then has nothing with the URL in it to write to the log.
    raise HeartbeatError(
        f"The plays are saved, but the heartbeat ping failed {PING_ATTEMPTS} times. "
        f"Last result: {last}."
    )


def handler(event, context) -> None:
    """The function's entry point. Lambda passes `event` and `context`; a run needs neither."""
    try:
        heartbeat_url = load_settings()
        run_sync()
        # Only now, with the plays saved. A failed run must leave the heartbeat silent.
        send_heartbeat(heartbeat_url)
    except HandlerError:
        raise
    except Exception as problem:
        # A bug, or something nobody planned for. As in the sync's main(), only the kind
        # of error is named: its text can't be vouched for. `from None` keeps the first
        # error out of what the runtime prints.
        raise HandlerError(f"Unexpected {type(problem).__name__} in the handler.") from None
