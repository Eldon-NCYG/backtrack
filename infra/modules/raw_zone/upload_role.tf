# Upload-only access to the raw zone for my laptop, for the export (ADR 0028). The
# export's uploader uses it, once per export, so the role `make load` uses every day
# stays read-only.
#
# Like the read role, it isn't a second sign-in. A third profile, backtrack-upload,
# uses the backtrack-admin session to switch into this role. So it guards against
# mistakes, not against someone who already holds the admin session.

# Who may become the role: the same rule as the read role's, and the same document,
# so the two can't drift apart. It is in read_role.tf: any session of the role
# `aws login` signs in to, and nothing else.
resource "aws_iam_role" "upload" {
  name               = "backtrack-upload"
  description        = "Adds new files under raw/spotify_export/ in the raw zone bucket, for the export's upload from the laptop."
  assume_role_policy = data.aws_iam_policy_document.read_trust.json

  max_session_duration = 3600
}

# What the role may do: add a file under the export's prefix, and only when the upload
# says "only if this name is free" (the If-None-Match header). S3 then refuses a name
# that is taken (412 Precondition Failed), so an export file can't be overwritten, and
# an upload without the header is not allowed at all (AccessDenied). It is the rule
# the sync's role has in ../sync/sync_function.tf, on a narrower prefix (ADR 0012).
#
# The role can't read, list or delete anything, and can't write anywhere else in the
# bucket: not under raw/spotify_api/, where the sync's files are.
#
# The prefix is the bucket's raw/ root and the first folder of the export's layout,
# both from ingestion/raw_zone.py (S3_ROOT and EXPORT_DIR). A test holds the two
# together, because a prefix that doesn't match refuses every upload.
data "aws_iam_policy_document" "export_upload" {
  statement {
    sid       = "AddNewExportFilesOnly"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.raw.arn}/raw/spotify_export/*"]

    # Null = false means "the request must carry this header".
    condition {
      test     = "Null"
      variable = "s3:if-none-match"
      values   = ["false"]
    }
  }
}

resource "aws_iam_role_policy" "export_upload" {
  name   = "add-new-export-files"
  role   = aws_iam_role.upload.id
  policy = data.aws_iam_policy_document.export_upload.json
}
