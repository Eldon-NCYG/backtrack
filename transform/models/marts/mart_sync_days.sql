-- mart_sync_days: one row per user per New Zealand calendar day.
--
-- How many times the sync ran and saved a response on each day, a day with none
-- included, beside how many runs the schedule gives a day. The dashboard's Data health
-- page draws it as a bar per day.
--
-- The days start on dim_date's first and end on the New Zealand day the warehouse was
-- last loaded. dim_date can end sooner: its last day is the day of the last sync that held
-- a readable play. If the sync stops, every day after that has no run, and those are the
-- days this table must show. So it counts its own days, and each one since the sync
-- stopped has a row with a zero.
--
-- A day is judged against the schedule only when the schedule covered all of it:
--
-- - from the first whole day under the schedule the sync runs on now (ADR 0018). Earlier
--   days have their count, no expected runs and no verdict.
-- - never the last day, the day of the load, which was still going when the warehouse was
--   loaded. The day the sync stopped is judged once the load is on a later day.
--
-- The runs a day should have, and the first day that holds for, are two vars in
-- dbt_project.yml: sync_runs_per_day and sync_runs_per_day_from. They are written
-- nowhere else. The schedule follows Auckland's clock and is quiet when the clocks
-- change, so the two days a year that are 23 and 25 hours long have the same number of
-- runs as any other.
--
-- A day with more runs than the schedule gives is not short: a run can be started by
-- hand. Only fewer is.
--
-- There is a user_id: these are one user's sync runs (ADR 0025). The days are nobody's
-- own, so every user gets every day.

with runs as (

    select
        user_id,
        date_nz,
        loaded_date_nz
    from {{ ref('fct_sync_runs') }}

),

users as (

    select distinct user_id
    from runs

),

calendar as (

    -- One row: the first and the last day of dim_date.
    select
        min(date_day) as first_day,
        max(date_day) as last_day
    from {{ ref('dim_date') }}

),

loads as (

    -- One row: the day of the newest load. Staging made each load's day.
    select max(loaded_date_nz) as last_day
    from runs

),

bounds as (

    -- One row: this table's first day and its last. A load comes after every run it reads,
    -- so the later of the two days is the load's. greatest() only matters if the machine's
    -- clock was wrong at the load: then no day of dim_date is lost.
    select
        calendar.first_day,
        greatest(calendar.last_day, loads.last_day) as last_day
    from calendar
    cross join loads

),

days as (

    -- One row per day, counted as dim_date counts its own: range() stops before its second
    -- argument, so that is the day after the last, and unnest() makes the list rows.
    select cast(unnest(range(first_day, last_day + 1, interval 1 day)) as date) as date_day
    from bounds

),

runs_per_day as (

    select
        user_id,
        date_nz,
        count(*) as runs
    from runs
    group by
        user_id,
        date_nz

),

counted as (

    -- Every user beside every day. A cross join pairs each row of one side with each row
    -- of the other. The left join then brings the day's count, and a day with no run
    -- keeps its row, with a zero.
    select
        users.user_id,
        days.date_day,
        cast(coalesce(runs_per_day.runs, 0) as integer) as runs,
        days.date_day >= cast('{{ var('sync_runs_per_day_from') }}' as date) as is_scheduled,
        days.date_day = bounds.last_day as is_last_day
    from users
    cross join days
    cross join bounds
    left join runs_per_day
        on users.user_id = runs_per_day.user_id
        and days.date_day = runs_per_day.date_nz

)

select
    user_id,
    date_day,
    runs,
    -- Null before the schedule's first whole day: nothing says what those days should have.
    case
        when is_scheduled then cast({{ var('sync_runs_per_day') }} as integer)
    end as expected_runs,
    -- True for a judged day with fewer runs than the schedule gives, false for a judged
    -- day with all of them or more, and null for a day that isn't judged.
    case
        when is_scheduled and not is_last_day
            then runs < cast({{ var('sync_runs_per_day') }} as integer)
    end as is_short
from counted
