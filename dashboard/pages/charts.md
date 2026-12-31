---
title: Charts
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

```sql first_sync
-- The first sync day: the day of the first play that says where it was started from, as
-- the playlist_state query above has it. Only the sync records which playlist a play came
-- from, so no playlist figure counts a day before it. No such play gives a row of nulls.
with first_sync as (
    select min(date_nz) as first_day
    from backtrack.plays
    where context_type is not null
)

select
    first_sync.first_day,
    days.day_label as first_day_label
from first_sync
left join backtrack.days as days
    on first_sync.first_day = days.day
```

```sql item_plays
-- Every counted play, under what it counts for on the tab picked: its song, its song's
-- primary artist, its song's album or the playlist it was started from. A play with none
-- of that kind, such as a song with no artist yet, has no item: it is in no row of the
-- tab, and still counts in what a share is out of.
--
-- All four kinds are named in the one query, whichever tab is picked, so a column that is
-- not there fails the build behind every tab and not only on the tab that reads it.
--
-- It names its tab, as items and notes do. Every query of the tab holds the text of one of
-- them, so components/Settled.svelte can tell the rows of this tab from those of the last.
select
    '${inputs.tab}' as tab,
    date_nz,
    case '${inputs.tab}'
        when 'songs' then track_id
        when 'artists' then artist_id
        when 'albums' then album_id
        when 'playlists' then playlist_id
    end as item_id
from backtrack.plays
where is_counted
```

```sql items
-- Every item of the tab picked, with the name its row shows, the line beside the name and
-- its cover.
--
-- A song's cover is its album's, and an album's and a playlist's are their own. The
-- warehouse holds no artist photo, so an artist's row shows an album's cover: of the
-- albums that have an image and that the artist is the primary artist of, the one with
-- the most counted plays of the artist's songs in the whole warehouse, whatever period
-- is picked. An artist with no such album, whose songs are only on other artists' albums
-- such as a compilation, gets the most played of those. A tie goes to the album name that
-- sorts first.
with artist_albums as (
    select
        plays.artist_id,
        plays.album_id,
        row_number() over (
            partition by plays.artist_id
            order by
                coalesce(albums.artist_id = plays.artist_id, false) desc,
                count(*) desc,
                albums.album_name,
                plays.album_id
        ) as place
    from backtrack.plays as plays
    inner join backtrack.albums as albums
        on plays.album_id = albums.album_id
    where
        '${inputs.tab}' = 'artists'
        and plays.is_counted
        and plays.artist_id is not null
        and albums.image_url != ''
    group by
        plays.artist_id,
        plays.album_id,
        albums.album_name,
        albums.artist_id
),

-- The artists who have a page of their own: each one who is the primary artist of a song
-- with a counted play, which is the artist page's own rule. An album's artist need not be
-- one: the "Various Artists" of a compilation is the primary artist of no song.
artists_with_a_page as (
    select distinct plays.artist_id
    from backtrack.plays as plays
    where
        plays.is_counted
        and plays.artist_id is not null
),

-- A song, an artist and a playlist each have a page of their own, and an album has none.
-- name_link is the address of the row's own page and detail_link that of the artist beside
-- a song or an album: each is made from the ID, written so that an address can hold it,
-- and never from a name. Where there is no page or no ID there is no address: an album's
-- name, a playlist's owner, a song or an album with no artist yet, and an album whose
-- artist has no page. Every row a tab shows has a counted play, so a song, its own artist
-- and a playlist always have their page.
--
-- The name here is the one the rows are put in order by. What a row shows is "(no name)"
-- where that name is missing or empty, so a link always has a word to click.
described as (
    select distinct
        plays.track_id as item_id,
        coalesce(plays.track_name, '(no name)') as name,
        case
            when plays.artist_id is null then '(no artist yet)'
            else coalesce(nullif(plays.artist_name, ''), '(no name)')
        end as detail,
        '/song/?id=' || url_encode(plays.track_id) as name_link,
        '/artist/?id=' || url_encode(plays.artist_id) as detail_link,
        'album' as link_kind,
        plays.album_id as link_id
    from backtrack.plays as plays
    where '${inputs.tab}' = 'songs'
    union all
    select distinct
        plays.artist_id as item_id,
        plays.artist_name as name,
        '' as detail,
        '/artist/?id=' || url_encode(plays.artist_id) as name_link,
        null as detail_link,
        'album' as link_kind,
        artist_albums.album_id as link_id
    from backtrack.plays as plays
    left join artist_albums
        on plays.artist_id = artist_albums.artist_id
        and artist_albums.place = 1
    where
        '${inputs.tab}' = 'artists'
        and plays.artist_id is not null
    union all
    select
        albums.album_id as item_id,
        albums.album_name as name,
        case
            when albums.artist_id is null then ''
            else coalesce(nullif(albums.artist_name, ''), '(no name)')
        end as detail,
        null as name_link,
        '/artist/?id=' || url_encode(artists_with_a_page.artist_id) as detail_link,
        'album' as link_kind,
        albums.album_id as link_id
    from backtrack.albums as albums
    left join artists_with_a_page
        on albums.artist_id = artists_with_a_page.artist_id
    where
        '${inputs.tab}' = 'albums'
        and albums.album_id is not null
    union all
    select
        playlists.playlist_id as item_id,
        playlists.playlist_name as name,
        coalesce(playlists.owner_name, '') as detail,
        '/playlist/?id=' || url_encode(playlists.playlist_id) as name_link,
        null as detail_link,
        'playlist' as link_kind,
        playlists.playlist_id as link_id
    from backtrack.playlists as playlists
    where
        '${inputs.tab}' = 'playlists'
        and playlists.playlist_id is not null
),

-- The address of each image the warehouse holds: an album or a playlist with none is not
-- in the list.
images as (
    select
        'album' as link_kind,
        album_id as link_id,
        image_url
    from backtrack.albums
    where image_url != ''
    union all
    select
        'playlist' as link_kind,
        playlist_id as link_id,
        image_url
    from backtrack.playlists
    where image_url != ''
),

-- The cover is the one piece of markup this page writes: a square that shows the image
-- and opens its album or playlist on Spotify. Only the image's address and the ID in the
-- link go into it, never a name.
--
-- The ID has the five characters that mean something in markup written out as entities,
-- so it cannot end the attribute it is put in. The address sits in a style, inside
-- url('…'), so it is read twice: as an attribute and then as a style. Its & is written as
-- an entity. Every character that could end the address there, or that a style reads as
-- something else (both quotes, the angle and round brackets, the backslash, a space, a
-- tab and the three line breaks), is written as its percent code, which an address may
-- hold in place of the character. The backslash and the breaks are named by number, as
-- chr() takes them.
pictured as (
    select
        described.item_id,
        described.name,
        described.detail,
        described.name_link,
        described.detail_link,
        described.link_kind,
        replace(replace(replace(replace(replace(
            described.link_id,
            '&', '&amp;'), '<', '&lt;'), '>', '&gt;'), '"', '&quot;'), '''', '&#39;'
        ) as link_id,
        replace(replace(replace(replace(replace(replace(replace(replace(replace(
            replace(replace(replace(replace(
                images.image_url,
                '&', '&amp;'), '"', '%22'), '''', '%27'), '<', '%3C'),
            '>', '%3E'), chr(92), '%5C'), '(', '%28'), ')', '%29'), ' ', '%20'),
            chr(9), '%09'), chr(10), '%0A'), chr(12), '%0C'), chr(13), '%0D'
        ) as image_url
    from described
    left join images
        on described.link_kind = images.link_kind
        and described.link_id = images.link_id
)

-- The image is the background of a 40 pixel square, with nothing over it: "contain" scales
-- it to fit the square whole, so it is never cropped, and it is drawn once, in the middle.
-- An item with no image gets the plain grey square and no link.
--
-- The cover is a background and not an image element so that an address that does not
-- load leaves that same grey square, in any browser. A background that fails is not
-- drawn. An image element that fails is: Chrome draws a box with a broken-image icon when
-- it has a size, and WebKit a question-mark icon whatever its size. A playlist's address
-- stops working within a day, so this is how most playlist covers end up.
--
-- The link holds no text, so its title and its label say what it is.
select
    '${inputs.tab}' as tab,
    item_id,
    name,
    detail,
    name_link,
    detail_link,
    case
        when image_url is null then
            '<span title="No cover" style="display: block; width: 40px; height: 40px; background: rgba(128, 128, 128, 0.25)"></span>'
        else
            '<a href="https://open.spotify.com/' || link_kind || '/' || link_id || '" target="_blank" rel="noopener noreferrer" title="Open on Spotify" aria-label="Cover: open on Spotify" style="display: block; width: 40px; height: 40px; background: rgba(128, 128, 128, 0.25) url(''' || image_url || ''') center / contain no-repeat"></a>'
    end as cover
from pictured
```

```sql ranking
-- Every item of the tab picked that has a counted play in the period, most played first.
-- The table shows the first 15; the rest are ranked too, so an item's move can be told
-- from a rank outside the top 15, and so the shares can be added up.
with bounds as (
    select
        period.start_day,
        period.end_day,
        period.previous_start_day,
        period.previous_end_day,
        -- A playlist's share is out of the counted plays since the first sync day: no
        -- older play says which playlist it came from.
        case
            when '${inputs.tab}' = 'playlists' and first_sync.first_day > period.start_day
                then first_sync.first_day
            else period.start_day
        end as share_start_day,
        -- Ranks are compared with a whole period before only, and on the Playlists tab
        -- only when that period has no day before the first sync day.
        period.has_comparison
        and (
            '${inputs.tab}' != 'playlists'
            or coalesce(period.previous_start_day >= first_sync.first_day, false)
        ) as is_compared
    from ${period} as period
    cross join ${first_sync} as first_sync
),

item_plays as (
    select
        date_nz,
        item_id
    from ${item_plays}
),

counted as (
    select
        item_plays.item_id,
        count(*) as plays
    from item_plays
    cross join bounds
    where
        item_plays.item_id is not null
        and item_plays.date_nz between bounds.start_day and bounds.end_day
    group by item_plays.item_id
),

counted_before as (
    select
        item_plays.item_id,
        count(*) as plays
    from item_plays
    cross join bounds
    where
        bounds.is_compared
        and item_plays.item_id is not null
        and item_plays.date_nz between bounds.previous_start_day and bounds.previous_end_day
    group by item_plays.item_id
),

-- What a share is out of: every counted play of the period, with an item of this kind or
-- without. It is counted from the play rows alone and never through a list of names.
total as (
    select count(*) as plays
    from item_plays
    cross join bounds
    where item_plays.date_nz between bounds.share_start_day and bounds.end_day
),

names as (
    select
        item_id,
        name,
        detail,
        name_link,
        detail_link
    from ${items}
),

-- The plays are counted before any name is joined, and each item has one name at most, so
-- no play is dropped or repeated. A tie goes to the name that sorts first, then to the ID.
-- An empty name is shown as a missing one is, and sorts as itself.
ranked as (
    select
        counted.item_id,
        coalesce(nullif(names.name, ''), '(no name)') as name,
        coalesce(names.detail, '') as detail,
        names.name_link,
        names.detail_link,
        counted.plays,
        row_number() over (
            order by
                counted.plays desc,
                coalesce(names.name, '(no name)'),
                counted.item_id
        ) as rank
    from counted
    left join names
        on counted.item_id = names.item_id
),

ranked_before as (
    select
        counted_before.item_id,
        row_number() over (
            order by
                counted_before.plays desc,
                coalesce(names.name, '(no name)'),
                counted_before.item_id
        ) as rank
    from counted_before
    left join names
        on counted_before.item_id = names.item_id
)

-- A move is an arrow with the number of places, or a word: never a colour alone. NEW is
-- an item with no counted play in the period before.
select
    cast(ranked.rank as integer) as rank,
    ranked.item_id,
    ranked.name,
    ranked.detail,
    ranked.name_link,
    ranked.detail_link,
    cast(ranked.plays as integer) as plays,
    ranked.plays / nullif(total.plays, 0) as share,
    case
        when not bounds.is_compared then ''
        when ranked_before.rank is null then 'NEW'
        when ranked_before.rank > ranked.rank then
            '▲ ' || format('{:,}', cast(ranked_before.rank - ranked.rank as integer))
        when ranked_before.rank < ranked.rank then
            '▼ ' || format('{:,}', cast(ranked.rank - ranked_before.rank as integer))
        else 'Same'
    end as moved
from ranked
cross join bounds
cross join total
left join ranked_before
    on ranked.item_id = ranked_before.item_id
order by ranked.rank
```

```sql top
-- The table: the first 15 of the ranking, each with its cover and its trend.
with top as (
    select
        rank,
        item_id,
        name,
        detail,
        name_link,
        detail_link,
        plays,
        share,
        moved
    from ${ranking}
    where rank <= 15
),

-- The trend is the period cut into 12 parts, as equal as whole days allow, or one part
-- per day when the period is shorter than 12 days. Evidence's table draws a small line
-- only along dates, so each part is handed a made-up one. Nothing is read from these 12
-- dates and none is shown: they put the parts in order and nothing else.
--
-- On the Playlists tab the parts are cut from the first sync day on when the period starts
-- before it, since no playlist figure counts an earlier day. Cut over the whole period, a
-- history of years with a sync of weeks would have every figure in its last part, and a
-- line of one figure is not drawn.
parts as (
    select
        part,
        made_up_day
    from (
        values
        (1, date '2000-01-01'), (2, date '2000-01-02'), (3, date '2000-01-03'),
        (4, date '2000-01-04'), (5, date '2000-01-05'), (6, date '2000-01-06'),
        (7, date '2000-01-07'), (8, date '2000-01-08'), (9, date '2000-01-09'),
        (10, date '2000-01-10'), (11, date '2000-01-11'), (12, date '2000-01-12')
    ) as parts (part, made_up_day)
),

period_days as (
    select
        days.day,
        days.day_number - min(days.day_number) over () as day_index,
        count(*) over () as days_in_period
    from backtrack.days as days
    cross join ${period} as period
    cross join ${first_sync} as first_sync
    where
        days.day between period.start_day and period.end_day
        and ('${inputs.tab}' != 'playlists' or days.day >= first_sync.first_day)
),

day_parts as (
    select
        day,
        floor(day_index * least(12, days_in_period) / days_in_period) + 1 as part
    from period_days
),

part_count as (
    select max(part) as parts
    from day_parts
),

part_plays as (
    select
        item_plays.item_id,
        day_parts.part,
        count(*) as plays
    from ${item_plays} as item_plays
    inner join top
        on item_plays.item_id = top.item_id
    inner join day_parts
        on item_plays.date_nz = day_parts.day
    group by
        item_plays.item_id,
        day_parts.part
),

-- Every part is in every row's trend, with 0 where the item had no play.
trends as (
    select
        top.item_id,
        list(
            {'part': parts.made_up_day, 'plays': cast(coalesce(part_plays.plays, 0) as integer)}
            order by parts.part
        ) as trend
    from top
    cross join parts
    cross join part_count
    left join part_plays
        on top.item_id = part_plays.item_id
        and parts.part = part_plays.part
    where parts.part <= part_count.parts
    group by top.item_id
)

select
    top.rank,
    top.moved,
    coalesce(items.cover, '') as cover,
    top.name,
    top.detail,
    top.name_link,
    top.detail_link,
    top.plays,
    top.share,
    trends.trend
from top
left join trends
    on top.item_id = trends.item_id
left join ${items} as items
    on top.item_id = items.item_id
order by top.rank
```

```sql notes
-- The sentences under the cards: what the tab counts, what a move is compared with, what
-- a share is out of, and what the number ones are. Always one row. It names its tab too: the
-- cards read it from here, so the last tab's rows never stand under the next one's name.
select
    '${inputs.tab}' as tab,
    case '${inputs.tab}'
        when 'songs' then 'A song''s plays are its counted plays in the period.'
        when 'artists' then
            'An artist''s plays are the plays of the songs they are the primary artist of. '
            || 'A featured artist gets no play for the feature, and a song with no artist '
            || 'yet is in no row.'
        when 'albums' then
            'An album''s plays are the plays of the songs on it. A song with no album yet '
            || 'is in no row.'
        else 'A playlist''s plays are the plays started from it.'
    end as rule,
    case
        when period.kind = 'all' then
            'All time has no period before it, so no row is compared with an earlier rank.'
        when not period.has_comparison then
            'No whole period before this one, so no row shows how far it moved.'
        when
            '${inputs.tab}' = 'playlists'
            and not coalesce(period.previous_start_day >= first_sync.first_day, false)
            then
            'No whole period before this one since the first play that says where it was '
            || 'started from, so no row shows how far it moved.'
        else
            'Moved is each row''s rank against its rank in '
            || period.compared_with
            || ': ▲ up, ▼ down, Same, or NEW when it had no counted play then.'
    end as moves,
    case
        when '${inputs.tab}' = 'playlists' and first_sync.first_day > period.start_day then
            'Share is each playlist''s part of the period''s counted plays since '
            || first_sync.first_day_label
            || ', from a playlist or not.'
        when '${inputs.tab}' = 'playlists' then
            'Share is each playlist''s part of all the period''s counted plays, from a '
            || 'playlist or not.'
        else 'Share is each row''s part of all the period''s counted plays.'
    end as share,
    case '${inputs.tab}'
        when 'songs' then
            'The most played song of each New Zealand month, whichever period is picked.'
        when 'artists' then
            'The most played artist of each New Zealand month, whichever period is picked.'
        when 'albums' then
            'The most played album of each New Zealand month, whichever period is picked.'
        else
            'The most played playlist of each New Zealand month, whichever period is '
            || 'picked. '
            || coalesce(
                'The months start with the first play that says where it was started from, on '
                || first_sync.first_day_label
                || '.',
                'No play here says where it was started from, so no month has a number one yet.'
            )
    end as months
from ${period} as period
cross join ${first_sync} as first_sync
```

```sql top_over_time
-- The table's first four rows across the period, one line each, by day or by month.
-- Every bucket of the period is there for every line, with 0 where it had no play.
with top_four as (
    select
        rank,
        item_id,
        name
    from ${ranking}
    where rank <= 4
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
        item_plays.item_id,
        item_plays.date_nz,
        count(*) as plays
    from ${item_plays} as item_plays
    inner join top_four
        on item_plays.item_id = top_four.item_id
    group by
        item_plays.item_id,
        item_plays.date_nz
),

points as (
    select
        top_four.rank,
        top_four.name,
        buckets.bucket,
        buckets.label,
        max(buckets.day) as last_day,
        coalesce(sum(plays_per_day.plays), 0) as plays
    from top_four
    cross join buckets
    left join plays_per_day
        on top_four.item_id = plays_per_day.item_id
        and buckets.day = plays_per_day.date_nz
    group by
        top_four.rank,
        top_four.name,
        buckets.bucket,
        buckets.label
)

-- A line is named by its rank and its name: two items can share a name, and the rank
-- keeps them two lines. On the Playlists tab a bucket that ends before the first sync day
-- has no figure at all, so the line has no point there: not a 0, which would say the
-- playlist was not played.
select
    points.rank,
    '#' || points.rank || ' ' || points.name as line,
    points.bucket,
    points.label,
    case
        when '${inputs.tab}' = 'playlists' and points.last_day < first_sync.first_day then null
        else cast(points.plays as integer)
    end as plays
from points
cross join ${first_sync} as first_sync
order by
    points.rank,
    points.bucket
```

```sql number_ones
-- The most played item of each New Zealand month, newest first. It does not read the
-- period filter.
with play_edges as (
    select
        min(date_nz) as first_day,
        max(date_nz) as last_day
    from backtrack.plays
),

-- The months run from the first play's to the last play's. On the Playlists tab they
-- start at the month of the first sync day: no older play says which playlist it came
-- from.
edges as (
    select
        case '${inputs.tab}'
            when 'playlists' then first_sync.first_day
            else play_edges.first_day
        end as first_day,
        play_edges.last_day
    from play_edges
    cross join ${first_sync} as first_sync
),

-- A month is the warehouse's own: the year_month of each of its days, never worked out
-- here from a day's text.
months as (
    select
        days.year_month,
        days.month_label
    from backtrack.days as days
    cross join edges
    group by
        days.year_month,
        days.month_label,
        edges.first_day,
        edges.last_day
    having
        max(days.day) >= edges.first_day
        and min(days.day) <= edges.last_day
),

item_plays as (
    select
        date_nz,
        item_id
    from ${item_plays}
),

-- Each month's counted plays of any kind: they tell a month with no counted play from a
-- month whose plays have no item of this kind.
month_totals as (
    select
        days.year_month,
        count(*) as plays
    from item_plays
    inner join backtrack.days as days
        on item_plays.date_nz = days.day
    group by days.year_month
),

-- The songs' number ones are dbt's: the rows mart_monthly_top ranked first, which are
-- several when songs tie. The other three kinds are counted here from the play rows.
month_counts as (
    select
        monthly_top.year_month,
        monthly_top.track_id as item_id,
        monthly_top.plays
    from backtrack.monthly_top as monthly_top
    where
        '${inputs.tab}' = 'songs'
        and monthly_top.track_id is not null
    union all
    select
        days.year_month,
        item_plays.item_id,
        count(*) as plays
    from item_plays
    inner join backtrack.days as days
        on item_plays.date_nz = days.day
    where
        '${inputs.tab}' != 'songs'
        and item_plays.item_id is not null
    group by
        days.year_month,
        item_plays.item_id
),

items as (
    select
        item_id,
        name,
        detail,
        name_link,
        detail_link,
        cover
    from ${items}
),

-- A tie goes to the name that sorts first, then to the ID.
placed as (
    select
        month_counts.year_month,
        month_counts.item_id,
        month_counts.plays,
        row_number() over (
            partition by month_counts.year_month
            order by
                month_counts.plays desc,
                coalesce(items.name, '(no name)'),
                month_counts.item_id
        ) as place
    from month_counts
    left join items
        on month_counts.item_id = items.item_id
)

select
    months.year_month,
    months.month_label,
    coalesce(items.cover, '') as cover,
    case
        when placed.item_id is not null then coalesce(nullif(items.name, ''), '(no name)')
        when month_totals.plays is null then 'No counted play this month'
        else
            case '${inputs.tab}'
                when 'artists' then 'No counted play this month has an artist yet'
                when 'albums' then 'No counted play this month has an album yet'
                when 'playlists' then 'No counted play this month came from a playlist'
                else 'No counted play this month'
            end
    end as name,
    coalesce(items.detail, '') as detail,
    items.name_link,
    items.detail_link,
    cast(placed.plays as integer) as plays
from months
left join placed
    on months.year_month = placed.year_month
    and placed.place = 1
left join items
    on placed.item_id = items.item_id
left join month_totals
    on months.year_month = month_totals.year_month
order by months.year_month desc
```

{#if build_warning[0]?.failed > 0}

<Alert status=warning>

⚠ The last dbt build failed: <Value data={build_warning} column=what_failed /> What this page shows may be wrong or out of date. [Data health](/data-health/) names what failed.

</Alert>

{/if}

<PeriodFilter {months} {period} />

<ButtonGroup name=tab display=tabs>
    <ButtonGroupItem valueLabel="Songs" value="songs" default />
    <ButtonGroupItem valueLabel="Artists" value="artists" />
    <ButtonGroupItem valueLabel="Albums" value="albums" />
    <ButtonGroupItem valueLabel="Playlists" value="playlists" />
</ButtonGroup>

<Settled queries={{period, playlist_state, top, notes, top_over_time}} tab={inputs.tab} let:period let:playlist_state let:top let:notes let:top_over_time>

Every figure counts plays in New Zealand days, and a skipped or a short play is not one. Showing **<Value data={period} column=range_label />**{#if period[0]?.has_comparison}{' · '}compared with <Value data={period} column=compared_with />{/if}

{#if notes[0]?.tab === 'playlists' && playlist_state[0]?.state === 'before'}

<Value data={playlist_state} column=note />

{:else}

## Top 15

<Value data={notes} column=rule />

{#key notes[0]?.tab}
<DataTable data={top} rows=15 downloadable=false sortable=false emptySet=pass emptyMessage="No {notes[0]?.tab} to rank in this period.">
    <Column id=rank title="#" align=left fmt=num0 />
    <Column id=moved title="Moved" />
    <Column id=cover title="Cover" contentType=html />
{#if notes[0]?.tab === 'albums'}
    <Column id=name title="Name" wrap=true />
{:else}
    <Column id=name_link title="Name" contentType=link linkLabel=name wrap=true />
{/if}
{#if notes[0]?.tab === 'songs' || notes[0]?.tab === 'albums'}
    <Column id=detail_link title="By" contentType=link linkLabel=detail wrap=true />
{:else}
    <Column id=detail title="By" wrap=true />
{/if}
    <Column id=plays title="Plays" fmt=num0 />
    <Column id=share title="Share" fmt=pct1 />
    <Column id=trend title="Trend" contentType=sparkline sparkX=part sparkY=plays />
</DataTable>
{/key}

<Value data={notes} column=moves /> <Value data={notes} column=share />

{#if notes[0]?.tab === 'playlists' && playlist_state[0]?.state === 'partly'}

<Value data={playlist_state} column=note />

{/if}

## The top 4 over time

<Chart data={top_over_time} x=label y=plays yFmt=num0 series=line sort=false legend=true showAllXAxisLabels=false chartType="Line Chart" title="The top 4 {notes[0]?.tab}, plays per {period[0]?.grain}" yAxisTitle="Plays" echartsOptions={{tooltip: {formatter: null}, xAxis: {axisLabel: {alignMinLabel: 'left', alignMaxLabel: 'right'}}, yAxis: {minInterval: 1}}} emptySet=pass emptyMessage="No {notes[0]?.tab} to draw in this period.">
    <Line markers=true />
</Chart>

{/if}

## The number one of every month

<Value data={notes} column=months />

{#key inputs.tab}
<DataTable data={number_ones} rows=12 downloadable=false sortable=false emptySet=pass emptyMessage="No month has a number one yet.">
    <Column id=month_label title="Month" />
    <Column id=cover title="Cover" contentType=html />
{#if inputs.tab === 'albums'}
    <Column id=name title="Name" wrap=true />
{:else}
    <Column id=name_link title="Name" contentType=link linkLabel=name wrap=true />
{/if}
{#if inputs.tab === 'songs' || inputs.tab === 'albums'}
    <Column id=detail_link title="By" contentType=link linkLabel=detail wrap=true />
{:else}
    <Column id=detail title="By" wrap=true />
{/if}
    <Column id=plays title="Plays" fmt=num0 />
</DataTable>
{/key}

</Settled>
