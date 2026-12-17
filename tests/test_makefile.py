"""The Makefile must hand the values in .env to the commands it runs.

The first scaffold had a .env.example but nothing read .env, so values set there were
silently ignored. These tests run the real Makefile in a temporary folder, with a probe
target added that prints one variable.
"""

import subprocess
from pathlib import Path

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

    assert _run_load(tmp_path) == "-m ingestion.load_api FAKE=unset RAW_ROOT=data/raw"


def test_fake_1_on_the_command_line_reaches_the_loader_over_env(tmp_path):
    # `make load FAKE=1` loads the fake raw zone even when .env names the real one.
    (tmp_path / ".env").write_text("RAW_ROOT=data/raw\nWAREHOUSE=data/listening.duckdb\nFAKE=\n")

    assert _run_load(tmp_path, "FAKE=1") == "-m ingestion.load_api FAKE=1 RAW_ROOT=data/raw"


def test_offline_1_on_the_command_line_reaches_the_loader(tmp_path):
    # `make load OFFLINE=1` loads the copy already in RAW_ROOT without asking the bucket.
    (tmp_path / ".env").write_text("RAW_ROOT=data/raw\nWAREHOUSE=data/listening.duckdb\n")

    assert _run_load(tmp_path, "OFFLINE=1") == (
        "-m ingestion.load_api FAKE=unset RAW_ROOT=data/raw OFFLINE=1"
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
    assert makefile[target + 1] == "\t$(PY) -m ingestion.load_api"


def test_the_lambda_zip_takes_the_syncs_five_files_and_never_the_loader(tmp_path):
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
        "ingestion/auth.py",
        "ingestion/lambda_handler.py",
        "ingestion/raw_zone.py",
        "ingestion/sync_recently_played.py",
    ]


def test_load_is_a_phony_target_and_build_and_all_wait_for_dbt():
    makefile = (ROOT / "Makefile").read_text().splitlines()

    (phony,) = [line for line in makefile if line.startswith(".PHONY:")]
    assert "load" in phony.split()
    (target,) = [line for line in makefile if line.startswith("load:")]
    assert "## " in target
    # `make build` and `make all` come with the dbt project, a later step of phase 2.
    for later in ("build", "all"):
        assert not [line for line in makefile if line.startswith(f"{later}:")], later
        assert later not in phony.split(), later
