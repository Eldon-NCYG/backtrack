# Backtrack

An ELT pipeline over my Spotify listening history: an API sync every 30 minutes, backfilled from the lifetime export → a tested star schema in DuckDB → a dashboard that answers "what was I listening to in June 2022?"

**Why:** I wanted to see exactly what I was playing in any month, years back. Spotify's API only remembers my last 50 plays, and no existing tool gave me that view over data I control. So I'm building it, and using it to learn data engineering properly.

> Status: **Phase 2 (DuckDB and dbt)** in progress. Phase 1, the scheduled sync, is built, and its last step, the clean-up, came early, on 16 December ([ADR 0016](docs/adr/0016-scheduler-and-lambda-run-the-sync.md)). The phases are in [docs/phases/](docs/phases/README.md).
>
> On 2026-12-16 the roadmap was re-planned into five phases, each ending in something that works ([ADR 0019](docs/adr/0019-five-phases-each-ending-in-something-that-works.md)). The same day, DuckDB and dbt moved ahead of the export, which Spotify hadn't delivered yet ([ADR 0020](docs/adr/0020-duckdb-and-dbt-before-the-export.md)). The order is the scheduled sync, DuckDB and dbt, the export backfill, the dashboard, then photos and Google Timeline.
>
> Phase 1 was re-planned on 2026-11-25 to start from the API instead of the export ([ADR 0004](docs/adr/0004-api-first-mvp.md)). The first scaffold's export-first code was removed and the pipeline is being rebuilt one step at a time, each in its own pull request. Until that's done, the commands below describe the target, not what runs today.
>
> On 2026-11-27 the sync moved off my laptop and into the cloud. It lands in S3, so plays are collected whether or not the laptop is on ([ADR 0005](docs/adr/0005-cloud-sync-in-phase-1.md), [ADR 0014](docs/adr/0014-sync-runs-every-30-minutes.md)).
>
> It first ran on a scheduled GitHub Actions workflow, but GitHub started only a run or two of the 48 a day. Since 2026-12-14 AWS runs the sync: EventBridge Scheduler starts a Lambda function that runs it every 30 minutes ([ADR 0016](docs/adr/0016-scheduler-and-lambda-run-the-sync.md)), except from 2 am to 8 am Auckland time, when I'm asleep ([ADR 0018](docs/adr/0018-sync-pauses-from-2-to-8-am.md)). The workflow is gone: GitHub Actions runs CI only.

## Architecture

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

Each box names the phase that builds it, and a box with no phase is phase 1's. Dashed boxes are phase 4's extras. More detail in [docs/architecture.md](docs/architecture.md).

**Stack:** Python, the Spotify Web API, AWS Lambda, EventBridge Scheduler, S3, Terraform and GitHub Actions (CI) in phase 1; DuckDB, Parquet and dbt in phase 2; Evidence in phase 4, then MotherDuck and Dagster as its extras.

**No app database:** plays are append-only history that's only analysed, so they go straight into the warehouse. See [ADR 0001](docs/adr/0001-no-app-database.md).

## Data model

The target star schema, built in phase 2 and rebuilt with the export in phase 3, with the `dim_artist` snapshot added in phase 4: one row in `fct_plays` per play, joined to the dimensions that describe it.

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
make load       # load the raw zone into the warehouse's raw tables (safe to re-run)
make build      # build and test the dbt models on the warehouse `make load` filled (eleven models so far: five staging views, the catalogue's five marts and `dim_date`)
make all        # make load, then make build
make package    # build build/sync.zip, the sync packaged as a Lambda function (not needed to try the project)
```

With no `.env`, `make load` loads the fake raw zone, `data/fake/raw`, into a warehouse of its own, `data/fake/listening.duckdb`. With one, `RAW_ROOT` is the folder of real raw files to load and `WAREHOUSE` is the DuckDB file they load into, both inside `data/`. With `RAW_BUCKET` set too, `make load` first tops up `RAW_ROOT` from the S3 bucket: it downloads the files that aren't there yet ([ADR 0022](docs/adr/0022-make-load-tops-up-a-local-copy.md)). `make load OFFLINE=1` skips the top-up and loads what is already there. `make load FAKE=1` loads the fake data whatever `.env` says.

`make build` runs dbt on the warehouse file `make load` picks, fake or real, by asking the loader for it ([ADR 0023](docs/adr/0023-one-rule-picks-the-warehouse.md)). `dbt build` tests the two raw tables (`not_null` on the columns the loader always fills and a key test on each), then builds and tests the models. The first model, `stg_plays`, is built: a view in the `staging` schema with one row per play, the repeats removed and the New Zealand day worked out ([ADR 0024](docs/adr/0024-staging-holds-the-play-only.md)). The catalogue's four staging models are built too, `stg_tracks`, `stg_albums`, `stg_track_artists` and `stg_album_artists`: views with one row per track, per album and per artist credit, read out of the same plays, with no `user_id` ([ADR 0025](docs/adr/0025-listening-tables-carry-user-id.md)). The first marts are built from those four: `dim_track`, `dim_album`, `dim_artist`, `bridge_track_artist` and `bridge_album_artist`, tables in the `marts` schema with one row per track, per album, per artist and per artist credit. Each key is tested, a `relationships` test stands in for each foreign key, and a track or an album without exactly one position-0 artist fails the build ([ADR 0009](docs/adr/0009-artists-only-through-bridges.md)). `dim_date` is built too: a table in `marts` with one row per New Zealand calendar day, counted from the day of the first play to the day of the last sync that was loaded, so a day with no plays has a row and shows as zero, and the quiet days after the last play are there too. That zero is true as long as the sync kept up: a response holds the last 50 plays, so more than 50 plays between two syncs loses some, and `make load` prints the possible gaps ([ADR 0006](docs/adr/0006-sync-keeps-no-cursor.md)). Still to come: `stg_playlists`, `int_sessions`, `fct_sessions`, `fct_plays`, `dim_playlist` and `mart_monthly_top`. All but `stg_playlists` are the rest of step 4 of phase 2. `make docs` is its own change after the staging models: it will browse their lineage and table docs. Run before a load, `make build` stops and says what to run first.

To use your real data, create a Spotify developer app and authorise it once ([docs/runbooks/spotify-api-setup.md](docs/runbooks/spotify-api-setup.md)), set up the S3 bucket, the sync's Lambda function and its schedule ([docs/runbooks/aws-setup.md](docs/runbooks/aws-setup.md)) and its heartbeat ([docs/runbooks/heartbeat-setup.md](docs/runbooks/heartbeat-setup.md)), then run `make all` to load and build. The API only returns the last 50 plays, so history builds up from the first sync; EventBridge Scheduler starts the sync every 30 minutes, except from 2 am to 8 am Auckland time. Everything older comes from the lifetime export ([docs/runbooks/request-spotify-export.md](docs/runbooks/request-spotify-export.md)), uploaded to the bucket in phase 3. `data/` and `.env` are gitignored and nothing personal is committed.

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

This project processes personal data. Real listening data never leaves my machine or private storage. Spotify credentials live in two places only: `.env`, which is gitignored, and AWS Parameter Store, encrypted. The sync prints nothing about plays, and the function's logs are private. The export's IP address field is dropped before the upload, so it is never stored. Tests, CI and any public demo use generated fake data.
