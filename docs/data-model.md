# Data model

What each table holds, how the tables join, and the rules behind them. Every column is described in the dbt `.yml` files, next to the models: [raw](../transform/models/staging/_sources.yml), [staging](../transform/models/staging/_staging.yml), [intermediate](../transform/models/intermediate/_intermediate.yml) and [marts](../transform/models/marts/_marts.yml).

## Layers

| Schema | Written by | Purpose |
|---|---|---|
| `raw` | Python loaders | Source data as delivered. Never edited by dbt. |
| `staging` | dbt | One model per source concept. Rename, cast, filter. No joins. |
| `intermediate` | dbt | Logic that more than one mart needs, written once: the session rule. |
| `marts` | dbt | Facts and dimensions the dashboard reads. |

## Star schema

Facts are things that happened: plays and sessions. Dimensions describe them: tracks, albums, artists, playlists and days.

```mermaid
erDiagram
    fct_plays {
        int user_id
        timestamptz played_at
        string track_id FK
        string album_id FK
        date date_nz FK
        int hour_nz
        string session_id FK
        int ms_played
        bool is_stream
        bool skipped
        bool is_counted
        string source
        string context_type
        string context_uri
        string playlist_id FK
    }
    fct_sessions {
        string session_id PK
        int user_id
        timestamptz started_at
        timestamptz ended_at
        date date_nz FK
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
        int year
        int month
        int day_of_week
        string day_name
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
        string last_fetched_at_nz
    }

    fct_plays }o--o| dim_playlist : playlist_id
    fct_plays }o--|| dim_track : track_id
    fct_plays }o--o| dim_album : album_id
    fct_plays }o--|| dim_date : date_nz
    fct_plays }|--|| fct_sessions : session_id
    fct_sessions }o--|| dim_date : date_nz
    dim_track ||--o{ bridge_track_artist : track_id
    dim_artist ||--o{ bridge_track_artist : artist_id
    dim_album ||--o{ bridge_album_artist : album_id
    dim_artist ||--o{ bridge_album_artist : artist_id
```

## Tables

**Plays and sessions**

| Table | One row is |
|---|---|
| `fct_plays` | One play |
| `fct_sessions` | One listening session |
| `mart_monthly_top` | One track per user per NZ month, ranked |
| `mart_track_first_play` | One track per user, with the user's first counted play of it |

**What was played**

| Table | One row is |
|---|---|
| `dim_track` | One track |
| `dim_album` | One album release |
| `dim_artist` | One artist |
| `bridge_track_artist` | One track–artist pair |
| `bridge_album_artist` | One album–artist pair |
| `dim_playlist` | One playlist played from |
| `dim_date` | One NZ calendar day |

**Is the data complete?** The Data health page reads these ([ADR 0037](adr/0037-data-health-from-dbt-models-and-dbts-results-file.md)).

| Table | One row is |
|---|---|
| `fct_sync_runs` | One run of the sync |
| `fct_possible_gaps` | One possible gap in the plays |
| `mart_sync_days` | One NZ calendar day per user, with the sync's runs that day |
| `mart_playlist_answers` | One user, with whether the playlist answers have kept up with the plays |

**Behind the marts**

| Table | One row is |
|---|---|
| `raw.plays_api` | One play per saved response, repeats included |
| `raw.responses_api` | One plays response the sync saved, an empty one included |
| `raw.playlists_api` | One playlist answer saved by the sync |
| `raw.plays_export` | One record in the newest delivery of the export: a track, a podcast episode or an audiobook chapter |
| `raw.tracks` | One lookup answer per track that only the export has |
| `stg_plays` | One music play |
| `stg_tracks` | One track |
| `stg_albums` | One album |
| `stg_track_artists` | One artist credit on a track |
| `stg_album_artists` | One artist credit on an album |
| `stg_playlists` | One playlist per user, from its latest answer |
| `stg_sync_runs` | One run of the sync: one saved response |
| `stg_response_plays` | One play in one response, every copy |
| `int_sessions` | One play, with the session it is in |

## Rules

**Plays**

- A play is one `user_id`, `played_at` and `track_id`. `played_at` is when the play ended.
- The API and the export are merged in `stg_plays`. The same track within 1 second is the same play. The export gives its time and how long it ran, and the API gives its album and playlist ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)).
- A play is counted (`is_counted`) when it ran 30 seconds or more and wasn't skipped. The API only lists plays like that, so its plays all count. Every count of plays on the dashboard uses this column ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)).
- `ms_played`, `skipped` and `is_stream` are null for a play the export doesn't have, because the API never says.
- `raw` keeps every repeat of a play, and `stg_plays` removes them ([ADR 0021](adr/0021-staging-removes-the-repeats.md)). Podcasts and audiobooks are left out there too.

**Sessions**

- A new session starts after more than 30 minutes without a play. Exactly 30 minutes is the same session ([ADR 0026](adr/0026-a-new-session-after-30-minutes.md)).
- A session belongs to the day it began on, even when it runs past midnight.

**Tracks, albums and artists**

- Details come from the API first, then from a track lookup. A track with neither has only the name the export gives it, and no album or artists ([ADR 0033](adr/0033-the-catalogue-reads-the-track-lookups.md)).
- Artists join through the bridges, because a track or an album can have several. `artist_position` 0 is the main artist. Count position 0 only when the totals must add up ([ADR 0009](adr/0009-artists-only-through-bridges.md)).
- A play joins straight to its album, not through its track. A deluxe and a standard edition are two albums ([ADR 0007](adr/0007-album-as-its-own-dimension.md)).

**Playlists and days**

- `playlist_id` is null when a play wasn't started from a playlist, and for a play only the export has. A playlist Spotify made has a row and no name ([ADR 0010](adr/0010-playlist-as-its-own-dimension.md)).
- `dim_date` has every day from the first play to the last sync that held a play, so a day with no plays shows as zero.
- A song's first play is its first counted play ([ADR 0035](adr/0035-a-songs-first-play-is-its-first-counted-play.md)).

## Conventions

- `user_id` on the tables about my listening, even with one user: `stg_plays`, `stg_playlists`, `int_sessions`, `fct_plays`, `fct_sessions`, `mart_monthly_top` and `mart_track_first_play`, and on the tables about my sync: `stg_sync_runs`, `stg_response_plays`, `fct_sync_runs`, `fct_possible_gaps`, `mart_sync_days` and `mart_playlist_answers`. The catalogue (the track, album and artist models and both bridges), `dim_date` and `dim_playlist` have none ([ADR 0025](adr/0025-listening-tables-carry-user-id.md)).
- Timestamps are in UTC, with no local-time timestamp columns. `date_nz` and `hour_nz` are the New Zealand day and hour, worked out once, in staging. Other time zones wait until there's more than one user.
- Provider IDs (Spotify URI, ISRC) are columns, never table names.
- dbt tests every key and every join in the diagram, because DuckDB isn't asked to enforce them.

## Known limits

- One track longer than 30 minutes splits a session in two.
- When one API play has two export records of its track within a second of it, the playlist can land on the wrong one. The count is still right ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)).
- More than 50 plays between two syncs loses some, until an export fills the gap ([ADR 0006](adr/0006-sync-keeps-no-cursor.md)).
