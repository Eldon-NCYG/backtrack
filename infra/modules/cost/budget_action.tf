# The one guardrail that acts (ADR 0005). The budget in cost.tf only emails. When the
# month's spend passes the whole budget, AWS Budgets attaches a policy that denies
# everything to three roles, so every upload stops: the sync's two roles and the
# laptop's upload role. It works from billing data that can be a day old, so it limits
# a problem; it doesn't prevent one.
#
# The sync's two roles (ADR 0016): the Lambda function's role in sync_function.tf, and
# the role the schedule starts the function with in sync_schedule.tf. Blocking the
# second one means the schedule can't start the function at all, so the runs stop at
# the source. Left out, it would start a run every 30 minutes, each would fail on the
# function's blocked role, and each would set off the alarm in sync_alarm.tf.
#
# The laptop's upload role (ADR 0028), in upload_role.tf: the one other role that can
# add to the bucket. Blocking it means the budget can stop a runaway export upload
# the way it stops the sync.
#
# Those files are in the sync module (../sync) and the raw_zone module (../raw_zone),
# and a module can't see into another one. The three roles come in as
# var.roles_to_stop: one list, with each role's ARN and name. main.tf builds it from
# what those two modules hand out and passes it on to this module.
#
# Three pieces: the policy that gets attached, a role AWS Budgets uses to attach it,
# and the action that says when.

# Which partition of AWS this is: "aws" for the ordinary Regions. It is the first
# part of every ARN. The account is looked up in lookups.tf.
data "aws_partition" "current" {}

# What gets attached. In IAM a Deny always beats an Allow, so once this is on a
# role nothing that role is allowed to do works. Denying everything, not just uploads,
# means it still covers a role if the role is ever given more.
data "aws_iam_policy_document" "sync_stop" {
  statement {
    sid       = "DenyEverything"
    effect    = "Deny"
    actions   = ["*"]
    resources = ["*"]
  }
}

# A managed policy: one that exists on its own and can be attached to a role later.
# Terraform creates it and attaches it to nothing. Only the budget action attaches it.
# IAM has no way to edit a managed policy's description, so changing that line makes
# Terraform delete the policy and create it again under the same name. That is why it
# still names backtrack-sync, the role of the workflow that ran the sync first. The
# clean-up removed that role (ADR 0016), and the action below attaches the policy to
# the sync's two roles that are left, and to the laptop's upload role (ADR 0028).
resource "aws_iam_policy" "sync_stop" {
  name        = "backtrack-sync-stop"
  description = "Denies everything. AWS Budgets attaches it to backtrack-sync when the monthly budget is spent."
  policy      = data.aws_iam_policy_document.sync_stop.json
}

# Who may become the Budgets role: the AWS Budgets service, and only when it is acting
# for a budget in this account. Without the two conditions, Budgets acting for some
# other AWS customer could be pointed at this role (the "confused deputy" problem).
# The budget/* form is the one AWS's Budgets guide says to use.
data "aws_iam_policy_document" "budget_action_trust" {
  statement {
    sid     = "AwsBudgetsForThisAccountOnly"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["budgets.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }

    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:${data.aws_partition.current.partition}:budgets::${data.aws_caller_identity.current.account_id}:budget/*"]
    }
  }
}

# The description names the sync's two roles and not the upload role, which the role
# may touch too since ADR 0028. It is left as it was so that adding the upload role
# changed two resources and no more: the action, and this role's policy below. What
# the role may touch is that policy, not this line.
resource "aws_iam_role" "budget_action" {
  name               = "backtrack-budget-action"
  description        = "AWS Budgets uses this to attach or detach backtrack-sync-stop on backtrack-sync-function and backtrack-sync-schedule. Nothing else."
  assume_role_policy = data.aws_iam_policy_document.budget_action_trust.json

  max_session_duration = 3600
}

# What the Budgets role may do: attach or detach that one policy, on the three roles
# in the list. AWS's example allows any policy on anything, and being able to attach
# any policy to any role is a way to become an admin, so this is narrowed on both sides.
#
# The `for` takes the ARN of each role in var.roles_to_stop, in the list's order.
data "aws_iam_policy_document" "budget_action_attach" {
  statement {
    sid       = "AttachOrDetachTheStopPolicyOnly"
    effect    = "Allow"
    actions   = ["iam:AttachRolePolicy", "iam:DetachRolePolicy"]
    resources = [for role in var.roles_to_stop : role.arn]

    condition {
      test     = "ArnEquals"
      variable = "iam:PolicyARN"
      values   = [aws_iam_policy.sync_stop.arn]
    }
  }
}

resource "aws_iam_role_policy" "budget_action" {
  name   = "attach-sync-stop"
  role   = aws_iam_role.budget_action.id
  policy = data.aws_iam_policy_document.budget_action_attach.json
}

# When: actual spend (not a forecast) passes 100% of the monthly budget. AUTOMATIC
# means AWS runs it without waiting for me to approve. It emails the alert inbox when
# it runs. The roles it blocks are the names from the same list the Budgets role's
# policy above takes the ARNs from, so the two always cover the same roles.
resource "aws_budgets_budget_action" "stop_sync" {
  budget_name        = aws_budgets_budget.monthly.name
  action_type        = "APPLY_IAM_POLICY"
  approval_model     = "AUTOMATIC"
  notification_type  = "ACTUAL"
  execution_role_arn = aws_iam_role.budget_action.arn

  action_threshold {
    action_threshold_type  = "PERCENTAGE"
    action_threshold_value = 100
  }

  definition {
    iam_action_definition {
      policy_arn = aws_iam_policy.sync_stop.arn
      roles      = [for role in var.roles_to_stop : role.name]
    }
  }

  subscriber {
    address           = var.alert_email
    subscription_type = "EMAIL"
  }

  # The Budgets role needs its permission before the action can use it.
  depends_on = [aws_iam_role_policy.budget_action]
}
