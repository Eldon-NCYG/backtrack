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
    """The text without whole-line comments, so a commented-out setting can't pass."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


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
