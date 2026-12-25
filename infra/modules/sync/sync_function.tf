# The Lambda function ADR 0016 moves the sync to. Lambda runs a piece of code on
# AWS's servers each time something starts it, and bills for the time it runs.
#
# In this file: where its logs go, the role it runs as, what that role may do, the
# function itself, and what Lambda does when a run fails. What starts it is the
# schedule in sync_schedule.tf, and the alarm that emails when a run fails is in
# sync_alarm.tf.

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
# First, the bucket. What the role may do: add a file under raw/, and only when the
# upload says "only if this name is free" (the If-None-Match header). S3 then refuses a
# name that is taken (412 Precondition Failed), so the sync can't overwrite a play
# file even with a bug. An upload without the header is not allowed at all
# (AccessDenied). The role can't read, list or delete anything in the bucket.
#
# The bucket is built in the raw_zone module, and a module can't see into another
# one. Its ARN comes in as var.raw_bucket_arn, which main.tf sets.
#
# The document was written for the role of the first version of the sync, a GitHub
# Actions workflow, and this role used the same one. The clean-up removed that role
# (ADR 0016) and moved the document here as it was, so this policy did not change.
data "aws_iam_policy_document" "sync_upload" {
  statement {
    sid       = "AddNewRawFilesOnly"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = ["${var.raw_bucket_arn}/raw/*"]

    # Null = false means "the request must carry this header".
    condition {
      test     = "Null"
      variable = "s3:if-none-match"
      values   = ["false"]
    }
  }
}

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

# The function itself. A deploy is `make package`, which builds the zip, and then
# `terraform apply`, which uploads it. Always in that order: apply uploads
# whatever zip is there.
#
# No cap yet on how many copies may run at once (ADR 0016 asks for one). This
# account's limit is 10 at a time, and AWS only lets a function reserve some of
# the limit when 100 stay unreserved, so setting a cap would fail the apply. Until
# the limit is raised and the cap is added, runs stay apart another way: they
# start 30 minutes apart, one is cut off after 15, a failed one is not retried,
# and one that could not start within 900 seconds is dropped.
resource "aws_lambda_function" "sync" {
  function_name = "backtrack-sync"
  description   = "Pulls recent plays from the Spotify API into the raw zone, then pings the heartbeat."
  role          = aws_iam_role.sync_function.arn

  # Where Lambda starts: the function `handler` in ingestion/api/lambda_handler.py.
  handler = "ingestion.api.lambda_handler.handler"

  # The Python and the chip `make package` fetched the packages for (the Makefile's
  # LAMBDA_PYTHON and LAMBDA_PLATFORM). arm64 is also the cheaper of Lambda's two.
  runtime       = "python3.12"
  architectures = ["arm64"]

  # Memory in MB. Lambda bills for memory multiplied by time, and gives more CPU
  # with more memory. The sync is a few small requests, so a little is plenty.
  memory_size = 256

  # Seconds before Lambda cuts a run off: 15 minutes, the most it allows. A sync
  # that uses every retry takes about nine, and a test adds that up against this.
  timeout = 900

  # The zip `make package` builds, as seen from infra/. Terraform reads a path like
  # this from the folder it is run in (`terraform -chdir=infra`), not from this
  # module's folder, so the path is the same as before the file moved in here.
  filename = "../build/sync.zip"

  # A fingerprint of the zip. Terraform uploads the code again only when it changes.
  # CI checks these files with no zip built, and reading a missing file is an error,
  # so the file is looked for first. With no zip there is no fingerprint and
  # Terraform can't tell the code changed, so `make package` always comes first.
  source_code_hash = fileexists("../build/sync.zip") ? filebase64sha256("../build/sync.zip") : null

  # The function's settings, which its code reads as environment variables. None is
  # a secret: the secrets are read from Parameter Store on every run. The Region is
  # not set here because Lambda sets it itself. The bucket's name comes from the
  # raw_zone module, by way of main.tf.
  environment {
    variables = {
      PARAMETER_PREFIX = "/backtrack/sync"
      SYNC_TARGET      = "s3"
      RAW_BUCKET       = var.raw_bucket_name
    }
  }

  # Plain text lines into the log group above. No log level is set, which leaves
  # Lambda's usual one. It must not be turned up to the most detailed level: there
  # the requests library logs the path of each URL it fetches, and the heartbeat
  # URL is a secret.
  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.sync.name
  }
}

# What Lambda does with a run that was started without waiting for its answer,
# which is how the schedule starts it (sync_schedule.tf). Lambda keeps such a
# request in a queue of its own, and by default tries a failed run twice more.
resource "aws_lambda_function_event_invoke_config" "sync" {
  function_name = aws_lambda_function.sync.function_name

  # No second try. The sync already retries Spotify and S3 inside one run, and the
  # next run is 30 minutes away.
  maximum_retry_attempts = 0

  # A request that has waited this many seconds without starting is dropped, so a
  # late run can't land on top of the next one. Same number as the timeout.
  maximum_event_age_in_seconds = 900
}
