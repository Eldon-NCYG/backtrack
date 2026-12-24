-- dim_date: one row per New Zealand calendar day.
--
-- This is a date spine: a table with a row for every day in a range, made by counting the
-- days, not by reading them off the plays. So a day with no plays still has a row, and a
-- chart of plays per day shows a zero there instead of skipping the day. Each row also
-- carries the day's week, month and weekday, so no query has to work them out again.
--
-- It starts on the New Zealand day of the first play, whichever source has it: the
-- export's first play, once the export is loaded. date_nz in stg_plays is that day
-- already, worked out with the zone named.
--
-- It ends on the New Zealand day of the last sync that was loaded, not of the last play,
-- so the quiet days after the last play are there too, each showing as zero. That zero
-- is true as long as the sync kept up: a response holds the last 50 plays, so more than
-- 50 plays between two syncs loses some (ADR 0006), and a day's count is then short.
--
-- The last sync's time is taken as the newest fetched_at in stg_plays. That leans on one
-- fact: every response holds the newest plays, so the newest play's kept copy comes from
-- the newest response, and the newest fetched_at in stg_plays is the last sync's time.
-- One narrow case is left out: a last response with no readable play (an empty one, or
-- only rows with no played_at or no track ID) is not in stg_plays, so the table ends at
-- the sync before it.
--
-- The export joined in phase 3 (ADR 0032) and the rule stayed as it was. A play only the
-- export has carries no fetch time, so it can move the first day back and never the last
-- day. A play both sources have keeps the API's fetch time in stg_plays, so the newest
-- play the API returned still carries the last sync's time, whether or not the export
-- has that play too. One limit comes with it: a warehouse with export plays and no API
-- play at all has no last day, and so no rows. It can't happen in this project, where
-- the sync was running before the export was asked for.
--
-- Nothing here reads the clock or the session's time zone, so the same plays give the
-- same table on any machine, on any day. With no plays at all there is no first day, and
-- the table has no rows.
--
-- There is no user_id: a day is the same day whoever listens (ADR 0025).

with plays as (

    select
        date_nz,
        fetched_at
    from {{ ref('stg_plays') }}

),

bounds as (

    -- One row: the first day and the last. fetched_at is an instant, and `at time zone`
    -- names the zone its day is read in. A plain cast(fetched_at as date) would use the
    -- session's time zone: a day out in CI (UTC) for a sync in the New Zealand morning.
    select
        min(date_nz) as first_day,
        cast(max(fetched_at) at time zone 'Pacific/Auckland' as date) as last_day
    from plays

),

days as (

    -- range() counts from the first day up to, and not including, its second argument, a
    -- day at a time, and gives the days back as one list. So the second argument is the
    -- day after the last. unnest() turns the list into one row per day. range() gives
    -- timestamps (midnight, with no time zone), so each is cast back to a date. When the
    -- bounds are null, because there are no plays, the list is null and there are no rows.
    select
        cast(unnest(range(first_day, last_day + 1, interval 1 day)) as date) as date_day
    from bounds

)

select
    date_day,
    -- The Monday of the day's week. date_trunc gives a timestamp, so it is cast back.
    cast(date_trunc('week', date_day) as date) as week_start,
    -- The month as text, like 2026-11: it sorts in order and reads as a label.
    strftime(date_day, '%Y-%m') as year_month,
    cast(year(date_day) as integer) as year,
    cast(month(date_day) as integer) as month,
    -- isodow() numbers the weekdays the ISO way: 1 for Monday to 7 for Sunday.
    cast(isodow(date_day) as integer) as day_of_week,
    -- The weekday's name in English: Monday to Sunday.
    dayname(date_day) as day_name,
    isodow(date_day) in (6, 7) as is_weekend
from days
