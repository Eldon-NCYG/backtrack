# The raw zone for real plays (ADR 0005): one private bucket that holds every API
# response exactly as it arrived. It is the only copy of plays Spotify has since
# forgotten, so everything here is about not losing or leaking what is in it.

# Which account and Region Terraform is signed in to. Looked up each time Terraform
# runs, so the account ID is never written in this public repo.
data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

resource "aws_s3_bucket" "raw" {
  # Account regional namespace: a name ending in <account id>-<region>-an can only
  # ever be created by this account, so nobody else can take it.
  bucket           = "backtrack-raw-${data.aws_caller_identity.current.account_id}-${data.aws_region.current.region}-an"
  bucket_namespace = "account-regional"

  # Terraform refuses any plan that would delete the bucket.
  lifecycle {
    prevent_destroy = true
  }
}

# New buckets already block public access. Declaring it means Terraform notices
# if anyone ever turns one of the four settings off.
resource "aws_s3_bucket_public_access_block" "raw" {
  bucket = aws_s3_bucket.raw.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# An overwrite or a delete keeps the old copy as a hidden version instead of losing
# it. No rule expires old versions: there should never be any, and if there are,
# something went wrong and they are the evidence.
resource "aws_s3_bucket_versioning" "raw" {
  bucket = aws_s3_bucket.raw.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "raw" {
  bucket = aws_s3_bucket.raw.id

  rule {
    # SSE-S3: S3 encrypts every object with keys it manages, at no cost.
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }

    # Bucket Keys only cut costs with KMS keys, which this bucket doesn't use.
    # AWS's S3 security checklist turns them on either way, so a later move to
    # KMS starts out cheap.
    bucket_key_enabled = true

    # SSE-C is an upload encrypted with a key the uploader keeps. Lose that key and
    # the object can never be read again, so those uploads are refused.
    blocked_encryption_types = ["SSE-C"]
  }
}

# Refuse any request that isn't over TLS, whoever sends it. A Deny in a bucket
# policy beats every Allow, including the ones the workflow's role gets later.
data "aws_iam_policy_document" "raw_tls_only" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.raw.arn, "${aws_s3_bucket.raw.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "raw" {
  bucket = aws_s3_bucket.raw.id
  policy = data.aws_iam_policy_document.raw_tls_only.json

  # S3 rejects two settings changes on one bucket at the same moment, so wait for
  # the public access block before attaching the policy.
  depends_on = [aws_s3_bucket_public_access_block.raw]
}

# A large upload is sent in parts. If it never finishes, the parts stay, hidden,
# and are billed. This clears them after a day. It deletes no finished object.
resource "aws_s3_bucket_lifecycle_configuration" "raw" {
  bucket = aws_s3_bucket.raw.id

  rule {
    id     = "abort-unfinished-uploads"
    status = "Enabled"

    # An empty filter means the rule covers the whole bucket.
    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}
