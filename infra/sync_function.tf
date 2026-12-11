# The Lambda function ADR 0016 moves the sync to. Lambda runs a piece of code on
# AWS's servers each time something starts it, and bills for the time it runs.
#
# In this file: where its logs go, the role it runs as, and what that role may do.
# Nothing here starts it on a schedule yet. Until then it only runs when I start
# it by hand.

# Where the function's output goes. Lambda would make this log group by itself on
# the first run, but then the logs would be kept for ever. Making it here first
# sets the 30 days (ADR 0016), and means the role never needs permission to create
# a log group.
resource "aws_cloudwatch_log_group" "sync" {
  name              = "/aws/lambda/backtrack-sync"
  retention_in_days = 30
}

# Who may become the role: the Lambda service, which does so each time it runs the
# function. This is the execution role, the one the function's code acts as.
# Lambda's guide gives no condition to narrow this further, the way the Budgets
# role is narrowed to this account. Lambda only hands a role to a function in the
# role's own account, and only when whoever sets the function up is allowed to
# pass it that role.
data "aws_iam_policy_document" "sync_function_trust" {
  statement {
    sid     = "LambdaOnly"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "sync_function" {
  name               = "backtrack-sync-function"
  description        = "The sync's Lambda function. Adds new files under raw/, writes its own logs and reads its own four parameters."
  assume_role_policy = data.aws_iam_policy_document.sync_function_trust.json

  max_session_duration = 3600
}

# The role gets three small policies, one for each thing the function does.
#
# First, the bucket: the very document the workflow's role uses (workflow_role.tf),
# not a copy. So the function can do no more with the bucket than the workflow can:
# add a file under raw/, and only when the name is free.
resource "aws_iam_role_policy" "sync_function_upload" {
  name   = "add-new-raw-files"
  role   = aws_iam_role.sync_function.id
  policy = data.aws_iam_policy_document.sync_upload.json
}

# Second, its logs. Each copy of the function writes to its own log stream inside
# the log group, so it may start a stream and add lines to one. The ":*" on the end
# means "every stream in this group", and no other log group is named.
data "aws_iam_policy_document" "sync_function_logs" {
  statement {
    sid       = "WriteOwnLogsOnly"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.sync.arn}:*"]
  }
}

resource "aws_iam_role_policy" "sync_function_logs" {
  name   = "write-own-logs"
  role   = aws_iam_role.sync_function.id
  policy = data.aws_iam_policy_document.sync_function_logs.json
}

# Third, its secrets: the one call the handler makes, on the four parameters in
# sync_secrets.tf and nothing else. The list is built from those parameters' own
# ARNs, so there is no wildcard and no account ID written here. It can't change a
# parameter or read any other one.
data "aws_iam_policy_document" "sync_function_parameters" {
  statement {
    sid       = "ReadOwnParametersOnly"
    effect    = "Allow"
    actions   = ["ssm:GetParameters"]
    resources = [for parameter in aws_ssm_parameter.sync : parameter.arn]
  }
}

resource "aws_iam_role_policy" "sync_function_parameters" {
  name   = "read-own-parameters"
  role   = aws_iam_role.sync_function.id
  policy = data.aws_iam_policy_document.sync_function_parameters.json
}
