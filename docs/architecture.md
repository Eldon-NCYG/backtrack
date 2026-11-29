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
        SYNC["sync_recently_played.py<br/>hourly, GitHub Actions"]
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

    ORCH["Orchestration:<br/>GitHub Actions sync + make (P1) → nightly build → Dagster (P2)"]:::ops

    classDef p2 stroke-dasharray: 5 5
    classDef ops fill:#eee,stroke:#999
```

Dashed boxes arrive in phase 2.

## Flow

1. **Sources.** The Web API only returns the last 50 plays, so it can keep data current but can't backfill. Phase 1 syncs it every hour and builds history from the first sync onward. The extended streaming history export covers the account's lifetime and backfills everything earlier in phase 2. See [data-sources.md](data-sources.md).
2. **Extract and load.** One Python loader per source, all with the same contract: land the extract in the raw zone, write one raw table, safe to re-run, row count and date range printed. The API sync runs hourly in GitHub Actions ([ADR 0005](adr/0005-cloud-sync-in-phase-1.md)). Its logs are public, so it prints nothing about plays, and `make load` prints the row count and date range for it. It keeps no cursor: every run saves the last 50 plays, and the repeats are removed downstream ([ADR 0006](adr/0006-sync-keeps-no-cursor.md)). The export loader is a full refresh ([ADR 0003](adr/0003-full-refresh-export-loader.md)).
3. **Raw zone.** A copy of every extract as delivered, partitioned by source and year or date. The one exception is the privacy rule: the export's `ip_addr` is dropped before anything lands. The warehouse can always be rebuilt from it. Real plays land in a private S3 bucket from phase 1, and fake data uses a local `data/raw/` folder. The bucket is the only copy of plays the API has since forgotten, so nothing in daily use can delete from it and versioning keeps anything that is overwritten. Access and cost guardrails: [ADR 0005](adr/0005-cloud-sync-in-phase-1.md).
4. **Warehouse.** DuckDB, with three schemas: `raw` (written by loaders), `staging` and `marts` (written by dbt).
5. **Transform.** dbt models: staging (rename, cast, filter), intermediate (sessions), marts (facts and dimensions).
6. **Serve.** An Evidence dashboard that reads only from `marts`.

## Phase 1 vs phase 2

| | Phase 1 | Phase 2 |
|---|---|---|
| Sources | API | API + export + enrichment |
| History covered | From the first sync | Account lifetime |
| Raw zone | S3 bucket (Terraform) for API plays; `data/raw/` for fake data | The same bucket, plus the export |
| Warehouse | `data/listening.duckdb` | MotherDuck |
| Scheduling | GitHub Actions runs the sync hourly; `make all` by hand on my laptop | A nightly build on GitHub Actions, then Dagster |
| Dashboard | Local | Public static site |
