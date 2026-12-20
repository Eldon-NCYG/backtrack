"""How the tests run dbt and make: shared by test_dbt_project.py and test_staging.py.

dbt always runs against a small warehouse in a temp folder, never against real settings,
with a bare environment. Its target and logs go under the temp folder too, so the project's
own folder stays clean. The `built` fixture in conftest.py is the one clean build both
test files read.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRANSFORM = ROOT / "transform"
DBT = Path(sys.executable).parent / "dbt"


def duckdb_files_under(folder):
    return {path for path in folder.rglob("*.duckdb")}


def transform_listing():
    """Every path in transform/ with its size and last-change time."""
    return {
        path: (path.stat().st_size, path.stat().st_mtime_ns)
        for path in TRANSFORM.rglob("*")
        if path.is_file()
    }


def python_module(module, cwd):
    result = subprocess.run(
        [sys.executable, "-m", module],
        cwd=cwd,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def run_dbt(work, warehouse, name, with_variable=True, time_zone=None):
    """One `dbt build` with a bare environment and its target and logs under `work`.

    `time_zone` goes in the TZ variable, which DuckDB takes as the session's time zone.
    With none, dbt runs in the machine's own zone, as `make build` does.
    """
    home = work / "home"
    home.mkdir(exist_ok=True)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
    if with_variable:
        env["DBT_DUCKDB_PATH"] = str(warehouse)
    if time_zone:
        env["TZ"] = time_zone
    target = work / f"target-{name}"
    result = subprocess.run(
        [
            str(DBT),
            "build",
            "--project-dir",
            str(TRANSFORM),
            "--profiles-dir",
            str(TRANSFORM),
            "--target-path",
            str(target),
            "--log-path",
            str(work / f"logs-{name}"),
        ],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    return result, target


def statuses(target):
    results = json.loads((target / "run_results.json").read_text())["results"]
    return {r["unique_id"]: r["status"] for r in results}


def project_copy(folder):
    """A copy of the Makefile and the dbt project, without anything dbt has written."""
    shutil.copy(ROOT / "Makefile", folder / "Makefile")
    generated = {"target", "logs", "dbt_packages", ".user.yml"}

    def skip(directory, names):
        # Only at the top of transform/: a model folder called "logs" would still be copied.
        return generated & set(names) if Path(directory) == TRANSFORM else []

    shutil.copytree(TRANSFORM, folder / "transform", ignore=skip)


def run_make(folder, *arguments):
    """`make` in `folder` with a bare environment, this venv's Python and dbt, and a temp HOME."""
    home = folder / "home"
    home.mkdir(exist_ok=True)
    return subprocess.run(
        ["make", "-s", "--no-print-directory", *arguments, f"PY={sys.executable}", f"DBT={DBT}"],
        cwd=folder,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT), "HOME": str(home)},
        capture_output=True,
        text=True,
    )
