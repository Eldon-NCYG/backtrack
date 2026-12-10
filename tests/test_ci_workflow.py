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


def _jobs():
    """Each job's name and its block of text, in file order."""
    body = CODE.partition("\njobs:\n")[2]
    parts = re.split(r"^  ([\w-]+):\s*$", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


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
    actions = [use for use in uses if not use.startswith("docker://")]
    assert len(actions) >= 2
    for action in actions:
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", action), action


def test_the_workflows_are_linted_by_actionlint_pinned_to_a_digest():
    # Our tests read the workflows as text, so a file GitHub can't run could pass them.
    # actionlint checks they are valid: structure, expressions and cron lines.
    job = _jobs()["test"]
    steps = [step for step in re.split(r"^      - ", job, flags=re.MULTILINE)[1:] if step.strip()]
    # Straight after the checkout: a broken workflow fails before anything is installed.
    assert steps[0].startswith("uses: actions/checkout@")
    lint = steps[1]
    install = next(i for i, step in enumerate(steps) if "run: make setup" in step)
    assert install > 1
    # The author's own image, by digest. A tag such as :latest can be moved to other code.
    images = re.findall(r"uses:\s*(docker://\S+)", CODE)
    assert len(images) == 1
    assert re.fullmatch(r"docker://rhysd/actionlint@sha256:[0-9a-f]{64}", images[0]), images[0]
    # The whole step: nothing else on it, such as an env block or a flag that ignores findings.
    assert lint.split() == [
        *("name:", "Lint", "the", "workflows"),
        *("uses:", images[0]),
        *("with:", "args:", "-color"),
    ]
    assert re.search(r"^          args: -color$", lint, re.MULTILINE)
    # A finding must fail the job, and no step can be switched off. `if` can be a step's
    # first key ("- if:") or be quoted.
    assert not re.search(r"^\s*(-\s+)?['\"]?if['\"]?\s*:", CODE, re.MULTILINE)
    assert "continue-on-error" not in CODE


def test_uses_no_secrets_and_never_signs_in_to_aws():
    lowered = CODE.lower()
    # Any mention of the secrets context counts: secrets.X, secrets['X'], secrets: inherit.
    assert not re.search(r"\bsecrets\b", lowered)
    for forbidden in ("id-token", "aws-actions/", "aws_", "aws "):
        assert forbidden not in lowered, forbidden


def test_has_only_the_python_and_terraform_jobs():
    assert list(_jobs()) == ["test", "terraform"]


def test_runs_setup_lint_and_tests_and_fails_on_a_stale_lockfile():
    runs = re.findall(r"run:\s*(.+)", _jobs()["test"])
    assert runs == ["make setup", "make lint", "make test"]
    assert re.search(r'^\s+UV_LOCKED: "1"$', CODE, re.MULTILINE)
    # UV_LOCKED only guards the lockfile if setup is a plain `uv sync`.
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    setup_recipe = makefile.partition("\nsetup:")[2].splitlines()[1]
    assert setup_recipe == "\tuv sync"


def test_terraform_job_checks_infra_without_signing_in_and_fails_on_a_stale_lockfile():
    job = _jobs()["terraform"]
    runs = re.findall(r"run:\s*(.+)", job)
    assert runs == [
        "terraform -chdir=infra fmt -check -recursive",
        "terraform -chdir=infra init -backend=false -input=false -lockfile=readonly",
        "terraform -chdir=infra validate",
    ]
    # plan and apply read the real account. CI never does.
    assert "plan" not in job
    assert "apply" not in job
    assert re.search(r"^\s+persist-credentials: false$", job, re.MULTILINE)
    assert re.search(r"^\s+terraform_wrapper: false$", job, re.MULTILINE)
    # An exact version, in the series infra/versions.tf allows.
    version = re.search(r"terraform_version: (\d+)\.(\d+)\.\d+\s*$", job, re.MULTILINE)
    assert version, "terraform_version must be an exact x.y.z"
    versions_tf = (ROOT / "infra" / "versions.tf").read_text(encoding="utf-8")
    required = re.search(r'required_version = "~> (\d+)\.(\d+)"', versions_tf)
    assert required
    assert version.group(1) == required.group(1)
    assert int(version.group(2)) >= int(required.group(2))
