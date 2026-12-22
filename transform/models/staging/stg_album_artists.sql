-- stg_album_artists: one row per artist credit on an album.
--
-- An album carries its own list of artists, apart from its tracks' lists, and the two can
-- differ: on a compilation the album's artist is "Various Artists" and each track's
-- artist is the singer. This model turns the album's own list into rows, with the first
-- artist at artist_position 0 (ADR 0009).
--
-- There is no user_id: a credit is the same whoever plays the album (ADR 0025).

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

    -- The same rows stg_plays and stg_albums read: those with a played_at and a track ID.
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

    -- Step into the track for its album, and pull out the album's ID to be the key, as
    -- stg_albums does. The cast to json[] makes the album's artists a DuckDB list of
    -- JSON values. An album with no artists key, or a null there, gives a null list.
    select
        fetched_at,
        position,
        item -> 'track' -> 'album' ->> 'id' as album_id,
        cast(item -> 'track' -> 'album' -> 'artists' as json[]) as artists,
        source_file
    from readable

),

newest as (

    -- The copy of each album that stg_albums keeps, picked by the same macro
    -- (macros/keep_newest_copy.sql) from the same rows. So the credits are the ones on
    -- the copy the album's row came from.
    select
        fetched_at,
        album_id,
        artists
    from albums
    where album_id is not null
    {{ keep_newest_copy(per=['album_id']) }}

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
    from newest

)

select
    album_id,
    artist ->> 'id' as artist_id,
    artist ->> 'name' as artist_name,
    -- DuckDB counts a list's items from 1, and the primary artist is position 0.
    cast(place - 1 as integer) as artist_position,
    -- When the copy these credits came from was fetched: the same as the album's row.
    fetched_at
from credits
