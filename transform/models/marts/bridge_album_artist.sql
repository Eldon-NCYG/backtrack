-- bridge_album_artist: one row per album–artist pair.
--
-- The same shape as bridge_track_artist, for the album's own list of artists. The two
-- lists can differ: on a compilation the album's artist is "Various Artists" and each
-- track's artist is the singer. So "top albums by artist" joins through this bridge and
-- "top tracks by artist" through the other (ADR 0009).
--
-- stg_album_artists already has one row per credit, from the copy of the album that
-- stg_albums kept. This model leaves behind the artist's name, which is in dim_artist,
-- and fetched_at.
--
-- There is no user_id: a credit is the same whoever plays the album (ADR 0025).

with credits as (

    select
        album_id,
        artist_id,
        artist_position
    from {{ ref('stg_album_artists') }}

)

select
    album_id,
    artist_id,
    artist_position
from credits
