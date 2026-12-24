-- stg_tracks: one row per track.
--
-- Every play in raw.plays_api carries the whole track it played, as JSON. A track played
-- ten times is there at least ten times, and once more for every saved response each of
-- those plays was in. This model keeps one copy of each track, the one fetched last, and
-- pulls the track's own fields out of the JSON (ADR 0024).
--
-- The export's records name a track too, by its URI and its name and nothing else. A
-- track only the export has gets a row here from that name, with no ISRC, no length and
-- no album (ADR 0032). Without it, a play in stg_plays would point at a track no table
-- holds. A track both sources have keeps what the API says of it.
--
-- As in stg_plays, the two sources are stacked with `union all` and a window function
-- keeps one row of each track, so there is no join.
--
-- There is no user_id: a track is the same track whoever plays it (ADR 0025).

with api_source as (

    select
        fetched_at,
        position,
        played_at,
        track_id,
        item,
        source_file
    from {{ source('raw', 'plays_api') }}

),

api_readable as (

    -- The same rows stg_plays reads. A row with no played_at or no track ID is not a play
    -- stg_plays keeps, so every track here is one a play points at.
    select
        fetched_at,
        position,
        track_id,
        item,
        source_file
    from api_source
    where played_at is not null
        and track_id is not null

),

api_newest as (

    -- One copy of each track. keep_newest_copy is a macro, in
    -- macros/keep_newest_copy.sql: dbt swaps the call below for the SQL it returns, which
    -- numbers the copies of each track_id, newest fetch first, and keeps number 1.
    -- stg_plays picks its copy of a play with the same macro, and stg_track_artists its
    -- copy of a track, so a track and its artist credits come from one copy.
    select
        fetched_at,
        track_id,
        item -> 'track' as track,
        source_file
    from api_readable
    {{ keep_newest_copy(per=['track_id']) }}

),

api_tracks as (

    select
        track_id,
        track ->> 'uri' as track_uri,
        track ->> 'name' as track_name,
        -- The recording's international code. It sits one level down, in external_ids.
        track -> 'external_ids' ->> 'isrc' as isrc,
        -- `->>` gives text, so a number is cast back to one.
        cast(track ->> 'duration_ms' as integer) as duration_ms,
        -- The album the kept copy says the track is on. The album's own details are in
        -- stg_albums.
        track -> 'album' ->> 'id' as album_id,
        'api' as source,
        fetched_at,
        source_file
    from api_newest

),

export_source as (

    select
        position,
        ts,
        track_uri,
        record,
        source_file
    from {{ source('raw', 'plays_export') }}

),

export_music as (

    -- The track ID is read out of the URI the way stg_plays reads it, so the two models
    -- give one track the same ID.
    select
        nullif(regexp_extract(track_uri, '^spotify:track:(.+)$', 1), '') as track_id,
        track_uri,
        record ->> 'master_metadata_track_name' as track_name,
        ts,
        source_file,
        position
    from export_source
    -- A podcast episode or an audiobook chapter has no track URI.
    where track_uri is not null

),

export_tracks as (

    -- One record for each track the export plays: the newest one, so a track that was
    -- renamed shows its latest name. Two records can share a `ts`, so the file's name and
    -- then the place in the file break the tie.
    --
    -- The same records stg_plays reads: one with no readable time or track ID is not a
    -- play stg_plays keeps.
    select
        track_id,
        track_uri,
        track_name,
        source_file
    from export_music
    where ts is not null
        and track_id is not null
    qualify row_number() over (
        partition by track_id
        order by
            ts desc,
            source_file desc,
            position desc
    ) = 1

),

both_sources as (

    -- The two lists stacked into one. A track both sources have is in it twice.
    select
        track_id,
        track_uri,
        track_name,
        isrc,
        duration_ms,
        album_id,
        source,
        fetched_at,
        source_file
    from api_tracks

    union all

    -- The export has no ISRC, no length and no album ID for a track, and no sync fetched
    -- it.
    select
        track_id,
        track_uri,
        track_name,
        cast(null as varchar) as isrc,
        cast(null as integer) as duration_ms,
        cast(null as varchar) as album_id,
        'export' as source,
        cast(null as timestamptz) as fetched_at,
        source_file
    from export_tracks

)

select
    track_id,
    track_uri,
    track_name,
    isrc,
    duration_ms,
    album_id,
    -- Where the row came from: 'api' for a track the API has returned, 'export' for a
    -- track known only by the name the export gives it.
    source,
    -- Where the kept copy came from: the last response the track was in, or, for a track
    -- only the export has, the file of its newest record, with no fetch time.
    fetched_at,
    source_file
from both_sources
-- One row per track. The API's row is numbered first, so it is the one kept when both
-- sources have the track.
qualify row_number() over (
    partition by track_id
    order by case when source = 'api' then 1 else 2 end
) = 1
