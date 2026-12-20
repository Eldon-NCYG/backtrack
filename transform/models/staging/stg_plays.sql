-- stg_plays: one row per music play.
--
-- A model is a select statement in a file. dbt wraps it in `create view` and names the
-- view after the file, so this one is staging.stg_plays. Nothing here is stored: the
-- query below runs each time the view is read.
--
-- raw.plays_api has one row for every play in every saved response, and a play stays in
-- each response until 50 newer plays push it out, so the same play is there many times
-- (ADR 0021). This model keeps one row per play and pulls the play's own fields out of
-- the JSON. The track's, album's and artists' details are left for their own staging
-- models (ADR 0024).

with source as (

    -- source() names a table dbt reads but doesn't build. It is declared in _sources.yml,
    -- and it is how dbt knows this model depends on the load.
    select
        user_id,
        fetched_at,
        position,
        played_at,
        track_id,
        item,
        source_file
    from {{ source('raw', 'plays_api') }}

),

readable as (

    -- The loader keeps a row even when it can't read the play's time or its track ID.
    -- Such a row can't be told apart from another play, so it stops here.
    select
        user_id,
        fetched_at,
        position,
        played_at,
        track_id,
        item,
        source_file
    from source
    where played_at is not null
        and track_id is not null

),

latest as (

    -- One copy of each play. A play is its user, its time and its track: two different
    -- tracks can carry the same played_at. row_number() numbers the copies of each play,
    -- newest fetch first, and qualify keeps number 1. qualify is to a window function
    -- what having is to group by: a filter on its result, with no subquery.
    --
    -- Two copies can share a fetched_at, so the file's name and then the place in the
    -- file break the tie. Without them the kept copy could change from run to run.
    select
        user_id,
        fetched_at,
        played_at,
        track_id,
        item,
        source_file
    from readable
    qualify row_number() over (
        partition by
            user_id,
            played_at,
            track_id
        order by
            fetched_at desc,
            source_file desc,
            position desc
    ) = 1

),

unpacked as (

    -- `->` steps into the JSON and gives JSON back. `->>` takes the last step and gives
    -- text. A play with no context has a null there, and both context columns are null.
    select
        user_id,
        played_at,
        track_id,
        item -> 'track' -> 'album' ->> 'id' as album_id,
        item -> 'context' ->> 'type' as context_type,
        item -> 'context' ->> 'uri' as context_uri,
        fetched_at,
        source_file
    from latest

)

select
    user_id,
    -- A timestamptz is an instant, unchanged from raw. There is no local-time column.
    played_at,
    -- The play's calendar day in New Zealand. `at time zone` names the zone, so the
    -- answer is the same wherever this runs. A plain cast(played_at as date) would use
    -- the session's time zone: right on a laptop in Auckland, a day out in CI (UTC) for
    -- any play in the New Zealand morning.
    cast(played_at at time zone 'Pacific/Auckland' as date) as date_nz,
    track_id,
    album_id,
    context_type,
    context_uri,
    -- A playlist's URI ends in its ID: spotify:playlist:<id>, or the older
    -- spotify:user:<name>:playlist:<id>. Part -1 is the last one. Null for any other
    -- context, and for none (ADR 0010).
    case
        when context_type = 'playlist' then nullif(split_part(context_uri, ':', -1), '')
    end as playlist_id,
    -- Which source the play came from. Phase 3 adds the export.
    'api' as source,
    -- Where the kept copy came from: the response fetched last.
    fetched_at,
    source_file
from unpacked
