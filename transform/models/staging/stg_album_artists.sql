-- stg_album_artists: one row per artist credit on an album.
--
-- An album carries its own list of artists, apart from its tracks' lists, and the two can
-- differ: on a compilation the album's artist is "Various Artists" and each track's
-- artist is the singer. This model turns the album's own list into rows, with the first
-- artist at artist_position 0 (ADR 0009).
--
-- The list is read from the copy of the album that stg_albums keeps: the API's newest
-- copy, or a track lookup's answer for an album no play of the API's carries (ADR 0033).
--
-- There is no user_id: a credit is the same whoever plays the album (ADR 0025).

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

    -- The same rows stg_plays and stg_albums read: those with a played_at and a track ID.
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

    -- The answers for the tracks Spotify had, as in stg_albums.
    select
        answer as track,
        source_file
    from lookup_source
    where found

),

copies as (

    -- Every copy of every album, from both, as stg_albums stacks them. Step into the
    -- track for its album, and pull out the album's ID to be the key. The cast to json[]
    -- makes the album's artists a DuckDB list of JSON values. An album with no artists
    -- key, or a null there, gives a null list.
    select
        track -> 'album' ->> 'id' as album_id,
        cast(track -> 'album' -> 'artists' as json[]) as artists,
        1 as source_rank,
        fetched_at,
        source_file,
        position
    from api_readable

    union all

    select
        track -> 'album' ->> 'id' as album_id,
        cast(track -> 'album' -> 'artists' as json[]) as artists,
        2 as source_rank,
        cast(null as timestamptz) as fetched_at,
        source_file,
        cast(null as integer) as position
    from lookup_found

),

kept as (

    -- The copy of each album that stg_albums keeps, picked by the same call of the same
    -- macro (macros/keep_newest_copy.sql) from the same rows: the API's newest copy, or
    -- the lookup's answer whose file name sorts last when the API has none. So the
    -- credits are the ones on the copy the album's row came from.
    select
        fetched_at,
        album_id,
        artists
    from copies
    where album_id is not null
    {{ keep_newest_copy(per=['album_id'], first=['source_rank']) }}

),

credits as (

    -- unnest() turns the list into rows, one per artist, and generate_subscripts() gives
    -- each one's place in the list. A null or empty list gives no rows, and nothing fails
    -- here: a test on the marts fails any album without exactly one position-0 artist.
    select
        fetched_at,
        album_id,
        unnest(artists) as artist,
        generate_subscripts(artists, 1) as place
    from kept

)

select
    album_id,
    artist ->> 'id' as artist_id,
    artist ->> 'name' as artist_name,
    -- DuckDB counts a list's items from 1, and the primary artist is position 0.
    cast(place - 1 as integer) as artist_position,
    -- When the copy these credits came from was fetched: the same as the album's row.
    -- Null for credits read from a lookup's answer, which has no fetch time.
    fetched_at
from credits
