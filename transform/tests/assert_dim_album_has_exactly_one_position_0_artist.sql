-- Every album must have exactly one artist at position 0, its primary artist (ADR 0009).
-- Any row returned here is an album with none, or with more than one, and fails the test.
--
-- The same check as assert_dim_track_has_exactly_one_position_0_artist, on the album's
-- own list of artists: it starts from dim_album, so an album with no rows in the bridge
-- still comes back, with a count of 0.
with primary_credits as (

    select
        album_id,
        count(*) as position_0_rows
    from {{ ref('bridge_album_artist') }}
    where artist_position = 0
    group by album_id

)

select
    albums.album_id,
    coalesce(primary_credits.position_0_rows, 0) as position_0_rows
from {{ ref('dim_album') }} as albums
left join primary_credits
    on albums.album_id = primary_credits.album_id
where coalesce(primary_credits.position_0_rows, 0) <> 1
