"""The dbt project in transform/: two raw tables declared as sources, with tests on them.

dbt runs here against a small fake warehouse built in a temp folder (fake API responses,
then `make load`'s loader), never against real settings. The project's own folder must
stay clean: dbt's target and logs go under tmp_path.
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest

from ingestion import fake_api

ROOT = Path(__file__).resolve().parent.parent
TRANSFORM = ROOT / "transform"
DBT = Path(sys.executable).parent / "dbt"

PLAYS_NOT_NULL = {"user_id", "fetched_at", "position", "source_file", "loaded_at"}
PLAYLISTS_NOT_NULL = {"user_id", "fetched_at", "playlist_id", "answer", "source_file", "loaded_at"}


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


def run_dbt(work, warehouse, name, with_variable=True):
    """One `dbt build` with a bare environment and its target and logs under `work`."""
    home = work / "home"
    home.mkdir(exist_ok=True)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
    if with_variable:
        env["DBT_DUCKDB_PATH"] = str(warehouse)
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


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    work = tmp_path_factory.mktemp("dbt")
    python_module("ingestion.fake_api", work)
    python_module("ingestion.load_api", work)
    warehouse = work / "data" / "fake" / "listening.duckdb"
    before = duckdb_files_under(TRANSFORM)
    listing = transform_listing()
    result, target = run_dbt(work, warehouse, "clean")
    return {
        "work": work,
        "warehouse": warehouse,
        "result": result,
        "target": target,
        "duckdb_files_before": before,
        "transform_before": listing,
    }


def test_clean_build_passes_all_thirteen_tests(built):
    assert built["result"].returncode == 0, built["result"].stdout
    found = statuses(built["target"])
    assert len(found) == 13
    assert set(found.values()) == {"pass"}


def test_clean_build_prints_no_warning(built):
    assert "WARN=0" in built["result"].stdout
    assert "WARNING" not in built["result"].stdout


def test_sources_list_the_columns_the_warehouse_has(built):
    manifest = json.loads((built["target"] / "manifest.json").read_text())
    con = duckdb.connect(str(built["warehouse"]), read_only=True)
    for table in ("plays_api", "playlists_api"):
        source = manifest["sources"][f"source.backtrack.raw.{table}"]
        actual = [row[0] for row in con.execute(f"describe raw.{table}").fetchall()]
        assert list(source["columns"]) == actual
    con.close()


def test_every_source_table_and_column_has_a_description(built):
    manifest = json.loads((built["target"] / "manifest.json").read_text())
    assert len(manifest["sources"]) == 2
    for source in manifest["sources"].values():
        assert source["description"].strip()
        for name, column in source["columns"].items():
            assert column["description"].strip(), f"{source['name']}.{name}"


def test_not_null_tests_are_on_the_columns_the_loader_always_fills(built):
    manifest = json.loads((built["target"] / "manifest.json").read_text())
    columns = {"plays_api": set(), "playlists_api": set()}
    for node in manifest["nodes"].values():
        metadata = node.get("test_metadata")
        if metadata and metadata["name"] == "not_null":
            columns[node["sources"][0][1]].add(metadata["kwargs"]["column_name"])
    assert columns == {"plays_api": PLAYS_NOT_NULL, "playlists_api": PLAYLISTS_NOT_NULL}


@pytest.mark.parametrize(
    ("change", "failing_test"),
    [
        (
            "insert into raw.plays_api "
            "select * replace (loaded_at + interval 1 second as loaded_at) "
            "from raw.plays_api limit 1",
            "assert_raw_plays_api_key_is_unique",
        ),
        (
            "insert into raw.playlists_api "
            "select * replace (loaded_at + interval 1 second as loaded_at) "
            "from raw.playlists_api limit 1",
            "assert_raw_playlists_api_key_is_unique",
        ),
        (
            "update raw.plays_api set fetched_at = null where position = 0 "
            "and source_file = (select min(source_file) from raw.plays_api)",
            "source_not_null_raw_plays_api_fetched_at",
        ),
    ],
    ids=["repeated-play", "repeated-playlist", "null-fetched-at"],
)
def test_the_tests_fail_on_a_damaged_warehouse(built, tmp_path, change, failing_test):
    # The repeated rows differ in loaded_at, so only a key test that looks at the key
    # columns alone can catch them.
    damaged = tmp_path / "damaged.duckdb"
    shutil.copy(built["warehouse"], damaged)
    con = duckdb.connect(str(damaged))
    con.execute(change)
    con.close()

    result, target = run_dbt(tmp_path, damaged, "damaged")

    assert result.returncode != 0
    failed = [uid for uid, status in statuses(target).items() if status == "fail"]
    assert len(failed) == 1
    assert failed[0].split(".")[2] == failing_test


def test_with_no_variable_dbt_stops_and_makes_no_database_file(built, tmp_path):
    before = duckdb_files_under(tmp_path) | duckdb_files_under(TRANSFORM)

    result, _ = run_dbt(tmp_path, tmp_path / "nowhere.duckdb", "unset", with_variable=False)

    assert result.returncode != 0
    assert "DBT_DUCKDB_PATH" in result.stdout + result.stderr
    assert duckdb_files_under(tmp_path) | duckdb_files_under(TRANSFORM) == before


def test_the_runs_leave_transform_clean(built):
    # Compared with what was there before the runs: someone who has run `make build` here
    # has a git-ignored transform/target and logs, and that must not fail the test.
    assert duckdb_files_under(TRANSFORM) == built["duckdb_files_before"]
    assert transform_listing() == built["transform_before"]


def test_profile_reads_the_path_from_the_variable_and_holds_nothing_else():
    text = (TRANSFORM / "profiles.yml").read_text()
    assert text.count("env_var(") == 1
    assert "env_var('DBT_DUCKDB_PATH')" in text
    assert "env_var('DBT_DUCKDB_PATH'," not in text
    for line in text.splitlines():
        code = line.split("#")[0]
        assert not re.search(r"(^|[\s\"'])(/|~)", code), line
        assert not re.search(r"md:|token|s3|aws|\b\d{12}\b", code, re.IGNORECASE), line


def test_project_names_the_profile_and_turns_usage_stats_off(built):
    manifest = json.loads((built["target"] / "manifest.json").read_text())
    assert manifest["metadata"]["send_anonymous_usage_stats"] is False
    text = (TRANSFORM / "dbt_project.yml").read_text()
    assert re.search(r"^profile: backtrack$", text, re.MULTILINE)
    assert re.search(
        r"^flags:\n(\s+#.*\n)*\s+send_anonymous_usage_stats: false$", text, re.MULTILINE
    )


def test_store_failures_is_not_used_anywhere_in_transform():
    # Only the files git tracks: dbt's target/ and logs/ (git-ignored) name every option.
    listed = subprocess.run(
        ["git", "ls-files", "transform"], cwd=ROOT, capture_output=True, text=True, check=True
    )
    files = listed.stdout.splitlines()
    assert "transform/dbt_project.yml" in files
    for name in files:
        assert "store_failures" not in (ROOT / name).read_text(), name


@pytest.mark.parametrize(
    "path",
    ["transform/target/x", "transform/logs/x", "transform/dbt_packages/x", "transform/.user.yml"],
)
def test_git_ignores_what_dbt_writes(path):
    result = subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT)
    assert result.returncode == 0


@pytest.mark.parametrize(
    "path",
    [
        "transform/profiles.yml",
        "transform/dbt_project.yml",
        "transform/models/staging/_sources.yml",
        "transform/tests/assert_raw_plays_api_key_is_unique.sql",
    ],
)
def test_git_does_not_ignore_the_projects_own_files(path):
    # Exit 1 means "not ignored"; a .gitignore that took in all of transform/ would give 0.
    result = subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT)
    assert result.returncode == 1


# `make build` and `make all` against real make, real loader and real dbt, in a copy of the
# project under tmp_path. Each dbt run takes a few seconds, so there are only four.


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


def test_make_fake_then_make_all_with_no_env_file_builds_and_tests_the_fake_warehouse(tmp_path):
    project_copy(tmp_path)

    for target in ("fake", "all"):
        result = run_make(tmp_path, target)
        assert result.returncode == 0, result.stdout + result.stderr

    found = statuses(tmp_path / "transform" / "target")
    assert found
    assert set(found.values()) == {"pass"}
    assert duckdb_files_under(tmp_path) == {tmp_path / "data" / "fake" / "listening.duckdb"}


def real_project(folder):
    """A project copy with real settings in .env and a real warehouse `make load` has filled."""
    project_copy(folder)
    (folder / ".env").write_text("RAW_ROOT=data/raw\nWAREHOUSE=data/listening.duckdb\n")
    fake_api.write_responses(folder / "data" / "raw", fake_api.build_responses(seed=1, days=7))
    # No RAW_BUCKET in .env, so this real load reads only the raw files above: no AWS.
    result = run_make(folder, "load")
    assert result.returncode == 0, result.stdout + result.stderr
    return folder / "data" / "listening.duckdb"


def test_make_build_with_real_settings_in_env_builds_the_real_warehouse_in_a_folder_with_a_space(
    tmp_path,
):
    folder = tmp_path / "back track"
    folder.mkdir()
    real = real_project(folder)

    result = run_make(folder, "build")

    assert result.returncode == 0, result.stdout + result.stderr
    found = statuses(folder / "transform" / "target")
    assert found
    assert set(found.values()) == {"pass"}
    # The fake warehouse was never made, so dbt read the one file `make load` filled.
    assert duckdb_files_under(folder) == {real}


def test_make_all_fake_1_leaves_a_real_warehouse_untouched(tmp_path):
    real = real_project(tmp_path)
    real_bytes = real.read_bytes()

    for command in (["fake"], ["all", "FAKE=1"]):
        result = run_make(tmp_path, *command)
        assert result.returncode == 0, result.stdout + result.stderr

    assert set(statuses(tmp_path / "transform" / "target").values()) == {"pass"}
    assert real.read_bytes() == real_bytes


def test_make_build_stops_with_the_loaders_message_when_warehouse_is_in_the_fake_folder(tmp_path):
    project_copy(tmp_path)
    (tmp_path / ".env").write_text("RAW_ROOT=data/raw\nWAREHOUSE=data/fake/listening.duckdb\n")

    result = run_make(tmp_path, "build")

    assert result.returncode != 0
    assert (
        "Build stopped: WAREHOUSE points into data/fake. "
        "Real plays can't go in the fake warehouse." in result.stderr
    )
    assert not (tmp_path / "transform" / "target").exists()
