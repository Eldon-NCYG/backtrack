"""Tests for the auth helper. No network, no real credentials."""

import stat
from urllib.parse import parse_qs, urlsplit

import pytest

from ingestion import auth
from ingestion.auth import SCOPE, build_authorize_url, read_callback, save_to_env_file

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


def test_authorize_url_asks_for_one_scope_and_carries_the_state():
    url = build_authorize_url("fake-client-id", "http://127.0.0.1:8888/callback", STATE)

    params = parse_qs(urlsplit(url).query)
    assert params["scope"] == [SCOPE]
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


def test_a_full_run_saves_the_refresh_token_and_prints_no_credential(
    fake_run, monkeypatch, capsys
):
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
