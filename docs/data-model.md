# Data model

Column-level docs live in the dbt `.yml` files. Run `make docs` to browse them with lineage. This page covers the shape and the grain of each table.

## Layers

| Schema | Written by | Purpose |
|---|---|---|
| `raw` | Python loaders | Source data as delivered. Never edited by dbt. |
| `staging` | dbt | One model per source concept. Rename, cast, filter. No joins. |
| `marts` | dbt | Facts and dimensions the dashboard reads. |

## Phase 1 models

| Model | Grain | Status |
|---|---|---|
| `raw.plays_api` | One row per play returned by the API | Week 3 |
| `stg_plays` | One music play | Week 4 |
| `int_sessions` | One play, with a session number (new session after a 30 min gap) | Week 5 |
| `fct_plays` | One play | Week 5 |
| `fct_sessions` | One listening session | Week 5 |
| `dim_date` | One calendar day | Week 5 |
| `mart_monthly_top` | One track per month, ranked | Week 5 |

Phase 1 plays come from the API only, so `stg_plays` has a single source. The API doesn't return `ms_played` or `skipped`, so those columns, the stream flag and `fct_sessions.skips` wait for phase 2.

The sync also saves the details of each playlist a play was started from, as raw files ([ADR 0008](adr/0008-sync-fetches-playlist-details.md)). No model reads them yet.

Phase 2 adds `raw.plays_export` (one row per play in the export). `stg_plays` then unions the two sources, the export wins where they overlap, and podcasts are filtered out.

## Target star schema (end of phase 2)

```mermaid
erDiagram
    fct_plays {
        int user_id
        timestamptz played_at
        string track_id FK
        string album_id FK
        date date_day FK
        int session_id FK
        int ms_played
        bool is_stream
        bool skipped
        string source
    }
    fct_sessions {
        int session_id PK
        int user_id
        timestamptz started_at
        timestamptz ended_at
        int tracks_played
        int skips
    }
    dim_track {
        string track_id PK
        string track_uri
        string isrc
        string track_name
        string album_id
        int duration_ms
    }
    dim_album {
        string album_id PK
        string album_name
        string album_type
        int release_year
        int total_tracks
        string album_image_url
    }
    dim_artist {
        string artist_id PK
        string artist_name
        int popularity
        timestamp valid_from
        timestamp valid_to
    }
    bridge_track_artist {
        string track_id FK
        string artist_id FK
    }
    dim_date {
        date date_day PK
        date week_start
        string year_month
        bool is_weekend
    }

    fct_plays }o--|| dim_track : track_id
    fct_plays }o--|| dim_album : album_id
    fct_plays }o--|| dim_date : date_day
    fct_plays }o--o| fct_sessions : session_id
    dim_track ||--o{ bridge_track_artist : track_id
    dim_artist ||--o{ bridge_track_artist : artist_id
```

A track can have several artists, so artists join through `bridge_track_artist`. Counting plays per artist must go through the bridge carefully to avoid double counting.

The album is its own dimension, one row per Spotify album, joined straight from `fct_plays` rather than through `dim_track` ([ADR 0007](adr/0007-album-as-its-own-dimension.md)). `dim_track.album_id` is there to list an album's tracks, and a test checks that it matches `fct_plays.album_id`. A deluxe and a standard edition are separate albums.

`ms_played`, `is_stream` and `skipped` exist only in the export, so they stay null for plays that only the API saw.

`dim_artist.popularity` needs a rethink before phase 2: Spotify's development mode stopped returning it in 2026. See [data-sources.md](data-sources.md).

## Conventions

- `user_id` on every table, even with one user.
- Timestamps in UTC. `*_nz` columns hold Pacific/Auckland local time.
- Provider IDs (Spotify URI, ISRC) are columns, never table names.
