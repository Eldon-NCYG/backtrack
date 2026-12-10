# 0013: The sync workflow keeps its secrets as repo secrets

- **Status:** accepted
- **Date:** 2026-12-09
- **Changed by:** [ADR 0015](0015-heartbeat-from-a-ping-service.md). The heartbeat adds a sixth repo secret, `HEARTBEAT_URL`. Where the secrets live is unchanged.
- **Changed by:** [ADR 0016](0016-scheduler-and-lambda-run-the-sync.md). The Spotify values and the heartbeat URL move to Parameter Store, and the repo secrets are deleted once the workflow is.

## Context

The sync workflow needs five values it must not show: the three Spotify credentials, the ARN of the role it signs in as, and the bucket's name. The ARN and the name hold the AWS account ID. [ADR 0005](0005-cloud-sync-in-phase-1.md) said they are GitHub Actions secrets, and left open which kind.

GitHub has two places for them. A repo secret can be read by a workflow on any branch pushed to this repo. An environment secret can be limited to jobs on `main`. But a job that uses an environment gets a different OIDC subject (`...:environment:<name>`, not `...:ref:refs/heads/main`), and the workflow's role trusts exactly one subject.

## Decision

The five secrets are repo secrets: `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REFRESH_TOKEN`, `SYNC_ROLE_ARN` and `RAW_BUCKET`. The sync job has no `environment`.

The workflow is built in two steps. First it runs only when started by hand, which proves the role and the upload. The hourly schedule and the heartbeat follow in their own change.

It runs one sync at a time. A run started during another waits, and GitHub keeps at most one waiting. A job is stopped after 15 minutes. A run that uses every retry takes about ten.

## Alternatives considered

- **A GitHub environment limited to `main`:** only a job on `main` could read the secrets. But the role's trust policy, its tests and the runbook would all change to the environment's subject, and a `terraform apply` would have to land before the first run. Only I can push a branch here, so the gain is small today.
- **Variables, not secrets, for the ARN and the bucket name:** they are identifiers, not credentials. But a variable isn't masked, and both hold the account ID, which must stay out of public logs.
- **A 5 minute limit,** as ADR 0005 first said: the plays are uploaded early, but a slow playlist step would be cut off and turn a run red for something the sync treats as a warning.

## Consequences

- A workflow on any branch I push can read all five secrets, the two that hold the account ID included. It can't use the AWS role: AWS refuses any job that isn't on `main`. A pull request from a fork gets no secrets at all.
- What I merge and what I push are the gate. The ruleset on `main` guards the first. Nothing guards the second but me.
- Moving to an environment later is a change to the trust policy's subject and one `terraform apply`. It is worth doing if anyone else ever gets push access.
- The Spotify secrets reach only the step that runs the sync. Packages are installed before the job signs in to AWS, and from no cache.
- Secrets are masked only as whole values, so the sign-in step also masks the account ID on its own.
- The refresh token lasts about six months. When `make auth` replaces it, the `SPOTIFY_REFRESH_TOKEN` secret must be set again.
