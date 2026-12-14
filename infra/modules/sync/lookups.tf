# Lookups this module's files share. A `data` block reads something from AWS each
# time Terraform runs and builds nothing. A module can't use another module's
# lookups, so each module makes its own.

# Which account and Region Terraform is signed in to, and which partition of AWS
# this is ("aws" for the ordinary Regions, and the first part of every ARN). The
# schedule role's trust policy in sync_schedule.tf builds an ARN from all three, so
# the account ID is never written in this public repo.
data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}
