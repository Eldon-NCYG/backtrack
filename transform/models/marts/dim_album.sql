-- dim_album: one row per album release.
--
-- The album is a dimension of its own, not columns on the track (ADR 0007). A deluxe and
-- a standard edition have two album IDs, so they are two rows.
--
-- stg_albums has already kept one copy of each album, the one fetched last. This model
-- picks the columns the dashboard needs. It leaves behind release_date and its precision,
-- which are text that can be a year alone, and keeps release_year, the number worked out
-- from them. It also leaves behind fetched_at and source_file.
--
-- There is no user_id: an album is the same album whoever plays it (ADR 0025).

with albums as (

    select
        album_id,
        album_name,
        album_type,
        release_year,
        total_tracks,
        album_image_url
    from {{ ref('stg_albums') }}

)

select
    album_id,
    album_name,
    album_type,
    release_year,
    total_tracks,
    album_image_url
from albums
