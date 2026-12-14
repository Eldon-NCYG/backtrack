# Backtrack

An ELT pipeline over my Spotify listening history: an API sync every 30 minutes, backfilled from the lifetime export → a tested star schema in DuckDB → a dashboard that answers "what was I listening to in June 2022?"

**Why:** I wanted to see exactly what I was playing in any month, years back. Spotify's API only remembers my last 50 plays, and no existing tool gave me that view over data I control. So I'm building it, and using it to learn data engineering properly.

> Status: **Phase 1 (local MVP)** in progress. The phases are in [docs/phases/](docs/phases/README.md).
>
> Phase 1 was re-planned on 2026-11-25 to start from the API instead of the export ([ADR 0004](docs/adr/0004-api-first-mvp.md)). The first scaffold's export-first code was removed and the pipeline is being rebuilt one step at a time, each in its own pull request. Until that's done, the commands below describe the target, not what runs today.
>
> On 2026-11-27 the sync moved off my laptop and into the cloud. It lands in S3, so plays are collected whether or not the laptop is on ([ADR 0005](docs/adr/0005-cloud-sync-in-phase-1.md), [ADR 0014](docs/adr/0014-sync-runs-every-30-minutes.md)).
>
> It first ran on a scheduled GitHub Actions workflow, but GitHub started only a run or two of the 48 a day. Since 2026-12-14 AWS runs the sync: EventBridge Scheduler starts a Lambda function that runs it every 30 minutes ([ADR 0016](docs/adr/0016-scheduler-and-lambda-run-the-sync.md)), except from 2 am to 7 am Auckland time, when I'm asleep ([ADR 0018](docs/adr/0018-sync-pauses-from-2-to-7-am.md)). The workflow has no schedule now: it stays as a fallback I start by hand until the clean-up, a later change that deletes it.

## Architecture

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

Dashed boxes arrive in phase 2. More detail in [docs/architecture.md](docs/architecture.md).

**Stack:** Python, the Spotify Web API, AWS Lambda, EventBridge Scheduler, S3, Terraform, GitHub Actions (CI), DuckDB, Parquet, dbt, Evidence. Phase 2 adds the export backfill, MotherDuck and Dagster.

**No app database:** plays are append-only history that's only analysed, so they go straight into the warehouse. See [ADR 0001](docs/adr/0001-no-app-database.md).

## Data model

The target star schema, complete by the end of phase 2: one row in `fct_plays` per play, joined to the dimensions that describe it.

```mermaid
erDiagram
    fct_plays }o--o| dim_playlist : playlist_id
    fct_plays }o--|| dim_track : track_id
    fct_plays }o--|| dim_album : album_id
    fct_plays }o--|| dim_date : date_nz
    fct_plays }o--o| fct_sessions : session_id
    dim_track ||--o{ bridge_track_artist : track_id
    dim_artist ||--o{ bridge_track_artist : artist_id
    dim_album ||--o{ bridge_album_artist : album_id
    dim_artist ||--o{ bridge_album_artist : artist_id
```

- A track or album can have several artists, so artists are reached only through the two bridges. Position 0 is the primary artist ([ADR 0009](docs/adr/0009-artists-only-through-bridges.md)).
- A play that wasn't started from a playlist has a null `playlist_id` ([ADR 0010](docs/adr/0010-playlist-as-its-own-dimension.md)).
- Timestamps are UTC. `date_nz` is the play's day in New Zealand and joins to `dim_date`.

The columns and grains are in [docs/data-model.md](docs/data-model.md).

## Run it

Needs [uv](https://docs.astral.sh/uv/) and `make`. uv installs the pinned Python (3.12) itself.

```bash
make setup      # virtualenv + dependencies
make fake       # no Spotify app yet? generate fake API responses (kept apart from real data)
make all        # load the raw zone, then build and test every dbt model
make docs       # browse lineage and table docs in your browser
make package    # build build/sync.zip, the sync packaged as a Lambda function (not needed to try the project)
```

To use your real data, create a Spotify developer app and authorise it once ([docs/runbooks/spotify-api-setup.md](docs/runbooks/spotify-api-setup.md)), set up the S3 bucket, the sync's Lambda function and its schedule ([docs/runbooks/aws-setup.md](docs/runbooks/aws-setup.md)) and its heartbeat ([docs/runbooks/heartbeat-setup.md](docs/runbooks/heartbeat-setup.md)), then run `make all` to load and build. The API only returns the last 50 plays, so history builds up from the first sync; EventBridge Scheduler starts the sync every 30 minutes, except from 2 am to 7 am Auckland time. `data/` and `.env` are gitignored and nothing personal is committed.

## Repo layout

```
ingestion/     Python loaders and the fake data generator
transform/     dbt project
dashboard/     Evidence site
infra/         Terraform for the AWS resources
docs/          architecture, data model, data sources, phases, ADRs, runbooks, retros
tests/         pytest
```

## Privacy

This project processes personal data. Real listening data never leaves my machine or private storage. Spotify credentials live in three places only: `.env`, which is gitignored; AWS Parameter Store, encrypted; and, until the clean-up, GitHub Actions secrets. The sync prints nothing about plays, in the function's private logs or the workflow's public ones. The export's IP address field is dropped at load time. Tests, CI and any public demo use generated fake data.
