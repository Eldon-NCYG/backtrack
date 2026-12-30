# Data model

Column-level docs live in the dbt `.yml` files. `make docs` is its own change after the staging models (step 3 of phase 2): it will browse them with lineage. This page covers the shape and the grain of each table.

## Layers

| Schema | Written by | Purpose |
|---|---|---|
| `raw` | Python loaders | Source data as delivered. Never edited by dbt. |
| `staging` | dbt | One model per source concept. Rename, cast, filter. No joins. |
| `intermediate` | dbt | Logic that more than one mart reads, written once. So far the session rule. |
| `marts` | dbt | Facts and dimensions the dashboard reads. |

## Phase 2 and 3 models

Phase 1 lands the API plays in the raw zone. Phase 2 builds the warehouse from them ([phase 2 spec](phases/phase-2-duckdb-and-dbt.md)), and phase 3 uploads the export, loads it and rebuilds the marts on the whole history ([phase 3 spec](phases/phase-3-export-backfill.md)).

| Model | Grain | Built in |
|---|---|---|
| `raw.plays_api` | One row per play per saved response | Phase 2, step 2 |
| `raw.playlists_api` | One row per playlist answer saved by the sync | Phase 2, step 2 |
| `stg_plays` | One music play | Phase 2, step 3 |
| `stg_playlists` | One playlist per user, from its latest answer | Phase 2, step 3 |
| `stg_tracks` | One track | Phase 2, step 4 |
| `stg_albums` | One album | Phase 2, step 4 |
| `stg_track_artists` | One artist credit on a track | Phase 2, step 4 |
| `stg_album_artists` | One artist credit on an album | Phase 2, step 4 |
| `int_sessions` | One play, with the session it is in (new session after more than 30 min without a play) | Phase 2, step 4 |
| `fct_plays` | One play | Phase 2, step 4 |
| `dim_track` | One track | Phase 2, step 4 |
| `dim_album` | One album release | Phase 2, step 4 |
| `dim_artist` | One artist | Phase 2, step 4 |
| `bridge_track_artist` | One track–artist pair | Phase 2, step 4 |
| `bridge_album_artist` | One album–artist pair | Phase 2, step 4 |
| `dim_playlist` | One playlist played from | Phase 2, step 4 |
| `fct_sessions` | One listening session | Phase 2, step 4 |
| `dim_date` | One NZ calendar day | Phase 2, step 4 |
| `mart_monthly_top` | One track per user per NZ month, ranked | Phase 2, step 4 |
| `raw.plays_export` | One record in the newest delivery of the export: a track, a podcast episode or an audiobook chapter | Phase 3, step 5 |
| `raw.tracks` | One lookup answer per track that only the export has | Phase 3, step 7 |

`make load` builds the two API raw tables, the export's and the track lookups'. `raw.plays_api` keeps every copy of a play: the sync keeps no cursor, so a play is in each response until 50 newer plays push it out, and `stg_plays` removes the repeats on `played_at` plus the track ID ([ADR 0021](adr/0021-staging-removes-the-repeats.md)). Each row says where it came from: `source_file` (the file's path in the raw zone), `fetched_at` and `position` (0 is the first item, the newest play). Beside those are `user_id`, `played_at`, `track_id`, the whole play as JSON in `item`, and `loaded_at`. `raw.playlists_api` has one row per answer file: `user_id`, `fetched_at`, `playlist_id`, the answer as JSON in `answer`, `source_file` and `loaded_at`.

`raw.plays_export` is built: `make load` builds it as a full refresh, with one row per record in the newest delivery of the export ([ADR 0003](adr/0003-full-refresh-export-loader.md), [ADR 0027](adr/0027-one-folder-per-export-delivery.md)). The record is kept whole as JSON in `record`. Beside it are `user_id`, `delivery_date` (the day in the delivery folder's name), `source_file`, `position` (the record's place in its file, from 0), `ts` (the record's `ts` as a UTC timestamp), `track_uri` (null for a podcast episode or an audiobook chapter) and `loaded_at`. The real export is loaded into it. `stg_plays` reads it: its music records join the API's plays there (phase 3, step 6, [ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)).

`raw.tracks` is built: `make load` builds it as a full refresh, with one row per answer `make enrich` has saved, read from the raw zone on my laptop ([ADR 0031](adr/0031-track-lookups-land-on-the-laptop-only.md)). The answer is kept whole as JSON in `answer`. Beside it are `track_id` (the ID that was asked for, from the file's name: the `id` inside the answer can be another one), `found` (false for a track Spotify answered 404 for, from the file's folder), `source_file` and `loaded_at`. It has no `user_id`: a track is the same track whoever plays it ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)). A track has at most one answer, and an answer carries no fetch time, so there is no newest copy to pick among lookups. The first real run of `make enrich CONFIRM=1` has happened and stopped on Spotify's quota, so on my real warehouse the table holds the answers saved so far. The catalogue's four staging models read its found answers (phase 3, step 8, [ADR 0033](adr/0033-the-catalogue-reads-the-track-lookups.md)).

`stg_plays` is built: a view in `staging` with one row for each `user_id`, `played_at` and `track_id`. It keeps the copy of each play that was fetched last and drops the rows with no `played_at` or no track ID. It holds the play only: `user_id`, `played_at`, `date_nz`, `hour_nz`, `track_id`, `album_id`, `context_type`, `context_uri`, `playlist_id`, `source`, `ms_played`, `skipped`, `is_stream`, and the kept copy's `fetched_at` and `source_file`. `date_nz` is the play's day in New Zealand, and `hour_nz` its hour of the day there, from 0 to 23. Track, album and artist details are in their own staging models ([ADR 0024](adr/0024-staging-holds-the-play-only.md)).

`stg_plays` holds the two sources together: the API's plays and the export's music records, one row per play ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)). The rules:

- **A play both sources have is one row.** An API play and an export record are the same play when the user and the track ID are the same and the API's `played_at` is within 1 second of the export's `ts`, either way, exactly 1 second included. Both times mark the end of the play. The row has `source` `export`, the export's time as `played_at`, the export's `ms_played`, `skipped` and `is_stream`, and the API's `context_type`, `context_uri`, `playlist_id` and `album_id`.
- **A play only one source has is kept.** One only the API has has `source` `api` and null in `ms_played`, `skipped` and `is_stream`. One only the export has has `source` `export` and null in `album_id` and the three context columns.
- **A record matches at most one play, and a play at most one record.** Each looks for the nearest of the other source, and a match needs both to pick each other. When two are equally near, an API play picks the earlier record and a record picks the later play.
- **The export's duplicates collapse.** Records equal in every field become one. Of the records with the same `ts` and track that differ elsewhere, the one with the largest `ms_played` is kept, then the one in the file whose name sorts first, then the one earliest in its file.
- **Podcasts and audiobooks are filtered out:** a record with no track URI is not a music play. A record with no `ts` is dropped too.
- `is_stream` is true when `ms_played` is 30,000 or more. `fetched_at` is the API's fetch time whenever the API has the play, and null for a play only the export has. `source_file` is the export's file for a play the export has.

The match has no join: the two sources are put one under the other and window functions look along each user's plays of one track, in time order. The union is built and tested on fake data. The first real build of the whole history has run: a real `make all` passed on it, every model and every test.

Two known limits of the match ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)). The first one does occur in my real history:

- When an API play has two records of the same track within 1 second of it, at different seconds, the nearer record takes its context, even when that record is a skip and the other one is the counted play. The count is right either way, and the playlist may sit on the wrong one of the two rows.
- The match is one round of nearest picks. In a chain, two plays and two records of one track inside two seconds, a play and a record can both be left unmatched, as rows of their own.

`stg_tracks`, `stg_albums`, `stg_track_artists` and `stg_album_artists` are built: four views in `staging` that read the catalogue out of the plays. Each reads the same rows of `raw.plays_api` as `stg_plays` and keeps the copy of its own thing that was fetched last, by the same rule, so a track and its credits come from one copy. None has a `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)). `stg_tracks` reads `raw.plays_export` too, for the tracks only the export has ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)).

All four read the track lookups' found answers in `raw.tracks` as well ([ADR 0033](adr/0033-the-catalogue-reads-the-track-lookups.md)). A found answer is a whole track, in the shape of the track inside a play, so a track only the export has gets its ISRC, its length, its album and its artists from it. The rules:

- **The API's copy wins, then a lookup's answer, then the export's name.** A track the API has returned keeps the API's newest copy. A track it never returned is read from its answer, when Spotify had the track. A track with no answer yet, or one Spotify answered "not found" for, is the name on the export's newest record and nothing else.
- **A lookup's row is keyed on the ID that was asked for,** `raw.tracks.track_id`, which is the ID the export's plays carry. The `id` inside an answer can be another one, when Spotify has relinked the track, and no model reads it.
- **An album keeps the API's copy too.** An album only answers carry, one for each of its tracks that was looked up, is read from the answer whose file name sorts last, so every build keeps the same one.
- **A track and its credits come from one copy, and so do an album and its credits,** whichever source the copy is from. Each model puts the API's copies and the answers one under the other and the one shared macro picks, so there is no join.
- A row read from an answer has no `fetched_at`: an answer carries no fetch time. Its `source_file` is the answer's file.

This is built and tested on fake data. The first real lookups are loaded: on my real warehouse a track only the export has that has a found answer is read from it, and one not looked up yet is still a name (`stg_tracks.source` is `export`).

- `stg_tracks` has one row for each `track_id`. Its columns: `track_id`, `track_uri`, `track_name`, `isrc`, `duration_ms`, `album_id`, `source`, `fetched_at`, `source_file`. `source` is `api` for a track the API has returned, `lookup` for a track read from a lookup's answer and `export` for a track known only by the name the export gives it. An `export` track has its URI and the name on its newest record, and null in `isrc`, `duration_ms`, `album_id` and `fetched_at`. It has no row in the two credits models: the export has artist names and no artist IDs. A `lookup` track has everything but a `fetched_at`, and its `track_uri` is the URI of the ID that was asked for. When the kept copy's name is null or blank, as in an answer for a track Spotify has pulled, the track takes the name its newest export record gives it, if the export names it, and has no name otherwise. The rest of the row stays the kept copy's, and a length of 0 is read as no length ([ADR 0033](adr/0033-the-catalogue-reads-the-track-lookups.md)).
- `stg_albums` has one row for each `album_id`. Its columns: `album_id`, `album_name`, `album_type`, `release_date`, `release_date_precision`, `release_year`, `total_tracks`, `album_image_url`, `fetched_at`, `source_file`. `release_date` is the text Spotify sends, which is a date, a month or a year alone, and `release_year` is its first four characters. `album_image_url` is the first image, and null when there are none. `fetched_at` is null for an album read from a lookup's answer.
- `stg_track_artists` has one row for each artist credit on a track, a `track_id` and an `artist_id`. Its columns: `track_id`, `artist_id`, `artist_name`, `artist_position`, `fetched_at`. `artist_position` counts from 0, the primary artist.
- `stg_album_artists` has one row for each artist credit on an album, an `album_id` and an `artist_id`, from the album's own list. Its columns: `album_id`, `artist_id`, `artist_name`, `artist_position`, `fetched_at`.

`dim_track`, `dim_album`, `dim_artist`, `bridge_track_artist` and `bridge_album_artist` are built: five tables in `marts`, the first of the star schema below. Each reads the four staging views above and is made again, whole, on every build. None has a `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)).

- `dim_track` has one row for each `track_id`. Its columns: `track_id`, `track_uri`, `isrc`, `track_name`, `album_id`, `duration_ms`. It has the rows of `stg_tracks`. A track only the export has is a row too, so every play finds its track. With a found lookup answer it has its ISRC, its album and its length, and its rows in `bridge_track_artist`. With no answer, or a not-found one, it has its URI and its name and nothing else, and no rows in the bridge.
- `dim_album` has one row for each `album_id`. Its columns: `album_id`, `album_name`, `album_type`, `release_year`, `total_tracks`, `album_image_url`. It has the rows of `stg_albums`.
- `dim_artist` has one row for each `artist_id`. Its columns: `artist_id`, `artist_name`. It holds every artist in either credits model, once, so a compilation's album artist, who is on no track, is there. The name is the one on the credit fetched last. A credit read from a lookup's answer has no fetch time and comes after every credit that has one, so the API's name for an artist wins over a lookup's. Credits tie on the fetch time all the time, because one play credits an artist on the track and on its album at the same instant, so a tie goes to a track's credit before an album's, then to the highest track or album ID, then to the highest name. The row never depends on the order the credits are read in.
- `bridge_track_artist` has one row for each track–artist pair, a `track_id` and an `artist_id`. Its columns: `track_id`, `artist_id`, `artist_position`. It has the rows of `stg_track_artists`.
- `bridge_album_artist` has one row for each album–artist pair, an `album_id` and an `artist_id`. Its columns: `album_id`, `artist_id`, `artist_position`. It has the rows of `stg_album_artists`.

DuckDB is not asked to enforce a key or a foreign key, so dbt tests do it. Each table's key is tested. A `relationships` test checks both bridges against `dim_artist`, each bridge against its track or album, and `dim_track.album_id` against `dim_album`. Two more tests fail any track, and any album, that doesn't have exactly one position-0 row in its bridge, so a track with no artists stops the build. The track's test leaves out one kind of track: a track known only by the export's name (`stg_tracks.source` is `export`), while the bridge holds no credit for it. That is a track with no lookup answer yet, or a not-found one. A track a lookup's answer describes is held to the test, as the API's are ([ADR 0033](adr/0033-the-catalogue-reads-the-track-lookups.md)).

`dim_date` is built: a table in `marts` with one row for each New Zealand calendar day, a `date_day`. Its columns: `date_day`, `week_start`, `year_month`, `year`, `month`, `day_of_week`, `day_name`, `is_weekend`. The days are counted, not read off the plays (a date spine). It starts on the day of the first play and ends on the day of the last sync that was loaded, the newest `fetched_at` in `stg_plays` as a New Zealand day. So a day with no plays has a row and shows as zero, and the quiet days after the last play are there too. That zero is true as long as the sync kept up: a response holds the last 50 plays, so more than 50 plays between two syncs loses some, and `make load` prints the possible gaps ([ADR 0006](adr/0006-sync-keeps-no-cursor.md)). `week_start` is the Monday, `day_of_week` runs from 1 for Monday to 7 for Sunday, `year_month` is text like `2026-11`, and `is_weekend` is true on Saturday and Sunday. Nothing in it reads the clock or the session's time zone, so the same plays give the same table wherever and whenever it is built. Its key is tested, and it has no `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)). Phase 3 left both ends' rules as they were ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)). The first play is the export's once the export is loaded, so the table starts years earlier. A play only the export has carries no `fetched_at`, so it never moves the last day, and a play both sources have keeps the API's. A warehouse with export plays and no API play at all would have no last day and no rows: it can't happen here, where the sync was running before the export was asked for. An export play on a later day than the last sync that was loaded would have no day here either, and the `relationships` test from `fct_plays.date_nz` would fail the build.

`int_sessions`, `fct_sessions` and `fct_plays` are built: a view in `intermediate` and two tables in `marts`, the sessions and the two facts of the star schema below. All three carry `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)).

- `int_sessions` has one row for each play, a `user_id`, `played_at` and `track_id`, with the session the play is in. Its columns: `user_id`, `played_at`, `track_id`, `session_id`, `session_started_at`. A play starts a new session when it is the user's first, or when its `played_at` is more than 30 minutes after the play before. Exactly 30 minutes is the same session. Plays are put in order by `played_at`, then `track_id`, within one user, so two tracks with the same `played_at` are in one session and two users never share one. Every play is in a session, whether or not it counts as a play. It is an intermediate model: the rule is written once, and both facts have it. `fct_plays` reads it, and `fct_sessions` is made from `fct_plays`.
- `fct_sessions` has one row for each listening session, a `session_id`. Its columns: `session_id`, `user_id`, `started_at`, `ended_at`, `date_nz`, `tracks_played`, `skips`. `started_at` and `ended_at` are the session's first and last `played_at`, and `date_nz` is its first play's day, so a session that runs past midnight keeps the day it began on. A session is made of every play in it, counted or not. `tracks_played` is how many of them count, and can be 0. `skips` is how many the export says were skipped, and null when no play of the session says, as in a session of plays only the API has. It has no length column: `played_at` marks the end of a play, so `ms_played` could give minutes listened, and nothing builds that ([ADR 0011](adr/0011-count-plays-not-minutes.md)). The dashboard works out a session's length from the two instants, the time from its first play to its last ([ADR 0036](adr/0036-a-sessions-length-is-the-time-from-its-first-play-to-its-last.md)).
- `fct_plays` has one row for each play, a `user_id`, `played_at` and `track_id`. Its columns: `user_id`, `played_at`, `date_nz`, `hour_nz`, `track_id`, `album_id`, `session_id`, `context_type`, `context_uri`, `playlist_id`, `source`, `ms_played`, `skipped`, `is_stream`, `is_counted`. It has exactly the plays of `stg_plays`, each with its session. `hour_nz` is the hour of the day in New Zealand, from 0 to 23, carried from `stg_plays` as it is: the dashboard's listening clock counts plays by it. `album_id` is the play's own for a play the API has, and its track's for a play only the export has, since the export gives no album ID ([ADR 0033](adr/0033-the-catalogue-reads-the-track-lookups.md)). It has no `play_id`: the key is the play's own three columns. `is_counted` says whether the play counts as a play ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)): true for a play only the API has, because the API lists a play only when it counts, and for a play the export has, true when it ran 30 seconds or more and was not skipped. A skipped or a short play is a row here with `is_counted` false, and no count includes it.

`session_id` is a hash: the `md5` of `user_id`, a `|` and `epoch_us` of the session's first `played_at`, so it is text ([ADR 0026](adr/0026-a-new-session-after-30-minutes.md)). `epoch_us` is the instant as a whole number of microseconds. The timestamp as text would follow the session's time zone, and the same session would get one ID on my laptop and another in CI. A session's ID changes only when its first play changes. A session added earlier, which ends more than 30 minutes before the next one starts, changes no ID, and phase 3 adds years of those. A new play 30 minutes or less before a session's first play becomes its first play, so that ID changes. A new play between two sessions, 30 minutes or less from both, joins them into one instead, which keeps the earlier ID and drops the later one. One track longer than 30 minutes splits a session in two: a known limit, which phase 3 left as it is ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)). The same ADR moves the `played_at` of a play both sources have to the export's second, so that play's key changes on the first build after the export is loaded, and so does a session's ID when the play is its first.

Each key is tested: `session_id` on `fct_sessions`, and the three columns of `int_sessions` and of `fct_plays` as one expression, as on `stg_plays`. A `relationships` test checks `fct_plays` against `dim_track`, `dim_album`, `dim_date` and `fct_sessions`, and `fct_sessions.date_nz` against `dim_date`. The one from `playlist_id` to `dim_playlist` is tested too: it skips a null, so a play that wasn't started from a playlist passes. Two more tests fail the build: one when `fct_plays` doesn't have exactly the plays of `stg_plays`, which is what a join that repeats a play would break, and one when a play's `album_id` differs from its track's in `dim_track` ([ADR 0007](adr/0007-album-as-its-own-dimension.md)). That last test leaves no play out. A play only the export has takes the album of its track in `fct_plays`, by a join to `stg_tracks` on the track ID ([ADR 0033](adr/0033-the-catalogue-reads-the-track-lookups.md)), so a play of a track that has an album must carry it, and only a play of a track with no album may have none: a track with no lookup answer yet, or a not-found one. A play both sources have keeps the API's `album_id`: `fct_plays` tells the two apart by the fetch time in `stg_plays`, which only a play the API has carries. On `fct_plays`, `source` and the three flags (`skipped`, `is_stream` and `is_counted`) each have an `accepted_values` test, and `source` and `is_counted` are tested `not_null`.

`stg_playlists` is built: a view in `staging` with one row for each playlist per user, a `user_id` and a `playlist_id`. Its columns: `user_id`, `playlist_id`, `playlist_name`, `description`, `owner_name`, `is_public`, `is_collaborative`, `image_url`, `snapshot_id`, `last_fetched_at`, `last_fetched_at_nz`. `raw.playlists_api` holds every answer the sync saved, and the view keeps the one fetched last, so a renamed playlist shows its new name. Two answers fetched at the same instant are told apart by `source_file`, so the kept one never depends on the order the rows are read in. `last_fetched_at` is the kept answer's `fetched_at`. `last_fetched_at_nz` is that instant as text on a New Zealand clock, such as `5 December 2026, 08:17`, for the Data health page to show as it is ([ADR 0037](adr/0037-data-health-from-dbt-models-and-dbts-results-file.md)). `description` stays as delivered: an empty string stays empty and a null stays null. `image_url` is the first image, and null when there are none. A playlist that never got an answer has no row here. Its key is tested as one expression over the two columns, with `not_null` on each and on `last_fetched_at`. `last_fetched_at_nz` is tested `not_null` too. It carries `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)).

`dim_playlist` is built: a table in `marts` with one row for each playlist played from, a `playlist_id`. Its columns: `playlist_id`, `playlist_name`, `description`, `owner_name`, `is_public`, `is_collaborative`, `image_url`, `last_fetched_at`, `last_fetched_at_nz`. The rows come from the plays and the details from the answers: every playlist ID in `stg_plays`, once, left joined to `stg_playlists` ([ADR 0010](adr/0010-playlist-as-its-own-dimension.md)). A playlist that never got an answer has a row with a null name and a null `last_fetched_at`, and a playlist with an answer and no play has no row. `last_fetched_at_nz` is carried from `stg_playlists` as it is, and is null where `last_fetched_at` is. The latest answer overwrites the details (type 1), and no history is kept. It has no `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)): when two users each have an answer for one playlist, the one fetched last is used, and the lower `user_id`'s when both were fetched at the same instant. `playlist_id` is tested `unique` and `not_null`, and a `relationships` test checks `fct_plays.playlist_id` against it.

`mart_monthly_top` is built: a table in `marts` with one row for each track per user per New Zealand month, a `user_id`, `year_month` and `track_id`. Its columns: `user_id`, `year_month`, `track_id`, `plays`, `rank`. It holds every track with a counted play in the month, not only the top few. `plays` is the track's counted rows in `fct_plays` for that user and month: the rows where `is_counted` is true ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)). A track whose plays that month were all skipped or short has no row. `rank` is the track's place in the user's month by `plays`, 1 for the most played: tied tracks share a rank and the next rank is skipped. The month is `dim_date`'s `year_month`, reached through the play's `date_nz`, so it is the New Zealand month and is never worked out from `played_at`. It is a summary counted from the star schema below, which is why the diagram doesn't draw it. Its key is tested as one expression over the three columns, every column is tested `not_null`, a `relationships` test checks `track_id` against `dim_track`, and one more test checks that a user's `plays` add up to that user's counted rows in `fct_plays`. On a build that passes, that test passing is the proof the totals hold. It guards the mart's own query: a join or a filter there that loses or repeats a play fails it. A play whose day is missing from `dim_date` fails the `relationships` test from `fct_plays.date_nz` first, and a day that is in `dim_date` twice fails its `unique` test first. dbt then skips `mart_monthly_top` and every test on it, so the totals test fails by itself only on such a change to the query, or when the mart is built alone. It carries `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)).

That is every model of phase 2.

From phase 3, step 6, `stg_plays` unions the two sources, the export wins where they overlap, and podcasts are filtered out ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)). The grain stays one music play. The API doesn't return `ms_played` or `skipped`, so those columns and the stream flag are filled for export plays only, and `fct_sessions.skips` for the sessions that hold one. Every model above reads the union now: the calendar, the sessions, the facts and the monthly top tracks cover both sources. From step 8 the catalogue reads the track lookups' answers and a play only the export has takes its track's album ([ADR 0033](adr/0033-the-catalogue-reads-the-track-lookups.md)). That is every model of phase 3, built and tested on fake data. The first real build of the whole history and the load of the first real lookups have both happened: a real `make all` passed, every model and every test, on the answers saved so far.

The sync also saves the details of each playlist a play was started from, as raw files ([ADR 0008](adr/0008-sync-fetches-playlist-details.md)). `stg_playlists` reads them, and `dim_playlist` takes its details from it ([ADR 0010](adr/0010-playlist-as-its-own-dimension.md)).

Tracks that only the export has carry a URI and names only. The track lookups in phase 3, step 7, give them their ISRC, album and artists, and since step 8 the catalogue reads the answers ([ADR 0033](adr/0033-the-catalogue-reads-the-track-lookups.md)), so their plays have an `album_id` and they have bridge rows. A track with no answer yet, or a not-found one, stays a name-only row of `dim_track`, and a play of it has no `album_id`.

## Phase 4 models

Phase 4 builds the dashboard on the models above ([phase 4 spec](phases/phase-4-dashboard.md)). It adds one column to two of them, `hour_nz` on `stg_plays` and `fct_plays`, and one mart. For the Data health page it adds a raw table, two staging views and four marts, and one more column, `last_fetched_at_nz`, on `stg_playlists` and `dim_playlist` ([ADR 0037](adr/0037-data-health-from-dbt-models-and-dbts-results-file.md)). All seven pages of the dashboard are built on these models: the Overview, Charts, Habits and Data health, and a detail page each for an artist, a song and a playlist. Data health shows whether the sync kept up, the possible gaps, the playlists with no name and whether playlist answers have kept up, each from a model below. How the last dbt build went comes from dbt's results file, which no model holds.

| Model | Grain | Built in |
|---|---|---|
| `mart_track_first_play` | One track per user, with the user's first counted play of it | Phase 4, step 1 |
| `raw.responses_api` | One plays response the sync saved, an empty one included | Phase 4, step 1 |
| `stg_sync_runs` | One run of the sync: one saved response | Phase 4, step 1 |
| `stg_response_plays` | One play in one response, every copy | Phase 4, step 1 |
| `fct_sync_runs` | One run of the sync | Phase 4, step 1 |
| `fct_possible_gaps` | One possible gap in the plays | Phase 4, step 1 |
| `mart_sync_days` | One NZ calendar day per user, with the sync's runs that day | Phase 4, step 1 |
| `mart_playlist_answers` | One user, with whether the playlist answers have kept up with the plays | Phase 4, step 1 |

`mart_track_first_play` is built: a table in `marts` with one row for each track per user, a `user_id` and `track_id`. Its columns: `user_id`, `track_id`, `first_played_at`, `first_played_date_nz`. It holds every track the user has a counted play of. `first_played_at` is the earliest `played_at` among the pair's counted rows in `fct_plays`: the rows where `is_counted` is true ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)). A song's first play is its first counted play, not its first row of any kind, which could be a two-second skip ([ADR 0035](adr/0035-a-songs-first-play-is-its-first-counted-play.md)). A track whose plays were all skipped or short has no row. `first_played_date_nz` is the `date_nz` of that same play, carried from `fct_plays` and never worked out again from `first_played_at`. It reads `fct_plays` and nothing else, and it gives the same rows whatever time zone the build runs in. It is a summary worked out from the star schema below, like `mart_monthly_top`, so the diagram doesn't draw it. Its key is tested as one expression over the two columns, every column is tested `not_null`, a `relationships` test checks `track_id` against `dim_track` and another checks `first_played_date_nz` against `dim_date`, and one more test checks every row against its pair's first counted play in `fct_plays`, and that every pair with a counted play has a row. The dashboard's songs new to me, its new favourites and the date beside each song on the artist page read it. It carries `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)).

`raw.responses_api` is built: `make load` builds it as a full refresh, beside `raw.plays_api` and from the same files, with one row per plays response the sync saved ([ADR 0037](adr/0037-data-health-from-dbt-models-and-dbts-results-file.md)). Its columns: `user_id`, `fetched_at`, `source_file`, `plays`, `loaded_at`. `plays` is how many plays the response held, and an empty response is a row with zero: `raw.plays_api` has no row for one, so the sync's runs can't be counted there. Its key is `source_file`, tested `unique` and `not_null`, and every column is tested `not_null`.

`stg_sync_runs` is built: a view in `staging` with one row for each run of the sync, a `source_file`. Its columns: `user_id`, `source_file`, `fetched_at`, `date_nz`, `fetched_at_nz`, `plays`, `loaded_at`, `loaded_at_nz`, `loaded_date_nz`. A run is one saved response, so a run that failed is not a row. `date_nz` is the New Zealand day of the fetch, and `loaded_date_nz` the New Zealand day of the load. `fetched_at_nz` and `loaded_at_nz` are the two instants as text on a New Zealand clock, such as `5 December 2026, 08:17`, made by the `nz_text` macro for a page to show as they are. Its key is tested `unique` and `not_null`, and every column is tested `not_null`. It carries `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)).

`stg_response_plays` is built: a view in `staging` with one row for each play in each response, a `source_file` and a `position`. Its columns: `user_id`, `source_file`, `position`, `fetched_at`, `played_at`, `track_id`. It keeps every copy of a play, and a row with no readable time or track too: the gap rule asks whether a response's plays had been seen before, which `stg_plays`, with the repeats removed, can't answer. Its key is tested as one expression over the two columns. It carries `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)).

`fct_sync_runs` is built: a table in `marts` with one row for each run of the sync, a `source_file`. Its columns: `user_id`, `source_file`, `fetched_at`, `date_nz`, `fetched_at_nz`, `plays`, `loaded_at`, `loaded_at_nz`, `loaded_date_nz`. It is `stg_sync_runs` as it is, in the schema the dashboard reads. Its key is tested `unique` and `not_null`. It carries `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)).

`fct_possible_gaps` is built: a table in `marts` with one row for each possible gap, the `source_file` of the run that found it. Its columns: `user_id`, `source_file`, `previous_fetched_at`, `previous_fetched_at_nz`, `found_at`, `found_at_nz`, `plays`, `is_filled_by_export`. A run finds a possible gap when it is not the user's first, brought back a full page of 50 plays, and had seen none of them before: plays older than those 50 may have been missed. It is the rule `make load` prints, written again in SQL, and a test fails when the two differ. `is_filled_by_export` is true when the export's last play is at or after `found_at`. Its key is tested `unique` and `not_null`, and a `relationships` test checks it against `fct_sync_runs`. It carries `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)).

`mart_sync_days` is built: a table in `marts` with one row for each New Zealand calendar day per user, a `user_id` and a `date_day`. Its columns: `user_id`, `date_day`, `runs`, `expected_runs`, `is_short`. It has every day from the first of `dim_date` to the New Zealand day of the last load, the newest `loaded_date_nz` in `fct_sync_runs`, for each user with a run, so a day with no run is a row with zero. `dim_date` can end sooner, on the day of the last sync that held a play: when the sync has stopped, the days since are in this table and not in that one. `expected_runs` is 36 from 2026-12-16, the first whole day under the schedule ([ADR 0018](adr/0018-sync-pauses-from-2-to-8-am.md)), and null before it. `is_short` says the day has fewer runs than expected, and is null for a day before the schedule and for the last day, the day of the load, which was not over. The day the sync stopped, and each day after it before the load, is judged. Both numbers are dbt vars in `transform/dbt_project.yml`. Its key is tested as one expression over the two columns. `date_day` has no `relationships` test against `dim_date`, which may not reach it. It carries `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)).

`mart_playlist_answers` is built: a table in `marts` with one row for each user that has a play, a `user_id`. Its columns: `user_id`, `answered_playlists`, `behind_playlists`, `is_behind`, `last_answer_at`, `last_answer_at_nz`, `last_play_at`, `last_play_date_nz`, `last_play_hour_nz`. Each run of the sync asks for the details of every playlist its plays were started from, so a playlist the user has an answer for should have one at least as new as the user's last play from it. A playlist is judged when the user has both an answer for it and a play from it, and it is behind when its latest answer is older than that play: the two instants are compared here. `answered_playlists` counts the judged playlists and `behind_playlists` the ones behind. `is_behind` is the verdict, and is null when none was judged. The newest answer is given as an instant and as the New Zealand text `stg_playlists` made, and the newest play as an instant and as the `date_nz` and `hour_nz` of `fct_plays`, so the model names no time zone. It reads `fct_plays` and `stg_playlists`. Its key is tested `unique` and `not_null`. It carries `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)).

None of the seven is in the star schema below: they are about the pipeline, not about a play, so the diagram doesn't draw them.

## Target star schema (phases 2 and 3, with phase 4's `dim_artist` snapshot)

```mermaid
erDiagram
    fct_plays {
        int user_id
        timestamptz played_at
        string track_id FK
        string album_id FK
        date date_nz FK
        int hour_nz
        string session_id FK
        int ms_played
        bool is_stream
        bool skipped
        bool is_counted
        string source
        string context_type
        string context_uri
        string playlist_id FK
    }
    fct_sessions {
        string session_id PK
        int user_id
        timestamptz started_at
        timestamptz ended_at
        date date_nz FK
        int tracks_played
        int skips
    }
    dim_track {
        string track_id PK
        string track_uri
        string isrc
        string track_name
        string album_id
        int duration_ms
    }
    dim_album {
        string album_id PK
        string album_name
        string album_type
        int release_year
        int total_tracks
        string album_image_url
    }
    dim_artist {
        string artist_id PK
        string artist_name
        int popularity
        timestamp valid_from
        timestamp valid_to
    }
    bridge_track_artist {
        string track_id FK
        string artist_id FK
        int artist_position
    }
    bridge_album_artist {
        string album_id FK
        string artist_id FK
        int artist_position
    }
    dim_date {
        date date_day PK
        date week_start
        string year_month
        int year
        int month
        int day_of_week
        string day_name
        bool is_weekend
    }
    dim_playlist {
        string playlist_id PK
        string playlist_name
        string description
        string owner_name
        bool is_public
        bool is_collaborative
        string image_url
        timestamptz last_fetched_at
        string last_fetched_at_nz
    }

    fct_plays }o--o| dim_playlist : playlist_id
    fct_plays }o--|| dim_track : track_id
    fct_plays }o--|| dim_album : album_id
    fct_plays }o--|| dim_date : date_nz
    fct_plays }|--|| fct_sessions : session_id
    fct_sessions }o--|| dim_date : date_nz
    dim_track ||--o{ bridge_track_artist : track_id
    dim_artist ||--o{ bridge_track_artist : artist_id
    dim_album ||--o{ bridge_album_artist : album_id
    dim_artist ||--o{ bridge_album_artist : artist_id
```

Tracks and albums can each have several artists, so artists join through a bridge, one row per credit ([ADR 0009](adr/0009-artists-only-through-bridges.md)). The album's artists come from its own list, not its tracks': on a compilation the album artist is "Various Artists" and the track artist is the singer. The primary artist is `artist_position = 0`, and there's no `primary_artist_id` column. Counting plays through a bridge gives one row per credit, so totals that should add up count position 0 only.

The album is its own dimension, one row per Spotify album, joined straight from `fct_plays` rather than through `dim_track` ([ADR 0007](adr/0007-album-as-its-own-dimension.md)). `dim_track.album_id` is there to list an album's tracks, and a test checks that it matches `fct_plays.album_id`. A deluxe and a standard edition are separate albums.

The playlist is its own dimension too, one row per playlist played from ([ADR 0010](adr/0010-playlist-as-its-own-dimension.md)). `fct_plays.playlist_id` is null when a play wasn't started from a playlist, and `context_type` says where it was started instead. The rows come from the plays, not the details files, so a playlist made by Spotify, which can't be read, still has a row, with no name. The latest answer overwrites the details (type 1), and the raw zone keeps every answer in case the history is ever needed.

`ms_played`, `is_stream` and `skipped` exist only in the export, so they stay null for plays that only the API saw. `is_counted` is filled for every play.

The diagram is the target, and `dim_artist` is the one catalogue table drawn ahead of what phase 2 builds: today it has `artist_id` and `artist_name`, and `popularity`, `valid_from` and `valid_to` come with phase 4's snapshot. The other four catalogue tables are built with the columns drawn. So is `dim_date`. The two facts are built as drawn: `ms_played`, `is_stream`, `skipped` and `is_counted` on `fct_plays`, and `skips` on `fct_sessions`, came with phase 3's export ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)). `dim_playlist` is built as drawn. `mart_monthly_top` is a summary counted from the star, so it is not drawn. `mart_track_first_play` is a summary too, so it is not drawn either.

`dim_artist.popularity` needs a rethink before phase 4's `dim_artist` snapshot: Spotify's development mode stopped returning it in 2026. See [data-sources.md](data-sources.md).

## Conventions

- `user_id` on the tables about my listening, even with one user: `stg_plays`, `stg_playlists`, `int_sessions`, `fct_plays`, `fct_sessions`, `mart_monthly_top` and `mart_track_first_play`, and on the tables about my sync: `stg_sync_runs`, `stg_response_plays`, `fct_sync_runs`, `fct_possible_gaps`, `mart_sync_days` and `mart_playlist_answers`. The catalogue (the track, album and artist models and both bridges), `dim_date` and `dim_playlist` have none: a track is the same track whoever plays it ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)).
- Timestamps in UTC, with no local-time timestamp columns. `date_nz`, the Pacific/Auckland day, is worked out once in staging and joins to `dim_date`. `hour_nz`, the Pacific/Auckland hour of the day from 0 to 23, is worked out beside it, and `fct_plays` carries it. It is a whole number, not a timestamp. Other time zones wait until there's more than one user.
- Provider IDs (Spotify URI, ISRC) are columns, never table names.
