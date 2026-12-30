-- Every possible gap in the plays: fct_possible_gaps, one row per gap.
--
-- Spotify hands the sync the last 50 plays and no more. A run that brings back 50 plays
-- and has seen none of them before may have missed plays older than those 50: whatever
-- was played after the run before it and didn't fit. That run is a row here, with the
-- run before it. Nothing says a play was lost, only that one could have been.
--
-- The two run times are New Zealand text made by dbt staging. newest_first numbers the
-- gaps from the latest run that found one, so a page can list them in that order without
-- an instant to sort by. Two gaps found at one instant are told apart by the run's file.
--
-- is_filled_by_export is dbt's: the export's last play is at or after the run that found
-- the gap, so the export holds every play from that time, the missed ones too.
--
-- A source query that gives no rows breaks the build (see playlists.sql). So with no gap
-- the second select gives one row of nulls. Its newest_first is null, and the page counts
-- and lists only rows that have one.
select
    cast(row_number() over (
        order by
            found_at desc,
            source_file desc
    ) as integer) as newest_first,
    previous_fetched_at_nz as run_before_nz,
    found_at_nz,
    plays,
    is_filled_by_export
from marts.fct_possible_gaps
union all
select
    null as newest_first,
    null as run_before_nz,
    null as found_at_nz,
    null as plays,
    null as is_filled_by_export
from marts.fct_possible_gaps
having count(*) = 0
