# Read-only access to the raw zone for my laptop (ADR 0005). `make load` uses it, so
# a bug in loading can't change or delete a play.
#
# It isn't a second sign-in. I sign in once (aws login --profile backtrack-admin), and
# a second profile, backtrack-read, uses that session to switch into this role. So it
# guards against mistakes, not against someone who already holds the admin session.

# The role Terraform is running as, which is the one `aws login` signs in to. Looked
# up when Terraform runs, so its ARN (which holds the account ID) is never written here.
data "aws_iam_session_context" "current" {
  arn = data.aws_caller_identity.current.arn
}

# Who may become the role: that sign-in and nothing else. Not the whole account, so
# the sync's role and the Budgets role can't switch into it.
data "aws_iam_policy_document" "read_trust" {
  statement {
    sid     = "MyOwnSignInOnly"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "AWS"
      identifiers = [data.aws_iam_session_context.current.issuer_arn]
    }
  }
}

resource "aws_iam_role" "read" {
  name               = "backtrack-read"
  description        = "Read-only access to the raw zone bucket, for make load on the laptop."
  assume_role_policy = data.aws_iam_policy_document.read_trust.json

  max_session_duration = 3600
}

# What the role may do: see what is in the bucket, and read it. S3 asks for the list
# permission on the bucket and the read permission on the objects, so there are two
# statements. Nothing here writes, overwrites or deletes.
data "aws_iam_policy_document" "read_only" {
  statement {
    sid       = "ListTheBucket"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.raw.arn]
  }

  statement {
    sid       = "ReadItsObjects"
    effect    = "Allow"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.raw.arn}/*"]
  }
}

resource "aws_iam_role_policy" "read_only" {
  name   = "read-raw-zone"
  role   = aws_iam_role.read.id
  policy = data.aws_iam_policy_document.read_only.json
}
