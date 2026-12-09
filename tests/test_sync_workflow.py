"""The sync workflow holds secrets and signs in to AWS, on a public repo with public logs.

Like the CI workflow, it is checked as text: the rules are about what the file must and
must not contain. For now it runs only when started by hand. The schedule comes later.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github" / "workflows" / "sync.yml").read_text(encoding="utf-8")
# Comments explain the rules, so they mention the very words the rules forbid.
CODE = "\n".join(
    line.split(" #")[0] for line in WORKFLOW.splitlines() if not line.lstrip().startswith("#")
)
SECRETS = sorted(set(re.findall(r"\$\{\{\s*secrets\.(\w+)\s*\}\}", CODE)))


def _steps() -> list[str]:
    """Each step of the one job, as its block of text, in file order."""
    body = CODE.partition("\n    steps:\n")[2]
    return [step for step in re.split(r"^      - ", body, flags=re.MULTILINE) if step.strip()]


def test_it_runs_only_when_started_by_hand():
    triggers = CODE.partition("\non:")[2].partition("permissions:")[0]
    assert re.findall(r"^  (\w+):", triggers, re.MULTILINE) == ["workflow_dispatch"]
    # Never on a pull request: the job holds secrets and can sign in to AWS.
    for trigger in ("pull_request", "push:", "schedule:", "workflow_run", "issue_comment"):
        assert trigger not in CODE, trigger


def test_the_token_can_read_the_repo_and_ask_for_an_oidc_token_and_nothing_else():
    assert CODE.count("permissions:") == 1
    block = CODE.partition("permissions:")[2].partition("concurrency:")[0]
    assert block.split() == ["contents:", "read", "id-token:", "write"]
    assert CODE.count("write") == 1  # id-token only: nothing can write to the repo


def test_every_action_is_pinned_to_a_full_commit_sha():
    uses = re.findall(r"uses:\s*(\S+)", CODE)
    assert [action.partition("@")[0] for action in uses] == [
        "actions/checkout",
        "astral-sh/setup-uv",
        "aws-actions/configure-aws-credentials",
    ]
    for action in uses:
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", action), action
    assert re.search(r"^\s+persist-credentials: false$", CODE, re.MULTILINE)
    # The job holds secrets, so nothing it installs comes from a cache another job wrote.
    assert re.search(r"^\s+enable-cache: false$", CODE, re.MULTILINE)


def test_it_signs_in_as_the_role_from_a_secret_for_fifteen_minutes_with_the_account_masked():
    (sign_in,) = [step for step in _steps() if "aws-actions/" in step]
    assert re.search(r"^\s+role-to-assume: \$\{\{ secrets\.SYNC_ROLE_ARN \}\}$", sign_in, re.M)
    assert re.search(r"^\s+role-duration-seconds: 900$", sign_in, re.MULTILINE)
    assert re.search(r"^\s+mask-aws-account-id: true$", sign_in, re.MULTILINE)
    # The region Terraform builds in, where the bucket is.
    region = re.search(r"^\s+AWS_REGION: (\S+)$", CODE, re.MULTILINE).group(1)
    assert f'region = "{region}"' in (ROOT / "infra" / "providers.tf").read_text()
    assert re.search(r"^\s+aws-region: \$\{\{ env\.AWS_REGION \}\}$", sign_in, re.MULTILINE)
    # No long-lived key, ever.
    for forbidden in ("aws-access-key-id", "aws-secret-access-key", "AWS_ACCESS_KEY_ID"):
        assert forbidden not in CODE, forbidden


def test_the_job_has_no_environment_because_that_changes_who_aws_sees():
    # A job with an environment gets a different OIDC subject, and the role trusts only
    # "a job on this repo's main branch" (infra/workflow_role.tf).
    assert not re.search(r"^\s*environment:", CODE, re.MULTILINE)
    role = (ROOT / "infra" / "workflow_role.tf").read_text(encoding="utf-8")
    assert ":ref:refs/heads/main" in role


def test_it_installs_then_signs_in_then_runs_the_sync_against_s3():
    steps = _steps()
    assert re.findall(r"run:\s*(.+)", CODE) == ["make setup", "make sync"]
    order = [
        next(number for number, step in enumerate(steps) if marker in step)
        for marker in ("run: make setup", "aws-actions/", "run: make sync")
    ]
    # Packages are installed before any credential exists, and the sync runs last.
    assert order == sorted(order)
    assert order[-1] == len(steps) - 1
    sync = steps[-1]
    assert re.search(r"^\s+SYNC_TARGET: s3$", sync, re.MULTILINE)
    assert re.search(r"^\s+RAW_BUCKET: \$\{\{ secrets\.RAW_BUCKET \}\}$", sync, re.MULTILINE)
    assert re.search(r'^\s+UV_LOCKED: "1"$', CODE, re.MULTILINE)


def test_the_spotify_secrets_reach_only_the_step_that_runs_the_sync():
    *earlier, sync = _steps()
    for name in ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REFRESH_TOKEN"):
        assert re.search(rf"^\s+{name}: \$\{{\{{ secrets\.{name} \}}\}}$", sync, re.MULTILINE), name
        assert all(name not in step for step in earlier), name
    # Not at the job's level either, where every step, third-party ones included, sees them.
    job_env = CODE.partition("\n    env:\n")[2].partition("\n    steps:\n")[0]
    assert "secrets" not in job_env


def test_it_uses_exactly_five_secrets_and_names_nothing_about_the_account():
    assert SECRETS == [
        "RAW_BUCKET",
        "SPOTIFY_CLIENT_ID",
        "SPOTIFY_CLIENT_SECRET",
        "SPOTIFY_REFRESH_TOKEN",
        "SYNC_ROLE_ARN",
    ]
    assert CODE.count("secrets.") == 5  # each used once
    # And in no other spelling. This looks at every line that isn't a comment, whole: a
    # "#" inside a quoted value is not a comment to YAML, so nothing can hide behind one.
    lines = [line for line in WORKFLOW.splitlines() if not line.lstrip().startswith("#")]
    spelled = re.findall(r"\$\{\{ secrets\.(\w+) \}\}", "\n".join(lines))
    assert sorted(spelled) == SECRETS
    assert len(re.findall(r"secrets", "\n".join(lines), re.IGNORECASE)) == 5
    # The job's own token is a credential too, and nothing here needs it.
    for forbidden in ("github.token", "GITHUB_TOKEN"):
        assert forbidden not in WORKFLOW, forbidden
    # Comments included: the whole file is public.
    assert "arn:aws" not in WORKFLOW
    assert "backtrack-raw-" not in WORKFLOW
    assert not re.search(r"\d{12}", WORKFLOW)
    # Nothing echoes or dumps what the job holds.
    for forbidden in ("echo", "set -x", "toJSON", "printenv", "ACTIONS_STEP_DEBUG"):
        assert forbidden not in CODE, forbidden


def test_one_sync_at_a_time_and_fifteen_minutes_at_most():
    block = CODE.partition("concurrency:")[2].partition("jobs:")[0]
    assert block.split() == ["group:", "sync", "cancel-in-progress:", "false"]
    assert list(re.findall(r"^  ([\w-]+):\s*$", CODE.partition("\njobs:\n")[2], re.M)) == ["sync"]
    assert re.search(r"^    timeout-minutes: 15$", CODE, re.MULTILINE)
    # The sync's own worst case fits: it must not be cut off while it could still succeed.
    from ingestion import sync_recently_played as sync

    one_request = (sync.MAX_RETRIES + 1) * sync.TIMEOUT_SECONDS + sum(sync.WAITS)
    one_upload = sync.S3_ATTEMPTS * (sync.S3_CONNECT_SECONDS + sync.S3_READ_SECONDS)
    plays = 2 * one_request + one_upload  # the token, the plays, their upload
    playlists = sync.PLAYLIST_SECONDS + one_request + one_upload  # the budget, then one overrun
    assert plays + playlists < 15 * 60 - 120  # two minutes kept for setup and sign-in


def test_the_job_runs_on_githubs_machine_and_no_step_can_be_skipped_or_forgiven():
    assert re.findall(r"^\s+runs-on: (.+)$", CODE, re.MULTILINE) == ["ubuntu-latest"]
    # A step that may fail quietly or be skipped would turn a broken sync green. A
    # container or a service is more code running beside the secrets. Inputs are text a
    # person types into a job that holds them.
    for forbidden in (
        "continue-on-error",
        "if:",
        "container:",
        "services:",
        "inputs:",
        "defaults:",
        "self-hosted",
    ):
        assert forbidden not in CODE, forbidden
