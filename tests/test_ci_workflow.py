"""The CI workflow must keep the properties that make it safe to run on a public repo.

It is checked as text, not parsed: the rules below are about what the file must and
must not contain, and reading it this way needs no YAML library.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
# Comments explain the rules, so they mention the very words the rules forbid.
CODE = "\n".join(
    line.split(" #")[0] for line in WORKFLOW.splitlines() if not line.lstrip().startswith("#")
)


def test_runs_on_every_pull_request_and_on_pushes_to_main_only():
    triggers = CODE.partition("on:")[2].partition("permissions:")[0]
    # Exactly these two triggers: no schedule, no manual run, nothing that fires on comments.
    assert re.findall(r"^  (\w+):", triggers, re.MULTILINE) == ["pull_request", "push"]
    assert re.search(r"^  pull_request:\s*$", triggers, re.MULTILINE)
    assert re.search(r"^  push:\n    branches: \[main\]$", triggers, re.MULTILINE)
    # pull_request_target runs with the base repo's secrets against a stranger's code.
    assert "pull_request_target" not in CODE


def test_token_is_read_only():
    # One permissions block, at the top, so no job can quietly widen it.
    assert CODE.count("permissions:") == 1
    block = CODE.partition("permissions:")[2].partition("jobs:")[0]
    assert block.split() == ["contents:", "read"]
    assert "write" not in CODE


def test_every_action_is_pinned_to_a_full_commit_sha():
    uses = re.findall(r"uses:\s*(\S+)", CODE)
    assert len(uses) >= 2
    for action in uses:
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", action), action


def test_uses_no_secrets_and_never_signs_in_to_aws():
    lowered = CODE.lower()
    # Any mention of the secrets context counts: secrets.X, secrets['X'], secrets: inherit.
    assert not re.search(r"\bsecrets\b", lowered)
    for forbidden in ("id-token", "aws-actions/", "aws_", "aws "):
        assert forbidden not in lowered, forbidden


def test_runs_setup_lint_and_tests_and_fails_on_a_stale_lockfile():
    runs = re.findall(r"run:\s*(.+)", CODE)
    assert runs == ["make setup", "make lint", "make test"]
    assert re.search(r'^\s+UV_LOCKED: "1"$', CODE, re.MULTILINE)
    # UV_LOCKED only guards the lockfile if setup is a plain `uv sync`.
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    setup_recipe = makefile.partition("\nsetup:")[2].splitlines()[1]
    assert setup_recipe == "\tuv sync"
