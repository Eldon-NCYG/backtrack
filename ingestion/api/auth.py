"""One-off Spotify authorisation: get a refresh token and save it to .env.

Run it with `make auth`, which loads .env first. It opens Spotify's consent page,
catches the redirect on this machine, swaps the one-time code for tokens and writes
the refresh token into .env. No credential is printed at any point.
"""

import os
import secrets
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
RECENTLY_PLAYED_URL = "https://api.spotify.com/v1/me/player/recently-played"
PLAYLIST_URL = "https://api.spotify.com/v1/playlists/"  # the playlist's ID goes on the end
# All three only read. The two playlist scopes let the sync look up a private or shared
# playlist I played from (ADR 0008).
SCOPE = "user-read-recently-played playlist-read-private playlist-read-collaborative"
ENV_FILE = Path(".env")
WAIT_SECONDS = 300


def require_env(name: str) -> str:
    """Read a setting that make exported from .env, or stop with a clear message."""
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"{name} is not set. Fill it in .env and run this with `make auth`.")
    return value


def build_authorize_url(client_id: str, redirect_uri: str, state: str) -> str:
    """The consent page address: which app is asking, for what, and where to send the answer."""
    query = urlencode(
        {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": SCOPE,
            "state": state,
        }
    )
    return f"{AUTHORIZE_URL}?{query}"


def read_callback(request_path: str, callback_path: str, expected_state: str) -> str | None:
    """Pull the one-time code out of a request to the local server.

    Returns None when the request is for some other path (browsers also ask for
    /favicon.ico). Raises ValueError when it is the callback but something is wrong.
    """
    parts = urlsplit(request_path)
    if parts.path != callback_path:
        return None
    params = parse_qs(parts.query)
    if "error" in params:
        raise ValueError(f"Spotify did not authorise the app: {params['error'][0]}")
    if params.get("state", [""])[0] != expected_state:
        raise ValueError("The redirect's state did not match the one this run sent.")
    if "code" not in params:
        raise ValueError("The redirect carried no code.")
    return params["code"][0]


def wait_for_code(authorize_url: str, redirect_uri: str, state: str) -> str:
    """Listen on the redirect URI, open the consent page, return the code Spotify sends back."""
    target = urlsplit(redirect_uri)
    if not target.hostname or not target.port:
        sys.exit("SPOTIFY_REDIRECT_URI needs a host and a port: http://127.0.0.1:8888/callback")
    outcome: dict[str, str] = {}

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            try:
                code = read_callback(self.path, target.path, state)
            except ValueError as problem:
                outcome["error"] = str(problem)
                self.reply(400, "Authorisation failed. Check the terminal.")
                return
            if code is None:
                self.reply(404, "Not the callback path.")
                return
            outcome["code"] = code
            self.reply(200, "Code received. Close this tab and check the terminal.")

        def reply(self, status: int, text: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, format: str, *args: object) -> None:
            """Stay silent: the default prints the request line, which contains the code."""

    try:
        server = HTTPServer((target.hostname, target.port), CallbackHandler)
    except OSError as problem:
        sys.exit(f"Could not listen on {target.hostname}:{target.port}: {problem.strerror}")

    # The server is listening before the browser opens, so a fast redirect can't be missed.
    with server:
        server.timeout = 1
        print("Opening Spotify's consent page. If no browser opens, visit:")
        print(f"  {authorize_url}")
        webbrowser.open(authorize_url)
        deadline = time.monotonic() + WAIT_SECONDS
        while not outcome and time.monotonic() < deadline:
            server.handle_request()

    if "error" in outcome:
        sys.exit(outcome["error"])
    if "code" not in outcome:
        sys.exit(f"No redirect arrived within {WAIT_SECONDS} seconds.")
    return outcome["code"]


def error_name(response: requests.Response) -> str:
    """Spotify's short error name, never the whole response body."""
    try:
        body = response.json()
    except ValueError:
        return "unreadable response"
    if not isinstance(body, dict):
        # JSON, but a list or a bare value: not an error object Spotify would send.
        return "unreadable response"
    error = body.get("error", "unknown")
    if isinstance(error, dict):
        return str(error.get("message", "unknown"))
    return str(error)


def exchange_code(code: str, client_id: str, client_secret: str, redirect_uri: str) -> dict:
    """Swap the one-time code for an access token and a refresh token."""
    response = requests.post(
        TOKEN_URL,
        data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri},
        auth=(client_id, client_secret),
        timeout=30,
    )
    if response.status_code != 200:
        sys.exit(f"Token exchange failed: HTTP {response.status_code} ({error_name(response)})")
    return response.json()


def save_to_env_file(path: Path, key: str, value: str) -> None:
    """Set KEY=value in the env file, replacing any line that already sets that key."""
    prefix = f"{key}="
    lines = path.read_text().splitlines() if path.exists() else []
    kept = [line for line in lines if not line.startswith(prefix)]
    kept.append(prefix + value)
    path.write_text("\n".join(kept) + "\n")
    path.chmod(0o600)


def check_api(access_token: str) -> None:
    """Prove the token works by asking for one play. Only the status is printed."""
    response = requests.get(
        RECENTLY_PLAYED_URL,
        params={"limit": 1},
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=30,
    )
    if response.status_code == 200:
        print("API check: Spotify answered the recently played request (HTTP 200).")
    else:
        print(f"API check failed: HTTP {response.status_code} ({error_name(response)}).")
        print("The refresh token is saved, but the sync will fail until this is sorted out.")


def main() -> None:
    client_id = require_env("SPOTIFY_CLIENT_ID")
    client_secret = require_env("SPOTIFY_CLIENT_SECRET")
    redirect_uri = require_env("SPOTIFY_REDIRECT_URI")

    state = secrets.token_urlsafe(16)
    authorize_url = build_authorize_url(client_id, redirect_uri, state)
    code = wait_for_code(authorize_url, redirect_uri, state)
    tokens = exchange_code(code, client_id, client_secret, redirect_uri)

    refresh_token = tokens.get("refresh_token")
    if not refresh_token:
        sys.exit("Spotify returned no refresh token.")
    save_to_env_file(ENV_FILE, "SPOTIFY_REFRESH_TOKEN", refresh_token)
    print(f"Refresh token saved to {ENV_FILE} ({len(refresh_token)} characters, not shown).")
    print(f"Scope granted: {tokens.get('scope')}")
    check_api(tokens["access_token"])


if __name__ == "__main__":
    main()
