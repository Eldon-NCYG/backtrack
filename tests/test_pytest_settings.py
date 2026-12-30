"""What a test run leaves in the temp folder, under this project's own pytest settings.

A strict-build test writes a whole site there, so a run that keeps every test's folder
takes gigabytes. Each test here runs pytest on a small file of its own, in a temp folder
of its own, with the settings in `pyproject.toml`.
"""

import os
import subprocess
import sys
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"

PASSES = """
def test_passes(tmp_path):
    (tmp_path / "site.txt").write_text("built")
"""
FAILS = """
def test_fails(tmp_path):
    (tmp_path / "site.txt").write_text("built")
    assert False
"""
SHARES_A_FOLDER = """
import pytest

@pytest.fixture(scope="session")
def shared(tmp_path_factory):
    folder = tmp_path_factory.mktemp("shared")
    (folder / "site.txt").write_text("built")

def test_uses_it(shared):
    pass
"""
# Ends the process on the spot, as a kill does: pytest gets no chance to tidy up.
IS_KILLED = """
def test_is_killed(tmp_path):
    import os
    (tmp_path / "site.txt").write_text("built")
    os._exit(9)
"""


def _run(folder, source):
    """Run pytest on `source` with the project's settings, and return its exit code."""
    probe = folder / "test_probe.py"
    probe.write_text(source)
    temp_root = folder / "temp"
    temp_root.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    env["PYTEST_DEBUG_TEMPROOT"] = str(temp_root)
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    command += ["-c", str(PYPROJECT), f"--rootdir={folder}", str(probe)]
    return subprocess.run(command, env=env, cwd=folder, capture_output=True, timeout=60).returncode


def _files_left(folder):
    """Each file a test wrote that is still there, as `<run>/<test's folder>/<file>`."""
    found = (folder / "temp").glob("pytest-of-*/pytest-[0-9]*/*/site.txt")
    return sorted("/".join(p.parts[-3:]) for p in found if not p.parent.is_symlink())


def _runs_left(folder):
    return sorted(p.name for p in (folder / "temp").glob("pytest-of-*/pytest-[0-9]*"))


def test_only_a_failed_tests_folder_is_kept(tmp_path):
    assert _run(tmp_path, PASSES + FAILS) == 1
    assert _files_left(tmp_path) == ["pytest-0/test_fails0/site.txt"]


def test_a_run_that_passes_leaves_no_folder(tmp_path):
    assert _run(tmp_path, PASSES) == 0
    assert list((tmp_path / "temp").glob("pytest-of-*")), "the run used another temp folder"
    assert _runs_left(tmp_path) == []


def test_a_folder_that_tests_share_goes_when_the_run_passes(tmp_path):
    assert _run(tmp_path, SHARES_A_FOLDER) == 0
    assert _runs_left(tmp_path) == []


def test_a_folder_that_tests_share_stays_when_a_test_failed(tmp_path):
    assert _run(tmp_path, SHARES_A_FOLDER + FAILS) == 1
    assert _files_left(tmp_path) == ["pytest-0/shared0/site.txt", "pytest-0/test_fails0/site.txt"]


def test_a_killed_run_has_already_removed_the_folders_of_tests_that_passed(tmp_path):
    assert _run(tmp_path, PASSES + IS_KILLED) == 9
    assert _files_left(tmp_path) == ["pytest-0/test_is_killed0/site.txt"]


def test_a_failed_tests_folder_goes_after_three_more_failed_runs(tmp_path):
    """One run after another. Runs at the same time can clear a folder sooner."""
    for _ in range(3):
        assert _run(tmp_path, FAILS) == 1
    kept = [f"pytest-{n}/test_fails0/site.txt" for n in range(3)]
    assert _files_left(tmp_path) == kept

    assert _run(tmp_path, FAILS) == 1
    kept = [f"pytest-{n}/test_fails0/site.txt" for n in range(1, 4)]
    assert _files_left(tmp_path) == kept
