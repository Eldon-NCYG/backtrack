# Cost guardrails (ADR 0005). AWS has no spending cap: these warn, they don't stop
# anything. The budget action that blocks the sync's uploads at 100% comes with the
# workflow's role in a later change, because it needs the role to attach a policy to.

resource "aws_budgets_budget" "monthly" {
  name         = "backtrack-monthly"
  budget_type  = "COST"
  limit_amount = "5"
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  # Halfway through the budget.
  notification {
    notification_type          = "ACTUAL"
    comparison_operator        = "GREATER_THAN"
    threshold                  = 50
    threshold_type             = "PERCENTAGE"
    subscriber_email_addresses = [var.alert_email]
  }

  # The budget is spent.
  notification {
    notification_type          = "ACTUAL"
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    subscriber_email_addresses = [var.alert_email]
  }

  # On course to overspend before the month ends.
  notification {
    notification_type          = "FORECASTED"
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    subscriber_email_addresses = [var.alert_email]
  }
}

# Watches spend per AWS service and flags anything unusual for this account,
# which catches a problem that is small in dollars but new.
resource "aws_ce_anomaly_monitor" "services" {
  name              = "backtrack-services"
  monitor_type      = "DIMENSIONAL"
  monitor_dimension = "SERVICE"
}

# Email can only be a daily or weekly summary; instant alerts would need SNS.
resource "aws_ce_anomaly_subscription" "daily_email" {
  name             = "backtrack-daily"
  frequency        = "DAILY"
  monitor_arn_list = [aws_ce_anomaly_monitor.services.arn]

  subscriber {
    type    = "EMAIL"
    address = var.alert_email
  }

  # Only anomalies that have cost at least US$1 so far.
  threshold_expression {
    dimension {
      key           = "ANOMALY_TOTAL_IMPACT_ABSOLUTE"
      match_options = ["GREATER_THAN_OR_EQUAL"]
      values        = ["1"]
    }
  }
}
