# What the rest of the project needs from the raw zone. An output is the only way a
# value leaves a module. The top level's main.tf and outputs.tf read these as
# module.raw_zone.<name>.
#
# This module has no variables.tf because it takes nothing in.

output "bucket_arn" {
  description = "The raw zone bucket's ARN, for the policy that lets the sync add files to it."
  value       = aws_s3_bucket.raw.arn
}

# Not marked sensitive, though the name holds the account ID. Nothing prints a
# module's outputs: only the top level's are printed, and that one is marked. A mark
# here would follow the value into the sync function's settings, and Terraform plans
# a change to a resource when one of its values becomes sensitive, even though the
# value itself is the same.
output "bucket_name" {
  description = "The raw zone bucket's name, for the sync function's RAW_BUCKET setting and the top-level output."
  value       = aws_s3_bucket.raw.bucket
}

output "read_role_arn" {
  description = "The read-only role's ARN, for the top-level output."
  value       = aws_iam_role.read.arn

  # An ARN holds the account ID. This one only goes on to the top-level output,
  # which is marked the same way.
  sensitive = true
}

# The upload role as an object: a small group of named values, its ARN and its name.
# It is the shape of one entry in the sync module's roles_to_stop, because main.tf
# joins it to that list for the cost module: the budget action blocks this role too
# (ADR 0028). The top-level output reads the ARN out of it.
#
# Not marked sensitive, for the reason that list isn't. A mark would follow the
# values into the Budgets role's policy and the budget action, and Terraform plans a
# change to a resource when one of its values becomes sensitive. The top-level output
# for the ARN is marked.
output "upload_role" {
  description = "The upload role, as its ARN and its name, for the list of roles the budget action blocks and for the top-level output."
  value       = { arn = aws_iam_role.upload.arn, name = aws_iam_role.upload.name }
}
