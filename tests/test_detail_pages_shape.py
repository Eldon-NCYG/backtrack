"""The yes-or-no script that picks the detail pages' shape: dashboard/detail_pages_shape.py.

The script counts the detail pages one built page each would need (each song and playlist
with a counted play, and each artist who is the primary artist of such a song), compares
the count with its threshold, and prints `yes` or `no` and nothing else.

It is run for real with `make detail-shape`, because only `make` reads `.env`: run by hand
it would answer for the fake warehouse without a word. The tests of the target run the
real Makefile in a folder that holds a copy of the code, a `.env` and two warehouses.
Most other tests run the file by its path, in a folder that holds the warehouse where
the loader's rule looks for it, with the path to this repo's code in the environment. The
count is checked in this process too, with the threshold moved to just under and to
exactly the count worked out by hand.

Every play, track and name in this file is invented.
"""

import ast
import hashlib
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest
from dashboard_pages import Play, crafted_warehouse

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "dashboard" / "detail_pages_shape.py"
FAKE_WAREHOUSE = Path("data/fake/listening.duckdb")
SETTINGS = ("RAW_ROOT", "WAREHOUSE", "FAKE", "USER_ID", "RAW_BUCKET", "OFFLINE")


def load_script():
    """The script as a module, so a test can read its constants and move its threshold."""
    spec = importlib.util.spec_from_file_location("detail_pages_shape", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shape = load_script()


def run_file(folder: Path, script: Path = SCRIPT, **settings: str) -> subprocess.CompletedProcess:
    """`python <path of the script>` in a folder, with a bare environment."""
    return subprocess.run(
        [sys.executable, str(script)],
        cwd=folder,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT), **settings},
        capture_output=True,
        text=True,
    )


def fingerprint(folder: Path) -> dict:
    """Every file under a folder: its bytes' hash and when it was last written."""
    return {
        path.relative_to(folder).as_posix(): (
            hashlib.sha256(path.read_bytes()).hexdigest(),
            path.stat().st_mtime_ns,
        )
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def warehouse_with(path: Path, songs: int, artists: int, playlists: int) -> None:
    """A warehouse with this many songs, primary artists and playlists, each with a counted play.

    Only the two tables the script reads, as far as it reads them. Song number n is by
    artist number n modulo `artists`, and the first `playlists` plays each start from a
    playlist of their own. So the pages are songs + artists + playlists.
    """
    assert 1 <= artists <= songs and playlists <= songs
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute("create schema marts")
    con.execute(
        "create table marts.fct_plays as "
        "select 'track-' || n as track_id, "
        "case when n < ? then 'list-' || n end as playlist_id, true as is_counted "
        "from range(?) as songs (n)",
        [playlists, songs],
    )
    con.execute(
        "create table marts.bridge_track_artist as "
        "select 'track-' || n as track_id, 'artist-' || (n % ?) as artist_id, "
        "0 as artist_position from range(?) as songs (n)",
        [artists, songs],
    )
    con.close()


@pytest.fixture
def fake_zone(tmp_path, monkeypatch):
    """An empty folder to run in, with no setting: the fake zone, as with no .env."""
    monkeypatch.chdir(tmp_path)
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def answered(capsys) -> tuple[int, str, str]:
    """Run the script's `main` in this process. Returns the exit code, stdout and stderr."""
    try:
        shape.main()
        code = 0
    except SystemExit as stop:
        code = stop.code
    out, err = capsys.readouterr()
    return code, out, err


# The answer, as the script is run for real.


@pytest.mark.parametrize(
    ("pages", "word"),
    [
        (shape.THRESHOLD - 1, "no"),
        (shape.THRESHOLD, "no"),
        (shape.THRESHOLD + 1, "yes"),
    ],
)
def test_just_under_and_at_the_threshold_it_prints_no_and_just_over_it_prints_yes(
    tmp_path, pages, word
):
    # A copy of the script in another folder, run by its path: it must not matter where
    # the file sits. The pages are split over the three kinds.
    copy = tmp_path / "elsewhere" / "dashboard" / "detail_pages_shape.py"
    copy.parent.mkdir(parents=True)
    shutil.copy(SCRIPT, copy)
    folder = tmp_path / "repo"
    playlists = 7
    artists = (pages - playlists) // 4
    songs = pages - playlists - artists
    warehouse_with(folder / FAKE_WAREHOUSE, songs, artists, playlists)
    before = fingerprint(folder)

    result = run_file(folder, copy)

    # One word on one line, nothing else on either stream, and exit 0.
    assert (result.returncode, result.stdout, result.stderr) == (0, f"{word}\n", "")
    # It changed nothing: the same one file, with the same bytes, last written when it was.
    assert fingerprint(folder) == before
    assert sorted(before) == ["data/fake/listening.duckdb"]


def test_the_threshold_is_a_whole_number_of_pages_above_zero():
    assert isinstance(shape.THRESHOLD, int) and not isinstance(shape.THRESHOLD, bool)
    assert shape.THRESHOLD > 0


def test_it_answers_from_a_warehouse_it_is_not_allowed_to_write_to(tmp_path):
    # The file and its folder are made read-only on disk. A script that opened the
    # warehouse to write, or made a file beside it, would fail here.
    warehouse = tmp_path / FAKE_WAREHOUSE
    warehouse_with(warehouse, 5, 2, 1)
    warehouse.chmod(0o444)
    warehouse.parent.chmod(0o555)
    try:
        result = run_file(tmp_path)
    finally:
        warehouse.parent.chmod(0o755)
        warehouse.chmod(0o644)

    assert (result.returncode, result.stdout, result.stderr) == (0, "no\n", "")


# What it counts: the pages one built page each would need.

# Hand-worked. The songs with a counted play are song-a, song-b, song-c, song-d and
# song-e: 5. song-f was only ever skipped, so it has no page. Their primary artists are
# ann (song-a, song-b), bob (song-c) and a second artist who is also called Ann (song-d):
# 3. song-e has no artist yet. cat only features on song-a, and dan is the primary artist
# of the skipped song alone, so neither has a page. The playlists a counted play was
# started from are list-1 and list-2, which Spotify made: 2. list-3 was only ever the
# start of a skipped play. 5 + 3 + 2 = 10.
PAGE_PLAYS = [
    Play("2026-03-01", "song-a", playlist="list-1"),
    Play("2026-03-01", "song-a"),
    Play("2026-03-02", "song-b", context="album"),
    Play("2026-03-02", "song-c", playlist="list-1"),
    Play("2026-03-03", "song-d", playlist="list-2"),
    Play("2026-03-03", "song-e"),
    Play("2026-03-04", "song-f", counted=False, skipped=True, playlist="list-3"),
    Play("2026-03-04", "song-a", counted=False, skipped=True),
]
PAGE_SITE = {
    "artists": {
        "song-a": ["ann", "cat"],
        "song-b": ["ann"],
        "song-c": ["bob"],
        "song-d": ["ann-2"],
        "song-e": [],
        "song-f": ["dan"],
    },
    "artist_names": {"ann": "Ann", "ann-2": "Ann"},
    "playlists": {"list-2": None},
}
PAGES = 10


@pytest.mark.parametrize(("threshold", "word"), [(PAGES - 1, "yes"), (PAGES, "no")])
def test_a_page_is_a_song_a_playlist_or_a_primary_artist_with_a_counted_play(
    fake_zone, monkeypatch, capsys, threshold, word
):
    FAKE_WAREHOUSE.parent.mkdir(parents=True)
    crafted_warehouse(PAGE_PLAYS, "2026-03-04", path=FAKE_WAREHOUSE, **PAGE_SITE).close()
    monkeypatch.setattr(shape, "THRESHOLD", threshold)

    assert answered(capsys) == (0, f"{word}\n", "")


def test_a_warehouse_with_no_play_has_no_page_and_the_answer_is_no(fake_zone, capsys):
    FAKE_WAREHOUSE.parent.mkdir(parents=True)
    crafted_warehouse([], "2026-03-04", path=FAKE_WAREHOUSE).close()

    assert answered(capsys) == (0, "no\n", "")


def test_it_answers_for_the_fake_week(built, tmp_path):
    # The warehouse `make fake && make all` builds, read through the real marts.
    data = tmp_path / "data" / "fake"
    data.mkdir(parents=True)
    (data / "listening.duckdb").write_bytes(built["warehouse"].read_bytes())

    result = run_file(tmp_path)

    assert (result.returncode, result.stdout, result.stderr) == (0, "no\n", "")


# Which warehouse it reads, and how.


class Recorder:
    """A connection that writes down each statement it is given, then runs it."""

    def __init__(self, con, statements):
        self.con = con
        self.statements = statements

    def execute(self, sql, *parameters):
        self.statements.append(sql)
        return self.con.execute(sql, *parameters)

    def close(self):
        self.con.close()


def test_it_opens_the_warehouse_read_only_once_and_runs_one_query(fake_zone, monkeypatch, capsys):
    warehouse_with(FAKE_WAREHOUSE, 5, 2, 1)
    opened, statements = [], []
    real_connect = duckdb.connect

    def connect(path, **options):
        opened.append((Path(path), options))
        return Recorder(real_connect(path, **options), statements)

    monkeypatch.setattr(shape.duckdb, "connect", connect)

    assert answered(capsys) == (0, "no\n", "")
    # Opened once, read-only: DuckDB itself then refuses any statement that writes.
    assert opened == [(FAKE_WAREHOUSE.resolve(), {"read_only": True})]
    assert len(statements) == 1
    assert statements[0].split()[0] in ("select", "with")


def test_it_reads_the_warehouse_the_loaders_rule_picks(fake_zone, monkeypatch, capsys):
    # With RAW_ROOT and WAREHOUSE set, as `make` sets them from .env, the rule picks the
    # real zone. The fake warehouse beside it holds more pages than the threshold, the
    # real one fewer: the answer says which one was read.
    monkeypatch.setattr(shape, "THRESHOLD", 20)
    warehouse_with(FAKE_WAREHOUSE, 30, 10, 5)
    warehouse_with(Path("data/real.duckdb"), 5, 2, 1)

    assert answered(capsys) == (0, "yes\n", "")

    monkeypatch.setenv("RAW_ROOT", "data/raw")
    monkeypatch.setenv("WAREHOUSE", "data/real.duckdb")

    assert answered(capsys) == (0, "no\n", "")


def test_it_asks_the_path_printer_and_has_no_rule_of_its_own(fake_zone, monkeypatch, capsys):
    monkeypatch.setattr(shape, "THRESHOLD", 20)
    warehouse_with(FAKE_WAREHOUSE, 5, 2, 1)
    other = fake_zone / "somewhere" / "else.duckdb"
    warehouse_with(other, 30, 10, 5)
    monkeypatch.setattr(shape, "warehouse_path", lambda: other)

    assert answered(capsys) == (0, "yes\n", "")


def test_no_argument_points_it_at_another_file(tmp_path):
    # A path given on the command line is not read: the answer is still the fake zone's.
    warehouse_with(tmp_path / FAKE_WAREHOUSE, 5, 2, 1)
    other = tmp_path / "other.duckdb"
    warehouse_with(other, shape.THRESHOLD + 10, 5, 5)

    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(other), "--warehouse", str(other)],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
    )

    assert (result.returncode, result.stdout, result.stderr) == (0, "no\n", "")


def test_it_imports_only_the_standard_library_duckdb_and_the_path_helper():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            # A relative import has a level above 0: the file is run by its path, where
            # there is no package to be relative to.
            assert node.level == 0
            imported += [f"{node.module}.{alias.name}" for alias in node.names]
    assert sorted(imported) == ["duckdb", "ingestion.warehouse_path.warehouse_path", "sys"]


def test_it_reads_no_argument_no_setting_and_no_file_of_its_own():
    # Names the script has no use for: each would be a second way to say which file to
    # read, or a way to write one or to send something.
    source = SCRIPT.read_text(encoding="utf-8")
    names = {node.id for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Name)}
    attributes = {
        node.attr for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Attribute)
    }
    assert not names & {"open", "os", "input", "eval", "exec", "Path", "argparse", "__file__"}
    assert not attributes & {"argv", "environ", "getenv", "stdin", "write", "sql", "executemany"}


def test_it_is_short_enough_to_read_in_a_minute():
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 100


# What it says when it can't answer: one fixed line, whatever went wrong.


def test_with_no_warehouse_it_stops_on_its_one_line_and_makes_none(tmp_path):
    result = run_file(tmp_path)

    assert (result.returncode, result.stdout) == (1, "")
    assert result.stderr == shape.NO_ANSWER + "\n"
    assert list(tmp_path.iterdir()) == []


def test_the_one_line_names_no_path_no_count_and_no_table():
    assert "\n" not in shape.NO_ANSWER
    for word in ("/", "duckdb", "fct_plays", "bridge", "marts", "data"):
        assert word not in shape.NO_ANSWER
    assert not any(character.isdigit() for character in shape.NO_ANSWER)


def test_a_warehouse_open_for_writing_elsewhere_stops_it_on_the_same_line(tmp_path):
    warehouse = tmp_path / FAKE_WAREHOUSE
    warehouse_with(warehouse, 5, 2, 1)
    # Another process holds the file open to write, as a `make load` in another terminal.
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import duckdb, sys\n"
            f"con = duckdb.connect({str(warehouse)!r})\n"
            "print('open', flush=True)\n"
            "sys.stdin.read()\n",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "open"
        result = run_file(tmp_path)
    finally:
        holder.communicate("")

    assert (result.returncode, result.stdout, result.stderr) == (1, "", shape.NO_ANSWER + "\n")


@pytest.mark.parametrize("missing", ["marts.fct_plays", "marts.bridge_track_artist"])
def test_a_missing_table_stops_it_on_the_same_line(tmp_path, missing):
    warehouse = tmp_path / FAKE_WAREHOUSE
    warehouse_with(warehouse, 5, 2, 1)
    con = duckdb.connect(str(warehouse))
    con.execute(f"drop table {missing}")
    con.close()
    before = fingerprint(tmp_path)

    result = run_file(tmp_path)

    assert (result.returncode, result.stdout, result.stderr) == (1, "", shape.NO_ANSWER + "\n")
    assert fingerprint(tmp_path) == before


def test_a_file_that_is_not_a_warehouse_stops_it_on_the_same_line(tmp_path):
    warehouse = tmp_path / FAKE_WAREHOUSE
    warehouse.parent.mkdir(parents=True)
    warehouse.write_bytes(b"not a warehouse, only some bytes " * 200)

    result = run_file(tmp_path)

    assert (result.returncode, result.stdout, result.stderr) == (1, "", shape.NO_ANSWER + "\n")


@pytest.mark.parametrize(
    "settings",
    [
        # A real zone outside data/, which the loader refuses. Its own message could name
        # the setting; the value must never show.
        {"RAW_ROOT": "data/raw", "WAREHOUSE": "/somewhere/private/plays.duckdb"},
        {"RAW_ROOT": "data/raw"},
        {"FAKE": "yes please"},
    ],
)
def test_what_the_loader_refuses_stops_it_on_the_same_line(tmp_path, settings):
    warehouse_with(tmp_path / FAKE_WAREHOUSE, 5, 2, 1)

    result = run_file(tmp_path, **settings)

    assert (result.returncode, result.stdout, result.stderr) == (1, "", shape.NO_ANSWER + "\n")


def test_an_unexpected_failure_is_the_same_line_and_no_traceback(fake_zone, monkeypatch, capsys):
    def broken():
        raise RuntimeError("a message that might hold a path or a row")

    monkeypatch.setattr(shape, "warehouse_path", broken)

    assert answered(capsys) == (1, "", shape.NO_ANSWER + "\n")


# `make detail-shape`: the way to run it, since only `make` reads `.env`.

MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")


def a_repo(folder: Path) -> Path:
    """A folder with the real Makefile, the script and the loader's code, as the repo has them."""
    (folder / "Makefile").write_text(MAKEFILE, encoding="utf-8")
    (folder / "dashboard").mkdir()
    shutil.copy(SCRIPT, folder / "dashboard" / SCRIPT.name)
    shutil.copytree(
        ROOT / "ingestion", folder / "ingestion", ignore=shutil.ignore_patterns("__pycache__")
    )
    return folder


def make(folder: Path, *arguments: str) -> subprocess.CompletedProcess:
    """`make detail-shape` in a folder, with this Python and nothing else in the environment."""
    return subprocess.run(
        ["make", "-s", "--no-print-directory", "detail-shape", f"PY={sys.executable}", *arguments],
        cwd=folder,
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )


def test_make_detail_shape_answers_for_the_warehouse_the_env_file_names(tmp_path):
    # The real warehouse needs more pages than the threshold and the fake one beside it
    # far fewer: the word says which file answered.
    a_repo(tmp_path)
    (tmp_path / ".env").write_text("RAW_ROOT=data/raw\nWAREHOUSE=data/real.duckdb\n")
    warehouse_with(tmp_path / "data" / "real.duckdb", shape.THRESHOLD + 10, 5, 5)
    warehouse_with(tmp_path / FAKE_WAREHOUSE, 5, 2, 1)
    before = fingerprint(tmp_path / "data")

    result = make(tmp_path)

    assert (result.returncode, result.stdout, result.stderr) == (0, "yes\n", "")
    # `FAKE=1` answers for the fake one, as for `make load` and `make compare`.
    result = make(tmp_path, "FAKE=1")
    assert (result.returncode, result.stdout, result.stderr) == (0, "no\n", "")
    assert fingerprint(tmp_path / "data") == before

    # The same file run by hand reads no `.env`: it answers for the fake warehouse, which is
    # why the target is the way to run it.
    by_hand = run_file(tmp_path)
    assert (by_hand.returncode, by_hand.stdout, by_hand.stderr) == (0, "no\n", "")


def test_make_detail_shape_with_no_env_file_answers_for_the_fake_warehouse(tmp_path):
    a_repo(tmp_path)
    warehouse_with(tmp_path / FAKE_WAREHOUSE, shape.THRESHOLD + 10, 5, 5)

    result = make(tmp_path)

    assert (result.returncode, result.stdout, result.stderr) == (0, "yes\n", "")


def test_make_detail_shape_with_no_warehouse_stops_on_the_one_line(tmp_path):
    a_repo(tmp_path)
    (tmp_path / ".env").write_text("RAW_ROOT=data/raw\nWAREHOUSE=data/real.duckdb\n")

    result = make(tmp_path)

    assert result.returncode != 0
    assert result.stdout == ""
    # make adds its own line about the failed recipe after the script's.
    assert result.stderr.startswith(shape.NO_ANSWER + "\n")
    assert "Traceback" not in result.stderr
    assert not (tmp_path / "data").exists()


def test_the_target_is_phony_has_help_text_and_runs_the_script_as_a_module():
    lines = MAKEFILE.splitlines()
    (phony,) = [line for line in lines if line.startswith(".PHONY:")]
    assert "detail-shape" in phony.split()
    (target,) = [line for line in lines if line.startswith("detail-shape:")]
    assert target == (
        "detail-shape: ## print `yes` or `no`: does the warehouse need more detail pages "
        "than build in five minutes? (reads the warehouse, writes nothing)"
    )
    recipe = lines[lines.index(target) + 1]
    assert recipe == "\t$(PY) -m dashboard.detail_pages_shape"
    assert not lines[lines.index(target) + 2].startswith("\t")


def test_the_script_says_to_run_it_with_make():
    text = " ".join(SCRIPT.read_text(encoding="utf-8").split())
    assert "Run it with `make detail-shape`, and in no other way." in text
    assert "Only `make` reads `.env`: run by hand, this file would answer for the fake " in text
    # No other command to run it is written down: not by its path, not with PYTHONPATH.
    assert "PYTHONPATH" not in text
    assert ".venv/bin/python" not in text
    assert "`make detail-shape`" in shape.NO_ANSWER


def test_run_by_its_path_with_no_way_to_the_loaders_code_it_stops_on_the_one_line(tmp_path):
    # With no PYTHONPATH the loader's rule cannot be imported. Still one fixed line, and
    # no traceback with a path in it.
    warehouse_with(tmp_path / FAKE_WAREHOUSE, 5, 2, 1)

    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )

    assert (result.returncode, result.stdout, result.stderr) == (1, "", shape.NO_ANSWER + "\n")

