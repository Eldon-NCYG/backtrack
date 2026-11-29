# Phase 2: backfill, automated + cloud

**Goal:** my whole listening history is in, the pipeline runs itself off my laptop, and the dashboard is public.

**Estimate:** about 5 weeks, part time.

## Scope

| Week | Deliverable | Acceptance criteria |
|---|---|---|
| 7 | Backfill | The export loader builds `raw.plays_export` from the real export. Re-running gives identical row counts. `ip_addr` is never stored. Data profiled: date range, podcast share, nulls. `stg_plays` unions export and API; the export wins where they overlap. The 30-second stream flag is added. Time machine and eras dashboard pages. |
| 8 | Cloud | The export's raw files join the API plays in the S3 raw zone from phase 1, uploaded after a dry run ([ADR 0005](../adr/0005-cloud-sync-in-phase-1.md)). Warehouse on MotherDuck. |
| 9 | Enrichment | Track metadata (including ISRC) for tracks that only appear in the export, MusicBrainz genres, hourly weather. `dim_artist` as a dbt snapshot. |
| 10 | Orchestration | GitHub Actions adds a nightly build beside the hourly sync from phase 1. Then Dagster takes over both, with retries, backfills and failure alerts. |
| 11 | Ship | Public dashboard, the data health page extended to cover the export and enrichment, yearly totals reconciled against stats.fm with differences explained. |

## Done when

The dashboard shows what I played in June 2022, and yesterday's plays appear on the public dashboard with no manual steps.

## Before starting

Request the export a week or two before phase 1 ends, because it takes days to arrive. It must be requested after the hourly sync started, so the two overlap and the export fills any gaps the hourly sync left. See [the runbook](../runbooks/request-spotify-export.md).

## Out of scope

Photos, location, the front end and other users (phases 3 to 5).

## Open questions

- What does the export's earliest `ts` look like? That decides the start of `dim_date`.
- Are there exact duplicate plays (same `ts` and track) in the export? Check during profiling and decide how `stg_plays` handles them.
- Does API `played_at` mark the start or the end of a play? The union needs the answer to match plays across the two sources. See [data-sources.md](../data-sources.md).
- Spotify's development mode stopped returning artist `popularity` and `followers` in 2026. What does the `dim_artist` snapshot track without them?
- Development mode removed the batch endpoints (`GET /tracks?ids=`). Enrichment is one request per track, so it needs rate limiting and a cache.
