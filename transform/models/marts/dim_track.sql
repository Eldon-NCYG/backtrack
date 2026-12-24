-- dim_track: one row per track.
--
-- A dimension has one row for each thing a play can be described by. This one is the
-- track: its name, its codes and its length. A play in the fact table will carry a
-- track_id and look the rest up here.
--
-- stg_tracks has already kept one copy of each track, the one fetched last, so there is
-- nothing left to work out: this model picks the columns the dashboard needs and leaves
-- behind the three that say where the row came from (source, fetched_at and
-- source_file).
--
-- A track only the export has is a row here too (ADR 0032). The export gives a track its
-- URI and its name and nothing else, so that row has no ISRC, no album and no length,
-- and the track has no rows in bridge_track_artist. It is here so that every play in the
-- fact finds its track: a dimension that lacked it would drop the play from any query
-- that joins the two.
--
-- ref() names another model, as source() names a raw table. dbt swaps it for the view's
-- full name, and builds stg_tracks before this.
--
-- There is no user_id: a track is the same track whoever plays it (ADR 0025).

with tracks as (

    select
        track_id,
        track_uri,
        isrc,
        track_name,
        album_id,
        duration_ms
    from {{ ref('stg_tracks') }}

)

select
    track_id,
    track_uri,
    isrc,
    track_name,
    -- The album the track is on. It is here to list an album's tracks: a play carries its
    -- own album_id (ADR 0007).
    album_id,
    duration_ms
from tracks
