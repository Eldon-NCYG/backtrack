-- The calendar the Habits page draws a year on: every day from a year before the first day
-- of dim_date to its last day, one row per day.
--
-- The page's year ends on the last day of the period picked, so it can start before the
-- warehouse does: up to a year before its first day. dim_date has no row for those days,
-- and a page works no day out for itself, so they are counted out here, by the warehouse.
-- held says whether dim_date has the day. A day it does not have is a day before the first
-- play, and the page leaves it blank.
--
-- range() counts from its first argument up to, and not including, its second, a day at a
-- time, and unnest() makes one row of each. Taking a year from 29 February gives the 28th.
--
-- Each day is text, as in days.sql, and so is its week's label. day_number is the same
-- count of days as in days.sql, so a page can match the two. week_start_number is the
-- day_number of the Monday the day's week starts on, which puts the weeks in order.
-- day_of_week is 1 for Monday to 7 for Sunday.
with bounds as (
    select
        min(date_day) as first_day,
        max(date_day) as last_day
    from marts.dim_date
),

spine as (
    select
        first_day,
        cast(
            unnest(range(first_day - interval '1 year', last_day + 1, interval '1 day')) as date
        ) as date_day
    from bounds
)

select
    strftime(date_day, '%Y-%m-%d') as day,
    strftime(date_day, '%-d %b %Y') as day_label,
    cast(date_day - date '1970-01-01' as integer) as day_number,
    cast(isodow(date_day) as integer) as day_of_week,
    strftime(date_day, '%a') as weekday,
    cast(cast(date_trunc('week', date_day) as date) - date '1970-01-01' as integer)
        as week_start_number,
    'Week of ' || strftime(date_trunc('week', date_day), '%-d %b %Y') as week_label,
    date_day >= first_day as held
from spine
