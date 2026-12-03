variable "alert_email" {
  description = "Inbox for budget and cost anomaly alerts. Set it in terraform.tfvars, which is gitignored: this repo is public."
  type        = string
  # No default, so Terraform asks for it rather than send alerts nowhere.

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.alert_email))
    error_message = "alert_email must be an email address."
  }
}
