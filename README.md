# Backtrack

An ELT pipeline over my Spotify listening history: an hourly API sync, backfilled from the lifetime export → a tested star schema in DuckDB → a dashboard that answers "what was I listening to in June 2022?"

**Why:** I wanted to see exactly what I was playing in any month, years back. Spotify's API only remembers my last 50 plays, and no existing tool gave me that view over data I control. So I'm building it, and using it to learn data engineering properly.

> Status: **Phase 1 (local MVP)** in progress. See the [roadmap](#roadmap).
>
> Phase 1 was re-planned on 2026-11-25 to start from the API instead of the export ([ADR 0004](docs/adr/0004-api-first-mvp.md)). The first scaffold's export-first code was removed and the pipeline is being rebuilt one step at a time, each in its own pull request. Until that's done, the commands below describe the target, not what runs today.
>
> On 2026-11-27 the hourly sync moved off my laptop: it runs on GitHub Actions and lands in S3, so plays are collected whether or not the laptop is on ([ADR 0005](docs/adr/0005-cloud-sync-in-phase-1.md)).

## Architecture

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

Dashed boxes arrive in phase 2. More detail in [docs/architecture.md](docs/architecture.md).

**Stack:** Python, the Spotify Web API, GitHub Actions, S3, Terraform, DuckDB, Parquet, dbt, Evidence. Phase 2 adds the export backfill, MotherDuck and Dagster.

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
```

To use your real data, create a Spotify developer app and authorise it once ([docs/runbooks/spotify-api-setup.md](docs/runbooks/spotify-api-setup.md)), set up the S3 bucket and the sync workflow ([docs/runbooks/aws-setup.md](docs/runbooks/aws-setup.md)), then run `make all` to load and build. The API only returns the last 50 plays, so history builds up from the first sync; a scheduled GitHub Actions workflow runs the sync every hour. `data/` and `.env` are gitignored and nothing personal is committed.

## Roadmap

| Phase | Scope | Done when |
|---|---|---|
| 1. Local MVP | Hourly API sync (GitHub Actions → S3) → DuckDB → dbt → local dashboard | `make all` on a fresh clone builds everything from fake data, and my dashboard shows what I played yesterday |
| 2. Backfill, automated + cloud | Lifetime export backfill, MotherDuck, orchestration, public dashboard | The dashboard shows June 2022, and yesterday's plays appear on the public dashboard with no manual steps |
| 3. Photos | Photo metadata joined to plays | Any day shows plays and photos in order |
| 4. Google Timeline | Places and trips joined to plays and photos | The day view shows where I was, what I played and my photos |
| 5. Front end + other people | Timeline UI, accounts, more music services | Someone else can upload their exports and see only their own timeline |

Phase specs live in [docs/phases/](docs/phases/).

## Key decisions

Recorded as ADRs in [docs/adr/](docs/adr/):

- [0001](docs/adr/0001-no-app-database.md): no app database. Plays go straight to the warehouse.
- [0002](docs/adr/0002-duckdb-as-warehouse.md): DuckDB locally, MotherDuck in phase 2.
- [0003](docs/adr/0003-full-refresh-export-loader.md): the export loader does a full refresh, not incremental.
- [0004](docs/adr/0004-api-first-mvp.md): the MVP starts from the API. The export is a phase 2 backfill.
- [0005](docs/adr/0005-cloud-sync-in-phase-1.md): the hourly sync runs in the cloud from phase 1, with access and cost guardrails for AWS.
- [0006](docs/adr/0006-sync-keeps-no-cursor.md): the sync keeps no cursor. Every run saves the last 50 plays and the repeats are removed downstream.
- [0007](docs/adr/0007-album-as-its-own-dimension.md): the album is its own dimension, joined straight from `fct_plays`, not folded into `dim_track`.
- [0008](docs/adr/0008-sync-fetches-playlist-details.md): the sync also saves the details of each playlist the plays were started from. A failed lookup never fails the run.
- [0009](docs/adr/0009-artists-only-through-bridges.md): artists are reached only through the track and album bridges. The primary artist is position 0, not a `primary_artist_id` column.
- [0010](docs/adr/0010-playlist-as-its-own-dimension.md): the playlist is its own type 1 dimension, with a row for every playlist played from, even one that can't be read.
- [0011](docs/adr/0011-count-plays-not-minutes.md): the dashboard counts plays, not minutes. The API has no listen time, and the export's stops on the day it was requested.
- [0012](docs/adr/0012-uploads-are-as-delivered-and-write-once.md): the sync uploads each response to S3 as delivered, with no gzip, and with a write that can add an object but never overwrite one.
- [0013](docs/adr/0013-sync-workflow-uses-repo-secrets.md): the sync workflow keeps its five secrets as repo secrets, not in a GitHub environment, which would change who AWS sees.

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

This project processes personal data. Real listening data never leaves my machine or private storage. Spotify credentials live only in `.env`, which is gitignored, and in GitHub Actions secrets. The sync's logs are public, so they say nothing about plays. The export's IP address field is dropped at load time. Tests, CI and any public demo use generated fake data.
