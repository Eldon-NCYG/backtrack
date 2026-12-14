# A lookup this module's files share. A `data` block reads something from AWS each
# time Terraform runs and builds nothing. A module can't use another module's
# lookups, so each module makes its own.
#
# The account and the Region are looked up in bucket.tf, where the bucket's name
# needs them.

# Which partition of AWS this is: "aws" for the ordinary Regions. It is the first
# part of every ARN, so the read role's trust policy can build one without the
# whole ARN being typed.
data "aws_partition" "current" {}
