# Runbook: set up AWS for the raw zone

Needed once, in phase 1, step 2, before the sync can run in the cloud. It implements the guardrails in [ADR 0005](../adr/0005-cloud-sync-in-phase-1.md). Read that first: this page is the how, the ADR is the why.

The Terraform in `infra/` and the sync's Lambda function are phase 1 deliverables (steps 2 and 3). Part 1 can be done before they exist.

**What it costs:** cents a month. AWS has no spending cap, so parts 1 and 3 set up the alerts and limits before anything can spend.

## Part 1: the account (by hand, once)

Terraform needs something to sign in with, so these steps can't be automated.

1. Create the AWS account. Use a strong, unique password for the root user.
2. Turn on MFA for the root user. Don't create access keys for it.
3. In the billing preferences, turn on the Free Tier usage alerts and allow IAM access to billing information. Without the second, nothing but root can see the bill.
4. Sign in through IAM Identity Center, not as root, with MFA. On AWS's new account experience, activating advanced features sets this up for you: an organization, an Identity Center instance in us-east-1 managed from an extra "Identity Delegated Admin" project, and a full-access role in your own project. Build everything in your own project, never in the Identity Delegated Admin one. Activating advanced features also removes any spend limit, which is why the budget below matters.
5. Note your project's Region (AWS Settings, then the project's Overview). Use it for everything: the organization's `RegionFloor` policy blocks other Regions. This project uses ap-southeast-2.
6. Install the AWS CLI (2.32 or later) and run `aws login --profile backtrack-admin --region ap-southeast-2`. A browser tab opens; sign in and pick your project. The CLI then holds credentials that last 12 hours and renew themselves for up to 90 days, so there is no key on disk.
7. Sign out of the root user. From here on, sign in with `aws login --profile backtrack-admin`.

ADR 0005 planned a separate admin permission set used only for Terraform. On the new account experience the `backtrack-admin` profile signs in as the project's own full-access role instead, the same one the console uses. It also planned a second, read-only sign-in for `make load`. Here there is one sign-in, and a read-only role reached through it (PR 4). `make load` reads the bucket through that role ([ADR 0022](../adr/0022-make-load-tops-up-a-local-copy.md)). From phase 3 an upload role is reached the same way, for the export alone (PR 7, [ADR 0028](../adr/0028-a-separate-role-uploads-the-export.md)).

## Part 2: the resources (Terraform)

Everything below is defined in `infra/`. Nothing is created in the console. It is built in eight pull requests, cost guardrails first, so the alerts exist before anything that can spend does. The first seven are phase 1's, and the eighth is phase 3's:

| PR | Adds |
|---|---|
| 1 | one monthly budget of US$5 with three email alerts (50% and 100% of actual spend, 100% of forecast), and one Cost Anomaly Detection monitor with a daily email of anomalies from US$1 |
| 2 | one S3 bucket in the account regional namespace, with public access blocked, versioning on, encryption on (SSE-S3, with SSE-C uploads blocked), a TLS-only bucket policy, and a lifecycle rule that aborts unfinished multipart uploads after a day |
| 3a | the GitHub OIDC provider and one IAM role for the workflow that ran the sync first. Both are gone: the clean-up removed them with the workflow ([ADR 0016](../adr/0016-scheduler-and-lambda-run-the-sync.md)) |
| 3b | the budget action that attaches a deny policy to the sync's role at 100%, which also needs the deny policy itself and a role AWS Budgets assumes to attach it |
| 4 | one read-only IAM role for the laptop, `backtrack-read`: `s3:ListBucket` on this bucket and `s3:GetObject` on its objects, and nothing else |
| 5 | the sync's Lambda function, `backtrack-sync`, started by hand only, with its own role, its log group and four Parameter Store parameters for its secrets. The budget action now stops its role too |
| 6 | one EventBridge Scheduler schedule, `backtrack-sync`, that starts the function at :17 and :47 past the hour (Auckland time, never from 2 am to 8 am), with its own role, and one CloudWatch alarm, `backtrack-sync-errors`, that emails the alert inbox when a run fails, through one SNS topic with one email subscription. The budget action now stops the schedule's role too |
| 7 | one upload-only IAM role for the laptop, `backtrack-upload`, for the export (phase 3): `s3:PutObject` under `raw/spotify_export/`, only for a name that is free, and nothing else. The budget action now stops this role too |

How `infra/` is laid out ([ADR 0017](../adr/0017-terraform-grouped-into-modules.md)):

- **Three modules.** The Terraform is grouped by use case into three folders under `infra/modules/`. Each folder is a module: a folder of `.tf` files that the top level calls. The grouping came after PR 6 and adds no row to the table above, because nothing in AWS changes: each resource only gets a new address.
- **`raw_zone`** (`infra/modules/raw_zone/`) holds the bucket (`bucket.tf`), the laptop's read-only role (`read_role.tf`) and, since PR 7, the laptop's upload role (`upload_role.tf`).
- **`sync`** (`infra/modules/sync/`) holds the function (`sync_function.tf`), its secrets (`sync_secrets.tf`), the schedule (`sync_schedule.tf`) and the alarm (`sync_alarm.tf`).
- **`cost`** (`infra/modules/cost/`) holds the budget and the anomaly alerts (`cost.tf`) and the budget action (`budget_action.tf`).
- **The top level** is `infra/` itself, and every command still runs from there. `main.tf` calls the three modules. `moved.tf` holds one `moved` block per resource: it tells Terraform the resource has a new address, so Terraform renames it in the state file and leaves the real one alone. `versions.tf`, `providers.tf`, `variables.tf` and `outputs.tf` are where they were. There is still one state file.
- **The wiring goes one way.** `raw_zone` gives the bucket to `sync`, and `cost` gets the three roles the budget action stops: two from `sync`, and the laptop's upload role from `raw_zone`. Nothing points back.
- **Run `terraform init` once** after pulling this change, so Terraform registers the modules before the next plan.
- **A plan after a move must show moves only.** Each resource gets a line saying it "has moved to" its module address, and the plan ends with 0 to add, 0 to change and 0 to destroy. Anything to add or destroy means stop and do not apply: Terraform has read a new address as a new resource. The bucket's `prevent_destroy` does not help here: that setting goes away with the old address, so Terraform would plan the delete. For every resource, reading the plan is the only check.

About the bucket (PR 2):

- **Its name** is `backtrack-raw-<account id>-<region>-an`. A name of that shape is in the account regional namespace, which only this account can create buckets in. Terraform looks the account ID up when it runs, so it is never written in this repo. The name holds the account ID, so treat it like one: never paste it into a file, a log or a pull request. Read it with `terraform output -raw raw_bucket_name`. The output of `terraform plan` and `terraform apply` shows the name too, so never paste that output anywhere either.
- **Old versions are kept for good.** Each sync writes a new file name, so an overwrite should never happen. If one does, the old version is the evidence. No lifecycle rule deletes a finished object or an old version.
- **No access log yet.** Nothing records who read or wrote each object. With one writer and one reader it isn't worth the extra resources. Add S3 server access logs if that changes.

About the budget action (PR 3b):

- **What it does.** When the month's actual spend passes 100% of the US$5 budget, AWS Budgets attaches the policy `backtrack-sync-stop` to three roles: the sync function's, the schedule's and the laptop's upload role, and emails the alert inbox. The policy denies everything, and in IAM a deny always beats an allow, so every upload is refused, Scheduler can't start the function, and collection stops. Nothing already in the bucket is touched.
- **It limits, it doesn't prevent.** AWS works from billing data that can be up to a day old, so spend can pass US$5 before the block lands. It also stops only the sync and the export's upload: what is already stored keeps costing. And the budget counts every charge in the account, so a charge from anything else can block the sync too.
- **Who attaches it.** AWS Budgets, through the role `backtrack-budget-action`. Only the Budgets service can use that role, only for this account, and all it can do is attach or detach this one policy on those three roles. Terraform never attaches the policy itself: if it did, the sync would be blocked from the first apply.
- **Lifting it.** Find the cause first. Then open the budget in the console, find the action under Action history and reverse it, which detaches the policy. An AWS blog post says the policy also comes off by itself when the next month's budget starts. That isn't in the user guide and hasn't been seen here, so don't count on it either way: after any email from the action, and again once the next month has started, look at the role's attached policies in IAM. That means all three roles: the function's, the schedule's and the upload role. While the policy is attached, expect Terraform to refuse to delete or replace the role or the policy. Detach it first.
- **Not proven.** The action can't be test-fired without spending US$5, so it has not been seen firing. After the apply it should show as Standby, which means AWS is watching the threshold.

About the read-only role (PR 4):

- **What it can do.** List this bucket and read its objects. It can't write, overwrite or delete. `make load` uses it, so a bug in loading can't damage the raw zone.
- **Who can use it.** Any session of the role `aws login` signs in to, `AccountFullAccessRole`, which the console uses too. The role is named in `infra/modules/raw_zone/read_role.tf`, and its ARN is put together when Terraform runs, so the account ID is never written in this repo. The sync's two roles and the Budgets role can't switch into it.
- **It isn't a second sign-in.** A second profile, `backtrack-read`, uses the `backtrack-admin` session to switch into the role. Set it up once, after the apply, from the repo root:

  ```bash
  aws configure set role_arn "$(terraform -chdir=infra output -raw read_role_arn)" --profile backtrack-read
  aws configure set source_profile backtrack-admin --profile backtrack-read
  aws configure set region ap-southeast-2 --profile backtrack-read
  ```

  They print nothing. The first one writes the role's ARN into `~/.aws/config`, which is outside the repo. When the sign-in expires, run `aws login --profile backtrack-admin`. Never `aws login --profile backtrack-read`: that would replace the profile with a full-access sign-in.
- **How `make load` uses it.** `make load` reads the bucket through this profile with boto3, AWS's Python library: it lists the bucket and downloads the files its local copy doesn't have yet ([ADR 0022](../adr/0022-make-load-tops-up-a-local-copy.md)). boto3 can only use an `aws login` session with the AWS Common Runtime package, `awscrt`, and `make setup` installs it. When the sign-in expires, `make load` stops and says to run `aws login --profile backtrack-admin`. `make load OFFLINE=1` loads the copy already on the laptop and needs no sign-in.
- **What it doesn't protect against.** Someone holding the admin session can already do everything. The read-only role guards against mistakes, not a stolen session.

About the sync function (PR 5):

- **What it is.** A Lambda function, `backtrack-sync`, that runs the same sync as `make sync` ([ADR 0016](../adr/0016-scheduler-and-lambda-run-the-sync.md)). Lambda runs code on AWS's servers when something starts it, and bills for the time it runs. This one runs Python 3.12 on arm64 with 256 MB of memory. It stops after 15 minutes and is never retried. Nothing caps how many copies run at once yet: the account's Lambda limit is too low for AWS to allow a cap, and the ADR says what keeps runs apart until it is raised. Its code is `build/sync.zip`, built by `make package` and uploaded by `terraform apply` from the laptop. It uploads to the bucket because Terraform gives it two settings, `SYNC_TARGET=s3` and the bucket name as `RAW_BUCKET`, and Lambda sets `AWS_REGION` itself ([ADR 0012](../adr/0012-uploads-are-as-delivered-and-write-once.md)).
- **What starts it.** From PR 6, EventBridge Scheduler starts it at :17 and :47 past the hour (Auckland time, never from 2 am to 8 am). "About the schedule and alarm" below says how. Nothing else starts the sync by itself: the workflow that ran it first is gone.
- **Its role** is `backtrack-sync-function`. It can add a file under `raw/` (`s3:PutObject`), and only when the upload sends the `If-None-Match: *` header, which means "only if this name is free". An upload without the header is refused (AccessDenied), and so is one whose name is taken (412 Precondition Failed). It can't read, list, overwrite or delete an object. It can also write its own logs and read its own four parameters, and nothing else. The budget action stops this role too.
- **Its logs** go to one log group, `/aws/lambda/backtrack-sync`, kept 30 days. They are private, and they still say nothing about plays or credentials.
- **Its secrets** are four Parameter Store `SecureString` parameters: `/backtrack/sync/spotify_client_id`, `/backtrack/sync/spotify_client_secret`, `/backtrack/sync/spotify_refresh_token` and `/backtrack/sync/heartbeat_url`. Parameter Store is AWS's key-value store for settings, and it keeps a `SecureString` encrypted. Terraform creates each one with a write-only placeholder, a dummy value it sends to AWS and never saves, so no real value ever reaches the state file.
- **First run, before the values are in.** After the apply, start one run by hand: `aws lambda invoke --function-name backtrack-sync --profile backtrack-admin --cli-read-timeout 0 /dev/null`. The `0` makes the command wait for as long as the run takes. Without it the command gives up after a minute and starts the run again. It must fail, because the placeholders are not real credentials. The command itself still succeeds, so read what it prints: a failed run has a `FunctionError` line. This proves a broken run is loud.
- **Putting the values in.** In the AWS console, open Systems Manager, then Parameter Store. Open each `/backtrack/sync/...` parameter, choose Edit, paste the value and choose Save changes. Change only the Value box and leave the rest of the form as it is. Terraform ignores a description typed there. Anything else changed on that form may show up in the next plan, or may not be noticed at all. The three Spotify values are the ones in `.env`. The heartbeat URL is the check's ping URL from the heartbeat service ([runbook](heartbeat-setup.md)). Never paste a value anywhere else.
- **Second run, after the values are in.** Run the same command. It must succeed: no `FunctionError` line. Then look in two places. For this run, the function's log group (CloudWatch, then Log groups, in the console) holds only the runtime's own lines and the sync's one line, `Sync ok: saved 1 response.` And `aws s3 ls` on the bucket with the `backtrack-read` profile shows one new plays file under `raw/`, plus one for each playlist played from. The heartbeat check shows a new ping too.
- **Then plan again.** A second `terraform plan` must show no changes. Terraform doesn't read a write-only value back, so the console edits should not show. If the plan wants to change a parameter, stop and don't apply: an apply could put the placeholder back.
- **After `make auth`** gives a new refresh token, replace `/backtrack/sync/spotify_refresh_token` the same way. The parameter and `.env` are the only places the token lives ([Spotify runbook](spotify-api-setup.md)).
- **Never raise `value_wo_version`** in `infra/modules/sync/sync_secrets.tf`. Terraform sends a write-only value again whenever that number changes, which puts the placeholder back over the real value. Renaming one of the four names there does the same to that parameter: Terraform deletes it and creates it again with the placeholder.

About the schedule and alarm (PR 6):

- **What starts the function.** An EventBridge Scheduler schedule, `backtrack-sync`. EventBridge Scheduler is AWS's managed cron: it starts a target at the times a schedule gives. The expression is `cron(17,47 0-1,8-23 * * ? *)` in `Pacific/Auckland` ([ADR 0018](../adr/0018-sync-pauses-from-2-to-8-am.md)), so a run starts at :17 and :47 past the hour, the minutes [ADR 0014](../adr/0014-sync-runs-every-30-minutes.md) set, except from 2 am to 8 am on an Auckland clock. The flexible time window is off, so a run isn't spread over a window after its minute. It sends the function no input, and it sits in the default schedule group.
- **The quiet hours.** Nothing starts from 2 am to 8 am, when I'm asleep and nothing plays ([ADR 0018](../adr/0018-sync-pauses-from-2-to-8-am.md)). The last run of the night is at 1:47 am and the first of the morning is at 8:17 am, which makes 36 runs a day. The hours are read on Auckland's clock, the schedule's time zone, and Scheduler follows daylight saving in it. New Zealand's clocks change at 2 am and 3 am, inside the quiet hours, so no run is skipped or doubled. The alarm needs no change: a period with no runs has no data, which it counts as fine. The heartbeat's check expects pings at the same times ([runbook](heartbeat-setup.md)).
- **A late night.** If I'm still up and listening after 2 am, start one run by hand before bed: `aws lambda invoke --function-name backtrack-sync --profile backtrack-admin --cli-read-timeout 0 /dev/null`, the command the first runs used. The next run is not until 8:17 am, and it sees only the last 50 plays. Without the hand run, anything older is gone until the phase 3 export.
- **The schedule's role** is `backtrack-sync-schedule`. Scheduler has no permissions of its own: it assumes this role each time it starts a run, the way Lambda assumes the function's role. Only Scheduler can use it, and only for this account's default schedule group. All it can do is start this one function. The function carries no permission of its own that lets a service start it, so this role is Scheduler's only way in. The budget action stops this role too: when the budget is spent Scheduler can't start the function, so runs stop at the source and there is one budget email, not an alarm email every 30 minutes. The heartbeat's alert follows after two hours without a sync.
- **When the function's code changes.** A plan that changes the function, its code or any of its settings, also lists this role's policy, `module.sync.aws_iam_role_policy.sync_schedule_invoke`, as updated in-place, with its policy known after apply. The policy is built from a document that names the function. Terraform reads such a document during the apply whenever the resource it names has a change pending, though the function's ARN is already known. The plan lists that document too, `module.sync.data.aws_iam_policy_document.sync_schedule_invoke`, as read during apply. The function is updated in place and its ARN stays the same, so the policy comes out unchanged, and the apply does not count it as changed: the plan counts one more change than the apply reports. It is safe when that document, as the plan prints it, holds exactly one statement, `lambda:InvokeFunction` on the sync function only, and the policy is the only thing the plan changes on this role's policy. Anything else means stop and do not apply. The apply of the upload role showed it ("Applied" below).
- **If Scheduler can't start a run.** Its retry policy tries again up to 3 times, and never more than 15 minutes after the run was due. 15 minutes is also the function's timeout, so a late start can't drift into the next run. This covers only a failed hand-off from Scheduler to Lambda, such as a brief AWS outage. A run that starts and then fails is Lambda's to retry, and Lambda's retries are zero. Both numbers are set so that AWS's defaults, 185 retries over 24 hours, never apply. There is no dead-letter queue, a queue that keeps events that could not be delivered: the event is empty, so it would hold nothing worth reading.
- **The alarm** is `backtrack-sync-errors`. A CloudWatch alarm watches one metric, a number AWS records over time, and changes state when the metric crosses a threshold. This one adds up the function's `Errors` over 5 minutes and goes into alarm at 1 or more, so the first failed run sets it off. A period with no runs has no data, and the alarm counts missing data as fine: silence is the heartbeat's job ([runbook](heartbeat-setup.md)). It goes back to OK by itself once a 5-minute period passes without a failure, and sends no email for that.
- **Its email** goes through an SNS topic, `backtrack-sync-alerts`. SNS is AWS's notification service: a topic is a channel, and whatever is published to it is sent to every subscriber. The alarm publishes to the topic, and the one subscriber is the alert inbox, the `alert_email` in `terraform.tfvars`. An alarm email holds the alarm's name, the metric and account details, and nothing about plays or credentials, which is why the topic is not encrypted at rest ([ADR 0016](../adr/0016-scheduler-and-lambda-run-the-sync.md)). It does name the account, so never paste or forward it.
- **Confirm the subscription.** Straight after the apply, AWS emails the alert inbox a confirmation link. The subscription stays pending until the link in AWS's email is clicked, and until then the alarm emails nobody. An unconfirmed one expires: AWS deletes it after 48 hours. So click the link on the day of the apply.
- **Fire drill.** Once the subscription is confirmed, set the alarm off by hand: `aws cloudwatch set-alarm-state --alarm-name backtrack-sync-errors --state-value ALARM --state-reason drill --profile backtrack-admin`. This only flips the alarm's state. No run is started and none is broken. The email should arrive within a few minutes, and the alarm goes back to OK at its next evaluation, within a minute or two, so look for the change under the alarm's History tab in the console. The drill is also the only proof that the alarm may publish to the topic: the topic has no policy of its own and relies on SNS's default access policy, which is unproven until this email arrives. If no email comes, check that the subscription is confirmed first.
- **The first scheduled run.** At the next :17 or :47 outside the quiet hours, with nobody touching anything, the function should run by itself. Look where the second hand run was checked: a new log stream in the function's log group with the sync's line, `Sync ok: saved 1 response.`, and one new plays file under `raw/`. If nothing runs, check the schedule's role first: a role Scheduler can't use leaves a schedule that exists and starts nothing, and the alarm stays quiet, because no run failed.
- **Pausing it.** Set `state = "DISABLED"` in `infra/modules/sync/sync_schedule.tf` and apply, so Terraform and AWS agree. Set it back to `"ENABLED"` the same way. Pause in the console only in an emergency, then match it in Terraform: otherwise the next apply switches the schedule back on.
- **Nothing else starts the sync.** This schedule is the only thing that starts the sync by itself. GitHub Actions runs CI only, with no secret and no way into AWS: the clean-up removed the sync's workflow and its role ([ADR 0016](../adr/0016-scheduler-and-lambda-run-the-sync.md)). A run by hand is the `aws lambda invoke` command "A late night" above gives, and it needs the admin sign-in. There is no fallback: if the function breaks, the fix is to the function. A hand-started run beside a scheduled one is harmless: uploads are write-once and repeats are removed downstream ([ADR 0006](../adr/0006-sync-keeps-no-cursor.md)).

About the upload role (PR 7):

- **What the upload role can do.** Add a file under `raw/spotify_export/` (`s3:PutObject`), and only when the upload sends the `If-None-Match: *` header, as the sync's role must. An upload without the header is refused (AccessDenied), and so is one whose name is taken (412 Precondition Failed). It can't read, list, overwrite or delete, and it can't write anywhere else in the bucket: not under `raw/spotify_api/`, where the sync's files are. The export's uploader (phase 3, step 3) uses it. `make load` never does: it keeps the read-only role ([ADR 0028](../adr/0028-a-separate-role-uploads-the-export.md)).
- **Who can use the upload role.** The same as the read-only role: any session of the role `aws login` signs in to. The two roles share one trust rule, in `infra/modules/raw_zone/read_role.tf`, and the upload role itself is in `infra/modules/raw_zone/upload_role.tf`. Like the read-only role, it guards against mistakes, not a stolen session.
- **Applied.** The role is in AWS: the `terraform apply` ran from `main` on 23 December 2026. It waited until the uploader was merged, so the role came once there was something to use it. The profile below was set up the same day, and both test uploads in "What it refuses" were refused, as they must be. The apply added two resources, the role and its policy. It changed four in place: the budget action, the Budgets role's policy and the Budgets role's description, which each gained the upload role, and the sync function, which got new code because `make package` zips `ingestion/raw_zone.py`, which gained the export's layout. The Budgets role's policy showed as known after apply, and the document it is built from as read during apply: the upload role's ARN didn't exist until then. The plan also listed one new output, `upload_role_arn`, and ended with 2 to add, 5 to change and 0 to destroy: the fifth was the schedule's policy, which a plan lists whenever the function's code changes ("When the function's code changes" above). The apply reported 2 added, 4 changed and 0 destroyed, and a second plan showed no changes. Nothing was destroyed or replaced.
- **Its profile.** A third profile, `backtrack-upload`, uses the `backtrack-admin` session to switch into the role. Set it up once, after the apply, from the repo root:

  ```bash
  aws configure set role_arn "$(terraform -chdir=infra output -raw upload_role_arn)" --profile backtrack-upload
  aws configure set source_profile backtrack-admin --profile backtrack-upload
  aws configure set region ap-southeast-2 --profile backtrack-upload
  ```

  They print nothing. Put `UPLOAD_PROFILE=backtrack-upload` in `.env`: the uploader reads the profile's name from there, and `AWS_PROFILE` stays `backtrack-read`. Never `aws login --profile backtrack-upload`: that would replace the profile with a full-access sign-in.
- **The budget action stops it too.** The upload role is one of the three roles the budget action blocks. Once the month's budget is spent, an upload is refused until the block is lifted ("About the budget action" above).
- **What it allows.** There is no test upload that should succeed. Nothing in daily use can remove an object, so the first object the role adds is a file of the export: the upload itself is the proof (phase 3, step 4). It has been proved: the export's upload landed and its check passed.
- **What it refuses.** Prove it once, after the profile is set up, from the repo root. These are two uploads of nothing, and both must be refused:

  ```bash
  bucket="$(terraform -chdir=infra output -raw raw_bucket_name)"
  aws s3api put-object --bucket "$bucket" --key raw/upload-role-check --if-none-match '*' --profile backtrack-upload
  aws s3api put-object --bucket "$bucket" --key raw/spotify_export/upload-role-check --profile backtrack-upload
  ```

  The first is outside the export prefix, and the second has no `If-None-Match` header. Each must be refused with `AccessDenied` when calling the `PutObject` operation: that wording is the proof that S3 read the role's policy. `AccessDenied` when calling `AssumeRole` proves nothing: the profile couldn't switch into the role, so fix the profile and run both again. An error that says `explicit deny` means the budget action's block is on the role ("About the budget action" above), so lift it and run both again. A role with no policy at all would pass this check too, and that shows only at the real upload. AWS's error text names the account, so never paste it anywhere. Then `aws s3 ls` on each of the two keys, with the `backtrack-read` profile, shows neither key. If either upload is not refused, stop: the policy is wrong. The command sends no file, so what it added is an empty object, and nothing about plays. Leave it where it is, and fix the policy before any real upload.

Once, before the first plan: `cp infra/terraform.tfvars.example infra/terraform.tfvars` and set `alert_email` to an inbox you read. `terraform.tfvars` is gitignored, because this repo is public.

For each pull request, from `infra/`:

1. `aws login --profile backtrack-admin` if the last sign-in has expired. The provider always uses this profile, so another account's credentials can't be picked up by mistake.
2. From PR 5 on, build the function's code first: `make package` from the repo root (`make -C .. package` from here). Terraform compares the function's code with `build/sync.zip`, and `apply` uploads whatever that file holds, so a stale or missing zip deploys old code or fails. Run it again on `main` after the merge, straight before the apply.
3. `terraform init`, then `terraform plan` and read every line. It should add only that pull request's resources and change or destroy nothing else. A pull request that only moves resources adds nothing: its plan must show moves only ("How `infra/` is laid out" above). When the function's code changes, the plan also lists the schedule's policy, and that is expected ("When the function's code changes" above).
4. Merge the pull request, then `terraform apply` from `main`, so what exists in AWS always matches `main`.
5. Back up `infra/terraform.tfstate` somewhere private outside the repo. It's gitignored. Without it Terraform forgets what it created.

After PR 4, set up the `backtrack-read` profile as above. Put the bucket name, the region and `AWS_PROFILE=backtrack-read` in `.env`: `make load` uses the three to top up its local copy ("How `make load` uses it" above). Leave `SYNC_TARGET` empty there: the function uploads what the sync fetches. The laptop never does.

After PR 5, do the first runs and put the four values in, in the order "About the sync function" gives.

After PR 6, confirm the alert email's subscription, run the fire drill, then watch the first scheduled run, in the order "About the schedule and alarm" gives.

After PR 7, set up the `backtrack-upload` profile and prove what the role refuses, as "About the upload role" gives. Its apply came later than its merge, because it waited for the uploader. The apply, the profile and the proof are all done ("Applied" above).

CI runs `terraform fmt -check` and `terraform validate` on every pull request. They read only the files; `plan` and `apply` need AWS and run on the laptop only.

Ask before any `terraform destroy`. The bucket is marked `prevent_destroy`: it's the only copy of plays the API has since forgotten. `terraform apply` can run without asking, inside the bounds in `CLAUDE.md` ("How to work with me"). Outside them, ask first.

## Part 3: GitHub

GitHub Actions runs CI only. It holds no secret and has no way into AWS, so nothing is stored here.

1. In the repo's Actions settings, set the default workflow token to read-only and require approval before workflows run on pull requests from forks.
2. Add a ruleset on `main` (Settings, Rules), named `protect-main`: require a pull request, require the `test` and `terraform` checks to pass, and block force pushes and deleting the branch, with nobody on the bypass list. It guards against mistakes, not against someone holding my GitHub account: an admin can switch a ruleset off.
3. Turn on Dependabot alerts (Settings, Advanced Security), so GitHub reports a known vulnerability in a locked dependency.
4. Never add a workflow that runs on `pull_request_target`. It would run a stranger's pull request with this repo's own token.

## Checks

Run these before trusting the sync. Each one should fail or pass exactly as written. The last two are for the export's upload (phase 3), after the `terraform apply` that adds the upload role.

| Check | Expected |
|---|---|
| Open any object's URL in a browser, signed out | Access denied |
| `aws s3 ls` on the bucket with the `backtrack-read` profile | Lists the objects |
| `aws s3 rm` on any object with the `backtrack-read` profile | Access denied |
| Wait for the next :17 or :47 past the hour (Auckland time, never from 2 am to 8 am) | The function runs by itself and a new plays object appears under `raw/`, plus one for each playlist played from ("The first scheduled run" above) |
| Read that run's log | Nothing about plays, no bucket name, no ARN |
| The Budgets page | One US$5 budget, three alerts, one action |
| Upload the export with the `backtrack-upload` profile (phase 3, step 4) | The export's files appear under `raw/spotify_export/` (`aws s3 ls` with the `backtrack-read` profile) |
| The two test uploads in "What it refuses" above, with the `backtrack-upload` profile | `AccessDenied` when calling `PutObject` for each, one outside the export prefix and one without the header, and neither key exists afterwards |

## Bulk uploads

The scheduled sync is the only thing that uploads without asking. Anything bigger (the export in phase 3, photos in phase 5) is a dry run first: it prints the file count, total size and estimated monthly cost, and uploads only with an explicit confirm flag. The export goes up through the laptop's upload role ("About the upload role" above).

## If something looks wrong

- **A cost alert email, or a bill above a few cents:** pause the schedule ("Pausing it" above), which is the only thing that starts the sync by itself, then look at Cost Explorer by service. S3 should be the only line.
- **The budget action fired:** the function's uploads are blocked and Scheduler can't start the function. Collection has stopped. The laptop's upload role is blocked too. Find the cause before lifting the block (see "About the budget action" above).
- **A credential may have leaked:** there are no long-lived AWS keys to rotate. Run `aws logout --profile backtrack-admin` and revoke the sign-in sessions in IAM Identity Center, and for Spotify follow the rules in the [Spotify runbook](spotify-api-setup.md).
- **The schedule stopped:** no run starts, so nothing fails and the alarm stays quiet. The heartbeat is how I find out: its alert email comes after two hours without a successful sync, or at 9:47 am if the 8:17 am run is the one that never came. Its [runbook](heartbeat-setup.md) says what to check: the schedule's state, Scheduler's metrics and the budget action.

## Rules

- Never create a long-lived AWS access key, for the root user or anyone else.
- Never commit Terraform state, or paste an ARN, account ID or bucket name into any file in this repo.
- Never print anything about plays, in the function or in CI. The function's logs are private and CI's are public.
- Never delete from the bucket by hand.
