# Everything Terraform builds for this project, in three modules.
#
# A module is a folder of .tf files that Terraform treats as one unit. This folder
# is the root module: the one `terraform` is run in. Each `module` block below calls
# a child module, which means "build what is in the folder named in `source`".
#
# A child module can't see anything outside its own folder. What it needs comes in
# through its variables, which are set in its block here. What others need from it
# goes out through its outputs, which are read here as module.<name>.<output>.
#
# The three depend on each other in one direction only:
#
#   raw_zone  ->  sync  ->  cost
#
# raw_zone also hands one thing straight to cost, the laptop's upload role, which
# is the same direction. Nothing points back.
#
# The resources were in this folder before they were in modules. moved.tf tells
# Terraform where each one went, so the first plan after the move must show moves
# and nothing else: no resource added, changed or destroyed.

# The raw zone: the bucket that holds the real plays, the role the laptop reads it
# with, and the role the laptop uploads the export with (ADR 0028). It needs nothing
# from the other two.
module "raw_zone" {
  source = "./modules/raw_zone"
}

# Everything that runs the sync: the Lambda function and its secrets, the schedule
# that starts it, and the alarm that emails when a run fails.
module "sync" {
  source = "./modules/sync"

  # The bucket the sync adds files to. The ARN goes into what its roles may do, and
  # the name is a setting the function reads.
  raw_bucket_arn  = module.raw_zone.bucket_arn
  raw_bucket_name = module.raw_zone.bucket_name

  # Where the failed-run alarm emails.
  alert_email = var.alert_email
}

# The cost guardrails: the monthly budget, anomaly detection, and the budget action
# that blocks the sync and the export's upload once the budget is spent.
module "cost" {
  source = "./modules/cost"

  # Where the budget and anomaly alerts go.
  alert_email = var.alert_email

  # The roles the budget action blocks: the sync's two, then the laptop's upload role
  # (ADR 0028). `concat` joins lists into one, so the one role is wrapped in a list
  # of its own. This is why cost comes last: it has to know which roles to stop.
  roles_to_stop = concat(module.sync.roles_to_stop, [module.raw_zone.upload_role])
}
