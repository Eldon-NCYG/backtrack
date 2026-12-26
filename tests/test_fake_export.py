"""Tests for the fake export: the fake download `make fake` writes beside the fake raw zone.

Most tests look at the export in memory. The rest run the generator in a temporary folder.
Nothing here touches data/ in the repo, and every record is invented.
"""

import ast
import copy
import ipaddress
import json
import random
import re
import sys
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from ingestion import fake as make_fake
from ingestion import raw_zone, zones
from ingestion.api import fake_api
from ingestion.api.fake_api import build_playlist_answers, build_responses
from ingestion.export import fake_export

ROOT = Path(__file__).resolve().parents[1]
SEED = 1
DAYS = 7
# Written out here, not read from the generator, so a field dropped there fails here: the
# 23 fields of a real export's record, in the order every fake record must carry them.
FIELDS = [
    "ts",
    "platform",
    "ms_played",
    "conn_country",
    "ip_addr",
    "master_metadata_track_name",
    "master_metadata_album_artist_name",
    "master_metadata_album_album_name",
    "spotify_track_uri",
    "episode_name",
    "episode_show_name",
    "spotify_episode_uri",
    "audiobook_title",
    "audiobook_uri",
    "audiobook_chapter_uri",
    "audiobook_chapter_title",
    "reason_start",
    "reason_end",
    "shuffle",
    "skipped",
    "offline",
    "offline_timestamp",
    "incognito_mode",
]
TRACK_FIELDS = FIELDS[5:9]
EPISODE_FIELDS = FIELDS[9:12]
AUDIOBOOK_FIELDS = FIELDS[12:16]
TEXT, TEXT_OR_NULL = (str,), (str, type(None))
# The types a real export's fields were seen to hold. bool is listed apart from int:
# Python counts True as an int, and a play time of `true` would be wrong.
FIELD_TYPES = {
    "ts": TEXT,
    "platform": TEXT,
    "ms_played": (int,),
    "conn_country": TEXT,
    "ip_addr": TEXT,
    **dict.fromkeys(TRACK_FIELDS + EPISODE_FIELDS + AUDIOBOOK_FIELDS, TEXT_OR_NULL),
    "reason_start": TEXT,
    "reason_end": TEXT,
    "shuffle": (bool,),
    "skipped": (bool,),
    "offline": (bool,),
    "offline_timestamp": (int, type(None)),
    "incognito_mode": (bool, type(None)),
}
# The three address ranges reserved for documentation (RFC 5737). No real host has one.
DOCUMENTATION_RANGES = [
    ipaddress.ip_network(block) for block in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
]
FILE_NAME = re.compile(r"Streaming_History_Audio_\d{4}(_\d+)?\.json")
TS_FORMAT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
# The default week, two more seeds, and a one-day run: what the export must hold can't
# be luck with one seed, or need a whole week of API plays.
RUNS = [(1, 7), (2, 7), (3, 7), (1, 1)]


def _export(seed: int = SEED, days: int = DAYS) -> list[tuple[str, list[dict]]]:
    return fake_export.build_export(seed, build_responses(seed, days))


def _records(files: list[tuple[str, list[dict]]]) -> list[dict]:
    return [record for _, records in files for record in records]


def _api_plays(seed: int = SEED, days: int = DAYS) -> list[dict]:
    """Every different play the fake API returned, read without the export's help."""
    plays = {}
    for _, response in build_responses(seed, days):
        for item in response["items"]:
            plays[(item["played_at"], item["track"]["id"])] = item
    return list(plays.values())


def _whole_seconds(played_at: str) -> str:
    """The API's played_at with its milliseconds cut off, worked out apart from the generator."""
    return played_at.partition(".")[0] + "Z"


def _is_music(record: dict) -> bool:
    return record["spotify_track_uri"] is not None


def _key(item: dict) -> tuple[str, str]:
    """What an API play's record carries: the play's end to the second, and its track."""
    return _whole_seconds(item["played_at"]), item["track"]["uri"]


def _in_both(records: list[dict], api_plays: list[dict]) -> list[dict]:
    """The API's plays the export holds too, found without the generator's help."""
    held = {(r["ts"], r["spotify_track_uri"]) for r in records}
    return [item for item in api_plays if _key(item) in held]


def _only_in_the_export(records: list[dict], api_plays: list[dict]) -> list[dict]:
    """The week's records that are no API play's: from the API's first play on."""
    first = min(_whole_seconds(item["played_at"]) for item in api_plays)
    played = {_key(item) for item in api_plays}
    return [
        r
        for r in records
        if r["ts"] >= first and (r["ts"], r["spotify_track_uri"]) not in played
    ]


def _seconds_between(ts: str, played_at: str) -> float:
    """How long after an export's `ts` an API's played_at is, in seconds."""
    ended = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    return (datetime.fromisoformat(played_at) - ended).total_seconds()


@pytest.fixture(scope="module")
def files():
    return _export()


@pytest.fixture(scope="module")
def records(files):
    return _records(files)


@pytest.fixture(scope="module", params=RUNS, ids=[f"seed {s}, {d} days" for s, d in RUNS])
def run(request):
    """One run's export records, beside the API plays of the same seed and days."""
    seed, days = request.param
    return _records(_export(seed, days)), _api_plays(seed, days)


# The runs of a whole week. What the export holds of the API's week is picked by a
# sitting's place in it, and a one-day run has too few sittings for every case.
WEEKS = [(seed, days) for seed, days in RUNS if days == DAYS]


@pytest.fixture(scope="module", params=WEEKS, ids=[f"seed {s}, {d} days" for s, d in WEEKS])
def week(request):
    """One whole week's export records, beside the API plays of the same seed."""
    seed, days = request.param
    return _records(_export(seed, days)), _api_plays(seed, days)


def _run_main(monkeypatch, *args: str) -> None:
    monkeypatch.setattr(sys, "argv", ["fake", *args])
    make_fake.main()


def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under a folder, by its path from that folder, with its bytes."""
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


# AC1: the export's place in a raw zone


def test_export_path_is_a_folder_per_delivery_and_the_file_name_as_sent():
    path = raw_zone.export_path(Path("root"), date(2031, 2, 3), "Streaming_History_Audio_2030.json")

    assert path == Path(
        "root/spotify_export/streaming_history/delivered=2031-02-03/"
        "Streaming_History_Audio_2030.json"
    )
    assert raw_zone.EXPORT_DIR == Path("spotify_export/streaming_history")


def test_export_path_keeps_the_file_name_whatever_it_is():
    # The name is Spotify's, so it is never rebuilt from its parts.
    name = "Streaming_History_Audio_2030_12.json"

    path = raw_zone.export_path(raw_zone.S3_ROOT, date(2031, 12, 31), name)

    assert path.as_posix() == f"raw/spotify_export/streaming_history/delivered=2031-12-31/{name}"


def test_the_export_and_the_api_files_have_folders_of_their_own_under_one_root():
    export = raw_zone.export_path(Path("root"), date(2031, 2, 3), "a.json")

    for api_folder in (raw_zone.SOURCE_DIR, raw_zone.PLAYLIST_DIR):
        assert not export.is_relative_to(Path("root") / api_folder)
        assert not export.is_relative_to(Path("root") / api_folder.parent)
    # The loader lists `spotify_api/` only, so it can't see an export file.
    assert raw_zone.EXPORT_DIR.parts[0] != raw_zone.SOURCE_DIR.parts[0]


def test_nothing_else_in_ingestion_spells_the_exports_place():
    layout = (ROOT / "ingestion" / "raw_zone.py").read_text(encoding="utf-8")
    assert "spotify_export" in layout
    assert "delivered=" in layout
    # Every file under ingestion/, in each source's folder too (ADR 0034).
    others = sorted(set((ROOT / "ingestion").rglob("*.py")) - {ROOT / "ingestion" / "raw_zone.py"})
    assert ROOT / "ingestion" / "export" / "fake_export.py" in others
    for path in others:
        text = path.read_text(encoding="utf-8")
        for spelling in ("spotify_export", "delivered="):
            assert spelling not in text, f"{path.name} spells {spelling}"


def test_raw_zone_still_imports_only_what_the_lambda_zip_has():
    # raw_zone.py is in the function's zip, so a new import there could break the sync.
    tree = ast.parse((ROOT / "ingestion" / "raw_zone.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module)

    assert imported == {"datetime", "pathlib"}


def test_the_layout_functions_the_sync_uses_are_what_they_were():
    fetched_at = datetime(2031, 2, 3, 4, 5, 6, tzinfo=UTC)

    assert raw_zone.raw_path(Path("root"), fetched_at) == Path(
        "root/spotify_api/recently_played/dt=2031-02-03/20310203T040506Z.json"
    )
    assert raw_zone.playlist_path(Path("root"), fetched_at, "Mix") == Path(
        "root/spotify_api/playlists/dt=2031-02-03/20310203T040506Z_Mix.json"
    )
    assert raw_zone.S3_ROOT == Path("raw")


# AC2: the files, their names, and the 23 fields


@pytest.mark.parametrize(("seed", "days"), RUNS)
def test_there_are_at_least_two_files_named_as_spotify_names_them(seed, days):
    names = [name for name, _ in _export(seed, days)]

    assert len(names) >= 2
    assert len(set(names)) == len(names)
    for name in names:
        assert FILE_NAME.fullmatch(name), name


def test_the_default_export_has_both_kinds_of_file_name(files):
    names = [name for name, _ in files]

    prefix = "Streaming_History_Audio_"
    assert [name for name in names if re.fullmatch(rf"{prefix}\d{{4}}\.json", name)]
    assert [name for name in names if re.fullmatch(rf"{prefix}\d{{4}}_\d+\.json", name)]


def test_no_file_is_empty_and_every_record_is_in_one_file(files, records):
    assert all(file_records for _, file_records in files)
    assert sum(len(file_records) for _, file_records in files) == len(records)


def test_every_record_has_exactly_the_23_fields_in_one_order(run):
    records, _ = run

    assert len(FIELDS) == len(set(FIELDS)) == 23
    assert records
    for record in records:
        # A list, so the order counts as well as the names.
        assert list(record) == FIELDS


def test_the_generator_names_the_same_23_fields():
    assert list(fake_export.FIELDS) == FIELDS


def test_every_field_holds_a_type_the_real_export_holds(run):
    records, _ = run

    assert set(FIELD_TYPES) == set(FIELDS)
    for record in records:
        for field, allowed in FIELD_TYPES.items():
            assert type(record[field]) in allowed, (field, record[field])
        assert TS_FORMAT.fullmatch(record["ts"]), record["ts"]
        assert record["ms_played"] >= 0


def test_every_kind_of_value_the_real_export_holds_shows_up(run):
    records, _ = run

    # Each field that can be null is null somewhere and set somewhere, and each true or
    # false field is both, so the loader meets every case.
    for field, allowed in FIELD_TYPES.items():
        seen = {type(record[field]) for record in records}
        assert seen == set(allowed), field
    for field in ("shuffle", "skipped", "offline"):
        assert {record[field] for record in records} == {True, False}, field
    assert {record["incognito_mode"] for record in records} == {True, False, None}


def test_the_records_of_a_file_are_oldest_first_and_so_are_the_files(files):
    in_order = [record["ts"] for _, file_records in files for record in file_records]

    assert in_order == sorted(in_order)


def test_a_file_is_named_for_the_year_of_its_records(files):
    for name, file_records in files:
        year = name.removeprefix("Streaming_History_Audio_")[:4]
        assert {record["ts"][:4] for record in file_records} == {year}


def _same_year_records(count: int) -> list[dict]:
    """Records a second apart in one invented year, each told apart by its number."""
    start = datetime(2031, 1, 1, tzinfo=UTC)
    return [
        {"ts": (start + timedelta(seconds=n)).strftime("%Y-%m-%dT%H:%M:%SZ"), "n": n}
        for n in range(count)
    ]


def test_a_year_that_just_fits_is_one_file_and_one_record_more_is_two_numbered_from_0():
    limit = fake_export.FILE_RECORDS
    assert limit == 100

    fits = fake_export.split_into_files(_same_year_records(limit))
    over = fake_export.split_into_files(_same_year_records(limit + 1))

    assert [(name, len(records)) for name, records in fits] == [
        ("Streaming_History_Audio_2031.json", limit)
    ]
    assert [(name, len(records)) for name, records in over] == [
        ("Streaming_History_Audio_2031_0.json", limit),
        ("Streaming_History_Audio_2031_1.json", 1),
    ]
    # Cut in order, with none lost and none repeated.
    assert [record["n"] for _, records in over for record in records] == list(range(limit + 1))


def _api_item(played_at: str, name: str, duration_ms: int) -> dict:
    """A play as the fake API returns one, with only what the export reads."""
    return {
        "played_at": played_at,
        "track": {
            "id": name,
            "name": f"Fake {name}",
            "uri": f"spotify:track:{name}",
            "duration_ms": duration_ms,
            "artists": [{"name": "Fake Artist"}],
            "album": {"name": "Fake Album"},
        },
    }


def test_an_overlapping_play_ran_for_the_gap_since_the_one_before_or_the_whole_track():
    # Four hand-made plays, with the listen time of each worked out by hand:
    # - the first of all has no play before it: a new sitting, the whole track
    # - the second ended 61.234 seconds after the first, less than its 200 seconds: it
    #   stopped early, and ran for the gap, to the millisecond
    # - the third carries the second's played_at, so there is no gap to read: the whole
    #   track, in the same sitting
    # - the fourth ended an hour later, longer than its track: something else came
    #   between, so a new sitting and the whole track
    plays = [
        _api_item("2031-02-03T04:00:00.000Z", "A", 180_000),
        _api_item("2031-02-03T04:01:01.234Z", "B", 200_000),
        _api_item("2031-02-03T04:01:01.234Z", "C", 150_500),
        _api_item("2031-02-03T05:01:01.234Z", "D", 240_250),
    ]

    sittings = fake_export.overlap_sittings(plays)

    assert [[play["track"]["uri"][-1] for play in sitting] for sitting in sittings] == [
        ["A", "B", "C"],
        ["D"],
    ]
    assert [play["ms_played"] for sitting in sittings for play in sitting] == [
        180_000,
        61_234,
        150_500,
        240_250,
    ]
    assert [play["ts"] for sitting in sittings for play in sitting] == [
        "2031-02-03T04:00:00Z",
        "2031-02-03T04:01:01Z",
        "2031-02-03T04:01:01Z",
        "2031-02-03T05:01:01Z",
    ]


def test_a_gap_as_long_as_the_track_is_still_the_same_sitting():
    # The edge between the two rules: a play that ended exactly one track length after
    # the play before it ran whole, straight after it.
    plays = [
        _api_item("2031-02-03T04:00:00.000Z", "A", 180_000),
        _api_item("2031-02-03T04:03:20.000Z", "B", 200_000),
        _api_item("2031-02-03T04:06:40.001Z", "C", 200_000),
    ]

    sittings = fake_export.overlap_sittings(plays)

    assert [[play["ms_played"] for play in sitting] for sitting in sittings] == [
        [180_000, 200_000],
        [200_000],
    ]


# AC8 of the union (ADR 0032): the API lists a play only when it ran for 30 seconds or more
# and was not skipped, so the record of a play the API returned says the same.


def test_a_play_the_api_returned_is_never_skipped_and_a_gap_under_30_seconds_is_30_seconds():
    # The second play ended 12.5 seconds after the first, and the third 30 seconds after
    # the second: the edge. The fake API returned all three, so each ran for 30 seconds
    # at least.
    plays = [
        _api_item("2031-02-03T04:00:00.000Z", "A", 180_000),
        _api_item("2031-02-03T04:00:12.500Z", "B", 200_000),
        _api_item("2031-02-03T04:00:42.500Z", "C", 200_000),
    ]

    (sitting,) = fake_export.overlap_sittings(plays)

    assert [play["ms_played"] for play in sitting] == [180_000, 30_000, 30_000]
    assert [play["skipped"] for play in sitting] == [False, False, False]
    assert fake_export.MIN_STREAM_MS == 30_000


def _sittings(count: int, plays_each: int = 3) -> list[list[dict]]:
    """Hand-made sittings of whole plays, an hour apart, the last break twice as long."""
    sittings = []
    for number in range(count):
        # Sittings start on the hour, and the last one two hours after the one before.
        hour = 4 + number + (1 if number == count - 1 and count > 1 else 0)
        items = [
            _api_item(
                f"2031-02-03T{hour:02d}:{3 * play + 3:02d}:00.250Z", f"T{number}{play}", 180_000
            )
            for play in range(plays_each)
        ]
        sittings += fake_export.overlap_sittings(items)
    return sittings


def test_the_export_stops_two_sittings_before_the_week_does():
    sittings = _sittings(5)

    assert fake_export.before_the_end(sittings) == sittings[:3]
    assert fake_export.SITTINGS_AFTER_THE_EXPORT == 2
    # A week with no more sittings than that is kept whole, so a short run still has a week.
    assert fake_export.before_the_end(sittings[:2]) == sittings[:2]
    assert fake_export.before_the_end([]) == []


def test_an_uncounted_play_ends_straight_after_its_sitting_and_is_of_its_first_track():
    (sitting,) = _sittings(1)

    skipped = fake_export.uncounted_play(sitting, 45_000, skipped=True)
    short = fake_export.uncounted_play(sitting, 9_000, skipped=False)

    # The sitting's last play ended at 04:09:00, to the second.
    assert (skipped["ts"], skipped["ms_played"], skipped["skipped"]) == (
        "2031-02-03T04:09:45Z",
        45_000,
        True,
    )
    assert (short["ts"], short["ms_played"], short["skipped"]) == (
        "2031-02-03T04:09:09Z",
        9_000,
        False,
    )
    assert skipped["track"] == short["track"] == sitting[0]["track"]


def test_a_play_recorded_twice_has_the_same_ts_and_track_and_half_the_listen_time():
    (sitting,) = _sittings(1)

    copy_of_it = fake_export.played_twice(sitting[1])

    assert (copy_of_it["ts"], copy_of_it["track"]) == (sitting[1]["ts"], sitting[1]["track"])
    assert (copy_of_it["ms_played"], copy_of_it["skipped"]) == (90_000, True)
    # The play itself is as it was.
    assert (sitting[1]["ms_played"], sitting[1]["skipped"]) == (180_000, False)


def test_the_missed_sitting_is_whole_plays_in_the_middle_of_the_longest_break():
    sittings = _sittings(4)
    tracks = [play["track"] for sitting in sittings for play in sitting]

    missed = fake_export.missed_sitting(random.Random(7), sittings, tracks)

    # The longest break is the last: from 06:09:00, the third sitting's end, to 08:03:00,
    # the fourth's first play. Its middle is 07:06:00, and each play runs 180 seconds.
    assert [play["ts"] for play in missed] == [
        "2031-02-03T07:09:00Z",
        "2031-02-03T07:12:00Z",
        "2031-02-03T07:15:00Z",
    ]
    assert all(play["ms_played"] == play["track"]["duration_ms"] for play in missed)
    assert [play["skipped"] for play in missed] == [False, False, False]
    assert len({play["track"]["uri"] for play in missed}) == fake_export.MISSED_PLAYS == 3
    # With one sitting there is no break to put them in.
    assert fake_export.missed_sitting(random.Random(7), sittings[:1], tracks) == []


def test_craft_week_puts_each_case_in_its_place_and_leaves_the_sittings_it_was_given_alone():
    sittings = _sittings(6)
    before = copy.deepcopy(sittings)
    tracks = [play["track"] for sitting in sittings for play in sitting]

    crafted = fake_export.craft_week(random.Random(7), sittings, tracks)

    assert sittings == before
    # Four of the six sittings, and the missed one after them.
    assert len(crafted) == 5
    # The first ends with a play skipped at 45 seconds, the second with one of 9 seconds.
    assert crafted[0][:-1] == sittings[0]
    assert (crafted[0][-1]["ms_played"], crafted[0][-1]["skipped"]) == (45_000, True)
    assert crafted[1][:-1] == sittings[1]
    assert (crafted[1][-1]["ms_played"], crafted[1][-1]["skipped"]) == (9_000, False)
    # The third holds its second play twice, the shorter record first.
    assert [play["ts"] for play in crafted[2]] == [
        sittings[2][0]["ts"],
        sittings[2][1]["ts"],
        sittings[2][1]["ts"],
        sittings[2][2]["ts"],
    ]
    assert [play["ms_played"] for play in crafted[2][1:3]] == [90_000, 180_000]
    assert crafted[3] == sittings[3]
    assert len(crafted[4]) == 3


def test_a_week_of_one_sitting_gets_the_cases_it_has_room_for_and_no_error():
    (sitting,) = _sittings(1)

    crafted = fake_export.craft_week(random.Random(7), [sitting], [sitting[0]["track"]])

    assert len(crafted) == 1
    assert crafted[0][:-1] == sitting
    assert crafted[0][-1]["skipped"] is True


def test_write_export_writes_each_file_as_a_json_array_of_its_records(tmp_path, files):
    fake_export.write_export(tmp_path, files)

    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(name for name, _ in files)
    for name, file_records in files:
        saved = json.loads((tmp_path / name).read_text(encoding="utf-8"))
        assert isinstance(saved, list)
        assert saved == file_records
        # json.loads keeps the order of the keys as written.
        assert all(list(record) == FIELDS for record in saved)


# AC3: a made-up ip_addr


def test_every_ip_addr_is_inside_a_range_reserved_for_documentation(run):
    records, _ = run

    for record in records:
        address = ipaddress.ip_address(record["ip_addr"])
        assert any(address in block for block in DOCUMENTATION_RANGES), record["ip_addr"]


def test_the_ip_addrs_come_from_all_three_ranges_and_are_not_all_one_address(records):
    addresses = {ipaddress.ip_address(record["ip_addr"]) for record in records}

    assert len(addresses) > 3
    for block in DOCUMENTATION_RANGES:
        assert any(address in block for address in addresses), block


# AC4: what the later steps must handle


def test_some_plays_are_from_long_before_the_fake_api_week(run):
    records, api_plays = run
    first_api_play = min(item["played_at"] for item in api_plays)
    a_year_before = datetime.fromisoformat(first_api_play) - timedelta(days=365)

    old = [r for r in records if datetime.fromisoformat(r["ts"]) < a_year_before]

    assert len(old) >= 20
    assert any(_is_music(record) for record in old)
    # Every play from before the API's week is that old: none sits just ahead of it,
    # where it would read as part of the same weeks.
    before_the_week = [r for r in records if r["ts"] < _whole_seconds(first_api_play)]
    assert before_the_week == old


def test_the_export_holds_every_play_the_fake_api_returned_before_the_export_ends(run):
    # Until the union this said "every play the fake API returned, exactly once". The
    # export now stops before the week does (ADR 0032), so it is every play up to the
    # export's last record, and none after it. One play is recorded twice, on purpose
    # (test_one_play_of_the_week_is_recorded_twice_with_two_listen_times): every other
    # play has exactly one record.
    records, api_plays = run
    in_export = Counter((r["ts"], r["spotify_track_uri"]) for r in records)
    last = max(r["ts"] for r in records)

    before_the_end = [item for item in api_plays if _whole_seconds(item["played_at"]) <= last]
    after_the_end = [item for item in api_plays if _whole_seconds(item["played_at"]) > last]

    assert before_the_end
    copies = Counter(in_export[_key(item)] for item in before_the_end)
    assert set(copies) <= {1, 2}
    assert copies[2] <= 1
    assert all(in_export[_key(item)] == 0 for item in after_the_end)


def test_some_fake_api_plays_fall_after_the_fake_export_ends(week):
    records, api_plays = week
    last = max(r["ts"] for r in records)

    after_the_end = [item for item in api_plays if _whole_seconds(item["played_at"]) > last]

    # The API's last two sittings: at least three plays each.
    assert len(after_the_end) >= 6
    assert not [r for r in records if r["ts"] > last]
    # And the export still holds most of the week.
    assert len(_in_both(records, api_plays)) > len(after_the_end)


def test_the_weeks_records_are_the_apis_plays_and_the_cases_made_on_purpose(week):
    # Until the union this said the week's records were the API's own plays and no
    # others. They are now the API's plays up to the export's end, plus the records a
    # real export has that no API play matches (ADR 0032): one skipped play, one short
    # play, and one sitting of whole plays the sync missed. Nothing else is added.
    records, api_plays = week

    extra = _only_in_the_export(records, api_plays)

    api_uris = {item["track"]["uri"] for item in api_plays}
    # Each is a play of a track the API knows, so only the play is new, not the track.
    assert {r["spotify_track_uri"] for r in extra} <= api_uris
    assert sorted((r["ms_played"] < 30_000, r["skipped"]) for r in extra) == [
        # The three whole plays of the missed sitting, and the play skipped at 45 seconds.
        (False, False),
        (False, False),
        (False, False),
        (False, True),
        # The play of 9 seconds, which was not skipped.
        (True, False),
    ]


def test_the_week_holds_a_skipped_play_and_a_short_play_the_fake_api_never_returned(week):
    records, api_plays = week

    extra = _only_in_the_export(records, api_plays)

    (skipped,) = [r for r in extra if r["skipped"]]
    (short,) = [r for r in extra if r["ms_played"] < 30_000]
    # Skipped, but past 30 seconds: only the skip keeps it out of the counts.
    assert (skipped["ms_played"], skipped["reason_end"]) == (45_000, "fwdbtn")
    # Under 30 seconds, and not skipped: only its length does.
    assert (short["ms_played"], short["skipped"]) == (9_000, False)


def test_the_week_holds_whole_plays_the_fake_api_never_returned_a_gap_in_the_sync(week):
    records, api_plays = week

    counted = [
        r
        for r in _only_in_the_export(records, api_plays)
        if r["ms_played"] >= 30_000 and not r["skipped"]
    ]

    assert len(counted) == 3
    assert all(r["reason_end"] == "trackdone" for r in counted)
    # They are inside the stretch the two sources share, not after the API's last play.
    assert max(r["ts"] for r in counted) < max(
        _whole_seconds(item["played_at"]) for item in _in_both(records, api_plays)
    )


def test_no_record_without_an_api_play_is_within_a_minute_of_an_api_play_of_its_track(week):
    # So nothing in the fake week is matched by accident: a record with no API play is
    # nowhere near a play of the same track.
    records, api_plays = week

    for record in _only_in_the_export(records, api_plays):
        same_track = [
            item for item in api_plays if item["track"]["uri"] == record["spotify_track_uri"]
        ]
        assert all(
            abs(_seconds_between(record["ts"], item["played_at"])) > 60 for item in same_track
        ), record["ts"]


def test_an_overlapping_ts_is_the_plays_end_in_whole_seconds_at_or_just_before_played_at(run):
    # Each API play the export reaches is paired with the nearest record of its track, by
    # time alone. The pairing takes nothing from the rule it checks: a `ts` written half
    # a second late would still be its play's nearest record, and would fail the bound.
    # (Pairing by "the record at the play's whole second" could not fail: it only ever
    # finds records that already keep the rule.)
    records, api_plays = run
    ends = {}
    for record in records:
        if _is_music(record):
            ends.setdefault(record["spotify_track_uri"], []).append(record["ts"])
    last = max(r["ts"] for r in records)
    # The export stops before the week does: the plays after its last record have none.
    reached = [item for item in api_plays if _seconds_between(last, item["played_at"]) < 2]

    assert reached
    gaps = []
    for item in reached:
        of_its_track = ends.get(item["track"]["uri"], [])
        assert of_its_track, item["played_at"]
        nearest = min(of_its_track, key=lambda ts: abs(_seconds_between(ts, item["played_at"])))
        assert TS_FORMAT.fullmatch(nearest)
        gaps.append(_seconds_between(nearest, item["played_at"]))
    # At or before the API's time, and less than a second before it.
    assert [gap for gap in gaps if not 0 <= gap < 1] == []
    # Some plays' milliseconds are cut off, so the two times really differ.
    assert any(gap > 0 for gap in gaps)


def test_an_overlapping_record_carries_the_api_tracks_names(run):
    # The record of a play the API returned. Where a play is recorded twice, this is the
    # record that played longest, the one `stg_plays` keeps.
    records, api_plays = run
    by_key = {}
    for record in sorted(records, key=lambda r: r["ms_played"]):
        by_key[(record["ts"], record["spotify_track_uri"])] = record

    shared = _in_both(records, api_plays)

    assert shared
    for item in shared:
        track = item["track"]
        record = by_key[_key(item)]
        assert record["master_metadata_track_name"] == track["name"]
        assert record["master_metadata_album_album_name"] == track["album"]["name"]
        assert record["master_metadata_album_artist_name"] == track["artists"][0]["name"]
        # Until the union a record here could be skipped and as short as its gap. The API
        # lists a play only at 30 seconds or more and not skipped (ADR 0032), so the
        # record of a play the fake API returned is now both.
        assert 30_000 <= record["ms_played"] <= track["duration_ms"]
        assert record["skipped"] is False


def test_some_tracks_are_ones_the_fake_api_never_returned(run):
    records, api_plays = run
    api_uris = {item["track"]["uri"] for item in api_plays}
    export_uris = {r["spotify_track_uri"] for r in records if _is_music(r)}

    only_in_the_export = export_uris - api_uris

    assert len(only_in_the_export) >= 3
    assert all(re.fullmatch(r"spotify:track:[A-Za-z0-9]{22}", uri) for uri in export_uris)
    # And some old plays are of tracks the API does know, so a track can be in both.
    first = min(_whole_seconds(item["played_at"]) for item in api_plays)
    assert {r["spotify_track_uri"] for r in records if r["ts"] < first} & api_uris


def test_every_record_is_a_track_a_podcast_episode_or_an_audiobook_and_only_one(run):
    records, _ = run

    kinds = Counter()
    for record in records:
        filled = [
            name
            for name, group in (
                ("track", TRACK_FIELDS),
                ("episode", EPISODE_FIELDS),
                ("audiobook", AUDIOBOOK_FIELDS),
            )
            if any(record[field] is not None for field in group)
        ]
        assert len(filled) == 1, record
        kinds[filled[0]] += 1
    assert set(kinds) == {"track", "episode", "audiobook"}
    assert kinds["track"] > kinds["episode"] + kinds["audiobook"]


def test_a_podcast_record_has_null_track_fields_and_its_episode_fields_set(run):
    records, _ = run

    podcasts = [r for r in records if r["spotify_episode_uri"] is not None]

    assert podcasts
    for record in podcasts:
        assert all(record[field] is None for field in TRACK_FIELDS + AUDIOBOOK_FIELDS)
        assert all(isinstance(record[field], str) and record[field] for field in EPISODE_FIELDS)
        assert record["spotify_episode_uri"].startswith("spotify:episode:")


def test_an_audiobook_record_has_null_track_and_episode_fields_and_its_own_set(run):
    records, _ = run

    audiobooks = [r for r in records if r["audiobook_uri"] is not None]

    assert audiobooks
    for record in audiobooks:
        assert all(record[field] is None for field in TRACK_FIELDS + EPISODE_FIELDS)
        assert all(isinstance(record[field], str) and record[field] for field in AUDIOBOOK_FIELDS)


def test_an_offline_play_carries_an_offline_timestamp_and_no_other_play_does(run):
    records, _ = run

    offline = [r for r in records if r["offline"]]

    assert offline
    assert all(type(r["offline_timestamp"]) is int for r in offline)
    assert all(r["offline_timestamp"] is None for r in records if not r["offline"])
    for record in offline:
        # The second, since 1970, the play started: its `ts`, read as UTC whatever zone
        # this machine is in, less how long it played. The exact value, so a number made
        # from the end, from local time or from nothing fails.
        ended = datetime.strptime(record["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        started = ended - timedelta(milliseconds=record["ms_played"])
        assert record["ms_played"] >= 1_000
        assert record["offline_timestamp"] == int(started.timestamp())


def test_some_music_was_skipped_and_some_played_under_30_seconds(run):
    records, _ = run
    music = [r for r in records if _is_music(r)]

    assert any(r["skipped"] for r in music)
    assert any(not r["skipped"] for r in music)
    assert any(r["ms_played"] < 30_000 for r in music)
    assert any(r["ms_played"] >= 30_000 for r in music)
    # A skipped play that still ran past 30 seconds, so the two flags can't be one flag.
    assert any(r["skipped"] and r["ms_played"] >= 30_000 for r in music)


def test_the_two_short_plays_are_made_on_purpose_not_left_to_chance(monkeypatch):
    # With a generator that never draws a skip, and no API plays to bring their own, the
    # only short plays left are the two the export makes on purpose.
    class NeverSkips(random.Random):
        def random(self):
            return 0.99

    monkeypatch.setattr(fake_export.random, "Random", NeverSkips)

    music = [r for r in _records(fake_export.build_export(SEED, [])) if _is_music(r)]

    skipped = sorted(r["ms_played"] for r in music if r["skipped"])
    assert len(skipped) == 2
    assert skipped[0] < 30_000 <= skipped[1]
    assert all(r["reason_end"] == "fwdbtn" for r in music if r["skipped"])


def test_one_play_was_in_incognito_mode(run):
    records, _ = run

    assert any(r["incognito_mode"] is True for r in records)


def test_there_is_exactly_one_pair_of_exact_duplicates(run):
    records, _ = run

    # Every field of the record, so two plays that differ anywhere are not a pair.
    copies = Counter(json.dumps(record, sort_keys=True) for record in records)
    repeated = {body: count for body, count in copies.items() if count > 1}

    assert list(repeated.values()) == [2]
    # It is a play of a track, the kind the union will have to pick one of.
    (body,) = repeated
    assert json.loads(body)["spotify_track_uri"] is not None


def _repeats(records: list[dict]) -> list[list[dict]]:
    """The music records that share a `ts` and a track with another, pair by pair."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for record in records:
        if _is_music(record):
            groups.setdefault((record["ts"], record["spotify_track_uri"]), []).append(record)
    return [group for group in groups.values() if len(group) > 1]


def _differing_fields(pair: list[dict]) -> list[str]:
    first, second = pair
    return [field for field in FIELDS if first[field] != second[field]]


def test_no_two_other_records_share_a_ts_and_a_track(week):
    # Until the union the duplicate pair was the only repeat of a play's ts and track.
    # There are now three pairs, one for each case pick 2 of ADR 0032 has a rule for,
    # and still none by accident: an exact duplicate, a pair tied on ms_played that
    # differs elsewhere, and a pair that differs in ms_played.
    records, _ = week

    pairs = _repeats(records)

    assert sorted(len(pair) for pair in pairs) == [2, 2, 2]
    assert sorted(_differing_fields(pair) for pair in pairs) == [
        [],
        # The shorter record was skipped, and the record after a skip starts by it.
        ["ms_played", "reason_start", "reason_end", "skipped"],
        ["platform"],
    ]


def test_one_pair_is_tied_on_ms_played_and_differs_in_its_platform(run):
    # Among the old plays, so every run has it, a one-day run too.
    records, api_plays = run
    first = min(_whole_seconds(item["played_at"]) for item in api_plays)

    (tied,) = [pair for pair in _repeats(records) if _differing_fields(pair) == ["platform"]]

    assert tied[0]["ms_played"] == tied[1]["ms_played"]
    assert tied[0]["ts"] < first
    assert {record["platform"] for record in tied} <= set(fake_export.PLATFORMS)


def test_one_play_of_the_week_is_recorded_twice_with_two_listen_times(week):
    records, api_plays = week
    played = {_key(item) for item in api_plays}

    (twice,) = [pair for pair in _repeats(records) if "ms_played" in _differing_fields(pair)]

    # A play the API returned too, so the union has two records inside its tolerance.
    assert (twice[0]["ts"], twice[0]["spotify_track_uri"]) in played
    # The shorter record comes first in the file and says it was skipped. The longer
    # one, the one `stg_plays` keeps, is the play as the API saw it.
    assert twice[0]["ms_played"] < twice[1]["ms_played"]
    assert (twice[0]["skipped"], twice[1]["skipped"]) == (True, False)
    assert twice[1]["ms_played"] >= 30_000


def test_some_names_have_non_ascii_text_and_the_files_keep_it_as_text(tmp_path, files, records):
    names = [
        record[field]
        for record in records
        for field in TRACK_FIELDS[:3] + ["episode_name", "episode_show_name"]
        if record[field] is not None
    ]
    non_ascii = {name for name in names if not name.isascii()}
    assert len(non_ascii) >= 3

    fake_export.write_export(tmp_path, files)

    written = b"".join(path.read_bytes() for path in sorted(tmp_path.iterdir()))
    assert b"\\u" not in written
    for name in non_ascii:
        # The name's own UTF-8 bytes are in the file, not an escape for them.
        assert name.encode("utf-8") in written
    written.decode("utf-8")


def test_every_made_up_name_says_it_is_fake(records):
    # So nobody takes an invented record for a real play.
    for record in records:
        for field in ("master_metadata_track_name", "episode_name", "audiobook_title"):
            if record[field] is not None:
                assert "fake" in record[field].lower(), record[field]


# AC5: one function gives an overlapping play its ts


def test_overlap_ts_is_played_at_cut_to_whole_seconds():
    assert fake_export.overlap_ts("2031-02-03T04:05:06.000Z") == "2031-02-03T04:05:06Z"
    # Cut, not rounded: 999 milliseconds stay in the same second.
    assert fake_export.overlap_ts("2031-02-03T04:05:06.999Z") == "2031-02-03T04:05:06Z"
    assert fake_export.overlap_ts("2031-12-31T23:59:59.500Z") == "2031-12-31T23:59:59Z"


def test_overlap_ts_says_both_times_mark_the_end_of_a_play_and_names_the_adr():
    # Until the union this said the rule was an assumption the union would revisit. It
    # has been measured since (ADR 0032), so the docstring now says what was found.
    said = " ".join(fake_export.overlap_ts.__doc__.split())

    assert "assumption" not in said
    assert "Both mark the end of a play (ADR 0032)" in said
    assert "union" in said
    assert "played_at" in said
    assert "at or just before played_at" in said


def test_every_overlapping_ts_comes_from_overlap_ts_and_nothing_else(monkeypatch):
    # Swap the one function for another rule. If anything else worked a ts out, some
    # record of the API's week would still carry the old one.
    #
    # Until the union every record of the week was an API play's. The week now also
    # holds records with no API play, and one play twice (ADR 0032). Each of those takes
    # its time from a record beside it, so they move with the rest.
    api_plays = _api_plays()
    first = min(_whole_seconds(item["played_at"]) for item in api_plays)
    before = _records(_export())
    shared = _in_both(before, api_plays)
    in_the_week = [r for r in before if r["ts"] >= first]
    # The API's plays the export holds, the second record of one of them, and the five
    # records with no API play.
    assert len(in_the_week) == len(shared) + 1 + 5

    monkeypatch.setattr(fake_export, "overlap_ts", lambda played_at: "2099-01-01T00:00:00Z")
    after = _records(_export())

    assert len(after) == len(before)
    moved = [r for r in after if r["ts"] == "2099-01-01T00:00:00Z"]
    assert len(moved) == len(shared) + 1
    assert Counter(r["spotify_track_uri"] for r in moved) == Counter(
        r["spotify_track_uri"]
        for r in in_the_week
        if (r["ts"], r["spotify_track_uri"]) in {_key(item) for item in shared}
    )
    assert not [r for r in after if first <= r["ts"] < "2099"]


# AC6: the fake API's files are untouched, and the generator is deterministic


def test_the_same_seed_gives_the_same_export_and_another_seed_a_different_one(files):
    assert _export() == files
    assert _export(SEED + 1) != files


def test_building_the_export_changes_nothing_in_the_api_responses():
    responses = build_responses(SEED, DAYS)
    before = copy.deepcopy(responses)

    fake_export.build_export(SEED, responses)

    assert responses == before


def test_the_export_draws_from_a_generator_of_its_own(monkeypatch):
    # The API's week has drawn everything it will by the time the export is built, and
    # the export is handed the finished responses, not that generator. The only one left
    # to disturb is Python's shared one, and the export must leave it alone too.
    random.seed(2031)
    expected = random.random()

    random.seed(2031)
    _export()

    assert random.random() == expected
    # And every generator the export makes is seeded, so no run depends on the clock.
    seeds = []
    real = random.Random

    class Recording(real):
        def __init__(self, *args):
            seeds.append(args)
            super().__init__(*args)

    monkeypatch.setattr(fake_export.random, "Random", Recording)
    fake_export.build_export(SEED, build_responses(SEED, DAYS))
    assert seeds
    assert all(args and args[0] is not None for args in seeds)


def test_main_writes_the_fake_download_beside_the_fake_raw_zone(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    _run_main(monkeypatch)

    files = _export()
    folder = tmp_path / "data" / "fake" / "export"
    assert fake_export.FAKE_EXPORT_DIR == Path("data/fake/export")
    assert sorted(path.name for path in folder.iterdir()) == sorted(name for name, _ in files)
    assert len(files) >= 2
    for name, file_records in files:
        assert FILE_NAME.fullmatch(name)
        saved = json.loads((folder / name).read_text(encoding="utf-8"))
        assert isinstance(saved, list)
        assert saved == file_records
        assert all(list(record) == FIELDS for record in saved)
    # The summary says what was written: how many files and records, and the date range.
    # Each line whole, so a count that is right but labelled wrong is caught.
    records = _records(files)
    api_plays = _api_plays()
    in_the_api_too = len(_in_both(records, api_plays))
    # The export stops before the week does, so it holds some of the API's plays, not all.
    assert 0 < in_the_api_too < len(api_plays) < len(records)
    # The last two lines are about the fake answers to the track lookups
    # (tests/test_fake_tracks.py). The export's four come before them.
    printed = capsys.readouterr().out.splitlines()
    assert printed[-2].startswith("Wrote 5 fake track answers to ")
    printed = printed[:-2]
    assert printed[-4:-1] == [
        f"Wrote {len(files)} fake export files to data/fake/export",
        f"Export records: {len(records)}, "
        f"holding {in_the_api_too} of the API's {len(api_plays)} plays too",
        f"Export date range: {records[0]['ts']} to {records[-1]['ts']}",
    ]
    # Seed 1's default week, written down. It was 393 records holding all 248 of the
    # API's plays until the union (ADR 0032): the export now stops two sittings before
    # the week does (42 plays fewer), and gains a tied copy among the old plays and, in
    # the week, a skipped play, a short one, a second record of one play and a sitting of
    # three the sync missed (7 records more).
    assert printed[-4:-2] == [
        "Wrote 6 fake export files to data/fake/export",
        "Export records: 358, holding 206 of the API's 248 plays too",
    ]
    # And the export's last line: the cleaned copy the fake raw zone got.
    assert printed[-1] == (
        "Landed 6 cleaned fake export files, with ip_addr dropped, in "
        "data/fake/raw/spotify_export/streaming_history/delivered=2026-11-20"
    )


# Where `make fake` lands the cleaned fake export, from the fake raw zone's root.
LANDED_IN = "spotify_export/streaming_history/delivered=2026-11-20"


def _cleaned(records: list[dict]) -> bytes:
    """A file's records with `ip_addr` taken off, as bytes, worked out apart from the uploader."""
    kept = [{key: value for key, value in r.items() if key != "ip_addr"} for r in records]
    return json.dumps(kept, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def test_main_writes_the_same_api_files_as_before_the_export(tmp_path, monkeypatch, capsys):
    # Byte for byte: the API's part of the fake raw zone holds what the two API writers
    # alone write. With the pinned fingerprints in test_fake_api.py, that is the files as
    # they were. The cleaned export beside them is in a folder of its own, and so are the
    # fake answers to the track lookups, which are set aside here.
    monkeypatch.chdir(tmp_path)
    alone = tmp_path / "alone"
    fake_api.write_responses(alone, build_responses(SEED, DAYS))
    fake_api.write_playlist_answers(alone, build_playlist_answers(SEED, DAYS))

    _run_main(monkeypatch)

    raw = _tree(tmp_path / "data" / "fake" / "raw")
    lookups = {name for name in raw if name.startswith(f"{raw_zone.TRACK_DIR.as_posix()}/")}
    assert len(lookups) == 5
    api = {
        name: body
        for name, body in raw.items()
        if name.startswith("spotify_api/") and name not in lookups
    }
    assert api == _tree(alone)
    assert _tree(alone)
    assert all(name.startswith(f"{LANDED_IN}/") for name in raw.keys() - api.keys() - lookups)


def test_main_lands_the_cleaned_export_in_the_fake_raw_zone_by_the_uploaders_own_functions(
    tmp_path, monkeypatch, capsys
):
    from ingestion.export import upload_export

    monkeypatch.chdir(tmp_path)
    calls = []
    real_clean, real_prove, real_land = (
        upload_export.clean,
        upload_export.prove,
        upload_export.land,
    )
    monkeypatch.setattr(
        upload_export, "clean", lambda raw: calls.append("clean") or real_clean(raw)
    )
    monkeypatch.setattr(
        upload_export, "prove", lambda *args: calls.append("prove") or real_prove(*args)
    )
    monkeypatch.setattr(
        upload_export, "land", lambda *args: calls.append("land") or real_land(*args)
    )

    _run_main(monkeypatch)

    files = _export()
    landed = _tree(tmp_path / "data" / "fake" / "raw" / LANDED_IN)
    # Each file of the download, under its own name, cleaned: the very bytes.
    assert landed == {name: _cleaned(file_records) for name, file_records in files}
    in_the_layout = raw_zone.export_path(Path(), fake_export.FAKE_DELIVERED, "x").parent
    assert LANDED_IN == in_the_layout.as_posix()
    # Every file was cleaned and proved by the uploader, then landed by it, in one go.
    assert calls == ["clean", "prove"] * len(files) + ["land"]
    # The generator has no cleaning of its own: it calls the uploader's.
    source = (ROOT / "ingestion" / "fake.py").read_text(encoding="utf-8")
    assert "upload_export.land_fake()" in source
    for name in ("fake.py", "api/fake_api.py"):
        assert "def clean" not in (ROOT / "ingestion" / name).read_text(encoding="utf-8"), name


def test_two_runs_write_the_same_bytes_the_exports_included(tmp_path, monkeypatch, capsys):
    trees = []
    for run_number in ("first", "second"):
        folder = tmp_path / run_number
        folder.mkdir()
        monkeypatch.chdir(folder)
        _run_main(monkeypatch)
        trees.append(_tree(folder / "data" / "fake"))

    assert [name for name in trees[0] if name.startswith("export/")]
    assert [name for name in trees[0] if name.startswith("raw/spotify_api/")]
    assert [name for name in trees[0] if name.startswith(f"raw/{LANDED_IN}/")]
    assert trees[0] == trees[1]


def test_a_second_run_in_the_same_folder_writes_the_same_files_again(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    _run_main(monkeypatch)
    first = _tree(tmp_path / "data" / "fake")
    capsys.readouterr()

    _run_main(monkeypatch)

    assert _tree(tmp_path / "data" / "fake") == first
    # The landing folder was cleared first, so every file landed new: none was "already
    # there", which in a write-once zone would have kept an earlier run's bytes. It is
    # the export's last line, with the two about the track lookups' answers after it.
    assert capsys.readouterr().out.splitlines()[-3].startswith("Landed 6 cleaned fake export files")


def test_running_again_leaves_no_export_file_from_the_earlier_run(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _run_main(monkeypatch, "--seed", "2")
    folder = tmp_path / "data" / "fake" / "export"
    landing = tmp_path / "data" / "fake" / "raw" / "spotify_export" / "streaming_history"
    # Two files no run of seed 1 writes: one named like an export file, one not.
    (folder / "Streaming_History_Audio_1999.json").write_text("[]")
    (folder / "left_over.txt").write_text("from an earlier run")
    # The same in the fake raw zone's copy, and a whole delivery from another day.
    (landing / "delivered=2026-11-20" / "Streaming_History_Audio_1999.json").write_text("[]")
    (landing / "delivered=2026-11-20" / "left_over.txt").write_text("from an earlier run")
    (landing / "delivered=2025-01-01").mkdir()
    (landing / "delivered=2025-01-01" / "Streaming_History_Audio_2024.json").write_text("[]")
    earlier = _tree(folder)
    earlier_landing = _tree(landing)

    _run_main(monkeypatch, "--days", "1")

    expected = _export(1, 1)
    assert sorted(path.name for path in folder.iterdir()) == sorted(name for name, _ in expected)
    for name, file_records in expected:
        assert json.loads((folder / name).read_text(encoding="utf-8")) == file_records
    assert _tree(folder) != earlier
    # The landing folder holds this run's cleaned files and nothing from before: seed 2's
    # files of the same names were replaced, not left as "already there".
    assert _tree(landing) == {
        f"delivered=2026-11-20/{name}": _cleaned(file_records) for name, file_records in expected
    }
    assert _tree(landing) != earlier_landing


@pytest.mark.parametrize("linked", ["spotify_export", "spotify_export/streaming_history"])
def test_main_refuses_when_the_folder_the_cleaned_export_lands_in_is_a_symlink(
    tmp_path, monkeypatch, capsys, linked
):
    # If it pointed at a real raw zone's export folder, the clean-up would delete it.
    real = tmp_path / "real_raw_zone"
    real.mkdir()
    (real / "keep.json").write_text("[]")
    link = tmp_path / "data" / "fake" / "raw" / linked
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit, match="symlink"):
        _run_main(monkeypatch, "--days", "1")

    assert [path.name for path in real.iterdir()] == ["keep.json"]
    # Refused before anything was written or deleted.
    assert not list((tmp_path / "data").rglob("*.json"))


def test_main_refuses_when_the_export_folder_is_a_symlink(tmp_path, monkeypatch, capsys):
    # If data/fake/export pointed at the real download, the clean-up would delete it.
    real = tmp_path / "real_export"
    real.mkdir()
    (real / "keep.json").write_text("[]")
    (tmp_path / "data" / "fake").mkdir(parents=True)
    (tmp_path / "data" / "fake" / "export").symlink_to(real)
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit, match="symlink"):
        _run_main(monkeypatch, "--days", "1")

    assert [path.name for path in real.iterdir()] == ["keep.json"]
    # Refused before anything was written or deleted, in the fake raw zone too.
    assert not (tmp_path / "data" / "fake" / "raw").exists()


def test_main_has_no_option_to_put_the_export_somewhere_else(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    for option in ("--export", "--export-dir", "--out"):
        with pytest.raises(SystemExit):
            _run_main(monkeypatch, option, str(tmp_path / "elsewhere"))

    assert not list(tmp_path.rglob("*.json"))


def test_the_fake_delivery_date_is_a_fixed_date_after_the_fake_week():
    # Written down: the uploader lands the fake export under this date, so it can't drift.
    assert type(fake_export.FAKE_DELIVERED) is date
    assert fake_export.FAKE_DELIVERED == date(2026, 11, 20)
    last = max(r["ts"] for r in _records(_export()))

    # An export can't hold a play from after the day it was delivered.
    assert fake_export.FAKE_DELIVERED.isoformat() > last[:10]


# AC7: the loader can't see the fake download


def test_the_fake_download_is_outside_the_fake_raw_zone():
    assert not fake_export.FAKE_EXPORT_DIR.is_relative_to(zones.FAKE_RAW_ROOT)
    assert not zones.FAKE_RAW_ROOT.is_relative_to(fake_export.FAKE_EXPORT_DIR)
    assert fake_export.FAKE_EXPORT_DIR.parent == zones.FAKE_RAW_ROOT.parent


def test_no_file_under_the_fake_raw_zone_holds_ip_addr_and_the_export_files_there_are_cleaned(
    tmp_path, monkeypatch, capsys
):
    # Until the uploader was built, nothing under the fake raw zone was an export file.
    # Now `make fake` lands the export there, cleaned: no file under it holds `ip_addr`,
    # and each export file there is the download's file of the same name minus that field.
    monkeypatch.chdir(tmp_path)

    _run_main(monkeypatch)

    raw = _tree(tmp_path / "data" / "fake" / "raw")
    assert raw
    for name, body in raw.items():
        assert b"ip_addr" not in body, name
        assert name.startswith(("spotify_api/", f"{LANDED_IN}/")), name
    # The download is where it should be, and it does hold the field, so the check above
    # is looking for the right text.
    export = _tree(tmp_path / "data" / "fake" / "export")
    assert export
    assert all(b'"ip_addr"' in body for body in export.values())
    # The export files in the raw zone: one for each file of the download, and each is
    # that file, parsed, minus `ip_addr`, with every other field as it was.
    landed = {
        name.removeprefix(f"{LANDED_IN}/"): body
        for name, body in raw.items()
        if "Streaming_History" in name or "spotify_export" in name
    }
    assert sorted(landed) == sorted(export)
    for name, body in landed.items():
        original = json.loads(export[name])
        assert json.loads(body) == [
            {key: value for key, value in record.items() if key != "ip_addr"}
            for record in original
        ]
        kept = [field for field in FIELDS if field != "ip_addr"]
        assert all(list(record) == kept for record in json.loads(body))
    # Nothing else was written anywhere.
    everything = _tree(tmp_path)
    assert len(everything) == len(raw) + len(export)
