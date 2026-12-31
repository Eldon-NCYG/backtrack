"""The Makefile must hand the values in .env to the commands it runs.

The first scaffold had a .env.example but nothing read .env, so values set there were
silently ignored. These tests run the real Makefile in a temporary folder, with a probe
target added that prints one variable.
"""

import importlib.util
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE_TARGET = "\nprobe:\n\t@printenv PROBE_VALUE || echo unset\n"


def _run_probe(folder: Path) -> str:
    (folder / "Makefile").write_text((ROOT / "Makefile").read_text() + PROBE_TARGET)
    result = subprocess.run(
        ["make", "--no-print-directory", "probe"],
        cwd=folder,
        capture_output=True,
        text=True,
        # A bare environment, so the value can only have come from the .env file.
        env={"PATH": "/usr/bin:/bin"},
        check=True,
    )
    return result.stdout.strip()


def test_values_in_env_file_reach_the_commands_make_runs(tmp_path):
    (tmp_path / ".env").write_text("PROBE_VALUE=from-the-env-file\n")
    assert _run_probe(tmp_path) == "from-the-env-file"


def test_make_still_runs_when_there_is_no_env_file(tmp_path):
    # A fresh clone and CI have no .env. That must not be an error.
    assert _run_probe(tmp_path) == "unset"


def _run_load(folder: Path, *arguments: str) -> str:
    """Run `make load` with a stand-in Python that prints what it was given, FAKE and OFFLINE."""
    (folder / "Makefile").write_text((ROOT / "Makefile").read_text())
    stand_in = folder / "python"
    stand_in.write_text(
        "#!/bin/sh\n"
        'echo "$* FAKE=${FAKE:-unset} RAW_ROOT=${RAW_ROOT:-unset}${OFFLINE:+ OFFLINE=$OFFLINE}"\n'
    )
    stand_in.chmod(0o755)
    result = subprocess.run(
        ["make", "-s", "--no-print-directory", "load", "PY=./python", *arguments],
        cwd=folder,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        check=True,
    )
    return result.stdout.strip()


def test_make_load_runs_the_loader_with_the_settings_in_env(tmp_path):
    (tmp_path / ".env").write_text("RAW_ROOT=data/raw\nWAREHOUSE=data/listening.duckdb\nFAKE=\n")

    assert _run_load(tmp_path) == "-m ingestion.load FAKE=unset RAW_ROOT=data/raw"


def test_fake_1_on_the_command_line_reaches_the_loader_over_env(tmp_path):
    # `make load FAKE=1` loads the fake raw zone even when .env names the real one.
    (tmp_path / ".env").write_text("RAW_ROOT=data/raw\nWAREHOUSE=data/listening.duckdb\nFAKE=\n")

    assert _run_load(tmp_path, "FAKE=1") == "-m ingestion.load FAKE=1 RAW_ROOT=data/raw"


def test_offline_1_on_the_command_line_reaches_the_loader(tmp_path):
    # `make load OFFLINE=1` loads the copy already in RAW_ROOT without asking the bucket.
    (tmp_path / ".env").write_text("RAW_ROOT=data/raw\nWAREHOUSE=data/listening.duckdb\n")

    assert _run_load(tmp_path, "OFFLINE=1") == (
        "-m ingestion.load FAKE=unset RAW_ROOT=data/raw OFFLINE=1"
    )


def test_the_load_targets_comment_says_what_a_real_load_fetches_and_how_to_skip_it():
    makefile = (ROOT / "Makefile").read_text().splitlines()
    target = makefile.index(next(line for line in makefile if line.startswith("load:")))
    comment = []
    for line in reversed(makefile[:target]):
        if not line.startswith("#"):
            break
        comment.insert(0, line)

    said = " ".join(line.lstrip("# ") for line in comment)
    assert "RAW_BUCKET" in said and "RAW_ROOT" in said
    assert "make load OFFLINE=1" in said
    assert "make load FAKE=1" in said
    # The command itself is as it was.
    assert makefile[target + 1] == "\t$(PY) -m ingestion.load"


def test_the_lambda_zip_takes_the_syncs_six_files_and_never_the_loader(tmp_path):
    # The function runs the sync and nothing else: `make load` stays on my laptop.
    probe = "\nprobe-sources:\n\t@echo $(LAMBDA_SOURCES)\n"
    (tmp_path / "Makefile").write_text((ROOT / "Makefile").read_text() + probe)
    result = subprocess.run(
        ["make", "-s", "--no-print-directory", "probe-sources"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        check=True,
    )

    assert result.stdout.split() == [
        "ingestion/__init__.py",
        "ingestion/raw_zone.py",
        "ingestion/api/__init__.py",
        "ingestion/api/auth.py",
        "ingestion/api/lambda_handler.py",
        "ingestion/api/sync_recently_played.py",
    ]


def test_load_build_and_all_are_phony_targets_with_help_text():
    makefile = (ROOT / "Makefile").read_text().splitlines()

    (phony,) = [line for line in makefile if line.startswith(".PHONY:")]
    for name in ("load", "build", "all"):
        assert name in phony.split(), name
        (target,) = [line for line in makefile if line.startswith(f"{name}:")]
        assert "## " in target, name


def _stand_ins(folder: Path, printer: str, load_exit: int = 0, dbt_exit: int = 0) -> Path:
    """Stand-ins for the loader, the path printer and dbt. Each one adds a line to `log`.

    One python stand-in serves both modules `make` runs with it, so it looks at its arguments.
    `printer` is the shell that stands in for `-m ingestion.warehouse_path`. The loader
    stand-in sleeps first, so a `make -j` that started the build too early would log it first.
    """
    (folder / "Makefile").write_text((ROOT / "Makefile").read_text())
    python = folder / "python"
    python.write_text(
        "#!/bin/sh\n"
        'case "$2" in\n'
        f'  ingestion.load) sleep 0.3; echo "load" >> log; exit {load_exit} ;;\n'
        f'  ingestion.warehouse_path) echo "printer FAKE=${{FAKE:-unset}}" >> log; {printer} ;;\n'
        "esac\n"
    )
    dbt = folder / "dbt"
    # It also logs which of dbt's own files are still there when it starts.
    dbt.write_text(
        "#!/bin/sh\n"
        "ls transform/target > found_by_dbt 2>/dev/null\n"
        'echo "dbt $* DBT_DUCKDB_PATH=${DBT_DUCKDB_PATH-unset}" >> log\n'
        f"exit {dbt_exit}\n"
    )
    for stand_in in (python, dbt):
        stand_in.chmod(0o755)
    return folder / "log"


def _make(folder: Path, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["make", "-s", "--no-print-directory", *arguments, "PY=./python", "DBT=./dbt"],
        cwd=folder,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
    )


DBT_BUILD = "dbt build --project-dir transform --profiles-dir transform"


def test_make_build_runs_dbt_on_the_path_the_printer_printed(tmp_path):
    # A space in the path must survive: it is one value, not two words.
    log = _stand_ins(tmp_path, 'echo "/some where/listening.duckdb"')

    result = _make(tmp_path, "build")

    assert result.returncode == 0, result.stderr
    assert log.read_text().splitlines() == [
        "printer FAKE=unset",
        f"{DBT_BUILD} DBT_DUCKDB_PATH=/some where/listening.duckdb",
    ]


def test_fake_1_on_the_command_line_reaches_the_printer_over_env(tmp_path):
    (tmp_path / ".env").write_text("RAW_ROOT=data/raw\nWAREHOUSE=data/listening.duckdb\nFAKE=\n")
    log = _stand_ins(tmp_path, "echo /w.duckdb")

    result = _make(tmp_path, "build", "FAKE=1")

    assert result.returncode == 0, result.stderr
    assert log.read_text().splitlines()[0] == "printer FAKE=1"


def test_when_the_printer_fails_make_fails_and_dbt_never_runs(tmp_path):
    log = _stand_ins(tmp_path, "echo 'Build stopped: for a reason.' >&2; exit 1")

    result = _make(tmp_path, "build")

    assert result.returncode != 0
    assert "Build stopped: for a reason." in result.stderr
    assert log.read_text().splitlines() == ["printer FAKE=unset"]


def _last_builds_files(folder: Path) -> Path:
    """What a build before this one left in transform/target/. Returns that folder."""
    target = folder / "transform" / "target"
    target.mkdir(parents=True)
    for name in ("run_results.json", "manifest.json", "graph.gpickle"):
        (target / name).write_text("the last build's")
    return target


@pytest.mark.parametrize("dbt_exit", [0, 2])
def test_make_build_removes_the_last_builds_results_and_nothing_else_before_dbt_starts(
    tmp_path, dbt_exit
):
    # dbt writes no results when the project doesn't compile. The file left by the build
    # before would then speak for this one.
    _stand_ins(tmp_path, "echo /w.duckdb", dbt_exit=dbt_exit)
    target = _last_builds_files(tmp_path)

    result = _make(tmp_path, "build")

    assert (result.returncode == 0) is (dbt_exit == 0)
    found = (tmp_path / "found_by_dbt").read_text().split()
    assert sorted(found) == ["graph.gpickle", "manifest.json"]
    assert sorted(path.name for path in target.iterdir()) == ["graph.gpickle", "manifest.json"]


def test_when_the_printer_fails_the_last_builds_results_stay(tmp_path):
    # Nothing was built, so they still say how the warehouse's last build went.
    log = _stand_ins(tmp_path, "exit 1")
    target = _last_builds_files(tmp_path)

    assert _make(tmp_path, "build").returncode != 0

    assert log.read_text().splitlines() == ["printer FAKE=unset"]
    assert (target / "run_results.json").read_text() == "the last build's"


def test_a_path_set_in_env_does_not_win_over_the_printers(tmp_path):
    (tmp_path / ".env").write_text("DBT_DUCKDB_PATH=elsewhere\n")
    log = _stand_ins(tmp_path, "echo /printed.duckdb")

    result = _make(tmp_path, "build")

    assert result.returncode == 0, result.stderr
    assert log.read_text().splitlines()[-1] == f"{DBT_BUILD} DBT_DUCKDB_PATH=/printed.duckdb"


@pytest.mark.parametrize("jobs", [[], ["-j2"]])
def test_make_all_loads_then_builds(tmp_path, jobs):
    log = _stand_ins(tmp_path, "echo /w.duckdb")

    result = _make(tmp_path, *jobs, "all")

    assert result.returncode == 0, result.stderr
    assert log.read_text().splitlines() == [
        "load",
        "printer FAKE=unset",
        f"{DBT_BUILD} DBT_DUCKDB_PATH=/w.duckdb",
    ]


@pytest.mark.parametrize("jobs", [[], ["-j2"]])
def test_when_the_load_fails_make_all_never_builds(tmp_path, jobs):
    log = _stand_ins(tmp_path, "echo /w.duckdb", load_exit=1)

    result = _make(tmp_path, *jobs, "all")

    assert result.returncode != 0
    assert log.read_text().splitlines() == ["load"]


# Every module a target runs, by the target that runs it. A recipe that ran another
# module would still be a working command, so each line is held as it is written.
RUNS = {
    "auth": "ingestion.api.auth",
    "fake": "ingestion.fake",
    "sync": "ingestion.api.sync_recently_played",
    "upload": "ingestion.export.upload_export",
    "enrich": "ingestion.lookups.enrich_tracks",
    "load": "ingestion.load",
    "compare": "ingestion.compare_sources",
    "detail-shape": "dashboard.detail_pages_shape",
}


def _recipe(target: str) -> list[str]:
    """The recipe lines under one target of the real Makefile, as they are written."""
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8").splitlines()
    (start,) = [number for number, line in enumerate(makefile) if line.startswith(f"{target}:")]
    recipe = []
    for line in makefile[start + 1 :]:
        if not line.startswith("\t"):
            break
        recipe.append(line)
    return recipe


@pytest.mark.parametrize("target", sorted(RUNS))
def test_each_target_that_runs_a_module_runs_that_module_and_nothing_else(target):
    assert _recipe(target) == [f"\t$(PY) -m {RUNS[target]}"]


def test_make_build_asks_the_path_printer_for_the_warehouse():
    assert _recipe("build")[0] == '\twarehouse="$$($(PY) -m ingestion.warehouse_path)" && \\'
    assert _recipe("build")[1] == "\t\trm -f transform/target/run_results.json && \\"
    assert len(_recipe("build")) == 3


def test_no_other_line_of_the_makefile_runs_a_module():
    # Every `$(PY) -m` in a recipe, so a new target that runs a module needs a pin here.
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8").splitlines()
    ran = [
        module
        for line in makefile
        if line.startswith("\t")
        for module in re.findall(r"\$\(PY\) -m ([\w.]+)", line)
    ]

    # The path printer runs twice: for `make build` and for `make dashboard-build`, which
    # reads the same warehouse. `make dashboard` serves the built site with Python's own
    # web server (tests/test_dashboard_make.py holds both recipes).
    assert sorted(ran) == sorted(
        [
            *RUNS.values(),
            "ingestion.warehouse_path",
            "pytest",
            "ingestion.warehouse_path",
            "http.server",
        ]
    )
    # Each one is a module that exists, under the name the recipe gives it.
    for module in ran:
        assert importlib.util.find_spec(module) is not None, module


def test_make_test_runs_the_whole_suite_unless_tests_names_a_part():
    assert _recipe("test") == ["\t$(PY) -m pytest -q $(TESTS)"]

    def asked(**env: str) -> list[str]:
        result = subprocess.run(
            ["make", "-s", "--no-print-directory", "test", "PY=echo"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            env={"PATH": "/usr/bin:/bin", **env},
            check=True,
        )
        return result.stdout.split()

    assert asked() == ["-m", "pytest", "-q"]
    # A pattern is opened out into the files it matches, as CI's parts need.
    marts = sorted(str(path.relative_to(ROOT)) for path in ROOT.glob("tests/test_marts_*.py"))
    assert len(marts) > 1
    assert asked(TESTS="tests/test_marts_*.py") == ["-m", "pytest", "-q", *marts]
    # One that says what to leave out reaches pytest as it is written.
    left_out = "--ignore-glob=tests/test_marts_*.py"
    assert asked(TESTS=left_out) == ["-m", "pytest", "-q", left_out]
