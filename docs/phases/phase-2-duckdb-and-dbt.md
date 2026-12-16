# Phase 3: DuckDB and dbt

**Goal:** a tested star schema in DuckDB on my laptop, built from the API plays and the export in the raw zone, reaching back to my first play.

By now all the raw data has landed: the API plays since phase 1 and the export since [phase 2](phase-2-export-to-s3.md). So the marts are built once, on the whole history ([ADR 0019](../adr/0019-five-phases-each-ending-in-something-that-works.md)). Tables and grains: [the data model](../data-model.md).

## Scope

| Step | Deliverable | Acceptance criteria |
|---|---|---|
| 1 | Skeleton | The dbt project in `transform/` and the DuckDB warehouse. Fake data has its own warehouse, so it can never mix with real plays. CI builds from fake data. |
| 2 | Load | `make load` builds `raw.plays_api` and `raw.playlists_api` from the raw zone, safe to re-run: re-running adds nothing new. It builds `raw.plays_export` as a full refresh ([ADR 0003](../adr/0003-full-refresh-export-loader.md)): re-running gives identical row counts, and `ip_addr` is already gone. It reads the bucket through my laptop's read-only role, and prints each table's row count and date range. Any sync after the first whose 50 plays are all new is flagged as a possible gap. Data profiled: date range, podcast share, nulls. |
| 3 | Staging | `stg_plays` with UTC timestamps and the NZ day (`date_nz`): the export and the API unioned, and the export wins where they overlap. `ms_played`, skips and the 30-second stream flag come from the export, and podcasts are filtered out. `stg_playlists` with each playlist's latest details. Tests on keys, nulls and accepted values. |
| 4 | Track lookups | `make enrich` calls Spotify `GET /tracks/{id}` for each track that only the export has, for its ISRC, album ID, album cover and artist IDs, and caches each response in raw (`raw.tracks`). It is separate from the sync, and backs off on a 429 ([how the lookups work](#how-the-track-lookups-work)). |
| 5 | Marts | `int_sessions`, `fct_plays`, `fct_sessions`, `dim_date`, `dim_playlist`, `mart_monthly_top`, and the track, album and artist dimensions and bridges in [the data model](../data-model.md), each with its grain documented and tested. Plays are compared where the export and the API overlap, to see whether both count the same plays ([ADR 0011](../adr/0011-count-plays-not-minutes.md)). |

## Done when

From a fresh clone, `make setup && make fake && make all` builds every model from fake API data and a fake export. The real marts reach back to the export's first play.

## How the track lookups work

A lookup adds what the plays don't carry, for IDs the warehouse already holds. The plays themselves never change. Each response lands in raw (`raw.tracks` in [the architecture](../architecture.md)), and dbt joins it onto the dimensions.

Tracks that only appear in the export carry a URI and names only: no ISRC, album ID, album cover or artist IDs. Without a lookup they get no bridge rows, and their plays no `album_id` ([ADR 0007](../adr/0007-album-as-its-own-dimension.md), [ADR 0009](../adr/0009-artists-only-through-bridges.md)). API plays already have all of it, album cover included. So the lookups run before the marts that need them.

### A run

1. **Find what's missing.** Anti-join the track IDs in the warehouse against what raw already holds. This is the cache: nothing is looked up twice, re-runs are safe, and a run that stops part way picks up where it left off.
2. **Call Spotify within its limits.** The first run covers every export-only track and can take hours. Later runs only look up new tracks.
3. **Land each response as delivered,** like the sync, so staging can parse new fields later without fetching again.
4. **Unpack in dbt.** Staging parses the responses and the marts join them in.

### Spotify's limits

Checked against Spotify's docs on 2026-11-29.

- One request per track, because development mode removed the batch endpoint (`GET /tracks?ids=`). `GET /tracks/{id}` is still available.
- Development mode limits are counted per developer account, across endpoint groups Spotify doesn't publish. Going over returns HTTP 429 with `QUOTA_EXCEEDED`, and the lookups back off, honouring `Retry-After`.

### Rules

- **Separate from the sync.** Lookups are their own step (`make enrich`), never part of the sync. Plays can't be fetched again once the API forgets them, and tracks can be looked up any time. A failed or rate-limited lookup must never stop plays from landing, and lookups could count against the same limit as the sync. The one exception is playlist details, which the sync fetches itself from phase 1, after the plays are saved ([ADR 0008](../adr/0008-sync-fetches-playlist-details.md)): only the sync run knows which playlists were played, and a playlist can be renamed or deleted.
- **Land as delivered.** Each response is kept as Spotify sent it, so nothing has to be fetched again.
- **Public logs.** Like the sync, the lookups print nothing about tracks in any log that could be public: no names, IDs, ISRCs or counts.
- **Images are URLs.** Album covers are stored as links, never downloaded, and shown the way Spotify requires ([data-sources.md](../data-sources.md)).

Phase 4's genre and weather lookups are more `make enrich` steps, under the same rules.

## Known limits

- **First plays.** Until the export is loaded, a song's first play in the warehouse is its first play since the sync started, so songs I've known for years look new. The export is loaded in step 2, and the dashboard comes after this phase, so its pages see real first plays.
- **Freshness.** Collection runs every 30 minutes, but the warehouse updates only when I run `make all` on my laptop. Dagster runs it on a schedule at the end of [phase 4](phase-4-dashboard.md).
- **One writer.** DuckDB allows one writer at a time ([ADR 0002](../adr/0002-duckdb-as-warehouse.md)). The sync never touches the warehouse, so the only collision left is two local commands at once, such as `make load` during a `make build`. It fails cleanly: run it again.

## Out of scope

- The dashboard ([phase 4](phase-4-dashboard.md)).
- Artist genres and images, weather, the `dim_artist` snapshot, MotherDuck and Dagster (the end of phase 4).
- Photos and location (phase 5).

## Open questions

- Where are the repeats removed? The sync keeps no cursor ([ADR 0006](../adr/0006-sync-keeps-no-cursor.md)), so consecutive responses overlap. Either `make load` drops them, or `raw.plays_api` keeps one row per play per response and `stg_plays` drops them. Decide when `make load` is built.
- Does `make load` read S3 directly, or mirror the bucket to a local folder first? Decide when `make load` is built.
- What is the key for `raw.plays_api`? A live response on 2026-11-28 had two different tracks with the same `played_at`, so `played_at` alone isn't enough ([data-sources.md](../data-sources.md)). `played_at` plus the track ID is the candidate. Confirm it when `make load` is built.
- Does `played_at` mark the start or the end of a play? It shifts session boundaries slightly, and the union needs the answer to match plays across the two sources. See [data-sources.md](../data-sources.md).
- What does the export's earliest `ts` look like? That decides the start of `dim_date`.
- Are there exact duplicate plays (same `ts` and track) in the export? Check during profiling and decide how `stg_plays` handles them.
- Where do the lookups' responses land? The laptop's role can only read the bucket, so landing them in the S3 raw zone needs an upload permission like phase 2's. The other choice is the warehouse's `raw` schema alone.
- Should the first long lookup run go during the sync's quiet hours, from 2 am to 8 am Auckland time ([ADR 0018](../adr/0018-sync-pauses-from-2-to-8-am.md)), so it can't use up the quota the sync needs?
