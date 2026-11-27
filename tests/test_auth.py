"""Tests for the pure parts of the auth helper. No network, no real credentials."""

import stat
from urllib.parse import parse_qs, urlsplit

import pytest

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
