variable "alert_email" {
  description = "Inbox for budget and cost anomaly alerts, and for the sync's failed-run alarm. Set it in terraform.tfvars, which is gitignored: this repo is public."
  type        = string
  # No default, so Terraform asks for it rather than send alerts nowhere.

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.alert_email)) && !endswith(var.alert_email, "@example.com")
    error_message = "alert_email must be a real inbox you read, not the example address."
  }
}
