# Phases

| Phase | Scope | Done when |
|---|---|---|
| 1. Scheduled sync | API sync every 30 minutes (EventBridge Scheduler + Lambda → S3), with an alarm and a heartbeat | The sync has run for a week untouched, and the clean-up has removed the fallback workflow and its secrets |
| 2. Export to S3 | The lifetime export, with `ip_addr` dropped, uploaded to the S3 raw zone after a dry run | Every file of the export is in the raw zone, with no `ip_addr` |
| 3. DuckDB and dbt | `make load` (API + export) → DuckDB → dbt staging and marts, with track lookups for the tracks only the export has | `make all` on a fresh clone builds every model from fake data, and the real marts reach back to my first play |
| 4. Dashboard | Evidence pages on the whole history, then genres, weather, MotherDuck, Dagster and a public dashboard | Yesterday's plays appear on the public dashboard with no manual steps, and it shows June 2022 |
| 5. Photos and Google Timeline | Photo metadata, then places and trips, joined to plays | The day view shows where I was, what I played and my photos, with a map |

No phase plans other people, a front end for them, or other music services ([ADR 0019](../adr/0019-five-phases-each-ending-in-something-that-works.md)).

The phase 1 sync pauses from 2 am to 8 am, Auckland time ([ADR 0018](../adr/0018-sync-pauses-from-2-to-8-am.md)).

The specs: [phase 1](phase-1-scheduled-sync.md), [phase 2](phase-2-export-to-s3.md), [phase 3](phase-3-duckdb-and-dbt.md), [phase 4](phase-4-dashboard.md) and [phase 5](phase-5-photos-and-timeline.md).
