-- stg_albums: one row per album.
--
-- An album has no row of its own in raw.plays_api: it is inside each track, which is
-- inside each play. So an album is there once for every copy of every play of every one
-- of its tracks. This model keeps one copy of each album, the one fetched last, and pulls
-- the album's own fields out of the JSON (ADR 0024).
--
-- There is no user_id: an album is the same album whoever plays it (ADR 0025).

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

    -- The same rows stg_plays reads: those with a played_at and a track ID.
    select
        fetched_at,
        position,
        item,
        source_file
    from source
    where played_at is not null
        and track_id is not null

),

albums as (

    -- Step into the track for its album. The album's ID is not a column of the raw
    -- table, as the track's is, so it is pulled out here to be the key.
    select
        fetched_at,
        position,
        item -> 'track' -> 'album' as album,
        item -> 'track' -> 'album' ->> 'id' as album_id,
        source_file
    from readable

),

newest as (

    -- One copy of each album, picked by the same macro as every staging model
    -- (macros/keep_newest_copy.sql). The copies are numbered per album_id, not per track:
    -- an album's newest copy is often inside a different track's play than the last one.
    -- stg_album_artists picks its copy the same way, so an album and its artist credits
    -- come from one copy.
    --
    -- A track with no album, or an album with no ID, is not an album to keep.
    select
        fetched_at,
        album_id,
        album,
        source_file
    from albums
    where album_id is not null
    {{ keep_newest_copy(per=['album_id']) }}

)

select
    album_id,
    album ->> 'name' as album_name,
    -- album, single or compilation. A test fails the build on any other value.
    album ->> 'album_type' as album_type,
    -- Kept as the text Spotify sends, because it is not always a date: it can be a whole
    -- date (2020-05-17), a month (2003-07) or a year alone (1999).
    -- release_date_precision says which: day, month or year.
    album ->> 'release_date' as release_date,
    album ->> 'release_date_precision' as release_date_precision,
    -- All three shapes start with the year, so the first four characters are the year.
    -- try_cast gives a null where cast would stop with an error, so an album with an
    -- empty release date has no year, and the view can still be read.
    try_cast(substr(album ->> 'release_date', 1, 4) as integer) as release_year,
    cast(album ->> 'total_tracks' as integer) as total_tracks,
    -- The cover. images is a list, widest first, and `-> 0` takes its first item: JSON
    -- lists count from 0. An album with no images has nothing there, which gives a null.
    album -> 'images' -> 0 ->> 'url' as album_image_url,
    -- Where the kept copy came from: the last response the album was in.
    fetched_at,
    source_file
from newest
