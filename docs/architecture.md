# Architecture

How the pieces fit together, from Spotify to the dashboard. The tables are in [data-model.md](data-model.md), what Spotify sends is in [data-sources.md](data-sources.md), the commands are in [running.md](runbooks/running.md), and the reasons are in the [decision records](adr/README.md).

## Overview

```mermaid
flowchart LR
    API["Spotify Web API<br/>last 50 plays, playlist and track details"]
    EXP["Spotify export<br/>lifetime history"]

    subgraph AWS["AWS, set up with Terraform"]
        SCHED["EventBridge Scheduler<br/>every 30 minutes"]
        SYNC["Lambda function<br/>the sync"]
        S3[("S3 bucket<br/>raw zone")]
    end

    subgraph LOCAL["Local"]
        UPLOAD["make upload<br/>drops ip_addr"]
        ENRICH["make enrich<br/>track lookups"]
        COPY[("Raw files<br/>copy of the bucket, plus lookups")]
        RAW[("DuckDB<br/>raw tables")]
        MARTS[("DuckDB<br/>marts")]
        DASH["Evidence dashboard"]
    end

    SCHED --> SYNC
    API --> SYNC
    SYNC --> S3
    EXP --> UPLOAD
    UPLOAD --> S3
    API --> ENRICH
    ENRICH --> COPY
    S3 -->|make load| COPY
    COPY -->|make load| RAW
    RAW -->|make build, dbt| MARTS
    MARTS -->|make dashboard| DASH
```

[architecture.excalidraw](architecture.excalidraw) is an editable drawing from the planning stage. It also shows ideas that are parked, such as MotherDuck and Dagster, and it wrongly sends the track lookups to the bucket. They stay on my laptop.

## The steps

1. **Sync.** Every 30 minutes, EventBridge Scheduler starts a Lambda function that saves my last 50 plays to S3 ([ADR 0016](adr/0016-scheduler-and-lambda-run-the-sync.md)). It pauses from 2 am to 8 am Auckland time ([ADR 0018](adr/0018-sync-pauses-from-2-to-8-am.md)). It keeps no cursor, so the same play is saved many times ([ADR 0006](adr/0006-sync-keeps-no-cursor.md)). It also saves the details of the playlists I played from ([ADR 0008](adr/0008-sync-fetches-playlist-details.md)). A heartbeat emails me if it stops ([ADR 0015](adr/0015-heartbeat-from-a-ping-service.md)).
2. **Upload the export.** The API can't look back past 50 plays, so older history comes from Spotify's lifetime export. `make upload` drops the `ip_addr` field and sends the files to S3 ([ADR 0028](adr/0028-a-separate-role-uploads-the-export.md)). It is a dry run unless told otherwise.
3. **Look up tracks.** The export names a track but not its album or artist IDs. For each track that only the export has, `make enrich` asks Spotify for them and keeps the answers on my laptop ([ADR 0031](adr/0031-track-lookups-land-on-the-laptop-only.md)).
4. **Load.** `make load` downloads the files my laptop doesn't have yet ([ADR 0022](adr/0022-make-load-tops-up-a-local-copy.md)), then rebuilds the raw tables in DuckDB from the local copy. It does this in one transaction, so a load that fails changes nothing.
5. **Build.** `make build` runs dbt, which reads the raw tables, merges the two sources into one history, and builds and tests the tables the dashboard reads. Repeated plays are removed here ([ADR 0021](adr/0021-staging-removes-the-repeats.md), [ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)).
6. **Show.** `make dashboard` builds the Evidence site and serves it on my laptop. It is a static site: plain files with a copy of the data inside, so it shows the warehouse as it was when it was built. It reads only the marts, plus dbt's own test results ([ADR 0037](adr/0037-data-health-from-dbt-models-and-dbts-results-file.md)).

## The raw zone

The raw zone holds every file as it was delivered, except that the export's `ip_addr` is dropped first. Everything after it can be rebuilt from it. Files are written once and never edited ([ADR 0012](adr/0012-uploads-are-as-delivered-and-write-once.md)).

| Files | Path under `raw/` | In S3 |
|---|---|---|
| Recent plays | `spotify_api/recently_played/dt=<fetch date>/<fetch time>.json` | Yes |
| Playlist details | `spotify_api/playlists/dt=<fetch date>/<fetch time>_<playlist id>.json` | Yes |
| Export | `spotify_export/streaming_history/delivered=<YYYY-MM-DD>/<file name>` | Yes |
| Track lookups | `spotify_api/tracks/found/<track id>.json`, or `not_found/` | No, laptop only |

Each delivery of the export gets its own folder, and only the newest is loaded ([ADR 0027](adr/0027-one-folder-per-export-delivery.md)).

## Rules

- **The bucket is the only copy of old plays.** Spotify's API forgets them, so nothing in daily use can delete from the bucket, and versioning keeps anything that is overwritten ([ADR 0005](adr/0005-cloud-sync-in-phase-1.md)).
- **Collecting and loading are separate.** The sync runs whether or not my laptop is on. If I don't load for a week, the files wait in S3 ([ADR 0005](adr/0005-cloud-sync-in-phase-1.md)).
- **Each job gets only the access it needs.** The sync, the load and the upload each use a separate AWS role ([ADR 0028](adr/0028-a-separate-role-uploads-the-export.md)).
- **Real and fake data never mix.** Fake data has its own raw zone and its own warehouse file, and one rule picks which pair the load, the build and the dashboard use ([ADR 0023](adr/0023-one-rule-picks-the-warehouse.md)).
- **Loaders are safe to run again.** Each `make load` replaces the raw tables whole, so running it twice gives the same result ([ADR 0003](adr/0003-full-refresh-export-loader.md)).
- **Nothing about my plays is logged.** The sync's logs hold no track names, counts or times ([ADR 0016](adr/0016-scheduler-and-lambda-run-the-sync.md)). GitHub Actions runs CI only, on fake data.

## Where the code is

| Folder | What it holds |
|---|---|
| `ingestion/api/` | The sync, its Lambda handler, and the loader for its files |
| `ingestion/export/` | The export's uploader and loader |
| `ingestion/lookups/` | The track lookups and their loader |
| `ingestion/` | What those three share, and the entry points for `make load`, `make fake` and `make compare` ([ADR 0034](adr/0034-ingestion-has-one-folder-per-source.md)) |
| `transform/` | The dbt project |
| `dashboard/` | The Evidence site ([its plan](../dashboard/README.md)) |
| `infra/` | Terraform for everything on AWS |

## Known limits

- More than 50 plays between two syncs loses some. `make load` prints any possible gap, and a later export can fill it.
- The dashboard is only as fresh as my last `make all` and `make dashboard`.
- Spotify limits how many tracks can be looked up at a time, so lookups take several runs. Until a track has its answer, it shows by name only.
