# 0020: DuckDB and dbt before the export

- **Status:** accepted
- **Date:** 2026-12-16
- **Changes:** [ADR 0019](0019-five-phases-each-ending-in-something-that-works.md)'s order of phases 2 and 3. Its five phases, and the rest of it, stand.
- **Changed by:** [ADR 0029](0029-the-dashboard-starts-beside-phase-3.md). The dashboard no longer comes after the export: its pages are built beside phase 3, and see first plays since the sync started until phase 3 rebuilds the marts.

## Context

[ADR 0019](0019-five-phases-each-ending-in-something-that-works.md) put the export upload in phase 2, before DuckDB and dbt in phase 3. It said the lifetime export had been requested and had arrived, but it hadn't. The extended streaming history is a separate package from Spotify's account data, and Spotify says it can take up to 30 days to deliver. So phase 2 couldn't finish until Spotify delivered it, and nothing after it could start.

## Decision

Swap phases 2 and 3:

2. **DuckDB and dbt:** the dbt project and the DuckDB warehouse, `make load` for `raw.plays_api` and `raw.playlists_api`, staging, and the marts, all built on the API plays.
3. **Export backfill:** the fake export, the upload permission, the uploader and the real upload, then `raw.plays_export`, the union into `stg_plays`, the track lookups for the tracks only the export has, and the marts rebuilt on the whole history.

Phases 1, 4 and 5 are unchanged. The export is requested during phase 2, if it hasn't been already, so it arrives before phase 3 starts.

## Why

- Phase 2 as planned waits on Spotify, and DuckDB and dbt don't need the export, so I can build them while I wait.
- The dashboard still comes after the export, so I still build it once, on the whole history.
- Adding the export to finished marts adds to them rather than redesigning them, because the data model already plans for it: a second raw table, a union in `stg_plays`, new columns and the lookups. The grain doesn't change.

## Alternatives considered

- **Keep the order and build the export steps that don't need the real file, then wait:** the fake export, the upload permission and the uploader could be built, but the phase would still end waiting on Spotify, with DuckDB and dbt waiting behind it.
- **Keep the numbers and run phase 3 alongside phase 2:** neither phase could finish until the export arrived, so neither would end in something that works.

## Consequences

- The marts are built on the API plays first, in phase 2, then rebuilt with the export in phase 3. Until then a song's first play is its first since the sync started. The dashboard comes after phase 3, so its pages never see that.
- The track lookups move with the export to phase 3, because only the tracks that the export alone has need them.
- `make load` for the API's tables is phase 2, step 2.
- ADR 0019's statement that the export had arrived was wrong. The rest of ADR 0019 stands, and it is left as written apart from a `Changed by` pointer to this one.
- Older ADRs whose ADR 0019 pointer now names the wrong phase gain a second pointer, to this one: ADRs 0002, 0003, 0004, 0005, 0007, 0009 and 0010. So do ADRs 0014, 0016 and 0018, which say the phase 2 export fills a gap.
