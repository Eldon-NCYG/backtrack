# 0016: EventBridge Scheduler and a Lambda function run the sync

- **Status:** accepted
- **Date:** 2026-12-11
- **Changes:** [ADR 0005](0005-cloud-sync-in-phase-1.md), [ADR 0013](0013-sync-workflow-uses-repo-secrets.md), [ADR 0014](0014-sync-runs-every-30-minutes.md) and [ADR 0015](0015-heartbeat-from-a-ping-service.md). The schedule, the run, its secrets and the heartbeat ping move from GitHub Actions to AWS. The bucket, the cadence and the ping service stand.
- **Cutover:** 2026-12-14, the day the workflow's `schedule` trigger left `main`. The clean-up was due from 2026-12-28, 14 days later. Clean-up: 2026-12-16, 12 days early, to get the secrets out of GitHub: the Spotify secrets and an unused AWS role sit behind a public repo, and Parameter Store already holds the same values.
- **Changed by:** [ADR 0018](0018-sync-pauses-from-2-to-8-am.md). The schedule skips 2 am to 8 am, and its hours are read on Auckland's clock, not UTC.
- **Changed by:** [ADR 0020](0020-duckdb-and-dbt-before-the-export.md). The export that fills the gaps is uploaded and loaded in phase 3, not phase 2.

## Context

The cron in `.github/workflows/sync.yml` was merged on 2026-12-10 at 02:42 UTC. In its first 9 hours it started zero runs. A sample of other public repos with a 30-minute cron got about 2 scheduled runs a day out of 48. That is what I observed, not something GitHub has confirmed. Runs started by hand succeed every time.

Spotify's API holds only the last 50 plays ([ADR 0014](0014-sync-runs-every-30-minutes.md) has the arithmetic), so a long gap between syncs loses plays until the phase 2 export.

The heartbeat ([ADR 0015](0015-heartbeat-from-a-ping-service.md)) reports the silence. It can't start a run.

## Decision

EventBridge Scheduler starts the sync every 30 minutes, and a Lambda function runs the sync itself. The function does not call back into GitHub. GitHub Actions goes back to CI only.

Lambda runs a function on AWS's servers when something invokes it, and bills for the time it runs. EventBridge Scheduler is AWS's managed cron: it invokes a target at the times a schedule gives.

- **Schedule:** `cron(17,47 * * * ? *)` in UTC, with the flexible time window off, so a run isn't spread over a window after its minute. Minutes 17 and 47 are kept so the cadence sentence in [ADR 0014](0014-sync-runs-every-30-minutes.md) stays true and the logs stay predictable. GitHub's busy top of the hour is no longer the reason.
- **Secrets:** four Parameter Store `SecureString` parameters, for the three Spotify values and the heartbeat URL. Parameter Store is AWS's key-value store for settings, and a `SecureString` is a value it keeps encrypted with a KMS key. Terraform creates each one with a write-only placeholder, a dummy value it sends to AWS and never saves, so no value reaches the state file. I put the values in by hand, and replace the refresh token there after `make auth`. The other two repo secrets need no parameter: the bucket's name is a plain setting on the function, set by Terraform, and the role's ARN is no longer needed, because nothing signs in from GitHub.
- **Package:** a zip built by `make package`. It holds `ingestion/` plus `requests` and `boto3` at the versions in `uv.lock`, and `terraform apply` on my laptop uploads it. `duckdb` and `dbt` stay out.
- **One code path:** the function's handler, the entry point Lambda calls, calls the same sync that `make sync` runs. After a successful sync, and only then, it sends the heartbeat ping. A failed sync or a failed ping fails the invocation.
- **One sync at a time:** reserved concurrency of one on the function. Reserved concurrency caps how many copies of a function run at once. It replaces the workflow's concurrency group. The function's timeout is 15 minutes, which replaces the job limit. The cap is not set yet: my account's Lambda concurrency limit is 10, and AWS keeps 100 unreserved, so it refuses any reserved concurrency below a limit of 101. I asked for a higher limit on 2026-12-11, and the cap goes in when AWS grants it. Until then scheduled runs are very unlikely to overlap: runs start 30 minutes apart, none lasts past 15 minutes and Lambda does not retry a failed one. Two things still could cause it: Lambda can, rarely, deliver one event twice, and I could start a run by hand during a scheduled one. Both are harmless, because uploads are write-once and repeats are removed downstream ([ADR 0006](0006-sync-keeps-no-cursor.md)).
- **Failure:** Scheduler invokes the function asynchronously: it hands the event to Lambda's internal queue and doesn't wait for the result. So Scheduler's own retry policy and its dead-letter queue, a queue that keeps events that could not be delivered, see only a failed delivery. I set that retry policy to up to 3 retries, and none more than 15 minutes after the run was due, the same 15 minutes as the function's timeout. A brief AWS outage still gets its run, and a late start can't drift into the next one. Setting both numbers means AWS's defaults, 185 retries over 24 hours, never apply. An error inside the sync is Lambda's to retry, and Lambda's retries are set to zero. The sync already retries Spotify and S3 inside one run: a run that uses every retry at the usual waits takes about nine minutes. The next run is 30 minutes away. A CloudWatch alarm on the function's `Errors` metric emails me at the first failed run, which replaces GitHub's failed-run email. Its email goes through an SNS topic, a channel that sends whatever is published to it to its subscribers, and the topic is not encrypted at rest: that is free, and an alarm email holds the alarm's name, the metric and account details, nothing about plays or credentials. A KMS key of my own would cost US$1 a month, a fifth of the budget, and CloudWatch alarms can't publish to a topic encrypted with SNS's own key. The heartbeat still covers silence after two hours.
- **Permissions:** the function runs as an execution role, the IAM role Lambda assumes while the function runs. With the bucket it can do no more than `backtrack-sync` can: add new objects under `raw/`, and only with the write-once header ([ADR 0012](0012-uploads-are-as-delivered-and-write-once.md)). It can also write its own logs and read its four parameters. The budget action stops the new role too. The schedule has a role of its own, `backtrack-sync-schedule`, which Scheduler assumes to start a run. Only Scheduler can use it, and only for this account's default schedule group, and all it may do is invoke this one function. The budget action stops that role as well: when the US$5 is spent Scheduler can't start the function, so runs stop at the source and I get one budget email, not an alarm email every 30 minutes. The heartbeat's alert follows after two hours without a sync.
- **Logs:** one log group, kept 30 days. They are private now, and still carry nothing about plays or credentials.
- **The old path:** the cutover removes only the workflow's `schedule` trigger. The workflow stays startable by hand for two weeks as a fallback. Then the workflow, the OIDC provider, the `backtrack-sync` role and the six repo secrets are deleted. The clean-up came early, on 2026-12-16, 12 days before the two weeks were up. One pull request removes the workflow, the OIDC provider and the `backtrack-sync` role from the repo, and the `terraform apply` that destroys them in AWS and the deleting of the six repo secrets follow its merge. It gives up the fallback: the only way to start a run by hand is `aws lambda invoke` on the function, and if the function breaks, the fix is forward only.

It is built in steps: the handler and package, the function, the schedule and alarm, the cutover, the clean-up. Until the cutover the workflow still runs. Both collecting at once is harmless, because repeats are removed downstream ([ADR 0006](0006-sync-keeps-no-cursor.md)).

## Alternatives considered

- **Scheduler calling GitHub's `workflow_dispatch` API:** the workflow stays as it is. But AWS would hold a GitHub token that can start workflows, and two systems stay in the path of every run.
- **Staying on GitHub's schedule and waiting, or re-registering the cron:** nothing to build. But plays are lost while I wait, and the sampled repos show the same drop rate.
- **Secrets Manager:** US$0.40 per secret per month plus US$0.05 per 10,000 reads. Its rotation and cross-account features don't apply to a Spotify refresh token. Parameter Store standard parameters are free.
- **Encrypted Lambda environment variables:** no code to fetch them. But the values would sit in Terraform state and in the function's configuration, and replacing the token would need an apply.
- **A container image:** it needs an image registry and Docker for every deploy. That is worth it past a zip package's limit of 250 MB unzipped, which this one is far under.
- **Lambda retries, or a dead-letter queue:** a retry repeats what the sync just tried. The event is empty, so a queue would hold nothing worth reading.
- **`rate(30 minutes)`:** the simplest expression. But its clock starts when the schedule is created, so the minutes are arbitrary and move if the schedule is recreated.
- **Deleting the workflow at cutover:** no Spotify secret in GitHub from that day. But there would be no proven fallback while the function is new.

## Consequences

- The older ADRs are left as written. The next four points say what each stops describing once the cutover lands.
- [ADR 0005](0005-cloud-sync-in-phase-1.md) no longer describes the scheduler (GitHub Actions), the workflow's OIDC sign-in, where the Spotify credentials live (GitHub Actions secrets) or the failure email (GitHub's).
- [ADR 0013](0013-sync-workflow-uses-repo-secrets.md) no longer describes where the secrets live. The repo secrets are fully gone at the clean-up.
- [ADR 0014](0014-sync-runs-every-30-minutes.md) no longer describes where the schedule is (the cron line in `sync.yml`) or why minutes 17 and 47. The cadence stands.
- [ADR 0015](0015-heartbeat-from-a-ping-service.md) no longer describes who sends the ping or where its URL lives: the function sends it, not the workflow's last step, and the URL is a parameter, not a repo secret. The service and its numbers stand.
- ADR 0015 rejected pinging from inside the sync script, because my laptop would ping too. The handler is a separate entry point that only Lambda calls, so `make sync` on my laptop still sends no ping.
- GitHub's 60-day rule for disabling schedules no longer matters.
- A deploy is `make package` then `terraform apply` on my laptop. Merging to `main` no longer changes what runs.
- For the two-week fallback the refresh token lives in two places, and the repo-secret exposure in ADR 0013 remains.
- The alarm is AWS watching AWS, and it fires on a failed run, not on a run that never starts. The heartbeat, outside both GitHub and AWS, is still the backstop.
- Cost: about 1,440 invocations a month. Inside AWS's free allowances it is about US$0: Scheduler's 14 million invocations, Lambda's 1 million requests and 400,000 GB-seconds, KMS's 20,000 requests, CloudWatch Logs' 5 GB and 10 alarms. Without them it is cents. The US$5 budget and its action still apply.
- The logs are no longer public. The rule that they say nothing about plays stays.
