# 0010: Playlist as its own dimension

- **Status:** accepted
- **Date:** 2026-12-01
- **Changed by:** [ADR 0019](0019-five-phases-each-ending-in-something-that-works.md). `raw.playlists_api`, `stg_playlists` and `dim_playlist` are built in phase 3, though the sync saves the details from phase 1.
- **Changed by:** [ADR 0020](0020-duckdb-and-dbt-before-the-export.md). `raw.playlists_api`, `stg_playlists` and `dim_playlist` are built in phase 2, not phase 3.

## Context

A play carries a `context`: where playback was started from (a playlist, an album, an artist, or nothing). For a playlist, the play has only its URI. Since [ADR 0008](0008-sync-fetches-playlist-details.md), the sync saves the details of each playlist the plays came from, every hour, so the name, owner, cover and flags are in the raw zone from phase 1.

Four facts shape the model:

- **A playlist has attributes of its own.** Its name, owner and cover describe the playlist, not the play.
- **A playlist can be renamed.** Every hourly answer is saved, so the raw zone holds each name it has had. I never rename or delete my playlists, so in practice the latest name is the only one.
- **Some playlists are never readable.** Playlists made by Spotify answer 404 to an app in development mode, so they have plays but no details.
- **Most plays aren't from a playlist.** Album and artist contexts, and plays with no context, have no playlist to point at. Plays from the export (phase 2) never have a context.

## Decision

The playlist gets its own dimension, `dim_playlist`, built in phase 1:

- `raw.playlists_api` (week 3) has one row per saved answer. `stg_playlists` (week 4) keeps the latest answer for each playlist.
- `dim_playlist` (week 5) has one row per playlist played from. Its rows come from the plays: every playlist ID in `stg_plays`, left joined to `stg_playlists`. A playlist that was never readable gets a row with a null name and a null `last_fetched_at`.
- **Type 1.** The latest answer overwrites the details, so a renamed playlist shows its current name for every play. A failed lookup saves nothing, so a playlist that is deleted or made unreadable keeps its last name.
- `fct_plays.playlist_id` is a foreign key to `dim_playlist`. It is null when the play wasn't started from a playlist. `context_type` and `context_uri` stay on the fact as they are.
- Only playlists get a dimension. Album and artist contexts already have `dim_album` and `dim_artist`, and Liked Songs has nothing to describe.
- Tests: `unique` and `not_null` on `dim_playlist.playlist_id`, a `relationships` test from `fct_plays.playlist_id`, and a test that `playlist_id` is set exactly when `context_type` is `playlist`.

## Alternatives considered

- **Playlist columns on `fct_plays`:** no join. But the name repeats on every play, and plays from before and after a rename disagree.
- **Type 2 (a row per version):** keeps every name with `valid_from` and `valid_to`. But my playlists don't get renamed, and every join would need the play's time. The raw zone keeps every answer, so type 2 can be built later without losing anything.
- **Rows from the details files only:** simpler. But Spotify's playlists have no file, so their plays would point at a missing row. The `relationships` test would fail, and inner joins would drop those plays.
- **A "Not from a playlist" row instead of null:** Kimball's advice is to avoid null foreign keys, so inner joins keep every play. But "not from a playlist" is a real answer, not missing data, and a made-up row would show up as a playlist in playlist charts.
- **A general `dim_context`:** one table for every context type. But album and artist contexts would repeat `dim_album` and `dim_artist`, and the table would mix things with different columns.
- **Wait for week 9 enrichment:** the plan before ADR 0008. The details are saved from phase 1 now, so there's no reason to wait.

## Consequences

- Phase 1 gains three models: `raw.playlists_api`, `stg_playlists` and `dim_playlist`.
- Charts by playlist cover plays since the sync started. Export plays have no context, so they never have a playlist.
- A chart by playlist joins `dim_playlist`, which leaves out plays that weren't from a playlist. Totals of all plays must not be taken from that join.
- Spotify's playlists show without a name. The dashboard labels them, and the data health page counts them.
- If renames start to matter, `dim_playlist` can become type 2 from the raw zone. `fct_plays` wouldn't change.
- The fake data needs fixed playlist IDs and details files to test this. That is the fake playlists change (PR #11).
