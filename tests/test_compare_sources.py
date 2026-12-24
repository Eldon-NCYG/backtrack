"""`make compare`: how the two sources compare where they overlap, in counts and shares.

Two kinds of warehouse are read here, and neither is a new `dbt build`:

- The fake week's, which conftest.py builds once for the whole run. What the command should
  print for it is worked out in Python from the fake data itself (tests/fake_union.py), with
  no SQL and nothing the models made.
- Warehouses made by hand, with the two relations the command reads holding a few invented
  plays each: the edges of the window, a source with no plays, and what must never be
  printed.

Every play, track and name in this file is invented.
"""

import hashlib
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import fake_union
import pytest

from ingestion import compare_sources, load_api, warehouse_path

ROOT = Path(__file__).resolve().parents[1]
FAKE_WAREHOUSE = Path("data/fake/listening.duckdb")
REAL_WAREHOUSE = Path("data/real.duckdb")
# The first minute of the hand-made plays. A play is given as minutes after it.
START = datetime(2031, 3, 9, 10, 0, tzinfo=UTC)
FETCHED_AT = datetime(2031, 3, 10, 0, 0, tzinfo=UTC)

FIRST_LINE = (
    "The two sources where they overlap: from the first play the API has to the last play "
    "the export has."
)
LAST_LINE = "A counted play ran 30 seconds or more and was not skipped."


def share(part: int, whole: int) -> str:
    """A share as the command prints it, worked out here and not by the command."""
    return f"{part * 100 / whole:.1f}%"


def expected_output(both: int, api_only: int, counted: int, not_counted: int) -> str:
    """What the command prints for these four counts, line by line."""
    export_only = counted + not_counted
    total = both + api_only + export_only
    lines = [
        FIRST_LINE,
        f"Plays in the overlap: {total}",
        f"Both sources have: {both} ({share(both, total)})",
        f"Only the API has: {api_only} ({share(api_only, total)})",
        f"Only the export has: {export_only} ({share(export_only, total)})",
    ]
    if export_only:
        lines += [
            f"  counted: {counted} ({share(counted, export_only)} of them)",
            f"  not counted: {not_counted} ({share(not_counted, export_only)} of them)",
        ]
    else:
        lines += ["  counted: 0", "  not counted: 0"]
    lines.append(LAST_LINE)
    return "\n".join(lines) + "\n"


# The fake week: the command run as `make compare` runs it, in the folder the fixture built.


def run_module(folder: Path, **settings: str) -> subprocess.CompletedProcess:
    """`python -m ingestion.compare_sources` in a folder, with a bare environment."""
    return subprocess.run(
        [sys.executable, "-m", "ingestion.compare_sources"],
        cwd=folder,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT), **settings},
        capture_output=True,
        text=True,
    )


def fake_counts() -> tuple[int, int, int, int]:
    """The four counts for the fake data, from the generators and ADR 0032's rules alone."""
    plays = fake_union.expected_plays()
    # A play the API has carries the API's fetch time, with an export record or without.
    starts = min(play["played_at"] for play in plays if play["fetched_at"] is not None)
    ends = max(play["played_at"] for play in plays if play["source"] == "export")
    inside = [play for play in plays if starts <= play["played_at"] <= ends]
    both = [p for p in inside if p["source"] == "export" and p["fetched_at"] is not None]
    api_only = [p for p in inside if p["source"] == "api"]
    export_only = [p for p in inside if p["source"] == "export" and p["fetched_at"] is None]
    counted = [p for p in export_only if p["is_counted"]]
    assert len(both) + len(api_only) + len(export_only) == len(inside)
    return len(both), len(api_only), len(counted), len(export_only) - len(counted)


def test_the_fake_overlap_has_plays_to_count_and_plays_on_both_sides_to_leave_out():
    # Without these the test below would hold the command to little: a window that is the
    # whole warehouse, or a count that is 0 whatever the filter, would hide a wrong query.
    both, api_only, counted, not_counted = fake_counts()
    plays = fake_union.expected_plays()
    starts = min(play["played_at"] for play in plays if play["fetched_at"] is not None)
    ends = max(play["played_at"] for play in plays if play["source"] == "export")

    assert min(both, counted, not_counted) > 0
    # The fake export has a record of every play the fake API returned up to its last
    # day, so no play inside the window is the API's alone. That line is 0 for the fake
    # data, and the hand-made warehouses below are what hold it to a number.
    assert api_only == 0
    # Outside the window, on each side, are plays the command must leave out: the export's
    # from before the first sync, and the API's from after the export's last play.
    before = [play for play in plays if play["played_at"] < starts]
    after = [play for play in plays if play["played_at"] > ends]
    assert before and {play["fetched_at"] for play in before} == {None}
    assert after and {play["source"] for play in after} == {"api"}


def test_compare_prints_the_fake_overlaps_counts_and_shares(built):
    result = run_module(built["work"])

    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout == expected_output(*fake_counts())


def test_compare_on_the_fake_week_prints_no_name_and_no_id(built):
    result = run_module(built["work"])
    con = duckdb.connect(str(built["warehouse"]), read_only=True)
    known = set()
    for column, table in (
        ("track_id", "marts.dim_track"),
        ("track_name", "marts.dim_track"),
        ("track_uri", "marts.dim_track"),
        ("isrc", "marts.dim_track"),
        ("album_id", "marts.dim_album"),
        ("album_name", "marts.dim_album"),
        ("artist_id", "marts.dim_artist"),
        ("artist_name", "marts.dim_artist"),
        ("playlist_id", "marts.dim_playlist"),
        ("playlist_name", "marts.dim_playlist"),
        ("context_uri", "marts.fct_plays"),
        ("session_id", "marts.fct_plays"),
    ):
        rows = con.execute(f"select distinct {column} from {table} where {column} is not null")
        known |= {row[0] for row in rows.fetchall()}
    con.close()

    assert len(known) > 100
    for value in sorted(known):
        assert value not in result.stdout, value
    # Nothing that looks like an ID, a URI, a date or a time either: the only digits are
    # counts and shares.
    assert "spotify:" not in result.stdout
    assert not re.search(r"[A-Za-z0-9]{22}", result.stdout)
    assert not re.search(r"\d{4}-\d{2}|\d{2}:\d{2}", result.stdout)
    assert str(built["warehouse"]) not in result.stdout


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


def test_compare_writes_no_file_and_changes_nothing_in_the_warehouse(built, tmp_path):
    # A copy of the fake week's data folder, so the session's own build is left alone.
    data = tmp_path / "data"
    (data / "fake").mkdir(parents=True)
    (data / "fake" / "listening.duckdb").write_bytes(built["warehouse"].read_bytes())
    before = fingerprint(tmp_path)

    result = run_module(tmp_path)

    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout == expected_output(*fake_counts())
    # The same files with the same bytes, last written when they were: no new file, no
    # write-ahead log left behind, and the warehouse untouched.
    assert fingerprint(tmp_path) == before
    assert sorted(before) == ["data/fake/listening.duckdb"]


def test_compare_reads_a_warehouse_it_is_not_allowed_to_write_to(built, tmp_path):
    # The file and its folder are made read-only on disk. A program that opened the
    # warehouse to write, or made a file beside it, would fail here.
    folder = tmp_path / "data" / "fake"
    folder.mkdir(parents=True)
    warehouse = folder / "listening.duckdb"
    warehouse.write_bytes(built["warehouse"].read_bytes())
    warehouse.chmod(0o444)
    folder.chmod(0o555)
    try:
        result = run_module(tmp_path)
    finally:
        folder.chmod(0o755)
        warehouse.chmod(0o644)

    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout == expected_output(*fake_counts())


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


def test_compare_opens_the_warehouse_read_only_and_runs_only_selects(
    monkeypatch, fake_zone, capsys
):
    make_warehouse(FAKE_WAREHOUSE, [(0, "t_a", "both", True), (3, "t_b", "export", False)])
    opened, statements = [], []
    real_connect = duckdb.connect

    def connect(path, **options):
        opened.append((Path(path), options))
        return Recorder(real_connect(path, **options), statements)

    monkeypatch.setattr(compare_sources.duckdb, "connect", connect)

    assert compared(capsys) == (0, expected_output(1, 0, 0, 1), "")
    # Opened once, read-only: DuckDB itself then refuses any statement that writes.
    assert opened == [(FAKE_WAREHOUSE.resolve(), {"read_only": True})]
    # And every statement it ran is a query.
    assert statements
    for statement in statements:
        assert statement.split()[0] in ("select", "with"), statement
        words = set(re.findall(r"[a-z_]+", statement.lower()))
        assert not words & {"insert", "update", "delete", "create", "drop", "alter", "copy"}


# Warehouses made by hand: the two relations the command reads, with a few invented plays.


def make_warehouse(path: Path, plays: list[tuple]) -> None:
    """A warehouse with staging.stg_plays and marts.fct_plays as far as the command reads them.

    A play is (minutes after START, track, kind, counted) and optionally a user. The kind
    says who has it: "api" is a play only the API has, "both" an export row with the API's
    fetch time, and "export" an export row with none.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute("create schema staging")
    con.execute("create schema marts")
    con.execute(
        "create table staging.stg_plays (user_id integer, played_at timestamptz, "
        "track_id varchar, source varchar, fetched_at timestamptz)"
    )
    con.execute(
        "create table marts.fct_plays (user_id integer, played_at timestamptz, "
        "track_id varchar, source varchar, is_counted boolean)"
    )
    for minutes, track_id, kind, counted, *rest in plays:
        user_id = rest[0] if rest else 1
        played_at = START + timedelta(minutes=minutes)
        source = "api" if kind == "api" else "export"
        fetched_at = None if kind == "export" else FETCHED_AT
        con.execute(
            "insert into staging.stg_plays values (?, ?, ?, ?, ?)",
            [user_id, played_at, track_id, source, fetched_at],
        )
        con.execute(
            "insert into marts.fct_plays values (?, ?, ?, ?, ?)",
            [user_id, played_at, track_id, source, counted],
        )
    con.close()


@pytest.fixture
def fake_zone(tmp_path, monkeypatch):
    """An empty folder to run in, with no setting: the fake zone, as with no .env."""
    monkeypatch.chdir(tmp_path)
    for name in ("RAW_ROOT", "WAREHOUSE", "FAKE", "USER_ID", "RAW_BUCKET", "OFFLINE"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def compared(capsys) -> tuple[int, str, str]:
    """Run the command in this process. Returns the exit code, stdout and stderr."""
    try:
        compare_sources.main()
        code = 0
    except SystemExit as stop:
        code = stop.code
    out, err = capsys.readouterr()
    return code, out, err


def test_the_overlap_runs_from_the_apis_first_play_to_the_exports_last_both_included(
    fake_zone, capsys
):
    make_warehouse(
        FAKE_WAREHOUSE,
        [
            # Before the API's first play: the export's years before the sync. Not compared.
            (-500, "t_long_ago", "export", True),
            (-1, "t_just_before", "export", False),
            # The API's first play, which the export has too: the overlap starts on it.
            (0, "t_first", "both", True),
            (5, "t_api_only", "api", True),
            (10, "t_both", "both", True),
            (15, "t_both_skipped", "both", False),
            (20, "t_export_counted", "export", True),
            (25, "t_export_skipped", "export", False),
            (30, "t_export_short", "export", False),
            # The export's last play, which only the export has: the overlap ends on it.
            (40, "t_last_of_the_export", "export", True),
            # After it: the sync went on after the export was requested. Not compared.
            (41, "t_just_after", "api", True),
            (900, "t_much_later", "api", True),
        ],
    )

    code, out, err = compared(capsys)

    assert (code, err) == (0, "")
    assert out == expected_output(both=3, api_only=1, counted=2, not_counted=2)
    # Written out once in full, so the helper above is held to the words too.
    assert out == (
        "The two sources where they overlap: from the first play the API has to the last "
        "play the export has.\n"
        "Plays in the overlap: 8\n"
        "Both sources have: 3 (37.5%)\n"
        "Only the API has: 1 (12.5%)\n"
        "Only the export has: 4 (50.0%)\n"
        "  counted: 2 (50.0% of them)\n"
        "  not counted: 2 (50.0% of them)\n"
        "A counted play ran 30 seconds or more and was not skipped.\n"
    )


def test_the_overlap_can_start_on_a_play_only_the_api_has_and_end_on_one_both_have(
    fake_zone, capsys
):
    make_warehouse(
        FAKE_WAREHOUSE,
        [
            (-10, "t_before", "export", True),
            (0, "t_first", "api", True),
            (10, "t_last", "both", True),
            (20, "t_after", "api", True),
        ],
    )

    code, out, err = compared(capsys)

    assert (code, err) == (0, "")
    assert out == expected_output(both=1, api_only=1, counted=0, not_counted=0)
    assert "  counted: 0\n  not counted: 0\n" in out


def test_two_plays_at_one_instant_and_two_users_are_each_counted_once(fake_zone, capsys):
    make_warehouse(
        FAKE_WAREHOUSE,
        [
            (0, "t_first", "both", True),
            # Two tracks at one played_at, and the same instant and track for a second user.
            (5, "t_one", "export", True),
            (5, "t_two", "export", False),
            (5, "t_one", "api", True, 2),
            (9, "t_last", "both", True),
        ],
    )

    code, out, err = compared(capsys)

    assert (code, err) == (0, "")
    assert out == expected_output(both=2, api_only=1, counted=1, not_counted=1)


@pytest.mark.parametrize(
    ("plays", "said"),
    [
        ([], "No overlap to compare: the warehouse has no play the API has.\n"),
        (
            [(0, "t_a", "export", True), (5, "t_b", "export", False)],
            "No overlap to compare: the warehouse has no play the API has.\n",
        ),
        (
            [(0, "t_a", "api", True), (5, "t_b", "api", True)],
            "No overlap to compare: the warehouse has no play the export has.\n",
        ),
        (
            # The export ends before the API begins.
            [(0, "t_a", "export", True), (5, "t_b", "api", True), (9, "t_c", "api", True)],
            "No overlap to compare: the export's last play is earlier than the API's first.\n",
        ),
    ],
    ids=["no-plays", "export-only", "api-only", "export-ends-before-the-api-begins"],
)
def test_with_no_overlap_compare_says_so_and_exits_0(fake_zone, capsys, plays, said):
    make_warehouse(FAKE_WAREHOUSE, plays)

    code, out, err = compared(capsys)

    assert (code, err) == (0, "")
    assert out == said


def test_compare_prints_no_track_no_time_and_no_path_of_a_hand_made_warehouse(fake_zone, capsys):
    make_warehouse(
        FAKE_WAREHOUSE,
        [
            (0, "4aZq9XkTm2Lw8RbN5cYv1D", "both", True),
            (7, "7pLs3HdQe6Ug0WnJ4xKo2B", "export", False),
            (9, "1cVb5NmAz8Sx3DfG6hJk9L", "api", True),
        ],
    )

    code, out, err = compared(capsys)

    assert (code, err) == (0, "")
    for never in ("4aZq9XkTm2Lw8RbN5cYv1D", "7pLs3HdQe6Ug0WnJ4xKo2B", "2031", "10:0", "duckdb"):
        assert never not in out, never
    assert str(fake_zone) not in out
    # Every digit in it is a count or a share.
    numbers = re.findall(r"\d+(?:\.\d+)?%?", out.replace(LAST_LINE, ""))
    assert numbers == ["2", "1", "50.0%", "0", "0.0%", "1", "50.0%", "0", "0.0%", "1", "100.0%"]


# Which warehouse: the loader's own rule, through the path printer `make build` uses.


def test_compare_reads_the_warehouse_the_loaders_rule_picks(fake_zone, monkeypatch, capsys):
    make_warehouse(FAKE_WAREHOUSE, [(0, "t_a", "both", True)])
    make_warehouse(
        REAL_WAREHOUSE,
        [(0, "t_a", "both", True), (1, "t_b", "api", True), (2, "t_c", "export", True)],
    )

    # No settings: the fake warehouse, as with no .env.
    assert compared(capsys) == (0, expected_output(1, 0, 0, 0), "")
    # RAW_ROOT and WAREHOUSE set: the real one.
    monkeypatch.setenv("RAW_ROOT", "data/raw")
    monkeypatch.setenv("WAREHOUSE", str(REAL_WAREHOUSE))
    assert load_api.choose_zone().name == "real"
    assert compared(capsys) == (0, expected_output(1, 1, 1, 0), "")
    # FAKE=1 on top: the fake one again, as `make load FAKE=1`.
    monkeypatch.setenv("FAKE", "1")
    assert compared(capsys) == (0, expected_output(1, 0, 0, 0), "")


def test_compare_asks_the_path_printer_and_has_no_rule_of_its_own(fake_zone, monkeypatch, capsys):
    make_warehouse(Path("data/elsewhere.duckdb"), [(0, "t_a", "both", True)])
    asked = []

    def printer():
        asked.append(True)
        return Path("data/elsewhere.duckdb").resolve()

    monkeypatch.setattr(compare_sources, "warehouse_path", printer)

    assert compared(capsys) == (0, expected_output(1, 0, 0, 0), "")
    assert asked == [True]
    assert compare_sources.warehouse_path is printer
    source = (ROOT / "ingestion" / "compare_sources.py").read_text(encoding="utf-8")
    assert "from ingestion.warehouse_path import warehouse_path" in source
    for own_rule in ("environ", "RAW_ROOT", "getenv", "FAKE_WAREHOUSE"):
        assert own_rule not in source, own_rule


def test_compare_stops_when_there_is_no_warehouse_and_makes_none(fake_zone, capsys):
    code, out, err = compared(capsys)

    assert (code, out) == (1, "")
    assert err == f"Compare stopped: {warehouse_path.NO_FAKE_WAREHOUSE}\n"
    assert not list(fake_zone.rglob("*"))


def test_compare_refuses_what_the_loader_refuses_and_never_prints_the_setting(
    fake_zone, monkeypatch, capsys
):
    monkeypatch.setenv("RAW_ROOT", "data/raw")
    monkeypatch.setenv("WAREHOUSE", "elsewhere/secret-name.duckdb")
    with pytest.raises(load_api.LoadError) as refusal:
        load_api.choose_zone()

    code, out, err = compared(capsys)

    assert (code, out) == (1, "")
    assert err == f"Compare stopped: {refusal.value}\n"
    assert "secret-name" not in err


def test_compare_stops_when_the_models_are_not_built_yet(fake_zone, capsys):
    # What `make load` leaves before the first `make build`: raw tables and no model.
    FAKE_WAREHOUSE.parent.mkdir(parents=True)
    con = duckdb.connect(str(FAKE_WAREHOUSE))
    con.execute("create schema raw")
    con.execute("create table raw.plays_api (track_id varchar)")
    con.close()
    before = fingerprint(fake_zone)

    code, out, err = compared(capsys)

    assert (code, out) == (1, "")
    assert err == "Compare stopped: The models are not built yet. Run `make build` first.\n"
    assert fingerprint(fake_zone) == before


def test_compare_stops_when_a_play_in_the_overlap_is_missing_from_fct_plays(fake_zone, capsys):
    # stg_plays is a view and fct_plays a table. After a `make load` with no `make build`
    # the view shows the new plays and the table doesn't have them yet, so a count joined
    # across the two would be short and look fine.
    make_warehouse(
        FAKE_WAREHOUSE,
        [
            (0, "t_first", "both", True),
            (5, "t_loaded_since_the_build", "export", True),
            (9, "t_last", "both", True),
        ],
    )
    con = duckdb.connect(str(FAKE_WAREHOUSE))
    con.execute("delete from marts.fct_plays where track_id = 't_loaded_since_the_build'")
    con.close()

    code, out, err = compared(capsys)

    # No numbers at all: a short count is worse than none.
    assert (code, out) == (1, "")
    assert err == (
        "Compare stopped: The marts are older than the load: a play in the overlap is not in "
        "fct_plays. Run `make build`, then `make compare` again.\n"
    )
    assert not re.search(r"\d", err)


def test_a_play_missing_from_fct_plays_outside_the_overlap_does_not_stop_compare(
    fake_zone, capsys
):
    # Plays synced after the last build are newer than the export's last play, so they are
    # outside the window and in no count.
    make_warehouse(
        FAKE_WAREHOUSE,
        [
            (-9, "t_before", "export", True),
            (0, "t_first", "both", True),
            (9, "t_last", "export", False),
            (20, "t_synced_since_the_build", "api", True),
        ],
    )
    con = duckdb.connect(str(FAKE_WAREHOUSE))
    con.execute(
        "delete from marts.fct_plays where track_id in ('t_before', 't_synced_since_the_build')"
    )
    con.close()

    assert compared(capsys) == (0, expected_output(1, 0, 0, 1), "")


def test_compare_stops_on_one_line_when_the_warehouse_is_not_a_duckdb_file(fake_zone, capsys):
    FAKE_WAREHOUSE.parent.mkdir(parents=True)
    FAKE_WAREHOUSE.write_bytes(b"not a warehouse, only some bytes " * 200)
    before = fingerprint(fake_zone)

    code, out, err = compared(capsys)

    assert (code, out) == (1, "")
    # The kind of error only: DuckDB's own message names the file's path.
    assert err == "Compare stopped: Could not open the warehouse (IOException).\n"
    assert str(fake_zone) not in err and "listening" not in err
    assert fingerprint(fake_zone) == before


def test_compare_stops_on_one_line_when_the_warehouse_is_open_for_writing_elsewhere(
    fake_zone, capsys
):
    make_warehouse(FAKE_WAREHOUSE, [(0, "t_a", "both", True)])
    # Another process holds the file open to write, as a `make load` in another terminal.
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import duckdb, sys\n"
            f"con = duckdb.connect({str(FAKE_WAREHOUSE.resolve())!r})\n"
            "print('open', flush=True)\n"
            "sys.stdin.read()\n",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "open"
        code, out, err = compared(capsys)
    finally:
        holder.communicate("")

    assert (code, out) == (1, "")
    assert err == (
        "Compare stopped: The warehouse is open in another program. Close it, then run "
        "`make compare` again.\n"
    )


def test_an_unexpected_failure_is_one_line_that_names_only_its_kind(
    fake_zone, monkeypatch, capsys
):
    def broken():
        raise RuntimeError("a message that might hold a path or a row")

    monkeypatch.setattr(compare_sources, "warehouse_path", broken)

    code, out, err = compared(capsys)

    assert (code, out) == (1, "")
    assert err == "Compare stopped: unexpected RuntimeError.\n"


# The Makefile's target.


def test_compare_is_a_phony_target_with_help_text_that_runs_the_module(tmp_path):
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    lines = makefile.splitlines()

    (phony,) = [line for line in lines if line.startswith(".PHONY:")]
    assert "compare" in phony.split()
    (target,) = [line for line in lines if line.startswith("compare:")]
    assert "## " in target
    assert "writes nothing" in target

    # Run with a stand-in Python that prints what it was given: the one module, and FAKE
    # from the command line handed on, as for `make load` and `make build`.
    (tmp_path / "Makefile").write_text(makefile)
    stand_in = tmp_path / "python"
    stand_in.write_text('#!/bin/sh\necho "$* FAKE=${FAKE:-unset}"\n')
    stand_in.chmod(0o755)
    for arguments, fake in (((), "unset"), (("FAKE=1",), "1")):
        result = subprocess.run(
            ["make", "-s", "--no-print-directory", "compare", "PY=./python", *arguments],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            env={"PATH": "/usr/bin:/bin"},
            check=True,
        )
        assert result.stdout == f"-m ingestion.compare_sources FAKE={fake}\n"
