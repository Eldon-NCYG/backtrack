-- bridge_track_artist: one row per track–artist pair.
--
-- A track can have several artists and an artist has many tracks. Neither table can hold
-- the other's ID in one column, so a third table sits between them with one row for each
-- credit. That table is a bridge (ADR 0009).
--
-- Joining plays to artists through it gives one row per credit: a play of a track with
-- two artists comes out twice. That is called fan-out. A total that should add up to the
-- number of plays counts artist_position 0 only, the primary artist.
--
-- stg_track_artists already has one row per credit, from the copy of the track that
-- stg_tracks kept. This model leaves behind the artist's name, which is in dim_artist,
-- and fetched_at.
--
-- There is no user_id: a credit is the same whoever plays the track (ADR 0025).

with credits as (

    select
        track_id,
        artist_id,
        artist_position
    from {{ ref('stg_track_artists') }}

)

select
    track_id,
    artist_id,
    artist_position
from credits
