# An email when a run of the sync's Lambda function fails (ADR 0016).
#
# Three pieces: a topic the alert is sent to, the inbox that listens to the topic,
# and the alarm that watches the function. This catches a run that started and
# failed. A run that never started leaves nothing to count, so the heartbeat the
# sync pings is what notices silence.

# An SNS topic is a named channel. Whatever is published to it is passed on to
# everyone subscribed. CloudWatch alarms can't send an email themselves. They
# publish to a topic, and the topic sends the email.
#
# Not encrypted at rest (ADR 0016). An alarm's message holds the alarm's name, the
# metric and the account's details, and nothing about plays or credentials. The free
# key SNS offers for its topics is not an option: CloudWatch alarms aren't allowed to
# use it, so the alarm would fail to publish and no email would arrive. A key of my
# own would work, at US$1 a month, a fifth of the whole budget.
#
# No access policy is written for it either. The one SNS gives every new topic is
# relied on to let this account's own alarms publish, and the fire drill in the AWS
# runbook is what proves it.
resource "aws_sns_topic" "sync_alerts" {
  name = "backtrack-sync-alerts"
}

# The inbox that gets the alerts. SNS doesn't take my word that the inbox wants
# them: it emails a link first, and the subscription stays pending, and delivers
# nothing, until that link is clicked. SNS deletes a subscription that is still
# unconfirmed after 48 hours, so the link is clicked straight after the apply.
# Terraform can't confirm it and can't delete it while it is pending.
resource "aws_sns_topic_subscription" "sync_alerts_email" {
  topic_arn = aws_sns_topic.sync_alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# A CloudWatch metric alarm watches one number over time and changes state when the
# number crosses a line. The states are OK, ALARM and INSUFFICIENT_DATA. Lambda
# publishes the numbers by itself, with no code in the function. The one watched
# here is Errors: how many runs of this function failed, which covers an exception,
# a timeout and running out of memory.
resource "aws_cloudwatch_metric_alarm" "sync_errors" {
  alarm_name        = "backtrack-sync-errors"
  alarm_description = "A run of the backtrack-sync function failed. Its log group has the reason."

  # Which number: Lambda's count of failed runs, for this function only.
  namespace   = "AWS/Lambda"
  metric_name = "Errors"
  dimensions = {
    FunctionName = aws_lambda_function.sync.function_name
  }

  # Add the failures up over 300 seconds, look at one such period at a time, and
  # go into ALARM when the total is 1 or more. So the first failed run emails.
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 1

  # Lambda publishes nothing in a period with no run, and with two runs an hour
  # most periods have none. That missing data counts as fine here, so the alarm
  # rests in OK between runs. Left to CloudWatch's usual setting it would sit in
  # INSUFFICIENT_DATA instead.
  treat_missing_data = "notBreaching"

  # Going into ALARM publishes to the topic. Going back to OK does not: with a
  # five-minute period that happens five minutes after every failure, so an OK
  # email would follow every alert.
  alarm_actions = [aws_sns_topic.sync_alerts.arn]
}
