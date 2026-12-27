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
-- - month_before is the calendar month before, for a month's comparison.
select
    strftime(date_day, '%Y-%m-%d') as day,
    strftime(date_day, '%-d %b %Y') as day_label,
    cast(date_day - date '1970-01-01' as integer) as day_number,
    strftime(week_start, '%Y-%m-%d') as week_start,
    'Week of ' || strftime(week_start, '%-d %b %Y') as week_label,
    year_month,
    strftime(date_day, '%B %Y') as month_label,
    strftime(date_trunc('month', date_day) - interval '1 month', '%Y-%m') as month_before,
    day_of_week,
    cast(cast(date_day - interval '1 year' as date) - date '1970-01-01' as integer)
        as year_before_number,
    cast(cast(date_day - interval '2 years' as date) - date '1970-01-01' as integer)
        as two_years_before_number
from marts.dim_date
