"""Tests for the fake answers to the track lookups, which `make fake` writes.

Invented data only: the fake API's week, the fake export built from it, and the answers
built from both. Nothing here reads RAW_ROOT or touches real plays.
"""

import hashlib
import json
import sys
from pathlib import Path

import pytest

from ingestion import fake as make_fake
from ingestion import zones
from ingestion.api import fake_api
from ingestion.export import fake_export
from ingestion.lookups import fake_tracks, load_tracks
from ingestion.raw_zone import EXPORT_DIR, PLAYLIST_DIR, SOURCE_DIR, TRACK_DIR, track_path

# The default fake week, its export and its answers, built once.
WEEK = fake_api.build_responses(seed=1, days=7)
EXPORT = fake_export.build_export(1, WEEK)
ANSWERS = fake_tracks.build_answers(1, EXPORT, WEEK)
RECORDS = [record for _, records in EXPORT for record in records]
API_TRACKS = {item["track"]["id"]: item["track"] for _, r in WEEK for item in r["items"]}
TRACK_URI = "spotify:track:"


def played_only_in_the_export(records, api_tracks) -> list[str]:
    """The track IDs the export plays and the API never returned, worked out here."""
    ids = []
    for record in sorted(records, key=lambda record: record["ts"]):
        uri = record["spotify_track_uri"]
        if uri is None:
            continue
        track_id = uri.removeprefix(TRACK_URI)
        if track_id not in api_tracks and track_id not in ids:
            ids.append(track_id)
    return ids


OWN = played_only_in_the_export(RECORDS, API_TRACKS)


@pytest.fixture
def made(tmp_path, monkeypatch, capsys):
    """`make fake` run once in an empty folder. Gives what it printed."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["fake"])
    make_fake.main()
    return capsys.readouterr().out


def digests(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def on_disk(found: bool) -> dict[str, dict]:
    """The answers `make fake` wrote in one of the two folders, by the ID in the name."""
    folder = track_path(zones.FAKE_RAW_ROOT, "x", found).parent
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(folder.glob("*.json"))
    }


# AC9: most answered, at least one not found, at least one not looked up yet.


def test_the_default_week_has_most_tracks_found_one_not_found_and_one_not_looked_up():
    found = [answer.track_id for answer in ANSWERS if answer.found]
    not_found = [answer.track_id for answer in ANSWERS if not answer.found]
    not_looked_up = [track_id for track_id in OWN if track_id not in found + not_found]

    assert len(OWN) == 6
    assert (len(found), len(not_found), len(not_looked_up)) == (4, 1, 1)
    # Each track once, and every answer is for one of the export's own tracks.
    assert len(set(found + not_found)) == len(ANSWERS) == 5
    assert set(found + not_found) < set(OWN)


def test_no_answer_is_for_a_track_the_fake_api_returned_or_one_the_export_never_plays():
    for answer in ANSWERS:
        assert answer.track_id not in API_TRACKS
        assert answer.track_id in OWN


def test_the_cases_are_picked_by_the_order_of_first_play_not_by_chance():
    # The last own track to be first played is not looked up, the one before it is not
    # found, and the rest are found, in that order.
    assert [answer.track_id for answer in ANSWERS] == OWN[:-1]
    assert [answer.found for answer in ANSWERS] == [True, True, True, True, False]


@pytest.mark.parametrize("seed", range(1, 13))
def test_every_seed_whose_export_plays_four_own_tracks_has_all_the_cases(seed):
    week = fake_api.build_responses(seed=seed, days=7)
    export = fake_export.build_export(seed, week)
    answers = fake_tracks.build_answers(seed, export, week)
    api_tracks = {item["track"]["id"] for _, r in week for item in r["items"]}
    own = played_only_in_the_export([r for _, records in export for r in records], api_tracks)

    assert len(own) >= 4, "this seed's export plays too few of its own tracks to say"
    found = [answer for answer in answers if answer.found]
    assert len(found) == len(own) - 2 >= 2
    assert sum(1 for answer in answers if not answer.found) == 1
    assert len(own) - len(answers) == 1
    assert sum(1 for answer in found if answer.answer["id"] != answer.track_id) == 1


def test_an_export_with_few_own_tracks_still_gives_answers_without_failing():
    def export_of(count: int):
        records = [
            {
                "ts": f"2019-03-10T10:{number:02d}:00Z",
                "spotify_track_uri": f"{TRACK_URI}InventedOwnTrack{number:06d}",
                "master_metadata_track_name": f"Invented {number}",
                "master_metadata_album_artist_name": "Invented Artist",
                "master_metadata_album_album_name": "Invented Album",
            }
            for number in range(count)
        ]
        return [("Streaming_History_Audio_2019.json", records)]

    kinds = {}
    for count in range(5):
        answers = fake_tracks.build_answers(1, export_of(count), [])
        relinked = sum(1 for a in answers if a.found and a.answer["id"] != a.track_id)
        kinds[count] = (
            sum(1 for a in answers if a.found),
            sum(1 for a in answers if not a.found),
            count - len(answers),
            relinked,
        )

    # (found, not found, not looked up, of the found: relinked)
    assert kinds == {
        0: (0, 0, 0, 0),
        1: (0, 0, 1, 0),
        2: (0, 1, 1, 0),
        3: (1, 1, 1, 0),
        4: (2, 1, 1, 1),
    }


# What an answer holds.


def test_a_found_answer_has_the_fields_a_fake_api_track_has():
    api_track = next(iter(API_TRACKS.values()))
    for answer in (a for a in ANSWERS if a.found):
        track = answer.answer
        assert list(track) == list(api_track)
        assert list(track["album"]) == list(api_track["album"])
        assert [list(artist) for artist in track["artists"]] == [list(api_track["artists"][0])]
        assert list(track["external_ids"]) == ["isrc"]
        assert track["uri"] == f"{TRACK_URI}{track['id']}"
        assert track["album"]["artists"] == track["artists"]
        images = track["album"]["images"]
        assert [image["width"] for image in images] == [640, 300, 64]
        assert all(image["url"].startswith("https://images.example/") for image in images)


def test_a_found_answer_names_the_track_its_artist_and_its_album_as_the_export_does():
    named = {
        record["spotify_track_uri"].removeprefix(TRACK_URI): (
            record["master_metadata_track_name"],
            record["master_metadata_album_artist_name"],
            record["master_metadata_album_album_name"],
        )
        for record in RECORDS
        if record["spotify_track_uri"]
    }
    for answer in (a for a in ANSWERS if a.found):
        track = answer.answer
        assert (track["name"], track["artists"][0]["name"], track["album"]["name"]) == named[
            answer.track_id
        ]
    # The export's own names aren't ASCII, so the answers' aren't either.
    assert any(not a.answer["name"].isascii() for a in ANSWERS if a.found)


def test_two_tracks_of_one_artist_or_one_album_carry_the_same_one():
    found = [a.answer for a in ANSWERS if a.found]
    artists = {}
    albums = {}
    for track in found:
        artists.setdefault(track["artists"][0]["name"], set()).add(track["artists"][0]["id"])
        albums.setdefault(track["album"]["name"], set()).add(json.dumps(track["album"]))
    assert all(len(ids) == 1 for ids in artists.values())
    assert all(len(copies) == 1 for copies in albums.values())
    # Different names are different things.
    assert len({next(iter(ids)) for ids in artists.values()}) == len(artists) > 1
    assert len({track["album"]["id"] for track in found}) == len(albums) > 1


def test_no_id_or_isrc_in_an_answer_is_one_the_fake_api_gives():
    api_ids = set(API_TRACKS)
    api_isrcs = {track["external_ids"]["isrc"] for track in API_TRACKS.values()}
    for track in API_TRACKS.values():
        api_ids.add(track["album"]["id"])
        api_ids.update(artist["id"] for artist in track["artists"] + track["album"]["artists"])

    isrcs = []
    for answer in (a for a in ANSWERS if a.found):
        track = answer.answer
        ids = {track["id"], track["album"]["id"], *(artist["id"] for artist in track["artists"])}
        assert not ids & api_ids
        assert all(len(each) == 22 and each.isalnum() for each in ids)
        isrcs.append(track["external_ids"]["isrc"])
    assert len(set(isrcs)) == len(isrcs)
    assert not set(isrcs) & api_isrcs
    assert all(isrc.startswith("ZZFAK") and len(isrc) == 12 for isrc in isrcs)


def test_one_found_answer_carries_another_id_than_the_one_asked_for():
    found = [a for a in ANSWERS if a.found]
    relinked = [a for a in found if a.answer["id"] != a.track_id]

    assert len(relinked) == 1 and relinked[0] is found[0]
    other = relinked[0].answer["id"]
    assert other not in OWN and other not in API_TRACKS
    assert relinked[0].answer["uri"] == f"{TRACK_URI}{other}"
    assert all(a.answer["id"] == a.track_id for a in found[1:])


def test_a_not_found_answer_is_spotifys_error_object():
    (not_found,) = [a for a in ANSWERS if not a.found]

    assert not_found.answer == {"error": {"status": 404, "message": "Resource not found"}}


def test_the_answers_come_from_a_generator_of_their_own_and_change_nothing_they_are_given():
    week = fake_api.build_responses(seed=1, days=7)
    export = fake_export.build_export(1, week)
    before = json.dumps([week, export], default=str, ensure_ascii=False)

    first = fake_tracks.build_answers(1, export, week)
    second = fake_tracks.build_answers(1, export, week)

    assert first == second == ANSWERS
    assert json.dumps([week, export], default=str, ensure_ascii=False) == before
    # Another seed draws other IDs.
    other_week = fake_api.build_responses(seed=2, days=7)
    other = fake_tracks.build_answers(2, fake_export.build_export(2, other_week), other_week)
    assert {a.track_id for a in other}.isdisjoint(a.track_id for a in ANSWERS)


# What `make fake` writes.


def test_make_fake_writes_each_answer_where_the_layout_puts_it(made):
    found, not_found = on_disk(found=True), on_disk(found=False)

    assert found == {a.track_id: a.answer for a in ANSWERS if a.found}
    assert not_found == {a.track_id: a.answer for a in ANSWERS if not a.found}
    assert (len(found), len(not_found)) == (4, 1)
    # Nothing else is in the lookups' folder.
    files = [path for path in (zones.FAKE_RAW_ROOT / TRACK_DIR).rglob("*") if path.is_file()]
    assert len(files) == 5
    # And the loader finds exactly these.
    assert [(a.track_id, a.found) for a in load_tracks.find(zones.FAKE_RAW_ROOT)] == sorted(
        (a.track_id, a.found) for a in ANSWERS
    )


def test_an_answers_file_keeps_text_that_is_not_ascii_as_text(made):
    folder = track_path(zones.FAKE_RAW_ROOT, "x", found=True).parent
    texts = [path.read_bytes() for path in sorted(folder.glob("*.json"))]

    assert all(text.endswith(b"}\n") and b"\r" not in text for text in texts)
    assert all(b"\\u" not in text for text in texts)
    assert any("フェイク".encode() in text or "Ä".encode() in text for text in texts)


def test_make_fake_says_how_many_answers_it_wrote_and_how_many_tracks_wait(made):
    lines = made.splitlines()

    assert lines[-2:] == [
        "Wrote 5 fake track answers to data/fake/raw/spotify_api/tracks: 4 found, 1 not found",
        "  6 tracks only the fake export has, 1 not looked up yet",
    ]


def test_two_runs_give_the_same_files_and_leave_the_other_fake_files_alone(made, capsys):
    first = digests(Path("data/fake"))
    # A stale answer from a run with other settings must not linger.
    stale = track_path(zones.FAKE_RAW_ROOT, "InventedStaleTrack0001", found=False)
    stale.write_text("{}")

    make_fake.main()

    second = digests(Path("data/fake"))
    assert second == first
    assert not stale.exists()
    in_the_lookups = [name for name in first if name.startswith(f"raw/{TRACK_DIR.as_posix()}/")]
    assert len(in_the_lookups) == 5
    # The other three folders of the fake raw zone, and the fake download, are all there.
    for folder in (SOURCE_DIR, PLAYLIST_DIR, EXPORT_DIR):
        assert any(name.startswith(f"raw/{folder.as_posix()}/") for name in first), folder
    assert any(name.startswith("export/") for name in first)


def test_the_answers_take_nothing_from_the_other_generators(tmp_path, monkeypatch, capsys):
    # The fake API's files and the fake export's are the same bytes whether or not the
    # answers are built: build them without, then run `make fake`, and compare.
    monkeypatch.chdir(tmp_path)
    without = Path("without")
    fake_api.write_responses(without / "raw", WEEK)
    fake_api.write_playlist_answers(without / "raw", fake_api.build_playlist_answers(1, 7))
    fake_export.write_export(without / "export", EXPORT)
    monkeypatch.setattr(sys, "argv", ["fake"])

    make_fake.main()

    made = digests(Path("data/fake"))
    expected = digests(without)
    assert expected and all(made[name] == digest for name, digest in expected.items())


def test_make_fake_refuses_to_clear_a_lookups_folder_that_is_a_link(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "kept.json").write_text("{}")
    target = zones.FAKE_RAW_ROOT / TRACK_DIR
    target.parent.mkdir(parents=True)
    target.symlink_to(elsewhere, target_is_directory=True)
    monkeypatch.setattr(sys, "argv", ["fake"])

    with pytest.raises(SystemExit) as stopped:
        make_fake.main()

    assert "is a symlink" in str(stopped.value)
    assert (elsewhere / "kept.json").exists()
