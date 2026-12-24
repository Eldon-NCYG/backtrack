-- A play's album must be the album its track is on (ADR 0007).
-- Any row returned here is a play whose album_id differs from its track's album_id in
-- dim_track, and fails the test.
--
-- The album is its own dimension, joined straight from fct_plays, and dim_track carries
-- an album_id as well, to list an album's tracks. That is the same fact in two places,
-- and this test is what keeps them the same. A real track that moved to another album
-- would fail here on purpose: it gets looked at, and the test is not loosened.
--
-- `is distinct from` is `<>` that treats null as a value: a play with no album on a track
-- with no album passes, and a null on one side only fails.
--
-- No play is left out. Until the track lookups were read into the catalogue, a play only
-- the export has carried no album_id whatever its track's album was, and this test let
-- every such play pass (ADR 0032). fct_plays now gives that play the album of its track
-- (ADR 0033), so it is held to the rule like any other: a play of a track that has an
-- album must carry it, and only a play of a track with no album may have none. That is a
-- track with no lookup answer yet, or a not-found one.

with compared as (

    select
        plays.user_id,
        plays.played_at,
        plays.track_id,
        plays.album_id,
        tracks.album_id as dim_track_album_id
    from {{ ref('fct_plays') }} as plays
    inner join {{ ref('dim_track') }} as tracks
        on plays.track_id = tracks.track_id

)

select
    user_id,
    played_at,
    track_id,
    album_id,
    dim_track_album_id
from compared
where album_id is distinct from dim_track_album_id
