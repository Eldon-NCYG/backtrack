# 0005: Collect in the cloud from phase 1

- **Status:** accepted
- **Date:** 2026-11-27
- **Changes:** [ADR 0004](0004-api-first-mvp.md). Phase 1 is still API-first, but the sync no longer runs on my laptop. This takes up the alternative 0004 rejected, in a narrower form.
- **Changed by:** [ADR 0014](0014-sync-runs-every-30-minutes.md). The sync runs every 30 minutes, not every hour. The rest stands.
- **Changed by:** [ADR 0016](0016-scheduler-and-lambda-run-the-sync.md). EventBridge Scheduler starts the sync and a Lambda function runs it, not a GitHub Actions workflow. The bucket, the budget and everything on my laptop stand.
- **Changed by:** [ADR 0019](0019-five-phases-each-ending-in-something-that-works.md). Phase 1 is the sync alone: the warehouse and dbt move to phase 3, the dashboard and the rest of the cloud work to phase 4, and photos to phase 5.
- **Changed by:** [ADR 0020](0020-duckdb-and-dbt-before-the-export.md). The warehouse and dbt come in phase 2, before the export in phase 3.
- **Changed by:** [ADR 0028](0028-a-separate-role-uploads-the-export.md). My laptop gains an upload role beside the read-only one, for the export alone, and the budget action blocks it too.

## Context

ADR 0004 made the API phase 1's only source and ran the hourly sync from launchd on my laptop. The API forgets everything past the last 50 plays, about three hours of listening, so every stretch with the laptop asleep or off risks a gap. The export fills gaps later, but not the fields only the API has, such as the playlist or album a play came from.

Collection is the one step that can't be redone. Everything after the raw zone can be rebuilt from it at any time. A laptop is the least reliable place to run the one step that has to be reliable, and the launchd job would be thrown away in phase 2 anyway.

Moving it means my first AWS account, early in phase 1. AWS has no spending cap: budgets warn, they don't stop anything. And this repo is public, so its workflow files and Actions logs can be read by anyone.

## Decision

A GitHub Actions scheduled workflow runs the sync every hour and writes each API response to one private S3 bucket. That bucket is the raw zone for API plays. `make load` on my laptop builds the warehouse from it. The warehouse, dbt and the dashboard stay local for phase 1.

MotherDuck, the nightly cloud build, Dagster and the public dashboard stay in phase 2.

## Guardrails

These are part of the decision. The setup steps are in [the runbook](../runbooks/aws-setup.md).

### Access

- **No long-lived AWS keys anywhere.** The workflow signs in with OIDC: GitHub proves to AWS which repo and branch the job is running from, and AWS hands back credentials that expire within the hour. My laptop signs in through IAM Identity Center, which also issues credentials that expire within hours.
- **One narrow role for the workflow.** It trusts only this repo's `main` branch, so forks and pull requests can't use it. It can do one thing: `s3:PutObject` under the bucket's `raw/` prefix. It can't read, list, delete or create anything.
- **Two sign-ins for my laptop.** A read-only one, limited to this bucket, for `make load`. An admin one used only to run Terraform. As built there is one sign-in, and a read-only role reached through it, which guards against mistakes but not a stolen session (see the [runbook](../runbooks/aws-setup.md)).
- **Nothing deletes from the raw zone.** No identity in daily use has delete permission, and bucket versioning keeps a copy of anything overwritten.
- **The bucket** blocks all public access, refuses requests that aren't over TLS, and encrypts at rest.
- **The root user** has MFA and no access keys, and isn't used after setup.
- **The workflow** runs only on its schedule and on manual dispatch, never on pull requests. It asks for the minimum token permissions and pins third-party actions to a commit. Spotify credentials are GitHub Actions secrets.

### Privacy

- Actions logs on a public repo are public. The workflow logs success or failure and nothing about plays: no track names, counts or timestamps. Row counts and date ranges are printed by `make load` on my laptop instead.

### Cost

Expected spend is cents a month: about 720 small uploads and well under a gigabyte stored in the first year.

- **Alerts.** A monthly AWS budget of US$5 emails me at 50% and 100% of actual spend, and when the forecast passes 100%. Cost Anomaly Detection is on. Both are free.
- **A budget that acts.** At 100% a budget action attaches a deny policy to the workflow's role, which blocks its uploads until the block is lifted: by me, or possibly by AWS when the next month's budget starts (see the [runbook](../runbooks/aws-setup.md)). This is the closest AWS has to a cap. It works from billing data that lags by up to a day, so it limits a problem; it doesn't prevent one.
- **Limits that prevent.** The workflow's role can only write objects to one prefix, so it can't start anything that bills by the hour. The job has a 15 minute timeout: a run that uses every retry takes about ten ([ADR 0013](0013-sync-workflow-uses-repo-secrets.md)). The sync refuses to upload a file over 5 MB.
- **Everything in Terraform, in one region.** There is a reviewable list of every resource that exists, and nothing is created by hand and forgotten. The state file stays on my laptop, gitignored and backed up outside the repo, because it can't go in a public one.
- **No storage surprises.** A lifecycle rule aborts unfinished multipart uploads after a day. Objects stay in S3 Standard, because the cheaper classes charge minimums on small files.
- **Bulk uploads are dry runs first.** Any import bigger than the hourly sync (the export in phase 2, photos in phase 3) first prints its file count, total size and estimated monthly cost. It uploads only with an explicit confirm flag.

## Alternatives considered

- **Keep launchd (ADR 0004 as written):** no cloud and no cost, but a gap whenever the laptop is off, and the API-only fields in those gaps are lost for good.
- **Move all of phase 2's cloud work forward:** MotherDuck, the cloud build and the public dashboard as well. The MVP roughly doubles.
- **An always-on box (Raspberry Pi or a small VPS):** the same script under cron, but another machine to patch and no managed storage.
- **Raw files in a private GitHub repo instead of S3:** free and no AWS account, but listening data sits in git history for good, and S3 arrives in phase 2 regardless.
- **AWS access keys as GitHub secrets instead of OIDC:** simpler to set up, but a leaked key works from anywhere until someone rotates it.
- **A read-only IAM user key for my laptop instead of Identity Center:** less setup, but it is a long-lived key on disk.
- **Console setup by hand instead of Terraform:** quicker for a handful of resources, but nothing records what exists.
- **Budget alerts without the action:** nothing ever blocks collection, but nothing stops a runaway upload either.

## Consequences

- Plays are collected whether or not my laptop is on, from the first cloud sync in week 3. The remaining gap risk is GitHub: scheduled workflows can start late, and GitHub disables schedules on a public repo after 60 days without a commit. The data health page still flags possible gaps.
- Phase 1 grows by a week, to six, and brings AWS, IAM, OIDC and Terraform forward from phase 2. Phase 2's cloud week shrinks to MotherDuck and the export's raw files, and its orchestration week to the nightly build and Dagster.
- launchd drops out. `make all` on my laptop loads and builds, run by hand in phase 1, so the dashboard is as fresh as the last run.
- The runner keeps nothing between runs, which changes the cursor question from the phase 1 spec. A stored cursor would need read access to the bucket. The simplest design has no cursor: fetch the last 50 every hour, land the response as delivered, and let `make load` remove the duplicates. Settle it in the week 3 ADR.
- The loader contract changes for the sync: it prints nothing about plays. `make load` prints the row count and date range.
- A failed run is visible: GitHub emails me when a scheduled workflow fails. The retry rules in the phase 1 spec still apply within a run.
- If the budget action fires, collection stops until the block is lifted. Protecting against a bill is worth a gap the export can fill.
- The refresh token lives in GitHub Actions secrets. When it expires, the fix is to re-authorise and update the secret.
- My laptop no longer holds the only copy of the raw zone, and it needs an AWS sign-in to load. CI keeps using fake data and never touches AWS.
- This is the first part of the project with a bill attached.
