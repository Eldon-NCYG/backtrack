"""The sync workflow holds secrets and signs in to AWS, on a public repo with public logs.

Like the CI workflow, it is checked as text: the rules are about what the file must and
must not contain. Since the cutover it starts only by hand: EventBridge Scheduler and a
Lambda function run the sync every 30 minutes (ADR 0016), and this workflow is the fallback
until the clean-up. Its last step sends a heartbeat (ADR 0015).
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

# The heartbeat's limits, in seconds: each try, and the whole window curl may retry in.
HEARTBEAT_TRY_SECONDS = 10
HEARTBEAT_RETRY_SECONDS = 60
HEARTBEAT = (
    f"curl --fail --silent --max-time {HEARTBEAT_TRY_SECONDS} --retry 3 "
    f'--retry-max-time {HEARTBEAT_RETRY_SECONDS} --output /dev/null "$HEARTBEAT_URL"'
)


def _steps() -> list[str]:
    """Each step of the one job, as its block of text, in file order."""
    body = CODE.partition("\n    steps:\n")[2]
    return [step for step in re.split(r"^      - ", body, flags=re.MULTILINE) if step.strip()]


def test_it_runs_only_when_started_by_hand():
    triggers = CODE.partition("\non:")[2].partition("permissions:")[0]
    assert re.findall(r"^  (\w+):", triggers, re.MULTILINE) == ["workflow_dispatch"]
    # Never on a pull request: the job holds secrets and can sign in to AWS. And never on
    # a schedule: the cutover took GitHub's cron out, and EventBridge Scheduler is the one
    # scheduler now (ADR 0016). A cron line put back here would start a second collector.
    for trigger in (
        "pull_request",
        "push:",
        "workflow_run",
        "issue_comment",
        "schedule",
        "cron",
    ):
        assert trigger not in CODE, trigger


def test_no_workflow_in_the_repo_runs_on_a_schedule():
    # Not this workflow, and not a new file beside it: a second schedule that runs the sync
    # would be the second collector the cutover removed (ADR 0016). Phase 4's Dagster runs
    # will need a schedule of their own, and this test changes if that is ever a workflow.
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
    assert [path.name for path in workflows] == ["ci.yml", "sync.yml"]
    for path in workflows:
        code = "\n".join(
            line.split(" #")[0]
            for line in path.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        )
        for trigger in ("schedule", "cron"):
            assert trigger not in code, f"{path.name}: {trigger}"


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
    # "a job on this repo's main branch" (infra/modules/sync/workflow_role.tf).
    assert not re.search(r"^\s*environment:", CODE, re.MULTILINE)
    role = (ROOT / "infra" / "modules" / "sync" / "workflow_role.tf").read_text(encoding="utf-8")
    assert ":ref:refs/heads/main" in role


def test_it_installs_then_signs_in_then_syncs_to_s3_then_sends_the_heartbeat():
    steps = _steps()
    assert re.findall(r"run:\s*(.+)", CODE) == ["make setup", "make sync", HEARTBEAT]
    order = [
        next(number for number, step in enumerate(steps) if marker in step)
        for marker in ("run: make setup", "aws-actions/", "run: make sync", "run: curl ")
    ]
    # Packages are installed before any credential exists. The sync and then the
    # heartbeat are the last two steps, so nothing runs between or after them.
    assert order == sorted(order)
    assert order[-2:] == [len(steps) - 2, len(steps) - 1]
    sync = steps[-2]
    assert re.search(r"^\s+SYNC_TARGET: s3$", sync, re.MULTILINE)
    assert re.search(r"^\s+RAW_BUCKET: \$\{\{ secrets\.RAW_BUCKET \}\}$", sync, re.MULTILINE)
    assert re.search(r'^\s+UV_LOCKED: "1"$', CODE, re.MULTILINE)


def test_the_spotify_secrets_reach_only_the_step_that_runs_the_sync():
    *earlier, sync, heartbeat = _steps()
    for name in ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REFRESH_TOKEN"):
        assert re.search(rf"^\s+{name}: \$\{{\{{ secrets\.{name} \}}\}}$", sync, re.MULTILINE), name
        assert all(name not in step for step in [*earlier, heartbeat]), name
    assert "RAW_BUCKET" not in "".join([*earlier, heartbeat])
    # Not at the job's level either, where every step, third-party ones included, sees them.
    job_env = CODE.partition("\n    env:\n")[2].partition("\n    steps:\n")[0]
    assert "secrets" not in job_env


def test_the_heartbeat_is_one_quiet_bounded_curl_that_holds_only_its_own_url():
    *others, heartbeat = _steps()
    (command,) = re.findall(r"run:\s*(.+)", heartbeat)
    # --fail turns an HTTP error into a failed step. --silent and --output /dev/null
    # mean curl prints nothing, the response included: these logs are public.
    assert command == HEARTBEAT
    for loud in ("--show-error", "--verbose", "--trace", "--include"):
        assert loud not in heartbeat, loud
    # The URL comes from the step's environment. Written into the command as an
    # expression, it would be pasted into the script GitHub runs.
    assert "${{" not in command
    assert re.search(
        r"^\s+HEARTBEAT_URL: \$\{\{ secrets\.HEARTBEAT_URL \}\}$", heartbeat, re.MULTILINE
    )
    # This step holds its own secret and no other, and no other step holds this one.
    assert re.findall(r"secrets\.(\w+)", heartbeat) == ["HEARTBEAT_URL"]
    assert all("HEARTBEAT_URL" not in step for step in others)
    # No address in the file: which service is pinged is in the secret (ADR 0015).
    assert "http" not in CODE


def test_it_uses_exactly_six_secrets_and_names_nothing_about_the_account():
    assert SECRETS == [
        "HEARTBEAT_URL",
        "RAW_BUCKET",
        "SPOTIFY_CLIENT_ID",
        "SPOTIFY_CLIENT_SECRET",
        "SPOTIFY_REFRESH_TOKEN",
        "SYNC_ROLE_ARN",
    ]
    assert CODE.count("secrets.") == 6  # each used once
    # And in no other spelling. This looks at every line that isn't a comment, whole: a
    # "#" inside a quoted value is not a comment to YAML, so nothing can hide behind one.
    lines = [line for line in WORKFLOW.splitlines() if not line.lstrip().startswith("#")]
    spelled = re.findall(r"\$\{\{ secrets\.(\w+) \}\}", "\n".join(lines))
    assert sorted(spelled) == SECRETS
    assert len(re.findall(r"secrets", "\n".join(lines), re.IGNORECASE)) == 6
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


def _sync_worst_case_seconds() -> int:
    """How long one sync can take when every request and upload uses every retry."""
    from ingestion import sync_recently_played as sync

    one_request = (sync.MAX_RETRIES + 1) * sync.TIMEOUT_SECONDS + sum(sync.WAITS)
    one_upload = sync.S3_ATTEMPTS * (sync.S3_CONNECT_SECONDS + sync.S3_READ_SECONDS)
    plays = 2 * one_request + one_upload  # the token, the plays, their upload
    playlists = sync.PLAYLIST_SECONDS + one_request + one_upload  # the budget, then one overrun
    return plays + playlists


def test_one_sync_at_a_time_and_fifteen_minutes_at_most():
    block = CODE.partition("concurrency:")[2].partition("jobs:")[0]
    assert block.split() == ["group:", "sync", "cancel-in-progress:", "false"]
    assert list(re.findall(r"^  ([\w-]+):\s*$", CODE.partition("\njobs:\n")[2], re.M)) == ["sync"]
    assert re.search(r"^    timeout-minutes: 15$", CODE, re.MULTILINE)
    # The job's limit is the only one: a step with its own could be cut off mid-retry.
    assert CODE.count("timeout-minutes") == 1
    # The sync's own worst case fits: it must not be cut off while it could still succeed.
    # The heartbeat's worst case, read from the command itself: the whole retry window,
    # then one last try.
    one_try = int(re.search(r"--max-time (\d+) ", CODE).group(1))
    retry_window = int(re.search(r"--retry-max-time (\d+) ", CODE).group(1))
    assert (one_try, retry_window) == (HEARTBEAT_TRY_SECONDS, HEARTBEAT_RETRY_SECONDS)
    heartbeat = retry_window + one_try
    # Two minutes kept for setup and sign-in.
    assert _sync_worst_case_seconds() + heartbeat < 15 * 60 - 120


def test_the_syncs_worst_case_also_fits_inside_the_lambda_functions_timeout():
    # ADR 0016 moves the scheduled sync to a Lambda function, and Lambda cuts a run off
    # at the function's timeout. The limit is read from the Terraform that sets it.
    from ingestion import lambda_handler as handler

    terraform = (ROOT / "infra" / "modules" / "sync" / "sync_function.tf").read_text(
        encoding="utf-8"
    )
    assert terraform.count('resource "aws_lambda_function" "sync" {') == 1
    function = terraform.partition('resource "aws_lambda_function" "sync" {')[2]
    function = re.split(r"^(?:resource|data) ", function, maxsplit=1, flags=re.MULTILINE)[0]
    (timeout,) = re.findall(r"^\s*timeout\s*=\s*(\d+)$", function, re.MULTILINE)

    # Around the sync, the handler reads its parameters first and sends the heartbeat last.
    settings = handler.SSM_ATTEMPTS * (handler.SSM_CONNECT_SECONDS + handler.SSM_READ_SECONDS)
    heartbeat = (
        handler.PING_ATTEMPTS * handler.PING_TIMEOUT_SECONDS
        + (handler.PING_ATTEMPTS - 1) * handler.PING_WAIT_SECONDS
    )
    # A minute kept for a cold start and for the short waits boto3 adds between its tries.
    assert settings + _sync_worst_case_seconds() + heartbeat < int(timeout) - 60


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
