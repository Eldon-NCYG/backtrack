# Runbook: set up AWS for the raw zone

Needed once, in phase 1 week 2, before the hourly sync can run. It implements the guardrails in [ADR 0005](../adr/0005-cloud-sync-in-phase-1.md). Read that first: this page is the how, the ADR is the why.

The Terraform in `infra/` and the sync workflow are phase 1 deliverables (weeks 2 and 3). Part 1 can be done before they exist.

**What it costs:** cents a month. AWS has no spending cap, so parts 1 and 3 set up the alerts and limits before anything can spend.

## Part 1: the account (by hand, once)

Terraform needs something to sign in with, so these steps can't be automated.

1. Create the AWS account. Use a strong, unique password for the root user.
2. Turn on MFA for the root user. Don't create access keys for it.
3. In the billing preferences, turn on the Free Tier usage alerts and allow IAM access to billing information. Without the second, nothing but root can see the bill.
4. Enable IAM Identity Center and create a user for yourself, with MFA.
5. Give that user two permission sets on the account:
   - `backtrack-admin`: administrator access, with the shortest session length offered. Used only to run Terraform.
   - `backtrack-read`: added in part 2, once the bucket exists.
6. Install the AWS CLI and run `aws configure sso` to create a profile named `backtrack-admin`. Pick one region and use it for everything.
7. Sign out of the root user. From here on, sign in with `aws sso login --profile backtrack-admin`.

## Part 2: the resources (Terraform)

Everything below is defined in `infra/`. Nothing is created in the console.

1. `aws sso login --profile backtrack-admin`
2. `terraform plan` and read every line. On the first run it should list only:
   - one S3 bucket, with public access blocked, versioning on, encryption on, a TLS-only bucket policy, and a lifecycle rule that aborts unfinished multipart uploads after a day
   - the GitHub OIDC provider
   - one IAM role for the workflow, trusted only for `repo:Eldon-NCYG/backtrack:ref:refs/heads/main`, allowed only `s3:PutObject` under `raw/`
   - the `backtrack-read` permission set: `s3:GetObject` and `s3:ListBucket` on this bucket
   - one monthly budget of US$5 with its three email alerts, and the budget action that attaches a deny policy to the workflow's role at 100%
   - one Cost Anomaly Detection monitor with an email subscription
3. `terraform apply`. Check the alert email address in the output is an inbox you read.
4. Back up `infra/terraform.tfstate` somewhere private outside the repo. It's gitignored. Without it Terraform forgets what it created.
5. Run `aws configure sso` again to add a `backtrack-read` profile. Put the bucket name, the region and `AWS_PROFILE=backtrack-read` in `.env`.

Ask before any `terraform apply` or `terraform destroy` after the first. The bucket is marked `prevent_destroy`: it's the only copy of plays the API has since forgotten.

## Part 3: GitHub

1. Store the Spotify credentials as Actions secrets ([Spotify runbook](spotify-api-setup.md)).
2. Store the workflow role's ARN and the bucket name as Actions secrets too, so they are masked in the public logs.
3. In the repo's Actions settings, set the default workflow token to read-only and require approval before workflows run on pull requests from forks.

## Checks

Run these before trusting the sync. Each one should fail or pass exactly as written.

| Check | Expected |
|---|---|
| Open any object's URL in a browser, signed out | Access denied |
| `aws s3 ls` on the bucket with the `backtrack-read` profile | Lists the objects |
| `aws s3 rm` on any object with the `backtrack-read` profile | Access denied |
| Trigger the sync workflow by hand | Goes green and one new object appears under `raw/` |
| Read that run's log | Nothing about plays, no bucket name, no ARN |
| Trigger the workflow by hand from a branch other than `main` | The job can't assume the role |
| The Budgets page | One US$5 budget, three alerts, one action |

## Bulk uploads

The hourly sync is the only thing that uploads without asking. Anything bigger (the export in phase 2, photos in phase 3) is a dry run first: it prints the file count, total size and estimated monthly cost, and uploads only with an explicit confirm flag.

## If something looks wrong

- **An alert email, or a bill above a few cents:** disable the workflow (`gh workflow disable`), then look at Cost Explorer by service. S3 should be the only line.
- **The budget action fired:** the workflow's uploads are blocked and collection has stopped. Find the cause before detaching the deny policy.
- **A credential may have leaked:** there are no long-lived AWS keys to rotate. Revoke the Identity Center sessions, and for Spotify follow the rules in the [Spotify runbook](spotify-api-setup.md).
- **The schedule stopped:** GitHub disables schedules on a public repo after 60 days without a commit. Re-enable the workflow in the Actions tab.

## Rules

- Never create a long-lived AWS access key, for the root user or anyone else.
- Never commit Terraform state, or paste an ARN, account ID or bucket name into a workflow file.
- Never print anything about plays in the workflow. Its logs are public.
- Never delete from the bucket by hand.
