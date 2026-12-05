# Values to read back after an apply, with `terraform output -raw <name>`.

output "raw_bucket_name" {
  description = "The raw zone bucket's name, for RAW_BUCKET in .env and the Actions secret."
  value       = aws_s3_bucket.raw.bucket

  # The name holds the account ID, so apply doesn't print it.
  sensitive = true
}
