"""Dependabot may open pull requests for GitHub Actions bumps, and for nothing else.

Checked as text, like the CI workflow: the rules are about what the file must and must not
contain, and reading it this way needs no YAML library.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
# Comments explain the rules, so they mention the very words the rules forbid.
CODE = "\n".join(
    line.split(" #")[0] for line in CONFIG.splitlines() if not line.lstrip().startswith("#")
)


def _keys(indent: int) -> list[str]:
    """Every key written at exactly this indent, in file order."""
    return re.findall(rf"^ {{{indent}}}(?:- )?([\w-]+):", CODE, re.MULTILINE)


def test_watches_github_actions_and_nothing_else():
    assert re.search(r"^version: 2$", CODE, re.MULTILINE)
    assert _keys(0) == ["version", "updates"]
    # One entry. Python packages and Terraform providers are left to alerts and hand bumps.
    assert re.findall(r"package-ecosystem:\s*(\S+)", CODE) == ['"github-actions"']
    assert re.findall(r"^\s+directory:\s*(\S+)$", CODE, re.MULTILINE) == ['"/"']


def test_checks_monthly_and_waits_a_week_after_a_release():
    assert re.findall(r"^\s+interval:\s*(\S+)$", CODE, re.MULTILINE) == ['"monthly"']
    # The wait gives a bad or hijacked release time to be noticed and pulled.
    assert re.findall(r"^\s+default-days:\s*(\S+)$", CODE, re.MULTILINE) == ["7"]


def test_every_line_is_a_plain_key_so_none_can_hide_from_the_checks():
    # YAML also allows quoted keys, inline {maps} and [lists]. The checks below read bare
    # `key: value` lines only, so anything else is refused here before it can slip past them.
    for line in CODE.splitlines():
        if line.strip():
            assert re.fullmatch(r" *(?:- )?[a-z-]+:(?: \S+)?", line), line


def test_gives_dependabot_nothing_extra():
    # Exactly these settings on the entry: no registries, no other branch, nobody auto-assigned,
    # no ignore list and no pull request limit that could quietly switch the updates off.
    assert _keys(2) == ["package-ecosystem"]
    assert _keys(4) == ["directory", "schedule", "cooldown"]
    assert _keys(6) == ["interval", "default-days"]
    assert _keys(8) == []
    lowered = CODE.lower()
    for forbidden in ("registries", "secrets", "target-branch", "reviewers", "assignees"):
        assert forbidden not in lowered, forbidden


def test_runbook_says_what_dependabot_does_and_what_it_leaves_alone():
    runbook = (ROOT / "docs" / "runbooks" / "aws-setup.md").read_text(encoding="utf-8")
    github_part = runbook.partition("## Part 3: GitHub")[2].partition("\n## ")[0]
    assert "Dependabot alerts" in github_part
    # One step holds the whole description, so its parts can't drift into unrelated sentences.
    steps = [line for line in github_part.splitlines() if "`.github/dependabot.yml`" in line]
    assert len(steps) == 1
    step = steps[0]
    assert "once a month" in step
    assert "a week old" in step
    assert "merged by hand" in step
    assert "Python packages and Terraform providers get no pull requests" in step
    # That last claim holds only while GitHub's separate security update pull requests are off.
    assert "security updates stay off" in step
