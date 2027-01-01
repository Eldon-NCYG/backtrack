---
title: Overview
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

```sql totals
with picked as materialized (
    select
        start_day,
        end_day,
        previous_start_day,
        previous_end_day,
        has_comparison,
        compared_with
    from ${period}
),

spans as (
    select
        'now' as span,
        start_day,
        end_day
    from picked
    union all
    select
        'before' as span,
        previous_start_day as start_day,
        previous_end_day as end_day
    from picked
),

play_counts as (
    select
        spans.span,
        count(plays.track_id) as plays,
        count(distinct plays.track_id) as songs,
        count(distinct plays.artist_id) as artists
    from spans
    left join backtrack.plays as plays
        on plays.is_counted
        and plays.date_nz between spans.start_day and spans.end_day
    group by spans.span
),

new_song_counts as (
    select
        spans.span,
        count(first_plays.track_id) as new_songs
    from spans
    left join backtrack.first_plays as first_plays
        on first_plays.first_day between spans.start_day and spans.end_day
    group by spans.span
),

session_counts as (
    select
        spans.span,
        count(sessions.session_id) as sessions
    from spans
    left join backtrack.sessions as sessions
        on sessions.tracks_played > 0
        and sessions.date_nz between spans.start_day and spans.end_day
    group by spans.span
),

figures as (
    select
        'plays' as figure,
        span,
        plays as amount
    from play_counts
    union all
    select
        'songs' as figure,
        span,
        songs as amount
    from play_counts
    union all
    select
        'artists' as figure,
        span,
        artists as amount
    from play_counts
    union all
    select
        'new_songs' as figure,
        span,
        new_songs as amount
    from new_song_counts
    union all
    select
        'sessions' as figure,
        span,
        sessions as amount
    from session_counts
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

-- "Same as" is for two amounts that are the same. Two that differ by less than half a
-- percent are "About the same as": "▲ 0%" would be an arrow with nothing behind it.
worded as (
    select
        changed.figure,
        changed.amount,
        case
            when not period.has_comparison then 'No whole period before this one'
            when changed.amount = changed.amount_before then 'Same as ' || period.compared_with
            when changed.amount_before = 0 then 'Up from none in ' || period.compared_with
            when changed.percent = 0 then 'About the same as ' || period.compared_with
            else
                case when changed.amount > changed.amount_before then '▲ ' else '▼ ' end
                || format('{:,}', changed.percent)
                || '% vs '
                || period.compared_with
        end as change
    from changed
    cross join picked as period
)

select
    cast(max(amount) filter (where figure = 'plays') as integer) as plays,
    max(change) filter (where figure = 'plays') as plays_change,
    cast(max(amount) filter (where figure = 'songs') as integer) as songs,
    max(change) filter (where figure = 'songs') as songs_change,
    cast(max(amount) filter (where figure = 'artists') as integer) as artists,
    max(change) filter (where figure = 'artists') as artists_change,
    cast(max(amount) filter (where figure = 'new_songs') as integer) as new_songs,
    max(change) filter (where figure = 'new_songs') as new_songs_change,
    cast(max(amount) filter (where figure = 'sessions') as integer) as sessions,
    max(change) filter (where figure = 'sessions') as sessions_change
from worded
```

```sql new_favourites
with last_day as (
    select max(day_number) as last_number
    from backtrack.days
),

-- A card's song and its artist each open their own page: the link is made from the ID,
-- written so that an address can hold it, and never from a name. A song with no artist
-- yet has no artist link. A name that is missing or empty shows as "(no name)", so a link
-- always has a word to click.
--
-- A song first played less than 14 days before the last day is still counting: the last
-- day may not be over, so the 14th day is not counted as done until the day after it.
found as (
    select
        first_plays.track_id,
        days.day_number as first_number,
        days.day_label as first_day_label,
        last_day.last_number - days.day_number < 14 as still_counting
    from backtrack.first_plays as first_plays
    inner join backtrack.days as days
        on first_plays.first_day = days.day
    cross join last_day
    cross join ${period} as period
    where first_plays.first_day between period.start_day and period.end_day
),

plays_per_day as (
    select
        track_id,
        date_nz,
        count(*) as plays
    from backtrack.plays
    where is_counted
    group by
        track_id,
        date_nz
),

first_14_days as (
    select
        found.track_id,
        count(*) as days_so_far,
        coalesce(sum(plays_per_day.plays), 0) as plays
    from found
    inner join backtrack.days as days
        on days.day_number between found.first_number and found.first_number + 13
    left join plays_per_day
        on found.track_id = plays_per_day.track_id
        and days.day = plays_per_day.date_nz
    group by found.track_id
),

songs as (
    select distinct
        track_id,
        track_name,
        artist_id,
        artist_name
    from backtrack.plays
),

ranked as (
    select
        row_number() over (
            order by
                first_14_days.plays desc,
                found.first_number,
                found.track_id
        ) as rank,
        found.track_id,
        coalesce(nullif(songs.track_name, ''), '(no name)') as song,
        case
            when songs.artist_id is null then '(no artist yet)'
            else coalesce(nullif(songs.artist_name, ''), '(no name)')
        end as artist,
        '/song/?id=' || url_encode(found.track_id) as song_link,
        '/artist/?id=' || url_encode(songs.artist_id) as artist_link,
        first_14_days.plays,
        case
            when not found.still_counting then 'plays in its first two weeks'
            when first_14_days.days_so_far = 1 then 'plays in its first day'
            else 'plays in its first ' || first_14_days.days_so_far || ' days'
        end as plays_label,
        found.first_day_label,
        found.still_counting,
        found.first_number
    from first_14_days
    inner join found
        on first_14_days.track_id = found.track_id
    inner join songs
        on first_14_days.track_id = songs.track_id
    where first_14_days.plays >= 3
)

select
    cast(ranked.rank as integer) as rank,
    ranked.track_id,
    ranked.song,
    ranked.artist,
    ranked.song_link,
    ranked.artist_link,
    cast(ranked.plays as integer) as plays,
    ranked.plays_label,
    ranked.first_day_label,
    ranked.still_counting,
    ranked.first_number,
    covers.link_kind as cover_kind,
    covers.link_id as cover_id,
    covers.image_url as cover_image
from ranked
left join backtrack.covers as covers
    on covers.kind = 'song'
    and ranked.track_id = covers.item_id
where ranked.rank <= 5
order by ranked.rank
```

```sql new_favourite_days
with offsets as (
    select day_of_14
    from (
        values (1), (2), (3), (4), (5), (6), (7), (8), (9), (10), (11), (12), (13), (14)
    ) as offsets (day_of_14)
),

plays_per_day as (
    select
        track_id,
        date_nz,
        count(*) as plays
    from backtrack.plays
    where is_counted
    group by
        track_id,
        date_nz
),

bars as (
    select
        favourites.rank,
        favourites.track_id,
        offsets.day_of_14,
        case
            when days.day is not null then coalesce(plays_per_day.plays, 0)
        end as plays
    from ${new_favourites} as favourites
    cross join offsets
    left join backtrack.days as days
        on days.day_number = favourites.first_number + offsets.day_of_14 - 1
    left join plays_per_day
        on favourites.track_id = plays_per_day.track_id
        and days.day = plays_per_day.date_nz
)

select
    track_id,
    cast(day_of_14 as integer) as day_of_14,
    cast(plays as integer) as plays,
    cast(round(100.0 * coalesce(plays, 0) / max(plays) over ()) as integer) as height,
    'Day '
    || day_of_14
    || ': '
    || case
        when plays is null then 'still to come'
        when plays = 1 then '1 play'
        else format('{:,}', cast(plays as bigint)) || ' plays'
    end as title
from bars
order by
    rank,
    day_of_14
```

```sql top_songs
-- A name that is missing or empty shows as "(no name)". The rows are put in order by the
-- name as the warehouse has it, with a missing one ordered as "(no name)", as the Charts
-- page and the song's own page do, so a song has one rank on all three. The song and its
-- artist each link to their own page by ID: a song with no artist yet has no artist link.
--
-- The cover is joined to the fifteen rows once they are counted and ranked, here and in the two
-- lists below, so no join can change a figure or a place.
with counted as (
    select
        plays.track_id,
        plays.artist_id,
        coalesce(plays.track_name, '(no name)') as sorts_as,
        coalesce(nullif(plays.track_name, ''), '(no name)') as song,
        case
            when plays.artist_id is null then '(no artist yet)'
            else coalesce(nullif(plays.artist_name, ''), '(no name)')
        end as artist,
        count(*) as plays
    from backtrack.plays as plays
    cross join ${period} as period
    where
        plays.is_counted
        and plays.date_nz between period.start_day and period.end_day
    group by
        plays.track_id,
        plays.track_name,
        plays.artist_id,
        plays.artist_name
),

ranked as (
    select
        row_number() over (
            order by
                plays desc,
                sorts_as,
                track_id
        ) as rank,
        track_id,
        song,
        artist,
        artist_id,
        plays
    from counted
    order by rank
    limit 15
)

select
    cast(ranked.rank as integer) as rank,
    ranked.track_id,
    ranked.song,
    ranked.artist,
    '/song/?id=' || url_encode(ranked.track_id) as song_link,
    '/artist/?id=' || url_encode(ranked.artist_id) as artist_link,
    cast(ranked.plays as integer) as plays,
    covers.link_kind as cover_kind,
    covers.link_id as cover_id,
    covers.image_url as cover_image
from ranked
left join backtrack.covers as covers
    on covers.kind = 'song'
    and ranked.track_id = covers.item_id
order by ranked.rank
```

```sql number_one
-- Three facts about the most played song. It is row 1 of the top songs, read from that list
-- and never ranked again here, so the card and the list can't name two songs.
with song as materialized (
    select
        track_id,
        plays
    from ${top_songs}
    where rank = 1
),

picked as materialized (
    select
        kind,
        start_day,
        end_day
    from ${period}
),

-- The biggest day is the song's day with the most plays. A tie goes to the earliest.
biggest_day as (
    select
        plays.date_nz as day,
        count(*) as plays
    from backtrack.plays as plays
    inner join song
        on plays.track_id = song.track_id
    cross join picked as period
    where
        plays.is_counted
        and plays.date_nz between period.start_day and period.end_day
    group by plays.date_nz
    order by
        plays desc,
        day
    limit 1
),

total as (
    select count(*) as plays
    from backtrack.plays as plays
    cross join picked as period
    where
        plays.is_counted
        and plays.date_nz between period.start_day and period.end_day
)

-- Every song was first played in all time, so "new" is not said there.
select
    song.track_id,
    song.plays / total.plays as share,
    biggest_days.day_label as biggest_day_label,
    cast(biggest_day.plays as integer) as biggest_day_plays,
    first_days.day_label as first_day_label,
    period.kind <> 'all'
    and first_plays.first_day between period.start_day and period.end_day as is_new
from song
cross join picked as period
cross join total
cross join biggest_day
inner join backtrack.days as biggest_days
    on biggest_day.day = biggest_days.day
inner join backtrack.first_plays as first_plays
    on song.track_id = first_plays.track_id
inner join backtrack.days as first_days
    on first_plays.first_day = first_days.day
```

```sql number_one_over_time
-- The same song's plays for every day or month of the period, 0 where it has none. The
-- query stands on its own: it reads no other chart's rows.
with song as materialized (
    select track_id
    from ${top_songs}
    where rank = 1
),

buckets as (
    select
        days.day,
        case when period.grain = 'month' then days.year_month else days.day end as bucket,
        case when period.grain = 'month' then days.month_label else days.day_label end as label
    from backtrack.days as days
    cross join ${period} as period
    where days.day between period.start_day and period.end_day
),

plays_per_day as (
    select
        plays.date_nz,
        count(*) as plays
    from backtrack.plays as plays
    inner join song
        on plays.track_id = song.track_id
    where plays.is_counted
    group by plays.date_nz
)

select
    buckets.bucket,
    buckets.label,
    cast(coalesce(sum(plays_per_day.plays), 0) as integer) as plays
from buckets
left join plays_per_day
    on buckets.day = plays_per_day.date_nz
group by
    buckets.bucket,
    buckets.label
order by buckets.bucket
```

```sql top_artists
-- The order is by the name as the warehouse has it, with a missing one ordered as
-- "(no name)", as the Charts page and the artist's own page do, so an artist has one rank
-- on all three. What is shown is "(no name)" where it is missing or empty, and it links to
-- the artist's page by ID.
with counted as (
    select
        plays.artist_id,
        coalesce(plays.artist_name, '(no name)') as sorts_as,
        coalesce(nullif(plays.artist_name, ''), '(no name)') as artist,
        count(*) as plays
    from backtrack.plays as plays
    cross join ${period} as period
    where
        plays.is_counted
        and plays.artist_id is not null
        and plays.date_nz between period.start_day and period.end_day
    group by
        plays.artist_id,
        plays.artist_name
),

ranked as (
    select
        row_number() over (
            order by
                plays desc,
                sorts_as,
                artist_id
        ) as rank,
        artist_id,
        artist,
        plays
    from counted
    order by rank
    limit 15
)

select
    cast(ranked.rank as integer) as rank,
    ranked.artist_id,
    ranked.artist,
    '/artist/?id=' || url_encode(ranked.artist_id) as artist_link,
    cast(ranked.plays as integer) as plays,
    covers.link_kind as cover_kind,
    covers.link_id as cover_id,
    covers.image_url as cover_image
from ranked
left join backtrack.covers as covers
    on covers.kind = 'artist'
    and ranked.artist_id = covers.item_id
order by ranked.rank
```

```sql playlist_state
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
            'No playlist figures yet. Only the sync records which playlist a play came from, '
            || 'and no play here says where it was started from.'
        when 'before' then
            'No playlist figures for this period. Only the sync records which playlist a play '
            || 'came from, and the first play that says where it was started from is on '
            || first_day_label
            || '.'
        when 'partly' then
            'Counted since the first play that says where it was started from, on '
            || first_day_label
            || '. Older plays don''t say which playlist they came from.'
        else ''
    end as note
from states
```

```sql top_playlists
-- The order is by the name as the warehouse has it, with a missing one ordered as
-- "(no name)", as the Charts page and the playlist's own page do, so a playlist has one
-- rank on all three. What is shown is "(no name)" where it is missing or empty, and it
-- links to the playlist's page by ID. A playlist Spotify made keeps the words the source
-- query gives it, and has no owner. The owner is joined with the cover, after the ranking.
with counted as (
    select
        plays.playlist_id,
        coalesce(playlists.playlist_name, '(no name)') as sorts_as,
        coalesce(nullif(playlists.playlist_name, ''), '(no name)') as playlist,
        count(*) as plays
    from backtrack.plays as plays
    cross join ${period} as period
    left join backtrack.playlists as playlists
        on plays.playlist_id = playlists.playlist_id
    where
        plays.is_counted
        and plays.playlist_id is not null
        and plays.date_nz between period.start_day and period.end_day
    group by
        plays.playlist_id,
        playlists.playlist_name
),

ranked as (
    select
        row_number() over (
            order by
                plays desc,
                sorts_as,
                playlist_id
        ) as rank,
        playlist_id,
        playlist,
        plays
    from counted
    order by rank
    limit 15
)

select
    cast(ranked.rank as integer) as rank,
    ranked.playlist_id,
    ranked.playlist,
    coalesce(playlists.owner_name, '') as owner,
    '/playlist/?id=' || url_encode(ranked.playlist_id) as playlist_link,
    cast(ranked.plays as integer) as plays,
    covers.link_kind as cover_kind,
    covers.link_id as cover_id,
    covers.image_url as cover_image
from ranked
left join backtrack.playlists as playlists
    on ranked.playlist_id = playlists.playlist_id
left join backtrack.covers as covers
    on covers.kind = 'playlist'
    and ranked.playlist_id = covers.item_id
order by ranked.rank
```

```sql last_year
-- The most played song, artist and album of the period a year earlier: a row for each, and
-- none for all time, for a custom range longer than a year, or when no counted play was
-- heard then. The three are ranked as the top lists and the Charts page's albums are.
with picked as materialized (
    select
        kind,
        start_day,
        end_day
    from ${period}
),

-- What the period's own days say, read in one pass: a join for its first day and one for its
-- last took the browser's DuckDB half a second on a history of 12 years.
ends as materialized (
    select
        picked.kind,
        min(days.day_number) as first_number,
        case
            when picked.kind = 'year' then min(days.january_number)
            else min(days.month_number)
        end as first_month,
        case
            when picked.kind = 'year' then max(days.january_number) + 11
            else max(days.month_number)
        end as last_month,
        min(days.year_before_number) as first_before,
        max(days.year_before_number) as last_before
    from backtrack.days as days
    cross join picked
    where
        days.day between picked.start_day and picked.end_day
        and picked.kind <> 'all'
    group by picked.kind
),

-- The days a year earlier that the warehouse holds. A year or a run of months is the whole
-- of last year's, also when this one is not over. Any other period is the same dates, which
-- the warehouse has counted back: when its last day a year back is not before its first
-- day, it is longer than a year. The card names the days as the page names the period's own.
held as materialized (
    select
        min(days.day) as start_day,
        max(days.day) as end_day,
        arg_min(days.day_label, days.day) as start_label,
        arg_max(days.day_label, days.day) as end_label
    from backtrack.days as days
    cross join ends
    where
        ends.last_before < ends.first_number
        and case
            when ends.kind in ('year', 'months')
                then days.month_number between ends.first_month - 12 and ends.last_month - 12
            else days.day_number between ends.first_before and ends.last_before
        end
),

song_plays as materialized (
    select
        plays.track_id,
        plays.track_name,
        plays.artist_id,
        plays.artist_name,
        plays.album_id,
        count(*) as plays
    from backtrack.plays as plays
    cross join held
    where
        plays.is_counted
        and plays.date_nz between held.start_day and held.end_day
    group by
        plays.track_id,
        plays.track_name,
        plays.artist_id,
        plays.artist_name,
        plays.album_id
),

items as (
    select
        'song' as kind,
        track_id as item_id,
        coalesce(track_name, '(no name)') as sorts_as,
        case
            when song_plays.artist_id is null then '(no artist yet)'
            else coalesce(nullif(song_plays.artist_name, ''), '(no name)')
        end as artist,
        '/song/?id=' || url_encode(track_id) as name_link,
        '/artist/?id=' || url_encode(artist_id) as artist_link,
        plays
    from song_plays
    union all
    select
        'artist' as kind,
        artist_id as item_id,
        coalesce(artist_name, '(no name)') as sorts_as,
        '' as artist,
        '/artist/?id=' || url_encode(artist_id) as name_link,
        null as artist_link,
        sum(plays) as plays
    from song_plays
    where artist_id is not null
    group by
        artist_id,
        artist_name
    union all
    select
        'album' as kind,
        song_plays.album_id as item_id,
        coalesce(albums.album_name, '(no name)') as sorts_as,
        '' as artist,
        null as name_link,
        null as artist_link,
        sum(song_plays.plays) as plays
    from song_plays
    left join backtrack.albums as albums
        on song_plays.album_id = albums.album_id
    where song_plays.album_id is not null
    group by
        song_plays.album_id,
        albums.album_name
),

ranked as (
    select
        kind,
        item_id,
        sorts_as,
        artist,
        name_link,
        artist_link,
        plays,
        row_number() over (
            partition by kind
            order by
                plays desc,
                sorts_as,
                item_id
        ) as rank
    from items
)

select
    ranked.kind,
    case ranked.kind when 'song' then 'Song' when 'artist' then 'Artist' else 'Album' end as label,
    ranked.item_id,
    coalesce(nullif(ranked.sorts_as, ''), '(no name)') as name,
    ranked.artist,
    ranked.name_link,
    ranked.artist_link,
    cast(ranked.plays as integer) as plays,
    case
        when held.start_day = held.end_day then ''
        when left(held.start_day, 7) = left(held.end_day, 7)
            then split_part(held.start_label, ' ', 1) || ' to '
        when left(held.start_day, 4) = left(held.end_day, 4)
            then left(held.start_label, -5) || ' to '
        else held.start_label || ' to '
    end
    || held.end_label as range_label,
    covers.link_kind as cover_kind,
    covers.link_id as cover_id,
    covers.image_url as cover_image
from ranked
left join backtrack.covers as covers
    on covers.kind = ranked.kind
    and ranked.item_id = covers.item_id
cross join held
where ranked.rank = 1
order by
    case ranked.kind when 'song' then 1 when 'artist' then 2 else 3 end
```

{#if build_warning[0]?.failed > 0}

<Alert status=warning>

⚠ The last dbt build failed: <Value data={build_warning} column=what_failed /> What this page shows may be wrong or out of date. [Data health](/data-health/) names what failed.

</Alert>

{/if}

<PeriodFilter {months} {period} />

<Settled queries={{period, totals, new_favourites, new_favourite_days, top_songs, number_one, number_one_over_time, top_artists, playlist_state, top_playlists, last_year}} let:period let:totals let:new_favourites let:new_favourite_days let:top_songs let:number_one let:number_one_over_time let:top_artists let:playlist_state let:top_playlists let:last_year>

Showing **<Value data={period} column=range_label />**{#if period[0]?.has_comparison}{' · '}compared with <Value data={period} column=compared_with />{/if}

<div class="flex flex-col gap-6">

{#if !top_songs.error && top_songs.length > 0}

<Card>
<div class="flex flex-wrap items-center gap-6">
<Cover id={top_songs[0].track_id} name={top_songs[0].song} linkKind={top_songs[0].cover_kind} linkId={top_songs[0].cover_id} image={top_songs[0].cover_image} size={200} />
<div class="number-one">
<div class="text-[13px] text-base-content-muted">Most played song</div>
<div class="mt-1 text-3xl font-semibold leading-tight"><a href={top_songs[0].song_link}>{top_songs[0].song}</a></div>
<div class="mt-1 text-base">{#if top_songs[0].artist_link}<a href={top_songs[0].artist_link}>{top_songs[0].artist}</a>{:else}{top_songs[0].artist}{/if}</div>
<div class="mt-4 text-[13px] text-base-content-muted"><span class="text-xl font-semibold text-base-content">{fmt(top_songs[0].plays, 'num0')}</span> {#if top_songs[0].plays === 1}play{:else}plays{/if} in this period</div>

{#if number_one.error}

<p class="mt-4 text-[13px] text-base-content-muted" role="alert">These figures could not be read.</p>

{:else if number_one.length > 0}

<div class="facts">
<span>Share of plays</span>
<div>{fmt(number_one[0].share, 'pct1')}</div>
<span>Biggest day</span>
<div>{number_one[0].biggest_day_label}{' · '}{fmt(number_one[0].biggest_day_plays, 'num0')} {#if number_one[0].biggest_day_plays === 1}play{:else}plays{/if}</div>
<span>First played</span>
<div>{number_one[0].first_day_label}{#if number_one[0].is_new}{' '}<b class="tag">New to you</b>{/if}</div>
</div>

{/if}

</div>
<div class="number-one-chart">
<div class="text-[13px] text-base-content-muted">This song's plays per {period[0]?.grain}</div>

<BarChart data={number_one_over_time} x=label y=plays yFmt=num0 sort=false showAllXAxisLabels=false chartAreaHeight=150 echartsOptions={{backgroundColor: 'transparent', xAxis: {axisLabel: {alignMinLabel: 'left', alignMaxLabel: 'right'}}, yAxis: {minInterval: 1}}} emptySet=pass emptyMessage="No days in this period." />

</div>
</div>
</Card>

{/if}

{#if period[0]?.kind === 'all'}

<div class="stat-cards">
<Card><BigValue data={totals} value=plays title="Plays" fmt=num0 /></Card>
<Card><BigValue data={totals} value=songs title="Different songs" fmt=num0 /></Card>
<Card><BigValue data={totals} value=artists title="Different artists" fmt=num0 /></Card>
<Card><BigValue data={totals} value=new_songs title="Songs new to me" fmt=num0 /></Card>
<Card><BigValue data={totals} value=sessions title="Sessions" fmt=num0 /></Card>
</div>

{:else}

<div class="stat-cards">
<Card><BigValue data={totals} value=plays title="Plays" fmt=num0 comparison=plays_change comparisonDelta=false comparisonTitle="" /></Card>
<Card><BigValue data={totals} value=songs title="Different songs" fmt=num0 comparison=songs_change comparisonDelta=false comparisonTitle="" /></Card>
<Card><BigValue data={totals} value=artists title="Different artists" fmt=num0 comparison=artists_change comparisonDelta=false comparisonTitle="" /></Card>
<Card><BigValue data={totals} value=new_songs title="Songs new to me" fmt=num0 comparison=new_songs_change comparisonDelta=false comparisonTitle="" /></Card>
<Card><BigValue data={totals} value=sessions title="Sessions" fmt=num0 comparison=sessions_change comparisonDelta=false comparisonTitle="" /></Card>
</div>

{/if}

<Card title="New favourites" note="Songs first played in this period, by their plays in the 14 days from that first play">

{#if new_favourites.error || new_favourite_days.error}

<p class="text-[13px] text-base-content-muted" role="alert">These figures could not be read.</p>

{:else if new_favourites.length > 0}

<Grid cols=5 gapSize=md>
{#each new_favourites as song}
<div class="tile">
<div class="flex items-start gap-3">
<Cover id={song.track_id} name={song.song} linkKind={song.cover_kind} linkId={song.cover_id} image={song.cover_image} size={52} />
<div class="names">
<div class="font-medium"><a href={song.song_link}>{song.song}</a></div>
<div class="second-line">{#if song.artist_link}<a href={song.artist_link}>{song.artist}</a>{:else}{song.artist}{/if}</div>
</div>
<div class="text-xs text-base-content-muted">#{fmt(song.rank, 'num0')}</div>
</div>
<div class="mt-3 text-2xl font-semibold">{fmt(song.plays, 'num0')}</div>
<div class="text-xs text-base-content-muted">{song.plays_label}</div>
<div class="mt-3 flex h-10 items-end gap-0.5">
{#each new_favourite_days.filter((day) => day.track_id === song.track_id) as day}
{#if day.plays === null}
<div class="h-1 flex-1 border border-dashed border-base-300" title={day.title}></div>
{:else}
<div class="mini-bar" style="height: {day.height}%; min-height: 1px" title={day.title}></div>
{/if}
{/each}
</div>
<div class="mt-3 text-xs text-base-content-muted">First played {song.first_day_label}{#if song.still_counting}{' · '}<b class="text-base-content">Still counting</b>{/if}</div>
</div>
{/each}
</Grid>

{:else}

No song first played in this period reached 3 plays in its first 14 days.

{/if}

</Card>

{#if last_year.error}

<Card title="This time last year">

<p class="text-[13px] text-base-content-muted" role="alert">These figures could not be read.</p>

</Card>

{:else if last_year.length > 0}

<div class="last-year">
<Card title="This time last year" note={last_year[0].range_label}>
<div class="three">
{#each last_year as item}
<div class="one">
<Cover id={item.item_id} name={item.name} linkKind={item.cover_kind} linkId={item.cover_id} image={item.cover_image} />
<div class="names">
<div class="two-lines font-medium" title={item.name}>{#if item.name_link}<a href={item.name_link}>{item.name}</a>{:else}{item.name}{/if}</div>
<div class="one-line second-line" title={item.artist}>{item.label}{#if item.artist}{' · '}{#if item.artist_link}<a href={item.artist_link}>{item.artist}</a>{:else}{item.artist}{/if}{/if}</div>
</div>
<div class="flex-none">{fmt(item.plays, 'num0')} {#if item.plays === 1}play{:else}plays{/if}</div>
</div>
{/each}
</div>
</Card>
</div>

{/if}

<div class="grid grid-cols-1 gap-6 lg:grid-cols-3">

<RankedList data={top_songs} title="Top songs" id=track_id name=song link=song_link detail=artist detailLink=artist_link empty="No plays in this period." />

<RankedList data={top_artists} title="Top artists" id=artist_id name=artist link=artist_link empty="No plays in this period." />

{#if playlist_state[0]?.state === 'before'}

<Card title="Top playlists">

<Value data={playlist_state} column=note />

</Card>

{:else}

<RankedList data={top_playlists} title="Top playlists" id=playlist_id name=playlist link=playlist_link detail=owner empty="No plays from a playlist in this period.">

{#if playlist_state[0]?.state === 'partly'}

<div class="list-note"><Value data={playlist_state} column=note /></div>

{/if}

</RankedList>

{/if}

</div>

<Details title="How this is counted">

Every figure counts plays in New Zealand days, and a skipped or a short play is not one.

New favourites are the songs first played in this period, ranked by their plays in the 14 days from that first play. A song needs 3 plays to make the list.

The most played song's share is out of every play in the period. When two of its days tie, its biggest day is the earlier one.

An artist's plays are the plays of the songs they are the primary artist of. A featured artist gets no play for the feature.

An artist's cover is the cover of one of their albums: the warehouse holds no photo of an artist.

</Details>

</div>

</Settled>
