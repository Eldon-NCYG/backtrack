# 0024: `stg_plays` holds the play only, and tracks, albums and artists get their own staging models

- **Status:** accepted
- **Date:** 2026-12-21
- **Changed by:** [ADR 0025](0025-listening-tables-carry-user-id.md). Not every table carries `user_id`: the track, album and artist models this ADR hands to step 4 have none. The key of `stg_plays` stands.
- **Changed by:** [ADR 0032](0032-one-row-per-play-from-the-api-and-the-export.md). `stg_plays` reads the export as well as the API: `source` is `api` or `export`, and `ms_played`, `skipped` and `is_stream` join the eleven columns listed below. It still holds the play only, on the same key.

## Context

`stg_plays` is the first dbt model: phase 2, step 3. It reads `raw.plays_api`, which has one row for every play in every saved response ([ADR 0021](0021-staging-removes-the-repeats.md)). Each row carries the whole play as JSON in `item`: the play's time, what it was started from, and a full `track` object with its album and its artists inside it.

Step 4 needs all of that: `fct_plays` needs the play, and the track, album and artist dimensions and the bridges need the rest ([data model](../data-model.md)). So the first model has to settle how much of the JSON it unpacks. **Staging** is the dbt layer that renames, casts and filters, one model per source concept and with no joins. The rule doesn't say whether a play and the track inside it are one concept or two.

The question: where do you unpack nested JSON?

## Decision

`stg_plays` holds the play only. It has one row per music play and these columns: `user_id`, `played_at`, `date_nz`, `track_id`, `album_id`, `context_type`, `context_uri`, `playlist_id`, `source`, and the kept copy's `fetched_at` and `source_file`. The track, the album and the artists are in it as IDs. Their names and other details get their own staging models in step 4, each read from the same `raw.plays_api` and each keeping the newest copy of its own thing ([ADR 0007](0007-album-as-its-own-dimension.md) already expects one for tracks and one for albums).

How the model does it:

- **The key.** A play is one `user_id`, `played_at` and `track_id`. ADR 0021 said `played_at` plus the track ID. With one user that is the same thing, and every table carries `user_id`.
- **The kept copy.** Of the copies of a play, the one fetched last. Two copies with the same `fetched_at` tie-break on `source_file`, then `position`, so the kept row never depends on row order.
- **Dropped rows.** A row with no `played_at` or no track ID can't be told apart from another play, so it stops here. `make load` prints how many there are.
- **The NZ day.** `date_nz` is `cast(played_at at time zone 'Pacific/Auckland' as date)`. A plain `cast(played_at as date)` uses the session's time zone: right on my laptop in Auckland, and a day out in CI, which runs in UTC, for any play in the New Zealand morning. No model may rely on the session time zone. `played_at` stays a `timestamptz`, unchanged from raw.
- **The playlist.** `playlist_id` is the ID at the end of `context_uri` when `context_type` is `playlist`, and null otherwise ([ADR 0010](0010-playlist-as-its-own-dimension.md)). A singular test fails if that is broken either way.
- **The source.** `source` is `api`. Phase 3 adds `export`.
- **A view, in `staging`.** A **materialisation** is how dbt stores a model: as a view (the query runs on every read) or as a table (the rows are stored at build time). Staging models are views ([dbt docs](https://docs.getdbt.com/docs/build/materializations)), so `stg_plays` always shows what the last `make load` loaded. dbt would put a model with `schema: staging` in `main_staging`. A `generate_schema_name` macro makes it use the name as written ([dbt docs](https://docs.getdbt.com/docs/build/custom-schemas)).
- **The key's test.** The built-in `unique` test takes one column, and the key is three. It is given one expression that joins the three, and each key column has `not_null`. The expression uses `epoch_us(played_at)`, not the timestamp as text, so it doesn't depend on the session time zone either.
- **Known context types only.** `context_type` has an `accepted_values` test for `playlist`, `album` and `artist`, and a null passes. Another type in real data fails the build on purpose, and is then added by name.

## Why

I picked "the play only" from three options on 2026-12-20. I took the recommendation, and when asked again for this ADR I gave no reason of my own. The recommendation's reasons:

- The model is small and is exactly the play grain: every column is a fact about the play, and nothing about a track is repeated on each of its plays.
- It matches phase 3. The export's rows join in with a track URI and names only, and no JSON, so a `stg_plays` that carried the track would have columns only one source could fill.
- Staging hands typed, named columns to the next layer. A track is its own source concept, so it gets its own model, as the layer rule says.

## Alternatives considered

- **Carry the `track` JSON along:** the play's columns plus one JSON column. Step 4 would unpack tracks from `stg_plays`, so the repeats would be removed once. But staging would hand an untyped blob to the next layer, and export rows would have none.
- **Everything flat:** the play's columns plus the track's name, ISRC and duration, the album's name and release date, and the artists as list columns. All the renaming and casting would happen in one model. But the table would be wide, a track's details would repeat on every play, and the artists would still have to be unpacked later, because a row per artist would change the grain.

## Consequences

- Until step 4, `stg_plays` shows IDs with no names.
- The repeats are removed more than once: each of step 4's staging models reads `raw.plays_api` and keeps the newest copy of its own thing. That is the cost of not carrying the JSON along.
- `fct_plays` takes its play columns straight from `stg_plays`, and the union with the export in phase 3 adds rows with the same columns.
- Every read of the view runs the dedup again. That is cheap here: the raw table grows by up to 50 rows a run. The marts in step 4 are tables, because the dashboard reads them.
- A key of more than one column is tested with the built-in `unique` on an expression. Step 4's bridges will meet the same question.
- A new context type in real data stops `make build` until it is added to the test and to [data-sources.md](../data-sources.md).
- `stg_playlists` is the next model. `make docs` is its own change after the staging models.
