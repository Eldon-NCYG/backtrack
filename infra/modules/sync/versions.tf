# Which provider this module's resources come from. Every module names the
# providers it uses, and the oldest version its files are written for.
#
# It doesn't pick the version. The top level's versions.tf pins the series and the
# lock file records the exact build, in one place for all three modules. The
# provider's settings (Region, profile, tags) also come from the top level, in
# providers.tf.
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.74"
    }
  }
}
