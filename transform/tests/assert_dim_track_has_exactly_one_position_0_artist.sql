-- Every track the API or a track lookup has described must have exactly one artist at
-- position 0, its primary artist (ADR 0009). Any row returned here is a track with none,
-- or with more than one, and fails the test.
--
-- Totals count position 0 only, so that a play is counted once however many artists its
-- track has. A track with no position-0 row would drop out of those totals, and one with
-- two would be counted twice.
--
-- A track with no artists at all has no rows in the bridge, so the check starts from
-- dim_track and looks across with a left join: a track the bridge doesn't know still
-- comes back, with a count of 0.
--
-- One kind of track is left out: a track known only by the name the export gives it,
-- which has no artist IDs, and so no rows in the bridge at all (ADR 0032). That is a
-- track with no lookup answer yet, or one Spotify answered "not found" for (ADR 0033).
-- stg_tracks says which tracks those are: its source column is 'export' for them and for
-- no other. A track a lookup's answer describes has 'lookup' there and is held to the
-- rule, as the API's are. An 'export' track is left out only while the bridge holds
-- nothing for it: once it has any credit, it must have one at position 0 like every
-- other track.
with credits as (

    -- `filter (where ...)` makes one count look at the position-0 rows only.
    select
        track_id,
        count(*) as credit_rows,
        count(*) filter (where artist_position = 0) as position_0_rows
    from {{ ref('bridge_track_artist') }}
    group by track_id

),

named_by_the_export as (

    select track_id
    from {{ ref('stg_tracks') }}
    where source = 'export'

)

select
    tracks.track_id,
    coalesce(credits.position_0_rows, 0) as position_0_rows
from {{ ref('dim_track') }} as tracks
left join credits
    on tracks.track_id = credits.track_id
left join named_by_the_export
    on tracks.track_id = named_by_the_export.track_id
where coalesce(credits.position_0_rows, 0) <> 1
    and not (
        named_by_the_export.track_id is not null
        and coalesce(credits.credit_rows, 0) = 0
    )
