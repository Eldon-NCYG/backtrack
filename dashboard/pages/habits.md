---
title: Habits
---

<script>
	import { stampAt } from '$lib/period.js';
</script>

```sql build_warning
with counted as (
    select
        count(*) as results,
        count(*) filter (where outcome = 'failed') as failed
    from backtrack.build_results
)

select
    failed,
    printf('%,d', cast(failed as integer)) || ' of its '
        || printf('%,d', cast(results as integer)) || ' models and tests failed.'
        as what_failed
from counted
```

```sql months
select
    year_month,
    min(day) as first_day,
    max(day) as last_day
from backtrack.days
group by year_month
order by year_month desc
```

```sql asked
-- Which period the address asks for: the one place this page reads its address, and the one
-- piece of JavaScript in its queries.
--
-- The stamp is the address's period in one of the exact forms components/period.js takes,
-- such as 'period=2025-06', written out again and never copied. It is empty when the address
-- has none or anything else, and until the page has read its address, as while the site is
-- built. Every query that reads the period holds this text, so components/Settled.svelte can
-- tell the rows of this address from the rows of the last one.
select '${_mounted ? stampAt($page) : ''}' as stamp
```

```sql period
with edges as (
    select
        min(day_number) as first_number,
        max(day_number) as last_number,
        max(year_month) as last_month,
        arg_max(year_before_number, day_number) as year_before_number,
        arg_max(two_years_before_number, day_number) as two_years_before_number
    from backtrack.days
),

-- The period asked for. A stamp in none of the forms has no kind here, whatever the page let
-- through, and its text is only ever compared. A year, a month and a range of months are two
-- texts to compare each day with, like the two ends of a custom range. A range is two
-- different months of one year, the earlier one first. An end of a custom range is a year, a
-- month, a day or nothing. A day its month does not have, such as '2026-02-31', is well
-- formed and is compared as text like any day. The digits are written out, so the patterns
-- have no curly bracket for the page's own markup to read. It is materialized, which is worked
-- out once: the patterns are the dear part, and every query of the page holds this one.
asked_for as materialized (
    select
        case
            when stamp in ('period=7d', 'period=30d', 'period=12m', 'period=all')
                then substr(stamp, 8)
            when regexp_full_match(stamp, 'period=[0-9][0-9][0-9][0-9]') then 'year'
            when
                regexp_full_match(stamp, 'period=[0-9][0-9][0-9][0-9]-(0[1-9]|1[0-2])')
                then 'months'
            when
                regexp_full_match(
                    stamp,
                    'period=[0-9][0-9][0-9][0-9]-(0[1-9]|1[0-2])'
                    || '_[0-9][0-9][0-9][0-9]-(0[1-9]|1[0-2])'
                )
                and substr(stamp, 8, 4) = substr(stamp, 16, 4)
                and substr(stamp, 8, 7) < substr(stamp, 16, 7)
                then 'months'
            when
                regexp_full_match(
                    stamp,
                    'period=custom'
                    || '&from=([0-9][0-9][0-9][0-9]'
                    || '(-(0[1-9]|1[0-2])(-(0[1-9]|[12][0-9]|3[01]))?)?)?'
                    || '&to=([0-9][0-9][0-9][0-9]'
                    || '(-(0[1-9]|1[0-2])(-(0[1-9]|[12][0-9]|3[01]))?)?)?'
                )
                then 'custom'
        end as kind,
        case
            when stamp like 'period=custom&%'
                then split_part(split_part(stamp, '&from=', 2), '&to=', 1)
            else substr(stamp, 8, 7)
        end as from_text,
        case
            when stamp like 'period=custom&%' then split_part(stamp, '&to=', 2)
            else split_part(substr(stamp, 8), '_', -1)
        end as to_text
    from ${asked}
),

-- The days between two texts. A month or a year in place of a day is all of it ('~' sorts
-- after every digit), and an empty text is the first or the last day.
asked_days as (
    select count(*) as days
    from backtrack.days as days
    cross join asked_for
    where
        asked_for.kind in ('7d', '30d', '12m', 'all')
        or (
            asked_for.kind in ('year', 'months', 'custom')
            and days.day >= asked_for.from_text
            and (asked_for.to_text = '' or days.day <= asked_for.to_text || '~')
        )
),

-- With no kind, or no day of it held, the period is the month of the last day held.
choice as (
    select
        case when asked_days.days > 0 then asked_for.kind else 'months' end as kind,
        case when asked_days.days > 0 then asked_for.from_text else edges.last_month end
            as from_text,
        case when asked_days.days > 0 then asked_for.to_text else edges.last_month end
            as to_text
    from asked_for
    cross join asked_days
    cross join edges
),

-- What the two texts pick: the first and last day held, and for a year or months the whole of
-- them, from the calendar and not from the days held. The months of a range that are not held
-- are cut from it.
picked as (
    select
        min(days.day_number) as start_number,
        max(days.day_number) as end_number,
        case
            when choice.kind = 'year' then min(days.year_start_number)
            else min(days.month_start_number)
        end as whole_start_number,
        case
            when choice.kind = 'year' then max(days.year_end_number)
            else max(days.month_end_number)
        end as whole_end_number,
        case
            when choice.kind = 'year' then min(days.january_number)
            else min(days.month_number)
        end as first_month_number,
        case
            when choice.kind = 'year' then 12
            else max(days.month_number) - min(days.month_number) + 1
        end as months
    from backtrack.days as days
    cross join choice
    where
        days.day >= choice.from_text
        and (choice.to_text = '' or days.day <= choice.to_text || '~')
    group by choice.kind
),

-- The first day of as many months just before. It is null when the warehouse holds no day of
-- the first of them, and nothing is compared then.
months_before as (
    select min(days.month_start_number) as start_number
    from backtrack.days as days
    inner join picked
        on days.month_number = picked.first_month_number - picked.months
),

-- A year, a month or a range that runs past the last day held is not over. It is compared
-- with as many days from the start of the one before, and never past that one's end.
numbers as (
    select
        choice.kind,
        picked.months,
        choice.kind in ('year', 'months') and picked.whole_end_number > edges.last_number
            as is_unfinished,
        case choice.kind
            when '7d' then edges.last_number - 6
            when '30d' then edges.last_number - 29
            when '12m' then edges.year_before_number + 1
            when 'all' then edges.first_number
            else picked.start_number
        end as start_number,
        case
            when choice.kind in ('7d', '30d', '12m', 'all') then edges.last_number
            else picked.end_number
        end as end_number,
        case choice.kind
            when '7d' then edges.last_number - 13
            when '30d' then edges.last_number - 59
            when '12m' then edges.two_years_before_number + 1
            when 'custom' then 2 * picked.start_number - picked.end_number - 1
            when 'year' then months_before.start_number
            when 'months' then months_before.start_number
        end as previous_start_number,
        case
            when choice.kind = 'all' then null
            when choice.kind = '7d' then edges.last_number - 7
            when choice.kind = '30d' then edges.last_number - 30
            when choice.kind = '12m' then edges.year_before_number
            when choice.kind = 'custom' then picked.start_number - 1
            when picked.whole_end_number > edges.last_number then
                least(
                    picked.whole_start_number - 1,
                    months_before.start_number + edges.last_number - picked.whole_start_number
                )
            else picked.whole_start_number - 1
        end as previous_end_number
    from choice
    cross join edges
    cross join months_before
    left join picked
        on true
),

marked as (
    select
        days.day,
        days.day_label,
        days.month_label,
        days.day_number,
        numbers.kind,
        numbers.months,
        numbers.is_unfinished,
        numbers.previous_end_number - numbers.previous_start_number + 1 as previous_length,
        coalesce(
            days.day_number between numbers.start_number and numbers.end_number, false
        ) as in_period,
        coalesce(
            days.day_number between numbers.previous_start_number and numbers.previous_end_number,
            false
        ) as in_previous
    from backtrack.days as days
    cross join numbers
),

-- A period is compared only with a whole one: every day of the days before must be in the
-- warehouse. Seven days against the three the warehouse happens to hold would show as a
-- rise.
found as (
    select
        kind,
        months,
        is_unfinished,
        min(day) filter (where in_period) as start_day,
        max(day) filter (where in_period) as end_day,
        arg_min(day_label, day) filter (where in_period) as start_label,
        arg_max(day_label, day) filter (where in_period) as end_label,
        cast(count(*) filter (where in_period) as integer) as days,
        min(day) filter (where in_previous) as previous_start_day,
        max(day) filter (where in_previous) as previous_end_day,
        arg_min(day_label, day) filter (where in_previous) as previous_start_label,
        arg_max(day_label, day) filter (where in_previous) as previous_end_label,
        arg_min(month_label, day) filter (where in_previous) as previous_first_month,
        arg_max(month_label, day) filter (where in_previous) as previous_last_month,
        coalesce(count(*) filter (where in_previous) = min(previous_length), false)
            as has_comparison
    from marked
    group by
        kind,
        months,
        is_unfinished
)

-- Two days are written as short as they can be: "1 to 30 Jun 2025", "1 Jan to 5 Nov 2025" or
-- "20 Dec 2025 to 5 Jan 2026". The first day leaves out the month and the year it shares with
-- the last one, and so does the first of two months. A chart over time draws up to 92 days by
-- day, and more by month.
select
    kind,
    start_day,
    end_day,
    days,
    case
        when start_day = end_day then ''
        when left(start_day, 7) = left(end_day, 7) then split_part(start_label, ' ', 1) || ' to '
        when left(start_day, 4) = left(end_day, 4) then left(start_label, -5) || ' to '
        else start_label || ' to '
    end
    || end_label as range_label,
    case when days <= 92 then 'day' else 'month' end as grain,
    case when has_comparison then previous_start_day end as previous_start_day,
    case when has_comparison then previous_end_day end as previous_end_day,
    has_comparison,
    case
        when not has_comparison then null
        when kind = '7d' then 'the 7 days before'
        when kind = '30d' then 'the 30 days before'
        when kind = '12m' then 'the 12 months before'
        when kind = 'custom' and days = 1 then 'the day before'
        when kind = 'custom' then 'the ' || format('{:,}', days) || ' days before'
        when is_unfinished then
            case
                when previous_start_day = previous_end_day then ''
                when left(previous_start_day, 7) = left(previous_end_day, 7)
                    then split_part(previous_start_label, ' ', 1) || ' to '
                when left(previous_start_day, 4) = left(previous_end_day, 4)
                    then left(previous_start_label, -5) || ' to '
                else previous_start_label || ' to '
            end
            || previous_end_label
        when kind = 'year' then left(previous_start_day, 4)
        when months = 1 then previous_last_month
        when left(previous_start_day, 4) = left(previous_end_day, 4)
            then left(previous_first_month, -5) || ' to ' || previous_last_month
        else previous_first_month || ' to ' || previous_last_month
    end as compared_with
from found
```

```sql session_totals
with spans as (
    select
        'now' as span,
        start_day,
        end_day
    from ${period}
    union all
    select
        'before' as span,
        previous_start_day as start_day,
        previous_end_day as end_day
    from ${period}
),

-- A session belongs to the day it started on, and is one only when a play of it counts.
-- Its length is in whole minutes, so the median of two lengths can end in a half: it is
-- rounded down, as each length was. The average is kept in tenths of a play, as a whole
-- number, so every figure here is compared as it is shown.
measured as (
    select
        spans.span,
        count(sessions.session_id) as sessions,
        cast(floor(median(sessions.minutes)) as integer) as typical,
        cast(max(sessions.minutes) as integer) as longest,
        case
            when count(sessions.session_id) > 0 then
                cast(
                    round(10.0 * sum(sessions.tracks_played) / count(sessions.session_id))
                    as integer
                )
        end as tenths_of_a_play
    from spans
    left join backtrack.sessions as sessions
        on sessions.tracks_played > 0
        and sessions.date_nz between spans.start_day and spans.end_day
    group by spans.span
),

figures as (
    select
        'sessions' as figure,
        span,
        sessions as amount
    from measured
    union all
    select
        'typical' as figure,
        span,
        typical as amount
    from measured
    union all
    select
        'longest' as figure,
        span,
        longest as amount
    from measured
    union all
    select
        'plays_per_session' as figure,
        span,
        tenths_of_a_play as amount
    from measured
),

compared as (
    select
        figure,
        max(amount) filter (where span = 'now') as amount,
        max(amount) filter (where span = 'before') as amount_before
    from figures
    group by figure
),

changed as (
    select
        figure,
        amount,
        amount_before,
        case
            when amount_before > 0 then
                cast(round(100.0 * abs(amount - amount_before) / amount_before) as integer)
        end as percent
    from compared
),

-- The words are the Overview's. Two more are for a length or an average, which a period
-- with no session does not have: no figure, and nothing to compare with, is not a
-- figure of nothing. A session of one play is 0 minutes long, so a length can be up from
-- 0 minutes.
worded as (
    select
        changed.figure,
        changed.amount,
        case
            when changed.amount is null then null
            when not period.has_comparison then 'No whole period before this one'
            when changed.amount_before is null then 'No sessions in ' || period.compared_with
            when changed.amount = changed.amount_before then 'Same as ' || period.compared_with
            when changed.amount_before = 0 and changed.figure = 'sessions' then
                'Up from none in ' || period.compared_with
            when changed.amount_before = 0 then 'Up from 0 min in ' || period.compared_with
            when changed.percent = 0 then 'About the same as ' || period.compared_with
            else
                case when changed.amount > changed.amount_before then '▲ ' else '▼ ' end
                || format('{:,}', changed.percent)
                || '% vs '
                || period.compared_with
        end as change,
        case
            when changed.figure = 'plays_per_session' then
                cast(floor(changed.amount / 10) as integer)
                || '.'
                || changed.amount % 10
            when changed.amount < 60 then changed.amount || ' min'
            else
                cast(floor(changed.amount / 60) as integer)
                || 'h '
                || lpad(cast(changed.amount % 60 as varchar), 2, '0')
                || 'm'
        end as shown
    from changed
    cross join ${period} as period
)

select
    cast(max(amount) filter (where figure = 'sessions') as integer) as sessions,
    max(change) filter (where figure = 'sessions') as sessions_change,
    max(shown) filter (where figure = 'typical') as typical,
    max(change) filter (where figure = 'typical') as typical_change,
    max(shown) filter (where figure = 'longest') as longest,
    max(change) filter (where figure = 'longest') as longest_change,
    max(shown) filter (where figure = 'plays_per_session') as plays_per_session,
    max(change) filter (where figure = 'plays_per_session') as plays_per_session_change
from worded
```

```sql busiest
with counted as (
    select
        cast(plays.hour_nz as integer) as hour_nz,
        cast(plays.day_of_week as integer) as day_of_week
    from backtrack.plays as plays
    cross join ${period} as period
    where
        plays.is_counted
        and plays.date_nz between period.start_day and period.end_day
),

total as (
    select count(*) as plays
    from counted
),

by_hour as (
    select
        hour_nz,
        count(*) as plays
    from counted
    group by hour_nz
),

by_day as (
    select
        day_of_week,
        count(*) as plays
    from counted
    where day_of_week is not null
    group by day_of_week
),

-- A tie goes to the earlier hour, and to the earlier weekday counting from Monday.
top_hour as (
    select
        hour_nz,
        plays
    from by_hour
    order by
        plays desc,
        hour_nz
    limit 1
),

top_day as (
    select
        day_of_week,
        plays,
        case day_of_week
            when 1 then 'Monday'
            when 2 then 'Tuesday'
            when 3 then 'Wednesday'
            when 4 then 'Thursday'
            when 5 then 'Friday'
            when 6 then 'Saturday'
            when 7 then 'Sunday'
        end as day
    from by_day
    order by
        plays desc,
        day_of_week
    limit 1
),

-- The day's share of the period's counted plays, in tenths of a percent, as a whole number.
shared as (
    select
        top_day.day,
        top_day.plays,
        cast(round(1000.0 * top_day.plays / total.plays) as integer) as tenths
    from top_day
    cross join total
)

-- The page shows the hour, the day and the day's share. `hour_plays` and `day_plays` are
-- not shown: the tests read them, to see that each is the one with the most plays.
select
    cast(total.plays as integer) as plays,
    lpad(cast(top_hour.hour_nz as varchar), 2, '0') || ':00' as hour,
    cast(top_hour.plays as integer) as hour_plays,
    shared.day,
    cast(shared.plays as integer) as day_plays,
    cast(floor(shared.tenths / 10) as integer)
    || '.'
    || shared.tenths % 10
    || '% of plays' as day_share
from total
left join top_hour
    on total.plays > 0
left join shared
    on total.plays > 0
```

```sql listening_clock
with weekdays as (
    select
        day_of_week,
        weekday
    from (
        values
        (1, 'Mon'), (2, 'Tue'), (3, 'Wed'), (4, 'Thu'), (5, 'Fri'), (6, 'Sat'), (7, 'Sun')
    ) as weekdays (day_of_week, weekday)
),

hours as (
    select hour_nz
    from (
        values
        (0), (1), (2), (3), (4), (5), (6), (7), (8), (9), (10), (11),
        (12), (13), (14), (15), (16), (17), (18), (19), (20), (21), (22), (23)
    ) as hours (hour_nz)
),

counted as (
    select
        plays.day_of_week,
        plays.hour_nz,
        count(*) as plays
    from backtrack.plays as plays
    cross join ${period} as period
    where
        plays.is_counted
        and plays.date_nz between period.start_day and period.end_day
    group by
        plays.day_of_week,
        plays.hour_nz
)

select
    weekdays.day_of_week,
    weekdays.weekday,
    hours.hour_nz,
    lpad(cast(hours.hour_nz as varchar), 2, '0') as hour,
    cast(coalesce(counted.plays, 0) as integer) as plays
from weekdays
cross join hours
left join counted
    on weekdays.day_of_week = counted.day_of_week
    and hours.hour_nz = counted.hour_nz
order by
    weekdays.day_of_week,
    hours.hour_nz
```

```sql year
select
    last_days.year_before_number + 1 as start_number,
    last_days.day_number as end_number,
    first_days.day_number as period_start_number
from ${period} as period
inner join backtrack.days as last_days
    on period.end_day = last_days.day
inner join backtrack.days as first_days
    on period.start_day = first_days.day
```

```sql year_days
with plays_per_day as (
    select
        date_nz,
        count(*) as plays
    from backtrack.plays
    where is_counted
    group by date_nz
),

-- Each day of the year: the period's last day and the days back to the day after the
-- same date a year before.
days_of_year as (
    select
        calendar.day,
        calendar.day_of_week,
        calendar.held,
        calendar.week_start_number,
        calendar.week_label,
        calendar.day_number >= year.period_start_number as in_period,
        year.period_start_number > year.start_number as has_days_outside
    from backtrack.calendar as calendar
    cross join ${year} as year
    where calendar.day_number between year.start_number and year.end_number
),

-- The column each day is drawn in. A column is a week, from Monday. A day in the period
-- is in a column of its own kind, so the week the period starts in is two columns when it
-- starts after a Monday: the days before the period, then the days in it. The columns'
-- order leaves room between the two for the empty one. A column of days in the period
-- says so in its name when the year has days outside it to be told from.
placed as (
    select
        day,
        day_of_week,
        held,
        in_period,
        4 * week_start_number + case when in_period then 2 else 0 end as column_order,
        week_label
        || case when in_period and has_days_outside then ', in the period' else '' end as week
    from days_of_year
),

-- One empty column stands between the days outside the period and the days in it. A year
-- that is all in the period has none.
gap as (
    select
        4 * calendar.week_start_number + 1 as column_order,
        'The period starts' as week
    from backtrack.calendar as calendar
    inner join ${year} as year
        on calendar.day_number = year.period_start_number
    where year.period_start_number > year.start_number
),

columns as (
    select distinct
        column_order,
        week
    from placed
    union all
    select
        column_order,
        week
    from gap
),

weekdays as (
    select
        day_of_week,
        weekday
    from (
        values
        (1, 'Mon'), (2, 'Tue'), (3, 'Wed'), (4, 'Thu'), (5, 'Fri'), (6, 'Sat'), (7, 'Sun')
    ) as weekdays (day_of_week, weekday)
)

-- Every column has all seven weekdays, in order. A square that is no day of the year has
-- no count, and neither has a day the warehouse does not hold: a day before its first.
-- A day it holds has its counted plays, zero included.
select
    columns.week,
    cast(columns.column_order as integer) as column_order,
    weekdays.weekday,
    weekdays.day_of_week,
    placed.day,
    case
        when placed.held then cast(coalesce(plays_per_day.plays, 0) as integer)
    end as plays,
    placed.in_period
from columns
cross join weekdays
left join placed
    on columns.column_order = placed.column_order
    and weekdays.day_of_week = placed.day_of_week
left join plays_per_day
    on placed.day = plays_per_day.date_nz
order by
    columns.column_order,
    weekdays.day_of_week
```

```sql year_note
with first_held as (
    select arg_min(day_label, day_number) as day_label
    from backtrack.calendar
    where held
),

edges as (
    select
        cast(year.end_number - year.start_number + 1 as integer) as days,
        year.period_start_number > year.start_number as has_gap,
        first_days.day_label as first_label,
        first_days.held as first_is_held,
        last_days.day_label as last_label,
        period_days.day_label as period_start_label
    from ${year} as year
    inner join backtrack.calendar as first_days
        on year.start_number = first_days.day_number
    inner join backtrack.calendar as last_days
        on year.end_number = last_days.day_number
    inner join backtrack.calendar as period_days
        on year.period_start_number = period_days.day_number
)

select
    edges.days,
    'The '
    || edges.days
    || ' days from '
    || edges.first_label
    || ' to '
    || edges.last_label
    || ', the period''s last day.'
    || case
        when edges.has_gap then
            ' The days right of the gap are in the period, which starts on '
            || edges.period_start_label
            || '.'
        else ' Every day shown is in the period.'
    end
    || case
        when edges.first_is_held then ''
        else
            ' The data starts on '
            || first_held.day_label
            || ', so the days before it are blank.'
    end as note
from first_held
cross join edges
```

```sql start_state
with first_sync as (
    select min(date_nz) as first_day
    from backtrack.plays
    where context_type is not null
),

labelled as (
    select
        first_sync.first_day,
        days.day_label as first_day_label
    from first_sync
    left join backtrack.days as days
        on first_sync.first_day = days.day
),

states as (
    select
        labelled.first_day_label,
        case
            when labelled.first_day is null then 'never'
            when period.end_day < labelled.first_day then 'before'
            when period.start_day < labelled.first_day then 'partly'
            else 'since'
        end as state
    from labelled
    cross join ${period} as period
)

select
    case state
        when 'never' then 'before'
        else state
    end as state,
    case state
        when 'never' then
            'Only the sync records what a play was started from, and no play here says yet.'
        when 'before' then
            'Only the sync records what a play was started from, and the first play that says '
            || 'is on '
            || first_day_label
            || '.'
        when 'partly' then
            'Counted since the first play that says what it was started from, on '
            || first_day_label
            || '. Older plays don''t say.'
        else ''
    end as note
from states
```

```sql starts
with first_sync as (
    select min(date_nz) as first_day
    from backtrack.plays
    where context_type is not null
),

-- The playlists the warehouse has a name for, each once: a play is looked up in it and
-- never joined to a list that could drop it or repeat it.
named as (
    select distinct playlist_id
    from backtrack.playlists
    where has_name
),

-- Each counted play of the period, from the first sync day on, in one of five groups. A
-- playlist with no name here is one Spotify made. A play that does not say what it was
-- started from is "Not recorded", and so would be a kind this page has no group for.
placed as (
    select
        case
            when plays.context_type = 'playlist' and named.playlist_id is not null then 1
            when plays.context_type = 'playlist' then 4
            when plays.context_type = 'album' then 2
            when plays.context_type = 'artist' then 3
            else 5
        end as position
    from backtrack.plays as plays
    cross join ${period} as period
    cross join first_sync
    left join named
        on plays.playlist_id = named.playlist_id
    where
        plays.is_counted
        and plays.date_nz between period.start_day and period.end_day
        and plays.date_nz >= first_sync.first_day
),

counted as (
    select
        position,
        count(*) as plays
    from placed
    group by position
),

total as (
    select count(*) as plays
    from placed
),

groups as (
    select
        position,
        started_from
    from (
        values
        (1, 'Playlists'),
        (2, 'Albums'),
        (3, 'Artist pages'),
        (4, 'Spotify-made playlists'),
        (5, 'Not recorded')
    ) as groups (position, started_from)
)

-- All five groups, in order, or none at all when there is no play to place: a period with
-- nothing to count shows a sentence, and never five zeros.
select
    groups.position,
    groups.started_from,
    cast(coalesce(counted.plays, 0) as integer) as plays,
    coalesce(counted.plays, 0) / total.plays as share
from groups
cross join total
left join counted
    on groups.position = counted.position
where total.plays > 0
order by groups.position
```

```sql session_lengths
with lengths as (
    select
        position,
        length,
        at_least,
        under
    from (
        values
        (1, 'Under 15 min', 0, 15),
        (2, '15 to 30 min', 15, 30),
        (3, '30 to 60 min', 30, 60),
        (4, '1 to 2 hours', 60, 120),
        (5, '2 hours or more', 120, null)
    ) as lengths (position, length, at_least, under)
),

found as (
    select sessions.minutes
    from backtrack.sessions as sessions
    cross join ${period} as period
    where
        sessions.tracks_played > 0
        and sessions.date_nz between period.start_day and period.end_day
),

total as (
    select count(*) as sessions
    from found
)

-- All five lengths, in order, or none at all when the period has no session. A session of
-- exactly 15, 30, 60 or 120 minutes is in the longer of its two neighbours.
select
    lengths.position,
    lengths.length,
    cast(count(found.minutes) as integer) as sessions
from lengths
cross join total
left join found
    on found.minutes >= lengths.at_least
    and (lengths.under is null or found.minutes < lengths.under)
where total.sessions > 0
group by
    lengths.position,
    lengths.length
order by lengths.position
```

```sql skips
with spans as (
    select
        'now' as span,
        start_day,
        end_day
    from ${period}
    union all
    select
        'before' as span,
        previous_start_day as start_day,
        previous_end_day as end_day
    from ${period}
),

-- Only a play that says whether it was skipped is looked at, counted or not: a skipped
-- play never counts. The share is kept in tenths of a percent, as a whole number, so it
-- is compared as it is shown. `unsaid` is the plays that don't say: only the export
-- says, and it stops while the sync carries on.
counts as (
    select
        spans.span,
        count(plays.skipped) as recorded,
        count(*) filter (where plays.skipped) as skipped,
        count(plays.date_nz) - count(plays.skipped) as unsaid
    from spans
    left join backtrack.plays as plays
        on plays.date_nz between spans.start_day and spans.end_day
    group by spans.span
),

compared as (
    select
        max(recorded) filter (where span = 'now') as recorded,
        max(skipped) filter (where span = 'now') as skipped,
        max(unsaid) filter (where span = 'now') as unsaid,
        max(recorded) filter (where span = 'before') as recorded_before,
        max(skipped) filter (where span = 'before') as skipped_before,
        max(unsaid) filter (where span = 'before') as unsaid_before
    from counts
),

shared as (
    select
        recorded,
        skipped,
        unsaid,
        recorded_before,
        skipped_before,
        unsaid_before,
        case
            when recorded > 0 then cast(round(1000.0 * skipped / recorded) as integer)
        end as tenths,
        case
            when recorded_before > 0 then
                cast(round(1000.0 * skipped_before / recorded_before) as integer)
        end as tenths_before,
        case
            when skipped_before > 0 then
                cast(round(100.0 * abs(skipped - skipped_before) / skipped_before) as integer)
        end as percent
    from compared
),

last_said as (
    select max(date_nz) as last_day
    from backtrack.plays
    where skipped is not null
),

labelled as (
    select days.day_label as last_day_label
    from last_said
    left join backtrack.days as days
        on last_said.last_day = days.day
)

select
    cast(shared.recorded as integer) as recorded,
    case when shared.recorded > 0 then cast(shared.skipped as integer) end as skipped,
    cast(floor(shared.tenths / 10) as integer) || '.' || shared.tenths % 10 || '%' as share,
    case
        when shared.recorded = 0 then null
        when not period.has_comparison then 'No whole period before this one'
        when shared.recorded_before = 0 then
            'No play in ' || period.compared_with || ' says whether it was skipped'
        -- The count is compared only like with like: when a play of either period does
        -- not say, the count is of a part of it, and a part is not set against a whole.
        -- The share below is out of the plays that say, so it is still compared.
        when shared.unsaid > 0 then 'Not compared: not every play in this period says'
        when shared.unsaid_before > 0 then
            'Not compared: not every play in ' || period.compared_with || ' says'
        when shared.skipped = shared.skipped_before then 'Same as ' || period.compared_with
        when shared.skipped_before = 0 then 'Up from none in ' || period.compared_with
        when shared.percent = 0 then 'About the same as ' || period.compared_with
        else
            case when shared.skipped > shared.skipped_before then '▲ ' else '▼ ' end
            || format('{:,}', shared.percent)
            || '% vs '
            || period.compared_with
    end as skipped_change,
    case
        when shared.recorded = 0 then null
        when not period.has_comparison then 'No whole period before this one'
        when shared.recorded_before = 0 then
            'No play in ' || period.compared_with || ' says whether it was skipped'
        when shared.tenths = shared.tenths_before then 'Same as ' || period.compared_with
        else
            case when shared.tenths > shared.tenths_before then 'Up from ' else 'Down from ' end
            || cast(floor(shared.tenths_before / 10) as integer)
            || '.'
            || shared.tenths_before % 10
            || '% in '
            || period.compared_with
    end as share_change,
    -- A count inside a sentence gets no format from a component, so its commas are put in
    -- here: '{:,}' gives one at each thousand.
    case
        when shared.recorded = 1 then
            'out of the 1 play in this period that says whether it was skipped.'
        when shared.recorded > 1 then
            'out of the '
            || format('{:,}', cast(shared.recorded as integer))
            || ' plays in this period that say whether they were skipped.'
    end as out_of,
    case
        when labelled.last_day_label is null then 'No play here says yet.'
        else 'The last play that says is on ' || labelled.last_day_label || '.'
    end as note
from shared
cross join labelled
cross join ${period} as period
```

{#if build_warning[0]?.failed > 0}

<Alert status=warning>

⚠ The last dbt build failed: <Value data={build_warning} column=what_failed /> What this page shows may be wrong or out of date. [Data health](/data-health/) names what failed.

</Alert>

{/if}

<PeriodFilter {months} {period} />

<Settled queries={{period, session_totals, busiest, listening_clock, year, year_days, year_note, start_state, starts, session_lengths, skips}} let:period let:session_totals let:busiest let:listening_clock let:year let:year_days let:year_note let:start_state let:starts let:session_lengths let:skips>

Showing **<Value data={period} column=range_label />**{#if period[0]?.has_comparison}{' · '}compared with <Value data={period} column=compared_with />{/if}

<div class="flex flex-col gap-6">

{#if session_totals[0]?.sessions > 0}

{#if period[0]?.kind === 'all'}

<div class="stat-cards four">
<Card><BigValue data={session_totals} value=sessions title="Sessions" fmt=num0 /></Card>
<Card><BigValue data={session_totals} value=typical title="Typical session" /></Card>
<Card><BigValue data={session_totals} value=longest title="Longest session" /></Card>
<Card><BigValue data={session_totals} value=plays_per_session title="Plays per session" /></Card>
</div>

{:else}

<div class="stat-cards four">
<Card><BigValue data={session_totals} value=sessions title="Sessions" fmt=num0 comparison=sessions_change comparisonDelta=false comparisonTitle="" /></Card>
<Card><BigValue data={session_totals} value=typical title="Typical session" comparison=typical_change comparisonDelta=false comparisonTitle="" /></Card>
<Card><BigValue data={session_totals} value=longest title="Longest session" comparison=longest_change comparisonDelta=false comparisonTitle="" /></Card>
<Card><BigValue data={session_totals} value=plays_per_session title="Plays per session" comparison=plays_per_session_change comparisonDelta=false comparisonTitle="" /></Card>
</div>

{/if}

{:else if session_totals.dataLoaded}

<Card title="Sessions">

No session started in this period.

</Card>

{/if}

<Card title="When I listen" note="Plays by weekday and hour, New Zealand time">

{#if busiest[0]?.plays > 0}

<div class="facts">
<span>Busiest hour</span>
<div><Value data={busiest} column=hour /></div>
<span>Busiest day</span>
<div><Value data={busiest} column=day />{' · '}<Value data={busiest} column=day_share /></div>
</div>

{:else if busiest.dataLoaded}

No plays in this period.

{/if}

<Heatmap data={listening_clock} x=hour y=weekday value=plays valueFmt=num0 valueLabels=false max={busiest[0]?.plays ? undefined : 1} echartsOptions={{backgroundColor: 'transparent', xAxis: {axisLabel: {fontFamily: 'Inter'}}, yAxis: {axisLabel: {fontFamily: 'Inter'}}}} emptySet=pass emptyMessage="No plays in this period." />

</Card>

<Card title="Every day for a year" note={year_note[0]?.note}>

<Heatmap data={year_days} x=week y=weekday value=plays xSort=column_order ySort=day_of_week nullsZero=false zeroDisplay=0 valueLabels=false valueFmt=num0 cellHeight=20 leftPadding=24 rightPadding=32 emptySet=pass emptyMessage="No days in this period." echartsOptions={{backgroundColor: 'transparent', xAxis: {splitArea: {show: false}, axisLine: {show: false}, axisLabel: {interval: 'auto', fontFamily: 'Inter', formatter: (week) => week.replace('Week of ', '').replace(', in the period', '').replace('The period starts', '')}}, yAxis: {splitArea: {show: false}, axisLine: {show: false}, axisLabel: {fontFamily: 'Inter'}}}} />

</Card>

<div class="grid grid-cols-1 gap-6 lg:grid-cols-3">

<BarList data={starts} title="Where plays start" name=started_from empty="No plays to count in this period.">

{#if start_state[0]?.state !== 'since'}

<div class="list-note"><Value data={start_state} column=note /></div>

{/if}

</BarList>

<Card title="How long sessions last">

<BarChart data={session_lengths} x=length y=sessions sort=false labels=true swapXY=true yFmt=num0 yAxisLabels=false yGridlines=false leftPadding=8 rightPadding=44 echartsOptions={{backgroundColor: 'transparent'}} emptySet=pass emptyMessage="No session started in this period." />

</Card>

<Card title="Skips">

{#if skips[0]?.recorded > 0}

{#if period[0]?.kind === 'all'}

<div class="stat-cards two">
<div class="tile"><BigValue data={skips} value=skipped title="Skipped plays" fmt=num0 /></div>
<div class="tile"><BigValue data={skips} value=share title="Share skipped" /></div>
</div>

{:else}

<div class="stat-cards two">
<div class="tile"><BigValue data={skips} value=skipped title="Skipped plays" fmt=num0 comparison=skipped_change comparisonDelta=false comparisonTitle="" /></div>
<div class="tile"><BigValue data={skips} value=share title="Share skipped" comparison=share_change comparisonDelta=false comparisonTitle="" /></div>
</div>

{/if}

{:else if skips.dataLoaded}

No play in this period says whether it was skipped.

{/if}

<div class="list-note">Only the export says whether a play was skipped.</div>

</Card>

</div>

<Details title="How this is counted">

Every day and hour is New Zealand's. A play is one that counts: a skipped or a short play is not one, and is counted only under Skips.

A session is a run of plays with no more than 30 minutes between one and the next. It belongs to the day it started, and counts when one of its plays does. Its length runs from the end of its first play to the end of its last, skipped plays included, so a session of one play is 0 minutes long.

The typical session is the median: half the period's sessions are shorter and half are longer.

In the year, each column is a week, with Monday at the top.

Where plays start is what each counted play was started from. Spotify gives no starting place for Liked Songs, radio, search or the queue, so those plays are under "Not recorded".

{#if skips[0]?.recorded > 0}

The share skipped is <Value data={skips} column=out_of />

{/if}

Only Spotify's export says whether a play was skipped, not the sync. <Value data={skips} column=note />

</Details>

</div>

</Settled>
