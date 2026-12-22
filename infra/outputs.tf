# Values to read back after an apply, with `terraform output -raw <name>`.
#
# Only the top level's outputs can be read that way. Each one here passes on an
# output of the module that builds the thing (module.<name>.<output>).

output "raw_bucket_name" {
  description = "The raw zone bucket's name, for RAW_BUCKET in .env."
  value       = module.raw_zone.bucket_name

  # The name holds the account ID, so apply doesn't print it.
  sensitive = true
}

output "read_role_arn" {
  description = "The read-only role's ARN, for the backtrack-read profile on the laptop."
  value       = module.raw_zone.read_role_arn

  # An ARN holds the account ID too.
  sensitive = true
}

output "upload_role_arn" {
  description = "The upload role's ARN, for the backtrack-upload profile on the laptop."
  value       = module.raw_zone.upload_role.arn

  # The module hands the role out unmarked, so the mark is put on here.
  sensitive = true
}
