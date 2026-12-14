# What the rest of the project needs from the sync. An output is the only way a
# value leaves a module. The top level reads these as module.sync.<name>.

output "workflow_role_arn" {
  description = "The workflow role's ARN, for the top-level output."
  value       = aws_iam_role.sync.arn

  # An ARN holds the account ID. This one only goes on to the top-level output,
  # which is marked the same way.
  sensitive = true
}

# One list for the cost module, which uses the ARNs in one place and the names in
# another. Each entry is an object: a small group of named values. The order is the
# one the budget action has always listed the roles in.
#
# Not marked sensitive. A mark would follow the values into the Budgets role's
# policy and the budget action, and Terraform plans a change to a resource when one
# of its values becomes sensitive, even though the value itself is the same.
output "roles_to_stop" {
  description = "The roles the budget action blocks, each as its ARN and its name: the workflow's, the function's and the schedule's."
  value = [
    { arn = aws_iam_role.sync.arn, name = aws_iam_role.sync.name },
    { arn = aws_iam_role.sync_function.arn, name = aws_iam_role.sync_function.name },
    { arn = aws_iam_role.sync_schedule.arn, name = aws_iam_role.sync_schedule.name },
  ]
}
