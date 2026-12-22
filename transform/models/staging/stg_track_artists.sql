-- stg_track_artists: one row per artist credit on a track.
--
-- A track carries a list of its artists, in the order Spotify credits them. This model
-- turns the list into rows: a track with two artists has two rows. The first artist is
-- the primary one, at artist_position 0 (ADR 0009).
--
-- An artist has no staging model of its own: here it is only an ID and a name on a
-- credit. There is no user_id: a credit is the same whoever plays the track (ADR 0025).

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

    -- The same rows stg_plays and stg_tracks read: those with a played_at and a track ID.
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

    -- The copy of each track that stg_tracks keeps, picked by the same macro
    -- (macros/keep_newest_copy.sql) from the same rows. So the credits are the ones on
    -- the copy the track's row came from: if the newest copy lists other artists, the
    -- old credits are gone.
    --
    -- `item -> 'track' -> 'artists'` is one JSON value that holds a list. The cast to
    -- json[] makes it a DuckDB list of JSON values, which is what unnest() below takes.
    -- A track with no artists key, or a null there, gives a null list.
    select
        fetched_at,
        track_id,
        cast(item -> 'track' -> 'artists' as json[]) as artists
    from readable
    {{ keep_newest_copy(per=['track_id']) }}

),

credits as (

    -- unnest() turns a list into rows, one per item, and repeats the row's other columns
    -- beside each. generate_subscripts() beside it gives each item's place in the list.
    -- A null or empty list gives no rows at all, so a track with no artists has no
    -- credits, and nothing fails here. The build still stops for such a track, further
    -- on: a test on the marts fails any track without exactly one position-0 artist.
    select
        fetched_at,
        track_id,
        unnest(artists) as artist,
        generate_subscripts(artists, 1) as place
    from newest

)

select
    track_id,
    artist ->> 'id' as artist_id,
    artist ->> 'name' as artist_name,
    -- DuckDB counts a list's items from 1, and the primary artist is position 0, so take
    -- one off. The result is a bigint, cast down to match the marts.
    cast(place - 1 as integer) as artist_position,
    -- When the copy these credits came from was fetched: the same as the track's row.
    fetched_at
from credits
