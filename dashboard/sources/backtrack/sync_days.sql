-- The sync's runs on each of the last 30 New Zealand days: mart_sync_days, one row per
-- day, up to the mart's last day, the day the warehouse was last loaded. It is not
-- dim_date's last day, which is the last sync that held a play: if the sync stopped, the
-- days since are here, each a row with a zero. A warehouse that holds fewer than 30 days
-- gives the days it holds.
--
-- Which 30 days is worked out here, by the warehouse: a page does no date arithmetic. The
-- day is made text, as in days.sql. day_label is the short form a chart's axis shows, and
-- day_long the form a sentence or a table shows.
--
-- expected_runs is the runs a whole day has under the schedule (ADR 0018), and is null for
-- a day before the schedule began: such a day shows its count and gets no verdict.
-- is_short says the day has fewer runs than expected. It is null for a day with no
-- verdict: one before the schedule, and the day of the load, which was not over yet.
-- Both come from dbt, where the number and its first day are kept (dbt_project.yml).
--
-- A source query that gives no rows breaks the build (see playlists.sql). So with no run
-- at all, when the mart is empty, the second select gives one row of nulls. Its day is
-- null, and the page counts and draws only rows with a day.
with last_day as (
    select max(date_day) as date_day
    from marts.mart_sync_days
),

recent as (
    select
        days.date_day,
        days.runs,
        days.expected_runs,
        days.is_short
    from marts.mart_sync_days as days
    cross join last_day
    where
        days.date_day > last_day.date_day - 30
        and days.date_day <= last_day.date_day
)

select
    strftime(date_day, '%Y-%m-%d') as day,
    strftime(date_day, '%-d %b') as day_label,
    strftime(date_day, '%-d %B %Y') as day_long,
    runs,
    expected_runs,
    is_short
from recent
union all
select
    null as day,
    null as day_label,
    null as day_long,
    null as runs,
    null as expected_runs,
    null as is_short
from recent
having count(*) = 0
order by day
