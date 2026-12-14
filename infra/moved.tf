# Where each resource went when this folder was split into modules (main.tf).
#
# Terraform keeps a record, the state file, of every real thing it has built, each
# under an address such as aws_s3_bucket.raw. Putting a resource block inside a
# module changes its address to module.raw_zone.aws_s3_bucket.raw. Told nothing
# else, Terraform would read that as "the old one is gone and this is a new one",
# and plan to destroy the real thing and build another.
#
# A `moved` block says the two addresses are the same thing. Terraform renames the
# entry in its state and leaves the real resource alone.
#
# There is one block for each `resource` block, 32 in all. A resource made in a loop
# (the four parameters) needs one block for the whole resource, not one for each
# copy. `data` blocks need none: they are lookups, read again on every run, so
# nothing was built that has to be kept.
#
# The first plan after the move must show these moves and nothing else: no resource
# added, changed or destroyed. Anything else means a setting changed on the way, and
# is put right before anything is applied.

# Into the raw_zone module: bucket.tf, then read_role.tf.

moved {
  from = aws_s3_bucket.raw
  to   = module.raw_zone.aws_s3_bucket.raw
}

moved {
  from = aws_s3_bucket_public_access_block.raw
  to   = module.raw_zone.aws_s3_bucket_public_access_block.raw
}

moved {
  from = aws_s3_bucket_versioning.raw
  to   = module.raw_zone.aws_s3_bucket_versioning.raw
}

moved {
  from = aws_s3_bucket_server_side_encryption_configuration.raw
  to   = module.raw_zone.aws_s3_bucket_server_side_encryption_configuration.raw
}

moved {
  from = aws_s3_bucket_policy.raw
  to   = module.raw_zone.aws_s3_bucket_policy.raw
}

moved {
  from = aws_s3_bucket_lifecycle_configuration.raw
  to   = module.raw_zone.aws_s3_bucket_lifecycle_configuration.raw
}

moved {
  from = aws_iam_role.read
  to   = module.raw_zone.aws_iam_role.read
}

moved {
  from = aws_iam_role_policy.read_only
  to   = module.raw_zone.aws_iam_role_policy.read_only
}

# Into the sync module: workflow_role.tf, sync_function.tf, sync_secrets.tf,
# sync_schedule.tf, then sync_alarm.tf.

moved {
  from = aws_iam_openid_connect_provider.github
  to   = module.sync.aws_iam_openid_connect_provider.github
}

moved {
  from = aws_iam_role.sync
  to   = module.sync.aws_iam_role.sync
}

moved {
  from = aws_iam_role_policy.sync_upload
  to   = module.sync.aws_iam_role_policy.sync_upload
}

moved {
  from = aws_cloudwatch_log_group.sync
  to   = module.sync.aws_cloudwatch_log_group.sync
}

moved {
  from = aws_iam_role.sync_function
  to   = module.sync.aws_iam_role.sync_function
}

moved {
  from = aws_iam_role_policy.sync_function_upload
  to   = module.sync.aws_iam_role_policy.sync_function_upload
}

moved {
  from = aws_iam_role_policy.sync_function_logs
  to   = module.sync.aws_iam_role_policy.sync_function_logs
}

moved {
  from = aws_iam_role_policy.sync_function_parameters
  to   = module.sync.aws_iam_role_policy.sync_function_parameters
}

moved {
  from = aws_lambda_function.sync
  to   = module.sync.aws_lambda_function.sync
}

moved {
  from = aws_lambda_function_event_invoke_config.sync
  to   = module.sync.aws_lambda_function_event_invoke_config.sync
}

# One block for all four parameters: it moves every copy the loop made.
moved {
  from = aws_ssm_parameter.sync
  to   = module.sync.aws_ssm_parameter.sync
}

moved {
  from = aws_iam_role.sync_schedule
  to   = module.sync.aws_iam_role.sync_schedule
}

moved {
  from = aws_iam_role_policy.sync_schedule_invoke
  to   = module.sync.aws_iam_role_policy.sync_schedule_invoke
}

moved {
  from = aws_scheduler_schedule.sync
  to   = module.sync.aws_scheduler_schedule.sync
}

moved {
  from = aws_sns_topic.sync_alerts
  to   = module.sync.aws_sns_topic.sync_alerts
}

moved {
  from = aws_sns_topic_subscription.sync_alerts_email
  to   = module.sync.aws_sns_topic_subscription.sync_alerts_email
}

moved {
  from = aws_cloudwatch_metric_alarm.sync_errors
  to   = module.sync.aws_cloudwatch_metric_alarm.sync_errors
}

# Into the cost module: cost.tf, then budget_action.tf.

moved {
  from = aws_budgets_budget.monthly
  to   = module.cost.aws_budgets_budget.monthly
}

moved {
  from = aws_ce_anomaly_monitor.services
  to   = module.cost.aws_ce_anomaly_monitor.services
}

moved {
  from = aws_ce_anomaly_subscription.daily_email
  to   = module.cost.aws_ce_anomaly_subscription.daily_email
}

moved {
  from = aws_iam_policy.sync_stop
  to   = module.cost.aws_iam_policy.sync_stop
}

moved {
  from = aws_iam_role.budget_action
  to   = module.cost.aws_iam_role.budget_action
}

moved {
  from = aws_iam_role_policy.budget_action
  to   = module.cost.aws_iam_role_policy.budget_action
}

moved {
  from = aws_budgets_budget_action.stop_sync
  to   = module.cost.aws_budgets_budget_action.stop_sync
}
