-- Every New Zealand day the warehouse holds: dim_date, one row per day. The period picker
-- takes its days from here, and so does every chart over time.
--
-- Each day is made text here, as in freshness.sql: a DATE reaches the browser as a
-- timestamp at midnight UTC, which a browser in another time zone can show as the day
-- before. Text is compared and shown as it is, and 'YYYY-MM-DD' sorts in date order.
--
-- A page does no date arithmetic. What it needs is worked out here, once, by the warehouse:
-- - day_number counts days, so "the 7 days before" is day numbers and never a date;
-- - year_before_number and two_years_before_number are the day numbers of the same date
--   one and two years before, for "last 12 months" (29 February takes the 28th);
-- - month_before_start_number and month_before_end_number are the day numbers of the first
--   and the last day of the calendar month before, and month_before_label is its name,
--   for a month's comparison. They are that month's own, whether or not the warehouse
--   holds its days: a page compares with the month before only when it holds them all.
select
    strftime(date_day, '%Y-%m-%d') as day,
    strftime(date_day, '%-d %b %Y') as day_label,
    cast(date_day - date '1970-01-01' as integer) as day_number,
    strftime(week_start, '%Y-%m-%d') as week_start,
    'Week of ' || strftime(week_start, '%-d %b %Y') as week_label,
    year_month,
    strftime(date_day, '%B %Y') as month_label,
    strftime(date_trunc('month', date_day) - interval '1 month', '%B %Y') as month_before_label,
    cast(
        cast(date_trunc('month', date_day) - interval '1 month' as date) - date '1970-01-01'
        as integer
    ) as month_before_start_number,
    cast(cast(date_trunc('month', date_day) as date) - date '1970-01-01' as integer) - 1
        as month_before_end_number,
    day_of_week,
    cast(cast(date_day - interval '1 year' as date) - date '1970-01-01' as integer)
        as year_before_number,
    cast(cast(date_day - interval '2 years' as date) - date '1970-01-01' as integer)
        as two_years_before_number
from marts.dim_date
