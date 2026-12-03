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


def _blocks(text, name):
    """The bodies of every `name { ... }` block, for blocks with no nested braces."""
    return re.findall(r"^\s*" + name + r" \{\n(.*?)^\s*\}", text, re.MULTILINE | re.DOTALL)


def _files_git_would_commit():
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "infra"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return [ROOT / path for path in listed]


def test_module_pins_terraform_and_the_aws_provider_and_commits_the_lock_file():
    versions = _read("versions.tf")
    assert re.search(r'required_version = "~> \d+\.\d+"', versions)
    assert re.search(r'source\s+= "hashicorp/aws"', versions)
    assert re.search(r'version\s+= "~> \d+\.\d+"', versions)
    # No backend block: state stays a local file (ADR 0005).
    assert not re.search(r"^\s*backend ", versions, re.MULTILINE)

    lock = _read(".terraform.lock.hcl")
    assert 'provider "registry.terraform.io/hashicorp/aws"' in lock
    assert INFRA / ".terraform.lock.hcl" in _files_git_would_commit()


def test_provider_uses_one_region_the_admin_profile_and_tags_everything():
    providers = _read("providers.tf")
    assert 'region = "ap-southeast-2"' in providers
    # A fixed profile, so a stray AWS_PROFILE can't aim Terraform at another account.
    assert 'profile = "backtrack-admin"' in providers
    assert re.search(r'project\s+= "backtrack"', providers)


def test_budget_is_five_dollars_a_month_and_emails_at_50_100_and_forecast_100():
    cost = _read("cost.tf")
    budget = cost.partition('resource "aws_budgets_budget"')[2].partition("\nresource ")[0]
    assert re.search(r'budget_type\s+= "COST"', budget)
    assert re.search(r'limit_amount\s+= "5"', budget)
    assert re.search(r'limit_unit\s+= "USD"', budget)
    assert re.search(r'time_unit\s+= "MONTHLY"', budget)

    alerts = set()
    for block in _blocks(budget, "notification"):
        kind = re.search(r'notification_type\s+= "(\w+)"', block).group(1)
        threshold = int(re.search(r"threshold\s+= (\d+)", block).group(1))
        assert re.search(r'threshold_type\s+= "PERCENTAGE"', block)
        assert "subscriber_email_addresses = [var.alert_email]" in block
        alerts.add((kind, threshold))
    assert alerts == {("ACTUAL", 50), ("ACTUAL", 100), ("FORECASTED", 100)}


def test_anomaly_detection_watches_every_service_and_emails_daily_from_one_dollar():
    cost = _read("cost.tf")
    monitor = cost.partition('resource "aws_ce_anomaly_monitor"')[2].partition("\nresource ")[0]
    assert re.search(r'monitor_type\s+= "DIMENSIONAL"', monitor)
    assert re.search(r'monitor_dimension\s+= "SERVICE"', monitor)

    subscription = cost.partition('resource "aws_ce_anomaly_subscription"')[2]
    assert re.search(r'frequency\s+= "DAILY"', subscription)
    assert "aws_ce_anomaly_monitor.services.arn" in subscription
    assert re.search(r'type\s+= "EMAIL"', subscription)
    assert re.search(r"address = var\.alert_email", subscription)
    assert '"ANOMALY_TOTAL_IMPACT_ABSOLUTE"' in subscription
    assert 'values        = ["1"]' in subscription


def test_alert_email_has_no_default_and_only_a_placeholder_is_committed():
    variable = _read("variables.tf").partition('variable "alert_email"')[2]
    assert not re.search(r"^\s*default\s*=", variable, re.MULTILINE)
    assert _read("terraform.tfvars.example").strip().endswith('alert_email = "you@example.com"')


# A 12-digit run not inside a longer word or base64 hash (the lock file has those).
ACCOUNT_ID = re.compile(r"(?<![A-Za-z0-9+/=])\d{12}(?![A-Za-z0-9+/=])")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def test_no_file_in_infra_that_git_would_commit_names_the_account_or_an_inbox():
    files = _files_git_would_commit()
    assert files, "infra/ should have files to check"
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not ACCOUNT_ID.search(text), f"{path.name}: looks like an account ID"
        assert "arn:aws" not in text, f"{path.name}: contains an ARN"
        emails = set(EMAIL.findall(text)) - {"you@example.com"}
        assert not emails, f"{path.name}: contains an email address"


def test_the_account_check_catches_what_it_is_for():
    assert ACCOUNT_ID.search('allowed_account_ids = ["123456789012"]')
    assert not ACCOUNT_ID.search('"h1:ab/123456789012Q+xyz="')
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
        "infra/plan.tfplan",
    ],
)
def test_state_plans_provider_downloads_and_real_tfvars_are_gitignored(path):
    assert _ignored(path)


@pytest.mark.parametrize("path", ["infra/.terraform.lock.hcl", "infra/terraform.tfvars.example"])
def test_lock_file_and_tfvars_example_are_not_gitignored(path):
    assert not _ignored(path)
