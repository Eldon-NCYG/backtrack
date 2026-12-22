# What this module needs from outside. A variable is the only way a value gets into
# a module. The top level's main.tf sets both.
#
# This module has no outputs.tf because nothing else needs anything from it.

variable "alert_email" {
  description = "Inbox for budget and cost anomaly alerts, and for the email the budget action sends when it runs."
  type        = string
}

# A list of objects: each entry is one role, as its ARN and its name. The Budgets
# role's policy needs the ARNs and the budget action needs the names, so they come
# in together and the two can't name different roles. main.tf fills it with the
# sync's two roles and the laptop's upload role.
variable "roles_to_stop" {
  description = "The roles the budget action blocks once the month's budget is spent, each as its ARN and its name."
  type        = list(object({ arn = string, name = string }))
}
