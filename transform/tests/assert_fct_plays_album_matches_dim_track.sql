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
-- One kind of play is left out: a play only the export has. The export names the album
-- and gives no ID, so that play carries no album_id, whatever dim_track knows of its
-- track (ADR 0032). There is nothing on the play to compare. Such a play is told by its
-- source, 'export', and its empty album_id: a play the API has too keeps the API's
-- album_id and is still checked.
select
    plays.user_id,
    plays.played_at,
    plays.track_id,
    plays.album_id,
    tracks.album_id as dim_track_album_id
from {{ ref('fct_plays') }} as plays
inner join {{ ref('dim_track') }} as tracks
    on plays.track_id = tracks.track_id
where plays.album_id is distinct from tracks.album_id
    and not (plays.source = 'export' and plays.album_id is null)
