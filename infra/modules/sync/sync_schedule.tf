# What starts the sync's Lambda function (ADR 0016): EventBridge Scheduler, an AWS
# service that starts something at the times a schedule gives. GitHub's cron was
# meant to do this and starts only a run or two a day.
#
# In this file: the role Scheduler acts as, the one thing that role may do, and the
# schedule itself. The function is in sync_function.tf, and the alarm that emails
# when a run fails is in sync_alarm.tf.

# Who may become the role: the Scheduler service. Scheduler has no permissions of its
# own in this account. Each time the schedule fires it becomes this role, and starts
# the function as it. AWS calls this the schedule's execution role. It is a different
# role from the function's own (sync_function.tf), which is what the code runs as
# once it has started.
#
# The two conditions close the "confused deputy" gap, as on the Budgets role
# (budget_action.tf, in the cost module). Scheduler works for every AWS customer, so
# without them a schedule in someone else's account could ask Scheduler to use this
# role. The first says the schedule must belong to this account. The second says which
# of this account's schedules: those in the default schedule group, where this one
# lives. AWS's Scheduler guide says the second must name a schedule group and never a
# single schedule. It is an exact match with no wildcard in it. The ARN is put together
# from the lookups in this module's lookups.tf, so no account ID is written here.
data "aws_iam_policy_document" "sync_schedule_trust" {
  statement {
    sid     = "SchedulerForThisAccountsDefaultGroupOnly"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = ["arn:${data.aws_partition.current.partition}:scheduler:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:schedule-group/default"]
    }
  }
}

resource "aws_iam_role" "sync_schedule" {
  name               = "backtrack-sync-schedule"
  description        = "EventBridge Scheduler uses this to start the backtrack-sync function. Nothing else."
  assume_role_policy = data.aws_iam_policy_document.sync_schedule_trust.json

  max_session_duration = 3600
}

# What the role may do: start that one function. Its ARN is used as it is. Adding
# ":*" would also cover the function's versions and aliases, and it has none.
#
# This policy on the role is the whole of how Scheduler gets in. Lambda has a second
# way to let a service start a function, a permission attached to the function
# itself. It is not used here: one way in is easier to check than two.
data "aws_iam_policy_document" "sync_schedule_invoke" {
  statement {
    sid       = "StartTheSyncFunctionOnly"
    effect    = "Allow"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.sync.arn]
  }
}

resource "aws_iam_role_policy" "sync_schedule_invoke" {
  name   = "start-sync-function"
  role   = aws_iam_role.sync_schedule.id
  policy = data.aws_iam_policy_document.sync_schedule_invoke.json
}

# The schedule. It goes in the account's default schedule group because no group is
# named, which is the group the role's trust policy above expects.
resource "aws_scheduler_schedule" "sync" {
  name = "backtrack-sync"

  # At 17 and 47 minutes past every hour: ADR 0014's minutes, which the workflow's
  # cron used first. Scheduler's cron has six fields where GitHub's has five: minutes,
  # hours, day of the month, month, day of the week and year. The "?" means "no
  # particular day of the week", which Scheduler asks for when every day of the
  # month is already covered.
  schedule_expression = "cron(17,47 * * * ? *)"

  # UTC is also what Scheduler uses when nothing is set. Written down so the times
  # can't be read as local ones, and never move with daylight saving.
  schedule_expression_timezone = "UTC"

  # Also the value when nothing is set. Written down so that pausing the sync is
  # changing this one word to DISABLED and applying.
  state = "ENABLED"

  # Start at the minute. A flexible window lets Scheduler pick any moment within
  # some minutes after it, which spreads load for AWS and gives this project nothing.
  flexible_time_window {
    mode = "OFF"
  }

  # What to start, and as whom. Nothing is sent with it: the handler ignores the
  # event it is given.
  target {
    arn      = aws_lambda_function.sync.arn
    role_arn = aws_iam_role.sync_schedule.arn

    # What Scheduler does when it can't hand the run to Lambda at all, such as in a
    # brief AWS outage: try again up to 3 times, and give up once 900 seconds have
    # passed, which is the function's own timeout. So a short outage still gets its
    # run, and a late start can't drift far into the next one. Both are set because
    # AWS's own values, 185 retries over 24 hours, must not apply.
    #
    # This is not a retry of a run that started and then failed. Scheduler's part is
    # over once Lambda has taken the request. A failed run is Lambda's to retry, and
    # that is set to none (sync_function.tf).
    retry_policy {
      maximum_retry_attempts       = 3
      maximum_event_age_in_seconds = 900
    }
  }
}
