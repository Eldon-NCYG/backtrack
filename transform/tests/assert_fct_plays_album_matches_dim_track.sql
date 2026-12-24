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
-- track (ADR 0032). There is nothing on the play to compare.
--
-- Which plays those are is read from stg_plays, where fetched_at says it: a play the API
-- has keeps the API's fetch time there, matched to a record or not, and a play only the
-- export has has none. fct_plays doesn't carry fetched_at, so the play is looked up by
-- its key. `source` alone would not do: a play both sources have is an 'export' row too,
-- and it keeps the API's album_id. If such a play ever lost its album, it must fail here.

with only_the_export_has as (

    select
        user_id,
        played_at,
        track_id
    from {{ ref('stg_plays') }}
    where source = 'export'
        and fetched_at is null

),

compared as (

    -- A left join keeps every play and fills the right-hand columns with null where
    -- nothing matched: a play is only the export's when its key was found.
    select
        plays.user_id,
        plays.played_at,
        plays.track_id,
        plays.album_id,
        tracks.album_id as dim_track_album_id,
        only_the_export_has.track_id is not null as is_only_the_exports
    from {{ ref('fct_plays') }} as plays
    inner join {{ ref('dim_track') }} as tracks
        on plays.track_id = tracks.track_id
    left join only_the_export_has
        on plays.user_id = only_the_export_has.user_id
        and plays.played_at = only_the_export_has.played_at
        and plays.track_id = only_the_export_has.track_id

)

select
    user_id,
    played_at,
    track_id,
    album_id,
    dim_track_album_id
from compared
where album_id is distinct from dim_track_album_id
    and not (is_only_the_exports and album_id is null)
