"""Tests for the fake API response generator.

Most tests look at the responses in memory. The last few write to a temporary folder.
Nothing here touches data/ in the repo.
"""

import json
import re
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ingestion import fake_api
from ingestion.fake_api import build_responses, raw_path, write_responses

SEED = 1
DAYS = 7
PLAYED_AT_FORMAT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")


@pytest.fixture(scope="module")
def responses():
    return build_responses(SEED, DAYS)


def _to_ms(played_at: str) -> int:
    """Milliseconds since 1970, worked out a different way from the generator."""
    moment = datetime.strptime(played_at, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    return round(moment.timestamp() * 1000)


def _distinct_plays(responses) -> dict:
    """Every play that appears in any response, keyed the way the warehouse will key it."""
    return {
        (item["played_at"], item["track"]["id"]): item
        for _, response in responses
        for item in response["items"]
    }


# The shape of one response


def test_every_response_has_the_fields_of_a_real_one(responses):
    for _, response in responses:
        assert set(response) == {"href", "limit", "next", "cursors", "items"}
        assert len(response["items"]) <= 50
        for item in response["items"]:
            assert set(item) == {"track", "played_at", "context"}
            assert PLAYED_AT_FORMAT.fullmatch(item["played_at"])
            track = item["track"]
            assert track["id"] and track["name"] and track["duration_ms"] > 0
            assert track["external_ids"]["isrc"]
            assert track["album"]["id"] and track["album"]["name"]
            assert track["artists"]
            for artist in track["artists"]:
                assert artist["id"] and artist["name"]
            if item["context"] is not None:
                assert item["context"]["type"] in {"playlist", "album", "artist"}
                assert item["context"]["uri"].startswith("spotify:")


def test_items_are_newest_first_and_a_busy_week_fills_the_page(responses):
    for _, response in responses:
        played = [item["played_at"] for item in response["items"]]
        assert played == sorted(played, reverse=True)
    # At least one response must hit the 50-play limit, or the cap is never exercised.
    assert max(len(response["items"]) for _, response in responses) == 50


def test_cursors_point_at_the_newest_and_the_oldest_play(responses):
    full = [response for _, response in responses if response["items"]]
    assert full
    for response in full:
        assert response["cursors"]["after"] == str(_to_ms(response["items"][0]["played_at"]))
        assert response["cursors"]["before"] == str(_to_ms(response["items"][-1]["played_at"]))


def test_a_fetch_before_the_first_play_is_empty_with_null_cursors(responses):
    _, first = responses[0]
    assert first["items"] == []
    assert first["cursors"] is None
    assert first["next"] is None


# What a response holds, and how responses relate to each other


def test_each_response_is_the_last_50_plays_at_its_fetch_time(responses):
    every_played_at = sorted(played_at for played_at, _ in _distinct_plays(responses))
    for fetched_at, response in responses:
        cutoff = fetched_at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        visible = [played_at for played_at in every_played_at if played_at <= cutoff]
        expected = sorted(visible[-50:], reverse=True)
        assert [item["played_at"] for item in response["items"]] == expected


def test_fetches_are_an_hour_apart(responses):
    fetch_times = [fetched_at for fetched_at, _ in responses]
    gaps = {later - earlier for earlier, later in zip(fetch_times, fetch_times[1:], strict=False)}
    # Written out, not read from the generator's own constant, so changing the pace fails here.
    assert gaps == {timedelta(hours=1)}


def test_consecutive_responses_overlap(responses):
    rows = sum(len(response["items"]) for _, response in responses)
    # The same play shows up in many files. The loader has to collapse them.
    assert rows > len(_distinct_plays(responses)) * 2


# Determinism


def test_the_same_seed_gives_identical_responses():
    assert build_responses(SEED, DAYS) == build_responses(SEED, DAYS)


def test_a_different_seed_gives_different_responses(responses):
    assert build_responses(SEED + 1, DAYS) != responses


# The awkward cases seen in the live API. Checked on several seeds, so they are
# guaranteed by the generator and not luck with one seed.


@pytest.fixture(scope="module", params=[1, 2, 3])
def plays(request):
    return _distinct_plays(build_responses(request.param, DAYS))


def test_two_different_tracks_share_a_played_at(plays):
    tracks_per_moment = Counter(played_at for played_at, _ in plays)
    assert max(tracks_per_moment.values()) >= 2


def test_some_plays_have_no_context_and_some_do(plays):
    contexts = [item["context"] for item in plays.values()]
    assert any(context is None for context in contexts)
    assert any(context is not None for context in contexts)


def test_some_track_has_more_than_one_artist(plays):
    assert any(len(item["track"]["artists"]) > 1 for item in plays.values())


# Where the files go


def test_raw_path_is_a_folder_per_fetch_date_and_a_file_per_fetch():
    fetched_at = datetime(2026, 11, 1, 13, 0, 0, tzinfo=UTC)

    path = raw_path(Path("root"), fetched_at)

    assert path == Path("root/spotify_api/recently_played/dt=2026-11-01/20261101T130000Z.json")


def test_write_responses_saves_each_response_unchanged(tmp_path, responses):
    write_responses(tmp_path, responses)

    assert len(list(tmp_path.rglob("*.json"))) == len(responses)
    for fetched_at, response in responses:
        assert json.loads(raw_path(tmp_path, fetched_at).read_text()) == response


def _run_main(monkeypatch, *args: str) -> None:
    monkeypatch.setattr(sys, "argv", ["fake_api", *args])
    fake_api.main()


def test_main_writes_under_the_fake_root_whatever_raw_root_says(tmp_path, monkeypatch, capsys):
    real_raw_zone = tmp_path / "real"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RAW_ROOT", str(real_raw_zone))

    _run_main(monkeypatch, "--days", "1")

    written = list(tmp_path.rglob("*.json"))
    assert written
    fake_root = tmp_path / "data" / "fake" / "raw"
    assert all(path.is_relative_to(fake_root) for path in written)
    assert not real_raw_zone.exists()
    assert "fake responses" in capsys.readouterr().out


def test_main_has_no_option_to_write_somewhere_else(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit):
        _run_main(monkeypatch, "--out", str(tmp_path / "elsewhere"))

    assert "unrecognized arguments" in capsys.readouterr().err
    assert not list(tmp_path.rglob("*.json"))


def test_running_again_leaves_no_file_from_the_earlier_run(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _run_main(monkeypatch, "--days", "3")

    _run_main(monkeypatch, "--days", "1")

    one_day = build_responses(1, 1)
    expected = {raw_path(Path("data/fake/raw"), fetched_at) for fetched_at, _ in one_day}
    assert {path.relative_to(tmp_path) for path in tmp_path.rglob("*.json")} == expected
