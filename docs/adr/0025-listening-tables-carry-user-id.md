# 0025: Tables about my listening carry `user_id`, and the catalogue and the calendar don't

- **Status:** accepted
- **Date:** 2026-12-21
- **Changes:** the convention "`user_id` on every table" in `CLAUDE.md` and [the data model](../data-model.md), and [ADR 0024](0024-staging-holds-the-play-only.md), which repeats it. The key of `stg_plays` and the rest of ADR 0024 stand.

## Context

The repo contradicted itself. The conventions in `CLAUDE.md` and in [the data model](../data-model.md) said "`user_id` on every table, even with one user". The star schema drawn in the same data model gives `user_id` to the two facts and to nothing else: `dim_track`, `dim_album`, `dim_artist`, both bridges, `dim_date` and `dim_playlist` have none.

Until now nothing forced a choice. Every table built so far is about my listening: the two raw API tables and `stg_plays`. Phase 2, step 4, builds the first tables that are about something else: the tracks, albums and artists the plays point at. The first of them are four staging models, `stg_tracks`, `stg_albums`, `stg_track_artists` and `stg_album_artists`, and each needs a key.

There is one user, and no phase plans another: [ADR 0019](0019-five-phases-each-ending-in-something-that-works.md) dropped the multi-user phase and left the convention to be "decided separately". This is that decision.

The question: which tables carry `user_id`?

## Decision

Tables about my listening carry `user_id`. Tables about the catalogue and the calendar don't. In one line: dimensions describe the catalogue, and facts describe a user's listening.

- **With `user_id`:** `stg_plays`, `stg_playlists`, `int_sessions`, `fct_plays`, `fct_sessions`, `mart_monthly_top` and `mart_track_first_play`, and on the tables about my sync: `stg_sync_runs`, `stg_response_plays`, `fct_sync_runs`, `fct_possible_gaps`, `mart_sync_days` and `mart_playlist_answers`. In each, a row is something one user did or was sent, or something that user's sync did: a play, a playlist answer, a session, a month's ranking, a song's first play. `user_id` is part of the key, and the default is still `1`. `mart_track_first_play` joined the list on 2026-12-26, when it was built ([ADR 0035](0035-a-songs-first-play-is-its-first-counted-play.md)). The six about the sync joined it on 2026-12-28, when they were built ([ADR 0037](0037-data-health-from-dbt-models-and-dbts-results-file.md)).
- **Without:** the catalogue, which is the track, album and artist models (`stg_tracks`, `stg_albums`, `stg_track_artists`, `stg_album_artists`, `dim_track`, `dim_album`, `dim_artist`) and both bridges (`bridge_track_artist`, `bridge_album_artist`). Also `dim_date` and `dim_playlist`. Each is keyed on its own ID, or on the day.
- **The raw tables are not changed.** `raw.plays_api` and `raw.playlists_api` hold what one user's sync saved, and keep the `user_id` they have.
- **`dim_playlist`** has one row per playlist ID and takes the latest answer for it, whoever's sync fetched it. `stg_playlists`, which it is built from, keeps its `user_id`.
- **The four staging models built with this ADR** read the catalogue out of `raw.plays_api` and leave its `user_id` behind: a track two users played is one row in `stg_tracks`. A test fails if one of them gains a `user_id` column.

## Why

I picked this from two options on 2026-12-21. I took the recommendation and gave no reason of my own. The recommendation's reasons:

- A track is the same track whoever plays it, so it is stored once, and every dimension has a one-column key.
- A one-column key takes dbt's built-in `unique` and `relationships` tests as they are, and a join from a fact to a dimension names one column.
- It is the star schema as it was already drawn, so only the sentence that contradicted it changes.

## Alternatives considered

- **Every table, as the rule said:** each dimension and bridge keyed on `user_id` plus its ID. The rule would hold as written. But each user would get their own copy of the catalogue, every join would carry `user_id`, every key would need the `unique` test on an expression, and the star schema would gain a column on seven tables.
- **`user_id` as a plain column on a dimension keyed by its ID alone:** this one is wrong, not only worse. A track's row would name one user while another plays the same track.

## Consequences

- The convention is reworded in `CLAUDE.md` and in the data model. The star schema needed no change.
- [ADR 0024](0024-staging-holds-the-play-only.md) says "every table carries `user_id`". That sentence no longer holds, and the ADR gains a `Changed by` pointer to this one. The key of `stg_plays` is still `user_id`, `played_at` and `track_id`.
- A new table has to be placed on one side or the other when it is designed: is a row something a user did, or a thing in the catalogue?
- If there were ever a second user, the catalogue would be shared and the plays told apart by `user_id` on the facts. Two things would need thought then: a private playlist, whose details in `dim_playlist` would be whichever user's answer came last, and `dim_date`, which is the New Zealand calendar.
- `dim_artist` takes an artist's name from whichever credit was fetched last, with no user in the choice.
