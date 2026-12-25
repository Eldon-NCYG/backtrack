# Decisions

Each real choice in this project is recorded as an ADR (architecture decision record): the context, the decision, the alternatives and what follows from it. New ones start from [the template](0000-template.md).

- [0001](0001-no-app-database.md): no app database. Plays go straight to the warehouse.
- [0002](0002-duckdb-as-warehouse.md): DuckDB locally, MotherDuck later, at the end of phase 4 since ADR 0019.
- [0003](0003-full-refresh-export-loader.md): the export loader does a full refresh, not incremental.
- [0004](0004-api-first-mvp.md): the MVP starts from the API. The export is a backfill, in phase 3 since ADR 0020.
- [0005](0005-cloud-sync-in-phase-1.md): the sync runs in the cloud from phase 1, with access and cost guardrails for AWS.
- [0006](0006-sync-keeps-no-cursor.md): the sync keeps no cursor. Every run saves the last 50 plays and the repeats are removed downstream.
- [0007](0007-album-as-its-own-dimension.md): the album is its own dimension, joined straight from `fct_plays`, not folded into `dim_track`.
- [0008](0008-sync-fetches-playlist-details.md): the sync also saves the details of each playlist the plays were started from. A failed lookup never fails the run.
- [0009](0009-artists-only-through-bridges.md): artists are reached only through the track and album bridges. The primary artist is position 0, not a `primary_artist_id` column.
- [0010](0010-playlist-as-its-own-dimension.md): the playlist is its own type 1 dimension, with a row for every playlist played from, even one that can't be read.
- [0011](0011-count-plays-not-minutes.md): the dashboard counts plays, not minutes. The API has no listen time, and the export's stops on the day it was requested.
- [0012](0012-uploads-are-as-delivered-and-write-once.md): the sync uploads each response to S3 as delivered, with no gzip, and with a write that can add an object but never overwrite one.
- [0013](0013-sync-workflow-uses-repo-secrets.md): the sync workflow keeps its secrets as repo secrets, not in a GitHub environment, which would change who AWS sees.
- [0014](0014-sync-runs-every-30-minutes.md): the sync runs every 30 minutes, not every hour, so two dropped runs in a row lose nothing even when the tracks are short.
- [0015](0015-heartbeat-from-a-ping-service.md): a ping service outside GitHub and AWS sends the heartbeat alert, from the workflow's last step and a sixth repo secret.
- [0016](0016-scheduler-and-lambda-run-the-sync.md): EventBridge Scheduler starts the sync every 30 minutes and a Lambda function runs it, with its secrets in Parameter Store. GitHub Actions runs CI only: the clean-up removed the sync workflow, its AWS role and its repo secrets.
- [0017](0017-terraform-grouped-into-modules.md): the Terraform is grouped into three modules by use case, `raw_zone`, `sync` and `cost`. A `moved` block per resource renames it in the state, and nothing in AWS changes.
- [0018](0018-sync-pauses-from-2-to-8-am.md): the sync pauses from 2 am to 8 am, when I'm asleep and nothing plays. The schedule follows Auckland's clock, so daylight saving doesn't move the quiet hours.
- [0019](0019-five-phases-each-ending-in-something-that-works.md): five phases, each ending in something that works: the scheduled sync, the export to S3, DuckDB and dbt, the dashboard, then photos and Google Timeline. No phase plans other people or other music services.
- [0020](0020-duckdb-and-dbt-before-the-export.md): DuckDB and dbt come before the export, which hadn't arrived. Phase 2 builds the warehouse and the marts on the API plays, and phase 3 is the export backfill.
- [0021](0021-staging-removes-the-repeats.md): `raw.plays_api` keeps every copy of a play, one row per play per saved response, and `stg_plays` removes the repeats on `played_at` plus the track ID.
- [0022](0022-make-load-tops-up-a-local-copy.md): `make load` tops up a local copy of the bucket's API files, then loads it, so re-loads are free and offline. `botocore[crt]` lets boto3 use the `aws login` session.
- [0023](0023-one-rule-picks-the-warehouse.md): one rule, the loader's, picks the warehouse file, and `make build` asks it for the path and hands it to dbt, so fake data can't be built into real tables and the loader's guards run for dbt too.
- [0024](0024-staging-holds-the-play-only.md): `stg_plays` holds the play only, one row per `user_id`, `played_at` and `track_id`, as a view in `staging`. Tracks, albums and artists get their own staging models in step 4, not columns or a JSON blob on the play.
- [0025](0025-listening-tables-carry-user-id.md): the tables about my listening carry `user_id` (`stg_plays`, `stg_playlists`, `int_sessions`, `fct_plays`, `fct_sessions`, `mart_monthly_top`). The catalogue (the track, album and artist models and both bridges), `dim_date` and `dim_playlist` don't: a track is the same track whoever plays it.
- [0026](0026-a-new-session-after-30-minutes.md): a new listening session starts after more than 30 minutes without a play, and exactly 30 minutes is not a new one. `session_id` is the `md5` of `user_id` and the first play's instant as a whole number, not a running number, so an ID changes only when its session's first play does.
- [0027](0027-one-folder-per-export-delivery.md): the export lands in the raw zone in one folder per delivery, `spotify_export/streaming_history/delivered=<YYYY-MM-DD>/`, each file under the name Spotify sent it. The loader reads the newest delivery only, and only the audio files go up.
- [0028](0028-a-separate-role-uploads-the-export.md): the laptop uploads the export through a role of its own, `backtrack-upload`, not through one more permission on the read role. It can add an object under `raw/spotify_export/` whose name is free and do nothing else, and the budget action blocks it with the sync's roles.
- [0030](0030-legacy-evidence-pinned.md): the dashboard is built on legacy Evidence, pinned at exact versions, because it reads the local DuckDB file and builds a static site. Evidence Core has no connector for a local DuckDB file. DuckDB's Node package is overridden so that it can read the warehouse.
- [0031](0031-track-lookups-land-on-the-laptop-only.md): the track lookups' answers land in the raw zone on my laptop only, `spotify_api/tracks/`, one file per track, not in the bucket: a lookup can be asked again and a play can't. The first long run may go at any time, slowly, and it stops itself on a 429.
- [0032](0032-one-row-per-play-from-the-api-and-the-export.md): `stg_plays` holds the API's plays and the export's together. A play both have, the same track within 1 second, is one row with the export's time and listen time and the API's context. The export's duplicates collapse to one row, and a counted play is 30 seconds or more and not skipped.
- [0033](0033-the-catalogue-reads-the-track-lookups.md): the catalogue's staging models read the track lookups' found answers. The API's copy of a track wins, then a lookup's answer, then the export's name, and a lookup's row is keyed on the ID that was asked for.
- [0034](0034-ingestion-has-one-folder-per-source.md): `ingestion/` has one folder per source, `api/` for the sync and the API's loader and fake, `export/` and `lookups/`, and what all three share stays in the root. A move only: the Lambda function's handler path gains `api`, and every `make` target is as it was.
