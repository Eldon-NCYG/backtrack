# Architecture

Editable diagram: [architecture.excalidraw](architecture.excalidraw) (open at excalidraw.com, or with the VS Code Excalidraw extension). It draws the arrow from `make enrich` to the raw zone as the diagram below does, and the same note holds for it: the track lookups' answers stay on my laptop and never reach the bucket ([ADR 0031](adr/0031-track-lookups-land-on-the-laptop-only.md)).

## Overview

```mermaid
flowchart LR
    subgraph SRC["Sources"]
        API["Spotify Web API<br/>last 50 plays"]
        EXP["Spotify export (P3)<br/>lifetime JSON"]
        ENR["MusicBrainz + Open-Meteo (P4)<br/>genres, weather"]:::extra
    end

    subgraph EL["Extract & load (Python)"]
        SYNC["sync_recently_played.py<br/>every 30 min, EventBridge Scheduler + Lambda"]
        UPLOAD["Export uploader (P3)<br/>drops ip_addr, dry run first"]
        ENRJ["make enrich<br/>track lookups (P3), genres + weather (P4)"]
    end

    RAW[("Raw zone<br/>S3 bucket")]

    LOAD["make load (P2)<br/>API, then the export (P3), safe to re-run"]

    subgraph WH["Warehouse: DuckDB"]
        R["raw (P2)<br/>plays_api; from P3: plays_export, tracks;<br/>from P4: artists, weather"]
        S["staging (P2)<br/>stg_plays"]
        M["marts (P2)<br/>fct_plays, fct_sessions,<br/>dim_track, dim_artist, dim_date"]
        R -->|dbt| S -->|dbt| M
    end

    MD["MotherDuck (P4)<br/>the warehouse in the cloud"]:::extra
    DASH["Evidence dashboard (P4)<br/>on my laptop"]
    PUB["Public site (P4)"]:::extra

    API --> SYNC
    EXP --> UPLOAD
    ENR --> ENRJ
    SYNC --> RAW
    UPLOAD --> RAW
    ENRJ --> RAW
    RAW --> LOAD --> R
    WH -.-> MD
    M --> DASH -.-> PUB

    ORCH["Orchestration:<br/>EventBridge Scheduler sync (P1) + make (P2) → Dagster (P4)"]:::ops

    classDef extra stroke-dasharray: 5 5
    classDef ops fill:#eee,stroke:#999
```

Each box names the phase that builds it, and a box with no phase is phase 1's. Dashed boxes are phase 4's extras. One arrow is simpler than what is built: the track lookups' answers land in the raw zone's copy on my laptop and never reach the bucket ([ADR 0031](adr/0031-track-lookups-land-on-the-laptop-only.md)).

## Flow

1. **Sources.** The Web API only returns the last 50 plays, so it can keep data current but can't backfill. Phase 1 syncs it every 30 minutes and builds history from the first sync onward. The extended streaming history export covers the account's lifetime: after phase 2 builds the warehouse on the API plays, phase 3 uploads the export to the raw zone and loads it to backfill everything earlier ([ADR 0019](adr/0019-five-phases-each-ending-in-something-that-works.md), [ADR 0020](adr/0020-duckdb-and-dbt-before-the-export.md)). See [data-sources.md](data-sources.md).
2. **Extract and load.** One Python loader per source, all with the same contract: land the extract in the raw zone, write one raw table per kind of file, safe to re-run, row count and date range printed. The API sync runs every 30 minutes: EventBridge Scheduler starts a Lambda function that runs it ([ADR 0016](adr/0016-scheduler-and-lambda-run-the-sync.md), [ADR 0014](adr/0014-sync-runs-every-30-minutes.md)). It pauses from 2 am to 8 am Auckland time, when I'm asleep ([ADR 0018](adr/0018-sync-pauses-from-2-to-8-am.md)). A heartbeat alerts me when it has stopped ([ADR 0015](adr/0015-heartbeat-from-a-ping-service.md)). A GitHub Actions workflow ran it first ([ADR 0005](adr/0005-cloud-sync-in-phase-1.md)), and it is gone: GitHub Actions runs CI only. The function's logs are private. The sync still prints nothing about plays in them, and `make load` prints the row count and date range for it. It keeps no cursor: every run saves the last 50 plays, and the repeats are removed downstream ([ADR 0006](adr/0006-sync-keeps-no-cursor.md)). Once the plays are saved, the same run saves the details of each playlist they were started from, and a failed lookup never fails the run ([ADR 0008](adr/0008-sync-fetches-playlist-details.md)). The export's uploader (phase 3) drops `ip_addr` and uploads only after a dry run, and the export loader (phase 3) is a full refresh ([ADR 0003](adr/0003-full-refresh-export-loader.md)). Phase 3's fake export and uploader are built. `make fake` writes a fake download to `data/fake/export/`, beside the fake raw zone, with a made-up `ip_addr` in every record, and lands its cleaned copy in the fake raw zone. `make upload` cleans each audio file of the export on my laptop and proves the cleaning on every file before anything is sent: the cleaned copy is the original with `ip_addr` dropped and nothing else changed. It is a dry run unless `CONFIRM=1` is given, each file is one write-once upload, and `make upload CHECK=1` reads the delivery's folder back and compares it. With `FAKE=1` it works on the fake export and never reaches AWS. The upload permission is applied: a role of its own, `backtrack-upload`, that my laptop switches into only for the upload, and that can add objects under `raw/spotify_export/` and do nothing else ([ADR 0028](adr/0028-a-separate-role-uploads-the-export.md)). The real export is in the raw zone: uploaded on 23 December 2026 with `ip_addr` dropped, and checked with `make upload CHECK=1`. The export's part of the load is built too: `make load` builds `raw.plays_export` from the newest delivery in the raw zone, fake or real, as a full refresh. The real export is loaded into `raw.plays_export`: its row count and date range equalled the dry run's, and the download is deleted from my laptop. The track lookups' first real run and the first real build of the two sources together have both happened.
3. **Raw zone.** A copy of every extract as delivered, partitioned by source and year or date. The one exception is the privacy rule: the export's `ip_addr` is dropped before anything lands. The warehouse can always be rebuilt from it. Real plays land in a private S3 bucket from phase 1, the export joins them in phase 3, and fake data uses a local `data/fake/raw/` folder. Both use one layout: in the bucket a plays response is `raw/spotify_api/recently_played/dt=<fetch date>/<fetch time>.json` and a playlist answer is `raw/spotify_api/playlists/dt=<fetch date>/<fetch time>_<playlist id>.json`, each uploaded as delivered ([ADR 0012](adr/0012-uploads-are-as-delivered-and-write-once.md)). `make load` reads the fetch time, and the playlist's ID, from these names. From phase 3 an export file is `raw/spotify_export/streaming_history/delivered=<YYYY-MM-DD>/<file name as Spotify sent it>`: one folder per delivery, so a second export never meets the first one's names ([ADR 0027](adr/0027-one-folder-per-export-delivery.md)). The bucket is the only copy of plays the API has since forgotten, so nothing in daily use can delete from it and versioning keeps anything that is overwritten. Access and cost guardrails: [ADR 0005](adr/0005-cloud-sync-in-phase-1.md).
4. **Warehouse.** DuckDB from phase 2, with four schemas: `raw` (written by loaders), and `staging`, `intermediate` and `marts` (written by dbt). `make load` writes `raw.plays_api`, every play of every saved response, `raw.playlists_api`, every saved playlist answer, `raw.plays_export`, every record of the newest delivery of the export, and `raw.tracks`, every answer the track lookups have saved. Real plays go to the file `WAREHOUSE` names, and fake ones to `data/fake/listening.duckdb`, so the two never mix. It moves to MotherDuck at the end of phase 4. dbt opens the same file as the loader: `make build` asks the loader which file its rule picks and hands dbt the path, so there is one rule and fake data never builds into real tables ([ADR 0023](adr/0023-one-rule-picks-the-warehouse.md)).
5. **Transform.** dbt models from phase 2: staging (rename, cast, filter), intermediate (sessions), marts (facts and dimensions). The dbt project in `transform/` exists, with the API's two raw tables declared as sources and tested ([ADR 0023](adr/0023-one-rule-picks-the-warehouse.md)). The first model, `stg_plays`, is built: a view in `staging` with one row per play, which removes the repeats and holds the play only, as IDs ([ADR 0024](adr/0024-staging-holds-the-play-only.md)). The track, album and artist details are in four more staging views, `stg_tracks`, `stg_albums`, `stg_track_artists` and `stg_album_artists`, each keeping the newest copy of its own thing, and none with a `user_id` ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)). The first marts are built from those four: `dim_track`, `dim_album`, `dim_artist`, `bridge_track_artist` and `bridge_album_artist`, five tables in `marts`. dbt tests stand in for the constraints DuckDB isn't asked to enforce: a key test on each table, a `relationships` test for each foreign key, and a test that every track and every album has exactly one position-0 artist ([ADR 0009](adr/0009-artists-only-through-bridges.md)). `dim_date` is built too: a table in `marts` with one row per New Zealand calendar day, counted from the day of the first play to the day of the last sync that was loaded, so a day with no plays has a row and shows as zero, and the quiet days after the last play are there too. That zero is true as long as the sync kept up: a response holds the last 50 plays, so more than 50 plays between two syncs loses some, and `make load` prints the possible gaps ([ADR 0006](adr/0006-sync-keeps-no-cursor.md)). `int_sessions`, `fct_sessions` and `fct_plays` are built too. `int_sessions` is the one intermediate model, a view in `intermediate`: it puts each play in a listening session, a new one starting after more than 30 minutes without a play, and both facts take the rule from it ([ADR 0026](adr/0026-a-new-session-after-30-minutes.md)). `fct_sessions` and `fct_plays` are tables in `marts`, with one row per session and one row per play. A play carries the IDs of its track, album, day and session, with a `relationships` test for each, and two more tests hold `fct_plays` to exactly the plays of `stg_plays` and a play's album to its track's ([ADR 0007](adr/0007-album-as-its-own-dimension.md)). `stg_playlists`, `dim_playlist` and `mart_monthly_top` are built too. `stg_playlists` is a sixth staging view, with one row per playlist per user, from the answer fetched last. `dim_playlist` is a table in `marts` with one row per playlist played from: its rows come from the plays and its details from `stg_playlists`, so a playlist with no answer still has a row, and `fct_plays.playlist_id` has its `relationships` test ([ADR 0010](adr/0010-playlist-as-its-own-dimension.md)). `mart_monthly_top` is a table in `marts`, a summary counted from `fct_plays`: one row per track per user per New Zealand month, with its plays and its rank, and a test holds its plays to the counted rows of `fct_plays`. `make build` runs the raw tables' tests, then builds and tests the seventeen. That is every model of phase 2. Since phase 3, step 6, `stg_plays` reads the export's raw table too, declared as a third source, and holds the two sources together: a play both have is one row, with the export's time and listen time and the API's context, the export's duplicates collapse, and a counted play is 30 seconds or more and not skipped ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)). The match is a union and window functions, with no join, so staging's rule stands. Every model after `stg_plays` covers both sources. Since step 8 the catalogue's four staging models read the track lookups' found answers too, in `raw.tracks`, declared as a fourth source: a track only the export has gets its ISRC, its album and its artists from its answer, under the ID that was asked for, and the API's copy wins over an answer where both describe a track ([ADR 0033](adr/0033-the-catalogue-reads-the-track-lookups.md)). The union is built and tested on fake data, and the first real build of the whole history has run: a real `make all` passed on it, every model and every test. A play only the export has takes the album of its track in `fct_plays` ([ADR 0033](adr/0033-the-catalogue-reads-the-track-lookups.md)). `make compare` (`ingestion/compare_sources.py`) prints how the two sources compare in the window both cover, from the first play the API has to the last play the export has: how many plays both have, how many only the API has, and how many only the export has, counted and not counted apart. It reads `stg_plays` and `fct_plays` in the warehouse `make build` built, opened read-only, and prints counts and shares only. It stops with no numbers when a play in that window is not in `fct_plays` yet, which is a `make load` with no `make build` after it, and says to run `make build`. That is every model of phase 3, built and tested on fake data. The first real build of the whole history and the load of the first real lookups have both happened: a real `make all` passed, every model and every test, on the answers saved so far.
6. **Serve.** An Evidence dashboard, in phase 4, that reads only from `marts`. Its pages are planned in [dashboard/README.md](../dashboard/README.md).

The loaders are in `ingestion/`, one folder per source ([ADR 0034](adr/0034-ingestion-has-one-folder-per-source.md)). `api/` is the sync: the auth helper, the sync and the Lambda function's handler, and it is what the function's zip is built from. `export/` is the fake export, the uploader and the export's part of the load. `lookups/` is the track lookups, their part of the load and their fake answers. What all three share stays in the root: the raw zone's layout (`raw_zone.py`), `load_api.py`, which runs the whole of `make load`, `fake_api.py`, which runs the whole of `make fake`, the printer of the warehouse's path (`warehouse_path.py`) and the comparison of the two sources (`compare_sources.py`).

## From the bucket to the warehouse

Steps 3 and 4 of the flow, in plain terms.

The S3 bucket is the landing zone for the API calls, and the permanent archive. Every 30 minutes the sync drops Spotify's answer there, exactly as it arrived, before anything reads it. The files then wait for `make load`.

- **Copied, not moved.** Loading copies the files down to my laptop, then into the warehouse. They stay in the bucket for good.
- **The bucket is the real record.** The local copy of its files and the warehouse can both be deleted and rebuilt from the bucket at any time.
- **Collecting and loading run on different clocks.** The sync runs every 30 minutes in the cloud, whether or not my laptop is on. The warehouse changes only when I run `make load` or `make all` by hand, so the dashboard is as fresh as my last run. Not loading for a week loses nothing: the files wait in the bucket. At the end of phase 4, Dagster replaces the manual load with a scheduled one.

`make load`, built in phase 2, does five things on my laptop:

1. **Signs in** to AWS with read-only access to the bucket. boto3, AWS's Python library, uses the `backtrack-read` profile, which switches into the read-only role using my `aws login` session.
2. **Tops up the local copy.** `RAW_ROOT` (`data/raw`) is a local copy of the bucket's API files and of the export's. It lists the bucket and downloads the files that aren't in the copy yet, the API's first and then the export's. It only adds: it never deletes a file, apart from a mark of its own (below), and never writes to the bucket. A top-up that fails, of either, stops the load before the warehouse is opened, so the tables are unchanged ([ADR 0022](adr/0022-make-load-tops-up-a-local-copy.md)). A delivery of the export that a top-up left part copied is marked, with a file of the top-up's own named `incomplete.mark` in its folder, and is never loaded: the load stops and says to run `make load` again without `OFFLINE=1`, and the top-up that finishes the copy takes the mark away. A file over the size cap stops it too: 5 MB for an API file and 50 MB for a file of the export.
3. **Reads the files** from the local copy. Each plays file is a single API response holding up to 50 plays. Beside them are the playlist answers. The export's files are read from its newest delivery folder only, because a newer export holds everything an older one does ([ADR 0027](adr/0027-one-folder-per-export-delivery.md)).
4. **Turns them into rows.** Every play in every file becomes one row, with the file it came from. A play can appear in more than one file, so `raw.plays_api` holds it more than once, and `stg_plays` removes the repeats ([ADR 0021](adr/0021-staging-removes-the-repeats.md)). Every record of the export becomes one row too, kept whole.
5. **Saves four tables.** It replaces `raw.plays_api`, `raw.playlists_api`, `raw.plays_export` and `raw.tracks` in the local DuckDB file, in one transaction, so a load that fails changes nothing. Then it prints how many rows and different plays there are, what dates they cover, any possible gaps and the key check. For the export it prints the row count, the date range and a profile: the podcast share, the nulls by field and the exact duplicates. For the track lookups it prints the row count, and how many were found and not found.

From phase 3 it loads the export's files the same way, into `raw.plays_export`, as a full refresh. That part is built (`ingestion/export/load_export.py`, which the one loader calls). A record that holds `ip_addr`, which the uploader drops, or a file that is not a JSON array of objects, stops the load with all four tables as they were. With no export in the raw zone yet, the table is built empty and the load says so in one line. After that, dbt works only from those tables and never touches S3. `make load OFFLINE=1` skips steps 1 and 2 and loads the copy as it is, so a re-load needs no network. With fake data the same steps read a local folder, `data/fake/raw`, into a warehouse of its own, `data/fake/listening.duckdb`, and there is no sign-in and no top-up. `make load` uses fake data when `.env` sets no `RAW_ROOT`, or when it runs as `make load FAKE=1`.

## The track lookups

The export names a track by its URI and three names, with no ISRC, no album ID and no artist IDs. `make enrich` (`ingestion/lookups/enrich_tracks.py`, phase 3) asks Spotify for each track that only the export has, one request per track.

- **A dry run first.** `make enrich` reads the warehouse `make load` built, read-only. It prints how many tracks have no answer yet and an estimate of the time, and makes no request. `make enrich CONFIRM=1` looks them up.
- **Which tracks.** The track IDs among the export's music plays in `raw.plays_export` that `raw.plays_api` never carried, and that have no answer file yet. So nothing is asked twice, and a run that stops carries on when it is run again.
- **On my laptop only.** Each answer lands as delivered in the local raw zone (`RAW_ROOT`), one file per track, named for the ID that was asked for: `spotify_api/tracks/found/<track id>.json`, or `spotify_api/tracks/not_found/<track id>.json` when Spotify answers 404. Nothing goes to the bucket, and `make enrich` makes no AWS client. This is the one exception to the loader contract: a lookup can be asked again at any time, and a play can't ([ADR 0031](adr/0031-track-lookups-land-on-the-laptop-only.md)).
- **Slowly.** It pauses 2 seconds between requests. It waits out a rate limit as `Retry-After` says, stops at the third 429 in a row, and stops at once when Spotify says the quota is used up. A stop on a 429 says how long Spotify asked for. A token that has run out (a 401) is renewed once.
- **Counts only.** It prints no track name, track ID or ISRC, and a failure gives a status or the kind of error, never a response body.
- **Never part of the sync.** Its code is not in the Lambda function's zip. It gets its access token the way the sync does, from the same settings in `.env`.
- **One answer a track.** A track has at most one answer, and an answer carries no fetch time, so there is no newest copy to pick among lookups.
- **Into the warehouse.** `make load` reads the answers into `raw.tracks` (`ingestion/lookups/load_tracks.py`), with no top-up: nothing is listed or fetched from the bucket for them. With no answers yet the table is built empty. An answer that is not one JSON object stops the load with all four tables as they were.

`make fake` writes fake answers for the fake export's own tracks into the fake raw zone: most are answered, one is not found and one is not looked up yet. The first real run has happened. It stopped by design when Spotify answered that the app's quota was used up (a 429 with `QUOTA_EXCEEDED`). The answers it saved are kept, and `make load` has loaded them into my `raw.tracks`. The rest are looked up in later runs of `make enrich CONFIRM=1`, one after each wait Spotify asks for, and each run picks up where the last stopped. Until then a track not looked up yet stays a name-only row (`stg_tracks.source` is `export`). The catalogue's four staging models read the found answers in `raw.tracks` (phase 3, step 8, [ADR 0033](adr/0033-the-catalogue-reads-the-track-lookups.md)).

## Phase by phase

| | Phase 1 | Phases 2 and 3 | Phase 4 |
|---|---|---|---|
| Sources | API | API, then the export and Spotify track lookups (phase 3) | API + export + enrichment |
| History covered | From the first sync | From the first sync, then the account lifetime (phase 3) | Account lifetime |
| Raw zone | S3 bucket (Terraform) for API plays; `data/fake/raw/` for fake data | The same bucket, plus the export (phase 3) | The same |
| Warehouse | None | `data/listening.duckdb` (phase 2) | Then MotherDuck |
| Scheduling | EventBridge Scheduler starts the sync's Lambda function every 30 minutes, and nothing else schedules it | The same, and `make all` by hand on my laptop | Then Dagster |
| Dashboard | None | None | Local, then a public site |
