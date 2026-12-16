# Phase 2: DuckDB and dbt

**Goal:** a tested star schema in DuckDB on my laptop, built from the API plays in the raw zone, holding every play since the first sync.

The sync has saved plays since phase 1, and DuckDB and dbt don't need the export, so they come first, on the API plays alone ([ADR 0020](../adr/0020-duckdb-and-dbt-before-the-export.md)). [Phase 3](phase-3-export-backfill.md) adds the export to the same marts, and the dashboard comes after that, so it is still built once, on the whole history ([ADR 0019](../adr/0019-five-phases-each-ending-in-something-that-works.md)). Tables and grains: [the data model](../data-model.md).

## During this phase

Request the export now, if it hasn't been requested yet, so it arrives before phase 3 starts ([runbook](../runbooks/request-spotify-export.md)). Spotify says it can take up to 30 days.

## Scope

| Step | Deliverable | Acceptance criteria |
|---|---|---|
| 1 | Skeleton | The dbt project in `transform/` and the DuckDB warehouse. Fake data has its own warehouse, so it can never mix with real plays. CI builds from fake data. |
| 2 | Load | `make load` builds `raw.plays_api` and `raw.playlists_api` from the raw zone, safe to re-run: re-running adds nothing new. It reads the bucket through my laptop's read-only role, and prints each table's row count and date range. Any sync after the first whose 50 plays are all new is flagged as a possible gap. Data profiled: date range and nulls. |
| 3 | Staging | `stg_plays` from the API plays, with UTC timestamps and the NZ day (`date_nz`). `stg_playlists` with each playlist's latest details. Tests on keys, nulls and accepted values. |
| 4 | Marts | `int_sessions`, `fct_plays`, `fct_sessions`, `dim_date`, `dim_playlist`, `mart_monthly_top`, and the track, album and artist dimensions and bridges in [the data model](../data-model.md), each with its grain documented and tested. `dim_date` starts at the sync's first play. |

## Done when

From a fresh clone, `make setup && make fake && make all` builds every model from fake API data. The real marts hold every play since the first sync.

## Known limits

- **First plays.** Until phase 3 loads the export, a song's first play in the warehouse is its first play since the sync started, so songs I've known for years look new. That's harmless here: the dashboard comes after phase 3, so its pages see real first plays.
- **Freshness.** Collection runs every 30 minutes, but the warehouse updates only when I run `make all` on my laptop. Dagster runs it on a schedule at the end of [phase 4](phase-4-dashboard.md).
- **One writer.** DuckDB allows one writer at a time ([ADR 0002](../adr/0002-duckdb-as-warehouse.md)). The sync never touches the warehouse, so the only collision left is two local commands at once, such as `make load` during a `make build`. It fails cleanly: run it again.

## Out of scope

- The export and everything built on it (phase 3): its upload, `raw.plays_export`, the union in `stg_plays`, `ms_played`, skips and the 30-second stream flag, and the track lookups for the tracks only the export has.
- The dashboard ([phase 4](phase-4-dashboard.md)).
- Artist genres and images, weather, the `dim_artist` snapshot, MotherDuck and Dagster (the end of phase 4).
- Photos and location (phase 5).

## Open questions

- Where are the repeats removed? The sync keeps no cursor ([ADR 0006](../adr/0006-sync-keeps-no-cursor.md)), so consecutive responses overlap. Either `make load` drops them, or `raw.plays_api` keeps one row per play per response and `stg_plays` drops them. Decide when `make load` is built.
- Does `make load` read S3 directly, or mirror the bucket to a local folder first? Decide when `make load` is built.
- What is the key for `raw.plays_api`? A live response on 2026-11-28 had two different tracks with the same `played_at`, so `played_at` alone isn't enough ([data-sources.md](../data-sources.md)). `played_at` plus the track ID is the candidate. Confirm it when `make load` is built.
- Does `played_at` mark the start or the end of a play? It shifts session boundaries slightly, and phase 3 needs the answer to match plays across the two sources. See [data-sources.md](../data-sources.md).
