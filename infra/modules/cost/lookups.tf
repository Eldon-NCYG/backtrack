# A lookup this module's files share. A `data` block reads something from AWS each
# time Terraform runs and builds nothing. A module can't use another module's
# lookups, so each module makes its own.
#
# The partition is looked up in budget_action.tf.

# Which account Terraform is signed in to. The Budgets role's trust policy in
# budget_action.tf needs it, so the account ID is never written in this public repo.
data "aws_caller_identity" "current" {}
