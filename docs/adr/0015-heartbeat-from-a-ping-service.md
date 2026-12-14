# 0015: A ping service sends the heartbeat alert

- **Status:** accepted
- **Date:** 2026-12-10
- **Changes:** [ADR 0013](0013-sync-workflow-uses-repo-secrets.md), which gave the workflow five secrets. It now has six.
- **Changed by:** [ADR 0016](0016-scheduler-and-lambda-run-the-sync.md). The Lambda function sends the ping after a successful sync, not the workflow's last step, and the URL is a parameter, not a repo secret. The service and its numbers stand.
- **Changed by:** [ADR 0018](0018-sync-pauses-from-2-to-8-am.md). The check expects its pings on a cron schedule that skips 2 am to 8 am, Auckland time, so after those hours the alert comes at 9:47 am.

## Context

The failures most likely to lose plays are not failed runs. GitHub can start a scheduled run late, drop it, or disable the schedule on a public repo after 60 days without activity in the repo. The sync's uploads to S3 don't count as activity. None of those turns a run red, so GitHub's failure email never comes.

A heartbeat covers that. The job sends a signal each time it succeeds, and something outside the job alerts when the signals stop. It reports silence, which a failure email can't.

The phase 1 spec asks for an alert when no sync has succeeded for two hours, and left open what sends it.

## Decision

The workflow's last step sends one request to a secret URL. A step only runs when every step before it passed, so a ping means the sync saved its response.

A ping service outside GitHub and AWS (Healthchecks.io) expects a ping every 30 minutes, with 90 minutes of grace. It emails me two hours after the last ping.

- The URL is a sixth repo secret, `HEARTBEAT_URL`. It reaches the heartbeat step only, and that step holds no other secret.
- The ping is a bare request with no body, so it says nothing about plays. `curl` prints nothing, the response included.
- A run started by hand pings too. A failed ping fails the run, with the plays already saved.
- The check is set up by hand ([runbook](../runbooks/heartbeat-setup.md)).

## Alternatives considered

- **An AWS alarm on new files in the bucket** (S3 request metrics, a CloudWatch alarm, an email through SNS): it measures the file landing, leaves the workflow and its five secrets alone, and lives in Terraform. But request metrics are billed as custom metrics, which I estimate at a dollar or two a month against a US$5 budget, and AWS delivers them on a best-effort basis, so a false alarm is possible. It would also be AWS watching AWS.
- **Pinging from inside the sync script:** one less workflow step. But the script would ping on my laptop too, and collection is the one step kept as simple as possible.
- **A failure ping as well:** it would alert at once. But it needs a step that runs only on failure, and the workflow allows no conditional steps. GitHub already emails me about a failed run.
- **A keepalive against the 60-day rule:** it would need a token that can write to the repo. The heartbeat reports a disabled schedule within two hours, and re-enabling it is one click.

## Consequences

- Anything that stops a sync from succeeding raises the same alert: a late, dropped or disabled schedule, a failing run, an expired refresh token, or the budget action blocking uploads.
- Two dropped runs in a row raise no alert. A third usually does, a few minutes before the fourth run's ping would clear it.
- A run started by hand pings too, so it can hide a stopped schedule for up to two hours.
- It proves the run went green, not that a file landed. They are the same in practice: a failed upload fails the run.
- The workflow has six secrets, not the five in [ADR 0013](0013-sync-workflow-uses-repo-secrets.md). A workflow on any branch I push can read this one too. All it allows is sending pings in the sync's place.
- The service is an account outside Terraform, set up by hand. Its free tier may change.
- If the service is down, runs go red although the plays are saved, and no alert can come from it. GitHub's failure email still does.
- The alert path is proven by a fire drill before the schedule goes live: one ping by hand, then none, and the email arrives two hours later.
- The file names no address. Moving to another ping service changes the secret and nothing in the repo but this ADR and the runbook.
