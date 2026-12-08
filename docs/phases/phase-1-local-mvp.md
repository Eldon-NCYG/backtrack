# Phase 1: local MVP

**Goal:** collect my plays from the Spotify Web API alone, every hour whether or not my laptop is on, build the rest of the pipeline on my laptop, and answer "what have I been listening to this week?"

**Estimate:** about 6 weeks, part time.

The API can't see anything older than the last 50 plays, so history from before the first sync waits for the export in [phase 2](phase-2-automated-cloud.md). Why the API goes first: [ADR 0004](../adr/0004-api-first-mvp.md). Why the sync runs in the cloud while everything else stays local: [ADR 0005](../adr/0005-cloud-sync-in-phase-1.md).

## Scope

| Week | Deliverable | Acceptance criteria |
|---|---|---|
| 1 | Skeleton and access | Repo, Makefile, DuckDB, dbt project, CI passing on fake API responses. Fake data has its own raw zone and warehouse, so it can never mix with real plays. Spotify developer app created and a refresh token in `.env` ([runbook](../runbooks/spotify-api-setup.md)). |
| 2 | Cloud raw zone | AWS account locked down, and the raw bucket, the workflow's role and the budget created with Terraform, all to the guardrails in ADR 0005 ([runbook](../runbooks/aws-setup.md)). The runbook's checks pass: the bucket isn't public, the workflow's role can upload and do nothing else, my laptop can read and can't delete, and the budget exists with its alerts. |
| 3 | Sync | A scheduled GitHub Actions workflow runs `make sync` every hour and lands each API response in the S3 raw zone. `make load` builds `raw.plays_api` and `raw.playlists_api` from the raw zone. Re-running either adds nothing new. A transient API error is retried within the run, and a run that still fails exits non-zero. The workflow's logs say nothing about plays and never show the bucket name or an ARN, and credentials are never printed. The schedule runs at a minute other than :00, the workflow is stopped after 15 minutes, and a heartbeat alerts me when no sync has succeeded for two hours. |
| 4 | Staging | `stg_plays` with UTC timestamps and the NZ day (`date_nz`), and `stg_playlists` with each playlist's latest details. Tests on keys, nulls and accepted values. |
| 5 | Marts | `int_sessions`, `fct_plays`, `fct_sessions`, `dim_date`, `dim_playlist`, `mart_monthly_top`, each with its grain documented and tested. |
| 6 | Dashboard | Evidence running locally with the phase 1 pages in [the dashboard plan](../../dashboard/README.md): Overview, Charts, the artist, song and playlist pages, Habits and Data health. Every number counts plays, not minutes ([ADR 0011](../adr/0011-count-plays-not-minutes.md)). The data health page shows when a playlist answer was last saved, beside when a play last came from a playlist. README updated. |

The sync script itself (`make sync`, landing in a local raw zone) was built early, in week 1, so plays could be collected by hand before the AWS setup. Week 3 adds the S3 upload and the hourly workflow around it. The sync uploads only when `SYNC_TARGET=s3`, which only the workflow sets, and each response goes up as delivered ([ADR 0012](../adr/0012-uploads-are-as-delivered-and-write-once.md)). Once the plays are saved, the same run also saves the details of each playlist they were started from ([ADR 0008](../adr/0008-sync-fetches-playlist-details.md)). A playlist lookup that fails prints a warning and never fails the run.

## Done when

From a fresh clone, `make setup && make fake && make all` builds every model from fake API data. The hourly sync has run for a week without me touching it, with my laptop off for part of it, and after `make all` the dashboard shows what I played yesterday.

## Known limits

- **Gaps.** The API only holds the last 50 plays. If more than 50 tracks play between two syncs, the oldest are gone. The sync doesn't depend on my laptop, so a gap now needs the schedule to slip for about three hours of non-stop listening. That can happen: GitHub can start scheduled workflows late or drop them, most often on the hour, and it disables schedules on a public repo after 60 days without a commit. None of these is a failed run, so none sends an email. The heartbeat catches them: after two hours without a successful sync it alerts me, which leaves about an hour before non-stop listening could push plays out of the window. Any sync after the first whose 50 plays are all new is flagged as a possible gap by `make load` and shown on the data health page. The phase 2 export fills these gaps.
- **Failures and retries.** The next hourly run is the main retry. A failed sync lands nothing, and the next run fetches the same 50-play window again. Within a run, transient errors (no network, a 429 rate limit, a 5xx) are retried up to three times with a growing wait, honouring `Retry-After` on a 429. An upload to S3 is tried up to three times by the AWS SDK. It can add a file but never overwrite one: a name that is already taken fails the run. Auth errors are not retried: `invalid_grant` fails straight away and needs re-authorising by hand ([runbook](../runbooks/spotify-api-setup.md)). A run that still fails exits non-zero, and GitHub emails me about the failed workflow. The log gives the reason and nothing about plays or credentials. The `requests` timeout limits each wait for data, not a whole request, so the workflow's 15-minute limit is the cap on a run whose retries and slow answers add up. A failed playlist lookup is only a warning in a green run, and a playlist the app can't read prints nothing at all. If the sync stopped reading playlists altogether, no run would fail, so the data health page shows it instead: the last saved playlist answer falls behind the last play from a playlist.
- **First plays.** Until the export arrives, a song's first play in the warehouse is its first play since the sync started. For the first weeks, songs I've known for years show up as new on the dashboard.
- **Freshness.** Collection is hourly, but the warehouse and the dashboard update only when I run `make all` on my laptop. The nightly cloud build is phase 2.
- **Public logs.** This repo is public, so its Actions logs are too. The sync prints nothing about plays or playlists: no names, IDs, counts or timestamps. It never prints the bucket's name or an ARN either: both hold the AWS account ID. AWS's own error messages quote them, so a failed upload names the kind of error and never prints its text, and a good one doesn't print where the file went. `make load` prints the row count and date range on my laptop.
- **Cost.** AWS has no spending cap. Expected spend is cents a month, held there by the limits and alerts in ADR 0005. If the budget action fires it blocks the workflow's uploads, so collection stops until the block is lifted. The action can't be test-fired without spending the budget, so it has not been seen firing. See the [runbook](../runbooks/aws-setup.md).
- **No access log.** The bucket keeps no record of who read or wrote each object. Versioning still keeps anything overwritten. See the [runbook](../runbooks/aws-setup.md).
- **One sign-in on the laptop.** `make load` reads through a read-only role, but the role is reached through the admin sign-in. It guards against mistakes, not against someone holding that session. See the [runbook](../runbooks/aws-setup.md).
- **One writer.** DuckDB allows one writer at a time ([ADR 0002](../adr/0002-duckdb-as-warehouse.md)). The sync never touches the warehouse, so the only collision left is two local commands at once, such as `make load` during a `make build`. It fails cleanly: run it again.
- **Credentials expire.** The refresh token lasts 6 months and the developer app needs Spotify Premium. See the [runbook](../runbooks/spotify-api-setup.md). The AWS sign-in on my laptop is short-lived by design: `aws login` credentials last 12 hours and renew themselves for up to 90 days, then run `aws login` again.

## Out of scope

- The export, and any history from before the first sync (phase 2).
- `ms_played`, skips and the 30-second stream flag. The API doesn't return them (phase 2, from the export).
- MotherDuck, a cloud build and a deployed dashboard (phase 2). The only cloud pieces in phase 1 are the sync workflow and its S3 bucket.
- Orchestration beyond `make` and one scheduled workflow (phase 2).
- Genres, weather, and track metadata beyond what the API returns with each play (phase 2).
- Podcasts and audiobooks. The endpoint doesn't return them.

## Open questions

- Where are the repeats removed? The sync keeps no cursor ([ADR 0006](../adr/0006-sync-keeps-no-cursor.md)), so consecutive responses overlap. Either `make load` drops them, or `raw.plays_api` keeps one row per play per response and `stg_plays` drops them. Decide when `make load` is built.
- Does `make load` read S3 directly, or mirror the bucket to a local folder first? Decide in week 3.
- What sends the heartbeat alert? Either an external heartbeat service with a free tier, with the ping URL kept as an Actions secret, or an AWS alarm on new files in the bucket, set up with Terraform for cents a month. Either way the ping says nothing about plays. Decide in week 3.
- Where do the sync's secrets live? As repo secrets, a workflow on any branch I push can read them. In a GitHub environment limited to `main`, only a job on `main` can. But a job that uses an environment gets a different token subject (`...:environment:<name>`, not `...:ref:refs/heads/main`), so the trust policy in `infra/workflow_role.tf` would change with it. Decide in week 3, when the workflow is built.
- What is the key for `raw.plays_api`? A live response on 2026-11-28 had two different tracks with the same `played_at`, so `played_at` alone isn't enough ([data-sources.md](../data-sources.md)). `played_at` plus the track ID is the candidate. Confirm it when `make load` is built.
- Does `played_at` mark the start or the end of a play? It shifts session boundaries slightly. See [data-sources.md](../data-sources.md).
- Which Evidence? Evidence has split in two (checked 2026-12-03). The legacy version reads a local DuckDB file and builds a static site, but it is the version being replaced. The current version, Evidence Core, runs each query live against a warehouse through a server, and its docs list a MotherDuck connector but none for a local DuckDB file. On Core, phase 1 would need MotherDuck early or another way to read the file, and the phase 2 public dashboard would be a server, not a static site. Decide at the start of week 6 with a half-day spike against the fake warehouse, and record it in an ADR.
