-- Every track must have exactly one artist at position 0, its primary artist (ADR 0009).
-- Any row returned here is a track with none, or with more than one, and fails the test.
--
-- Totals count position 0 only, so that a play is counted once however many artists its
-- track has. A track with no position-0 row would drop out of those totals, and one with
-- two would be counted twice.
--
-- A track with no artists at all has no rows in the bridge, so the check starts from
-- dim_track and looks across with a left join: a track the bridge doesn't know still
-- comes back, with a count of 0.
with primary_credits as (

    select
        track_id,
        count(*) as position_0_rows
    from {{ ref('bridge_track_artist') }}
    where artist_position = 0
    group by track_id

)

select
    tracks.track_id,
    coalesce(primary_credits.position_0_rows, 0) as position_0_rows
from {{ ref('dim_track') }} as tracks
left join primary_credits
    on tracks.track_id = primary_credits.track_id
where coalesce(primary_credits.position_0_rows, 0) <> 1
