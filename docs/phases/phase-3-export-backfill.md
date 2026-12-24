# Phase 3: export backfill

**Goal:** the lifetime extended streaming history in the S3 raw zone with no `ip_addr`, loaded beside the API plays, so the marts reach back to my first play.

The export is the only copy of the plays from before the first sync. Uploading it puts it in the raw zone with the API plays, and loading it adds it to the warehouse [phase 2](phase-2-duckdb-and-dbt.md) built ([ADR 0020](../adr/0020-duckdb-and-dbt-before-the-export.md)). The bucket is storage, so `ip_addr` is dropped before the upload, not at load time. The export adds to the marts rather than redesigning them: a second raw table, a union in `stg_plays`, new columns and the track lookups. The grain doesn't change. Tables and grains: [the data model](../data-model.md).

## Before starting

The export ([runbook](../runbooks/request-spotify-export.md)). It must be requested after the sync started, so the two overlap and the export fills any gaps the sync left.

## Scope

| Step | Deliverable | Acceptance criteria |
|---|---|---|
| 1 | A fake export | The fake data generator (`make fake`) also writes a fake download in the export's format, to `data/fake/export/`, beside the fake-data raw zone and not inside it, so the uploader and the loader are built and tested without real plays. Its records carry a made-up `ip_addr`, so a test can prove the uploader drops it. A raw zone, fake or real, never holds `ip_addr`: the cleaned copy lands there in step 3. |
| 2 | An upload permission | Terraform lets my laptop upload to one export prefix only, with no delete and no overwrite: write-once, as in [ADR 0012](../adr/0012-uploads-are-as-delivered-and-write-once.md). It is a role of its own, `backtrack-upload`, that the laptop switches into only for the upload ([ADR 0028](../adr/0028-a-separate-role-uploads-the-export.md)). The [AWS runbook](../runbooks/aws-setup.md)'s checks gain two: the laptop can upload to the export prefix, and can't upload anywhere else or without the header. **Done:** the `terraform apply` ran on 23 December 2026, once the uploader (step 3) was built, and both test uploads were refused, as the runbook says they must be. |
| 3 | The uploader | It reads the downloaded export from a folder under `data/` (`EXPORT_GLOB`) and drops `ip_addr` from every record before anything leaves the laptop. Each file otherwise goes up as delivered, as the sync's responses do. Its records and their fields keep their order. The file is written back as compact JSON, so it holds what was delivered and is not byte for byte the delivered file. It runs dry by default, printing the file count, total size and estimated monthly cost, and uploads only with a confirm flag ([ADR 0005](../adr/0005-cloud-sync-in-phase-1.md)'s rule for bulk uploads). A name already taken is never overwritten: S3 refuses that file's upload, and the uploader counts it as already there and goes on, so a run that stopped part-way is finished by running it again. On my laptop it prints the row count and date range, and nothing about plays goes anywhere public. Tested on the fake export. **Built:** `make upload` (`ingestion/upload_export.py`), with `CONFIRM=1` to upload, `CHECK=1` to read the upload back and `FAKE=1` to work on the fake export. The delivery date is typed (`EXPORT_DELIVERED`) and a date earlier than the newest play in the files stops the run, and every run proves the cleaning on every file before anything is sent. `make fake` lands the cleaned fake export in the fake raw zone. |
| 4 | Upload | The real export, uploaded once after a dry run. The runbook's check (`make upload CHECK=1`) then confirms that the object count matches the file count, that each object is the cleaned file byte for byte, and that no object holds `ip_addr`. It reads every object in the delivery's folder for that, one with no file on the laptop too. What proves the upload is this check, not the uploader's exit code. **Done:** uploaded on 23 December 2026 with `make upload CONFIRM=1`, under its delivery date, and the check passed. |
| 5 | Load the export | `make load` also builds `raw.plays_export` as a full refresh ([ADR 0003](../adr/0003-full-refresh-export-loader.md)): re-running gives identical row counts, and `ip_addr` is already gone. It reads the export's files through the same read-only role as the API's, and prints the row count and date range. Data profiled: date range, podcast share, nulls and exact duplicates. **Built:** `make load` (`ingestion/load_export.py`, which the API's loader calls, so there is still one load). It tops up the local copy of the export's files as it does the API's, with a size cap of its own, and loads the newest delivery only. The raw tables are replaced in one transaction: a record that holds `ip_addr`, or a file that is not a JSON array of objects, stops the load and leaves them all as they were. With no export in the raw zone yet, the table is built empty and the load says so. Tested on the fake export. **Done:** the real export is loaded into `raw.plays_export`, its row count and date range equalled the dry run's, and I deleted the download by hand. The union (step 6) follows. |
| 6 | The union | `stg_plays` becomes the export and the API unioned, and the export wins where they overlap. `ms_played`, skips and the 30-second stream flag come from the export, and podcasts are filtered out. Tests on keys, nulls and accepted values. |
| 7 | Track lookups | `make enrich` calls Spotify `GET /tracks/{id}` for each track that only the export has, for its ISRC, album ID, album cover and artist IDs, and caches each response in raw (`raw.tracks`). It is separate from the sync, and backs off on a 429 ([how the lookups work](#how-the-track-lookups-work)). **Built:** `make enrich` (`ingestion/enrich_tracks.py`) is a dry run that prints how many tracks have no answer yet and an estimate of the time, and `make enrich CONFIRM=1` looks them up. Each answer lands as delivered in the raw zone on my laptop only, one file per track ([ADR 0031](../adr/0031-track-lookups-land-on-the-laptop-only.md)). `make load` builds `raw.tracks` from the answers (`ingestion/load_tracks.py`), in the same transaction as the other three raw tables. `make fake` writes fake answers. Tested on fake data, with Spotify stubbed. **Next:** the first real run of `make enrich CONFIRM=1`, which is still to come: no track of mine has been looked up. |
| 8 | Marts rebuilt | The marts from phase 2, rebuilt on the whole history: `dim_date` starts at the export's first play, and the export-only tracks get their albums and bridge rows from the lookups. Plays are compared where the export and the API overlap, to see whether both count the same plays ([ADR 0011](../adr/0011-count-plays-not-minutes.md)). |

## Done when

Every audio file of the real export is in the raw zone with no `ip_addr`, uploaded once after a dry run, and the runbook's check confirms both. From a fresh clone, `make setup && make fake && make all` builds every model from fake API data and a fake export. The real marts reach back to the export's first play.

## How the track lookups work

A lookup adds what the plays don't carry, for IDs the warehouse already holds. The plays themselves never change. Each response lands in raw (`raw.tracks` in [the architecture](../architecture.md)), and dbt joins it onto the dimensions. The answers are files in the raw zone on my laptop, and not in the bucket ([ADR 0031](../adr/0031-track-lookups-land-on-the-laptop-only.md)).

Tracks that only appear in the export carry a URI and names only: no ISRC, album ID, album cover or artist IDs. Without a lookup they get no bridge rows, and their plays no `album_id` ([ADR 0007](../adr/0007-album-as-its-own-dimension.md), [ADR 0009](../adr/0009-artists-only-through-bridges.md)). API plays already have all of it, album cover included. So the lookups run before the marts are rebuilt.

### A run

1. **Find what's missing.** Anti-join the track IDs in the warehouse against what raw already holds. This is the cache: nothing is looked up twice, re-runs are safe, and a run that stops part way picks up where it left off. As built: the track IDs among the export's music plays in `raw.plays_export` that `raw.plays_api` never carried, and that have no answer file yet. The most played come first.
2. **Call Spotify within its limits.** The first run covers every export-only track and can take hours. Later runs only look up new tracks. `make enrich` is a dry run, and `make enrich CONFIRM=1` makes the requests.
3. **Land each response as delivered,** like the sync, so staging can parse new fields later without fetching again. One file per track, named for the ID that was asked for: `spotify_api/tracks/found/<track id>.json`, or `spotify_api/tracks/not_found/<track id>.json` for a track Spotify answers 404 for. A 404 is an answer too, so that track is not asked for again.
4. **Load.** `make load` reads the answers into `raw.tracks`.
5. **Unpack in dbt.** Staging parses the responses and the marts join them in. That is step 8.

### Spotify's limits

Checked against Spotify's docs on 2026-11-29, and again on 2026-12-24 ([data-sources.md](../data-sources.md#spotify-web-api-track-lookups-phase-3)).

- One request per track, because development mode removed the batch endpoint (`GET /tracks?ids=`). `GET /tracks/{id}` is still available.
- Development mode limits are counted per developer account, across endpoint groups Spotify doesn't publish. Going over returns HTTP 429 with `QUOTA_EXCEEDED`, and the lookups back off, honouring `Retry-After`.
- A rate limit answers 429 too, with no `reason` in its body. The lookups wait as long as `Retry-After` says and ask again, and stop at the third 429 in a row. On `QUOTA_EXCEEDED` they stop at once and never retry by themselves, as Spotify's docs say.
- The lookups pause 2 seconds between requests, so the sync's share of the quota is left alone.

### Rules

- **Separate from the sync.** Lookups are their own step (`make enrich`), never part of the sync. Plays can't be fetched again once the API forgets them, and tracks can be looked up any time. A failed or rate-limited lookup must never stop plays from landing, and lookups could count against the same limit as the sync. The one exception is playlist details, which the sync fetches itself from phase 1, after the plays are saved ([ADR 0008](../adr/0008-sync-fetches-playlist-details.md)): only the sync run knows which playlists were played, and a playlist can be renamed or deleted.
- **Land as delivered.** Each response is kept as Spotify sent it, so nothing has to be fetched again.
- **Public logs.** Like the sync, the lookups print nothing about tracks in any log that could be public: no names, IDs, ISRCs or counts. In my terminal they print counts and nothing else, and a failure gives a status or the kind of error, never a response body.
- **Images are URLs.** Album covers are stored as links, never downloaded, and shown the way Spotify requires ([data-sources.md](../data-sources.md)).

Phase 4's genre and weather lookups are more `make enrich` steps, under the same rules.

## Out of scope

- The dashboard ([phase 4](phase-4-dashboard.md)).
- Artist genres and images, weather, the `dim_artist` snapshot, MotherDuck and Dagster (the end of phase 4).
- Photos and location (phase 5).

## Open questions

- What prefix and file layout does the export get in the bucket? **Answered:** one folder per delivery, `raw/spotify_export/streaming_history/delivered=<YYYY-MM-DD>/<file name as Spotify sent it>`. Objects are write-once, so a second export later gets a folder of its own, and the loader reads the newest delivery only ([ADR 0027](../adr/0027-one-folder-per-export-delivery.md)).
- Is any other field dropped too, such as the user agent or `conn_country`? **Answered:** no, `ip_addr` only. It is what the privacy rule names, and a field dropped from a write-once object can't be added back. Each file is parsed and written back without it as compact JSON: the same records and fields in the same order, text that isn't ASCII kept as text, and no spacing between them. So a file in the bucket holds what Spotify sent minus `ip_addr`, and is not byte for byte the file Spotify sent.
- What happens to the downloaded original, which still holds `ip_addr`, after the upload? **Answered:** I delete it by hand, once the upload's check has passed and the export is loaded with the row count and date range the dry run printed. Until then it stayed on the laptop, because it was the only way to put a wrong upload right. Both have happened, and it is deleted ([the runbook](../runbooks/request-spotify-export.md)).
- Does the upload use the laptop's read role with one more permission, or a separate upload role? **Answered:** a separate upload role, `backtrack-upload`, which can add objects under `raw/spotify_export/` and do nothing else. The read role stays read-only ([ADR 0028](../adr/0028-a-separate-role-uploads-the-export.md)).
- What does the export's earliest `ts` look like? That decides the start of `dim_date`.
- Are there exact duplicate plays (same `ts` and track) in the export? Check during profiling and decide how `stg_plays` handles them.
- Where do the lookups' responses land? The laptop can read the bucket and add the export's files to it, and nothing else, so landing them in the S3 raw zone needs an upload permission like step 2's. The other choice is the warehouse's `raw` schema alone. **Answered:** in the raw zone on my laptop only, in a folder of their own, `spotify_api/tracks/`, one file per track. Nothing goes to the bucket, so there is no Terraform and no upload permission. A lookup can be asked again at any time and a play can't, so losing the laptop loses some hours of lookups and no data ([ADR 0031](../adr/0031-track-lookups-land-on-the-laptop-only.md)).
- Should the first long lookup run go during the sync's quiet hours, from 2 am to 8 am Auckland time ([ADR 0018](../adr/0018-sync-pauses-from-2-to-8-am.md)), so it can't use up the quota the sync needs? **Answered:** no. It may go at any time, slowly: a 2 second pause between requests, and it stops itself on a 429. The sync makes a handful of requests each half hour, and a sync run that fails is caught up by the next one ([ADR 0031](../adr/0031-track-lookups-land-on-the-laptop-only.md)).
- Does `played_at` mark the start or the end of a play? The union needs the answer to match plays across the two sources ([phase 2's question](phase-2-duckdb-and-dbt.md#open-questions)).
