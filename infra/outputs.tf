# Values to read back after an apply, with `terraform output -raw <name>`.
#
# Only the top level's outputs can be read that way. Each one here passes on an
# output of the module that builds the thing (module.<name>.<output>).

output "raw_bucket_name" {
  description = "The raw zone bucket's name, for RAW_BUCKET in .env and the Actions secret."
  value       = module.raw_zone.bucket_name

  # The name holds the account ID, so apply doesn't print it.
  sensitive = true
}

output "sync_role_arn" {
  description = "The workflow role's ARN, for the Actions secret the sync signs in with."
  value       = module.sync.workflow_role_arn

  # An ARN holds the account ID too.
  sensitive = true
}

output "read_role_arn" {
  description = "The read-only role's ARN, for the backtrack-read profile on the laptop."
  value       = module.raw_zone.read_role_arn

  # An ARN holds the account ID too.
  sensitive = true
}
