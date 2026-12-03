provider "aws" {
  # One region for everything (ADR 0005). Budgets and Cost Explorer are global
  # services; the provider sends their calls to the right endpoint by itself.
  region = "ap-southeast-2"

  # Always the Identity Center admin profile, so a forgotten AWS_PROFILE can never
  # point Terraform at another account's credentials. CI only validates and never
  # signs in, so it doesn't need this profile.
  profile = "backtrack-admin"

  default_tags {
    tags = {
      project    = "backtrack"
      managed_by = "terraform"
    }
  }
}
