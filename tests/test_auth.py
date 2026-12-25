"""Tests for the auth helper. No network, no real credentials."""

import socket
import stat
import threading
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

import pytest

from ingestion.api import auth
from ingestion.api.auth import SCOPE, build_authorize_url, read_callback, save_to_env_file

STATE = "expected-state"


class TestReadCallback:
    def test_returns_the_code(self):
        assert read_callback(f"/callback?code=abc&state={STATE}", "/callback", STATE) == "abc"

    def test_ignores_other_paths(self):
        assert read_callback("/favicon.ico", "/callback", STATE) is None

    def test_rejects_a_wrong_state(self):
        with pytest.raises(ValueError, match="state"):
            read_callback("/callback?code=abc&state=forged", "/callback", STATE)

    def test_rejects_a_missing_state(self):
        with pytest.raises(ValueError, match="state"):
            read_callback("/callback?code=abc", "/callback", STATE)

    def test_surfaces_the_error_spotify_sends(self):
        with pytest.raises(ValueError, match="access_denied"):
            read_callback(f"/callback?error=access_denied&state={STATE}", "/callback", STATE)

    def test_rejects_a_callback_with_no_code(self):
        with pytest.raises(ValueError, match="no code"):
            read_callback(f"/callback?state={STATE}", "/callback", STATE)


class TestSaveToEnvFile:
    def test_replaces_the_key_and_keeps_everything_else(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text("# a comment\nSPOTIFY_REFRESH_TOKEN=old\nUSER_ID=1\n")

        save_to_env_file(env, "SPOTIFY_REFRESH_TOKEN", "new")

        lines = env.read_text().splitlines()
        assert lines.count("SPOTIFY_REFRESH_TOKEN=new") == 1
        assert "SPOTIFY_REFRESH_TOKEN=old" not in lines
        assert "# a comment" in lines
        assert "USER_ID=1" in lines

    def test_replaces_an_empty_placeholder(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text("SPOTIFY_REFRESH_TOKEN=\n")

        save_to_env_file(env, "SPOTIFY_REFRESH_TOKEN", "new")

        assert env.read_text() == "SPOTIFY_REFRESH_TOKEN=new\n"

    def test_does_not_touch_a_key_that_only_shares_a_prefix(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text("SPOTIFY_REFRESH_TOKEN_OLD=keep\n")

        save_to_env_file(env, "SPOTIFY_REFRESH_TOKEN", "new")

        assert "SPOTIFY_REFRESH_TOKEN_OLD=keep" in env.read_text().splitlines()

    def test_creates_the_file_when_missing(self, tmp_path):
        env = tmp_path / ".env"

        save_to_env_file(env, "SPOTIFY_REFRESH_TOKEN", "new")

        assert env.read_text() == "SPOTIFY_REFRESH_TOKEN=new\n"

    def test_makes_the_file_readable_by_its_owner_only(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text("")

        save_to_env_file(env, "SPOTIFY_REFRESH_TOKEN", "new")

        assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_authorize_url_asks_for_three_read_only_scopes_and_carries_the_state():
    url = build_authorize_url("fake-client-id", "http://127.0.0.1:8888/callback", STATE)

    params = parse_qs(urlsplit(url).query)
    # Spelled out, not the SCOPE constant: widening the scope must fail this test.
    assert params["scope"] == [
        "user-read-recently-played playlist-read-private playlist-read-collaborative"
    ]
    assert params["state"] == [STATE]
    assert params["response_type"] == ["code"]
    assert params["redirect_uri"] == ["http://127.0.0.1:8888/callback"]


FAKE_SECRETS = {
    "client_secret": "fake-client-secret",
    "code": "fake-one-time-code",
    "access_token": "fake-access-token",
    "refresh_token": "fake-refresh-token",
}


class FakeResponse:
    def __init__(self, status_code: int, body: dict):
        self.status_code = status_code
        self._body = body

    def json(self) -> dict:
        return self._body


@pytest.fixture
def fake_run(tmp_path, monkeypatch):
    """Set up main() to run with no browser, no network and a throwaway .env."""
    env_file = tmp_path / ".env"
    monkeypatch.setattr(auth, "ENV_FILE", env_file)
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "fake-client-id")
    monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", FAKE_SECRETS["client_secret"])
    monkeypatch.setenv("SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8888/callback")
    monkeypatch.setattr(auth, "wait_for_code", lambda *args: FAKE_SECRETS["code"])
    monkeypatch.setattr(auth.requests, "get", lambda *args, **kwargs: FakeResponse(200, {}))
    return env_file


def test_a_full_run_saves_the_refresh_token_and_prints_no_credential(fake_run, monkeypatch, capsys):
    tokens = {
        "access_token": FAKE_SECRETS["access_token"],
        "refresh_token": FAKE_SECRETS["refresh_token"],
        "scope": SCOPE,
    }
    monkeypatch.setattr(auth.requests, "post", lambda *args, **kwargs: FakeResponse(200, tokens))

    auth.main()

    assert f"SPOTIFY_REFRESH_TOKEN={FAKE_SECRETS['refresh_token']}" in fake_run.read_text()
    printed = capsys.readouterr()
    for secret in FAKE_SECRETS.values():
        assert secret not in printed.out + printed.err


def test_a_failed_token_exchange_names_the_error_and_no_credential(fake_run, monkeypatch, capsys):
    # Spotify's error description can echo what was sent. Only the short name may surface.
    body = {"error": "invalid_grant", "error_description": f"bad {FAKE_SECRETS['code']}"}
    monkeypatch.setattr(auth.requests, "post", lambda *args, **kwargs: FakeResponse(400, body))

    with pytest.raises(SystemExit) as stopped:
        auth.main()

    message = str(stopped.value)
    assert "invalid_grant" in message
    printed = capsys.readouterr()
    for secret in FAKE_SECRETS.values():
        assert secret not in message + printed.out + printed.err
    assert not fake_run.exists()


def test_a_response_with_no_refresh_token_stops_and_writes_nothing(fake_run, monkeypatch, capsys):
    tokens = {"access_token": FAKE_SECRETS["access_token"], "scope": SCOPE}
    monkeypatch.setattr(auth.requests, "post", lambda *args, **kwargs: FakeResponse(200, tokens))

    with pytest.raises(SystemExit) as stopped:
        auth.main()

    printed = capsys.readouterr()
    for secret in FAKE_SECRETS.values():
        assert secret not in str(stopped.value) + printed.out + printed.err
    assert not fake_run.exists()


def test_a_failed_api_check_prints_the_status_and_error_name_only(capsys):
    token = FAKE_SECRETS["access_token"]
    body = {"error": {"status": 401, "message": "Invalid access token"}, "echo": token}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(auth.requests, "get", lambda *args, **kwargs: FakeResponse(401, body))
        auth.check_api(token)

    printed = capsys.readouterr().out
    assert "HTTP 401 (Invalid access token)" in printed
    assert token not in printed


class UnreadableResponse:
    status_code = 502

    def json(self) -> dict:
        raise ValueError("not JSON")


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        # The token endpoint sends a string, the Web API sends an object.
        (FakeResponse(400, {"error": "invalid_grant", "error_description": "x"}), "invalid_grant"),
        (FakeResponse(401, {"error": {"status": 401, "message": "Bad token"}}), "Bad token"),
        (FakeResponse(500, {"unexpected": "shape"}), "unknown"),
        (FakeResponse(502, ["json", "but", "not", "an", "object"]), "unreadable response"),
        (UnreadableResponse(), "unreadable response"),
    ],
)
def test_error_name_is_the_short_name_never_the_whole_body(response, expected):
    assert auth.error_name(response) == expected


def test_the_callback_server_returns_the_code_and_logs_no_request(monkeypatch, capsys):
    # Python's HTTP server logs each request line by default, and the callback's
    # request line contains the code. This runs the real server to prove it stays quiet.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    code = FAKE_SECRETS["code"]

    def browser(_url: str) -> None:
        def visit() -> None:
            # A browser asks for the icon too. The server must turn that away and keep waiting.
            with pytest.raises(HTTPError):
                urlopen(f"http://127.0.0.1:{port}/favicon.ico", timeout=5)
            urlopen(f"{redirect_uri}?code={code}&state={STATE}", timeout=5).close()

        threading.Thread(target=visit, daemon=True).start()

    monkeypatch.setattr(auth.webbrowser, "open", browser)

    assert auth.wait_for_code("https://example.test/authorize", redirect_uri, STATE) == code

    printed = capsys.readouterr()
    assert code not in printed.out + printed.err
    assert "GET " not in printed.err
