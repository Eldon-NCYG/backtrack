# Which Terraform and which AWS provider this module is written for.
# The exact provider build is recorded in .terraform.lock.hcl, which is committed,
# so the laptop and CI download the same code.
terraform {
  required_version = "~> 1.17"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.74"
    }
  }

  # No backend block: state stays in a local file, gitignored and backed up
  # outside the repo, because this repo is public (ADR 0005).
}
