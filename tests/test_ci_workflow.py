"""The CI workflow must keep the properties that make it safe to run on a public repo.

It is checked as text, not parsed: the rules below are about what the file must and
must not contain, and reading it this way needs no YAML library.

It is the only workflow. The sync ran as a second one, which the clean-up removed
(ADR 0016), so GitHub Actions runs CI and nothing else: it holds no secret and has no
way into AWS. The last tests here check that no workflow brings either back.
"""

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
WORKFLOW = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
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
    job = _jobs()["checks"]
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
    # first key ("- if:") or be quoted. The one `if` in the file is the last job's own, which
    # makes it run every time: test_the_last_job_... below.
    conditions = re.findall(r"^\s*(?:-\s+)?['\"]?if['\"]?\s*:.*$", CODE, re.MULTILINE)
    assert conditions == ["    if: always()"]
    assert "    if: always()\n" in _jobs()["test"]
    assert "continue-on-error" not in CODE


def test_uses_no_secrets_and_never_signs_in_to_aws():
    lowered = CODE.lower()
    # Any mention of the secrets context counts: secrets.X, secrets['X'], secrets: inherit.
    assert not re.search(r"\bsecrets\b", lowered)
    for forbidden in ("id-token", "aws-actions/", "aws_", "aws "):
        assert forbidden not in lowered, forbidden


def test_has_only_the_python_terraform_and_dashboard_jobs():
    # Three for Python: the checks, the unit tests in parts, and the one that sums them up.
    # The dashboard's build is a job of its own.
    assert list(_jobs()) == ["checks", "unit-tests", "test", "terraform", "dashboard"]


def test_runs_setup_lint_and_tests_and_fails_on_a_stale_lockfile():
    # Each step after the actions is its name and its command, whole: a key more, such as an
    # `env` that has pytest list the tests or make print its commands, would run nothing.
    named = {
        "checks": [
            "name: Install\n        run: make setup",
            "name: Lint\n        run: make lint",
            "name: Fake data\n        run: make fake",
            "name: Load and build\n        run: make all",
        ],
        "unit-tests": [
            "name: Install\n        run: make setup",
            "name: Unit tests\n        run: make test",
        ],
    }
    # The checkout, actionlint and uv in the first, and the checkout and uv in the second.
    for (name, commands), actions in zip(named.items(), (3, 2), strict=True):
        steps = [step.strip() for step in _steps(_jobs()[name])]
        assert steps[actions:] == commands, name
        assert steps[0].split()[2:] == ["with:", "persist-credentials:", "false"], name
        assert steps[actions - 1].split()[2:] == ["with:", "enable-cache:", "true"], name
        assert not any("run:" in step for step in steps[:actions]), name
    # It waits for nothing: a part that failed would have it skipped.
    assert _settings(_jobs()["checks"]) == {
        "runs-on": "ubuntu-latest",
        "timeout-minutes": "10",
        "env": {"UV_LOCKED": '"1"'},
    }
    # CI has no .env, so the build must not be pointed anywhere: no variable that picks a
    # raw zone, a warehouse, a bucket or the fake zone is set in the workflow.
    for name in ("RAW_ROOT", "WAREHOUSE", "RAW_BUCKET", "FAKE"):
        assert name not in CODE, name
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


def _steps(job: str) -> list[str]:
    return [step for step in re.split(r"^      - ", job, flags=re.MULTILINE)[1:] if step.strip()]


def _pinned_actions(job: str) -> dict[str, str]:
    """Each action a job uses, and the commit it is pinned to."""
    return dict(re.findall(r"uses:\s*([\w.-]+/[\w./-]+)@(\S+)", job))


def _settings(job: str) -> dict:
    """A job's own keys, apart from its steps.

    A plain value is kept as its text. A key with a mapping below it, such as `env`,
    becomes a dict of that mapping's keys.
    """
    settings: dict = {}
    key = ""
    for line in job.splitlines():
        own = re.fullmatch(r"    ([\w-]+):(?: (.+))?", line)
        if own:
            key = own.group(1)
            settings[key] = own.group(2) if own.group(2) is not None else {}
            continue
        below = re.fullmatch(r"      ([\w-]+): (.+)", line)
        if below and isinstance(settings.get(key), dict):
            settings[key][below.group(1)] = below.group(2)
    settings.pop("steps")
    return settings


@pytest.mark.parametrize(
    ("job", "settings"),
    [
        (
            '    runs-on: ubuntu-latest\n    env:\n      UV_LOCKED: "1"\n    steps:\n'
            "      - run: make setup\n        env:\n          TOKEN: x\n",
            {"runs-on": "ubuntu-latest", "env": {"UV_LOCKED": '"1"'}},
        ),
        (
            '    runs-on: macos-latest\n    env:\n      UV_LOCKED: "1"\n      TOKEN: x\n'
            "    permissions:\n      contents: write\n    steps:\n      - run: make setup\n",
            {
                "runs-on": "macos-latest",
                "env": {"UV_LOCKED": '"1"', "TOKEN": "x"},
                "permissions": {"contents": "write"},
            },
        ),
    ],
)
def test_a_jobs_settings_are_read_whole_so_one_more_is_seen(job, settings):
    assert _settings(job) == settings


def test_dashboard_job_builds_the_site_from_fake_data_and_nothing_else():
    job = _jobs()["dashboard"]
    # The job's own settings, all of them: the runner CI's other jobs use, a time limit,
    # and one environment variable, the same guard on uv.lock as the Python jobs'. No
    # permissions of its own, no secret, no other variable.
    assert _settings(job) == {
        "runs-on": "ubuntu-latest",
        "timeout-minutes": "15",
        "env": {"UV_LOCKED": '"1"'},
    }
    # Every command is a make target. The first three are the checks job's too, so the
    # warehouse is the fake one: CI has no .env. The last installs the Node packages from
    # the lock file and builds the site (tests/test_dashboard_make.py holds its recipe).
    runs = re.findall(r"run:\s*(.+)", job)
    assert runs == ["make setup", "make fake", "make all", "make dashboard-build"]
    # Nothing here runs npm or Evidence by name, where the Makefile's settings (usage
    # statistics off, no downloads) would not apply, and nothing serves the site.
    lowered = job.lower()
    for by_hand in ("npm ", "npx", "evidence", "http.server", "preview", "phone", "refresh"):
        assert by_hand not in lowered, by_hand
    # Nothing is kept from the build or sent anywhere: no artifact, no pages, no deploy.
    for kept in ("upload", "artifact", "deploy", "pages", "publish"):
        assert kept not in lowered, kept
    assert re.search(r"^\s+persist-credentials: false$", job, re.MULTILINE)
    # The same guard on uv.lock as the Python jobs'.
    assert re.search(r'^    env:\n      UV_LOCKED: "1"$', job, re.MULTILINE)

    # Three actions, each pinned to a commit. The two the Python jobs also use are at the
    # same commits there.
    pinned = _pinned_actions(job)
    assert sorted(pinned) == ["actions/checkout", "actions/setup-node", "astral-sh/setup-uv"]
    for commit in pinned.values():
        assert re.fullmatch(r"[0-9a-f]{40}", commit), commit
    for python_job in ("checks", "unit-tests"):
        in_python_job = _pinned_actions(_jobs()[python_job])
        for shared in ("actions/checkout", "astral-sh/setup-uv"):
            assert pinned[shared] == in_python_job[shared], shared
    steps = _steps(job)
    assert steps[0].startswith("uses: actions/checkout@")
    assert [step.split()[1] for step in steps[4:]] == ["Fake", "Load", "Build"]

    # Node: an exact version, in the series dashboard/package.json asks for, and npm's
    # downloads cached on the lock file.
    (node,) = [step for step in steps if step.startswith("uses: actions/setup-node@")]
    version = re.search(r"^          node-version: (\d+)\.\d+\.\d+$", node, re.MULTILINE)
    assert version, "node-version must be an exact x.y.z"
    package = json.loads((ROOT / "dashboard" / "package.json").read_text(encoding="utf-8"))
    assert package["engines"] == {"node": f"^{version.group(1)}"}
    assert re.search(r"^          cache: npm$", node, re.MULTILINE)
    assert re.search(
        r"^          cache-dependency-path: dashboard/package-lock\.json$", node, re.MULTILINE
    )
    assert node.split()[2:] == [
        "with:",
        *("node-version:", version.group(0).split()[1]),
        *("cache:", "npm"),
        *("cache-dependency-path:", "dashboard/package-lock.json"),
    ]


def test_the_python_jobs_install_no_node_package():
    # The unit tests read the dashboard's files and need no Node: tests/test_dashboard.py.
    for name in ("checks", "unit-tests", "test"):
        job = _jobs()[name].lower()
        for node in ("setup-node", "npm", "node", "dashboard-build"):
            assert node not in job, (name, node)


def _parts() -> dict[str, str]:
    """Each part of the unit tests, and what it hands `make test` as TESTS."""
    listed = _jobs()["unit-tests"].partition("        include:\n")[2].partition("    steps:\n")[0]
    return dict(re.findall(r"          - part: (.+)\n            tests: (.+)\n", listed))


def test_the_unit_tests_run_as_three_parts_and_one_failing_does_not_stop_the_others():
    job = _jobs()["unit-tests"]
    assert list(_parts()) == ["dashboard", "marts", "everything else"]
    # Nothing else is in the list, such as a part the pattern above can't read.
    assert job.count("- part:") == job.count("tests: ") == 3
    assert _settings(job) == {
        "runs-on": "ubuntu-latest",
        "strategy": {"fail-fast": "false"},
        "timeout-minutes": "20",
        "env": {"UV_LOCKED": '"1"', "TESTS": "${{ matrix.tests }}"},
    }


def test_every_test_file_is_in_exactly_one_part():
    # Asked of pytest itself, with the shell opening the patterns out as it does in the
    # recipe: a file in no part would never run on a pull request, and nothing would say so.
    # Not asked through `make test`: a TESTS given to an outer `make test` reaches one started
    # in here and beats this one's, so this test would run itself, without end.
    # tests/test_makefile.py holds the recipe.
    ran = []
    for part, tests in _parts().items():
        result = subprocess.run(
            ["sh", "-c", f'"$0" -m pytest -q --collect-only -p no:cacheprovider {tests}']
            + [sys.executable],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, (part, result.stdout[-2000:], result.stderr[-2000:])
        files = set(re.findall(r"^(tests/[\w/]+\.py)::", result.stdout, re.MULTILINE))
        assert files, part
        ran += files
    every = [str(path.relative_to(ROOT)) for path in (ROOT / "tests").rglob("test_*.py")]
    assert sorted(ran) == sorted(every)


def test_the_last_part_leaves_out_what_the_others_take_and_nothing_else():
    *named, rest = _parts().values()
    assert rest.split() == [f"--ignore-glob={pattern}" for pattern in named]


def test_the_last_job_keeps_the_name_mains_rules_require_and_runs_every_time():
    # `main`'s rules on GitHub ask for a check called `test`. A job whose `needs` failed is
    # skipped, and GitHub lets a skipped check through, so this one always runs and reads
    # the results itself.
    job = _jobs()["test"]
    assert _settings(job) == {
        "needs": "[checks, unit-tests]",
        "if": "always()",
        "runs-on": "ubuntu-latest",
        "timeout-minutes": "5",
    }
    # The one step, whole. A key more, such as a `shell` of its own, or a second line under
    # `run`, could have it pass whatever the results are.
    (step,) = _steps(job)
    assert step.strip().split("\n") == [
        "name: Every job above passed",
        "        env:",
        "          RESULTS: ${{ join(needs.*.result, ' ') }}",
        '        run: echo "checks and unit-tests - $RESULTS" '
        '&& test "$RESULTS" = "success success"',
    ]


@pytest.mark.parametrize(
    ("results", "passes"),
    [
        ("success success", True),
        ("failure success", False),
        ("success failure", False),
        ("success cancelled", False),
        ("cancelled success", False),
        ("skipped success", False),
        ("success skipped", False),
        ("success", False),
        ("", False),
    ],
)
def test_the_last_job_passes_only_when_every_job_it_waits_for_succeeded(results, passes):
    # The step's own command, run the way GitHub runs one.
    (command,) = re.findall(r"^        run: (.+)$", _jobs()["test"], re.MULTILINE)
    result = subprocess.run(
        ["bash", "-e", "-c", command],
        env={"PATH": "/usr/bin:/bin", "RESULTS": results},
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is passes, (results, result.stderr)


def test_every_action_carries_the_version_its_commit_is_as_a_comment():
    # A commit says nothing to a reader, so each pinned action names its release beside it.
    uses = [line for line in WORKFLOW.splitlines() if re.search(r"uses:\s*[\w.-]+/", line)]
    # Four checkouts, uv three times, Terraform and Node.
    assert len(uses) == 9
    for line in uses:
        assert re.search(r"@[0-9a-f]{40} # v\d+\.\d+\.\d+$", line), line


@pytest.mark.parametrize(
    "named",
    [
        "actions/setup-node@v7",
        "actions/setup-node@v7.2.0",
        "actions/setup-node@main",
        "actions/setup-node@8fccf15",
    ],
)
def test_an_action_named_by_tag_or_branch_is_not_a_pinned_one(named):
    # What test_every_action_is_pinned_to_a_full_commit_sha asks of each action.
    assert not re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", named)


def _every_workflow():
    """(name, the lines that are not comments) of every file under .github/workflows/.

    The lines are kept whole. A "#" inside a quoted value is not a comment to YAML, so
    nothing can hide behind one.
    """
    files = sorted(path for path in WORKFLOWS.rglob("*") if path.is_file())
    return [
        (
            path.name,
            "\n".join(
                line
                for line in path.read_text(encoding="utf-8").splitlines()
                if not line.lstrip().startswith("#")
            ),
        )
        for path in files
    ]


def test_ci_is_the_only_workflow_and_no_workflow_runs_on_a_schedule():
    # The sync's workflow is gone, and no new file stands beside this one: a workflow that
    # ran the sync on a schedule would be the second collector the cutover removed
    # (ADR 0016). Phase 4's Dagster runs will need a schedule of their own, and this test
    # changes if that is ever a workflow.
    assert not (WORKFLOWS / "sync.yml").exists()
    assert [path.name for path in WORKFLOWS.iterdir()] == ["ci.yml"]
    # Nothing else under .github/ either, such as a reusable action a workflow could call.
    assert [path.name for path in (ROOT / ".github").iterdir()] == ["workflows"]
    workflows = _every_workflow()
    assert [name for name, _ in workflows] == ["ci.yml"]
    for name, code in workflows:
        # Nothing starts a workflow but a pull request or a push: no timer, no button,
        # no other workflow, no call from outside GitHub and no call from another repo.
        for trigger in (
            "schedule",
            "cron",
            "workflow_dispatch",
            "workflow_run",
            "repository_dispatch",
            "workflow_call",
        ):
            assert trigger not in code, f"{name}: {trigger}"


def test_no_workflow_reads_a_secret_or_asks_for_a_token_aws_would_trust():
    # The sync's workflow read six repo secrets and asked GitHub for a signed token
    # (`id-token: write`), which AWS swapped for a role. The clean-up removed the
    # workflow, the role and the secrets. Looked for in every workflow file, so a new
    # one can't bring them back.
    for name, code in _every_workflow():
        lowered = code.lower()
        # Any mention of the secrets context counts: secrets.X, secrets['X'], secrets: inherit.
        assert not re.search(r"\bsecrets\b", lowered), name
        for forbidden in (
            "id-token",
            "aws-actions/",
            "role-to-assume",
            "aws_access_key_id",
            "aws_secret_access_key",
            "github.token",
            "github_token",
        ):
            assert forbidden not in lowered, f"{name}: {forbidden}"
        assert "write" not in lowered, name


def test_the_clean_up_changed_only_the_header_comment():
    # The clean-up rewrote the comment above `on:`, which described the sync's workflow,
    # and nothing below it: the triggers, the permissions, the jobs, their steps and the
    # commits the actions are pinned to are byte for byte what they were. The fingerprint
    # is of the file from `on:` to its end. It moved on purpose when CI gained the two
    # fake-data steps, and again when the test job's time limit went from 10 minutes to 20
    # (three lines: the limit and the comment above it). A later change to CI's steps
    # changes it again.
    # It moved once more when the dashboard's job was added (phase 4). That job is added
    # after the others, so the old fingerprint still holds everything above it: the
    # triggers, the permissions and the test and terraform jobs are byte for byte what
    # they were. The new fingerprint is of the whole file from `on:` again.
    # Both moved when the test job's limit went from 20 minutes to 30 (four lines: the
    # limit and the comment above it), once the Charts page's run took 16 min 32 s.
    # Both moved again when the test job was split into three, so that the unit tests run in
    # parts at once. The terraform and dashboard jobs are what they were.
    header, found, body = WORKFLOW.partition("\non:\n")
    assert found
    before, added, dashboard_job = ("on:\n" + body).partition("\n\n  # The dashboard: ")
    assert added and dashboard_job.count("\n  dashboard:\n") == 1
    unchanged = hashlib.sha256((before + "\n").encode("utf-8")).hexdigest()
    assert unchanged == "e5915ff45dd913d11800a2b3fc07142434f5f6c6c8c6f485d71ede415dd93afe", (
        "The triggers, the permissions, a Python job or the terraform job changed. "
        f"The fingerprint of what stands above the dashboard's job is now {unchanged}."
    )
    now = hashlib.sha256(("on:\n" + body).encode("utf-8")).hexdigest()
    assert now == "a07fb3b6b8351bebd17dc88bc3bfdc5ebfa5a4030b6a351f56291f72d8a49e87", (
        "The clean-up set this pin to show it changed only CI's header comment: the next "
        "change to CI's steps should update it or delete it on purpose. "
        f"The fingerprint is now {now}. Compute it on Python 3.12, which CI runs."
    )
    # Above it: the name, then comments only.
    lines = [line for line in header.splitlines() if line.strip()]
    assert lines[0] == "name: ci"
    assert all(line.startswith("#") for line in lines[1:])
    # The comment says what GitHub Actions does now, and no longer describes a job that
    # is gone.
    comment = " ".join(line.removeprefix("#").strip() for line in lines[1:])
    assert "It is the only workflow in this repo: GitHub Actions runs CI and nothing else." in (
        comment
    )
    assert "CI uses no secrets and never touches AWS" in comment
    for stale in ("sync workflow", "started by hand", "lets only main sign in", "that job"):
        assert stale not in comment, stale


def test_each_job_has_a_time_limit_and_the_unit_tests_leaves_room_for_the_longest_part():
    # A job with no limit runs for up to six hours when a step hangs. The unit tests were in
    # one job until its run took 27 min 35 s of its 30 minutes (2026-12-31). By that run's
    # log the longest part is about 10 minutes, so 20 is twice it. The last job only reads
    # two words. The terraform job takes under a minute. The dashboard job takes a few
    # minutes, most of it the two installs.
    limits = {
        name: re.findall(r"^    timeout-minutes: (\d+)$", block, re.MULTILINE)
        for name, block in _jobs().items()
    }
    assert limits == {
        "checks": ["10"],
        "unit-tests": ["20"],
        "test": ["5"],
        "terraform": ["10"],
        "dashboard": ["15"],
    }
