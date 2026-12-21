-- stg_tracks: one row per track.
--
-- Every play in raw.plays_api carries the whole track it played, as JSON. A track played
-- ten times is there at least ten times, and once more for every saved response each of
-- those plays was in. This model keeps one copy of each track, the one fetched last, and
-- pulls the track's own fields out of the JSON (ADR 0024).
--
-- There is no user_id: a track is the same track whoever plays it (ADR 0025).

with source as (

    select
        fetched_at,
        position,
        played_at,
        track_id,
        item,
        source_file
    from {{ source('raw', 'plays_api') }}

),

readable as (

    -- The same rows stg_plays reads. A row with no played_at or no track ID is not a play
    -- stg_plays keeps, so every track here is one a play points at.
    select
        fetched_at,
        position,
        track_id,
        item,
        source_file
    from source
    where played_at is not null
        and track_id is not null

),

newest as (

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
    from readable
    {{ keep_newest_copy(per=['track_id']) }}

)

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
    -- Where the kept copy came from: the last response the track was in.
    fetched_at,
    source_file
from newest
