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
| `raw.playlists_api` | One row per playlist answer saved by the sync | Week 3 |
| `stg_plays` | One music play | Week 4 |
| `stg_playlists` | One playlist, from its latest answer | Week 4 |
| `int_sessions` | One play, with a session number (new session after a 30 min gap) | Week 5 |
| `fct_plays` | One play | Week 5 |
| `dim_playlist` | One playlist played from | Week 5 |
| `fct_sessions` | One listening session | Week 5 |
| `dim_date` | One NZ calendar day | Week 5 |
| `mart_monthly_top` | One track per NZ month, ranked | Week 5 |

Phase 1 plays come from the API only, so `stg_plays` has a single source. The API doesn't return `ms_played` or `skipped`, so those columns, the stream flag and `fct_sessions.skips` wait for phase 2.

The sync also saves the details of each playlist a play was started from, as raw files ([ADR 0008](adr/0008-sync-fetches-playlist-details.md)). `dim_playlist` is built from them ([ADR 0010](adr/0010-playlist-as-its-own-dimension.md)).

Phase 2 adds `raw.plays_export` (one row per play in the export). `stg_plays` then unions the two sources, the export wins where they overlap, and podcasts are filtered out.

## Target star schema (end of phase 2)

```mermaid
erDiagram
    fct_plays {
        int user_id
        timestamptz played_at
        string track_id FK
        string album_id FK
        date date_nz FK
        int session_id FK
        int ms_played
        bool is_stream
        bool skipped
        string source
        string context_type
        string context_uri
        string playlist_id FK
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
        int artist_position
    }
    bridge_album_artist {
        string album_id FK
        string artist_id FK
        int artist_position
    }
    dim_date {
        date date_day PK
        date week_start
        string year_month
        bool is_weekend
    }
    dim_playlist {
        string playlist_id PK
        string playlist_name
        string description
        string owner_name
        bool is_public
        bool is_collaborative
        string image_url
        timestamptz last_fetched_at
    }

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

Tracks and albums can each have several artists, so artists join through a bridge, one row per credit ([ADR 0009](adr/0009-artists-only-through-bridges.md)). The album's artists come from its own list, not its tracks': on a compilation the album artist is "Various Artists" and the track artist is the singer. The primary artist is `artist_position = 0`, and there's no `primary_artist_id` column. Counting plays through a bridge gives one row per credit, so totals that should add up count position 0 only.

The album is its own dimension, one row per Spotify album, joined straight from `fct_plays` rather than through `dim_track` ([ADR 0007](adr/0007-album-as-its-own-dimension.md)). `dim_track.album_id` is there to list an album's tracks, and a test checks that it matches `fct_plays.album_id`. A deluxe and a standard edition are separate albums.

The playlist is its own dimension too, one row per playlist played from ([ADR 0010](adr/0010-playlist-as-its-own-dimension.md)). `fct_plays.playlist_id` is null when a play wasn't started from a playlist, and `context_type` says where it was started instead. The rows come from the plays, not the details files, so a playlist made by Spotify, which can't be read, still has a row, with no name. The latest answer overwrites the details (type 1), and the raw zone keeps every answer in case the history is ever needed.

`ms_played`, `is_stream` and `skipped` exist only in the export, so they stay null for plays that only the API saw.

`dim_artist.popularity` needs a rethink before phase 2: Spotify's development mode stopped returning it in 2026. See [data-sources.md](data-sources.md).

## Conventions

- `user_id` on every table, even with one user.
- Timestamps in UTC, with no local-time timestamp columns. `date_nz`, the Pacific/Auckland day, is worked out once in staging and joins to `dim_date`. Other time zones wait until there's more than one user.
- Provider IDs (Spotify URI, ISRC) are columns, never table names.
