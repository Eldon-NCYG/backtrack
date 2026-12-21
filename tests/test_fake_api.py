"""Tests for the fake API response generator.

Most tests look at the responses in memory. The last few write to a temporary folder.
Nothing here touches data/ in the repo.
"""

import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ingestion import fake_api, raw_zone
from ingestion import sync_recently_played as sync
from ingestion.fake_api import (
    build_playlist_answers,
    build_responses,
    raw_path,
    write_playlist_answers,
    write_responses,
)
from ingestion.raw_zone import playlist_path

ROOT = Path(__file__).resolve().parents[1]
SEED = 1
DAYS = 7
# The fingerprints of build_responses(1, 7) and build_playlist_answers(1, 7).
# See test_seed_1_still_gives_the_pinned_data.
PINNED_DIGEST = "a1ddbf0d31f426a424ac7ee8131fdb86ff4fd372fc5a96d6edc65b10dc879ad5"
PINNED_PLAYLIST_DIGEST = "3c198ec79f175cd7ae7c7a73ad0fe6206fc5a9571c40810922787bdf3abb6bdb"
PLAYED_AT_FORMAT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")


@pytest.fixture(scope="module")
def responses():
    return build_responses(SEED, DAYS)


@pytest.fixture(scope="module")
def answers():
    return build_playlist_answers(SEED, DAYS)


def _playlists_played_from(responses) -> list[str]:
    """Every playlist ID in any play's context, read without the generator's help."""
    found = []
    for _, response in responses:
        for item in response["items"]:
            context = item["context"]
            if context and context["type"] == "playlist":
                playlist_id = context["uri"].removeprefix("spotify:playlist:")
                if playlist_id not in found:
                    found.append(playlist_id)
    return found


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
            assert track["uri"] == f"spotify:track:{track['id']}"
            assert track["external_ids"]["isrc"]
            assert track["album"]["id"] and track["album"]["name"]
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", track["album"]["release_date"])
            assert track["artists"]
            for artist in track["artists"]:
                assert artist["id"] and artist["name"]
            if item["context"] is not None:
                kind = item["context"]["type"]
                assert kind in {"playlist", "album", "artist"}
                assert re.fullmatch(rf"spotify:{kind}:[A-Za-z0-9]{{22}}", item["context"]["uri"])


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


def test_build_response_takes_the_newest_50_up_to_and_including_the_fetch_time():
    # Sixty hand-made plays, one a minute from 12:00, so the expected answer is known
    # without trusting anything else the generator produced.
    plays = [
        {
            "played_at": datetime(2026, 11, 1, 12, minute, tzinfo=UTC),
            "track": {"id": f"track-{minute:02d}"},
            "context": None,
        }
        for minute in range(60)
    ]

    response = fake_api.build_response(plays, datetime(2026, 11, 1, 12, 54, tzinfo=UTC))

    # The play at 12:54 exactly is in, 12:55 onward hasn't happened, and only 50 fit.
    played = [item["track"]["id"] for item in response["items"]]
    assert played == [f"track-{minute:02d}" for minute in range(54, 4, -1)]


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


def test_seed_1_still_gives_the_pinned_data(responses, answers):
    # Two calls in one process can't show a difference between machines or Python
    # versions. A stored fingerprint can. If the generator was changed on purpose,
    # run the test, copy the new value from the failure message and say so in the PR.
    body = json.dumps([[fetched_at.isoformat(), r] for fetched_at, r in responses], sort_keys=True)
    assert hashlib.sha256(body.encode()).hexdigest() == PINNED_DIGEST
    rows = [[fetched_at.isoformat(), playlist_id, d] for fetched_at, playlist_id, d in answers]
    body = json.dumps(rows, sort_keys=True)
    assert hashlib.sha256(body.encode()).hexdigest() == PINNED_PLAYLIST_DIGEST


# Every value in a week is drawn, in order, from one seeded generator: the catalogue,
# then the playlists, then the plays. One more draw while the catalogue is built, or one
# fewer, shifts every ID, play and playlist that comes after it. So what a fake album
# carries may grow, but nothing below may move. Each fingerprint was taken from the
# generator on `main` at 1abced6, when a fake album was only an ID, a name and a release
# date, and is of the projection in _what_album_fields_must_not_move. Keyed by (seed, days).
WEEKS_BEFORE_THE_ALBUM_FIELDS = {
    (1, 7): "6b089e17db245239665b9fd716be5f7d2f19fba8b7e86bffe7c34dcb63ba6949",
    (2, 7): "6dfcd374b6eec18e4540583cd6f41c6312725c1bc189f0113922351c10a247f6",
    (7, 3): "e5561d6ae6b3b23e8d658bfb6613bf5dbc399bb60d70654dec4083ed901657b6",
    (1, 1): "18e3eed0396f3b7c2d07332c64172d177aca4b78056e943f14f4ad24133c9ff8",
}


def _what_album_fields_must_not_move(seed: int, days: int) -> dict:
    """The parts of a week that were there before albums gained their fields, spelled out.

    Left out on purpose, because they are what changed: the album's new fields, the
    `uri` on an artist, and the month and day of a release date (one album's date is now
    only a year, so only the year is here).
    """
    return {
        "responses": [
            {
                "file": raw_path(Path("root"), fetched_at).as_posix(),
                "cursors": response["cursors"],
                "plays": [
                    {
                        "played_at": item["played_at"],
                        "context": item["context"],
                        "track_id": item["track"]["id"],
                        "track_name": item["track"]["name"],
                        "track_uri": item["track"]["uri"],
                        "duration_ms": item["track"]["duration_ms"],
                        "explicit": item["track"]["explicit"],
                        "isrc": item["track"]["external_ids"]["isrc"],
                        "track_artists": [
                            [artist["id"], artist["name"]] for artist in item["track"]["artists"]
                        ],
                        "album_id": item["track"]["album"]["id"],
                        "album_name": item["track"]["album"]["name"],
                        "album_release_year": item["track"]["album"]["release_date"][:4],
                    }
                    for item in response["items"]
                ],
            }
            for fetched_at, response in build_responses(seed, days)
        ],
        "playlist_answers": [
            {
                "file": playlist_path(Path("root"), fetched_at, playlist_id).as_posix(),
                "details": details,
            }
            for fetched_at, playlist_id, details in build_playlist_answers(seed, days)
        ],
    }


@pytest.mark.parametrize(
    ("seed", "days"),
    list(WEEKS_BEFORE_THE_ALBUM_FIELDS),
    ids=[f"seed {seed}, {days} days" for seed, days in WEEKS_BEFORE_THE_ALBUM_FIELDS],
)
def test_the_plays_and_playlists_are_what_they_were_before_the_album_fields(seed, days):
    # The default week, and three others, so a change that happens to leave seed 1 alone
    # is still caught. If this fails, the generator took a draw it didn't take before:
    # fix the generator, don't copy a new value in.
    week = _what_album_fields_must_not_move(seed, days)
    assert week["responses"] and week["playlist_answers"]
    body = json.dumps(week, sort_keys=True)
    now = hashlib.sha256(body.encode()).hexdigest()
    assert now == WEEKS_BEFORE_THE_ALBUM_FIELDS[(seed, days)]


def test_the_same_seed_gives_identical_playlist_answers(answers):
    assert build_playlist_answers(SEED, DAYS) == answers
    assert build_playlist_answers(SEED + 1, DAYS) != answers


def test_separate_processes_write_identical_files(tmp_path):
    # Python shuffles the order of sets and dict hashes per process unless told not to.
    # Two runs with different hash seeds prove the output doesn't depend on that.
    outputs = []
    for hash_seed in ("1", "2"):
        folder = tmp_path / hash_seed
        folder.mkdir()
        subprocess.run(
            [sys.executable, "-m", "ingestion.fake_api", "--days", "2"],
            cwd=folder,
            env={"PYTHONPATH": str(ROOT), "PYTHONHASHSEED": hash_seed},
            check=True,
            capture_output=True,
        )
        files = sorted((folder / "data" / "fake" / "raw").rglob("*.json"))
        outputs.append([(path.relative_to(folder), path.read_bytes()) for path in files])

    assert outputs[0]
    assert outputs[0] == outputs[1]


# The awkward cases seen in the live API. Checked on several seeds, so they are
# guaranteed by the generator and not luck with one seed.


@pytest.fixture(scope="module", params=[1, 2, 3])
def plays(request):
    return _distinct_plays(build_responses(request.param, DAYS))


def test_two_different_tracks_share_a_played_at(plays):
    # plays is keyed on (played_at, track id), so two entries at one moment are two tracks.
    tracks_per_moment = Counter(played_at for played_at, _ in plays)
    shared = [moment for moment, count in tracks_per_moment.items() if count >= 2]
    assert len(shared) == 1
    # The pair sits in the middle of the week, inside full responses, not at an edge.
    every_moment = sorted(tracks_per_moment)
    position = every_moment.index(shared[0]) / len(every_moment)
    assert 0.4 < position < 0.6


def test_some_plays_have_no_context_and_some_do(plays):
    contexts = [item["context"] for item in plays.values()]
    assert any(context is None for context in contexts)
    assert any(context is not None for context in contexts)


def test_some_track_has_more_than_one_artist(plays):
    assert any(len(item["track"]["artists"]) > 1 for item in plays.values())


# The playlists, and the details the sync would have saved about them


def test_every_playlist_answer_has_the_fields_of_a_real_one_and_no_track_list(answers):
    assert answers
    for _, playlist_id, details in answers:
        # The fields a real answer had on 2026-11-30, with the sync's filter applied.
        assert set(details) == {
            "collaborative",
            "description",
            "external_urls",
            "id",
            "images",
            "name",
            "owner",
            "public",
            "snapshot_id",
            "uri",
        }
        assert details["id"] == playlist_id
        assert re.fullmatch(r"[A-Za-z0-9]{22}", playlist_id)
        assert details["uri"] == f"spotify:playlist:{playlist_id}"
        assert details["name"]
        assert isinstance(details["public"], bool)
        assert isinstance(details["collaborative"], bool)
        assert re.fullmatch(r"[A-Za-z0-9]{32}", details["snapshot_id"])
        assert set(details["external_urls"]) == {"spotify"}
        assert set(details["owner"]) == {
            "display_name",
            "external_urls",
            "href",
            "id",
            "type",
            "uri",
        }
        assert details["description"] is None or isinstance(details["description"], str)
        assert len(details["images"]) <= 1
        for image in details["images"]:
            assert set(image) == {"height", "url", "width"}
            # Invented pictures live on a reserved domain, never on Spotify's image server.
            assert image["url"].startswith("https://images.example/")


def test_each_response_gets_an_answer_for_every_readable_playlist_it_holds(responses, answers):
    asked_about = set(_playlists_played_from(responses))
    never_answered = asked_about - {playlist_id for _, playlist_id, _ in answers}
    answered_at = {}
    for fetched_at, playlist_id, _ in answers:
        answered_at.setdefault(fetched_at, []).append(playlist_id)

    for fetched_at, response in responses:
        # The real sync's own function says which playlists it would ask about, and in
        # what order. The fake answers must be exactly those, minus the unreadable one.
        wanted = sync.playlist_ids(json.dumps(response).encode())
        readable = [playlist_id for playlist_id in wanted if playlist_id not in never_answered]
        assert answered_at.get(fetched_at, []) == readable

    # And the sync's function reads every fake playlist context: none is skipped as odd.
    assert {
        playlist_id
        for _, response in responses
        for playlist_id in sync.playlist_ids(json.dumps(response).encode())
    } == asked_about


@pytest.fixture(scope="module", params=[1, 2, 3])
def week(request):
    """A default week on one seed: its responses and its playlist answers."""
    return build_responses(request.param, DAYS), build_playlist_answers(request.param, DAYS)


def test_every_playlist_play_is_from_one_of_three_playlists(week):
    responses, _ = week

    assert len(_playlists_played_from(responses)) == 3


def test_one_playlist_played_from_never_gets_an_answer(week):
    responses, answers = week
    answered = {playlist_id for _, playlist_id, _ in answers}

    # Like a playlist made by Spotify, which a development mode app can't read.
    assert len(set(_playlists_played_from(responses)) - answered) == 1
    assert len(answered) == 2


def test_one_playlist_is_renamed_part_way_and_never_switches_back(week):
    _, answers = week
    names, snapshots = {}, {}
    for _, playlist_id, details in answers:  # oldest fetch first
        names.setdefault(playlist_id, []).append(details["name"])
        snapshots.setdefault(playlist_id, []).append(details["snapshot_id"])

    renamed = [playlist_id for playlist_id, seen in names.items() if len(set(seen)) > 1]
    assert len(renamed) == 1
    seen = names[renamed[0]]
    old, new = seen[0], seen[-1]
    assert old != new
    # One switch: every answer before it has the old name, every one after it the new.
    switch = seen.index(new)
    assert 0 < switch < len(seen)
    assert seen == [old] * switch + [new] * (len(seen) - switch)
    # A changed playlist has a new snapshot_id, and it changes at the same answer.
    changed = snapshots[renamed[0]]
    assert changed[0] != changed[-1]
    assert changed == [changed[0]] * switch + [changed[-1]] * (len(seen) - switch)

    for playlist_id in names:
        if playlist_id != renamed[0]:
            assert len(set(names[playlist_id])) == 1
            assert len(set(snapshots[playlist_id])) == 1


def test_one_answered_playlist_is_private_and_one_is_public(week):
    _, answers = week
    public = {playlist_id: details["public"] for _, playlist_id, details in answers}

    assert sorted(public.values()) == [False, True]


def test_the_private_playlist_has_no_cover_and_no_description(week):
    # Spotify's docs allow an empty image list and a null description. A loader that
    # reads images[0] would pass on a playlist with a cover and fail on one without.
    _, answers = week
    private = [details for _, _, details in answers if not details["public"]]
    public = [details for _, _, details in answers if details["public"]]

    assert private and public
    assert all(d["images"] == [] and d["description"] is None for d in private)
    assert all(len(d["images"]) == 1 and isinstance(d["description"], str) for d in public)
    # The plain case, an empty description, and a written one are both in the data.
    assert {d["description"] for d in public} == {"", "Renamed part-way through the week."}


def test_a_default_week_has_every_playlist_case_on_fifty_seeds():
    # The comment in the generator says this isn't proven, only tested. This is the test.
    for seed in range(50):
        responses = build_responses(seed, DAYS)
        answers = build_playlist_answers(seed, DAYS)
        names = {}
        for _, playlist_id, details in answers:
            names.setdefault(playlist_id, set()).add(details["name"])

        assert len(_playlists_played_from(responses)) == 3, seed
        assert sorted(len(seen) for seen in names.values()) == [1, 2], seed


def test_seed_1s_first_day_has_nine_answers_and_already_shows_the_rename():
    # A short run is the default for some tests, so its size is written down here and
    # not read back from the generator. Not every seed's first day has the rename.
    answers = build_playlist_answers(SEED, 1)

    assert len(answers) == 9
    assert len({playlist_id for _, playlist_id, _ in answers}) == 1
    assert len({details["name"] for _, _, details in answers}) == 2


def test_changing_one_answer_leaves_the_others_alone():
    answers = build_playlist_answers(SEED, DAYS)
    _, playlist_id, first = answers[0]
    first["owner"]["id"] = "changed"
    first["external_urls"]["spotify"] = "changed"

    others = [details for _, other_id, details in answers[1:] if other_id == playlist_id]
    assert others
    assert all(details["owner"]["id"] == "fake_listener" for details in others)
    assert all(details["external_urls"]["spotify"] != "changed" for details in others)
    # And a fresh build is untouched, so nothing was changed inside the generator.
    assert build_playlist_answers(SEED, DAYS)[0][2]["owner"]["id"] == "fake_listener"


def test_adr_0006_quotes_the_generators_own_numbers(responses):
    plays = len(_distinct_plays(responses))
    rows = sum(len(response["items"]) for _, response in responses)
    adr = (ROOT / "docs" / "adr" / "0006-sync-keeps-no-cursor.md").read_text()

    files = len(responses)
    assert f"In the fake data, {plays} plays appear as {rows:,} rows across {files} files." in adr


# Where the files go


def test_raw_path_is_a_folder_per_fetch_date_and_a_file_per_fetch():
    fetched_at = datetime(2026, 11, 1, 13, 0, 0, tzinfo=UTC)

    path = raw_path(Path("root"), fetched_at)

    assert path == Path("root/spotify_api/recently_played/dt=2026-11-01/20261101T130000Z.json")


def test_playlist_path_is_a_folder_per_fetch_date_and_a_file_per_fetch_and_playlist():
    fetched_at = datetime(2026, 11, 1, 23, 59, 59, tzinfo=UTC)

    path = raw_zone.playlist_path(Path("root"), fetched_at, "Mix0000000000000000001")

    assert path == Path(
        "root/spotify_api/playlists/dt=2026-11-01/20261101T235959Z_Mix0000000000000000001.json"
    )


def test_write_responses_saves_each_response_unchanged(tmp_path, responses):
    write_responses(tmp_path, responses)

    assert len(list(tmp_path.rglob("*.json"))) == len(responses)
    for fetched_at, response in responses:
        assert json.loads(raw_path(tmp_path, fetched_at).read_text()) == response


def test_write_playlist_answers_saves_each_answer_unchanged(tmp_path, answers):
    write_playlist_answers(tmp_path, answers)

    assert len(list(tmp_path.rglob("*.json"))) == len(answers)
    for fetched_at, playlist_id, details in answers:
        saved = playlist_path(tmp_path, fetched_at, playlist_id)
        assert json.loads(saved.read_text()) == details
    # Indented and ending in a newline, the same bytes on every machine.
    assert saved.read_bytes() == json.dumps(details, indent=2).encode() + b"\n"


def test_the_generator_and_the_sync_share_the_playlist_path_function():
    assert fake_api.playlist_path is raw_zone.playlist_path
    assert sync.playlist_path is raw_zone.playlist_path


def _run_main(monkeypatch, *args: str) -> None:
    monkeypatch.setattr(sys, "argv", ["fake_api", *args])
    fake_api.main()


def _playlist_files_the_plays_on_disk_call_for(root: Path) -> set[Path]:
    """The playlist files that should sit beside the plays files under root.

    Worked out from the files themselves with the real sync's own function, not from
    the generator: for each plays file, one file per playlist it holds, with the same
    fetch time. A playlist with no file anywhere is taken to be the unreadable one.
    """
    plays_folder = root / "spotify_api" / "recently_played"
    playlist_folder = root / "spotify_api" / "playlists"
    answered = {path.stem.partition("_")[2] for path in playlist_folder.rglob("*.json")}
    expected = set()
    for plays_file in plays_folder.rglob("*.json"):
        for playlist_id in sync.playlist_ids(plays_file.read_bytes()):
            if playlist_id in answered:
                name = f"{plays_file.stem}_{playlist_id}.json"
                expected.add(playlist_folder / plays_file.parent.name / name)
    return expected


def test_main_writes_the_playlist_answers_beside_the_plays(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    _run_main(monkeypatch)

    fake_root = Path("data/fake/raw")
    plays = {raw_path(fake_root, fetched_at) for fetched_at, _ in build_responses(SEED, DAYS)}
    playlists = {
        playlist_path(fake_root, fetched_at, playlist_id)
        for fetched_at, playlist_id, _ in build_playlist_answers(SEED, DAYS)
    }
    assert playlists
    assert {path.relative_to(tmp_path) for path in tmp_path.rglob("*.json")} == plays | playlists
    for path in playlists:
        assert path.parts[:5] == ("data", "fake", "raw", "spotify_api", "playlists")
    # The same set, worked out from the plays files on disk and not from the generator.
    assert playlists == _playlist_files_the_plays_on_disk_call_for(fake_root)
    assert len(playlists) == 154  # seed 1's default week, written down
    # The summary says what was written, so a run with no playlist files is noticed.
    printed = capsys.readouterr().out
    assert f"Playlist answers: {len(playlists)}" in printed
    assert "3 playlists played from, 1 never readable, 1 renamed part-way" in printed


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


def test_main_refuses_to_clean_up_through_a_symlink(tmp_path, monkeypatch, capsys):
    # If data/fake/raw pointed at a real raw zone, the clean-up would delete real plays.
    real = tmp_path / "real_raw" / "spotify_api" / "recently_played"
    real.mkdir(parents=True)
    (real / "keep.json").write_text("{}")
    (tmp_path / "data" / "fake").mkdir(parents=True)
    (tmp_path / "data" / "fake" / "raw").symlink_to(tmp_path / "real_raw")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit, match="symlink"):
        _run_main(monkeypatch, "--days", "1")

    assert [path.name for path in real.iterdir()] == ["keep.json"]


@pytest.mark.parametrize("folder", ["recently_played", "playlists"])
def test_main_refuses_when_either_folder_it_cleans_is_a_symlink(
    tmp_path, monkeypatch, capsys, folder
):
    # The same danger one level down: only the folder it is about to delete is a link.
    real = tmp_path / "real_raw" / folder
    real.mkdir(parents=True)
    (real / "keep.json").write_text("{}")
    fake_source = tmp_path / "data" / "fake" / "raw" / "spotify_api"
    fake_source.mkdir(parents=True)
    (fake_source / folder).symlink_to(real)
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit, match="symlink"):
        _run_main(monkeypatch, "--days", "1")

    assert [path.name for path in real.iterdir()] == ["keep.json"]
    # Refused before anything was written or deleted, in either folder.
    assert not list(fake_source.rglob("*.json"))


def test_the_make_target_runs_the_generator(tmp_path):
    # -n prints what make would run without running it, so this needs no virtualenv.
    (tmp_path / "Makefile").write_text((ROOT / "Makefile").read_text())

    result = subprocess.run(
        ["make", "--no-print-directory", "-n", "fake", "PY=python"],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == "python -m ingestion.fake_api"


def test_running_again_leaves_no_file_from_the_earlier_run(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _run_main(monkeypatch, "--days", "3")

    _run_main(monkeypatch, "--days", "1")

    fake_root = Path("data/fake/raw")
    expected = {raw_path(fake_root, fetched_at) for fetched_at, _ in build_responses(1, 1)}
    expected |= {
        playlist_path(fake_root, fetched_at, playlist_id)
        for fetched_at, playlist_id, _ in build_playlist_answers(1, 1)
    }
    assert {path.relative_to(tmp_path) for path in tmp_path.rglob("*.json")} == expected
    # Checked a second way, from the files themselves: nine playlist files, each beside
    # a plays file that holds that playlist.
    on_disk = {path.relative_to(tmp_path) for path in (tmp_path / fake_root).rglob("*_*.json")}
    assert len(on_disk) == 9
    assert on_disk == _playlist_files_the_plays_on_disk_call_for(fake_root)
