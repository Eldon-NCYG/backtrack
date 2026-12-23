# 0019: Five phases, each ending in something that works

- **Status:** accepted
- **Date:** 2026-12-16
- **Changes:** the roadmap in [docs/phases/](../phases/README.md), and the phase or week that ADRs 0001 to 0005 and 0007 to 0011 give for a piece of work. Each of those decisions stands.
- **Changed by:** [ADR 0020](0020-duckdb-and-dbt-before-the-export.md). The export hadn't arrived, so DuckDB and dbt now come before it, in phase 2, and the export backfill is phase 3.
- **Changed by:** [ADR 0029](0029-the-dashboard-starts-beside-phase-3.md). The dashboard's pages are built beside the export backfill, not after it, so they are on the API plays alone until the marts are rebuilt on the whole history.

## Context

The roadmap had five phases:

- Phase 1 bundled the sync, DuckDB, dbt and a local dashboard.
- Phase 2 held the export backfill, enrichment, MotherDuck, orchestration and a public dashboard.
- Phases 3 and 4 were photos and Google Timeline.
- Phase 5 was a front end for other people: a Next.js timeline UI, a FastAPI layer over the marts, Postgres for app data, an upload flow, and Apple Music and YouTube Music adapters.

The sync is built and runs on AWS: EventBridge Scheduler starts a Lambda function that lands each response in the S3 raw zone ([ADR 0016](0016-scheduler-and-lambda-run-the-sync.md)). What is left of phase 1 is the clean-up, which deletes the GitHub Actions fallback workflow and its secrets. The lifetime export has been requested and has arrived.

I have less time for the project than when it started.

## Decision

Five phases, in this order:

1. **Scheduled sync:** the recently-played sync every 30 minutes, paused from 2 am to 8 am Auckland time, landing in the private S3 raw zone, with the alarm and the heartbeat. It is built. Its last step is the clean-up, due from 28 December 2026.
2. **Export to S3:** the extended streaming history uploaded to the S3 raw zone, with `ip_addr` dropped before the upload.
3. **DuckDB and dbt:** `make load` for the API and the export, dbt staging, intermediate and marts, and the Spotify track lookups for tracks that only the export has.
4. **Dashboard:** first the Evidence pages in the dashboard plan, built on the whole history. Then the extras: artist genres, weather, the `dim_artist` snapshot, MotherDuck, Dagster and the public dashboard.
5. **Photos and Google Timeline:** the old phases 3 and 4, as one phase.

The old phase 2 is split up: the track lookups go to phase 3, before the marts, and genres, weather, the `dim_artist` snapshot, MotherDuck, Dagster and the public dashboard go to the end of phase 4.

No phase plans other people or other music services. The old phase 5 is dropped, with its front end, its API layer, its app database, its accounts and its adapters.

Each phase's spec numbers its own steps, instead of counting weeks across the project.

## Why

- The order makes more sense to me.
- I have less time than when this started, so each phase does one job and ends with something that works, a place I could stop.
- All the raw data, the API's and then the export's, lands before anything is transformed. So the marts and the dashboard are built once, on the whole history, instead of on weeks of API plays and then reworked.
- Nobody else will use it, so the multi-user phase goes.

## Alternatives considered

- **Keep the old order:** the dashboard would be built on the API's plays alone, then reworked when the export arrived.
- **Put the export before the dashboard inside phase 1:** phase 1 would never end, and the export would stay on the laptop.

## Consequences

- Phase 1 is all but done. Only the clean-up is left.
- [ADR 0004](0004-api-first-mvp.md)'s "the export is a phase 2 backfill" still holds, but the warehouse, dbt and the dashboard leave phase 1.
- The export's `ip_addr` must now be dropped before the upload, not at load time, because S3 is storage: once uploaded, it would be stored.
- The laptop's role can only list and read the bucket (`infra/modules/raw_zone/read_role.tf`), so phase 2 needs a narrow upload permission on one export prefix, with no delete. That means a Terraform change.
- Export-only tracks carry no artist or album IDs, so phase 3's track lookups must run before the marts that need them.
- With no other users, the `user_id` convention loses its reason. That is decided separately.
- Older ADRs keep their phase numbers as written. Each one whose phase statement no longer holds gains a `Changed by` pointer to this one: ADRs 0001, 0002, 0003, 0004, 0005, 0007, 0008, 0009, 0010 and 0011.
