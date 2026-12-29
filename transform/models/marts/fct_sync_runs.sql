-- fct_sync_runs: one row per saved response of the sync.
--
-- A fact table has a row for each thing that happened. Here the thing is a run of the
-- sync that saved a response, with plays in it or not. The dashboard's Data health page
-- reads it to say when the sync last ran and whether that is late.
--
-- It has the rows and the columns of stg_sync_runs, stored as a table. A staging model
-- is a view, and the dashboard reads only the marts, so the runs are kept here for it.
-- Nothing is worked out: the two New Zealand days and the two texts were made in staging.
--
-- A run that failed saved no response and has no row. Counting the rows of a day gives
-- the runs that worked, which mart_sync_days does.
--
-- There is a user_id: these are one user's sync runs (ADR 0025).

with runs as (

    select
        user_id,
        source_file,
        fetched_at,
        date_nz,
        fetched_at_nz,
        plays,
        loaded_at,
        loaded_at_nz,
        loaded_date_nz
    from {{ ref('stg_sync_runs') }}

)

select
    user_id,
    source_file,
    fetched_at,
    date_nz,
    fetched_at_nz,
    plays,
    loaded_at,
    loaded_at_nz,
    loaded_date_nz
from runs
