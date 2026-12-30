---
title: Overview
---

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
select distinct
    year_month,
    month_label
from backtrack.days
order by year_month desc
```

```sql period
with edges as (
    select
        min(day_number) as first_number,
        max(day_number) as last_number
    from backtrack.days
),

last_day as (
    select
        days.year_before_number,
        days.two_years_before_number
    from backtrack.days as days
    inner join edges
        on days.day_number = edges.last_number
),

-- The month before a calendar month is the whole of it, from its first day to its last,
-- as the warehouse worked them out: not the days of it the warehouse happens to hold.
month_picked as (
    select
        min(day_number) as start_number,
        max(day_number) as end_number,
        min(month_before_start_number) as before_start_number,
        min(month_before_end_number) as before_end_number,
        min(month_before_label) as before_label
    from backtrack.days
    where year_month = '${inputs.month.value}'
),

-- A custom range's two ends are typed, and compared with each day as text. A month or a
-- year in place of a day is all of it ('~' sorts after every digit), and an empty box is
-- the first or the last day. Each box takes those four forms only: nothing, YYYY, YYYY-MM
-- or YYYY-MM-DD, with a month from 01 to 12 and a day from 01 to 31. Anything else picks
-- no days: as text, a day half typed such as '2026-12-5' would sort after every day of
-- its month and pick them all, and so would month 13 after every day of its year. A day
-- its month does not have, such as '2026-02-31', is well formed and is compared as text
-- like any day. The digits are written out, so the pattern has no curly bracket for the
-- page's own markup to read.
custom_typed as (
    select
        '${inputs.custom_from}' as from_text,
        '${inputs.custom_to}' as to_text
),

custom_picked as (
    select
        min(days.day_number) as start_number,
        max(days.day_number) as end_number
    from backtrack.days as days
    cross join custom_typed
    where
        regexp_matches(
            custom_typed.from_text,
            '^([0-9][0-9][0-9][0-9](-(0[1-9]|1[0-2])(-(0[1-9]|[12][0-9]|3[01]))?)?)?$'
        )
        and regexp_matches(
            custom_typed.to_text,
            '^([0-9][0-9][0-9][0-9](-(0[1-9]|1[0-2])(-(0[1-9]|[12][0-9]|3[01]))?)?)?$'
        )
        and days.day >= custom_typed.from_text
        and (custom_typed.to_text = '' or days.day <= custom_typed.to_text || '~')
),

numbers as (
    select
        case '${inputs.period}'
            when '7d' then edges.last_number - 6
            when '30d' then edges.last_number - 29
            when '12m' then last_day.year_before_number + 1
            when 'month' then month_picked.start_number
            when 'custom' then custom_picked.start_number
            else edges.first_number
        end as start_number,
        case '${inputs.period}'
            when 'month' then month_picked.end_number
            when 'custom' then custom_picked.end_number
            else edges.last_number
        end as end_number,
        case '${inputs.period}'
            when '7d' then edges.last_number - 13
            when '30d' then edges.last_number - 59
            when '12m' then last_day.two_years_before_number + 1
            when 'month' then month_picked.before_start_number
            when 'custom' then 2 * custom_picked.start_number - custom_picked.end_number - 1
        end as previous_start_number,
        case '${inputs.period}'
            when '7d' then edges.last_number - 7
            when '30d' then edges.last_number - 30
            when '12m' then last_day.year_before_number
            when 'month' then month_picked.before_end_number
            when 'custom' then custom_picked.start_number - 1
        end as previous_end_number,
        case '${inputs.period}'
            when '7d' then 'the 7 days before'
            when '30d' then 'the 30 days before'
            when '12m' then 'the 12 months before'
            when 'month' then month_picked.before_label
            when 'custom' then
                case
                    when custom_picked.end_number = custom_picked.start_number then 'the day before'
                    else
                        'the '
                        || format(
                            '{:,}',
                            cast(
                                custom_picked.end_number - custom_picked.start_number + 1
                                as integer
                            )
                        )
                        || ' days before'
                end
        end as compared_with
    from edges
    cross join last_day
    cross join month_picked
    cross join custom_picked
),

marked as (
    select
        days.day,
        days.day_label,
        days.day_number,
        numbers.compared_with,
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

-- A period is compared only with a whole period before it: every day of the days before
-- must be in the warehouse. Seven days against the three the warehouse happens to hold
-- would show as a rise.
found as (
    select
        min(day) filter (where in_period) as start_day,
        max(day) filter (where in_period) as end_day,
        cast(count(*) filter (where in_period) as integer) as days,
        coalesce(
            arg_min(day_label, day_number) filter (where in_period)
            || ' to '
            || arg_max(day_label, day_number) filter (where in_period),
            'no days'
        ) as range_label,
        min(day) filter (where in_previous) as previous_start_day,
        max(day) filter (where in_previous) as previous_end_day,
        coalesce(count(*) filter (where in_previous) = min(previous_length), false)
            as has_comparison,
        min(compared_with) as compared_with
    from marked
)

select
    '${inputs.period}' as period,
    start_day,
    end_day,
    days,
    range_label,
    case when has_comparison then previous_start_day end as previous_start_day,
    case when has_comparison then previous_end_day end as previous_end_day,
    has_comparison,
    case when has_comparison then compared_with end as compared_with
from found
```

```sql totals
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
    cross join ${period} as period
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
    where first_14_days.plays >= 8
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
-- The cover is joined to the ten rows once they are counted and ranked, here and in the two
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
    limit 10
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
    limit 10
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
    limit 10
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

```sql plays_over_time
with buckets as (
    select
        days.day,
        case '${inputs.grain}'
            when 'week' then days.week_start
            when 'month' then days.year_month
            else days.day
        end as bucket,
        case '${inputs.grain}'
            when 'week' then days.week_label
            when 'month' then days.month_label
            else days.day_label
        end as label
    from backtrack.days as days
    cross join ${period} as period
    where days.day between period.start_day and period.end_day
),

plays_per_day as (
    select
        date_nz,
        count(*) as plays
    from backtrack.plays
    where is_counted
    group by date_nz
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

{#if build_warning[0]?.failed > 0}

<Alert status=warning>

⚠ The last dbt build failed: <Value data={build_warning} column=what_failed /> What this page shows may be wrong or out of date. [Data health](/data-health/) names what failed.

</Alert>

{/if}

<ButtonGroup name=period title="Period">
    <ButtonGroupItem valueLabel="Last 7 days" value="7d" />
    <ButtonGroupItem valueLabel="Last 30 days" value="30d" default />
    <ButtonGroupItem valueLabel="A month" value="month" />
    <ButtonGroupItem valueLabel="Last 12 months" value="12m" />
    <ButtonGroupItem valueLabel="All time" value="all" />
    <ButtonGroupItem valueLabel="Custom range" value="custom" />
</ButtonGroup>

<div style="display: {inputs.period === 'month' ? 'contents' : 'none'}">
<Dropdown name=month title="Month" data={months} value=year_month label=month_label order="year_month desc" />
</div>

<div style="display: {inputs.period === 'custom' ? 'contents' : 'none'}">
<TextInput name=custom_from title="From" placeholder="2026-12-25" defaultValue="" />
<TextInput name=custom_to title="To" placeholder="2026-12-25" defaultValue="" />
</div>

{#if inputs.period === 'custom'}

Type each end as a day, like 2026-12-25. A month (2026-12) or a year (2026) stands for all of it, and an empty box is the first or the last day. Anything else, such as a day half typed, picks no days.

{/if}

<ButtonGroup name=grain title="Group by">
    <ButtonGroupItem valueLabel="Days" value="day" default />
    <ButtonGroupItem valueLabel="Weeks" value="week" />
    <ButtonGroupItem valueLabel="Months" value="month" />
</ButtonGroup>

Showing **<Value data={period} column=range_label />**

<div class="flex flex-col gap-6">

{#if !top_songs.error && !(top_songs.dataLoaded && top_songs.lengthLoaded)}

<Card>
<div class="waiting"></div>
</Card>

{:else if !top_songs.error && top_songs.length > 0}

<Card>
<div class="flex flex-wrap items-center gap-6">
<Cover id={top_songs[0].track_id} name={top_songs[0].song} linkKind={top_songs[0].cover_kind} linkId={top_songs[0].cover_id} image={top_songs[0].cover_image} size={200} />
<div class="number-one">
<div class="text-[13px] text-base-content-muted">Most played song</div>
<div class="mt-1 text-3xl font-semibold leading-tight"><a href={top_songs[0].song_link}>{top_songs[0].song}</a></div>
<div class="mt-1 text-base">{#if top_songs[0].artist_link}<a href={top_songs[0].artist_link}>{top_songs[0].artist}</a>{:else}{top_songs[0].artist}{/if}</div>
<div class="mt-4 text-[13px] text-base-content-muted"><span class="text-xl font-semibold text-base-content">{fmt(top_songs[0].plays, 'num0')}</span> {#if top_songs[0].plays === 1}play{:else}plays{/if} in this period</div>
</div>
</div>
</Card>

{/if}

{#if inputs.period === 'all'}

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

{:else if !(new_favourites.dataLoaded && new_favourites.lengthLoaded && new_favourite_days.dataLoaded)}

<div class="waiting"></div>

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

No song first played in this period reached 8 plays in its first 14 days.

{/if}

</Card>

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

<Card title="Plays over time" note="Plays per {inputs.grain}">

<BarChart data={plays_over_time} x=label y=plays yFmt=num0 sort=false showAllXAxisLabels=false yAxisTitle="Plays" echartsOptions={{backgroundColor: 'transparent', yAxis: {minInterval: 1, nameTextStyle: {backgroundColor: 'transparent'}}}} emptySet=pass emptyMessage="No days in this period." />

</Card>

<Card title="Listening clock" note="Plays by weekday and hour, New Zealand time">

<Heatmap data={listening_clock} x=hour y=weekday value=plays valueFmt=num0 valueLabels=false echartsOptions={{backgroundColor: 'transparent'}} emptySet=pass emptyMessage="No plays in this period." />

</Card>

<Details title="How this is counted">

Every figure counts plays in New Zealand days, and a skipped or a short play is not one.

New favourites are the songs first played in this period, ranked by their plays in the 14 days from that first play. A song needs 8 plays to make the list.

An artist's plays are the plays of the songs they are the primary artist of. A featured artist gets no play for the feature.

An artist's cover is the cover of one of their albums: the warehouse holds no photo of an artist.

</Details>

</div>
