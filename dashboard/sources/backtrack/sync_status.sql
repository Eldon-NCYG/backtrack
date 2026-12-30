-- How the sync stood when the warehouse was last loaded: fct_sync_runs, summed up. One row.
--
-- A run is one response the sync saved, an empty one included. A run that failed saved
-- nothing, so it is not a row and is not counted anywhere.
--
-- last_run_nz and last_load_nz are New Zealand text made by dbt staging, picked here as
-- they are: the text of the latest fetch, and the text of the latest load.
--
-- is_late says the last run was more than 8 hours before the load. The sync pauses from
-- 2 am to 8 am (ADR 0018), and the longest of those nights, the one the clocks go back,
-- has 7 hours 30 minutes between two runs, so 8 hours is longer than any gap the schedule
-- leaves. Exactly 8 hours is not late. It is "as of the last load": nothing here knows
-- the time now, only when the warehouse was last filled.
--
-- The wait is one instant less the other, counted in microseconds (epoch_us), so it is the
-- same in any time zone and across a clock change. hours_before_load is that wait in whole
-- hours, rounded down, for the page to say.
--
-- With no run at all there is still one row, of nulls and a zero.
with edges as (
    select
        max(fetched_at) as last_fetched_at,
        max(loaded_at) as last_loaded_at,
        arg_max(fetched_at_nz, fetched_at) as last_run_nz,
        arg_max(loaded_at_nz, loaded_at) as last_load_nz,
        count(*) as runs
    from marts.fct_sync_runs
)

select
    last_run_nz,
    last_load_nz,
    cast(runs as integer) as runs,
    -- 8 hours in microseconds: 8 * 3600 * 1000000, written out as one number, since the
    -- three as whole numbers multiply past what an INTEGER holds.
    epoch_us(last_loaded_at) - epoch_us(last_fetched_at) > 28800000000 as is_late,
    cast(
        floor((epoch_us(last_loaded_at) - epoch_us(last_fetched_at)) / 3600000000) as integer
    ) as hours_before_load
from edges
