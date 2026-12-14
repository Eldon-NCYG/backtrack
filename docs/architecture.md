# Architecture

Editable diagram: [architecture.excalidraw](architecture.excalidraw) (open at excalidraw.com, or with the VS Code Excalidraw extension).

## Overview

```mermaid
flowchart LR
    subgraph SRC["Sources"]
        API["Spotify Web API<br/>last 50 plays"]
        EXP["Spotify export<br/>lifetime JSON"]:::p2
        ENR["MusicBrainz + Open-Meteo<br/>genres, weather"]:::p2
    end

    subgraph EL["Extract & load (Python)"]
        SYNC["sync_recently_played.py<br/>every 30 min, EventBridge Scheduler + Lambda"]
        LOAD["load_export.py<br/>full refresh, backfill"]:::p2
        ENRJ["enrich.py<br/>metadata, genres, weather"]:::p2
    end

    RAW[("Raw zone<br/>S3 bucket")]

    subgraph WH["Warehouse: DuckDB → MotherDuck"]
        R["raw<br/>plays_api, plays_export,<br/>tracks, artists, weather"]
        S["staging<br/>stg_plays"]
        M["marts<br/>fct_plays, fct_sessions,<br/>dim_track, dim_artist, dim_date"]
        R -->|dbt| S -->|dbt| M
    end

    DASH["Evidence dashboard<br/>local → public site"]

    API --> SYNC
    EXP --> LOAD
    ENR --> ENRJ
    SYNC --> RAW
    LOAD --> RAW
    ENRJ --> RAW
    RAW --> R
    M --> DASH

    ORCH["Orchestration:<br/>EventBridge Scheduler sync + make (P1) → nightly build → Dagster (P2)"]:::ops

    classDef p2 stroke-dasharray: 5 5
    classDef ops fill:#eee,stroke:#999
```

Dashed boxes arrive in phase 2.

## Flow

1. **Sources.** The Web API only returns the last 50 plays, so it can keep data current but can't backfill. Phase 1 syncs it every 30 minutes and builds history from the first sync onward. The extended streaming history export covers the account's lifetime and backfills everything earlier in phase 2. See [data-sources.md](data-sources.md).
2. **Extract and load.** One Python loader per source, all with the same contract: land the extract in the raw zone, write one raw table, safe to re-run, row count and date range printed. The API sync runs every 30 minutes: EventBridge Scheduler starts a Lambda function that runs it ([ADR 0016](adr/0016-scheduler-and-lambda-run-the-sync.md), [ADR 0014](adr/0014-sync-runs-every-30-minutes.md)). It pauses from 2 am to 7 am Auckland time, when I'm asleep ([ADR 0018](adr/0018-sync-pauses-from-2-to-7-am.md)). A heartbeat alerts me when it has stopped ([ADR 0015](adr/0015-heartbeat-from-a-ping-service.md)). A GitHub Actions workflow ran it first ([ADR 0005](adr/0005-cloud-sync-in-phase-1.md)). That workflow has no schedule now: it stays as a fallback I start by hand until the clean-up, a later change that deletes it. The workflow's logs are public and the function's are private. The sync prints nothing about plays in either, and `make load` prints the row count and date range for it. It keeps no cursor: every run saves the last 50 plays, and the repeats are removed downstream ([ADR 0006](adr/0006-sync-keeps-no-cursor.md)). Once the plays are saved, the same run saves the details of each playlist they were started from, and a failed lookup never fails the run ([ADR 0008](adr/0008-sync-fetches-playlist-details.md)). The export loader is a full refresh ([ADR 0003](adr/0003-full-refresh-export-loader.md)).
3. **Raw zone.** A copy of every extract as delivered, partitioned by source and year or date. The one exception is the privacy rule: the export's `ip_addr` is dropped before anything lands. The warehouse can always be rebuilt from it. Real plays land in a private S3 bucket from phase 1, and fake data uses a local `data/fake/raw/` folder. Both use one layout: in the bucket a plays response is `raw/spotify_api/recently_played/dt=<fetch date>/<fetch time>.json`, uploaded as delivered ([ADR 0012](adr/0012-uploads-are-as-delivered-and-write-once.md)). The bucket is the only copy of plays the API has since forgotten, so nothing in daily use can delete from it and versioning keeps anything that is overwritten. Access and cost guardrails: [ADR 0005](adr/0005-cloud-sync-in-phase-1.md).
4. **Warehouse.** DuckDB, with three schemas: `raw` (written by loaders), `staging` and `marts` (written by dbt).
5. **Transform.** dbt models: staging (rename, cast, filter), intermediate (sessions), marts (facts and dimensions).
6. **Serve.** An Evidence dashboard that reads only from `marts`. Its pages are planned in [dashboard/README.md](../dashboard/README.md).

## From the bucket to the warehouse

Steps 3 and 4 of the flow, in plain terms.

The S3 bucket is the landing zone for the API calls, and the permanent archive. Every 30 minutes the sync drops Spotify's answer there, exactly as it arrived, before anything reads it. The files then wait for `make load`.

- **Copied, not moved.** Loading copies the files into the warehouse. They stay in the bucket for good.
- **The bucket is the real record.** The warehouse is a copy that can be deleted and rebuilt from the bucket at any time.
- **Collecting and loading run on different clocks.** The sync runs every 30 minutes in the cloud, whether or not my laptop is on. The warehouse changes only when I run `make load` or `make all` by hand, so the dashboard is as fresh as my last run. Not loading for a week loses nothing: the files wait in the bucket. Phase 2 replaces the manual load with a nightly build.

`make load` does four things on my laptop:

1. **Signs in** to AWS with read-only access to the bucket.
2. **Reads the files.** Each one is a single API response holding up to 50 plays.
3. **Turns them into rows.** Every play becomes one row. A play can appear in more than one file, so repeats are dropped before the marts. Where and how is an open question in the [phase 1 spec](phases/phase-1-local-mvp.md).
4. **Saves a table.** It writes the rows to `raw.plays_api` in the local DuckDB file, then prints how many plays there are and what dates they cover.

After that, dbt works only from that table and never touches S3. With fake data the same steps read a local folder, and there is no sign-in.

## Phase 1 vs phase 2

| | Phase 1 | Phase 2 |
|---|---|---|
| Sources | API | API + export + enrichment |
| History covered | From the first sync | Account lifetime |
| Raw zone | S3 bucket (Terraform) for API plays; `data/fake/raw/` for fake data | The same bucket, plus the export |
| Warehouse | `data/listening.duckdb` | MotherDuck |
| Scheduling | EventBridge Scheduler starts the sync's Lambda function every 30 minutes, and nothing else schedules it: the GitHub Actions workflow is a fallback I start by hand until the clean-up; `make all` by hand on my laptop | A nightly build on GitHub Actions, then Dagster |
| Dashboard | Local | Public static site |
