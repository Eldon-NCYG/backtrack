-- stg_track_artists: one row per artist credit on a track.
--
-- A track carries a list of its artists, in the order Spotify credits them. This model
-- turns the list into rows: a track with two artists has two rows. The first artist is
-- the primary one, at artist_position 0 (ADR 0009).
--
-- The list is read from the copy of the track that stg_tracks keeps: the API's newest
-- copy, or the track lookup's answer for a track the API never returned (ADR 0033). A
-- track known only by the name the export gives it has no list, and so no rows here.
--
-- An artist has no staging model of its own: here it is only an ID and a name on a
-- credit. There is no user_id: a credit is the same whoever plays the track (ADR 0025).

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

    -- The same rows stg_plays and stg_tracks read: those with a played_at and a track ID.
    select
        fetched_at,
        position,
        track_id,
        item -> 'track' as track,
        source_file
    from api_source
    where played_at is not null
        and track_id is not null

),

lookup_source as (

    select
        track_id,
        found,
        answer,
        source_file
    from {{ source('raw', 'tracks') }}

),

lookup_found as (

    -- The answers for the tracks Spotify had, each under the ID that was asked for, as
    -- in stg_tracks. The `id` inside the answer is never read.
    select
        track_id,
        answer as track,
        source_file
    from lookup_source
    where found

),

copies as (

    -- Every copy of every track, from both, as stg_tracks stacks them.
    --
    -- `track -> 'artists'` is one JSON value that holds a list. The cast to json[] makes
    -- it a DuckDB list of JSON values, which is what unnest() below takes. A track with
    -- no artists key, or a null there, gives a null list.
    select
        track_id,
        cast(track -> 'artists' as json[]) as artists,
        1 as source_rank,
        fetched_at,
        source_file,
        position
    from api_readable

    union all

    select
        track_id,
        cast(track -> 'artists' as json[]) as artists,
        2 as source_rank,
        cast(null as timestamptz) as fetched_at,
        source_file,
        cast(null as integer) as position
    from lookup_found

),

kept as (

    -- The copy of each track that stg_tracks keeps, picked by the same call of the same
    -- macro (macros/keep_newest_copy.sql) from the same rows: the API's newest copy, or
    -- the lookup's answer when the API has none. So the credits are the ones on the copy
    -- the track's row came from: if the newest copy lists other artists, the old credits
    -- are gone.
    select
        fetched_at,
        track_id,
        artists
    from copies
    {{ keep_newest_copy(per=['track_id'], first=['source_rank']) }}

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
    from kept

)

select
    track_id,
    artist ->> 'id' as artist_id,
    artist ->> 'name' as artist_name,
    -- DuckDB counts a list's items from 1, and the primary artist is position 0, so take
    -- one off. The result is a bigint, cast down to match the marts.
    cast(place - 1 as integer) as artist_position,
    -- When the copy these credits came from was fetched: the same as the track's row.
    -- Null for credits read from a lookup's answer, which has no fetch time.
    fetched_at
from credits
