-- Every New Zealand day the warehouse holds: dim_date, one row per day. The period filter
-- takes its days from here, and so does every chart over time.
--
-- Each day is made text here, as in freshness.sql: a DATE reaches the browser as a
-- timestamp at midnight UTC, which a browser in another time zone can show as the day
-- before. Text is compared and shown as it is, and 'YYYY-MM-DD' sorts in date order.
--
-- A page does no date arithmetic. What it needs is worked out here, once, by the warehouse:
-- - day_number counts days, so "the 7 days before" is day numbers and never a date;
-- - year_before_number and two_years_before_number are the day numbers of the same date
--   one and two years before, for "last 12 months" and the Overview's "this time last
--   year" (29 February takes the 28th);
-- - month_number counts months, so "the three months before" is month numbers, and
--   january_number is the month number of the day's year's January;
-- - month_start_number, month_end_number, year_start_number and year_end_number are the day
--   numbers of the first and the last day of the day's calendar month and year. They are the
--   calendar's own, whether or not the warehouse holds those days: that is how a page knows
--   that a month or a year is not over, and that it does not hold all of the one before.
select
    strftime(date_day, '%Y-%m-%d') as day,
    strftime(date_day, '%-d %b %Y') as day_label,
    cast(date_day - date '1970-01-01' as integer) as day_number,
    year_month,
    strftime(date_day, '%B %Y') as month_label,
    cast(12 * year(date_day) + month(date_day) as integer) as month_number,
    cast(12 * year(date_day) + 1 as integer) as january_number,
    cast(cast(date_trunc('month', date_day) as date) - date '1970-01-01' as integer)
        as month_start_number,
    cast(last_day(date_day) - date '1970-01-01' as integer) as month_end_number,
    cast(cast(date_trunc('year', date_day) as date) - date '1970-01-01' as integer)
        as year_start_number,
    cast(
        cast(date_trunc('year', date_day) + interval '1 year' as date) - date '1970-01-01'
        as integer
    ) - 1 as year_end_number,
    day_of_week,
    cast(cast(date_day - interval '1 year' as date) - date '1970-01-01' as integer)
        as year_before_number,
    cast(cast(date_day - interval '2 years' as date) - date '1970-01-01' as integer)
        as two_years_before_number
from marts.dim_date
