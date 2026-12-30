-- fct_possible_gaps: one row per possible gap in the plays.
--
-- Spotify gives the sync the last 50 plays and no more (ADR 0006). When a response holds
-- a full page of plays and none of them was in an earlier response, there is no telling
-- how many plays came between it and the fetch before: plays may have been pushed out
-- before the sync saw them. That is a possible gap. It is "possible" because exactly 50
-- new plays, with none lost, looks the same.
--
-- The rule is the one `make load` prints its gap lines with (`possible_gaps` in
-- ingestion/api/load_api.py), written again here so the dashboard can show the gaps. A
-- pytest runs both on the same crafted syncs and fails when they differ. In words:
--
-- - the response is not the user's first: there is a fetch before it;
-- - it holds a full page of rows, readable or not;
-- - not one of those rows was in an earlier response of the same user. Two rows are the
--   same play when their played_at and track_id are the same, and two rows with no
--   played_at, or no track_id, count as the same too, as they do in the loader.
--
-- The fetch before comes from the list of responses, so an empty response counts as the
-- fetch before.
--
-- Each gap also says whether the export fills it. The export holds every play up to the
-- day it was asked for, so a gap is filled when the export's last play is at or after
-- the run that found the gap. A later export fills the rest.
--
-- There is a user_id: a gap is in one user's plays (ADR 0025).

with runs as (

    select
        user_id,
        source_file,
        fetched_at,
        fetched_at_nz
    from {{ ref('stg_sync_runs') }}

),

copies as (

    select
        user_id,
        source_file,
        fetched_at,
        played_at,
        track_id
    from {{ ref('stg_response_plays') }}

),

plays as (

    select
        user_id,
        played_at,
        source
    from {{ ref('stg_plays') }}

),

with_the_fetch_before as (

    -- lag() reads a column from the row before, in the window's order: here the user's
    -- response fetched just before this one. The first response has none, and a null.
    -- The file's name breaks a tie between two responses fetched at the same instant, as
    -- in the loader.
    select
        user_id,
        source_file,
        fetched_at,
        fetched_at_nz,
        lag(fetched_at) over the_one_before as previous_fetched_at,
        lag(fetched_at_nz) over the_one_before as previous_fetched_at_nz
    from runs
    window the_one_before as (
        partition by user_id
        order by
            fetched_at,
            source_file
    )

),

with_first_fetch as (

    -- For every copy of a play, when that play was first fetched: the earliest fetch
    -- among all its copies. A window's partition treats two nulls as the same value, so
    -- rows with no played_at, or no track_id, are grouped as the loader groups them.
    select
        user_id,
        source_file,
        fetched_at,
        min(fetched_at) over (
            partition by
                user_id,
                played_at,
                track_id
        ) as first_fetched_at
    from copies

),

per_response as (

    -- One row per response that holds a play: how many rows it holds, and how many of
    -- them an earlier response held too.
    select
        user_id,
        source_file,
        count(*) as plays,
        count(*) filter (where first_fetched_at < fetched_at) as seen_before
    from with_first_fetch
    group by
        user_id,
        source_file

),

export_end as (

    -- The export's last play, per user. A play both sources have is the export's row in
    -- stg_plays (ADR 0032), so this is the last play the export holds.
    select
        user_id,
        max(played_at) as last_played_at
    from plays
    where source = 'export'
    group by user_id

)

select
    with_the_fetch_before.user_id,
    -- The response that found the gap: the full page of new plays.
    with_the_fetch_before.source_file,
    -- The fetch before it. The plays that may be missing were played after this.
    with_the_fetch_before.previous_fetched_at,
    with_the_fetch_before.previous_fetched_at_nz,
    -- When the response that found the gap was fetched.
    with_the_fetch_before.fetched_at as found_at,
    with_the_fetch_before.fetched_at_nz as found_at_nz,
    cast(per_response.plays as integer) as plays,
    -- With no export for the user there is no last play, and the gap is open.
    coalesce(export_end.last_played_at >= with_the_fetch_before.fetched_at, false)
        as is_filled_by_export
from with_the_fetch_before
-- An inner join: an empty response has no row in per_response, and can't be a gap.
inner join per_response
    on with_the_fetch_before.user_id = per_response.user_id
    and with_the_fetch_before.source_file = per_response.source_file
left join export_end
    on with_the_fetch_before.user_id = export_end.user_id
where with_the_fetch_before.previous_fetched_at is not null
    and per_response.plays >= {{ var('sync_page_size') }}
    and per_response.seen_before = 0
