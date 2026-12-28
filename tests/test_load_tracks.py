"""Tests for the track lookups' part of `make load`: the answers on this laptop into raw.tracks.

Invented answers only. Each test builds its raw zone in a temporary folder and runs the
loader there. A "real" zone here is real in its settings and nothing else: its files are
the generators', or written by the test, standing in data/raw.

None can reach AWS. The top-up's test hands the loader a real boto3 client whose calls
are answered by botocore's Stubber, and a test that asks for a client any other way fails.
"""

import ast
import json
import os
import sys
from pathlib import Path

import boto3
import botocore.session
import duckdb
import pytest
from botocore.stub import Stubber

from ingestion import fake as make_fake
from ingestion import load as make_load
from ingestion import raw_bucket, raw_files, raw_zone, zones
from ingestion.api import fake_api, load_api
from ingestion.export import fake_export, upload_export
from ingestion.lookups import load_tracks
from ingestion.raw_zone import S3_ROOT, TRACK_DIR, raw_path, track_path

ROOT = Path(__file__).resolve().parents[1]
FAKE_WAREHOUSE = Path("data/fake/listening.duckdb")
REAL_WAREHOUSE = Path("data/listening.duckdb")
REAL_RAW_ROOT = Path("data/raw")

# The default fake week, built once.
WEEK = fake_api.build_responses(seed=1, days=7)

BUCKET = "test-raw-zone"
REGION = "ap-southeast-2"
PROFILE = "test-read-profile"
API_PREFIX = "raw/spotify_api/"
EXPORT_PREFIX = "raw/spotify_export/"

NO_TRACKS = "No track answers in the raw zone yet: raw.tracks is empty."
FOUND_FOLDER = "spotify_api/tracks/found"
NOT_FOUND_FOLDER = "spotify_api/tracks/not_found"

# The table's columns, in order, with DuckDB's names for their types.
COLUMNS = [
    ("track_id", "VARCHAR"),
    ("found", "BOOLEAN"),
    ("answer", "JSON"),
    ("source_file", "VARCHAR"),
    ("loaded_at", "TIMESTAMP WITH TIME ZONE"),
]
TABLES = ("plays_api", "playlists_api", "plays_export", "tracks")


def invented(number: int) -> str:
    """A track ID shaped like Spotify's, 22 letters and digits, and plainly made up."""
    return f"InventedTrack{number:09d}"


ONE, TWO, THREE, GONE = invented(1), invented(2), invented(3), invented(404)
# What Spotify's regular error object looks like: a status and a message.
NOT_FOUND_BODY = {"error": {"status": 404, "message": "Resource not found"}}


def a_track(track_id: str, name: str = "Invented Track") -> dict:
    """A small answer shaped like a track object, with text that isn't ASCII."""
    return {
        "name": name,
        "id": track_id,
        "external_ids": {"isrc": "ZZINV0000001"},
        "artists": [{"id": "InventedArtist00000001", "name": "Invénted Ärtist 五"}],
        "album": {"id": "InventedAlbum000000001", "name": "Invented Album 🎧"},
    }


def as_delivered(body) -> bytes:
    """An answer's bytes with spacing a re-encode would lose, and text kept as text."""
    return json.dumps(body, ensure_ascii=False, indent=1).encode("utf-8") + b"\n"


def in_order(body) -> list:
    """An answer as a test reads it back: every object as its fields in the order written."""
    return json.loads(json.dumps(body), object_pairs_hook=list)


def save(root: Path, track_id: str, body, found: bool = True) -> Path:
    """Write one answer where the layout puts it. `body` is bytes, or something to encode."""
    path = track_path(root, track_id, found)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body if isinstance(body, bytes) else as_delivered(body))
    return path


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """An empty folder to run in, with none of .env's settings: `make test` passes them on."""
    monkeypatch.chdir(tmp_path)
    for name in (
        "FAKE",
        "RAW_ROOT",
        "WAREHOUSE",
        "USER_ID",
        "RAW_BUCKET",
        "AWS_REGION",
        "AWS_PROFILE",
        "OFFLINE",
    ):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture(autouse=True)
def no_real_aws(request, monkeypatch):
    """No test here can reach AWS: making an AWS client, by any route, fails the test."""
    # The stubbed client is a real boto3 one, so it is built first, while boto3 still can.
    if "stubbed_s3" in request.fixturenames:
        request.getfixturevalue("stubbed_s3")
    asked: list[str] = []

    def refuse(route: str):
        def refused(*args, **kwargs):
            asked.append(route)
            raise AssertionError(f"a test made an AWS client ({route})")

        return refused

    monkeypatch.setattr(make_load, "s3_client", refuse("make_load.s3_client"))
    monkeypatch.setattr(upload_export, "s3_for", refuse("upload_export.s3_for"))
    monkeypatch.setattr(boto3, "client", refuse("boto3.client"))
    monkeypatch.setattr(boto3, "resource", refuse("boto3.resource"))
    monkeypatch.setattr(boto3, "Session", refuse("boto3.Session"))
    monkeypatch.setattr(
        botocore.session.Session, "create_client", refuse("botocore's create_client")
    )
    yield asked
    assert asked == [], "a test made an AWS client"


@pytest.fixture
def fake_zone(folder, monkeypatch, capsys):
    """The fake raw zone as `make fake` leaves it."""
    monkeypatch.setattr(sys, "argv", ["fake"])
    make_fake.main()
    capsys.readouterr()
    return folder


@pytest.fixture
def real_zone(folder, monkeypatch):
    """A real zone's settings, with fake plays standing in for real ones in data/raw.

    It holds API files, no export and no track answers: a test saves the answers it needs.
    """
    fake_api.write_responses(REAL_RAW_ROOT, WEEK[:30])
    monkeypatch.setenv("RAW_ROOT", str(REAL_RAW_ROOT))
    monkeypatch.setenv("WAREHOUSE", str(REAL_WAREHOUSE))
    return folder


def load(capsys) -> tuple[int, str, str]:
    """Run the loader as `make load` does. Returns the exit code, stdout and stderr."""
    try:
        make_load.main()
        code = 0
    except SystemExit as stop:
        code = stop.code
    out, err = capsys.readouterr()
    return code, out, err


def a_load_failure(code: int, out: str, err: str) -> str:
    """The one line a failed load prints. Fails the test if it printed more, or exited 0."""
    assert code == 1
    assert out == "No RAW_BUCKET set: loading the local copy only.\n"
    assert err.count("\n") == 1, err
    assert err.startswith("Load failed: ")
    assert "Traceback" not in err
    return err


def query(warehouse: Path, sql: str, params=None) -> list[tuple]:
    with duckdb.connect(str(warehouse), read_only=True) as con:
        con.execute("set TimeZone = 'UTC'")
        return con.execute(sql, params or []).fetchall()


def track_rows(warehouse: Path = REAL_WAREHOUSE) -> list[tuple]:
    """Every row but its load time, with the answer read back in the order it is written."""
    rows = query(
        warehouse,
        "select track_id, found, answer, source_file from raw.tracks order by track_id",
    )
    return [(row[0], row[1], json.loads(row[2], object_pairs_hook=list), row[3]) for row in rows]


def columns(warehouse: Path = REAL_WAREHOUSE) -> list[tuple]:
    return query(
        warehouse,
        "select column_name, data_type from information_schema.columns "
        "where table_schema = 'raw' and table_name = 'tracks' order by ordinal_position",
    )


def other_tables(warehouse: Path) -> tuple:
    """The three raw tables that were there before raw.tracks: every row but its load time."""
    return tuple(
        query(warehouse, f"select * exclude (loaded_at) from raw.{table} order by all")
        for table in TABLES[:3]
    )


def four_tables(warehouse: Path = REAL_WAREHOUSE) -> tuple:
    """All four raw tables: their rows and the moment each was loaded."""
    return tuple(
        query(warehouse, f"select * from raw.{table} order by all") for table in TABLES
    )


def tracks_line(out: str) -> str:
    """What the load printed about raw.tracks: its last line."""
    return out.splitlines()[-1]


# The layout: one place for an answer, given by ingestion/raw_zone.py.


def test_an_answer_has_one_place_named_for_the_id_asked_for_in_a_folder_that_says_found_or_not():
    root = Path("some/raw")

    assert track_path(root, ONE, found=True) == root / FOUND_FOLDER / f"{ONE}.json"
    assert track_path(root, ONE, found=False) == root / NOT_FOUND_FOLDER / f"{ONE}.json"
    assert TRACK_DIR == Path("spotify_api/tracks")
    # A folder of its own: neither the plays' nor the playlists', nor inside either.
    for other in (raw_zone.SOURCE_DIR, raw_zone.PLAYLIST_DIR, raw_zone.EXPORT_DIR):
        assert not TRACK_DIR.is_relative_to(other)
        assert not other.is_relative_to(TRACK_DIR)


def strings_in_code(path: Path) -> list[str]:
    """Every string a file's code holds, docstrings left out: they may show the layout."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.ClassDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def test_only_raw_zone_py_spells_the_lookups_folder():
    # Every other file of ingestion/, in each source's folder too (ADR 0034), builds an
    # answer's path from the layout's own names.
    checked = 0
    for path in sorted((ROOT / "ingestion").rglob("*.py")):
        if path.name == "raw_zone.py":
            continue
        for text in strings_in_code(path):
            assert "spotify_api/tracks" not in text, path.name
            assert text not in ("found", "not_found", "tracks"), path.name
        checked += 1
    assert checked >= 10
    # The check can tell: the layout's own file does spell them.
    spelled = strings_in_code(ROOT / "ingestion" / "raw_zone.py")
    assert "spotify_api/tracks" in spelled and "found" in spelled and "not_found" in spelled


# AC8: raw.tracks, one row per answer.


def test_make_load_builds_raw_tracks_with_one_row_for_every_answer(real_zone, capsys):
    save(REAL_RAW_ROOT, ONE, a_track(ONE))
    save(REAL_RAW_ROOT, TWO, a_track(TWO, "Invented Track Two"))
    save(REAL_RAW_ROOT, GONE, NOT_FOUND_BODY, found=False)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert columns() == COLUMNS
    assert track_rows() == [
        (ONE, True, in_order(a_track(ONE)), f"{FOUND_FOLDER}/{ONE}.json"),
        (TWO, True, in_order(a_track(TWO, "Invented Track Two")), f"{FOUND_FOLDER}/{TWO}.json"),
        (GONE, False, in_order(NOT_FOUND_BODY), f"{NOT_FOUND_FOLDER}/{GONE}.json"),
    ]
    assert tracks_line(out) == "Rows in raw.tracks: 3 (2 found, 1 not found)"


def test_the_answer_is_kept_whole_as_json_with_text_that_is_not_ascii(real_zone, capsys):
    save(REAL_RAW_ROOT, ONE, a_track(ONE))

    assert load(capsys)[0] == 0

    ((answer, kind, artist, album),) = query(
        REAL_WAREHOUSE,
        "select answer, typeof(answer), answer -> 'artists' -> 0 ->> 'name', "
        "answer -> 'album' ->> 'name' from raw.tracks",
    )
    assert kind == "JSON"
    assert json.loads(answer) == a_track(ONE)
    assert (artist, album) == ("Invénted Ärtist 五", "Invented Album 🎧")


def test_the_track_id_is_the_one_asked_for_even_when_the_answer_carries_another(
    real_zone, capsys
):
    # Spotify can answer with another ID than the one asked for (a relinked track). The
    # file is named for the ID asked for, and so is the row.
    save(REAL_RAW_ROOT, ONE, a_track(THREE))

    assert load(capsys)[0] == 0

    assert query(REAL_WAREHOUSE, "select track_id, answer ->> 'id' from raw.tracks") == [
        (ONE, THREE)
    ]


def test_with_no_answers_yet_the_table_is_built_empty_with_its_columns(real_zone, capsys):
    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert columns() == COLUMNS
    assert track_rows() == []
    assert tracks_line(out) == NO_TRACKS


def test_an_empty_lookups_folder_is_no_answers_and_no_failure(real_zone, capsys):
    track_path(REAL_RAW_ROOT, ONE, found=True).parent.mkdir(parents=True)
    track_path(REAL_RAW_ROOT, ONE, found=False).parent.mkdir(parents=True)

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert track_rows() == []
    assert tracks_line(out) == NO_TRACKS


def test_the_load_is_a_full_refresh_of_all_four_tables_in_one_transaction(real_zone, capsys):
    save(REAL_RAW_ROOT, ONE, a_track(ONE))
    gone = save(REAL_RAW_ROOT, GONE, NOT_FOUND_BODY, found=False)
    assert load(capsys)[0] == 0
    first = four_tables()

    # One answer is taken away and another added: the table follows the folder.
    gone.unlink()
    save(REAL_RAW_ROOT, TWO, a_track(TWO))
    assert load(capsys)[0] == 0

    assert [row[0] for row in track_rows()] == [ONE, TWO]
    # Every table was replaced, and all four in one transaction: one load time for all.
    times = {
        when
        for table in TABLES
        for (when,) in query(REAL_WAREHOUSE, f"select distinct loaded_at from raw.{table}")
    }
    assert len(times) == 1
    earlier = {row[-1] for table in first for row in table}
    assert len(earlier) == 1 and times.isdisjoint(earlier)


def test_a_second_load_gives_the_same_rows(real_zone, capsys):
    save(REAL_RAW_ROOT, ONE, a_track(ONE))
    save(REAL_RAW_ROOT, GONE, NOT_FOUND_BODY, found=False)
    assert load(capsys)[0] == 0
    first = track_rows()

    assert load(capsys)[0] == 0

    assert track_rows() == first and len(first) == 2


def test_the_three_other_raw_tables_hold_what_they_held_without_the_answers(fake_zone, capsys):
    # The fake zone as `make fake` leaves it, answers and all.
    assert load(capsys)[0] == 0
    with_answers = other_tables(FAKE_WAREHOUSE)
    assert query(FAKE_WAREHOUSE, "select count(*) from raw.tracks") != [(0,)]

    # The same zone with the lookups' folder emptied: the other three tables don't move.
    for found in (True, False):
        for path in track_path(zones.FAKE_RAW_ROOT, ONE, found).parent.glob("*.json"):
            path.unlink()
    assert load(capsys)[0] == 0

    assert query(FAKE_WAREHOUSE, "select count(*) from raw.tracks") == [(0,)]
    assert other_tables(FAKE_WAREHOUSE) == with_answers
    assert all(rows for rows in with_answers)


# What counts as an answer, and what stops the load.


def test_a_partial_file_a_hidden_file_and_a_file_that_is_not_json_are_passed_over(
    real_zone, capsys
):
    kept = save(REAL_RAW_ROOT, ONE, a_track(ONE))
    # A save that stopped part-way, a file a Mac writes beside a copy, and a stray note.
    (kept.parent / f"{TWO}.json.123.partial").write_bytes(b'{"name": "half an ans')
    (kept.parent / f"._{TWO}.json").write_bytes(b"\x00\x05\x16\x07")
    (kept.parent / "notes.txt").write_text("not an answer")

    code, _, err = load(capsys)

    assert (code, err) == (0, "")
    assert [row[0] for row in track_rows()] == [ONE]


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        (b'{"name": "half an ans', "is not valid JSON."),
        (b"", "is not valid JSON."),
        (b'[{"name": "in a list"}]', "is not one JSON object."),
        (b'"a bare value"', "is not one JSON object."),
        (b"null", "is not one JSON object."),
        # Bodies Python's JSON reader takes and DuckDB's doesn't. `make enrich` saves none
        # of them (tests/test_enrich_tracks.py), and a file like one still stops the load.
        (b'\xef\xbb\xbf{"name": "after a byte order mark"}', "is not valid JSON."),
        ('{"name": "two bytes a letter"}'.encode("utf-16-le"), "is not valid JSON."),
        (b'{"name": "half a pair \\ud83c"}', "is not valid JSON."),
        (b'{"name": "the other half \\udfb5"}', "is not valid JSON."),
        # Bytes that are not UTF-8 at all: DuckDB can't read the file as text.
        ('{"name": "two bytes a letter"}'.encode("utf-16"), "is not UTF-8 text."),
        (b'{"name": "Inv\xe9nted"}', "is not UTF-8 text."),
    ],
)
@pytest.mark.parametrize("found", [True, False])
def test_an_answer_that_is_not_one_json_object_stops_the_load_with_all_four_tables_as_they_were(
    real_zone, capsys, body, problem, found
):
    save(REAL_RAW_ROOT, ONE, a_track(ONE))
    assert load(capsys)[0] == 0
    before = four_tables()
    save(REAL_RAW_ROOT, TWO, body, found=found)
    # A new plays file too, so a load that kept going would have changed raw.plays_api.
    fake_api.write_responses(REAL_RAW_ROOT, WEEK[30:31])

    err = a_load_failure(*load(capsys))

    where = FOUND_FOLDER if found else NOT_FOUND_FOLDER
    assert err == f"Load failed: A track answer in {where} {problem}\n"
    assert four_tables() == before


def test_an_answer_that_is_not_utf_8_is_found_among_many_and_only_its_folder_is_named(
    real_zone, capsys
):
    # The one bad file is not the first or the last, and it is in the other folder.
    for number in range(1, 6):
        save(REAL_RAW_ROOT, invented(number), a_track(invented(number)))
    assert load(capsys)[0] == 0
    before = four_tables()
    save(REAL_RAW_ROOT, GONE, b'{"error": "\xff\xfe"}', found=False)

    err = a_load_failure(*load(capsys))

    assert err == f"Load failed: A track answer in {NOT_FOUND_FOLDER} is not UTF-8 text.\n"
    assert four_tables() == before


def test_a_read_that_fails_with_every_answer_utf_8_is_left_to_say_the_kind_of_error(
    real_zone, capsys, monkeypatch
):
    # Another failure of DuckDB's is not mistaken for a file that isn't UTF-8.
    save(REAL_RAW_ROOT, ONE, a_track(ONE))

    def broken(con, paths):
        raise duckdb.InvalidInputException(f"could not read {ONE} Invented Track")

    monkeypatch.setattr(load_tracks, "read_text_of", broken)

    code, out, err = load(capsys)

    assert code == 1
    assert err == "Load failed: DuckDB stopped with InvalidInputException.\n"


def test_awkward_but_legal_answers_load(real_zone, capsys):
    # What DuckDB's JSON reader takes, so what `make enrich` may save: text that isn't
    # ASCII, an escaped pair of surrogates, an escaped NUL, a key written twice.
    bodies = {
        ONE: '{"id": "x", "name": "Invénted 五 🎧"}'.encode(),
        TWO: b'{"id": "x", "name": "a pair \\ud83c\\udfb5"}',
        THREE: b'{"id": "x", "name": "nul \\u0000", "id": "y"}',
    }
    for track_id, body in bodies.items():
        save(REAL_RAW_ROOT, track_id, body)

    code, _, err = load(capsys)

    assert (code, err) == (0, "")
    assert [row[0] for row in track_rows()] == [ONE, TWO, THREE]
    with duckdb.connect(str(REAL_WAREHOUSE), read_only=True) as con:
        names = con.execute(
            "select answer ->> '$.name' from raw.tracks order by track_id"
        ).fetchall()
    assert names[0] == ("Invénted 五 🎧",)
    assert names[1] == ("a pair 🎵",)


def test_a_folder_named_like_an_answer_is_not_an_answer(real_zone, capsys):
    kept = save(REAL_RAW_ROOT, ONE, a_track(ONE))
    (kept.parent / f"{TWO}.json").mkdir()
    (kept.parent / f"{TWO}.json" / f"{THREE}.json").write_bytes(as_delivered(a_track(THREE)))

    assert [answer.track_id for answer in load_tracks.find(REAL_RAW_ROOT)] == [ONE]
    code, _, err = load(capsys)

    assert (code, err) == (0, "")
    assert [row[0] for row in track_rows()] == [ONE]


def test_a_json_file_not_named_for_a_track_stops_the_load(real_zone, capsys):
    save(REAL_RAW_ROOT, ONE, a_track(ONE))
    assert load(capsys)[0] == 0
    before = four_tables()
    save(REAL_RAW_ROOT, "not-a-track-id", a_track(ONE))

    err = a_load_failure(*load(capsys))

    assert err == (
        f"Load failed: A .json file in {FOUND_FOLDER} is not named for the track it answers.\n"
    )
    assert four_tables() == before


def test_a_track_with_a_found_and_a_not_found_answer_stops_the_load(real_zone, capsys):
    save(REAL_RAW_ROOT, ONE, a_track(ONE))
    save(REAL_RAW_ROOT, ONE, NOT_FOUND_BODY, found=False)

    err = a_load_failure(*load(capsys))

    assert err == (
        "Load failed: A track has an answer in both spotify_api/tracks/found and "
        "spotify_api/tracks/not_found. One track has one answer.\n"
    )
    assert not REAL_WAREHOUSE.exists()


@pytest.mark.parametrize(
    "spoil",
    [
        lambda: save(REAL_RAW_ROOT, TWO, b"not json"),
        lambda: save(REAL_RAW_ROOT, TWO, b"[]", found=False),
        lambda: save(REAL_RAW_ROOT, TWO, b'{"name": "Invented \xff"}'),
        lambda: save(REAL_RAW_ROOT, TWO, '{"name": "Invented"}'.encode("utf-16")),
        lambda: save(REAL_RAW_ROOT, "Invented-Track-Misnamed", a_track(ONE)),
        lambda: save(REAL_RAW_ROOT, ONE, NOT_FOUND_BODY, found=False),
    ],
)
def test_a_failure_never_names_a_track(real_zone, capsys, spoil):
    # A file's name here is a track's ID, so no failure quotes one.
    save(REAL_RAW_ROOT, ONE, a_track(ONE))
    spoil()

    code, out, err = load(capsys)

    assert code == 1
    for text in ("Invented", "ZZINV"):
        assert text not in out + err, text


def test_a_glob_character_in_a_path_cannot_make_duckdb_read_another_answer(folder):
    # DuckDB reads a path as a glob. `data/ra[w]` is a folder of its own, and as a glob
    # it names `data/raw` and not itself.
    odd = Path("data/ra[w]")
    save(odd, ONE, a_track(ONE))
    save(Path("data/raw"), ONE, a_track(TWO))
    answers = load_tracks.find(odd)
    assert [answer.track_id for answer in answers] == [ONE]

    with duckdb.connect() as con:
        con.execute("create schema raw")
        with pytest.raises(zones.LoadError) as stopped:
            load_tracks.build(con, answers)

    assert str(stopped.value) == raw_files.OTHER_FILES


# The lookups' folder is on the laptop only: the top-up never fetches into it.


class StubbedBucket:
    """A real boto3 S3 client that can't reach AWS, answering two listings."""

    def __init__(self):
        self.client = boto3.client(
            "s3", region_name=REGION, aws_access_key_id="fake", aws_secret_access_key="fake"
        )
        self.operations: list[str] = []
        self.client.meta.events.register_first("provide-client-params.s3", self._called)
        self.stubber = Stubber(self.client)
        self.stubber.activate()

    def _called(self, params, event_name, **_):
        self.operations.append(event_name.rsplit(".", 1)[1])

    def lists(self, prefix: str, objects: dict[str, int]) -> None:
        answer = {"IsTruncated": False, "KeyCount": len(objects)}
        if objects:
            answer["Contents"] = [{"Key": key, "Size": size} for key, size in objects.items()]
        self.stubber.add_response("list_objects_v2", answer, {"Bucket": BUCKET, "Prefix": prefix})


@pytest.fixture
def stubbed_s3(folder, monkeypatch):
    for name in ("AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "fake")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fake")
    stubbed = StubbedBucket()
    yield stubbed
    stubbed.stubber.deactivate()
    stubbed.stubber.assert_no_pending_responses()


@pytest.fixture
def bucket(real_zone, stubbed_s3, monkeypatch):
    monkeypatch.setenv("RAW_BUCKET", BUCKET)
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("AWS_PROFILE", PROFILE)
    monkeypatch.setattr(make_load, "s3_client", lambda region: stubbed_s3.client)
    return stubbed_s3


def here_already() -> dict[str, int]:
    """The 30 responses `real_zone` wrote, as the bucket would list them: key and size."""
    listed = {}
    for fetched_at, _ in WEEK[:30]:
        size = raw_path(REAL_RAW_ROOT, fetched_at).stat().st_size
        listed[raw_path(S3_ROOT, fetched_at).as_posix()] = size
    return listed


def test_answers_only_on_the_laptop_are_loaded_and_the_top_up_expects_none_in_the_bucket(
    bucket, capsys
):
    save(REAL_RAW_ROOT, ONE, a_track(ONE))
    save(REAL_RAW_ROOT, GONE, NOT_FOUND_BODY, found=False)
    before = {
        path: path.read_bytes() for path in (REAL_RAW_ROOT / TRACK_DIR).rglob("*.json")
    }
    bucket.lists(API_PREFIX, here_already())
    bucket.lists(EXPORT_PREFIX, {})

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "Top-up: 30 files in the bucket, 30 already here, 0 fetched."
    # Two listings and no download: nothing was asked of the bucket about the lookups.
    assert bucket.operations == ["ListObjectsV2", "ListObjectsV2"]
    assert tracks_line(out) == "Rows in raw.tracks: 2 (1 found, 1 not found)"
    after = {path: path.read_bytes() for path in (REAL_RAW_ROOT / TRACK_DIR).rglob("*.json")}
    assert after == before and len(before) == 2


@pytest.mark.parametrize(
    "folder_in_the_bucket",
    ["spotify_api/tracks/found", "spotify_api/tracks/not_found", "spotify_api/TRACKS/Found"],
)
def test_a_key_in_the_lookups_folder_in_the_bucket_is_never_fetched(
    bucket, capsys, folder_in_the_bucket
):
    # The answers are this laptop's alone, so nothing in the bucket can become one. A Mac's
    # folders ignore case, so a key spelt in capitals would land in the same folder.
    key = f"raw/{folder_in_the_bucket}/{TWO}.json"
    bucket.lists(API_PREFIX, {**here_already(), key: 40})
    bucket.lists(EXPORT_PREFIX, {})

    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    # Passed over: not counted, and no download was asked for.
    assert out.splitlines()[0] == "Top-up: 30 files in the bucket, 30 already here, 0 fetched."
    assert bucket.operations == ["ListObjectsV2", "ListObjectsV2"]
    assert not (REAL_RAW_ROOT / TRACK_DIR).exists()
    assert tracks_line(out) == NO_TRACKS


def test_the_lookups_folder_is_in_no_part_of_the_bucket_the_top_up_copies_down():
    # Two parts are copied down, the API's and the export's, and the lookups have none.
    from ingestion.export import load_export

    parts = [value for value in vars(load_tracks).values() if isinstance(value, raw_bucket.Part)]
    assert parts == []
    assert load_api.API_FILES.prefix == API_PREFIX
    assert load_export.EXPORT_FILES.prefix == EXPORT_PREFIX


# AC9, as far as the load goes: the fake zone's answers.


def test_make_fake_then_make_load_builds_raw_tracks_from_the_fake_answers(fake_zone, capsys):
    code, out, err = load(capsys)

    assert (code, err) == (0, "")
    tables = query(
        FAKE_WAREHOUSE,
        "select table_schema, table_name from information_schema.tables order by all",
    )
    assert tables == [
        ("raw", "playlists_api"),
        ("raw", "plays_api"),
        ("raw", "plays_export"),
        ("raw", "responses_api"),
        ("raw", "tracks"),
    ]
    rows = track_rows(FAKE_WAREHOUSE)
    on_disk = sorted(
        path.relative_to(zones.FAKE_RAW_ROOT).as_posix()
        for path in (zones.FAKE_RAW_ROOT / TRACK_DIR).rglob("*.json")
    )
    assert sorted(row[3] for row in rows) == on_disk and len(rows) > 2
    for track_id, found, answer, source_file in rows:
        path = zones.FAKE_RAW_ROOT / source_file
        assert path == track_path(zones.FAKE_RAW_ROOT, track_id, found)
        assert answer == json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=list)
    found = sum(1 for row in rows if row[1])
    assert tracks_line(out) == (
        f"Rows in raw.tracks: {len(rows)} ({found} found, {len(rows) - found} not found)"
    )
    assert fake_export.FAKE_DELIVERED  # the export is there too: the load read both
