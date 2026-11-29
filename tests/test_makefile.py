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
