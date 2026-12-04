"""infra/ must build the guardrails ADR 0005 asks for, and keep the account out of git.

The Terraform files are checked as text: `terraform validate` in CI checks that they
make sense, and these tests check that they say what the ADR says. Nothing here signs
in to AWS.
"""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infra"


def _read(name):
    return (INFRA / name).read_text(encoding="utf-8")


def _code(text):
    """The text without comments, so a commented-out setting can't pass.

    Terraform has three kinds: `#` and `//` to the end of the line, and `/* ... */`.
    Only comments that start a line are removed, which is where a setting gets disabled.
    """
    text = re.sub(r"^[ \t]*/\*.*?\*/", "", text, flags=re.MULTILINE | re.DOTALL)
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith(("#", "//"))
    )


def _blocks(text, name):
    """The bodies of every `name { ... }` block, for blocks with no nested braces."""
    return re.findall(r"^\s*" + name + r" \{\n(.*?)^\s*\}", text, re.MULTILINE | re.DOTALL)


def _files_git_would_commit():
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "infra"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\0")
    # A tracked file deleted in the working tree is still listed; there is nothing to read.
    return [ROOT / path for path in listed if path and (ROOT / path).exists()]


def test_module_pins_terraform_and_the_aws_provider_and_commits_the_lock_file():
    versions = _read("versions.tf")
    assert re.search(r'required_version = "~> \d+\.\d+"', versions)
    assert re.search(r'source\s+= "hashicorp/aws"', versions)
    assert re.search(r'version\s+= "~> \d+\.\d+"', versions)
    # No backend block: state stays a local file (ADR 0005).
    assert not re.search(r"^\s*backend ", versions, re.MULTILINE)

    lock = _read(".terraform.lock.hcl")
    assert 'provider "registry.terraform.io/hashicorp/aws"' in lock
    # One h1 hash per platform: the Mac, and CI's Linux runner.
    assert lock.count('"h1:') >= 2
    assert INFRA / ".terraform.lock.hcl" in _files_git_would_commit()


def test_provider_uses_one_region_the_admin_profile_and_tags_everything():
    providers = _code(_read("providers.tf"))
    assert re.search(r'^\s*region\s*=\s*"ap-southeast-2"', providers, re.MULTILINE)
    # A fixed profile, so a stray AWS_PROFILE can't aim Terraform at another account.
    assert re.search(r'^\s*profile\s*=\s*"backtrack-admin"', providers, re.MULTILINE)
    tags = providers.partition("default_tags {")[2]
    assert re.search(r'project\s*=\s*"backtrack"', tags)
    assert re.search(r'managed_by\s*=\s*"terraform"', tags)


def test_budget_is_five_dollars_a_month_and_emails_at_50_100_and_forecast_100():
    cost = _code(_read("cost.tf"))
    budget = cost.partition('resource "aws_budgets_budget"')[2].partition("\nresource ")[0]
    assert re.search(r'budget_type\s*=\s*"COST"', budget)
    assert re.search(r'limit_amount\s*=\s*"5"', budget)
    assert re.search(r'limit_unit\s*=\s*"USD"', budget)
    assert re.search(r'time_unit\s*=\s*"MONTHLY"', budget)
    # Every cost counts: no filter narrows what the budget sees.
    assert "cost_filter" not in budget
    assert "cost_types" not in budget

    alerts = []
    for block in _blocks(budget, "notification"):
        kind = re.search(r'notification_type\s*=\s*"(\w+)"', block).group(1)
        threshold = int(re.search(r"threshold\s*=\s*(\d+)", block).group(1))
        assert re.search(r'comparison_operator\s*=\s*"GREATER_THAN"', block)
        assert re.search(r'threshold_type\s*=\s*"PERCENTAGE"', block)
        assert re.search(r"subscriber_email_addresses\s*=\s*\[var\.alert_email\]", block)
        alerts.append((kind, threshold))
    assert sorted(alerts) == [("ACTUAL", 50), ("ACTUAL", 100), ("FORECASTED", 100)]


def test_anomaly_detection_watches_every_service_and_emails_daily_from_one_dollar():
    cost = _code(_read("cost.tf"))
    monitor = cost.partition('resource "aws_ce_anomaly_monitor"')[2].partition("\nresource ")[0]
    assert re.search(r'monitor_type\s*=\s*"DIMENSIONAL"', monitor)
    assert re.search(r'monitor_dimension\s*=\s*"SERVICE"', monitor)

    subscription = cost.partition('resource "aws_ce_anomaly_subscription"')[2]
    assert re.search(r'frequency\s*=\s*"DAILY"', subscription)
    assert re.search(
        r"monitor_arn_list\s*=\s*\[aws_ce_anomaly_monitor\.services\.arn\]", subscription
    )
    assert re.search(r'type\s*=\s*"EMAIL"', subscription)
    assert re.search(r"address\s*=\s*var\.alert_email", subscription)
    assert re.search(r'key\s*=\s*"ANOMALY_TOTAL_IMPACT_ABSOLUTE"', subscription)
    assert re.search(r'match_options\s*=\s*\["GREATER_THAN_OR_EQUAL"\]', subscription)
    assert re.search(r'values\s*=\s*\["1"\]', subscription)


def _resource(text, kind):
    """The text of the one `resource "<kind>"` block, up to the next top-level block."""
    assert text.count(f'resource "{kind}"') == 1, kind
    # And no second one hiding in another file.
    assert _all_terraform().count(f'resource "{kind}"') == 1, kind
    body = text.partition(f'resource "{kind}"')[2]
    return re.split(r"^(?:resource|data|output) ", body, maxsplit=1, flags=re.MULTILINE)[0]


def _all_terraform():
    return "\n".join(_code(path.read_text(encoding="utf-8")) for path in sorted(INFRA.glob("*.tf")))


def test_bucket_lives_in_the_account_regional_namespace_and_its_name_is_looked_up():
    bucket = _resource(_code(_read("bucket.tf")), "aws_s3_bucket")
    # Only this account can ever own a name in its own namespace.
    assert re.search(r'bucket_namespace\s*=\s*"account-regional"', bucket)
    # The name is built when Terraform runs, so the account ID is never written here.
    assert re.search(
        r'bucket\s*=\s*"backtrack-raw-\$\{data\.aws_caller_identity\.current\.account_id\}'
        r'-\$\{data\.aws_region\.current\.region\}-an"',
        bucket,
    )
    code = _code(_read("bucket.tf"))
    assert 'data "aws_caller_identity" "current" {}' in code
    assert 'data "aws_region" "current" {}' in code
    # Nothing here builds blocks in a loop, where these tests couldn't see them.
    assert "dynamic " not in code


def test_bucket_cannot_be_destroyed_or_emptied_by_terraform():
    bucket = _resource(_code(_read("bucket.tf")), "aws_s3_bucket")
    assert re.search(r"prevent_destroy\s*=\s*true", bucket)
    # force_destroy would let Terraform delete every play to remove the bucket.
    assert "force_destroy" not in _all_terraform()


def test_bucket_blocks_all_public_access():
    block = _resource(_code(_read("bucket.tf")), "aws_s3_bucket_public_access_block")
    assert re.search(r"bucket\s*=\s*aws_s3_bucket\.raw\.id", block)
    for setting in (
        "block_public_acls",
        "block_public_policy",
        "ignore_public_acls",
        "restrict_public_buckets",
    ):
        assert re.search(setting + r"\s*=\s*true", block), setting


def test_bucket_keeps_every_version_and_nothing_expires():
    versioning = _resource(_code(_read("bucket.tf")), "aws_s3_bucket_versioning")
    assert re.search(r"bucket\s*=\s*aws_s3_bucket\.raw\.id", versioning)
    assert re.search(r'status\s*=\s*"Enabled"', versioning)
    # Nothing deletes from the raw zone (ADR 0005): no rule removes objects or old versions.
    assert "expiration" not in _all_terraform()


def test_bucket_encrypts_with_sse_s3_and_blocks_sse_c():
    name = "aws_s3_bucket_server_side_encryption_configuration"
    encryption = _resource(_code(_read("bucket.tf")), name)
    assert re.search(r"bucket\s*=\s*aws_s3_bucket\.raw\.id", encryption)
    assert encryption.count("rule {") == 1
    assert re.search(r'sse_algorithm\s*=\s*"AES256"', encryption)
    assert "kms_master_key_id" not in encryption
    assert re.search(r"bucket_key_enabled\s*=\s*true", encryption)
    assert re.search(r'blocked_encryption_types\s*=\s*\["SSE-C"\]', encryption)


def test_bucket_policy_refuses_every_request_that_is_not_over_tls():
    code = _code(_read("bucket.tf"))
    document = code.partition('data "aws_iam_policy_document" "raw_tls_only"')[2]
    document = re.split(r"^(?:resource|data|output) ", document, maxsplit=1, flags=re.MULTILINE)[0]
    assert document.count("statement {") == 1
    assert re.search(r'effect\s*=\s*"Deny"', document)
    assert re.search(r'actions\s*=\s*\["s3:\*"\]', document)
    # The bucket and everything in it.
    assert re.search(
        r'resources\s*=\s*\[aws_s3_bucket\.raw\.arn, "\$\{aws_s3_bucket\.raw\.arn\}/\*"\]',
        document,
    )
    # Everyone, with no exception carved out.
    assert re.search(r'type\s*=\s*"\*"', document)
    assert re.search(r'identifiers\s*=\s*\["\*"\]', document)
    for loophole in ("not_principals", "not_actions", "not_resources", "policy_documents"):
        assert loophole not in document, loophole
    # One condition only: a second would narrow who the Deny applies to.
    assert document.count("condition {") == 1
    assert re.search(r'test\s*=\s*"Bool"', document)
    assert re.search(r'variable\s*=\s*"aws:SecureTransport"', document)
    assert re.search(r'values\s*=\s*\["false"\]', document)

    policy = _resource(code, "aws_s3_bucket_policy")
    assert re.search(r"bucket\s*=\s*aws_s3_bucket\.raw\.id", policy)
    assert re.search(r"policy\s*=\s*data\.aws_iam_policy_document\.raw_tls_only\.json", policy)
    # Without this order, the first apply can fail with a conflict from S3.
    assert re.search(
        r"depends_on\s*=\s*\[aws_s3_bucket_public_access_block\.raw\]", policy
    )


def test_only_lifecycle_rule_aborts_unfinished_uploads_after_a_day():
    lifecycle = _resource(_code(_read("bucket.tf")), "aws_s3_bucket_lifecycle_configuration")
    assert re.search(r"bucket\s*=\s*aws_s3_bucket\.raw\.id", lifecycle)
    assert lifecycle.count("rule {") == 1
    assert re.search(r'status\s*=\s*"Enabled"', lifecycle)
    # The whole bucket, not one prefix.
    assert re.search(r"^\s*filter \{\}$", lifecycle, re.MULTILINE)
    assert "abort_incomplete_multipart_upload {" in lifecycle
    assert re.search(r"days_after_initiation\s*=\s*1\b", lifecycle)
    # Objects stay in S3 Standard: the cheaper classes charge minimums on small files.
    assert "transition" not in lifecycle


def test_no_access_logging_is_set_up_yet():
    # Decided on 2026-12-04: one writer and one reader don't justify it. A known limit.
    everything = _all_terraform()
    assert "aws_s3_bucket_logging" not in everything
    assert "aws_cloudtrail" not in everything


def test_bucket_name_is_a_sensitive_output():
    output = _code(_read("outputs.tf")).partition('output "raw_bucket_name"')[2]
    assert re.search(r"value\s*=\s*aws_s3_bucket\.raw\.bucket", output)
    # The name holds the account ID, so `terraform apply` must not print it.
    assert re.search(r"sensitive\s*=\s*true", output)


def test_alert_email_has_no_default_and_only_a_placeholder_is_committed():
    variable = _code(_read("variables.tf")).partition('variable "alert_email"')[2]
    assert not re.search(r"^\s*default\s*=", variable, re.MULTILINE)
    # A typo, or the example left unedited, fails the plan instead of sending alerts nowhere.
    assert "validation {" in variable
    assert 'endswith(var.alert_email, "@example.com")' in variable
    assert _read("terraform.tfvars.example").strip().endswith('alert_email = "you@example.com"')


# Exactly 12 digits in a row, whatever surrounds them.
ACCOUNT_ID = re.compile(r"(?<!\d)\d{12}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Terraform writes this file: provider versions and checksums, which can hold digit runs.
GENERATED = {".terraform.lock.hcl"}


def test_no_file_in_infra_that_git_would_commit_names_the_account_or_an_inbox():
    files = _files_git_would_commit()
    assert files, "infra/ should have files to check"
    for path in files:
        text = path.read_text(encoding="utf-8")
        if path.name not in GENERATED:
            assert not ACCOUNT_ID.search(text), f"{path.name}: looks like an account ID"
        assert "arn:aws" not in text, f"{path.name}: contains an ARN"
        emails = set(EMAIL.findall(text)) - {"you@example.com"}
        assert not emails, f"{path.name}: contains an email address"


def test_the_account_check_catches_what_it_is_for():
    for leak in (
        'allowed_account_ids = ["123456789012"]',
        "account_id=123456789012",
        "https://console.aws.amazon.com/billing/home#/account/123456789012",
    ):
        assert ACCOUNT_ID.search(leak), leak
    assert not ACCOUNT_ID.search("version = 6.74.0, build 1234567890123")
    assert EMAIL.findall('alert_email = "someone@example.org"') == ["someone@example.org"]


def _ignored(path):
    return subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT).returncode == 0


@pytest.mark.parametrize(
    "path",
    [
        "infra/terraform.tfstate",
        "infra/terraform.tfstate.backup",
        "infra/.terraform/providers/anything",
        "infra/.terraform.tfstate.lock.info",
        "infra/terraform.tfvars",
        "infra/terraform.tfvars.json",
        "infra/plan.tfplan",
        "infra/tfplan",
        "infra/main.plan",
    ],
)
def test_state_plans_provider_downloads_and_real_tfvars_are_gitignored(path):
    assert _ignored(path)


@pytest.mark.parametrize("path", ["infra/.terraform.lock.hcl", "infra/terraform.tfvars.example"])
def test_lock_file_and_tfvars_example_are_not_gitignored(path):
    assert not _ignored(path)
