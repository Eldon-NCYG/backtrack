# Backtrack

An ELT pipeline over my Spotify listening history: an API sync every 30 minutes, backfilled from the lifetime export → a tested star schema in DuckDB → a dashboard that answers "what was I listening to in June 2022?"

**Why:** I wanted to see exactly what I was playing in any month, years back. Spotify's API only remembers my last 50 plays, and no existing tool gave me that view over data I control. So I'm building it, and using it to learn data engineering properly.

> Status: **Phase 4 (dashboard)** in progress. Phase 1, the scheduled sync, phase 2, DuckDB and dbt, and phase 3, the export backfill, are built. The phases are in [docs/phases/](docs/phases/README.md), and the decisions behind them are in [docs/adr/](docs/adr/README.md).
>
> The pipeline is being built one step at a time, each in its own pull request. Until that's done, the commands below describe the target, not what runs today.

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

Each box names the phase that builds it, and a box with no phase is phase 1's. Dashed boxes are phase 4's extras. The track lookups' answers stay on my laptop and never reach the bucket ([ADR 0031](docs/adr/0031-track-lookups-land-on-the-laptop-only.md)). More detail in [docs/architecture.md](docs/architecture.md).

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
    fct_plays }|--|| fct_sessions : session_id
    fct_sessions }o--|| dim_date : date_nz
    dim_track ||--o{ bridge_track_artist : track_id
    dim_artist ||--o{ bridge_track_artist : artist_id
    dim_album ||--o{ bridge_album_artist : album_id
    dim_artist ||--o{ bridge_album_artist : artist_id
```

- A track or album can have several artists, so artists are reached only through the two bridges. Position 0 is the primary artist ([ADR 0009](docs/adr/0009-artists-only-through-bridges.md)).
- A play that wasn't started from a playlist has a null `playlist_id` ([ADR 0010](docs/adr/0010-playlist-as-its-own-dimension.md)).
- Timestamps are UTC. `date_nz` is the play's day in New Zealand and joins to `dim_date`. `hour_nz` is its hour of the day there, from 0 to 23.

The columns and grains are in [docs/data-model.md](docs/data-model.md).

## Run it

Needs [uv](https://docs.astral.sh/uv/) and `make`. uv installs the pinned Python (3.12) itself.

```bash
make setup      # virtualenv + dependencies
make fake       # no Spotify app yet? generate fake API responses, a fake export and fake track answers (kept apart from real data)
make load       # load the raw zone into the warehouse's raw tables (safe to re-run)
make build      # build and test the dbt models on the warehouse `make load` filled (twenty-four models: eight staging views, `int_sessions`, the catalogue's five marts, `dim_date`, `dim_playlist`, the two facts, `mart_monthly_top`, `mart_track_first_play`, and the sync's own four, `fct_sync_runs`, `fct_possible_gaps`, `mart_sync_days` and `mart_playlist_answers`)
make all        # make load, then make build
make dashboard-build  # build the dashboard's static site in dashboard/build from that warehouse (needs Node 24; the first run installs the Node packages)
make dashboard  # build the dashboard, then serve it at http://127.0.0.1:8000 (REFRESH=1 runs make all first, PHONE=1 serves it to the home network)
make package    # build build/sync.zip, the sync packaged as a Lambda function (not needed to try the project)
make upload FAKE=1  # dry run of the export's uploader on the fake export (not needed to try the project)
make enrich     # dry run of the track lookups: how many tracks only the export has still have no answer (not needed to try the project)
make compare    # how the two sources compare where they overlap, in counts and shares (reads the warehouse `make build` built, writes nothing)
make detail-shape  # print `yes` or `no`: would one built page for each artist, song and playlist be more pages than build in five minutes? (reads the warehouse `make build` built, writes nothing)
```

With no `.env`, `make load` loads the fake raw zone, `data/fake/raw`, into a warehouse of its own, `data/fake/listening.duckdb`. With one, `RAW_ROOT` is the folder of real raw files to load and `WAREHOUSE` is the DuckDB file they load into, both inside `data/`. With `RAW_BUCKET` set too, `make load` first tops up `RAW_ROOT` from the S3 bucket: it downloads the files that aren't there yet ([ADR 0022](docs/adr/0022-make-load-tops-up-a-local-copy.md)). `make load OFFLINE=1` skips the top-up and loads what is already there. `make load FAKE=1` loads the fake data whatever `.env` says.

`make fake` also writes a fake export to `data/fake/export/`, beside the fake raw zone: a fake download, with a made-up `ip_addr` in every record. It then lands the cleaned copy in the fake raw zone, with `ip_addr` dropped. The export's uploader is built (phase 3): `make upload` is a dry run, `make upload CONFIRM=1` uploads and `make upload CHECK=1` reads the upload back and compares it. Add `FAKE=1` and each works on the fake export and the fake raw zone, and never reaches AWS. `make load` loads the newest delivery of the export in the raw zone, fake or real, into `raw.plays_export`, and prints its row count, its date range and a profile of it. The upload permission is applied ([ADR 0028](docs/adr/0028-a-separate-role-uploads-the-export.md)), and the real export is in the raw zone: uploaded on 23 December 2026 with `ip_addr` dropped, and checked with `make upload CHECK=1`. The real export is loaded into `raw.plays_export`: its row count and date range equalled the dry run's, and the download is deleted from my laptop. The track lookups' first real run and the first real build of the two sources together have both happened (phase 3).

The union of the two sources is built (phase 3): `stg_plays` holds the API's plays and the export's music records together, one row per play ([ADR 0032](docs/adr/0032-one-row-per-play-from-the-api-and-the-export.md)). An API play and an export record of the same track within 1 second are one play, kept with the export's time and listen time and the API's playlist. The export's duplicates collapse to one row, podcasts are filtered out, and a play counts when it ran 30 seconds or more and was not skipped: a skipped or a short play stays in `fct_plays`, and no count includes it. It is built and tested on fake data. The first real build of the whole history has run: a real `make all` passed on it, every model and every test.

The track lookups are built (phase 3). The export gives a track's URI and names and no ISRC, album ID or artist IDs, so `make enrich` asks Spotify for each track that only the export has, one request per track. `make enrich` is a dry run: it prints how many tracks have no answer yet and an estimate of the time, and makes no request. `make enrich CONFIRM=1` looks them up, slowly, and stops itself on a 429. Run again, it carries on, because a saved answer is never asked for twice. Each answer lands as delivered in the raw zone on my laptop only, never in the bucket ([ADR 0031](docs/adr/0031-track-lookups-land-on-the-laptop-only.md)), and `make load` reads the answers into `raw.tracks`. It prints counts only: no track name, track ID or ISRC. `make fake` writes fake answers for the fake export's own tracks, so `make load` builds `raw.tracks` with no Spotify app. The first real run has happened. It stopped by design when Spotify answered that the app's quota was used up (a 429 with `QUOTA_EXCEEDED`). The answers it saved are kept, and `make load` has loaded them into my `raw.tracks`. The rest are looked up in later runs of `make enrich CONFIRM=1`, one after each wait Spotify asks for, and each run picks up where the last stopped. Until then a track not looked up yet stays a name-only row (`stg_tracks.source` is `export`).

The marts are rebuilt on both sources and the lookups (phase 3): the catalogue's staging models read the found answers in `raw.tracks`, so a track only the export has gets its ISRC, its album and its artists, and a play only the export has takes the album of its track ([ADR 0033](docs/adr/0033-the-catalogue-reads-the-track-lookups.md)). A track with no answer yet, or one Spotify didn't have, stays a name with no album and no artists. `make compare` prints how the two sources compare in the window both cover: how many plays both have, how many only the API has, and how many only the export has, counted and not counted apart. It reads the warehouse `make build` built, opened read-only, and prints counts and shares only: no track, no ID and no date. It stops with no numbers when a play in that window is not in `fct_plays` yet, which is a `make load` with no `make build` after it, and says to run `make build`. That is every model of phase 3, built and tested on fake data. The first real build of the whole history and the load of the first real lookups have both happened: a real `make all` passed, every model and every test, on the answers saved so far.

`make build` runs dbt on the warehouse file `make load` picks, fake or real, by asking the loader for it ([ADR 0023](docs/adr/0023-one-rule-picks-the-warehouse.md)). `dbt build` tests the API's three raw tables, the export's and the track lookups' (`not_null` on the columns the loader always fills and a key test on each), then builds and tests the models. The first model, `stg_plays`, is built: a view in the `staging` schema with one row per play, the repeats removed and the New Zealand day worked out ([ADR 0024](docs/adr/0024-staging-holds-the-play-only.md)). The catalogue's four staging models are built too, `stg_tracks`, `stg_albums`, `stg_track_artists` and `stg_album_artists`: views with one row per track, per album and per artist credit, read out of the same plays, with no `user_id` ([ADR 0025](docs/adr/0025-listening-tables-carry-user-id.md)). They read the track lookups' found answers too, so a track only the export has gets its ISRC, its album and its artists: the API's copy wins, then a lookup's answer, then the export's name ([ADR 0033](docs/adr/0033-the-catalogue-reads-the-track-lookups.md)). The first marts are built from those four: `dim_track`, `dim_album`, `dim_artist`, `bridge_track_artist` and `bridge_album_artist`, tables in the `marts` schema with one row per track, per album, per artist and per artist credit. Each key is tested, a `relationships` test stands in for each foreign key, and a track or an album without exactly one position-0 artist fails the build ([ADR 0009](docs/adr/0009-artists-only-through-bridges.md)). `dim_date` is built too: a table in `marts` with one row per New Zealand calendar day, counted from the day of the first play to the day of the last sync that was loaded, so a day with no plays has a row and shows as zero, and the quiet days after the last play are there too. That zero is true as long as the sync kept up: a response holds the last 50 plays, so more than 50 plays between two syncs loses some, and `make load` prints the possible gaps ([ADR 0006](docs/adr/0006-sync-keeps-no-cursor.md)). `int_sessions`, `fct_sessions` and `fct_plays` are built too. `int_sessions` is a view in the `intermediate` schema that puts each play in a listening session: a new one starts after more than 30 minutes without a play ([ADR 0026](docs/adr/0026-a-new-session-after-30-minutes.md)). `fct_sessions` is a table in `marts` with one row per session, and `fct_plays` is a table in `marts` with one row per play, carrying the IDs of its track, album, day and session. A test fails the build if `fct_plays` doesn't have exactly the plays of `stg_plays`, and another if a play and its track disagree on the album ([ADR 0007](docs/adr/0007-album-as-its-own-dimension.md)). `stg_playlists`, `dim_playlist` and `mart_monthly_top` are built too. `stg_playlists` is a view in the `staging` schema with one row per playlist per user, from the answer the sync fetched last. `dim_playlist` is a table in `marts` with one row per playlist played from: its rows come from the plays, so a playlist that could never be read has a row with no name, and a `relationships` test checks `fct_plays.playlist_id` against it ([ADR 0010](docs/adr/0010-playlist-as-its-own-dimension.md)). `mart_monthly_top` is a table in `marts` with one row per track per user per New Zealand month, with its plays and its rank, and a test fails the build if its plays don't add up to the counted rows of `fct_plays`. That is every model of phase 2. Phase 4 adds an eighteenth, `mart_track_first_play`: a table in `marts` with one row per track per user, with the user's first counted play of the track and its New Zealand day, and a test fails the build if a row is not that play ([ADR 0035](docs/adr/0035-a-songs-first-play-is-its-first-counted-play.md)). Since the union, each of them covers both sources. Phase 4 adds six more, for the Data health page: `stg_sync_runs` and `stg_response_plays`, two views in `staging`, and `fct_sync_runs`, `fct_possible_gaps`, `mart_sync_days` and `mart_playlist_answers`, four tables in `marts` with one row per run of the sync, per possible gap, per user per day up to the day of the load, and per user, which says whether playlist answers have kept up with the plays. They read a raw table of their own, `raw.responses_api`, with one row per response the sync saved, an empty one included, and a test holds the gap rule in SQL equal to the one `make load` prints ([ADR 0037](docs/adr/0037-data-health-from-dbt-models-and-dbts-results-file.md)). `make build` passes 207 checks on the fake data: 183 tests and the 24 models. `make docs` is its own change after the staging models: it will browse their lineage and table docs. Run before a load, `make build` stops and says what to run first.

The dashboard's pages are built (phase 4): an Evidence project in `dashboard/` with the Overview page, the Charts page, the Habits page, the Data health page, and a detail page each for an artist, a song and a playlist. The Overview has a period picker, five totals, new favourites, the most played songs, artists and playlists with their covers, plays over time and the listening clock. The Charts page ranks songs, artists, albums and playlists, each in a tab of its own: a top 15 with rank movement, covers, share and a trend, the top 4 over time and the number one of every month. The Habits page shows how I listen: session totals, the busiest hour and day, the listening clock, every day for a year, where plays start, how long sessions last and skips. Data health shows whether the sync kept up, the possible gaps, the playlists with no name, whether playlist answers are still being saved and how the last dbt build went, and checks that the rows the site was built with match the marts. On a site built from the fake data it says the sync is late: the status is as of the load, and the fake responses' fetch times are weeks before any load. Its last 30 days then show no run. A detail page shows one artist, song or playlist for all time: the one its address asks for, or the most played one. Each name on the Overview and the Charts page links to its own, wherever it has one. Every page warns at its top when the last dbt build had a failure, and links to Data health, which names what failed. It needs Node 24 and npm. `make dashboard-build` builds a static site in `dashboard/build` from the warehouse `make build` reads, and stops if there is no warehouse yet. It stops, too, when `make load` ran after the last `make build`, or that build was stopped part way or could not start: run `make build` first. The first run installs the Node packages from the lock file, about 840 of them at frozen versions ([ADR 0030](docs/adr/0030-legacy-evidence-pinned.md)). `make dashboard` builds the site, then serves it on this laptop only, at `http://127.0.0.1:8000`, until Ctrl-C. `make dashboard REFRESH=1` runs `make all` first and stops if it fails. `make dashboard PHONE=1` serves it to the home network and prints the address to open on a phone: the site has no login, so anyone on that network can open it. How it works is in [dashboard/README.md](dashboard/README.md).

To use your real data, create a Spotify developer app and authorise it once ([docs/runbooks/spotify-api-setup.md](docs/runbooks/spotify-api-setup.md)), set up the S3 bucket, the sync's Lambda function and its schedule ([docs/runbooks/aws-setup.md](docs/runbooks/aws-setup.md)) and its heartbeat ([docs/runbooks/heartbeat-setup.md](docs/runbooks/heartbeat-setup.md)), then run `make all` to load and build. The API only returns the last 50 plays, so history builds up from the first sync; EventBridge Scheduler starts the sync every 30 minutes, except from 2 am to 8 am Auckland time. Everything older comes from the lifetime export ([docs/runbooks/request-spotify-export.md](docs/runbooks/request-spotify-export.md)), uploaded to the bucket in phase 3. `data/` and `.env` are gitignored and nothing personal is committed.

## Repo layout

```
ingestion/     Python loaders, one folder per source (api/, export/, lookups/), with what they share in the root
transform/     dbt project
dashboard/     Evidence site
infra/         Terraform for the AWS resources
docs/          architecture, data model, data sources, phases, ADRs, runbooks, retros
tests/         pytest
```

## Privacy

This project processes personal data. Real listening data never leaves my machine or private storage. Spotify credentials live in two places only: `.env`, which is gitignored, and AWS Parameter Store, encrypted. The sync prints nothing about plays, and the function's logs are private. The export's IP address field is dropped before the upload, so it is never stored. Tests, CI and any public demo use generated fake data.
