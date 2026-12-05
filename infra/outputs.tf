# Values to read back after an apply, with `terraform output -raw <name>`.

output "raw_bucket_name" {
  description = "The raw zone bucket's name, for RAW_BUCKET in .env and the Actions secret."
  value       = aws_s3_bucket.raw.bucket

  # The name holds the account ID, so apply doesn't print it.
  sensitive = true
}

output "sync_role_arn" {
  description = "The workflow role's ARN, for the Actions secret the sync signs in with."
  value       = aws_iam_role.sync.arn

  # An ARN holds the account ID too.
  sensitive = true
}

output "read_role_arn" {
  description = "The read-only role's ARN, for the backtrack-read profile on the laptop."
  value       = aws_iam_role.read.arn

  # An ARN holds the account ID too.
  sensitive = true
}
