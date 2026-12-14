# How the hourly sync signs in to AWS with no stored key (ADR 0005).
#
# GitHub gives every workflow job a short-lived signed token that says which repo
# and branch the job is running from. AWS checks the signature, and if the token
# matches the rules below it hands back credentials that last an hour. This is
# OIDC. Nothing here is a password, and nothing needs rotating.

locals {
  # The token's "sub" (subject) for a job on this repo's main branch. Repos created
  # after 2026-07-15 get the owner and repo IDs after each name, so renaming the
  # repo, or someone else taking the name later, can't match. Read it back with:
  #   gh api repos/Eldon-NCYG/backtrack/actions/oidc/customization/sub
  github_sync_subject = "repo:Eldon-NCYG@71125829/backtrack@1471143370:ref:refs/heads/main"
}

# Tells this AWS account that tokens signed by GitHub Actions can be trusted at
# all. On its own it grants nothing: a role still has to accept the token.
resource "aws_iam_openid_connect_provider" "github" {
  url = "https://token.actions.githubusercontent.com"

  # The audience GitHub's AWS sign-in action asks for. A token made for any other
  # service is refused.
  client_id_list = ["sts.amazonaws.com"]
}

# Who may become the role: a job whose token was made for AWS and whose subject is
# exactly this repo's main branch. A job on another branch, in a fork, or started
# by a pull request has a different subject, so it is refused. Any workflow file
# on main can ask, so what gets merged to main is the real gate.
# StringEquals, never StringLike: no wildcards.
data "aws_iam_policy_document" "sync_trust" {
  statement {
    sid     = "GitHubMainBranchOnly"
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = [local.github_sync_subject]
    }
  }
}

resource "aws_iam_role" "sync" {
  name               = "backtrack-sync"
  description        = "The hourly sync on GitHub Actions. Adds new files under raw/ and nothing else."
  assume_role_policy = data.aws_iam_policy_document.sync_trust.json

  # Credentials from this role stop working after an hour at most.
  max_session_duration = 3600
}

# What the role may do: add a file under raw/, and only when the upload says
# "only if this name is free" (the If-None-Match header). S3 then refuses a name
# that is taken (412 Precondition Failed), so the workflow can't overwrite a play
# file even with a bug. An upload without the header is not allowed at all
# (AccessDenied). The role can't read, list or delete anything.
#
# The bucket is built in the raw_zone module, and a module can't see into another
# one. Its ARN comes in as var.raw_bucket_arn, which main.tf sets.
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

resource "aws_iam_role_policy" "sync_upload" {
  name   = "add-new-raw-files"
  role   = aws_iam_role.sync.id
  policy = data.aws_iam_policy_document.sync_upload.json
}
