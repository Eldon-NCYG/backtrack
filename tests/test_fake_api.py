"""Tests for the fake API response generator.

Most tests look at the responses in memory. The last few write to a temporary folder.
Nothing here touches data/ in the repo.
"""

import hashlib
import json
import random
import re
import subprocess
import sys
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from ingestion import fake as make_fake
from ingestion import raw_zone
from ingestion.api import fake_api
from ingestion.api import sync_recently_played as sync
from ingestion.api.fake_api import (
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
# See test_seed_1_still_gives_the_pinned_data. The first changed on 2026-12-21, when the
# albums gained the fields a real one carries. The playlists' did not, and what else did
# not is pinned by test_the_plays_and_playlists_are_what_they_were_before_the_album_fields.
PINNED_DIGEST = "d6a33410a8eb128d670fcbe9b743f6900bf7cc52953495ba8f830c3d3fb38d6a"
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
            # The album has a test of its own: test_every_album_has_the_fields_of_a_real_one.
            assert track["album"]["id"] and track["album"]["name"]
            assert track["artists"]
            for artist in track["artists"]:
                # The short artist object a real play carries, in a track's list and an album's.
                assert set(artist) == {"id", "name", "uri"}
                assert artist["id"] and artist["name"]
                assert artist["uri"] == f"spotify:artist:{artist['id']}"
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
    # Two runs with different hash seeds prove the output doesn't depend on that. Each
    # also runs in a time zone of its own, 12 or 13 hours apart: my laptop is on Auckland
    # time and CI on UTC, and the same seed must write the same bytes on both.
    outputs = []
    for hash_seed, time_zone in (("1", "UTC"), ("2", "Pacific/Auckland")):
        folder = tmp_path / hash_seed
        folder.mkdir()
        subprocess.run(
            [sys.executable, "-m", "ingestion.fake", "--days", "2"],
            cwd=folder,
            env={"PYTHONPATH": str(ROOT), "PYTHONHASHSEED": hash_seed, "TZ": time_zone},
            check=True,
            capture_output=True,
        )
        # Everything `make fake` writes: the fake raw zone, and the fake export beside it.
        files = sorted((folder / "data" / "fake").rglob("*.json"))
        outputs.append([(path.relative_to(folder), path.read_bytes()) for path in files])

    assert outputs[0]
    for written_to in ("raw", "export"):
        assert [path for path, _ in outputs[0] if path.parts[:3] == ("data", "fake", written_to)]
    # The cleaned export in the fake raw zone is among them.
    assert [path for path, _ in outputs[0] if path.parts[2:4] == ("raw", "spotify_export")]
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


# The albums. A real play carries its album whole, and the track, album and artist models
# (phase 2, step 4) are built from it, so a fake album has to carry the same fields.

# The album fields a real play had on 2026-12-21 that the models read, plus the ID.
ALBUM_FIELDS = {
    "album_type",
    "artists",
    "id",
    "images",
    "name",
    "release_date",
    "release_date_precision",
    "total_tracks",
    "uri",
}
# What a release date looks like at each precision Spotify's docs allow.
RELEASE_DATE_FORMS = {"day": r"\d{4}-\d{2}-\d{2}", "month": r"\d{4}-\d{2}", "year": r"\d{4}"}


def _every_album_copy(responses) -> list[dict]:
    """The album on every row of every response: one copy per sighting, repeats and all."""
    return [item["track"]["album"] for _, response in responses for item in response["items"]]


def _albums_played(plays) -> dict[str, dict]:
    """Each album that some play in the week is from, by its ID."""
    return {item["track"]["album"]["id"]: item["track"]["album"] for item in plays.values()}


def _tracks_played_from(plays, album: dict) -> list[dict]:
    """The tracks of one album that were played in the week."""
    return [item["track"] for item in plays.values() if item["track"]["album"]["id"] == album["id"]]


def test_every_album_has_the_fields_of_a_real_one(responses):
    copies = _every_album_copy(responses)
    assert copies
    for album in copies:
        assert set(album) == ALBUM_FIELDS
        assert re.fullmatch(r"[A-Za-z0-9]{22}", album["id"])
        assert album["uri"] == f"spotify:album:{album['id']}"
        assert album["name"]
        assert album["album_type"] in {"album", "single", "compilation"}
        assert type(album["total_tracks"]) is int and album["total_tracks"] >= 1

        # The precision says how much of the date is there, and the date agrees with it.
        precision = album["release_date_precision"]
        assert precision in RELEASE_DATE_FORMS
        assert re.fullmatch(RELEASE_DATE_FORMS[precision], album["release_date"])
        if precision == "day":
            date.fromisoformat(album["release_date"])  # a real day, not 2026-13-45

        # The album's own artists, which need not be its tracks' artists.
        assert album["artists"]
        for artist in album["artists"]:
            assert set(artist) == {"id", "name", "uri"}
            assert re.fullmatch(r"[A-Za-z0-9]{22}", artist["id"]) and artist["name"]
            assert artist["uri"] == f"spotify:artist:{artist['id']}"

        assert isinstance(album["images"], list)
        for image in album["images"]:
            assert set(image) == {"height", "url", "width"}
            assert type(image["width"]) is int and image["width"] > 0
            assert image["height"] == image["width"]  # covers are square
            # Invented pictures live on a reserved domain, never on Spotify's image server.
            assert image["url"].startswith("https://images.example/")
        widths = [image["width"] for image in album["images"]]
        # Widest first, with no size twice: the models take images[0] as the cover.
        assert widths == sorted(set(widths), reverse=True)
        assert len({image["url"] for image in album["images"]}) == len(album["images"])


def test_every_copy_of_an_album_is_identical_across_all_responses(responses):
    # An album is repeated on every play of every one of its tracks, in every response
    # that holds the play. The staging models keep one copy, so the copies must agree.
    copies, tracks = {}, {}
    for _, response in responses:
        for item in response["items"]:
            album = item["track"]["album"]
            # As text, the way a copy sits in a file, so two copies are compared by what
            # they say and not by being the one object in memory.
            copies.setdefault(album["id"], set()).add(json.dumps(album, sort_keys=True))
            tracks.setdefault(album["id"], set()).add(item["track"]["id"])

    assert len(copies) > 3
    assert all(len(seen) == 1 for seen in copies.values())
    # Some album is on several tracks, so "identical" was tested across tracks too.
    assert max(len(on_album) for on_album in tracks.values()) > 1


def test_no_album_has_more_tracks_in_the_week_than_its_total_tracks(responses):
    tracks = {}
    for _, response in responses:
        for item in response["items"]:
            album = item["track"]["album"]
            tracks.setdefault((album["id"], album["total_tracks"]), set()).add(item["track"]["id"])

    for (_, total_tracks), on_album in tracks.items():
        assert len(on_album) <= total_tracks


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_total_tracks_is_the_number_of_tracks_the_catalogue_puts_on_the_album(seed):
    # A week plays only some of an album's tracks, so the responses can only say the count
    # is big enough (the test above). The exact count is checked against the catalogue the
    # week is drawn from.
    catalogue = fake_api.build_catalogue(random.Random(seed))
    on_album = Counter(track["album"]["id"] for track in catalogue)
    assert len(on_album) > 3
    for track in catalogue:
        assert track["album"]["total_tracks"] == on_album[track["album"]["id"]]


def test_one_album_played_is_a_compilation_whose_artist_is_on_none_of_its_tracks(plays):
    albums = _albums_played(plays)
    compilations = [album for album in albums.values() if album["album_type"] == "compilation"]
    assert len(compilations) == 1
    album_artists = {artist["id"] for artist in compilations[0]["artists"]}
    assert album_artists

    its_tracks = _tracks_played_from(plays, compilations[0])
    assert its_tracks  # it was played: `plays` holds only what a response returned
    credited = {artist["id"] for track in its_tracks for artist in track["artists"]}
    assert credited and not album_artists & credited
    # More than asked: the album artist is on no track at all in the week, so it reaches
    # the warehouse through the album's own list and nowhere else.
    on_any_track = {a["id"] for item in plays.values() for a in item["track"]["artists"]}
    assert not album_artists & on_any_track

    # The compilation is the exception. Every other album's own artist is on its tracks.
    others = [album for album in albums.values() if album["album_type"] != "compilation"]
    assert others
    for album in others:
        assert len(album["artists"]) == 1
        for track in _tracks_played_from(plays, album):
            # The whole object, not only the ID: an artist has one name and one URI
            # wherever it is listed, in an album's list or a track's.
            assert album["artists"][0] in track["artists"]


def test_one_album_played_has_a_release_date_that_is_only_a_year(plays):
    albums = _albums_played(plays).values()
    year_only = [album for album in albums if album["release_date_precision"] == "year"]
    assert len(year_only) == 1
    assert re.fullmatch(r"\d{4}", year_only[0]["release_date"])
    assert _tracks_played_from(plays, year_only[0])

    # The rest are the plain case, a full date.
    others = [album for album in albums if album["release_date_precision"] != "year"]
    assert others
    assert {album["release_date_precision"] for album in others} == {"day"}
    assert all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", album["release_date"]) for album in others)


def test_one_album_played_has_no_images(plays):
    # A model that takes the first image as the cover gets nothing here, and has to give
    # a null and not fail. The playlists have the same case (the private one).
    albums = _albums_played(plays).values()
    bare = [album for album in albums if album["images"] == []]
    assert len(bare) == 1
    assert _tracks_played_from(plays, bare[0])

    # The rest have a cover in the three sizes a real one comes in, written down here.
    others = [album for album in albums if album["images"]]
    assert others
    assert all([image["width"] for image in album["images"]] == [640, 300, 64] for album in others)


def test_the_three_awkward_albums_are_three_different_albums(plays):
    # Each case on its own album, so a model that gets one wrong can't hide behind another.
    albums = _albums_played(plays).values()
    awkward = Counter()
    for album in albums:
        awkward[album["id"]] += album["album_type"] == "compilation"
        awkward[album["id"]] += album["release_date_precision"] == "year"
        awkward[album["id"]] += album["images"] == []

    assert sorted(count for count in awkward.values() if count) == [1, 1, 1]
    # And the week still has the plain kinds, an album and a single, beside the compilation.
    assert {album["album_type"] for album in albums} == {"album", "single", "compilation"}


def test_a_default_week_plays_every_awkward_album_on_fifty_seeds():
    # The awkward albums are the first three played, so a week has all three whenever it
    # plays three albums. That a default week does isn't proven, only tested. Here.
    for seed in range(50):
        albums = _albums_played(_distinct_plays(build_responses(seed, DAYS))).values()

        compilation = [album["id"] for album in albums if album["album_type"] == "compilation"]
        year_only = [a["id"] for a in albums if a["release_date_precision"] == "year"]
        bare = [album["id"] for album in albums if album["images"] == []]
        assert [len(compilation), len(year_only), len(bare)] == [1, 1, 1], seed
        assert len({*compilation, *year_only, *bare}) == 3, seed


def test_an_album_is_the_same_in_a_short_run_as_in_the_whole_week():
    # The awkward albums are picked by the order of play, and a shorter run is the start
    # of a longer one. So an album can't be a compilation in one and plain in the other.
    short = _albums_played(_distinct_plays(build_responses(SEED, 2)))
    whole = _albums_played(_distinct_plays(build_responses(SEED, DAYS)))

    assert len(short) > 3
    assert all(whole[album_id] == album for album_id, album in short.items())
    assert {album["album_type"] for album in short.values()} >= {"compilation"}


def test_the_awkward_albums_are_the_first_three_played_in_that_order(plays):
    # Read from the plays and not the generator.
    first_played = {}
    for _, item in sorted(plays.items()):  # keyed on (played_at, track id), so oldest first
        first_played.setdefault(item["track"]["album"]["id"], item["track"]["album"])
    first, second, third, *rest = first_played.values()
    assert first["album_type"] == "compilation"
    assert second["release_date_precision"] == "year"
    assert third["images"] == []
    assert rest
    for album in rest:
        assert album["album_type"] != "compilation"
        assert album["release_date_precision"] == "day"
        assert album["images"]


def test_the_data_sources_doc_says_what_a_fake_album_carries_and_which_are_awkward():
    doc = (ROOT / "docs" / "data-sources.md").read_text(encoding="utf-8")
    paragraph = next(p for p in doc.split("\n\n") if p.startswith("A fake album carries"))

    # Every field the generator writes beyond the ID and the name, and no other.
    assert set(re.findall(r"`(\w+)`", paragraph)) == ALBUM_FIELDS - {"id", "name"}
    # Word for word. test_the_awkward_albums_are_the_first_three_played_in_that_order
    # checks the generator does what this says.
    assert (
        "The first three albums played in a fake week are awkward on purpose: a compilation "
        "whose album artist is on none of its tracks, an album whose release date is only a "
        "year, and an album with no images."
    ) in paragraph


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
    monkeypatch.setattr(sys, "argv", ["fake", *args])
    make_fake.main()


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


def _lookup_files(fake_root: Path, seed: int, days: int) -> set[Path]:
    """Where `make fake` writes its fake answers to the track lookups, for a seed and days."""
    from ingestion.export import fake_export
    from ingestion.lookups import fake_tracks
    from ingestion.raw_zone import track_path

    responses = build_responses(seed, days)
    answers = fake_tracks.build_answers(seed, fake_export.build_export(seed, responses), responses)
    return {track_path(fake_root, answer.track_id, answer.found) for answer in answers}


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
    # The fake answers to the track lookups sit beside them, in a folder of their own
    # (tests/test_fake_tracks.py holds what they are).
    lookups = _lookup_files(fake_root, SEED, DAYS)
    assert len(lookups) == 5
    # The API's part of the fake raw zone holds these and nothing else. The fake download
    # is written beside the zone, and its cleaned copy lands in a folder of its own inside
    # it (tests/test_fake_export.py holds what both are, and that nothing else is there).
    in_the_raw_zone = (tmp_path / fake_root / "spotify_api").rglob("*.json")
    assert {path.relative_to(tmp_path) for path in in_the_raw_zone} == (
        plays | playlists | lookups
    )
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
    # Under data/fake: the fake raw zone, and the fake export beside it.
    fake_folder = tmp_path / "data" / "fake"
    assert all(path.is_relative_to(fake_folder) for path in written)
    assert [path for path in written if path.is_relative_to(fake_folder / "raw")]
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

    assert result.stdout.strip() == "python -m ingestion.fake"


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
    # The API's files in the fake raw zone, and the fake answers to the track lookups
    # beside them. The export's are checked in tests/test_fake_export.py.
    lookups = _lookup_files(fake_root, 1, 1)
    assert lookups
    api = tmp_path / fake_root / "spotify_api"
    assert {path.relative_to(tmp_path) for path in api.rglob("*.json")} == expected | lookups
    # Checked a second way, from the files themselves: nine playlist files, each beside
    # a plays file that holds that playlist.
    on_disk = {path.relative_to(tmp_path) for path in api.rglob("*_*.json")}
    assert len(on_disk) == 9
    assert on_disk == _playlist_files_the_plays_on_disk_call_for(fake_root)
