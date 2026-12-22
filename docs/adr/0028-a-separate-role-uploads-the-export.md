# 0028: The laptop uploads the export through a role of its own

- **Status:** accepted
- **Date:** 2026-12-23
- **Changes:** [ADR 0005](0005-cloud-sync-in-phase-1.md) and [ADR 0017](0017-terraform-grouped-into-modules.md). My laptop gains a second role to switch into, which can add the export's files and nothing else, and the budget action blocks it as it blocks the sync's roles. The `raw_zone` module builds the role and hands it to `cost`. The read-only role, the one sign-in, the write-once rule and the three modules stand.

## Context

Phase 3 uploads the lifetime export from my laptop to the raw zone, under `raw/spotify_export/` ([ADR 0027](0027-one-folder-per-export-delivery.md)). Nothing on my laptop could write to the bucket:

- The laptop switches into one role, `backtrack-read`. It lists the bucket and reads its objects, and `make load` uses it every day ([ADR 0005](0005-cloud-sync-in-phase-1.md), [ADR 0022](0022-make-load-tops-up-a-local-copy.md)).
- One role can write, the sync function's, and only the Lambda service can use it. It may add an object under `raw/`, and only when the upload sends `If-None-Match`, so it can never overwrite one ([ADR 0012](0012-uploads-are-as-delivered-and-write-once.md)).
- The admin sign-in can do anything. It is for Terraform, and the read role is there so that `make load` never uses it.
- When the month's budget is spent, the budget action blocks the sync's two roles ([ADR 0005](0005-cloud-sync-in-phase-1.md), [ADR 0016](0016-scheduler-and-lambda-run-the-sync.md)).

The phase 3 spec left the question open. Which role uploads the export?

## Decision

- **A separate upload role.** The role is `backtrack-upload`, built in the `raw_zone` module beside the read role. The laptop switches into it only for the upload, as it switches into `backtrack-read` for the load.
- **One action, one prefix.** It may `s3:PutObject` under `raw/spotify_export/` and nothing else. It can't read, list or delete, and it can't write anywhere else in the bucket: not under `raw/spotify_api/`, where the sync's files are.
- **Write-once.** The upload must send `If-None-Match`, the condition the sync's role has ([ADR 0012](0012-uploads-are-as-delivered-and-write-once.md)). S3 refuses a name that is taken, and an upload without the header is not allowed at all.
- **The same trust rule as the read role.** Only my own sign-in can become it: any session of the role `aws login` signs in to, and nothing else. The two roles share one trust document, so the rules can't drift apart.
- **The budget action blocks it too.** It joins the sync's two roles in the list the budget action stops, so a spent budget stops an export upload as it stops the sync.
- **A profile of its own.** The laptop reaches the role through a third profile, `backtrack-upload`. `.env` keeps `AWS_PROFILE=backtrack-read` for reading and gains `UPLOAD_PROFILE=backtrack-upload` for the upload, so a command that reads can never pick up the profile that writes.

## Why

I picked this from two options on 2026-12-22. I took the recommendation and gave no reason of my own. The recommendation's reasons:

- The role `make load` uses every day stays read-only, so a bug in loading still can't change the raw zone.
- The permission to write is held only by a role that nothing uses but the upload, and an export is uploaded once.

## Alternatives considered

- **One more permission on `backtrack-read`:** Less Terraform, and no third profile on the laptop. But the role `make load` uses every day could then write to the bucket, and an object added by mistake can't be removed by anything in daily use.

## Consequences

- [ADR 0005](0005-cloud-sync-in-phase-1.md) and [ADR 0017](0017-terraform-grouped-into-modules.md) each gain a `Changed by` pointer to this ADR. [ADR 0012](0012-uploads-are-as-delivered-and-write-once.md) stands, and its write-once rule now covers a second writer.
- The phase 3 spec's question on the upload's role is answered.
- Two roles can add to the bucket, each only under a name that is free. Still nothing in daily use can overwrite or delete.
- The laptop has three profiles. `backtrack-admin` signs in, and `backtrack-read` and `backtrack-upload` each switch into a role using that sign-in. `aws login` is never run with either of those two.
- Like the read role, the upload role guards against mistakes, not against someone holding the admin session.
- The upload role can't read, so it can't check what it wrote. A check of the upload reads the bucket through the read role.
- The budget action's list is three roles, and `infra/main.tf` builds it from two modules: the sync's two roles, then this one. So `raw_zone` hands a value straight to `cost`. The wiring still goes one way.
- Nothing is applied by the change that writes the role. The `terraform apply` waits until the uploader is built, so the role exists once there is something to use it. That apply adds the role and its policy, and changes the budget action, the Budgets role and its policy in place. Nothing is destroyed or replaced.
- What the role allows is proved by the export's own upload, not by a test object: an object can't be removed again. What it refuses is proved by two test uploads that must fail, in [the runbook](../runbooks/aws-setup.md).
- The track lookups (phase 3, step 7) may want to land in the bucket too. This role can't do that: its prefix is the export's. Whether they get a permission of their own is decided when they are built.
