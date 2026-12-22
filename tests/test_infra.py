"""infra/ must build the guardrails ADR 0005 asks for, and keep the account out of git.

It also builds the Lambda function ADR 0016 moves the sync to, with its parameters, its
role and its log group, the schedule that starts it, and the alarm that emails when a
run fails.

For phase 3 it builds the role my laptop uploads the export with (ADR 0028): it may add
a file under the export's prefix whose name is free, and nothing else. The tests hold
that prefix to the one ingestion/raw_zone.py gives.

The Terraform is three modules, each a folder under infra/modules/, and the top level
only calls them. The first tests check that layout, how the modules are wired together,
and that every resource has a `moved` block from the address it had before the split.

GitHub has no way in. The first version of the sync was a GitHub Actions workflow with a
role of its own, and the clean-up removed both (ADR 0016). The tests below check that
nothing here trusts GitHub again.

The Terraform files are checked as text: `terraform validate` in CI checks that they
make sense, and these tests check that they say what the ADRs say. Nothing here signs
in to AWS.
"""

import re
import subprocess
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from ingestion import lambda_handler, raw_zone, sync_recently_played

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT / "infra"
MODULES = INFRA / "modules"


def _read(name):
    """The text of one file in infra/.

    A top-level file is named as it is, and so is a path from infra/. A file inside a
    module can also be named on its own, when only one module has a file of that name.
    """
    path = INFRA / name
    if not path.exists():
        inside = sorted(MODULES.glob(f"*/{name}"))
        assert len(inside) == 1, f"{name}: in {len(inside)} modules, expected one"
        (path,) = inside
    return path.read_text(encoding="utf-8")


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


# The three modules main.tf calls, in the order they depend on each other. For each one:
# the files that were moved into it whole from the top level, which hold every resource,
# and then the small files added so the module stands on its own. The sync module had a
# fifth file, workflow_role.tf, which went when the clean-up removed the workflow's role
# (ADR 0016).
LAYOUT = {
    "raw_zone": (
        ["bucket.tf", "read_role.tf"],
        ["lookups.tf", "outputs.tf", "versions.tf"],
    ),
    "sync": (
        [
            "sync_alarm.tf",
            "sync_function.tf",
            "sync_schedule.tf",
            "sync_secrets.tf",
        ],
        ["lookups.tf", "outputs.tf", "variables.tf", "versions.tf"],
    ),
    "cost": (
        ["budget_action.tf", "cost.tf"],
        ["lookups.tf", "variables.tf", "versions.tf"],
    ),
}

# What was built after the move, so it was never at a top-level address and has no
# `moved` block: for each module, the files added since, with the resources in each.
# The first is the laptop's upload role for the export (ADR 0028).
BUILT_AFTER_THE_MOVE = {
    "raw_zone": {
        "upload_role.tf": ["aws_iam_role.upload", "aws_iam_role_policy.export_upload"],
    },
    "sync": {},
    "cost": {},
}


def _module_code(module):
    """The code of every file in one module, comments removed."""
    return "\n".join(
        _code(path.read_text(encoding="utf-8")) for path in sorted((MODULES / module).glob("*.tf"))
    )


def _managed(code):
    """The address of every `resource` block in some code, such as aws_iam_role.sync."""
    return [
        f"{kind}.{name}"
        for kind, name in re.findall(r'^resource "(\w+)" "(\w+)" \{', code, re.MULTILINE)
    ]


def _module_call(module):
    """The settings main.tf gives one module, each as it is written."""
    call = _block(_code(_read("main.tf")), f'module "{module}"')
    body = call.partition("{\n")[2].rpartition("}")[0]
    settings = dict(re.findall(r"^  (\w+)\s*=\s*(.+)$", body, re.MULTILINE))
    lines = [line for line in body.splitlines() if line.strip()]
    assert len(settings) == len(lines), "every line is one setting"
    return settings


def _declared(module, kind):
    """Each `variable` or `output` block in one module, by name."""
    code = _module_code(module)
    names = re.findall(rf'^{kind} "(\w+)" \{{$', code, re.MULTILINE)
    return {name: _block(code, f'{kind} "{name}"') for name in names}


def _handed_out(module, name):
    """What one of a module's outputs is set to, for a value written on one line."""
    (value,) = re.findall(r"^  value\s*=\s*(.+)$", _declared(module, "output")[name], re.MULTILINE)
    return value


def test_top_level_only_calls_the_three_modules_and_builds_nothing_itself():
    assert sorted(path.name for path in INFRA.glob("*.tf")) == [
        "main.tf",
        "moved.tf",
        "outputs.tf",
        "providers.tf",
        "variables.tf",
        "versions.tf",
    ]
    # Nothing is built or looked up here: every resource and data block is in a module.
    for path in INFRA.glob("*.tf"):
        code = _code(path.read_text(encoding="utf-8"))
        assert not re.search(r"^\s*(?:resource|data) ", code, re.MULTILINE), path.name

    # main.tf is three module calls and nothing else, each to its own folder.
    main = _code(_read("main.tf"))
    assert re.findall(r"^(\w+) ", main, re.MULTILINE) == ["module"] * 3
    assert re.findall(r'^module "(\w+)" \{$', main, re.MULTILINE) == list(LAYOUT)
    for module in LAYOUT:
        assert _module_call(module)["source"] == f'"./modules/{module}"'
    # No fourth folder that nothing calls, and no module calls another one.
    assert sorted(path.name for path in MODULES.iterdir() if path.is_dir()) == sorted(LAYOUT)
    for module in LAYOUT:
        assert not re.search(r"^\s*module ", _module_code(module), re.MULTILINE), module


def test_each_module_holds_exactly_its_files_and_no_resource_is_in_two_modules():
    addresses = []
    assert sorted(BUILT_AFTER_THE_MOVE) == sorted(LAYOUT)
    for module, (moved, added) in LAYOUT.items():
        since = BUILT_AFTER_THE_MOVE[module]
        folder = MODULES / module
        assert sorted(path.name for path in folder.glob("*.tf")) == sorted(
            moved + added + list(since)
        ), module
        assert not [path.name for path in folder.iterdir() if path.is_dir()], module
        # Every resource is in a file that was moved whole, or in one built since the
        # move. The files added for the move itself build nothing.
        building = [
            path.name
            for path in sorted(folder.glob("*.tf"))
            if _managed(_code(path.read_text(encoding="utf-8")))
        ]
        assert building == sorted(moved + list(since)), module
        # A file built since holds exactly the resources listed for it.
        for name, resources in since.items():
            assert _managed(_code((folder / name).read_text(encoding="utf-8"))) == resources, name
        addresses += _managed(_module_code(module))
    # Before the split every address was in one namespace. No two modules reuse one, so
    # each old address can only have gone to one place.
    assert len(addresses) == len(set(addresses))


# Every resource's address on `main` before the files went into modules.
ADDRESSES_BEFORE_THE_MOVE = [
    "aws_budgets_budget.monthly",
    "aws_budgets_budget_action.stop_sync",
    "aws_ce_anomaly_monitor.services",
    "aws_ce_anomaly_subscription.daily_email",
    "aws_cloudwatch_log_group.sync",
    "aws_cloudwatch_metric_alarm.sync_errors",
    "aws_iam_openid_connect_provider.github",
    "aws_iam_policy.sync_stop",
    "aws_iam_role.budget_action",
    "aws_iam_role.read",
    "aws_iam_role.sync",
    "aws_iam_role.sync_function",
    "aws_iam_role.sync_schedule",
    "aws_iam_role_policy.budget_action",
    "aws_iam_role_policy.read_only",
    "aws_iam_role_policy.sync_function_logs",
    "aws_iam_role_policy.sync_function_parameters",
    "aws_iam_role_policy.sync_function_upload",
    "aws_iam_role_policy.sync_schedule_invoke",
    "aws_iam_role_policy.sync_upload",
    "aws_lambda_function.sync",
    "aws_lambda_function_event_invoke_config.sync",
    "aws_s3_bucket.raw",
    "aws_s3_bucket_lifecycle_configuration.raw",
    "aws_s3_bucket_policy.raw",
    "aws_s3_bucket_public_access_block.raw",
    "aws_s3_bucket_server_side_encryption_configuration.raw",
    "aws_s3_bucket_versioning.raw",
    "aws_scheduler_schedule.sync",
    "aws_sns_topic.sync_alerts",
    "aws_sns_topic_subscription.sync_alerts_email",
    "aws_ssm_parameter.sync",
]

# The three of those the clean-up removed (ADR 0016): GitHub's sign-in provider, the
# workflow's role and its upload policy. Their blocks are gone, so their `moved` blocks
# went with them: a `moved` block must point at a resource that is still there.
REMOVED_BY_THE_CLEAN_UP = [
    "aws_iam_openid_connect_provider.github",
    "aws_iam_role.sync",
    "aws_iam_role_policy.sync_upload",
]

# One `moved` block, the way terraform fmt writes it.
MOVED = re.compile(r"^moved \{\n  from = (\S+)\n  to   = (\S+)\n\}\n?", re.MULTILINE)


def _move_problems(moves, managed):
    """What is wrong with a list of (from, to) moves, given each module's resources."""
    expected = [
        (address, f"module.{module}.{address}")
        for module, addresses in managed.items()
        for address in addresses
    ]
    problems = [
        f"{source} -> {target}: no resource block has that address"
        for source, target in moves
        if (source, target) not in expected
    ]
    problems += [
        f"{source}: {moves.count((source, target))} moved blocks, expected 1"
        for source, target in expected
        if moves.count((source, target)) != 1
    ]
    return problems


def test_every_resource_has_one_moved_block_from_its_old_address_into_its_module():
    # Without its block, Terraform would see a resource's new address as a new thing to
    # create and its old address as one to destroy. For the bucket that is every play.
    code = _code(_read("moved.tf"))
    moves = MOVED.findall(code)
    # The file holds `moved` blocks and nothing else.
    assert MOVED.sub("", code).strip() == ""
    assert len(moves) == code.count("moved {")

    # What should be there is read from the modules' own files, not typed again here.
    # A resource built after the move was never at a top-level address, so it has no
    # block: a `moved` block is only for a resource the state file knew by another name.
    since = {
        module: [address for resources in files.values() for address in resources]
        for module, files in BUILT_AFTER_THE_MOVE.items()
    }
    managed = {
        module: [
            address for address in _managed(_module_code(module)) if address not in since[module]
        ]
        for module in LAYOUT
    }
    assert _move_problems(moves, managed) == []
    for module, addresses in since.items():
        for address in addresses:
            assert address in _managed(_module_code(module)), address
            assert address not in ADDRESSES_BEFORE_THE_MOVE, address
            assert not [move for move in moves if address in move[0] or address in move[1]], address
    # The number of resource blocks, counted by hand, in case both readings above miss
    # the same block: 32 on the day of the move, less the three the clean-up removed.
    # The upload role and its policy came later, which makes 31 resources in all.
    assert len(ADDRESSES_BEFORE_THE_MOVE) == 32
    assert len(moves) == sum(len(addresses) for addresses in managed.values()) == 29
    assert sum(len(_managed(_module_code(module))) for module in LAYOUT) == 31
    # The addresses the state file knew the resources by before the move, typed out from
    # `main` on that day. The check above only says moved.tf agrees with the modules. If a
    # resource were renamed in both, they would still agree, and Terraform would find
    # nothing at the `from` address and plan to build the resource again.
    still_there = set(ADDRESSES_BEFORE_THE_MOVE) - set(REMOVED_BY_THE_CLEAN_UP)
    assert len(still_there) == 29
    assert sorted(source for source, _ in moves) == sorted(still_there)
    # None for a removed resource. Its block would name an address no module has.
    for gone in REMOVED_BY_THE_CLEAN_UP:
        assert gone in ADDRESSES_BEFORE_THE_MOVE, gone
        assert not [move for move in moves if gone in move or f"module.sync.{gone}" in move], gone
    for source, target in moves:
        # A data block is a lookup, read again on every run. There is nothing to move.
        assert not re.search(r"(?:^|\.)data\.", source + " " + target), source
        # The four parameters are one block with for_each. One move covers all four.
        assert "[" not in source + target, source


def test_the_moved_check_catches_what_it_is_for():
    managed = {"raw_zone": ["aws_s3_bucket.raw"], "sync": ["aws_ssm_parameter.sync"]}
    bucket = ("aws_s3_bucket.raw", "module.raw_zone.aws_s3_bucket.raw")
    parameters = ("aws_ssm_parameter.sync", "module.sync.aws_ssm_parameter.sync")
    assert _move_problems([bucket, parameters], managed) == []
    for wrong in (
        # A resource left without a block, and one with two.
        [bucket],
        [bucket, parameters, bucket],
        # A block that points at a resource no module has.
        [bucket, parameters, ("aws_iam_role.gone", "module.sync.aws_iam_role.gone")],
        # Sent to the wrong module, or renamed on the way.
        [bucket, ("aws_ssm_parameter.sync", "module.raw_zone.aws_ssm_parameter.sync")],
        [bucket, ("aws_ssm_parameter.sync", "module.sync.aws_ssm_parameter.other")],
        # A data block, and one instance of a looped resource instead of the whole of it.
        [bucket, parameters, ("data.aws_region.current", "module.sync.data.aws_region.current")],
        [bucket, ('aws_ssm_parameter.sync["a"]', 'module.sync.aws_ssm_parameter.sync["a"]')],
    ):
        assert _move_problems(wrong, managed), wrong
    written = "moved {\n  from = aws_s3_bucket.raw\n  to   = module.raw_zone.aws_s3_bucket.raw\n}\n"
    assert MOVED.findall(written) == [bucket]


def test_modules_are_wired_one_way_from_raw_zone_to_sync_to_cost():
    # Every setting main.tf gives each module. Nothing else is set on a call: above all
    # no depends_on, which would make Terraform put off every lookup inside the module
    # until apply and plan changes that aren't real.
    assert _module_call("raw_zone") == {"source": '"./modules/raw_zone"'}
    assert _module_call("sync") == {
        "source": '"./modules/sync"',
        "raw_bucket_arn": "module.raw_zone.bucket_arn",
        "raw_bucket_name": "module.raw_zone.bucket_name",
        "alert_email": "var.alert_email",
    }
    # The cost module's list is the sync's two roles and then the raw zone's upload role
    # (ADR 0028). So raw_zone now feeds cost as well as sync, and still nothing points
    # back: cost hands nothing out, and sync nothing to raw_zone.
    assert _module_call("cost") == {
        "source": '"./modules/cost"',
        "alert_email": "var.alert_email",
        "roles_to_stop": ROLES_TO_STOP,
    }

    # Each module asks for exactly what it is given and hands out exactly what is read.
    names = {
        module: (sorted(_declared(module, "variable")), sorted(_declared(module, "output")))
        for module in LAYOUT
    }
    assert names == {
        "raw_zone": ([], ["bucket_arn", "bucket_name", "read_role_arn", "upload_role"]),
        "sync": (["alert_email", "raw_bucket_arn", "raw_bucket_name"], ["roles_to_stop"]),
        "cost": (["alert_email", "roles_to_stop"], []),
    }
    assert "var." not in _module_code("raw_zone")

    # What goes out is the resource's own attribute, the one the files used to name directly.
    assert _handed_out("raw_zone", "bucket_arn") == "aws_s3_bucket.raw.arn"
    assert _handed_out("raw_zone", "bucket_name") == "aws_s3_bucket.raw.bucket"
    assert _handed_out("raw_zone", "read_role_arn") == "aws_iam_role.read.arn"
    # The upload role goes out as one object, in the shape of an entry of the sync's list.
    assert _handed_out("raw_zone", "upload_role") == (
        "{ arn = aws_iam_role.upload.arn, name = aws_iam_role.upload.name }"
    )

    # What comes in is used once each, where that direct reference was: the upload
    # policy, the function's settings and the alarm's subscription. The budget's five
    # emails all go to the one inbox.
    sync = _module_code("sync")
    assert sync.count("var.raw_bucket_arn") == 1
    assert sync.count("var.raw_bucket_name") == 1
    assert sync.count("var.alert_email") == 1
    assert _module_code("cost").count("var.alert_email") == 5
    for module in ("sync", "cost"):
        for name, variable in _declared(module, "variable").items():
            # No default, so a call that forgets one fails instead of using a stand-in.
            assert not re.search(r"^  default\s*=", variable, re.MULTILINE), (module, name)
            if name != "roles_to_stop":
                assert re.search(r"^  type\s*=\s*string$", variable, re.MULTILINE), (module, name)


def test_every_module_variable_and_output_is_described_and_only_pass_through_arns_are_hidden():
    hidden = set()
    for module in LAYOUT:
        for kind in ("variable", "output"):
            for name, block in _declared(module, kind).items():
                assert re.search(r'^  description\s*=\s*"[^"]+"$', block, re.MULTILINE), (
                    module,
                    name,
                )
                if re.search(r"^  sensitive\s*=\s*true$", block, re.MULTILINE):
                    hidden.add((module, kind, name))
                else:
                    assert "sensitive" not in block, (module, name)
    # The one ARN that only goes on to a top-level output is marked the way that output
    # is. The bucket's name and ARN and the roles are not: they go into the function's
    # settings and into policies, and Terraform plans a change to a resource when one of
    # its values becomes sensitive, even though the value is the same. The move must
    # change nothing. The top-level output for the bucket's name is still sensitive.
    # The workflow role's ARN was the second hidden one, and the clean-up removed it.
    assert hidden == {("raw_zone", "output", "read_role_arn")}


# What main.tf gives the cost module as the roles to stop: the sync module's list with
# the raw zone's upload role joined on the end (ADR 0028). `concat` joins lists, so the
# one role is wrapped in a list of its own.
ROLES_TO_STOP = "concat(module.sync.roles_to_stop, [module.raw_zone.upload_role])"


def _sync_roles_to_stop():
    """The roles the sync module hands out to be stopped, in order, as (by ARN, by name)."""
    output = _declared("sync", "output")["roles_to_stop"]
    listed = re.search(r"^  value = \[\n(.*?)^  \]$", output, re.MULTILINE | re.DOTALL).group(1)
    roles = re.findall(
        r"^    \{ arn = (aws_iam_role\.\w+)\.arn, name = (aws_iam_role\.\w+)\.name \},$",
        listed,
        re.MULTILINE,
    )
    assert len(roles) == len(listed.splitlines()), "every line of the list is one role"
    return roles


def _roles_to_stop(field):
    """The roles the budget action is given, in order, as each one's `arn` or `name`.

    Followed back from the cost module's variable: main.tf fills it from the sync
    module's output, which lists the sync's roles, and then from the raw zone module's
    output for the upload role.
    """
    assert _module_call("cost")["roles_to_stop"] == ROLES_TO_STOP
    upload = re.fullmatch(
        r"\{ arn = (aws_iam_role\.\w+)\.arn, name = (aws_iam_role\.\w+)\.name \}",
        _handed_out("raw_zone", "upload_role"),
    )
    assert upload, "the upload role goes out as one { arn, name } object"
    roles = [*_sync_roles_to_stop(), upload.groups()]
    # Each entry's ARN and name are the same role's.
    assert all(by_arn == by_name for by_arn, by_name in roles)
    return [f"{role}.{field}" for role, _ in roles]


def test_roles_to_stop_lists_the_syncs_two_roles_then_the_upload_role_and_no_other():
    # The sync module still hands out its two, in the order the budget action has always
    # listed them in: two since the clean-up removed the workflow's, the first of three.
    assert _sync_roles_to_stop() == [
        ("aws_iam_role.sync_function", "aws_iam_role.sync_function"),
        ("aws_iam_role.sync_schedule", "aws_iam_role.sync_schedule"),
    ]
    # Three roles since the laptop's upload role joined them (ADR 0028). It comes last,
    # so the two that were there keep their places.
    assert _roles_to_stop("arn") == [
        "aws_iam_role.sync_function.arn",
        "aws_iam_role.sync_schedule.arn",
        "aws_iam_role.upload.arn",
    ]
    assert _roles_to_stop("name") == [
        "aws_iam_role.sync_function.name",
        "aws_iam_role.sync_schedule.name",
        "aws_iam_role.upload.name",
    ]
    # The upload role's entry is not marked sensitive, for the reason the sync's list
    # isn't: the mark would follow the values into the budget action and its policy.
    assert "sensitive" not in _declared("raw_zone", "output")["upload_role"]
    description = re.search(
        r'^  description = "([^"]+)"$', _declared("sync", "output")["roles_to_stop"], re.MULTILINE
    ).group(1)
    assert description == (
        "The roles the budget action blocks, each as its ARN and its name: the function's "
        "and the schedule's."
    )
    variable = _declared("cost", "variable")["roles_to_stop"]
    assert re.search(
        r"^  type\s*=\s*list\(object\(\{ arn = string, name = string \}\)\)$",
        variable,
        re.MULTILINE,
    )

    # Both places the cost module needs the roles are built from that one list: what the
    # Budgets role may touch, and what the action blocks. So the two can't drift apart.
    code = _code(_read("budget_action.tf"))
    attach = _block(code, 'data "aws_iam_policy_document" "budget_action_attach"')
    assert re.search(
        r"^\s*resources\s*=\s*\[for role in var\.roles_to_stop : role\.arn\]$",
        attach,
        re.MULTILINE,
    )
    action = _resource(code, "aws_budgets_budget_action")
    assert re.search(
        r"^\s*roles\s*=\s*\[for role in var\.roles_to_stop : role\.name\]$", action, re.MULTILINE
    )
    assert _module_code("cost").count("var.roles_to_stop") == 2


def test_top_level_outputs_keep_their_names_and_descriptions_and_stay_sensitive():
    # The names are what the runbook's `terraform output -raw <name>` commands ask for.
    # There were three. The clean-up removed sync_role_arn, the workflow role's ARN, which
    # only fed a repo secret. The other two keep their names and stay sensitive, and the
    # bucket name's description no longer says it feeds an Actions secret: none is left.
    # There are three again since the upload role (ADR 0028): its ARN is the third, for
    # the laptop's backtrack-upload profile, read out of the object the module hands out.
    expected = {
        "raw_bucket_name": (
            "The raw zone bucket's name, for RAW_BUCKET in .env.",
            "module.raw_zone.bucket_name",
        ),
        "read_role_arn": (
            "The read-only role's ARN, for the backtrack-read profile on the laptop.",
            "module.raw_zone.read_role_arn",
        ),
        "upload_role_arn": (
            "The upload role's ARN, for the backtrack-upload profile on the laptop.",
            "module.raw_zone.upload_role.arn",
        ),
    }
    code = _code(_read("outputs.tf"))
    assert re.findall(r'^output "(\w+)" \{$', code, re.MULTILINE) == list(expected)
    for name, (description, value) in expected.items():
        output = _block(code, f'output "{name}"')
        assert f'  description = "{description}"\n' in output, name
        assert re.search(rf"^  value\s*=\s*{re.escape(value)}$", output, re.MULTILINE), name
        # Each holds the account ID, so `terraform apply` must not print it.
        assert re.search(r"^  sensitive\s*=\s*true$", output, re.MULTILINE), name
    # Neither the top-level output nor the module output it passed on is anywhere in
    # infra/, comments included.
    for name, text in _committed_text().items():
        for gone in ("sync_role_arn", "workflow_role_arn", "Actions secret"):
            assert gone not in text, f"{name}: {gone}"


def test_each_module_names_the_aws_provider_and_the_top_level_pins_stay_as_they_were():
    top = _code(_read("versions.tf"))
    assert re.search(r'^  required_version = "~> 1\.17"$', top, re.MULTILINE)
    assert re.search(r'^      source  = "hashicorp/aws"$', top, re.MULTILINE)
    assert re.search(r'^      version = "~> 6\.74"$', top, re.MULTILINE)

    for module in LAYOUT:
        versions = _code(_read(f"modules/{module}/versions.tf"))
        assert versions.count("required_providers {") == 1, module
        assert re.search(r'^      source  = "hashicorp/aws"$', versions, re.MULTILINE), module
        # The oldest provider the module's files are written for, and no upper limit: the
        # top level's pin and the lock file pick the build, in one place.
        assert re.search(r'^      version = ">= 6\.74"$', versions, re.MULTILINE), module
        code = _module_code(module)
        assert code.count('"hashicorp/aws"') == 1, module
        # No provider block of its own. Each module uses the top level's, so the Region,
        # the profile and the tags on every resource stay the ones in providers.tf.
        assert not re.search(r"^\s*(?:provider|backend) ", code, re.MULTILINE), module


LOOKUPS = ("aws_caller_identity", "aws_partition", "aws_region")


def test_each_module_declares_once_each_lookup_its_files_use():
    # Before the split one declaration served every file. A module can't see another
    # module's, so each one makes its own, once, and only the ones it uses.
    used = {}
    for module in LAYOUT:
        code = _module_code(module)
        used[module] = [kind for kind in LOOKUPS if f"data.{kind}.current." in code]
        for kind in LOOKUPS:
            count = int(kind in used[module])
            assert code.count(f'data "{kind}" "current" {{}}') == count, (module, kind)
            assert code.count(f'data "{kind}"') == count, (module, kind)
    assert used == {
        "raw_zone": ["aws_caller_identity", "aws_partition", "aws_region"],
        "sync": ["aws_caller_identity", "aws_partition", "aws_region"],
        "cost": ["aws_caller_identity", "aws_partition"],
    }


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
    # The cost module's inbox is the top level's one: main.tf passes it straight in.
    assert _module_call("cost")["alert_email"] == "var.alert_email"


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
    assert _module_call("cost")["alert_email"] == "var.alert_email"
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


def _terraform_files():
    """Every .tf file people write: the top level's, then each module's."""
    return sorted(INFRA.glob("*.tf")) + sorted(MODULES.glob("*/*.tf"))


def _all_terraform():
    """The code of every file that can build or look up something, in every module.

    moved.tf is left out. It names every resource twice more, which would upset the
    counts these tests make, and it can hold nothing but `moved` blocks
    (test_every_resource_has_one_moved_block_from_its_old_address_into_its_module).
    """
    return "\n".join(
        _code(path.read_text(encoding="utf-8"))
        for path in _terraform_files()
        if path != INFRA / "moved.tf"
    )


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
    assert re.search(r"depends_on\s*=\s*\[aws_s3_bucket_public_access_block\.raw\]", policy)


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


def _block(text, header):
    """The text of the one block that starts with `header`, up to the next top-level block."""
    assert text.count(header) == 1, header
    body = text.partition(header)[2]
    return re.split(
        r"^(?:resource|data|output|locals|variable|module|terraform) ",
        body,
        maxsplit=1,
        flags=re.MULTILINE,
    )[0]


def test_nothing_in_infra_lets_github_into_aws():
    # The first version of the sync was a GitHub Actions workflow. It signed in with a
    # token GitHub signed (OIDC), which AWS swapped for a role named backtrack-sync. The
    # clean-up removed the provider, the role and the file that held them (ADR 0016).
    # Nothing here may bring that way in back.
    assert not list(INFRA.rglob("workflow_role.tf"))
    # Every file git would commit, comments included, moved.tf too.
    committed = _committed_text()
    assert len(committed) > 20
    for name, text in committed.items():
        lowered = text.lower()
        for way_in in (
            "aws_iam_openid_connect_provider",
            "assumerolewithwebidentity",
            "githubusercontent",
            "oidc",
            "federated",
            "refs/heads/",
        ):
            assert way_in not in lowered, f"{name}: {way_in}"
    # No role is named backtrack-sync. The function and the schedule have that name, and
    # each has a role of its own under a longer one.
    everything = _all_terraform()
    roles = re.findall(
        r'^resource "aws_iam_role" "\w+" \{\n  name\s*=\s*"([^"]+)"$', everything, re.MULTILINE
    )
    assert sorted(roles) == [
        "backtrack-budget-action",
        "backtrack-read",
        "backtrack-sync-function",
        "backtrack-sync-schedule",
        "backtrack-upload",
    ]
    assert len(roles) == everything.count('resource "aws_iam_role" ')


def test_nothing_in_any_module_can_widen_who_or_what():
    everything = _all_terraform()
    # No wildcard matching, no "everything except", no loops, merged-in policies or
    # permissions written inside the role itself. Looked for in every file.
    for loophole in (
        "StringLike",
        "not_principals",
        "not_actions",
        "not_resources",
        "policy_documents",
        "dynamic ",
        "managed_policy_arns",
        "inline_policy",
    ):
        assert loophole not in everything, loophole
    # Five roles in all the modules: the Lambda function's, the one EventBridge Scheduler
    # starts the function with, the one AWS Budgets uses to block roles, and the laptop's
    # two, read-only and upload-only (ADR 0028). Each has one way in, and nothing else
    # lets anything assume a role. The workflow's role was once the fifth, and the
    # clean-up removed it.
    roles = re.findall(r'^resource "aws_iam_role" "(\w+)"', everything, re.MULTILINE)
    assert sorted(roles) == ["budget_action", "read", "sync_function", "sync_schedule", "upload"]
    assert everything.count("assume_role_policy") == 5
    # Four ways in for five roles: the laptop's two share one trust document, the read
    # role's, so there are still four trust rules and no new one to get wrong.
    assert re.findall(r'"(sts:\w+)"', everything) == ["sts:AssumeRole"] * 4
    assert everything.count("sts:") == 4
    trusted = re.findall(
        r"^\s*assume_role_policy\s*=\s*data\.aws_iam_policy_document\.(\w+)\.json$",
        everything,
        re.MULTILINE,
    )
    assert sorted(trusted) == [
        "budget_action_trust",
        "read_trust",
        "read_trust",
        "sync_function_trust",
        "sync_schedule_trust",
    ]
    # Every AWS service named anywhere. Each may become one role: Budgets its own, Lambda
    # the function's, Scheduler the schedule's.
    assert sorted(re.findall(r'"([\w.-]+\.amazonaws\.com)"', everything)) == [
        "budgets.amazonaws.com",
        "lambda.amazonaws.com",
        "scheduler.amazonaws.com",
    ]
    # Every policy document is one these tests read. A fourteenth would be unchecked.
    documents = re.findall(r'^data "aws_iam_policy_document" "(\w+)"', everything, re.MULTILINE)
    assert sorted(documents) == [
        "budget_action_attach",
        "budget_action_trust",
        "export_upload",
        "raw_tls_only",
        "read_only",
        "read_trust",
        "sync_function_logs",
        "sync_function_parameters",
        "sync_function_trust",
        "sync_schedule_invoke",
        "sync_schedule_trust",
        "sync_stop",
        "sync_upload",
    ]
    # The function's file has two wildcards: the end of the raw/ prefix, and every stream
    # of its own log group.
    code = _code(_read("sync_function.tf"))
    assert code.count("*") == 2
    assert '"${var.raw_bucket_arn}/raw/*"' in code
    assert '"${aws_cloudwatch_log_group.sync.arn}:*"' in code
    # And that variable is the raw zone bucket's own ARN: the raw_zone module hands it
    # out and main.tf passes it in.
    assert _module_call("sync")["raw_bucket_arn"] == "module.raw_zone.bucket_arn"
    assert _handed_out("raw_zone", "bucket_arn") == "aws_s3_bucket.raw.arn"


def test_no_long_lived_credential_is_created():
    # ADR 0005: no AWS key anywhere. A user or an access key would be one.
    everything = _all_terraform()
    for kind in ("aws_iam_user", "aws_iam_access_key", "aws_iam_service_specific_credential"):
        assert kind not in everything, kind


def test_every_block_opens_the_way_terraform_fmt_writes_it():
    # These tests count blocks by the text `statement {`, `condition {` and so on. A block
    # opened as `statement{` would be valid Terraform that none of them could see.
    for path in _terraform_files():
        code = _code(path.read_text(encoding="utf-8"))
        squeezed = re.findall(r'^.*[\w"]\{.*$', code, re.MULTILINE)
        assert not squeezed, f"{path.relative_to(INFRA)}: {squeezed[0].strip()}"


def test_stop_policy_denies_everything_and_terraform_attaches_it_to_nothing():
    code = _code(_read("budget_action.tf"))
    document = _block(code, 'data "aws_iam_policy_document" "sync_stop"')
    assert document.count("statement {") == 1
    assert re.search(r'effect\s*=\s*"Deny"', document)
    # Every action on every resource, so it still covers the role if it is given more later.
    assert re.search(r'^\s*actions\s*=\s*\["\*"\]$', document, re.MULTILINE)
    assert re.search(r'^\s*resources\s*=\s*\["\*"\]$', document, re.MULTILINE)
    # Nothing narrows the Deny.
    assert "condition {" not in document

    policy = _resource(code, "aws_iam_policy")
    assert re.search(r'^\s*name\s*=\s*"backtrack-sync-stop"$', policy, re.MULTILINE)
    # The description is the one the policy was created with. IAM cannot edit a managed
    # policy's description, so any other wording makes Terraform delete the guardrail and
    # create it again. It names backtrack-sync, the workflow's role, which the clean-up
    # removed. budget_action.tf's comments name the three roles the action attaches it to.
    assert (
        'description = "Denies everything. AWS Budgets attaches it to backtrack-sync when '
        'the monthly budget is spent."'
    ) in policy
    assert re.search(
        r"policy\s*=\s*data\.aws_iam_policy_document\.sync_stop\.json$", policy, re.MULTILINE
    )

    # Only AWS Budgets attaches it. If Terraform did, the sync would be blocked from the
    # first apply. And if Terraform managed the role's attachments, the next apply would
    # undo the block.
    everything = _all_terraform()
    for kind in ("_policy_attachment", "_exclusive", "managed_policy_arns"):
        assert kind not in everything, kind
    # Three wildcards: every action, every resource, and this account's budgets.
    assert code.count("*") == 3


def test_budgets_role_trusts_only_aws_budgets_acting_for_this_account():
    code = _code(_read("budget_action.tf"))
    trust = _block(code, 'data "aws_iam_policy_document" "budget_action_trust"')
    assert trust.count("statement {") == 1
    assert re.search(r'effect\s*=\s*"Allow"', trust)
    assert re.search(r'^\s*actions\s*=\s*\["sts:AssumeRole"\]$', trust, re.MULTILINE)
    # The Budgets service only: no person, account or other service.
    assert trust.count("principals {") == 1
    assert re.search(r'type\s*=\s*"Service"', trust)
    assert re.search(r'identifiers\s*=\s*\["budgets\.amazonaws\.com"\]', trust)

    # And only when Budgets is acting for this account, not for another customer's.
    conditions = _blocks(trust, "condition")
    assert len(conditions) == trust.count("condition {") == 2
    checked = {}
    for condition in conditions:
        test = re.search(r'test\s*=\s*"(\w+)"', condition).group(1)
        variable = re.search(r'variable\s*=\s*"([^"]+)"', condition).group(1)
        checked[variable] = (test, re.search(r"values\s*=\s*\[(.+)\]", condition).group(1))
    account = "data.aws_caller_identity.current.account_id"
    assert checked == {
        "aws:SourceAccount": ("StringEquals", account),
        # The form AWS's Budgets guide gives. Built when Terraform runs, so neither the
        # account ID nor a whole ARN is written here.
        "aws:SourceArn": (
            "ArnLike",
            '"arn:${data.aws_partition.current.partition}:budgets::${' + account + '}:budget/*"',
        ),
    }
    assert 'data "aws_partition" "current" {}' in code

    role = _block(code, 'resource "aws_iam_role" "budget_action"')
    assert re.search(r'^\s*name\s*=\s*"backtrack-budget-action"$', role, re.MULTILINE)
    assert re.search(
        r"assume_role_policy\s*=\s*data\.aws_iam_policy_document\.budget_action_trust\.json$",
        role,
        re.MULTILINE,
    )
    assert re.search(r"^\s*max_session_duration\s*=\s*3600$", role, re.MULTILINE)
    # Its description names the sync's two roles. Unlike a managed policy's, a role's
    # description can be edited in place. It is left as it was when the upload role
    # joined the list (ADR 0028), so that change touches the action and the Budgets
    # role's policy and nothing else. What the role may touch is its policy, not this
    # line: test_budgets_role_can_only_attach_or_detach_the_stop_policy_on_the_three_roles.
    assert (
        'description        = "AWS Budgets uses this to attach or detach backtrack-sync-stop '
        'on backtrack-sync-function and backtrack-sync-schedule. Nothing else."'
    ) in role


def test_budgets_role_can_only_attach_or_detach_the_stop_policy_on_the_three_roles():
    code = _code(_read("budget_action.tf"))
    attach = _block(code, 'data "aws_iam_policy_document" "budget_action_attach"')
    assert attach.count("statement {") == 1
    assert re.search(r'effect\s*=\s*"Allow"', attach)
    assert re.search(
        r'^\s*actions\s*=\s*\["iam:AttachRolePolicy", "iam:DetachRolePolicy"\]$',
        attach,
        re.MULTILINE,
    )
    # Three roles and no other: the Lambda function's, the one the schedule starts the
    # function with, and the laptop's upload role (ADR 0028). Attaching a policy to any
    # role would be a route to full admin.
    # They reach this module as a list: the ARN of each role in it, and nothing added.
    resources = re.search(r"^\s*resources\s*=\s*\[(.+)\]$", attach, re.MULTILINE).group(1)
    assert resources == "for role in var.roles_to_stop : role.arn"
    assert _roles_to_stop("arn") == [
        "aws_iam_role.sync_function.arn",
        "aws_iam_role.sync_schedule.arn",
        "aws_iam_role.upload.arn",
    ]
    # And one policy: it can't attach AdministratorAccess to any of them.
    assert attach.count("condition {") == 1
    assert re.search(r'test\s*=\s*"ArnEquals"', attach)
    assert re.search(r'variable\s*=\s*"iam:PolicyARN"', attach)
    assert re.search(r"^\s*values\s*=\s*\[aws_iam_policy\.sync_stop\.arn\]$", attach, re.MULTILINE)

    inline = _block(code, 'resource "aws_iam_role_policy" "budget_action"')
    assert re.search(r"role\s*=\s*aws_iam_role\.budget_action\.id$", inline, re.MULTILINE)
    assert re.search(
        r"policy\s*=\s*data\.aws_iam_policy_document\.budget_action_attach\.json$",
        inline,
        re.MULTILINE,
    )
    # No IAM action anywhere in the module but these two.
    assert sorted(set(re.findall(r'"(iam:\w+)"', _all_terraform()))) == [
        "iam:AttachRolePolicy",
        "iam:DetachRolePolicy",
        "iam:PolicyARN",
    ]


def test_budget_action_blocks_the_sync_by_itself_once_the_budget_is_spent():
    code = _code(_read("budget_action.tf"))
    action = _resource(code, "aws_budgets_budget_action")
    assert re.search(r"budget_name\s*=\s*aws_budgets_budget\.monthly\.name$", action, re.MULTILINE)
    assert re.search(r'action_type\s*=\s*"APPLY_IAM_POLICY"', action)
    # No one has to approve it: an email at 3am shouldn't wait for me.
    assert re.search(r'approval_model\s*=\s*"AUTOMATIC"', action)
    # Money actually spent, not a forecast, and all of the budget (ADR 0005).
    assert re.search(r'notification_type\s*=\s*"ACTUAL"', action)
    assert re.search(r'action_threshold_type\s*=\s*"PERCENTAGE"', action)
    assert re.search(r"^\s*action_threshold_value\s*=\s*100$", action, re.MULTILINE)
    assert re.search(
        r"execution_role_arn\s*=\s*aws_iam_role\.budget_action\.arn$", action, re.MULTILINE
    )

    # The stop policy, on three roles and nothing else. Two are the sync's: the Lambda
    # function's, and the one the schedule starts the function with (ADR 0016). With the
    # second one blocked the schedule can't start the function, so the runs stop at the
    # source instead of each one failing and setting off the alarm. The third is the
    # laptop's upload role (ADR 0028), so a spent budget stops an export upload too.
    assert action.count("iam_action_definition {") == 1
    assert re.search(r"policy_arn\s*=\s*aws_iam_policy\.sync_stop\.arn$", action, re.MULTILINE)
    # They reach this module as a list: the name of each role in it, and nothing added.
    roles = re.search(r"^\s*roles\s*=\s*\[(.+)\]$", action, re.MULTILINE).group(1)
    assert roles == "for role in var.roles_to_stop : role.name"
    assert _roles_to_stop("name") == [
        "aws_iam_role.sync_function.name",
        "aws_iam_role.sync_schedule.name",
        "aws_iam_role.upload.name",
    ]
    # The same three, in the same order, that the Budgets role is allowed to touch.
    attach = _block(code, 'data "aws_iam_policy_document" "budget_action_attach"')
    allowed = re.search(r"^\s*resources\s*=\s*\[(.+)\]$", attach, re.MULTILINE).group(1)
    assert allowed.replace(".arn", ".name") == roles
    # Still one action and one managed policy in the whole module (_resource counts them).
    _resource(code, "aws_iam_policy")
    for other in ("users", "groups", "scp_action_definition", "ssm_action_definition"):
        assert other not in action, other

    assert action.count("subscriber {") == 1
    assert re.search(r"address\s*=\s*var\.alert_email$", action, re.MULTILINE)
    assert _module_call("cost")["alert_email"] == "var.alert_email"
    assert re.search(r'subscription_type\s*=\s*"EMAIL"', action)
    # The Budgets role must be able to attach the policy before the action exists.
    assert re.search(r"depends_on\s*=\s*\[aws_iam_role_policy\.budget_action\]", action)
    # The budget's own file says where its action lives, not that it is still to come.
    assert "is in\n# budget_action.tf." in _read("cost.tf")


def test_read_role_trusts_only_the_role_the_laptop_signs_in_to():
    code = _code(_read("read_role.tf"))
    # Named once and used once, so who may read doesn't depend on who runs Terraform.
    assert re.search(
        r'^\s*laptop_sign_in_role\s*=\s*"managed/AccountFullAccessRole"$', code, re.MULTILINE
    )
    assert code.count("laptop_sign_in_role") == 2
    # Nothing looks the caller up: applying as someone else must not change who is trusted.
    assert "aws_iam_session_context" not in _all_terraform()

    trust = _block(code, 'data "aws_iam_policy_document" "read_trust"')
    assert trust.count("statement {") == 1
    assert re.search(r'effect\s*=\s*"Allow"', trust)
    assert re.search(r'^\s*actions\s*=\s*\["sts:AssumeRole"\]$', trust, re.MULTILINE)
    # That one role: not the whole account, not a service, not GitHub. The ARN is built
    # when Terraform runs, so neither the account ID nor a whole ARN is written here.
    assert trust.count("principals {") == 1
    assert re.search(r'type\s*=\s*"AWS"', trust)
    identifiers = re.search(r"^\s*identifiers\s*=\s*\[(.+)\]$", trust, re.MULTILINE).group(1)
    assert identifiers == (
        '"arn:${data.aws_partition.current.partition}:iam::'
        "${data.aws_caller_identity.current.account_id}"
        ':role/${local.laptop_sign_in_role}"'
    )
    assert "condition {" not in trust

    role = _block(code, 'resource "aws_iam_role" "read"')
    assert re.search(r'^\s*name\s*=\s*"backtrack-read"$', role, re.MULTILINE)
    assert re.search(
        r"assume_role_policy\s*=\s*data\.aws_iam_policy_document\.read_trust\.json$",
        role,
        re.MULTILINE,
    )
    assert re.search(r"^\s*max_session_duration\s*=\s*3600$", role, re.MULTILINE)


def test_read_role_can_only_list_the_bucket_and_read_its_objects():
    code = _code(_read("read_role.tf"))
    document = _block(code, 'data "aws_iam_policy_document" "read_only"')
    statements = _blocks(document, "statement")
    assert len(statements) == document.count("statement {") == 2
    grants = {}
    for statement in statements:
        assert re.search(r'effect\s*=\s*"Allow"', statement)
        assert "condition {" not in statement
        actions = re.search(r"^\s*actions\s*=\s*\[(.+)\]$", statement, re.MULTILINE).group(1)
        grants[actions] = re.search(
            r"^\s*resources\s*=\s*\[(.+)\]$", statement, re.MULTILINE
        ).group(1)
    # Listing is asked of the bucket, reading of the objects in it. Nothing writes or deletes.
    assert grants == {
        '"s3:ListBucket"': "aws_s3_bucket.raw.arn",
        '"s3:GetObject"': '"${aws_s3_bucket.raw.arn}/*"',
    }

    inline = _block(code, 'resource "aws_iam_role_policy" "read_only"')
    assert re.search(r"role\s*=\s*aws_iam_role\.read\.id$", inline, re.MULTILINE)
    assert re.search(
        r"policy\s*=\s*data\.aws_iam_policy_document\.read_only\.json$", inline, re.MULTILINE
    )
    # The only * in the file is "every object in the bucket".
    assert code.count("*") == 1
    # Every S3 action or condition key named anywhere in the modules. Only the sync's role
    # and the laptop's upload role can write, each only a name that is free, and nothing
    # can delete. `s3:*` is the bucket policy's Deny.
    assert sorted(set(re.findall(r'"(s3:[\w*-]+)"', _all_terraform()))) == [
        "s3:*",
        "s3:GetObject",
        "s3:ListBucket",
        "s3:PutObject",
        "s3:if-none-match",
    ]


def _export_upload_document():
    """The one policy document in upload_role.tf: what the upload role may do."""
    return _block(_code(_read("upload_role.tf")), 'data "aws_iam_policy_document" "export_upload"')


def _conditions(document):
    """Every `condition` block of a policy document, each with its spacing evened out."""
    return [" ".join(block.split()) for block in _blocks(document, "condition")]


def test_upload_role_can_only_add_files_under_the_export_prefix():
    # Decision 2 (ADR 0028): the laptop switches into a role of its own for the export's
    # upload. One statement, one action, one prefix. It can't read, list, delete or write
    # anywhere else in the bucket.
    upload = _export_upload_document()
    assert upload.count("statement {") == 1
    assert re.findall(r'^\s*sid\s*=\s*"(\w+)"$', upload, re.MULTILINE) == ["AddNewExportFilesOnly"]
    assert re.findall(r'^\s*effect\s*=\s*"(\w+)"$', upload, re.MULTILINE) == ["Allow"]
    assert re.findall(r"^\s*actions\s*=\s*\[(.+)\]$", upload, re.MULTILINE) == ['"s3:PutObject"']
    # The export's prefix under the raw zone's bucket. Not the bucket itself, not all of
    # raw/, where the sync's files are, and not every object.
    (resources,) = re.findall(r"^\s*resources\s*=\s*\[(.+)\]$", upload, re.MULTILINE)
    assert resources == '"${aws_s3_bucket.raw.arn}/raw/spotify_export/*"'
    for wider in (
        "aws_s3_bucket.raw.arn]",
        '"${aws_s3_bucket.raw.arn}/*"',
        '"${aws_s3_bucket.raw.arn}/raw/*"',
        '"*"',
    ):
        assert wider not in upload, wider

    # The file names nothing else the role could do: its one action, the header's
    # condition key, and one wildcard, the end of the export prefix.
    code = _code(_read("upload_role.tf"))
    assert sorted(re.findall(r'"(\w+:[\w*-]+)"', code)) == ["s3:PutObject", "s3:if-none-match"]
    assert code.count("*") == 1
    assert code.count('data "aws_iam_policy_document"') == 1


def test_the_export_prefix_in_terraform_is_the_one_raw_zone_py_gives():
    # The layout lives in ingestion/raw_zone.py, and the uploader builds its keys from
    # it. If the folder were renamed there and not here, every upload would be refused.
    prefix = (raw_zone.S3_ROOT / raw_zone.EXPORT_DIR.parts[0]).as_posix()
    assert prefix == "raw/spotify_export"
    (resources,) = re.findall(
        r"^\s*resources\s*=\s*\[(.+)\]$", _export_upload_document(), re.MULTILINE
    )
    assert resources == '"${aws_s3_bucket.raw.arn}/' + prefix + '/*"'

    # Every key the layout gives an export file is under the prefix, whatever the
    # delivery date and the file's name. No key of the sync's is.
    inside = prefix + "/"
    for delivered, name in ((date(2031, 2, 3), "NAME.json"), (date(1999, 12, 31), "a b.json")):
        key = raw_zone.export_path(raw_zone.S3_ROOT, delivered, name).as_posix()
        assert key.startswith(inside), key
    fetched = datetime(2031, 2, 3, 4, 5, 6, tzinfo=UTC)
    for key in (
        raw_zone.raw_path(raw_zone.S3_ROOT, fetched),
        raw_zone.playlist_path(raw_zone.S3_ROOT, fetched, "PLAYLIST"),
    ):
        assert not key.as_posix().startswith(inside), key
    # The prefix ends at a folder: the slash comes before the wildcard, so a folder
    # whose name only starts the same way is outside it.
    assert resources.endswith('/spotify_export/*"')


def test_upload_role_must_send_if_none_match_exactly_as_the_syncs_role_must():
    # Write-once (ADR 0012): the upload has to say "only if this name is free", so S3
    # refuses a name that is taken and no object is ever overwritten. An upload without
    # the header is not allowed at all.
    upload = _export_upload_document()
    sync = _block(_code(_read("sync_function.tf")), 'data "aws_iam_policy_document" "sync_upload"')
    assert upload.count("condition {") == sync.count("condition {") == 1
    assert _conditions(upload) == ['test = "Null" variable = "s3:if-none-match" values = ["false"]']
    # The same condition, written the same way, as the role that has uploaded every play.
    assert _conditions(upload) == _conditions(sync)
    # And it is on the only statement there is: nothing is allowed without it.
    assert upload.count("statement {") == 1
    assert upload.index("statement {") < upload.index("condition {")


def test_upload_role_is_reached_the_same_way_as_the_read_role_and_no_other():
    code = _code(_read("upload_role.tf"))
    role = _block(code, 'resource "aws_iam_role" "upload"')
    assert re.search(r'^\s*name\s*=\s*"backtrack-upload"$', role, re.MULTILINE)
    assert re.search(r'^\s*description\s*=\s*"[^"]+"$', role, re.MULTILINE)
    assert re.search(r"^\s*max_session_duration\s*=\s*3600$", role, re.MULTILINE)
    assert _settings(role) == [
        "assume_role_policy",
        "description",
        "max_session_duration",
        "name",
    ]
    # Who may become it: the read role's own trust document, not a copy of it, so the
    # two rules can't drift apart. That document names the one role `aws login` signs in
    # to (test_read_role_trusts_only_the_role_the_laptop_signs_in_to).
    read = _block(_code(_read("read_role.tf")), 'resource "aws_iam_role" "read"')
    trusted = [
        re.findall(r"^\s*assume_role_policy\s*=\s*(.+)$", block, re.MULTILINE)
        for block in (role, read)
    ]
    assert trusted == [["data.aws_iam_policy_document.read_trust.json"]] * 2
    # The file has no trust rule of its own to widen: no principal and no STS action.
    for own in ("principals", "identifiers", "sts:", "laptop_sign_in_role"):
        assert own not in code, own

    # The role is given the export's document, by one inline policy, and nothing else.
    inline = _block(code, 'resource "aws_iam_role_policy" "export_upload"')
    assert re.search(r'^\s*name\s*=\s*"add-new-export-files"$', inline, re.MULTILINE)
    assert re.search(r"^\s*role\s*=\s*aws_iam_role\.upload\.id$", inline, re.MULTILINE)
    assert re.search(
        r"^\s*policy\s*=\s*data\.aws_iam_policy_document\.export_upload\.json$",
        inline,
        re.MULTILINE,
    )
    assert _managed(code) == ["aws_iam_role.upload", "aws_iam_role_policy.export_upload"]


def test_every_inline_policy_goes_to_its_own_role_so_the_read_and_sync_roles_gain_nothing():
    # The option not picked was one more permission on backtrack-read (ADR 0028). Each
    # inline policy, with the role it is on and the document it carries: the read role
    # still has its one, the function's role its three and the schedule's its one.
    everything = _all_terraform()
    names = re.findall(r'^resource "aws_iam_role_policy" "(\w+)"', everything, re.MULTILINE)
    given = {}
    for name in names:
        inline = _block(everything, f'resource "aws_iam_role_policy" "{name}"')
        (role,) = re.findall(r"^\s*role\s*=\s*aws_iam_role\.(\w+)\.id$", inline, re.MULTILINE)
        (document,) = re.findall(
            r"^\s*policy\s*=\s*data\.aws_iam_policy_document\.(\w+)\.json$", inline, re.MULTILINE
        )
        given[name] = (role, document)
    assert given == {
        "budget_action": ("budget_action", "budget_action_attach"),
        "export_upload": ("upload", "export_upload"),
        "read_only": ("read", "read_only"),
        "sync_function_logs": ("sync_function", "sync_function_logs"),
        "sync_function_parameters": ("sync_function", "sync_function_parameters"),
        "sync_function_upload": ("sync_function", "sync_upload"),
        "sync_schedule_invoke": ("sync_schedule", "sync_schedule_invoke"),
    }
    # The export's document is used once, by the upload role's policy.
    assert everything.count("data.aws_iam_policy_document.export_upload.json") == 1
    # The upload role is named in its own file and where the module hands it out, and
    # nowhere in the sync or cost modules. The export prefix is written in one place.
    for path in _terraform_files():
        code = _code(path.read_text(encoding="utf-8"))
        where = str(path.relative_to(INFRA))
        named = "aws_iam_role.upload" in code
        assert named == (
            where in ("modules/raw_zone/upload_role.tf", "modules/raw_zone/outputs.tf")
        ), where
        assert ("spotify_export" in code) == (where == "modules/raw_zone/upload_role.tf"), where


def test_one_block_makes_the_four_parameters_the_handler_reads_as_secure_strings():
    code = _code(_read("sync_secrets.tf"))
    parameter = _resource(code, "aws_ssm_parameter")
    # One block, looped over a fixed list of names, one name to a line.
    listed = re.search(
        r"^\s*for_each\s*=\s*toset\(\[\n(.*?)^\s*\]\)$", parameter, re.MULTILINE | re.DOTALL
    ).group(1)
    leaves = re.findall(r'^\s*"(\w+)",$', listed, re.MULTILINE)
    assert len(leaves) == len(listed.splitlines()), "every line of the list is one plain name"
    # The names are the handler's own, so renaming one there fails here.
    assert sorted(leaves) == sorted(lambda_handler.PARAMETERS)
    assert len(leaves) == 4
    # Under the prefix the function is told to look in.
    assert re.search(r'^\s*name\s*=\s*"/backtrack/sync/\$\{each\.key\}"$', parameter, re.MULTILINE)
    # Encrypted at rest, and only handed back to a caller who asks for it decrypted.
    assert re.search(r'^\s*type\s*=\s*"SecureString"$', parameter, re.MULTILINE)
    # Made here and named once more, where the function's role is allowed to read them.
    # Nothing in the module reads a parameter back: a data source would copy the real
    # value into the state file.
    assert _all_terraform().count("aws_ssm_parameter") == 2


def test_parameters_get_a_write_only_placeholder_that_terraform_sends_once():
    parameter = _resource(_code(_read("sync_secrets.tf")), "aws_ssm_parameter")
    everything = _all_terraform()
    # Write-only: Terraform sends the value to AWS and never saves it in the state file.
    assert re.search(r'^\s*value_wo\s*=\s*"placeholder"$', parameter, re.MULTILINE)
    # Terraform sends it again only when this number changes, and that would put the
    # placeholder back over the real value. So it stays 1.
    assert re.search(r"^\s*value_wo_version\s*=\s*1$", parameter, re.MULTILINE)
    # The two arguments that do keep the value in the state file.
    assert not re.search(r"^\s*value\s*=", parameter, re.MULTILINE)
    assert "insecure_value" not in everything
    # No key is named, so AWS's own free key for Parameter Store encrypts them.
    assert "key_id" not in everything
    assert "aws_kms" not in everything


def test_a_description_typed_in_the_console_never_makes_terraform_touch_a_parameter():
    # The console's edit form has a description box beside the value. Without this,
    # a description typed there makes Terraform plan an update to remove it, and an
    # update re-sends the parameter with no value to send: the real one is not in the
    # state file. Seen on 2026-12-11, after the heartbeat URL was pasted in.
    parameter = _resource(_code(_read("sync_secrets.tf")), "aws_ssm_parameter")
    (lifecycle,) = _blocks(parameter, "lifecycle")
    assert lifecycle.split() == ["ignore_changes", "=", "[description]"]
    # And the block sets no description of its own to fight over.
    assert not re.search(r"^  description\s*=", parameter, re.MULTILINE)


def test_function_log_group_has_lambdas_default_name_and_keeps_logs_30_days():
    group = _resource(_code(_read("sync_function.tf")), "aws_cloudwatch_log_group")
    # The name Lambda would pick for a function called backtrack-sync. Terraform makes
    # the group first, so the 30 days apply from the first line written.
    assert re.search(r'^\s*name\s*=\s*"/aws/lambda/backtrack-sync"$', group, re.MULTILINE)
    assert re.search(r"^\s*retention_in_days\s*=\s*30$", group, re.MULTILINE)


def test_function_role_trusts_only_the_lambda_service():
    code = _code(_read("sync_function.tf"))
    trust = _block(code, 'data "aws_iam_policy_document" "sync_function_trust"')
    assert trust.count("statement {") == 1
    assert re.search(r'effect\s*=\s*"Allow"', trust)
    assert re.search(r'^\s*actions\s*=\s*\["sts:AssumeRole"\]$', trust, re.MULTILINE)
    # The Lambda service only: no person, account, other service or GitHub.
    assert trust.count("principals {") == 1
    assert re.search(r'type\s*=\s*"Service"', trust)
    assert re.search(r'^\s*identifiers\s*=\s*\["lambda\.amazonaws\.com"\]$', trust, re.MULTILINE)
    # No condition: Lambda's guide documents none for a function's own role.
    assert "condition {" not in trust

    role = _block(code, 'resource "aws_iam_role" "sync_function"')
    assert re.search(r'^\s*name\s*=\s*"backtrack-sync-function"$', role, re.MULTILINE)
    assert re.search(r'^\s*description\s*=\s*"[^"]+"$', role, re.MULTILINE)
    assert re.search(
        r"assume_role_policy\s*=\s*data\.aws_iam_policy_document\.sync_function_trust\.json$",
        role,
        re.MULTILINE,
    )
    assert re.search(r"^\s*max_session_duration\s*=\s*3600$", role, re.MULTILINE)


def _function_role_policy(code, block, name, document):
    """Check one of the function role's inline policies: its name, its role, its document."""
    inline = _block(code, f'resource "aws_iam_role_policy" "{block}"')
    assert re.search(rf'^\s*name\s*=\s*"{name}"$', inline, re.MULTILINE)
    assert re.search(r"^\s*role\s*=\s*aws_iam_role\.sync_function\.id$", inline, re.MULTILINE)
    assert re.search(
        rf"^\s*policy\s*=\s*data\.aws_iam_policy_document\.{document}\.json$",
        inline,
        re.MULTILINE,
    )


def test_function_role_can_only_add_files_under_raw_whose_name_is_free():
    # The document was written for the workflow's role, and the function's role used the
    # same one. The clean-up removed the workflow's role and moved the document here, beside
    # the one role that still uses it, with its statement as it was.
    code = _code(_read("sync_function.tf"))
    upload = _block(code, 'data "aws_iam_policy_document" "sync_upload"')
    assert upload.count("statement {") == 1
    assert re.search(r'sid\s*=\s*"AddNewRawFilesOnly"', upload)
    assert re.search(r'effect\s*=\s*"Allow"', upload)
    # One action. No read, list or delete.
    assert re.search(r'^\s*actions\s*=\s*\["s3:PutObject"\]$', upload, re.MULTILINE)
    assert re.search(
        r'^\s*resources\s*=\s*\["\$\{var\.raw_bucket_arn\}/raw/\*"\]$', upload, re.MULTILINE
    )
    # The bucket is the raw zone's: its module hands the ARN out and main.tf passes it in.
    assert _module_call("sync")["raw_bucket_arn"] == "module.raw_zone.bucket_arn"
    assert _handed_out("raw_zone", "bucket_arn") == "aws_s3_bucket.raw.arn"
    # The upload must carry If-None-Match, so S3 refuses a name that is taken.
    assert upload.count("condition {") == 1
    assert re.search(r'test\s*=\s*"Null"', upload)
    assert re.search(r'variable\s*=\s*"s3:if-none-match"', upload)
    assert re.search(r'values\s*=\s*\["false"\]', upload)

    # The function's role is given that document, and nothing else is.
    _function_role_policy(code, "sync_function_upload", "add-new-raw-files", "sync_upload")
    everything = _all_terraform()
    assert everything.count("data.aws_iam_policy_document.sync_upload.json") == 1
    assert everything.count('data "aws_iam_policy_document" "sync_upload"') == 1
    # Two places in all the modules allow a write to the bucket: this one, and the
    # laptop's upload role, on the export's prefix only (ADR 0028). Both are an Allow of
    # the one action, and neither works without the header
    # (test_upload_role_must_send_if_none_match_exactly_as_the_syncs_role_must).
    assert everything.count('"s3:PutObject"') == 2
    assert everything.count('actions   = ["s3:PutObject"]') == 2
    assert everything.count('variable = "s3:if-none-match"') == 2
    # Every inline policy Terraform gives a role: the Budgets role's, the laptop's
    # upload role's and read-only role's, the function's three and the schedule's. The
    # workflow role's own went with the role.
    inline = re.findall(r'^resource "aws_iam_role_policy" "(\w+)"', everything, re.MULTILINE)
    assert sorted(inline) == [
        "budget_action",
        "export_upload",
        "read_only",
        "sync_function_logs",
        "sync_function_parameters",
        "sync_function_upload",
        "sync_schedule_invoke",
    ]
    assert "aws_iam_role_policy_attachment" not in everything
    assert "aws_iam_policy_attachment" not in everything


def test_function_role_can_only_write_to_the_streams_of_its_own_log_group():
    code = _code(_read("sync_function.tf"))
    logs = _block(code, 'data "aws_iam_policy_document" "sync_function_logs"')
    assert logs.count("statement {") == 1
    assert re.search(r'effect\s*=\s*"Allow"', logs)
    assert re.search(
        r'^\s*actions\s*=\s*\["logs:CreateLogStream", "logs:PutLogEvents"\]$', logs, re.MULTILINE
    )
    # The streams inside this one log group. The ARN is the group's own attribute.
    assert re.search(
        r'^\s*resources\s*=\s*\["\$\{aws_cloudwatch_log_group\.sync\.arn\}:\*"\]$',
        logs,
        re.MULTILINE,
    )
    assert "condition {" not in logs
    _function_role_policy(code, "sync_function_logs", "write-own-logs", "sync_function_logs")

    # No other logs action anywhere in the module. Above all not logs:CreateLogGroup:
    # a group Lambda made for itself would keep its logs for ever.
    everything = _all_terraform()
    assert sorted(set(re.findall(r'"(logs:\w+)"', everything))) == [
        "logs:CreateLogStream",
        "logs:PutLogEvents",
    ]
    assert everything.count("logs:") == 2
    # One of the file's two wildcards is "every stream in the log group". The other is
    # the end of the raw/ prefix in the upload document, which has its own test.
    assert logs.count("*") == 1
    assert code.count("*") == 2


def test_function_role_can_only_read_its_own_four_parameters():
    code = _code(_read("sync_function.tf"))
    read = _block(code, 'data "aws_iam_policy_document" "sync_function_parameters"')
    assert read.count("statement {") == 1
    assert re.search(r'effect\s*=\s*"Allow"', read)
    # The one call the handler makes. Not GetParameter, GetParametersByPath or a write.
    assert re.search(r'^\s*actions\s*=\s*\["ssm:GetParameters"\]$', read, re.MULTILINE)
    # Each parameter's own ARN, taken from the block that makes them. No wildcard, so a
    # fifth parameter under the same prefix is not readable.
    assert re.search(
        r"^\s*resources\s*=\s*\[for parameter in aws_ssm_parameter\.sync : parameter\.arn\]$",
        read,
        re.MULTILINE,
    )
    assert "*" not in read
    assert "condition {" not in read
    _function_role_policy(
        code, "sync_function_parameters", "read-own-parameters", "sync_function_parameters"
    )

    # No other Parameter Store action anywhere in the module, and no KMS action at all.
    everything = _all_terraform()
    assert sorted(set(re.findall(r'"(ssm:\w+)"', everything))) == ["ssm:GetParameters"]
    assert everything.count("ssm:") == 1
    assert "kms:" not in everything


ZIP = '"../build/sync.zip"'


def _function():
    return _resource(_code(_read("sync_function.tf")), "aws_lambda_function")


def test_function_runs_the_handler_from_the_zip_that_make_package_builds():
    function = _function()
    assert re.search(r'^\s*function_name\s*=\s*"backtrack-sync"$', function, re.MULTILINE)
    assert re.search(r"^\s*role\s*=\s*aws_iam_role\.sync_function\.arn$", function, re.MULTILINE)
    # The entry point, spelled the way Lambda wants it: module path, then the function.
    entry = f"{lambda_handler.__name__}.{lambda_handler.handler.__name__}"
    assert entry == "ingestion.lambda_handler.handler"
    assert re.search(rf'^\s*handler\s*=\s*"{re.escape(entry)}"$', function, re.MULTILINE)

    # The Python and the chip `make package` fetches the packages for.
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    python = re.search(r"^LAMBDA_PYTHON := (\S+)$", makefile, re.MULTILINE).group(1)
    assert re.search(rf'^\s*runtime\s*=\s*"python{re.escape(python)}"$', function, re.MULTILINE)
    assert re.search(r'^\s*runtime\s*=\s*"python3\.12"$', function, re.MULTILINE)
    assert re.search(r"^LAMBDA_PLATFORM := aarch64-", makefile, re.MULTILINE)
    assert re.search(r'^\s*architectures\s*=\s*\["arm64"\]$', function, re.MULTILINE)

    # The zip `make package` writes, as seen from infra/. Not an image, a bucket or layers.
    assert "build/sync.zip" in makefile
    assert re.search(rf"^\s*filename\s*=\s*{re.escape(ZIP)}$", function, re.MULTILINE)
    for other in ("image_uri", "s3_key", "layers", "package_type"):
        assert other not in function, other


def test_function_gets_256_mb_and_fifteen_minutes_and_stays_out_of_any_vpc():
    function = _function()
    assert re.search(r"^\s*memory_size\s*=\s*256$", function, re.MULTILINE)
    # Fifteen minutes, the most Lambda allows. The test below proves the sync's worst
    # case fits inside it.
    assert re.search(r"^\s*timeout\s*=\s*900$", function, re.MULTILINE)
    # In a VPC it would need a paid gateway to reach Spotify at all.
    assert "vpc_config" not in _all_terraform()


def _sync_worst_case_seconds():
    """How long one sync can take when every request and upload uses every retry."""
    sync = sync_recently_played
    one_request = (sync.MAX_RETRIES + 1) * sync.TIMEOUT_SECONDS + sum(sync.WAITS)
    one_upload = sync.S3_ATTEMPTS * (sync.S3_CONNECT_SECONDS + sync.S3_READ_SECONDS)
    plays = 2 * one_request + one_upload  # the token, the plays, their upload
    playlists = sync.PLAYLIST_SECONDS + one_request + one_upload  # the budget, then one overrun
    return plays + playlists


def test_the_syncs_worst_case_fits_inside_the_lambda_functions_fifteen_minutes():
    # Lambda cuts a run off at the function's timeout, and a sync must not be cut off
    # while it could still succeed. The limit is read from the Terraform that sets it.
    (timeout,) = re.findall(r"^\s*timeout\s*=\s*(\d+)$", _function(), re.MULTILINE)
    assert int(timeout) == 15 * 60

    # Around the sync, the handler reads its parameters first and sends the heartbeat last.
    settings = lambda_handler.SSM_ATTEMPTS * (
        lambda_handler.SSM_CONNECT_SECONDS + lambda_handler.SSM_READ_SECONDS
    )
    heartbeat = (
        lambda_handler.PING_ATTEMPTS * lambda_handler.PING_TIMEOUT_SECONDS
        + (lambda_handler.PING_ATTEMPTS - 1) * lambda_handler.PING_WAIT_SECONDS
    )
    worst = settings + _sync_worst_case_seconds() + heartbeat
    # A minute kept for a cold start and for the short waits boto3 adds between its tries.
    assert worst < int(timeout) - 60
    # And the sum is of real waits: a sync that uses every retry takes minutes, so a
    # constant set to zero by mistake can't make this pass.
    assert _sync_worst_case_seconds() > 5 * 60


def test_function_code_hash_is_read_only_when_the_zip_exists():
    function = _function()
    # Reading the hash of a file that isn't there is an error, and CI validates with no
    # zip. So the file is looked for first, and with no zip there is no hash.
    assert re.search(
        rf"^\s*source_code_hash\s*=\s*fileexists\({re.escape(ZIP)}\) \? "
        rf"filebase64sha256\({re.escape(ZIP)}\) : null$",
        function,
        re.MULTILINE,
    )
    # The same path all three times: the file uploaded is the file hashed.
    assert function.count("sync.zip") == function.count(ZIP) == 3
    assert _all_terraform().count("sync.zip") == 3


def test_function_gets_exactly_three_settings_and_never_the_region():
    function = _function()
    assert function.count("environment {") == function.count("variables = {") == 1
    variables = re.search(
        r"^\s*variables = \{\n(.*?)^\s*\}$", function, re.MULTILINE | re.DOTALL
    ).group(1)
    settings = dict(re.findall(r"^\s*(\w+)\s*=\s*(.+)$", variables, re.MULTILINE))
    assert len(settings) == len(variables.splitlines()), "every line is one setting"
    # Where its parameters live, where to save, and the bucket. No secret is a setting:
    # those are read from Parameter Store on each run.
    assert settings == {
        "PARAMETER_PREFIX": '"/backtrack/sync"',
        "SYNC_TARGET": '"s3"',
        "RAW_BUCKET": "var.raw_bucket_name",
    }
    # That variable is the raw zone bucket's own name: the raw_zone module hands it out
    # and main.tf passes it in.
    assert _module_call("sync")["raw_bucket_name"] == "module.raw_zone.bucket_name"
    assert _handed_out("raw_zone", "bucket_name") == "aws_s3_bucket.raw.bucket"
    assert lambda_handler.PREFIX_SETTING in settings
    # The prefix is the one the parameters are made under.
    assert 'name = "/backtrack/sync/${each.key}"' in _code(_read("sync_secrets.tf"))
    # Lambda sets AWS_REGION itself and refuses a function that tries to.
    assert "AWS_REGION" not in _all_terraform()


def _committed_text():
    """Every file in infra/ that people write, comments included.

    Keyed by its path from infra/: each module has a versions.tf, and the name alone
    would keep only one of them.
    """
    return {
        str(path.relative_to(INFRA)): path.read_text(encoding="utf-8")
        for path in _files_git_would_commit()
        if path.name not in GENERATED
    }


def test_function_logs_to_its_own_log_group_at_lambdas_usual_level():
    function = _function()
    (logging,) = _blocks(function, "logging_config")
    assert function.count("logging_config {") == 1
    # Plain text lines, as Lambda writes them when nothing is set.
    assert re.search(r'^\s*log_format\s*=\s*"Text"$', logging, re.MULTILINE)
    # The group Terraform made, with its 30 days. Its name matches the function's.
    assert re.search(
        r"^\s*log_group\s*=\s*aws_cloudwatch_log_group\.sync\.name$", logging, re.MULTILINE
    )
    name = re.search(r'^\s*function_name\s*=\s*"([\w-]+)"$', function, re.MULTILINE).group(1)
    assert f'name              = "/aws/lambda/{name}"' in _code(_read("sync_function.tf"))

    # Nothing turns the level up. At its most detailed level the requests library logs
    # the path of every URL it fetches, and the heartbeat URL is a secret. The word is
    # kept out of comments too, so a search of infra/ for it finds nothing.
    everything = _all_terraform()
    for setting in ("application_log_level", "system_log_level", "LOG_LEVEL"):
        assert setting not in everything, setting
    for name, text in _committed_text().items():
        assert "debug" not in text.lower(), name


def test_function_sets_no_concurrency_cap_until_the_accounts_limit_allows_one():
    # AWS refuses a reserved concurrency unless 100 stay unreserved, and this account's
    # limit is below that, so the apply would fail. A later change adds the cap, with
    # its own test. Comments included, so a search of infra/ for the argument finds nothing.
    for name, text in _committed_text().items():
        assert "reserved_concurrent_executions" not in text, name
    assert "provisioned_concurrency" not in _all_terraform()


def _settings(block):
    """The names set directly in a block: its arguments and its nested blocks."""
    return sorted(re.findall(r"^  (\w+)\s*(?:=|\{)", block, re.MULTILINE))


def test_function_its_role_and_its_parameters_set_nothing_beyond_what_is_listed_here():
    # The tests above pin the values that matter. These lists pin the rest by leaving it
    # out: a tag, a tracing mode, a second key, a paid tier or a permissions boundary
    # would each be a new decision, and has to be added here on purpose.
    assert _settings(_function()) == [
        "architectures",
        "description",
        "environment",
        "filename",
        "function_name",
        "handler",
        "logging_config",
        "memory_size",
        "role",
        "runtime",
        "source_code_hash",
        "timeout",
    ]
    parameter = _resource(_code(_read("sync_secrets.tf")), "aws_ssm_parameter")
    assert _settings(parameter) == [
        "for_each",
        "lifecycle",
        "name",
        "type",
        "value_wo",
        "value_wo_version",
    ]
    role = _block(_code(_read("sync_function.tf")), 'resource "aws_iam_role" "sync_function"')
    assert _settings(role) == [
        "assume_role_policy",
        "description",
        "max_session_duration",
        "name",
    ]


def test_the_function_has_no_url_alias_layer_or_extra_permission():
    # Two Lambda resources and no other kind. A function URL would be a public address
    # that starts the sync, and a permission would let something else invoke it. The
    # schedule needs neither: Scheduler starts the function as its own role, and that
    # role's policy is what allows the call (sync_schedule.tf). A permission on the
    # function would be a second way in.
    everything = _all_terraform()
    kinds = re.findall(r'^resource "(aws_lambda_\w+)"', everything, re.MULTILINE)
    assert sorted(kinds) == ["aws_lambda_function", "aws_lambda_function_event_invoke_config"]
    for other in ("aws_lambda_permission", "aws_lambda_function_url", "aws_lambda_alias"):
        assert other not in everything, other


def test_a_failed_run_is_not_retried_and_an_event_older_than_the_timeout_is_dropped():
    code = _code(_read("sync_function.tf"))
    config = _resource(code, "aws_lambda_function_event_invoke_config")
    assert re.search(
        r"^\s*function_name\s*=\s*aws_lambda_function\.sync\.function_name$", config, re.MULTILINE
    )
    # A retry would repeat what the sync just tried, and the next run is 30 minutes away.
    assert re.search(r"^\s*maximum_retry_attempts\s*=\s*0$", config, re.MULTILINE)
    # A run that could not start within the function's own timeout is dropped, so it
    # can't land on top of the next one.
    age = re.search(r"^\s*maximum_event_age_in_seconds\s*=\s*(\d+)$", config, re.MULTILINE)
    timeout = re.search(r"^\s*timeout\s*=\s*(\d+)$", _function(), re.MULTILINE)
    assert age.group(1) == timeout.group(1) == "900"
    # The whole function, not one version of it, and nowhere to send a failed event.
    for other in ("qualifier", "destination_config"):
        assert other not in config, other


def test_a_run_is_cut_off_before_the_next_one_starts_which_is_what_keeps_runs_from_overlapping():
    # The workflow that ran the sync first had a concurrency group, so two runs could
    # never overlap. Nothing in AWS holds a run back. What keeps two apart now is two
    # numbers: Lambda stops a run at the function's timeout, and that is shorter than
    # the shortest gap between two starts in the schedule.
    (timeout,) = re.findall(r"^\s*timeout\s*=\s*(\d+)$", _function(), re.MULTILINE)
    starts = [hour * 60 + minute for hour, minute in _run_times(_expression(_schedule()))]
    gaps = [later - earlier for earlier, later in zip(starts, starts[1:], strict=False)]
    gaps.append(starts[0] + 24 * 60 - starts[-1])  # the last run of a day to the first of the next
    shortest = min(gaps) * 60
    assert shortest == 30 * 60
    assert int(timeout) < shortest, (
        f"The function's timeout ({timeout} s) must stay shorter than the gap between two "
        f"scheduled starts ({shortest} s): that is all that keeps two runs from overlapping "
        "now that no concurrency group does."
    )
    # A start Scheduler retries can be late by up to its maximum event age. Even that run
    # is cut off by the time the next one is due.
    (late,) = re.findall(
        r"^\s*maximum_event_age_in_seconds\s*=\s*(\d+)$", _target(_schedule()), re.MULTILINE
    )
    assert int(late) + int(timeout) <= shortest, (
        f"A run started {late} s late and cut off after {timeout} s must end by the next "
        f"start, {shortest} s after its own: that is what keeps runs from overlapping."
    )


def _schedule():
    return _resource(_code(_read("sync_schedule.tf")), "aws_scheduler_schedule")


def _target(schedule):
    """The body of the schedule's one `target` block, its nested blocks included.

    `_blocks` stops at the first closing brace, which here is the retry policy's. The
    target's own brace is the first one indented two spaces.
    """
    assert schedule.count("target {") == 1
    return re.search(r"^  target \{\n(.*?)^  \}$", schedule, re.MULTILINE | re.DOTALL).group(1)


def _expression(schedule):
    """The schedule's `schedule_expression`, as written in the Terraform."""
    return re.search(r'^  schedule_expression\s*=\s*"([^"]+)"$', schedule, re.MULTILINE).group(1)


def _run_times(expression):
    """Every time of day a Scheduler `cron(...)` expression runs at, as sorted
    `(hour, minute)` pairs.

    Only the minutes and the hours are worked out, and the other four fields must say
    "every day". A field is `*` or a comma list of numbers and `a-b` ranges, which is
    all this project's schedule has used.
    """
    fields = re.fullmatch(r"cron\((\S+) (\S+) \* \* \? \*\)", expression)
    assert fields, f"{expression}: not a six-field cron that runs every day"

    def expand(field, size):
        if field == "*":
            return set(range(size))
        values = set()
        for part in field.split(","):
            first, _, last = part.partition("-")
            values.update(range(int(first), int(last or first) + 1))
        assert values <= set(range(size)), f"{field}: outside 0 to {size - 1}"
        return values

    minutes, hours = expand(fields.group(1), 60), expand(fields.group(2), 24)
    return sorted((hour, minute) for hour in hours for minute in minutes)


def test_schedule_starts_at_17_and_47_auckland_time_outside_2_to_8_am_with_the_window_off():
    schedule = _schedule()
    assert re.search(r'^  name\s*=\s*"backtrack-sync"$', schedule, re.MULTILINE)
    # Scheduler's cron has six fields where GitHub's has five: minutes, hours, day of
    # month, month, day of week and year. `?` is "no particular day of the week". The
    # hours are 0 to 1 and 8 to 23, so nothing starts from 2 am to 8 am.
    expression = _expression(schedule)
    assert expression == "cron(17,47 0-1,8-23 * * ? *)"
    # The expression ADR 0018 decides, read from it, not typed again. The docs' tests tie
    # that one to ADR 0014's minutes, so all three agree. ADR 0016's expression ran every
    # hour in UTC, and is left as written.
    adr = (ROOT / "docs" / "adr" / "0018-sync-pauses-from-2-to-8-am.md").read_text(
        encoding="utf-8"
    )
    (decided,) = set(re.findall(r"`(cron\([^)]*\))` in `Pacific/Auckland`", adr))
    assert expression == decided
    # The hours are Auckland's, written down, so the quiet hours are 2 am to 8 am on the
    # owner's clock all year. Left out, Scheduler reads the expression as UTC.
    assert re.search(
        r'^  schedule_expression_timezone\s*=\s*"Pacific/Auckland"$', schedule, re.MULTILINE
    )
    # Written down so pausing is a one-word change that Terraform and AWS agree on.
    assert re.search(r'^  state\s*=\s*"ENABLED"$', schedule, re.MULTILINE)
    # At the minute, not somewhere within a window after it.
    (window,) = _blocks(schedule, "flexible_time_window")
    assert window.split() == ["mode", "=", '"OFF"']

    # The function itself, started as the schedule's own role.
    target = _target(schedule)
    assert re.search(r"^    arn\s*=\s*aws_lambda_function\.sync\.arn$", target, re.MULTILINE)
    assert re.search(r"^    role_arn\s*=\s*aws_iam_role\.sync_schedule\.arn$", target, re.MULTILINE)
    # No payload (the handler ignores its event), nowhere to send a failed event, no key
    # to pay for, no start or end date, and the default schedule group.
    for other in (
        "input",
        "dead_letter_config",
        "kms_key_arn",
        "start_date",
        "end_date",
        "group_name",
    ):
        assert other not in schedule, other
    assert "aws_scheduler_schedule_group" not in _all_terraform()


def test_schedule_runs_36_times_a_day_and_never_from_2_am_to_8_am():
    # Worked out from Terraform's expression, not compared with a doc. The test above
    # reads the expression out of ADR 0018, so a typo in the hours that is in both would
    # pass there. It can't pass here.
    runs = _run_times(_expression(_schedule()))
    hours = sorted({hour for hour, _ in runs})
    minutes = sorted({minute for _, minute in runs})
    # 18 hours run and 6 don't: 2, 3, 4, 5, 6 and 7 on the schedule's clock, Auckland's.
    assert len(hours) == 18
    assert sorted(set(range(24)) - set(hours)) == [2, 3, 4, 5, 6, 7]
    # ADR 0014's two minutes, 30 apart in both directions, in every hour that runs.
    assert minutes == [17, 47]
    assert minutes[1] - minutes[0] == minutes[0] + 60 - minutes[1] == 30
    assert runs == [(hour, minute) for hour in hours for minute in minutes]
    # 12 fewer than the 48 of a schedule that never pauses.
    assert len(runs) == 36
    # The last run of the night and the first of the morning: 6 hours 30 minutes apart.
    assert max(run for run in runs if run < (2, 0)) == (1, 47)
    assert min(run for run in runs if run >= (2, 0)) == (8, 17)


def _happens_once(local, zone):
    """Whether a wall-clock time exists exactly once on that day in a time zone.

    `fold` picks between the two readings of a time the clocks pass twice. A time that
    happens twice has a different UTC offset for each. So does a time the clocks skip,
    and that one also comes back from UTC as a different time.
    """
    first, second = local.replace(tzinfo=zone, fold=0), local.replace(tzinfo=zone, fold=1)
    there_and_back = first.astimezone(UTC).astimezone(zone).replace(tzinfo=None)
    return first.utcoffset() == second.utcoffset() and there_and_back == local


def test_no_run_falls_in_an_hour_new_zealands_clocks_change():
    # New Zealand's clocks go forward at 2 am in late September, so that night has no
    # 2:00 to 2:59 am. They go back at 3 am in early April, so that night has it twice.
    # Scheduler skips a run at a time that doesn't exist and runs once at a time that
    # happens twice, so a run in either hour would make one night a year different.
    runs = _run_times(_expression(_schedule()))
    assert not {hour for hour, _ in runs} & {2, 3}

    # The same thing asked of the time zone's own rules, with Python's copy of them: on
    # every day of 2027, every run time exists exactly once.
    auckland = ZoneInfo("Pacific/Auckland")
    days = [date(2027, 1, 1) + timedelta(days=n) for n in range(365)]
    assert days[-1] == date(2027, 12, 31)
    for day in days:
        for hour, minute in runs:
            local = datetime(day.year, day.month, day.day, hour, minute)
            assert _happens_once(local, auckland), local

    # The check can tell: 2:17 am is what it is for, missing on one night in September
    # and doubled on one in April.
    odd = [
        day
        for day in days
        if not _happens_once(datetime(day.year, day.month, day.day, 2, 17), auckland)
    ]
    assert [day.month for day in odd] == [4, 9]


def test_schedule_retries_a_failed_hand_off_three_times_and_never_after_the_timeout():
    # This covers only Scheduler failing to hand the run to Lambda, such as a brief AWS
    # outage. A run that starts and then fails is Lambda's to retry, and that stays at 0
    # (test_a_failed_run_is_not_retried_and_an_event_older_than_the_timeout_is_dropped).
    schedule = _schedule()
    assert schedule.count("retry_policy {") == 1
    (retry,) = _blocks(schedule, "retry_policy")
    settings = dict(re.findall(r"^\s*(\w+)\s*=\s*(.+)$", retry, re.MULTILINE))
    assert len(settings) == len(retry.splitlines()), "every line is one setting"
    # Both are set: left out, AWS's defaults are 185 retries over 24 hours.
    assert settings == {
        "maximum_event_age_in_seconds": "900",
        "maximum_retry_attempts": "3",
    }
    # No retry later than the function's own timeout, so a late start can't drift far
    # into the next run.
    timeout = re.search(r"^\s*timeout\s*=\s*(\d+)$", _function(), re.MULTILINE)
    assert settings["maximum_event_age_in_seconds"] == timeout.group(1) == "900"
    # The retry policy sits inside the target, which is where Scheduler reads it.
    assert "retry_policy {" in _target(schedule)
    # No dead-letter queue anywhere: the event is empty, so there is nothing to keep.
    everything = _all_terraform()
    for other in ("dead_letter", "aws_sqs_queue"):
        assert other not in everything, other


def test_schedule_role_trusts_only_scheduler_acting_for_this_accounts_default_group():
    code = _code(_read("sync_schedule.tf"))
    trust = _block(code, 'data "aws_iam_policy_document" "sync_schedule_trust"')
    assert trust.count("statement {") == 1
    assert re.search(r'effect\s*=\s*"Allow"', trust)
    assert re.search(r'^\s*actions\s*=\s*\["sts:AssumeRole"\]$', trust, re.MULTILINE)
    # The Scheduler service only: no person, account, other service or GitHub.
    assert trust.count("principals {") == 1
    assert re.search(r'type\s*=\s*"Service"', trust)
    assert re.search(r'^\s*identifiers\s*=\s*\["scheduler\.amazonaws\.com"\]$', trust, re.MULTILINE)

    # And only when Scheduler is acting for a schedule in this account's default group,
    # not for another customer's schedule.
    conditions = _blocks(trust, "condition")
    assert len(conditions) == trust.count("condition {") == 2
    checked = {}
    for condition in conditions:
        test = re.search(r'test\s*=\s*"(\w+)"', condition).group(1)
        variable = re.search(r'variable\s*=\s*"([^"]+)"', condition).group(1)
        checked[variable] = (test, re.search(r"values\s*=\s*\[(.+)\]", condition).group(1))
    account = "data.aws_caller_identity.current.account_id"
    assert checked == {
        "aws:SourceAccount": ("StringEquals", account),
        # AWS's Scheduler guide says this must be the schedule group, never one schedule.
        # An exact match, so not ArnLike. Built when Terraform runs, so neither the
        # account ID nor a whole ARN is written here.
        "aws:SourceArn": (
            "ArnEquals",
            '"arn:${data.aws_partition.current.partition}:scheduler:'
            "${data.aws_region.current.region}:${" + account + '}:schedule-group/default"',
        ),
    }
    # The lookups are the sync module's own (lookups.tf), not made again here.
    assert 'data "aws_' not in code.replace('data "aws_iam_policy_document"', "")
    lookups = _code(_read("modules/sync/lookups.tf"))
    for kind in ("aws_caller_identity", "aws_partition", "aws_region"):
        assert f'data "{kind}" "current" {{}}' in lookups, kind

    role = _block(code, 'resource "aws_iam_role" "sync_schedule"')
    assert re.search(r'^\s*name\s*=\s*"backtrack-sync-schedule"$', role, re.MULTILINE)
    assert re.search(r'^\s*description\s*=\s*"[^"]+"$', role, re.MULTILINE)
    assert re.search(
        r"assume_role_policy\s*=\s*data\.aws_iam_policy_document\.sync_schedule_trust\.json$",
        role,
        re.MULTILINE,
    )
    assert re.search(r"^\s*max_session_duration\s*=\s*3600$", role, re.MULTILINE)


def test_schedule_role_can_only_invoke_the_sync_function():
    code = _code(_read("sync_schedule.tf"))
    invoke = _block(code, 'data "aws_iam_policy_document" "sync_schedule_invoke"')
    assert invoke.count("statement {") == 1
    assert re.search(r'effect\s*=\s*"Allow"', invoke)
    # One action: start the function. It can't change it, read it or delete it.
    assert re.search(r'^\s*actions\s*=\s*\["lambda:InvokeFunction"\]$', invoke, re.MULTILINE)
    # The function's own ARN and nothing after it. A ":*" on the end would cover its
    # versions and aliases, and it has none.
    assert re.search(
        r"^\s*resources\s*=\s*\[aws_lambda_function\.sync\.arn\]$", invoke, re.MULTILINE
    )
    assert "condition {" not in invoke

    inline = _block(code, 'resource "aws_iam_role_policy" "sync_schedule_invoke"')
    assert re.search(r'^\s*name\s*=\s*"start-sync-function"$', inline, re.MULTILINE)
    assert re.search(r"^\s*role\s*=\s*aws_iam_role\.sync_schedule\.id$", inline, re.MULTILINE)
    assert re.search(
        r"^\s*policy\s*=\s*data\.aws_iam_policy_document\.sync_schedule_invoke\.json$",
        inline,
        re.MULTILINE,
    )

    # No other Lambda action anywhere in the module: this role is the one thing in it
    # that may start the function.
    everything = _all_terraform()
    assert re.findall(r'"(lambda:\w+)"', everything) == ["lambda:InvokeFunction"]
    assert everything.count("lambda:") == 1
    # No wildcard in either of the role's two documents. (The file's only * are in the
    # cron expression.)
    trust = _block(code, 'data "aws_iam_policy_document" "sync_schedule_trust"')
    assert "*" not in trust
    assert "*" not in invoke


def test_schedule_and_its_role_set_nothing_beyond_what_is_listed_here():
    # As for the function: a setting not listed here is a new decision. For the schedule
    # that means no payload, description, dates, key or group of its own.
    schedule = _schedule()
    assert _settings(schedule) == [
        "flexible_time_window",
        "name",
        "schedule_expression",
        "schedule_expression_timezone",
        "state",
        "target",
    ]
    # _settings sees only names indented two spaces, so the target's are read one level in.
    target = _target(schedule)
    assert sorted(re.findall(r"^    (\w+)\s*(?:=|\{)", target, re.MULTILINE)) == [
        "arn",
        "retry_policy",
        "role_arn",
    ]
    role = _block(_code(_read("sync_schedule.tf")), 'resource "aws_iam_role" "sync_schedule"')
    assert _settings(role) == [
        "assume_role_policy",
        "description",
        "max_session_duration",
        "name",
    ]


def test_alarm_emails_at_the_first_failed_run_and_stays_quiet_when_nothing_runs():
    alarm = _resource(_code(_read("sync_alarm.tf")), "aws_cloudwatch_metric_alarm")
    assert re.search(r'^  alarm_name\s*=\s*"backtrack-sync-errors"$', alarm, re.MULTILINE)
    assert re.search(r'^  alarm_description\s*=\s*"[^"]+"$', alarm, re.MULTILINE)
    # The count of failed runs that Lambda itself publishes, for this function only.
    assert re.search(r'^  namespace\s*=\s*"AWS/Lambda"$', alarm, re.MULTILINE)
    assert re.search(r'^  metric_name\s*=\s*"Errors"$', alarm, re.MULTILINE)
    assert re.search(
        r"^  dimensions = \{\n"
        r"    FunctionName = aws_lambda_function\.sync\.function_name\n"
        r"  \}$",
        alarm,
        re.MULTILINE,
    )
    # Added up over five minutes, and one such period with one failure is enough.
    assert re.search(r'^  statistic\s*=\s*"Sum"$', alarm, re.MULTILINE)
    assert re.search(r"^  period\s*=\s*300$", alarm, re.MULTILINE)
    assert re.search(r"^  evaluation_periods\s*=\s*1$", alarm, re.MULTILINE)
    assert re.search(r"^  threshold\s*=\s*1$", alarm, re.MULTILINE)
    assert re.search(
        r'^  comparison_operator\s*=\s*"GreaterThanOrEqualToThreshold"$', alarm, re.MULTILINE
    )
    # No run means no data, and no data is not a failure. Runs that never start are the
    # heartbeat's to notice (ADR 0016), not this alarm's.
    assert re.search(r'^  treat_missing_data\s*=\s*"notBreaching"$', alarm, re.MULTILINE)
    # It tells the topic, and only when it goes into alarm.
    assert re.search(
        r"^  alarm_actions\s*=\s*\[aws_sns_topic\.sync_alerts\.arn\]$", alarm, re.MULTILINE
    )
    # Exactly these. So no email when it goes back to OK, which with a five-minute
    # period would follow every alert, and none for missing data.
    assert _settings(alarm) == [
        "alarm_actions",
        "alarm_description",
        "alarm_name",
        "comparison_operator",
        "dimensions",
        "evaluation_periods",
        "metric_name",
        "namespace",
        "period",
        "statistic",
        "threshold",
        "treat_missing_data",
    ]
    everything = _all_terraform()
    for other in ("ok_actions", "insufficient_data_actions", "actions_enabled"):
        assert other not in everything, other
    # One alarm in the module (_resource counted it), and no other kind of alarm.
    assert everything.count("aws_cloudwatch_composite_alarm") == 0


def test_alert_topic_is_plain_with_one_email_subscription_and_no_policy():
    code = _code(_read("sync_alarm.tf"))
    topic = _resource(code, "aws_sns_topic")
    assert re.search(r'^  name\s*=\s*"backtrack-sync-alerts"$', topic, re.MULTILINE)
    # Only a name: no key, no policy written into the topic, no display name.
    assert _settings(topic) == ["name"]
    # Not encrypted (ADR 0016). Above all not with the key SNS offers for free:
    # CloudWatch alarms can't publish to a topic encrypted with it, so the alarm would
    # fail without an email.
    everything = _all_terraform()
    for other in ("kms_master_key_id", "alias/aws/sns", "alias/"):
        assert other not in everything, other

    subscription = _resource(code, "aws_sns_topic_subscription")
    assert _settings(subscription) == ["endpoint", "protocol", "topic_arn"]
    assert re.search(r'^  protocol\s*=\s*"email"$', subscription, re.MULTILINE)
    # The inbox is the variable, so no address is written in this public repo.
    assert re.search(r"^  endpoint\s*=\s*var\.alert_email$", subscription, re.MULTILINE)
    # The sync module's inbox is the top level's one: main.tf passes it straight in.
    assert _module_call("sync")["alert_email"] == "var.alert_email"
    assert re.search(
        r"^  topic_arn\s*=\s*aws_sns_topic\.sync_alerts\.arn$", subscription, re.MULTILINE
    )
    # No access policy of its own: the one SNS gives a new topic is relied on to let this
    # account's alarms publish, and the runbook's fire drill proves it. Nothing but the
    # alarm and the subscription is pointed at the topic.
    assert "aws_sns_topic_policy" not in everything
    assert everything.count("aws_sns_topic.sync_alerts.arn") == 2
    # The variable's description says what else now uses the inbox.
    description = re.search(
        r'^  description\s*=\s*"([^"]+)"$', _code(_read("variables.tf")), re.MULTILINE
    ).group(1)
    assert "failed-run alarm" in description


def test_read_role_arn_is_a_sensitive_output():
    output = _block(_code(_read("outputs.tf")), 'output "read_role_arn"')
    assert re.search(r"value\s*=\s*module\.raw_zone\.read_role_arn$", output, re.MULTILINE)
    assert _handed_out("raw_zone", "read_role_arn") == "aws_iam_role.read.arn"
    # An ARN holds the account ID, so `terraform apply` must not print it.
    assert re.search(r"sensitive\s*=\s*true", output)


def test_bucket_name_is_a_sensitive_output():
    output = _block(_code(_read("outputs.tf")), 'output "raw_bucket_name"')
    assert re.search(r"value\s*=\s*module\.raw_zone\.bucket_name$", output, re.MULTILINE)
    assert _handed_out("raw_zone", "bucket_name") == "aws_s3_bucket.raw.bucket"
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
