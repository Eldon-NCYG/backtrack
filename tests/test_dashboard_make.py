"""`make dashboard-build` and `make dashboard`, run for real with stand-ins for what they call.

The real Makefile is copied into a temporary folder. Stand-ins take the place of Python's
modules, dbt, npm and Evidence, and each adds a line to `log`, so a test reads what ran,
in what order and with which settings. No test needs Node or the installed packages.

What the two targets must hold (ADR 0030, ADR 0023):

- The warehouse is the one the loader's rule picks, handed to Evidence as a path relative
  to the source's folder. An absolute path fails there.
- No warehouse, or a source query that failed, stops the build. It never builds a site
  with nothing in it.
- A page query that failed stops it too, though Evidence's own build exits 0 then: no
  site is left with an error box where a table should be.
- Every Evidence command runs with usage statistics off, and can't download a package.
- The site is served on this laptop only, unless PHONE=1.
"""

import contextlib
import io
import ipaddress
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import ClassVar

import duckdb
import pytest

from ingestion import warehouse_path

ROOT = Path(__file__).resolve().parents[1]
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")
# The address the stand-in gives for this laptop on the network (a documentation range).
LAN = "192.0.2.7"
STATS_OFF = "stats=no offline=true"
# A page query that fails behind a table, a chart, a big value, a dropdown or an {#each}
# does not fail Evidence's strict build: it exits 0, writes the site with an error box on
# the page, and only prints a line that names the query (the real build in
# tests/test_dashboard_pages.py shows it). So the Makefile reads the build's output for
# that line's marker, which is written once, in the Makefile.
(QUERY_FAILED,) = re.findall(r"^QUERY_FAILED := (.+)$", MAKEFILE, re.MULTILINE)
A_FAILED_QUERY = f"top_songs | {QUERY_FAILED}! Binder Error: no column named plays_played"
QUERY_STOPPED_THE_BUILD = (
    f'Build stopped: a page query failed (its "{QUERY_FAILED}" line above names it). '
    "No site was written."
)


# The script `make dashboard-build` runs to look at dbt's results file before it builds,
# and the two files it accepts: the results of a whole `dbt build`, and the manifest dbt
# wrote in the same run, which lists every model and test that build was to run.
RESULTS_CHECK = ROOT / "dashboard" / "build_results_check.py"
WHOLE_RESULTS = json.dumps(
    {
        "metadata": {
            "dbt_schema_version": "https://schemas.getdbt.com/dbt/run-results/v6.json",
            "generated_at": "2027-01-09T19:45:00.000000Z",
            "invocation_id": "the-run",
        },
        "results": [{"unique_id": "model.backtrack.fct_plays", "status": "success"}],
        "args": {"which": "build", "select": [], "exclude": []},
    }
)
A_MODEL = '"model.backtrack.fct_plays": {"resource_type": "model", "config": {"enabled": true}}'
WHOLE_MANIFEST = (
    '{"metadata": {"dbt_schema_version": "https://schemas.getdbt.com/dbt/manifest/v12.json", '
    '"invocation_id": "the-run"}, "nodes": {' + A_MODEL + "}}"
)
assert json.loads(WHOLE_MANIFEST)["nodes"].keys() == {"model.backtrack.fct_plays"}
# When the stand-in warehouse was loaded: a quarter of an hour before that build finished.
LOADED = "2027-01-09 19:30:00+00"


def _warehouse(path: Path, loaded_at: str | None = LOADED) -> Path:
    """A warehouse with what the look reads: one raw table, and the time it was loaded."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute("create schema raw")
    con.execute("create table raw.responses_api (source_file varchar, loaded_at timestamptz)")
    if loaded_at is not None:
        con.execute("insert into raw.responses_api values ('a file', ?)", [loaded_at])
    con.close()
    return path


def _project(
    folder: Path,
    printer: str = "",
    *,
    installed: bool = True,
    load_exit: int = 0,
    dbt_exit: int = 0,
    sources_exit: int = 0,
    build_exit: int = 0,
    build_half_written: bool = False,
    build_out: str = "Building the pages",
    build_err: str = "",
    build_waits: bool = False,
    network: bool = True,
    results: str | None = WHOLE_RESULTS,
    manifest: str | None = WHOLE_MANIFEST,
    loaded_at: str | None = LOADED,
) -> Path:
    """A copy of the Makefile with stand-ins beside it. Returns the log they write.

    `printer` is the shell that stands in for `-m ingestion.warehouse_path`. With none
    given it prints a warehouse that exists, inside the folder: a real DuckDB file with one
    raw table, loaded at `loaded_at` (with None the table has no row). `build_out` and `build_err`
    are what the stand-in for the build step prints, on standard output and on standard
    error. With `build_half_written` it writes its site even when it then exits non-zero.
    With `build_waits` it stops for a minute before it writes its site, as a build that
    is still running when it is interrupted.

    `results` is what dbt's results file holds, transform/target/run_results.json, and a
    whole build's results when none is given. With None there is no such file. `manifest`
    is the same for transform/target/manifest.json. The look at them is the real script,
    copied in beside the stand-ins and run by the real Python, so it reads this folder's
    files: it finds them from its own place. It is handed the warehouse the printer names.
    """
    (folder / "Makefile").write_text(MAKEFILE)
    (folder / "dashboard").mkdir()
    (folder / "dashboard" / RESULTS_CHECK.name).write_text(RESULTS_CHECK.read_text())
    target = folder / "transform" / "target"
    target.mkdir(parents=True)
    if results is not None:
        (target / "run_results.json").write_text(results)
        # What the stand-in for dbt writes when a build has run, as dbt does.
        (folder / "written_by_dbt.json").write_text(results)
    if manifest is not None:
        (target / "manifest.json").write_text(manifest)
    source = folder / "dashboard" / "sources" / "backtrack"
    source.mkdir(parents=True)
    for name in ("package.json", "package-lock.json"):
        (folder / "dashboard" / name).write_text("{}\n")
    if installed:
        hidden_lock = folder / "dashboard" / "node_modules" / ".package-lock.json"
        hidden_lock.parent.mkdir()
        hidden_lock.write_text("{}\n")
    if not printer:
        warehouse = _warehouse(folder / "data" / "fake" / "listening.duckdb", loaded_at)
        printer = f'echo "{warehouse}"'

    address = f"echo {LAN}" if network else "echo 'OSError: unreachable' >&2; exit 1"
    python = folder / "python"
    python.write_text(
        "#!/bin/sh\n"
        'case "$1 $2" in\n'
        f'  "-m ingestion.load") echo "load" >> log; exit {load_exit} ;;\n'
        '  "-m ingestion.warehouse_path") echo "printer FAKE=${FAKE:-unset}" >> log; '
        f"{printer} ;;\n"
        '  "-m http.server") shift 2; echo "serve $*" >> log ;;\n'
        # The look at dbt's results file is the real script, run by the real Python, with
        # whatever make handed it: the warehouse's path.
        # What it was handed is kept, one argument on a line.
        f'  "dashboard/{RESULTS_CHECK.name} "*) printf "%s\\n" "$@" > look_arguments;'
        f' exec "{sys.executable}" "$@" ;;\n'
        # The path's arithmetic is the real one, run by the real Python.
        f'  "-c "*relpath*) exec "{sys.executable}" "$@" ;;\n'
        # The code make hands over is kept, so a test can run it with a made-up socket.
        f'  "-c "*socket*) echo "address" >> log; printf "%s" "$2" > address_code;'
        f" {address} ;;\n"
        '  *) echo "unexpected python $*" >> log; exit 64 ;;\n'
        "esac\n"
    )
    dbt = folder / "dbt"
    dbt.write_text(
        '#!/bin/sh\necho "dbt $1" >> log\n'
        "[ ! -f written_by_dbt.json ] ||"
        " cp written_by_dbt.json transform/target/run_results.json\n"
        f"exit {dbt_exit}\n"
    )
    npm = folder / "npm"
    npm.write_text(
        "#!/bin/sh\n"
        'echo "npm $* in $(basename "$PWD")" >> ../log\n'
        "mkdir -p node_modules && echo '{}' > node_modules/.package-lock.json\n"
    )
    # Evidence is started inside dashboard/, so the log is one folder up.
    evidence = folder / "evidence"
    evidence.write_text(
        "#!/bin/sh\n"
        'echo "evidence $* in $(basename "$PWD")'
        " stats=${SEND_ANONYMOUS_USAGE_STATS:-unset} offline=${npm_config_offline:-unset}"
        ' filename=${EVIDENCE_SOURCE__backtrack__filename:-unset}" >> ../log\n'
        'case "$1" in\n'
        f"  sources) exit {sources_exit} ;;\n"
        # The strict build: it says what it is doing, and when a component shows an error
        # it exits non-zero and writes no site, unless the test has it leave one half made.
        # What the temporary folder holds while it runs is kept, when a test names one.
        '  build:strict) [ -n "$TMPDIR" ] && ls "$TMPDIR" > ../during_build;'
        f" echo '{build_out}'; echo '{build_err}' >&2;"
        f"{' sleep 60;' if build_waits else ''}"
        f" [ {0 if build_half_written else build_exit} = 0 ] && mkdir -p build &&"
        " echo site > build/index.html;"
        f" exit {build_exit} ;;\n"
        # The plain build, as the real one behaves: a page that failed still gives a site,
        # with the error on the page, and exit 0. Nothing here should ever run it.
        '  build) mkdir -p build && echo "a site with errors on it" > build/index.html;'
        " exit 0 ;;\n"
        '  *) echo "unexpected evidence $*" >> ../log; exit 64 ;;\n'
        "esac\n"
    )
    for stand_in in (python, dbt, npm, evidence):
        stand_in.chmod(0o755)
    return folder / "log"


def _make(folder: Path, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "make",
            "--no-print-directory",
            *arguments,
            "PY=./python",
            "DBT=./dbt",
            "NPM=../npm",
            "EVIDENCE=../evidence",
        ],
        cwd=folder,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
    )


def _lines(log: Path) -> list[str]:
    return log.read_text().splitlines() if log.exists() else []


def _filename(line: str) -> str:
    return line.partition(" filename=")[2]


def _build_in_a_scratch_folder(folder: Path, *, trailing_slash: bool = False):
    """Run `make dashboard-build` with TMPDIR set to an empty folder of the test's own.

    Returns make's result, the folder, and what the folder held while the build step ran.
    The recipe keeps the build's output in a folder it makes under TMPDIR and must remove
    it on every path it runs to its end. Listing the folder afterwards proves nothing unless
    the recipe's folder was in it to begin with, and `mktemp -d` with no template ignores
    TMPDIR on a Mac. So the stand-in for the build lists it too. A Mac's own TMPDIR ends in
    a slash.
    """
    scratch = folder / "scratch"
    scratch.mkdir()
    result = _make(folder, "dashboard-build", f"TMPDIR={scratch}{'/' if trailing_slash else ''}")
    during = folder / "during_build"
    return result, scratch, during.read_text().split() if during.exists() else []


def _assert_the_scratch_folder_was_used_and_is_gone(scratch: Path, held: list[str]) -> None:
    assert len(held) == 1 and held[0].startswith("backtrack-dashboard-build."), held
    assert list(scratch.iterdir()) == []


# make dashboard-build


def test_dashboard_build_reads_the_printers_warehouse_then_runs_the_sources_and_the_build(tmp_path):
    log = _project(tmp_path)

    result = _make(tmp_path, "dashboard-build")

    assert result.returncode == 0, result.stderr
    relative = "../../../data/fake/listening.duckdb"
    assert _lines(log) == [
        "printer FAKE=unset",
        f"evidence sources --strict in dashboard {STATS_OFF} filename={relative}",
        # The build reads the rows the source step saved, not the warehouse. It is given
        # the same path all the same, so a path set in .env can't reach it.
        f"evidence build:strict in dashboard {STATS_OFF} filename={relative}",
    ]
    assert (tmp_path / "dashboard" / "build" / "index.html").is_file()


@pytest.mark.parametrize("place", ["inside", "outside"])
def test_the_path_evidence_gets_is_relative_to_the_sources_folder_and_names_the_same_file(
    tmp_path, place
):
    # An absolute path gets the source's folder glued in front and fails, so the path is
    # made relative to that folder. A space in it must survive: it is one value.
    project = tmp_path / "the project"
    project.mkdir()
    base = project if place == "inside" else tmp_path / "another disk"
    warehouse = _warehouse(base / "some where" / "listening.duckdb")
    log = _project(project, f'echo "{warehouse}"')

    result = _make(project, "dashboard-build")

    assert result.returncode == 0, result.stderr
    handed_over = _filename(_lines(log)[1])
    assert not Path(handed_over).is_absolute()
    source = project / "dashboard" / "sources" / "backtrack"
    assert (source / handed_over).resolve() == warehouse.resolve()
    # The look before the build is handed the same file, as the printer wrote it: one
    # argument, spaces and all.
    assert (project / "look_arguments").read_text().splitlines() == [
        "dashboard/build_results_check.py",
        str(warehouse),
    ]


def test_with_no_warehouse_the_build_stops_says_what_to_run_and_writes_no_site(tmp_path):
    # The printer's own line, which tests/test_load_api.py holds the real printer to.
    message = f"Build stopped: {warehouse_path.NO_FAKE_WAREHOUSE}"
    assert "Run `make fake`, then `make load FAKE=1`, first." in message
    log = _project(tmp_path, f"echo '{message}' >&2; exit 1", installed=False)

    result = _make(tmp_path, "dashboard-build")

    assert result.returncode != 0
    assert message in result.stderr
    # Nothing ran after the printer: no install, no Evidence, and so no site.
    assert _lines(log) == ["printer FAKE=unset"]
    assert not (tmp_path / "dashboard" / "build").exists()
    assert not (tmp_path / "dashboard" / "node_modules").exists()


NOT_WHOLE = "is not dbt's results file, or not a whole one"
NOT_A_BUILD = "holds the results of another dbt command, or of part of the project"
NO_MANIFEST = (
    "nothing says the build behind transform/target/run_results.json ran every model and "
    "test: transform/target/manifest.json is missing, unreadable or another dbt run's."
)
STOPPED = (
    "has no result for one or more of the project's models and tests: the last dbt build "
    "was stopped before it finished."
)
# The manifest of a project with a test too. The results above have no result for it, as
# when the build was stopped with Ctrl-C before the test ran.
A_TEST = '"test.backtrack.unique_fct_plays_play_id.1a2b": {"resource_type": "test"}'
TWO_NODES = WHOLE_MANIFEST.replace(A_MODEL, f"{A_MODEL}, {A_TEST}")
assert len(json.loads(TWO_NODES)["nodes"]) == 2


@pytest.mark.parametrize(
    ("results", "manifest", "said"),
    [
        # Missing, empty, half written, some other file, and another dbt command's.
        (None, WHOLE_MANIFEST, "there is no transform/target/run_results.json"),
        ("", WHOLE_MANIFEST, NOT_WHOLE),
        (WHOLE_RESULTS[: len(WHOLE_RESULTS) // 2], WHOLE_MANIFEST, NOT_WHOLE),
        ('{"some": "other file"}', WHOLE_MANIFEST, NOT_WHOLE),
        (
            WHOLE_RESULTS.replace('"results": [{', '"results": [], "was": [{'),
            WHOLE_MANIFEST,
            NOT_WHOLE,
        ),
        (WHOLE_RESULTS.replace('"build"', '"test"'), WHOLE_MANIFEST, NOT_A_BUILD),
        (
            WHOLE_RESULTS.replace('"select": []', '"select": ["fct_plays"]'),
            WHOLE_MANIFEST,
            NOT_A_BUILD,
        ),
        # A build of no rows: `dbt build --empty`.
        (WHOLE_RESULTS.replace('"select": []', '"empty": true'), WHOLE_MANIFEST, NOT_A_BUILD),
        # A whole results file with no manifest, half of one, or another run's.
        (WHOLE_RESULTS, None, NO_MANIFEST),
        (WHOLE_RESULTS, WHOLE_MANIFEST[: len(WHOLE_MANIFEST) // 2], NO_MANIFEST),
        (WHOLE_RESULTS, WHOLE_MANIFEST.replace("the-run", "another-run"), NO_MANIFEST),
        # A build that was stopped: every result it has passed, and a test has none.
        (WHOLE_RESULTS, TWO_NODES, STOPPED),
    ],
)
def test_without_a_whole_builds_results_the_build_stops_says_to_run_make_build_and_leaves_no_site(
    tmp_path, results, manifest, said
):
    # The site can't say how the last dbt build went, so none is built (ADR 0037).
    log = _project(tmp_path, installed=False, results=results, manifest=manifest)
    old_site = tmp_path / "dashboard" / "build"
    old_site.mkdir()
    (old_site / "index.html").write_text("the site of an earlier build")

    result = _make(tmp_path, "dashboard-build")

    assert result.returncode != 0
    assert f"Build stopped: transform/target/run_results.json {said}" in result.stderr or (
        f"Build stopped: {said}" in result.stderr
    )
    assert "Run `make build`, then build the dashboard again. No site was written." in (
        result.stderr
    )
    # Nothing ran after the look: no install and no Evidence. The earlier site is gone, so
    # it can't be served as if it were this build's.
    assert _lines(log) == ["printer FAKE=unset"]
    assert not old_site.exists()
    assert not (tmp_path / "dashboard" / "node_modules").exists()
    # The two files are left as they were: the look reads them and writes nothing.
    target = tmp_path / "transform" / "target"
    for name, written in (("run_results.json", results), ("manifest.json", manifest)):
        file = target / name
        assert (file.read_text() if file.exists() else None) == written
    assert sorted(path.name for path in target.iterdir()) == sorted(
        name
        for name, written in (("manifest.json", manifest), ("run_results.json", results))
        if written is not None
    )


def test_the_results_of_a_build_that_failed_are_still_a_whole_file_and_the_site_is_built(tmp_path):
    # A failed build is something the site can say: the Data health page shows it. So is
    # one whose test was skipped because its model failed: the test has a result.
    skipped = '{"unique_id": "test.backtrack.unique_fct_plays_play_id.1a2b", "status": "skipped"}'
    failed = WHOLE_RESULTS.replace('"success"}', f'"error"}}, {skipped}')
    assert len(json.loads(failed)["results"]) == 2
    log = _project(tmp_path, results=failed, manifest=TWO_NODES)

    result = _make(tmp_path, "dashboard-build")

    assert result.returncode == 0, result.stderr
    assert [line.split()[1] for line in _lines(log)[1:]] == ["sources", "build:strict"]
    assert (tmp_path / "dashboard" / "build" / "index.html").is_file()


RUN_BUILD = "Run `make build`, then build the dashboard again. No site was written."
RUN_ALL = "Run `make all`, then build the dashboard again. No site was written."
LOADED_SINCE = (
    "Build stopped: the warehouse was loaded after the last dbt build finished, so the "
    "models and the results in transform/target/run_results.json are of the rows before "
    f"that load. {RUN_BUILD}"
)
NO_LOAD = (
    "Build stopped: nothing says when the warehouse was last loaded, so nothing says the "
    "results in transform/target/run_results.json are of its rows: it can't be opened, or "
    f"its raw tables hold no load time. {RUN_ALL}"
)


@pytest.mark.parametrize(
    ("loaded_at", "said"),
    [
        # The results file was written at 19:45:00 UTC. A load at that instant, or after
        # it, is one no build has read: `make load` ran and `make build` did not.
        ("2027-01-09 19:45:00+00", LOADED_SINCE),
        ("2027-01-09 19:45:00.000001+00", LOADED_SINCE),
        ("2027-01-10 08:00:00+00", LOADED_SINCE),
        # A warehouse whose raw table holds no row says nothing about its load.
        (None, NO_LOAD),
    ],
)
def test_when_no_build_followed_the_last_load_the_build_stops_and_leaves_no_site(
    tmp_path, loaded_at, said
):
    log = _project(tmp_path, installed=False, loaded_at=loaded_at)
    old_site = tmp_path / "dashboard" / "build"
    old_site.mkdir()
    (old_site / "index.html").write_text("the site of an earlier build")

    result = _make(tmp_path, "dashboard-build")

    assert result.returncode != 0
    assert said in result.stderr
    # Nothing ran after the look: no install and no Evidence. The earlier site is gone.
    assert _lines(log) == ["printer FAKE=unset"]
    assert not old_site.exists()
    assert not (tmp_path / "dashboard" / "node_modules").exists()


def test_a_build_that_finished_a_moment_after_the_load_is_of_its_rows_and_the_site_is_built(
    tmp_path,
):
    log = _project(tmp_path, loaded_at="2027-01-09 19:44:59.999999+00")

    result = _make(tmp_path, "dashboard-build")

    assert result.returncode == 0, result.stderr
    assert [line.split()[1] for line in _lines(log)[1:]] == ["sources", "build:strict"]
    assert (tmp_path / "dashboard" / "build" / "index.html").is_file()


def test_a_warehouse_the_look_cannot_open_stops_the_build(tmp_path):
    # The printer names a file that is no DuckDB warehouse.
    warehouse = tmp_path / "data" / "listening.duckdb"
    warehouse.parent.mkdir()
    warehouse.write_text("not a warehouse")
    log = _project(tmp_path, f'echo "{warehouse}"', installed=False)

    result = _make(tmp_path, "dashboard-build")

    assert result.returncode != 0
    assert NO_LOAD in result.stderr
    assert _lines(log) == ["printer FAKE=unset"]
    assert warehouse.read_text() == "not a warehouse"


def test_the_look_at_the_results_file_comes_before_the_install_and_the_old_sites_removal():
    recipe = "\n".join(_recipe("dashboard-build"))
    look = (
        '{ $(PY) dashboard/build_results_check.py "$$warehouse" '
        "|| { rm -rf dashboard/build; exit 1; }; }"
    )
    assert recipe.count("build_results_check.py") == 1
    assert look in recipe
    assert recipe.index("ingestion.warehouse_path") < recipe.index(look)
    assert recipe.index(look) < recipe.index("dashboard/node_modules/.package-lock.json")
    assert recipe.index(look) < recipe.index("$(EVIDENCE) sources --strict")


def test_when_a_source_query_fails_the_build_never_runs_and_no_site_is_left(tmp_path):
    # `evidence sources --strict` exits 1 when a query failed. Without --strict it exits 0
    # and the build makes a site whose pages show errors.
    log = _project(tmp_path, sources_exit=1)
    old_site = tmp_path / "dashboard" / "build"
    old_site.mkdir()
    (old_site / "index.html").write_text("a site from an earlier build")

    result = _make(tmp_path, "dashboard-build")

    assert result.returncode != 0
    assert [line.split(" in ")[0] for line in _lines(log)] == [
        "printer FAKE=unset",
        "evidence sources --strict",
    ]
    assert not old_site.exists()


def test_when_a_page_fails_the_strict_build_fails_make_and_no_site_is_written(tmp_path):
    # `evidence build:strict` exits non-zero when a component on a page shows an error: one
    # handed no rows with no empty state, or a `<Value>` whose query failed. The plain
    # `evidence build` exits 0 and writes the site with the error on the page, so with it
    # this test would see a site and a make that passed.
    log = _project(tmp_path, build_exit=1)

    result = _make(tmp_path, "dashboard-build")

    assert result.returncode != 0
    assert [line.split(" in ")[0] for line in _lines(log)] == [
        "printer FAKE=unset",
        "evidence sources --strict",
        "evidence build:strict",
    ]
    assert not (tmp_path / "dashboard" / "build").exists()
    # That is Evidence's own failure, and it has said why: make adds no line about a query.
    # (make prints the recipe on standard output, and the line is in it, so only standard
    # error says whether the line was printed.)
    assert QUERY_STOPPED_THE_BUILD not in result.stderr


def test_a_site_the_strict_build_left_half_written_when_it_failed_is_removed(tmp_path):
    # Evidence may have written a part of the site by the time it stops. Whatever is in
    # build/ after a build that failed is no site to serve, so make removes it.
    log = _project(tmp_path, build_exit=1, build_half_written=True)

    result, scratch, held = _build_in_a_scratch_folder(tmp_path)

    assert result.returncode != 0
    assert [line.split(" in ")[0] for line in _lines(log)][-1] == "evidence build:strict"
    assert not (tmp_path / "dashboard" / "build").exists()
    assert QUERY_STOPPED_THE_BUILD not in result.stderr
    # No copy of what the build printed is left behind on this path either.
    _assert_the_scratch_folder_was_used_and_is_gone(scratch, held)


@pytest.mark.parametrize("printed_on", ["build_out", "build_err"])
def test_when_a_page_query_fails_and_evidence_still_exits_0_make_fails_and_no_site_is_left(
    tmp_path, printed_on
):
    log = _project(tmp_path, **{printed_on: A_FAILED_QUERY})

    result, scratch, held = _build_in_a_scratch_folder(tmp_path)

    assert result.returncode != 0
    # The build ran to its end and exited 0: the stand-in wrote its site, as Evidence does.
    assert [line.split(" in ")[0] for line in _lines(log)][-1] == "evidence build:strict"
    # Evidence's own line is still shown, then one line that says what make did about it.
    assert A_FAILED_QUERY in result.stdout.splitlines()
    assert result.stderr.splitlines().count(QUERY_STOPPED_THE_BUILD) == 1
    assert not (tmp_path / "dashboard" / "build").exists()
    # No copy of what the build printed is left behind.
    _assert_the_scratch_folder_was_used_and_is_gone(scratch, held)


def test_the_builds_output_is_shown_and_a_build_with_no_failed_query_passes(tmp_path):
    _project(
        tmp_path,
        build_out="Building 2 pages",
        build_err="A warning that names no failed query: Error in a chunk, Query cached",
    )

    # The temporary folder is named as a Mac names its own, with a slash at the end.
    result, scratch, held = _build_in_a_scratch_folder(tmp_path, trailing_slash=True)

    assert result.returncode == 0, result.stderr
    # Both of the build's streams reach the terminal.
    shown = result.stdout.splitlines()
    assert "Building 2 pages" in shown
    assert "A warning that names no failed query: Error in a chunk, Query cached" in shown
    assert QUERY_STOPPED_THE_BUILD not in result.stderr
    assert (tmp_path / "dashboard" / "build" / "index.html").read_text() == "site\n"
    _assert_the_scratch_folder_was_used_and_is_gone(scratch, held)


def _comments(makefile: str) -> str:
    """The Makefile's comment lines as one run of words, so a sentence is read whole."""
    return " ".join(
        line.lstrip("#").strip() for line in makefile.splitlines() if line.startswith("#")
    )


def test_an_interrupted_build_leaves_its_scratch_folder_and_no_site(tmp_path):
    # Ctrl-C stops the recipe where it is, so the line that removes the scratch folder
    # never runs: the folder stays under TMPDIR with what the build had printed. No site is
    # left, since the last one was removed before the source step. The Makefile's comment
    # says both, and a recipe that cleared the folder on an interrupt would fail here, to
    # be changed together with the comment.
    log = _project(tmp_path, build_waits=True)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (tmp_path / "dashboard" / "build").mkdir()
    (tmp_path / "dashboard" / "build" / "index.html").write_text("the last build's site\n")

    # Ctrl-C sends the signal to every process the command started, so make runs in a group
    # of its own and the whole group is signalled. The signal is set back to what it is in
    # a terminal first: a test run started in the background would hand down "ignore".
    process = subprocess.Popen(
        [
            "make",
            "--no-print-directory",
            "dashboard-build",
            f"TMPDIR={scratch}",
            "PY=./python",
            "DBT=./dbt",
            "NPM=../npm",
            "EVIDENCE=../evidence",
        ],
        cwd=tmp_path,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin"},
        start_new_session=True,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )
    try:
        # The stand-in for the build step lists TMPDIR as it starts, then waits.
        during = tmp_path / "during_build"
        deadline = time.monotonic() + 30
        while not (during.exists() and during.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert during.read_text().split(), "the build step never started"
        os.killpg(process.pid, signal.SIGINT)
        status = process.wait(timeout=30)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()

    assert status != 0
    assert [line.split(" in ")[0] for line in _lines(log)][-1] == "evidence build:strict"
    # The folder is still there, with the copy of the build's output and nothing else: the
    # file that says the build exited 0 was never written.
    (left,) = scratch.iterdir()
    assert left.name.startswith("backtrack-dashboard-build.")
    assert [path.name for path in left.iterdir()] == ["output"]
    # No site: not the one before, and none from the build that was stopped.
    assert not (tmp_path / "dashboard" / "build").exists()


def test_the_makefile_says_what_an_interrupted_build_leaves_behind():
    comments = _comments(MAKEFILE)
    assert "The scratch folder is removed on every path." not in comments
    for piece in (
        "The scratch folder is removed on every path the recipe runs to its end, pass or fail.",
        "A build that is interrupted (Ctrl-C) stops before that: once the build step has "
        "started, the folder stays under TMPDIR, holding what the build had printed and no "
        "rows.",
        "It leaves no site: the last one is removed before the source step, and Evidence "
        "copies the new one into dashboard/build/ only when its build has finished.",
        "A build interrupted during that copy would leave a site half written, which the "
        "next build removes first.",
        "The folder is made under TMPDIR by a template that names the place: `mktemp -d` "
        "with no template ignores TMPDIR on a Mac",
    ):
        assert piece in comments, piece


def test_the_build_is_the_strict_one_and_never_the_plain_one(tmp_path):
    log = _project(tmp_path)

    result = _make(tmp_path, "dashboard-build")

    assert result.returncode == 0, result.stderr
    ran = [line.split(" in ")[0].split()[1] for line in _lines(log) if line.startswith("evidence")]
    assert ran == ["sources", "build:strict"]
    assert (tmp_path / "dashboard" / "build" / "index.html").read_text() == "site\n"
    # As text too: `build` is never the whole of a command's name in the recipe.
    recipe = "\n".join(_recipe("dashboard-build"))
    assert recipe.count("$(EVIDENCE) build:strict") == 1
    assert not re.search(r"\$\(EVIDENCE\) build(?!:strict)", recipe)


def test_each_build_starts_with_no_rows_and_no_site_from_the_build_before(tmp_path):
    # Evidence keeps its data folder from one run to the next, and a build copies all of
    # it into the site. A query that has since been deleted would leave its rows behind,
    # so both folders are emptied first: a site holds the rows of one warehouse only.
    log = _project(tmp_path)
    stale_rows = tmp_path / "dashboard" / ".evidence" / "template" / "static" / "data" / "backtrack"
    stale_rows.mkdir(parents=True)
    (stale_rows / "gone.parquet").write_text("rows of a query that is gone")
    kept = tmp_path / "dashboard" / ".evidence" / "template" / ".profile.json"
    kept.write_text("{}")
    old_site = tmp_path / "dashboard" / "build"
    (old_site / "an-old-page").mkdir(parents=True)

    result = _make(tmp_path, "dashboard-build")

    assert result.returncode == 0, result.stderr
    assert len(_lines(log)) == 3
    assert not stale_rows.exists()
    assert not (old_site / "an-old-page").exists()
    assert (old_site / "index.html").is_file()
    assert kept.is_file()


def test_fake_1_on_the_command_line_reaches_the_printer_over_env(tmp_path):
    (tmp_path / ".env").write_text("RAW_ROOT=data/raw\nWAREHOUSE=data/listening.duckdb\nFAKE=\n")
    log = _project(tmp_path)

    result = _make(tmp_path, "dashboard-build", "FAKE=1")

    assert result.returncode == 0, result.stderr
    assert _lines(log)[0] == "printer FAKE=1"


def test_usage_statistics_stay_off_whatever_env_says(tmp_path):
    (tmp_path / ".env").write_text(
        "SEND_ANONYMOUS_USAGE_STATS=yes\nnpm_config_offline=false\n"
        "EVIDENCE_SOURCE__backtrack__filename=elsewhere.duckdb\n"
    )
    log = _project(tmp_path)

    result = _make(tmp_path, "dashboard-build")

    assert result.returncode == 0, result.stderr
    sources, build = _lines(log)[1:]
    assert f" {STATS_OFF} " in sources and f" {STATS_OFF} " in build
    # The path is the printer's too, never one set in .env.
    assert _filename(sources) == _filename(build) == "../../../data/fake/listening.duckdb"


# The Node packages: installed from the lock file, by the build that first needs them.


def test_the_first_build_installs_the_node_packages_from_the_lock_file(tmp_path):
    log = _project(tmp_path, installed=False)

    result = _make(tmp_path, "dashboard-build")

    assert result.returncode == 0, result.stderr
    assert [line.split(" stats=")[0] for line in _lines(log)] == [
        "printer FAKE=unset",
        "npm ci in dashboard",
        "evidence sources --strict in dashboard",
        "evidence build:strict in dashboard",
    ]


def test_a_later_build_installs_nothing_until_the_lock_file_changes(tmp_path):
    log = _project(tmp_path, installed=False)
    assert _make(tmp_path, "dashboard-build").returncode == 0

    assert _make(tmp_path, "dashboard-build").returncode == 0
    assert [line for line in _lines(log) if line.startswith("npm")] == ["npm ci in dashboard"]

    # A lock file newer than the install: the packages are installed again.
    hidden_lock = tmp_path / "dashboard" / "node_modules" / ".package-lock.json"
    newer = hidden_lock.stat().st_mtime + 60
    os.utime(tmp_path / "dashboard" / "package-lock.json", (newer, newer))
    assert _make(tmp_path, "dashboard-build").returncode == 0
    assert [line for line in _lines(log) if line.startswith("npm")] == ["npm ci in dashboard"] * 2


def _recipe(target: str) -> list[str]:
    """The recipe lines under one target of the real Makefile, as they are written."""
    makefile = MAKEFILE.splitlines()
    (start,) = [number for number, line in enumerate(makefile) if line.startswith(f"{target}:")]
    recipe = []
    for line in makefile[start + 1 :]:
        if not line.startswith("\t"):
            break
        recipe.append(line)
    return recipe


def test_the_install_is_npm_ci_and_nothing_forces_it():
    # `npm ci` installs exactly what the lock file lists and fails if package.json and the
    # lock file disagree. `npm install` would quietly rewrite the lock file.
    install = _recipe("dashboard/node_modules/.package-lock.json")
    # One line that says what is happening, because the install itself prints nothing.
    assert install[0].startswith("\t@echo \"Installing the dashboard's Node packages")
    assert install[1:] == ["\tcd dashboard && $(NPM) ci && touch node_modules/.package-lock.json"]
    (target,) = [
        line for line in MAKEFILE.splitlines() if line.startswith("dashboard/node_modules")
    ]
    assert target.split(":")[1].split() == ["dashboard/package.json", "dashboard/package-lock.json"]
    assert re.findall(r"\$\(NPM\) (\S+)", MAKEFILE) == ["ci"]
    code = "\n".join(line for line in MAKEFILE.splitlines() if not line.startswith("#"))
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for text in (code, workflow):
        # If an install ever needs one of these, the work stops there (ADR 0030).
        for forced in ("--force", "--legacy-peer-deps", "npm install", "npm i "):
            assert forced not in text, forced
    # `make setup` is still Python's only: CI's unit tests install no Node package.
    assert _recipe("setup") == ["\tuv sync"]


# What the recipes say, as text: the stand-ins above can't see a flag they were not given.


def test_every_evidence_command_has_usage_statistics_off_and_cannot_download():
    lines = [line for line in MAKEFILE.splitlines() if "$(EVIDENCE)" in line]
    assert [
        re.search(r"\$\(EVIDENCE\) ([\w: -]+?)(?: &&| \\|$)", line).group(1) for line in lines
    ] == [
        "sources --strict",
        "build:strict",
    ]
    for line in lines:
        assert line.startswith("\t"), line
        assert "SEND_ANONYMOUS_USAGE_STATS=no " in line, line
        # Evidence starts its build through npx. Offline, npx can only run what is installed.
        assert "npm_config_offline=true " in line, line
    # Evidence runs nowhere else: not by name, not through npx, and never `preview`, which
    # downloads a package to serve the site.
    code = "\n".join(
        # The folder Evidence writes to is named once, where the build empties it.
        line.replace("$(EVIDENCE)", "").replace(" .evidence/template/static/data ", " ")
        for line in MAKEFILE.splitlines()
        if line.startswith("\t")
    )
    for other_way in ("evidence", "npx", "preview", "npm run", "npm exec"):
        assert other_way not in code.lower().replace("evidence_source__backtrack", ""), other_way
    assert re.search(r"^EVIDENCE := node_modules/\.bin/evidence$", MAKEFILE, re.MULTILINE)
    assert re.search(r"^NPM := npm$", MAKEFILE, re.MULTILINE)


def test_both_targets_are_phony_with_help_text_and_the_build_asks_the_printer_first():
    (phony,) = [line for line in MAKEFILE.splitlines() if line.startswith(".PHONY:")]
    for name in ("dashboard", "dashboard-build"):
        # A folder called dashboard exists, so without .PHONY make would call it up to date.
        assert name in phony.split(), name
        (target,) = [line for line in MAKEFILE.splitlines() if line.startswith(f"{name}:")]
        assert "## " in target, name
    build = _recipe("dashboard-build")
    assert build[0] == '\twarehouse="$$($(PY) -m ingestion.warehouse_path)" && \\'
    # One chain: every step after the first runs only if the one before it worked.
    assert all(line.endswith(" && \\") for line in build[:-1])
    assert "dashboard/sources/backtrack" in build[1]


# make dashboard


def test_make_dashboard_builds_then_serves_the_site_on_this_laptop_only(tmp_path):
    log = _project(tmp_path)

    result = _make(tmp_path, "dashboard")

    assert result.returncode == 0, result.stderr
    assert [line.split(" in ")[0] for line in _lines(log)] == [
        "printer FAKE=unset",
        "evidence sources --strict",
        "evidence build:strict",
        "serve 8000 --bind 127.0.0.1 --directory dashboard/build",
    ]
    assert "http://127.0.0.1:8000" in result.stdout
    assert "0.0.0.0" not in result.stdout + log.read_text()


@pytest.mark.parametrize("phone", [[], ["PHONE="], ["PHONE=0"], ["PHONE=yes"], ["PHONE=11"]])
def test_without_phone_1_the_site_is_never_served_to_the_network(tmp_path, phone):
    log = _project(tmp_path)

    result = _make(tmp_path, "dashboard", *phone)

    assert result.returncode == 0, result.stderr
    served = [line for line in _lines(log) if line.startswith("serve")]
    assert served == ["serve 8000 --bind 127.0.0.1 --directory dashboard/build"]
    assert "address" not in _lines(log)
    assert LAN not in result.stdout


def test_phone_1_serves_to_the_network_and_prints_the_address_to_open(tmp_path):
    log = _project(tmp_path)

    result = _make(tmp_path, "dashboard", "PHONE=1")

    assert result.returncode == 0, result.stderr
    assert _lines(log)[-2:] == [
        "address",
        "serve 8000 --bind 0.0.0.0 --directory dashboard/build",
    ]
    assert f"http://{LAN}:8000" in result.stdout
    # It says who else can open it: the site has no login.
    assert "Anyone on the same network can open it" in result.stdout


# The stand-in Python above answers the address question with a fixed address, so it can't
# tell a right snippet from a wrong one. These tests run the snippet itself, the text the
# Makefile holds, with a made-up socket in place of the real one.

# What the made-up socket says this laptop's address and port are (documentation ranges).
ITS_ADDRESS = "198.51.100.23"
ITS_PORT = 54321
# The range the snippet may name: TEST-NET-1, which no host on the internet has.
NOWHERE = ipaddress.ip_network("192.0.2.0/24")


class _MadeUpSocket:
    """Stands in for socket.socket: keeps what it was asked, and reaches no network."""

    made: ClassVar[list] = []
    unreachable = False

    def __init__(self, *arguments, **named):
        self.arguments = arguments
        self.named = named
        self.calls = []
        _MadeUpSocket.made.append(self)

    def connect(self, address):
        self.calls.append(("connect", address))
        if _MadeUpSocket.unreachable:
            raise OSError(51, "Network is unreachable")

    def getsockname(self):
        self.calls.append(("getsockname",))
        return (ITS_ADDRESS, ITS_PORT)

    def close(self):
        self.calls.append(("close",))

    def __getattr__(self, name):
        # send, sendto, sendall, bind, listen and the rest: the snippet has no use for them.
        raise AssertionError(f"the address snippet used socket.{name}")


def _address_snippet() -> str:
    (snippet,) = re.findall(r"^LAN_ADDRESS := (.+)$", MAKEFILE, re.MULTILINE)
    return snippet


def _run_address_snippet(code: str, monkeypatch, *, unreachable: bool = False):
    """Run the snippet with the made-up socket. Returns (what it printed, the sockets made)."""
    monkeypatch.setattr(_MadeUpSocket, "made", [])
    monkeypatch.setattr(_MadeUpSocket, "unreachable", unreachable)
    monkeypatch.setattr(socket, "socket", _MadeUpSocket)

    def refuse(*arguments, **named):
        raise AssertionError("the address snippet reached for the network another way")

    # Every other way the socket module has of opening a connection or asking a name server.
    for another_way in (
        "create_connection",
        "create_server",
        "getaddrinfo",
        "gethostbyname",
        "gethostbyname_ex",
        "gethostbyaddr",
        "getfqdn",
        "socketpair",
        "fromfd",
    ):
        monkeypatch.setattr(socket, another_way, refuse)
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        exec(compile(code, "LAN_ADDRESS", "exec"), {"__name__": "__main__"})
    return printed.getvalue(), _MadeUpSocket.made


def _address_snippet_problems(code: str, monkeypatch) -> list[str]:
    """What stops a snippet from being a quiet look at this laptop's own address."""
    try:
        printed, sockets = _run_address_snippet(code, monkeypatch)
    except (SyntaxError, AssertionError, OSError, AttributeError, TypeError, NameError) as error:
        return [f"{type(error).__name__}: {error}"]
    problems = []
    if printed != f"{ITS_ADDRESS}\n":
        problems.append(f"printed {printed!r}, not the address alone")
    if len(sockets) != 1:
        return [*problems, f"{len(sockets)} sockets, not one"]
    (made,) = sockets
    if made.arguments != (socket.AF_INET, socket.SOCK_DGRAM) or made.named:
        problems.append("not a UDP socket over IPv4")
    calls = [call for call in made.calls if call != ("close",)]
    if [call[0] for call in calls] != ["connect", "getsockname"]:
        problems.append(f"called {[call[0] for call in calls]}")
        return problems
    host, port = calls[0][1]
    try:
        inside = ipaddress.ip_address(host) in NOWHERE
    except ValueError:
        inside = False
    if not inside:
        problems.append(f"connects to {host}, outside {NOWHERE}")
    if not isinstance(port, int) or not 0 < port < 65536:
        problems.append(f"port {port!r}")
    return problems


def test_the_address_snippet_prints_this_laptops_address_alone_and_sends_nothing(monkeypatch):
    code = _address_snippet()

    printed, (made,) = _run_address_snippet(code, monkeypatch)

    # The address the socket says is this laptop's, and nothing else: no port, no label.
    # The recipe puts what is printed straight into the address it tells the phone.
    assert printed == f"{ITS_ADDRESS}\n"
    # One UDP socket. Connecting a UDP socket sends no packet: it only makes the system
    # pick the network interface it would send from, whose address is the answer.
    assert made.arguments == (socket.AF_INET, socket.SOCK_DGRAM)
    assert made.named == {}
    # It names an address no host has, and nothing is sent to it: no send, no sendto.
    assert [call[0] for call in made.calls] == ["connect", "getsockname"]
    host, port = made.calls[0][1]
    assert ipaddress.ip_address(host) in NOWHERE
    assert port == 9
    assert _address_snippet_problems(code, monkeypatch) == []
    # It imports the socket module only, and the recipe hands it over inside single
    # quotes, so it holds none, and nothing make or the shell would change.
    assert re.findall(r"\bimport ([\w., ]+?);", code) == ["socket"]
    for changed_on_the_way in ("'", "$", "#", "\\", "`"):
        assert changed_on_the_way not in code, changed_on_the_way


def test_with_no_network_the_address_snippet_fails_and_prints_nothing(monkeypatch, capsys):
    # Python then exits non-zero, which is what the recipe's `||` waits for.
    with pytest.raises(OSError, match="unreachable"):
        _run_address_snippet(_address_snippet(), monkeypatch, unreachable=True)
    assert capsys.readouterr().out == ""


def test_the_code_make_hands_python_for_the_address_is_the_snippet_as_written(
    tmp_path, monkeypatch
):
    # make expands the variable and the shell unquotes it. What reaches Python is the
    # Makefile's text, character for character, and it runs as the test above has it.
    _project(tmp_path)

    result = _make(tmp_path, "dashboard", "PHONE=1")

    assert result.returncode == 0, result.stderr
    handed = (tmp_path / "address_code").read_text()
    assert handed == _address_snippet()
    assert _address_snippet_problems(handed, monkeypatch) == []
    # The recipe runs it with the project's Python, and nowhere else is the address asked.
    assert MAKEFILE.count("$(LAN_ADDRESS)") == 1
    assert "address=\"$$($(PY) -c '$(LAN_ADDRESS)')\" ||" in "\n".join(_recipe("dashboard"))


@pytest.mark.parametrize(
    "wrong",
    [
        # Prints the port too, or all of what the socket says.
        "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM);"
        ' s.connect(("192.0.2.1", 9)); print(s.getsockname())',
        "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM);"
        ' s.connect(("192.0.2.1", 9)); print(*s.getsockname())',
        # A syntax error.
        "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM;"
        ' s.connect(("192.0.2.1", 9)); print(s.getsockname()[0])',
        # A real host, by address and by name.
        "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM);"
        ' s.connect(("8.8.8.8", 80)); print(s.getsockname()[0])',
        "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM);"
        ' s.connect(("example.com", 80)); print(s.getsockname()[0])',
        # A TCP socket, whose connect does send.
        "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_STREAM);"
        ' s.connect(("192.0.2.1", 9)); print(s.getsockname()[0])',
        "import socket; s = socket.socket(); "
        's.connect(("192.0.2.1", 9)); print(s.getsockname()[0])',
        # Sends something.
        "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM);"
        ' s.connect(("192.0.2.1", 9)); s.send(b"x"); print(s.getsockname()[0])',
        "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM);"
        ' s.sendto(b"x", ("192.0.2.1", 9)); print(s.getsockname()[0])',
        # Asks a name server, or opens a connection another way.
        "import socket; print(socket.gethostbyname(socket.gethostname()))",
        'import socket; print(socket.create_connection(("192.0.2.1", 9)).getsockname()[0])',
        # Never connects, so the answer would be 0.0.0.0.
        "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM);"
        " print(s.getsockname()[0])",
        # Prints something beside the address.
        "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM);"
        ' s.connect(("192.0.2.1", 9)); print("address:", s.getsockname()[0])',
    ],
)
def test_an_address_snippet_that_does_anything_else_is_caught(wrong, monkeypatch):
    assert _address_snippet_problems(wrong, monkeypatch) != []


def test_phone_1_with_no_network_stops_without_serving(tmp_path):
    log = _project(tmp_path, network=False)

    result = _make(tmp_path, "dashboard", "PHONE=1")

    assert result.returncode != 0
    assert "PHONE=1 needs a network" in result.stderr
    assert not [line for line in _lines(log) if line.startswith("serve")]


def test_the_port_can_be_changed(tmp_path):
    log = _project(tmp_path)

    result = _make(tmp_path, "dashboard", "PHONE=1", "DASHBOARD_PORT=8123")

    assert result.returncode == 0, result.stderr
    assert _lines(log)[-1] == "serve 8123 --bind 0.0.0.0 --directory dashboard/build"
    assert f"http://{LAN}:8123" in result.stdout


@pytest.mark.parametrize("jobs", [[], ["-j2"]])
def test_refresh_1_loads_and_builds_the_models_first(tmp_path, jobs):
    log = _project(tmp_path)

    result = _make(tmp_path, *jobs, "dashboard", "REFRESH=1")

    assert result.returncode == 0, result.stderr
    assert [line.split(" in ")[0] for line in _lines(log)] == [
        "load",
        "printer FAKE=unset",
        "dbt build",
        "printer FAKE=unset",
        "evidence sources --strict",
        "evidence build:strict",
        "serve 8000 --bind 127.0.0.1 --directory dashboard/build",
    ]


@pytest.mark.parametrize("refresh", [[], ["REFRESH="], ["REFRESH=0"]])
def test_without_refresh_1_the_site_is_built_from_what_is_already_loaded(tmp_path, refresh):
    log = _project(tmp_path)

    result = _make(tmp_path, "dashboard", *refresh)

    assert result.returncode == 0, result.stderr
    assert "load" not in _lines(log)
    assert "dbt build" not in _lines(log)
    assert _lines(log)[-1].startswith("serve ")


@pytest.mark.parametrize(
    ("failing", "ran"),
    [
        ({"load_exit": 1}, ["load"]),
        ({"dbt_exit": 1}, ["load", "printer FAKE=unset", "dbt build"]),
    ],
)
def test_when_the_refresh_fails_nothing_is_built_or_served(tmp_path, failing, ran):
    log = _project(tmp_path, **failing)
    old_site = tmp_path / "dashboard" / "build"
    old_site.mkdir()
    (old_site / "index.html").write_text("a site from an earlier build")

    result = _make(tmp_path, "dashboard", "REFRESH=1")

    assert result.returncode != 0
    assert _lines(log) == ran


@pytest.mark.parametrize(
    "failing", [{"sources_exit": 1}, {"build_exit": 1}, {"build_out": A_FAILED_QUERY}]
)
def test_when_the_build_fails_nothing_is_served(tmp_path, failing):
    log = _project(tmp_path, **failing)

    result = _make(tmp_path, "dashboard", "PHONE=1")

    assert result.returncode != 0
    assert not [line for line in _lines(log) if line.startswith(("serve", "address"))]


def test_the_site_is_served_by_pythons_own_server_from_the_built_folder():
    serve = [line for line in _recipe("dashboard") if "http.server" in line]
    assert serve == [
        '\t$(PY) -m http.server $(DASHBOARD_PORT) --bind "$$bind" --directory dashboard/build'
    ]
    recipe = "\n".join(_recipe("dashboard"))
    # The two addresses it can bind to, and the one test that picks between them.
    assert re.findall(r"bind=(\S+?);", recipe) == ["0.0.0.0", "127.0.0.1"]
    assert recipe.count('if [ "$(PHONE)" = "1" ]; then') == 1
    assert recipe.count('if [ "$(REFRESH)" = "1" ]; then') == 1
    assert re.search(r"^DASHBOARD_PORT \?= 8000$", MAKEFILE, re.MULTILINE)
