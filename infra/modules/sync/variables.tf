# What this module needs from outside. A variable is the only way a value gets into
# a module. The top level's main.tf sets all three, the first two from the raw_zone
# module's outputs.

variable "raw_bucket_arn" {
  description = "The raw zone bucket's ARN. The upload policy allows new files under raw/ in this bucket and nowhere else."
  type        = string
}

variable "raw_bucket_name" {
  description = "The raw zone bucket's name, which the function reads as its RAW_BUCKET setting."
  type        = string
}

variable "alert_email" {
  description = "Inbox for the sync's failed-run alarm. The top level checks that it is a real address."
  type        = string
}
