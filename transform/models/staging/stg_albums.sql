-- stg_albums: one row per album.
--
-- An album has no row of its own in raw.plays_api: it is inside each track, which is
-- inside each play. So an album is there once for every copy of every play of every one
-- of its tracks. This model keeps one copy of each album, the one fetched last, and pulls
-- the album's own fields out of the JSON (ADR 0024).
--
-- A track lookup's answer carries its track's album in the same place, so the album of a
-- track only the export has is read from raw.tracks (ADR 0033). An album the API's plays
-- carry keeps the API's copy, whatever an answer says of it.
--
-- There is no user_id: an album is the same album whoever plays it (ADR 0025).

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

    -- The same rows stg_plays reads: those with a played_at and a track ID.
    select
        fetched_at,
        position,
        item -> 'track' as track,
        source_file
    from api_source
    where played_at is not null
        and track_id is not null

),

lookup_source as (

    select
        found,
        answer,
        source_file
    from {{ source('raw', 'tracks') }}

),

lookup_found as (

    -- The answers for the tracks Spotify had. One it answered "not found" for holds an
    -- error object and no album.
    select
        answer as track,
        source_file
    from lookup_source
    where found

),

copies as (

    -- Every copy of every album, from both. Step into the track for its album. The
    -- album's ID is not a column of either raw table, as the track's is, so it is pulled
    -- out here to be the key. source_rank says where the copy is from, for the pick below.
    select
        track -> 'album' as album,
        track -> 'album' ->> 'id' as album_id,
        1 as source_rank,
        fetched_at,
        source_file,
        position
    from api_readable

    union all

    -- A lookup's answer carries no fetch time, and it is a whole file, with no place in
    -- one.
    select
        track -> 'album' as album,
        track -> 'album' ->> 'id' as album_id,
        2 as source_rank,
        cast(null as timestamptz) as fetched_at,
        source_file,
        cast(null as integer) as position
    from lookup_found

),

kept as (

    -- One copy of each album, picked by the same macro as every staging model
    -- (macros/keep_newest_copy.sql). The copies are numbered per album_id, not per track:
    -- an album's newest copy is often inside a different track's play than the last one.
    --
    -- source_rank is sorted on first, so a copy from the API comes before a lookup's
    -- answer. An album only the lookups describe can be in several answers, one for each
    -- of its tracks that was looked up, and no fetch time tells them apart: the answer
    -- whose file name sorts last is kept, so the pick is the same on every build.
    --
    -- stg_album_artists picks its copy with the very same call, so an album and its
    -- artist credits come from one copy.
    --
    -- A track with no album, or an album with no ID, is not an album to keep.
    select
        fetched_at,
        album_id,
        album,
        source_file
    from copies
    where album_id is not null
    {{ keep_newest_copy(per=['album_id'], first=['source_rank']) }}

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
    -- Where the kept copy came from: the last response the album was in, or the lookup's
    -- answer it was read from, which has no fetch time.
    fetched_at,
    source_file
from kept
