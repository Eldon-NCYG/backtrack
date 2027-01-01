---
title: Song
sidebar_link: false
---

<script>
	import { idAt } from '$lib/item.js';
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

```sql asked
-- Which song the address asks for: the one place this page reads its address, and the one
-- piece of JavaScript in its queries. Every other query reads this one.
--
-- The stamp is empty until the page has read its address: while the site is built, and in
-- the browser until the page is up. After that it is what components/item.js gives: 'id='
-- and the ID in the address, which is nothing when the address names no song. Every query
-- that shows the song holds this text, so components/Settled.svelte can tell the rows of this
-- address from the rows of the last one.
select
    '${_mounted ? idAt($page) : ''}' as stamp
```

```sql songs
-- Every song with a counted play, most played first: the list to pick from, and each
-- song's rank and share of all counted plays.
--
-- The plays are counted before the names are joined, and each song has one name, one
-- album and one primary artist at most, so no play is dropped or repeated. A tie goes to
-- the name that sorts first, then to the ID, as on the Charts page, so a rank here is the
-- rank there for all time.
--
-- A name that is empty shows as one that is missing does.
with counted as (
    select
        track_id,
        count(*) as plays
    from backtrack.plays
    where is_counted
    group by track_id
),

described as (
    select distinct
        track_id,
        track_name,
        album_id,
        artist_id,
        artist_name
    from backtrack.plays
),

total as (
    select count(*) as plays
    from backtrack.plays
    where is_counted
)

select
    counted.track_id,
    coalesce(nullif(described.track_name, ''), '(no name)') as name,
    case
        when described.artist_id is null then '(no artist yet)'
        else coalesce(nullif(described.artist_name, ''), '(no name)')
    end as artist,
    described.artist_id,
    described.album_id,
    cast(
        row_number() over (
            order by
                counted.plays desc,
                coalesce(described.track_name, '(no name)'),
                counted.track_id
        ) as integer
    ) as place,
    cast(counted.plays as integer) as plays,
    counted.plays / total.plays as share,
    '/song/?id=' || url_encode(counted.track_id) as link
from counted
cross join total
left join described
    on counted.track_id = described.track_id
order by place
```

```sql matches
-- The list to pick from: every song, or only the ones the text box asks for.
--
-- The text box's words arrive here and nowhere else on the page. Evidence doubles every
-- single quote in them, so they stay a text. A song is listed when its name or its
-- artist's holds what was typed, whatever its case and its accents. With nothing typed
-- every one is listed. `contains` looks for the typed text as it is: a `%` or a `_` in
-- it is no wildcard.
with typed as (
    select strip_accents(lower(trim('${inputs.find}'))) as words
)

select
    everything.place as rank,
    everything.track_id,
    everything.name,
    everything.artist,
    everything.plays,
    everything.link,
    covers.link_kind as cover_kind,
    covers.link_id as cover_id,
    covers.image_url as cover_image
from ${songs} as everything
cross join typed
left join backtrack.covers as covers
    on covers.kind = 'song'
    and everything.track_id = covers.item_id
where
    contains(strip_accents(lower(everything.name)), typed.words)
    or contains(strip_accents(lower(everything.artist)), typed.words)
order by everything.place
```

```sql chosen
-- The song the page shows, as one row whatever the address says: the one asked for, or
-- the most played one when the address names none. An ID no song in the list has is
-- 'missing', and a warehouse with no song to show is 'none': each has a sentence, and no
-- figure.
with address as (
    select
        stamp,
        substr(stamp, 4) as asked_id
    from ${asked}
),

songs as (
    select
        track_id,
        name,
        artist,
        artist_id,
        album_id,
        place,
        plays,
        share
    from ${songs}
),

ranked as (
    select count(*) as songs
    from songs
),

picked as (
    select
        address.stamp,
        address.asked_id,
        coalesce(nullif(address.asked_id, ''), most_played.track_id) as track_id
    from address
    left join songs as most_played
        on most_played.place = 1
)

select
    picked.stamp,
    case
        when songs.track_id is not null then 'found'
        when picked.asked_id = '' then 'none'
        else 'missing'
    end as state,
    case
        when songs.track_id is not null then ''
        when picked.asked_id = '' then 'No song has a counted play yet.'
        else 'Not found: no song with a counted play has this ID.'
    end as note,
    songs.track_id,
    songs.name,
    songs.artist,
    songs.artist_id,
    songs.album_id,
    songs.place,
    songs.plays,
    songs.share,
    ranked.songs
from picked
cross join ranked
left join songs
    on picked.track_id = songs.track_id
```

```sql months
-- The song's counted plays in every New Zealand month the warehouse holds, zero included,
-- so the bars add up to the plays total. A play's month is its day's, as dim_date has it.
with chosen as (
    select track_id
    from ${chosen}
    where state = 'found'
),

months as (
    select distinct
        year_month,
        month_label
    from backtrack.days
),

counted as (
    select
        days.year_month,
        count(*) as plays
    from backtrack.plays as plays
    inner join chosen
        on plays.track_id = chosen.track_id
    inner join backtrack.days as days
        on plays.date_nz = days.day
    where plays.is_counted
    group by days.year_month
)

select
    months.year_month,
    months.month_label,
    cast(coalesce(counted.plays, 0) as integer) as plays
from months
cross join chosen
left join counted
    on months.year_month = counted.year_month
order by months.year_month
```

```sql figures
-- The header and the totals, as one row whatever the address says: every figure is empty
-- when there is no song to show.
--
-- Only a counted play is in any figure. The first day is the first-play mart's own, so a
-- song first met as a skip shows its first counted play. The most played month goes to
-- the earlier month on a tie. The cover is the song's album's, and the artist is the
-- song's primary artist: a song with no artist yet has no page to link to.
with chosen as (
    select
        track_id,
        artist,
        artist_id,
        album_id,
        place,
        plays,
        share,
        songs
    from ${chosen}
),

spans as (
    select max(plays.date_nz) as last_day
    from backtrack.plays as plays
    inner join chosen
        on plays.track_id = chosen.track_id
    where plays.is_counted
),

first_played as (
    select min(first_plays.first_day) as first_day
    from backtrack.first_plays as first_plays
    inner join chosen
        on first_plays.track_id = chosen.track_id
),

top_month as (
    select
        month_label,
        plays
    from ${months}
    where plays > 0
    order by
        plays desc,
        year_month
    limit 1
),

-- The share of all counted plays, in tenths of a percent, as a whole number.
shared as (
    select cast(round(1000.0 * share) as integer) as tenths
    from chosen
)

select
    chosen.artist,
    '/artist/?id=' || url_encode(chosen.artist_id) as artist_link,
    -- "Yet" is said only of a song with no album. An album whose name is missing or empty
    -- is "(no name)", as on the Charts page.
    case
        when chosen.album_id is null then '(no album yet)'
        else coalesce(nullif(albums.album_name, ''), '(no name)')
    end as album,
    first_days.day_label as first_day_label,
    last_days.day_label as last_day_label,
    chosen.plays,
    cast(floor(shared.tenths / 10) as integer)
    || '.'
    || shared.tenths % 10
    || '%' as share,
    'of all plays' as share_note,
    '#' || format('{:,}', chosen.place) as rank,
    case chosen.songs
        when 1 then 'The only song with a play'
        else 'Among ' || format('{:,}', chosen.songs) || ' songs'
    end as rank_note,
    left(top_month.month_label, 3) || right(top_month.month_label, 5) as top_month,
    case top_month.plays
        when 1 then '1 play'
        else format('{:,}', top_month.plays) || ' plays'
    end as top_month_note,
    covers.link_kind as cover_kind,
    covers.link_id as cover_id,
    covers.image_url as cover_image
from chosen
cross join spans
cross join first_played
cross join shared
left join top_month
    on true
left join backtrack.albums as albums
    on chosen.album_id = albums.album_id
left join backtrack.covers as covers
    on covers.kind = 'song'
    and chosen.track_id = covers.item_id
left join backtrack.days as first_days
    on first_played.first_day = first_days.day
left join backtrack.days as last_days
    on spans.last_day = last_days.day
```

```sql more
-- The 7 most played of the other songs with the same primary artist, each with its counted
-- plays and its album. They come from the list of every song, so the plays are the ones each
-- song's own page shows, and the order is the rank's. A song with no artist has none.
with chosen as (
    select
        track_id,
        artist_id
    from ${chosen}
    where state = 'found'
),

ranked as (
    select
        songs.track_id,
        songs.name,
        songs.album_id,
        songs.plays,
        songs.link,
        row_number() over (order by songs.place) as place
    from ${songs} as songs
    inner join chosen
        on songs.artist_id = chosen.artist_id
        and songs.track_id != chosen.track_id
)

select
    cast(ranked.place as integer) as rank,
    ranked.track_id,
    ranked.name,
    case
        when ranked.album_id is null then '(no album yet)'
        else coalesce(nullif(albums.album_name, ''), '(no name)')
    end as album,
    ranked.plays,
    ranked.link,
    covers.link_kind as cover_kind,
    covers.link_id as cover_id,
    covers.image_url as cover_image
from ranked
left join backtrack.albums as albums
    on ranked.album_id = albums.album_id
left join backtrack.covers as covers
    on covers.kind = 'song'
    and ranked.track_id = covers.item_id
where ranked.place between 1 and 7
order by ranked.place
```

```sql place_state
-- Whether the song's plays say where they were started from, as one row whatever the
-- address says. Only the sync records it, so the starting places count from the first
-- sync day: the day of the first play, of anything, that says where it was started from.
with chosen as (
    select track_id
    from ${chosen}
),

first_sync as (
    select min(date_nz) as first_day
    from backtrack.plays
    where context_type is not null
),

own_days as (
    select
        min(plays.date_nz) as first_day,
        max(plays.date_nz) as last_day
    from backtrack.plays as plays
    inner join chosen
        on plays.track_id = chosen.track_id
    where plays.is_counted
),

states as (
    select
        days.day_label as first_sync_label,
        case
            when first_sync.first_day is null then 'never'
            when own_days.last_day is null or own_days.last_day < first_sync.first_day then 'before'
            when own_days.first_day < first_sync.first_day then 'partly'
            else 'since'
        end as state
    from chosen
    cross join first_sync
    cross join own_days
    left join backtrack.days as days
        on first_sync.first_day = days.day
)

select
    state,
    case state
        when 'never' then
            'Only the sync records what a play was started from, and no play here says yet.'
        when 'before' then
            'Not played since the first play that says what it was started from, on '
            || first_sync_label
            || '. Only the sync records that, so no older play says.'
        when 'partly' then
            'Counted since the first play that says what it was started from, on '
            || first_sync_label
            || '. Older plays don''t say.'
        else ''
    end as note
from states
```

```sql places
-- Where the song's counted plays were started from, from the first sync day on. Each
-- playlist the warehouse has a name for is a group of its own, and so are four that are
-- always listed, zero included: a play started from an album, from an artist's page, from a
-- playlist with no name here, which is one Spotify made, and a play that does not say. A
-- kind of starting place this page has no group for would be under "Not recorded". The most
-- played group is first. A tie goes to a playlist, by its name, and then to these four in
-- that order.
-- A playlist listed here has a counted play, so it has a page to link to.
--
-- A play's playlist is looked up in a list that has each one once, and never joined to a
-- list that could drop or repeat the play. Every play is in one group, so the counts add
-- up to the song's counted plays since the first sync day.
with chosen as (
    select track_id
    from ${chosen}
    where state = 'found'
),

first_sync as (
    select min(date_nz) as first_day
    from backtrack.plays
    where context_type is not null
),

named as (
    select
        playlist_id,
        min(playlist_name) as playlist_name
    from backtrack.playlists
    where has_name
    group by playlist_id
),

placed as (
    select
        case
            when plays.context_type = 'playlist' and named.playlist_id is not null then 1
            when plays.context_type = 'playlist' then 4
            when plays.context_type = 'album' then 2
            when plays.context_type = 'artist' then 3
            else 5
        end as position,
        case
            when plays.context_type = 'playlist' then named.playlist_id
        end as playlist_id
    from backtrack.plays as plays
    inner join chosen
        on plays.track_id = chosen.track_id
    cross join first_sync
    left join named
        on plays.playlist_id = named.playlist_id
    where
        plays.is_counted
        and plays.date_nz >= first_sync.first_day
),

counted as (
    select
        position,
        playlist_id,
        count(*) as plays
    from placed
    group by
        position,
        playlist_id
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
        (2, 'Albums'),
        (3, 'Artist pages'),
        (4, 'Spotify-made playlists'),
        (5, 'Not recorded')
    ) as groups (position, started_from)
),

listed as (
    select
        counted.position,
        counted.playlist_id,
        coalesce(nullif(named.playlist_name, ''), '(no name)') as started_from,
        'Playlist' as kind,
        counted.plays
    from counted
    inner join named
        on counted.playlist_id = named.playlist_id
    where counted.position = 1
    union all
    select
        groups.position,
        null as playlist_id,
        groups.started_from,
        '' as kind,
        coalesce(counted.plays, 0) as plays
    from groups
    left join counted
        on groups.position = counted.position
)

select
    coalesce(listed.playlist_id, '#' || listed.position) as place_id,
    listed.started_from,
    listed.kind,
    cast(listed.plays as integer) as plays,
    listed.plays / nullif(total.plays, 0) as share,
    '/playlist/?id=' || url_encode(listed.playlist_id) as link
from listed
cross join total
cross join chosen
order by
    listed.plays desc,
    listed.position,
    listed.started_from,
    listed.playlist_id
```

{#if build_warning[0]?.failed > 0}

<Alert status=warning>

⚠ The last dbt build failed: <Value data={build_warning} column=what_failed /> What this page shows may be wrong or out of date. [Data health](/data-health/) names what failed.

</Alert>

{/if}

<Settled stampAt={idAt} queries={{chosen, figures, months, more, place_state, places}} let:chosen let:figures let:months let:more let:place_state let:places>

<div class="flex flex-col gap-6 pt-2">

{#if chosen[0]?.state === 'found'}

<Card>
<div class="flex flex-wrap items-center gap-6">
<Cover id={chosen[0].track_id} name={chosen[0].name} linkKind={figures[0]?.cover_kind} linkId={figures[0]?.cover_id} image={figures[0]?.cover_image} size={200} />
<div class="number-one">
<div class="text-[13px] text-base-content-muted">Song</div>
<h2 class="mt-1 text-3xl font-semibold leading-tight"><Value data={chosen} column=name /></h2>
{#if !figures.error}<div class="mt-1 text-base">{#if figures[0]?.artist_link}<a href={figures[0].artist_link}>{figures[0].artist}</a>{:else}{figures[0]?.artist}{/if}{' · '}{figures[0]?.album}</div>{/if}
<div class="mt-4 text-[13px] text-base-content-muted"><span class="text-xl font-semibold text-base-content">{fmt(chosen[0].plays, 'num0')}</span> {#if chosen[0].plays === 1}play{:else}plays{/if}, all time</div>

{#if figures.error}

<p class="mt-4 text-[13px] text-base-content-muted" role="alert">These figures could not be read.</p>

{:else}

<div class="facts">
<span>First played</span>
<div>{figures[0]?.first_day_label}</div>
<span>Last played</span>
<div>{figures[0]?.last_day_label}</div>
</div>

{/if}

</div>
<div class="number-one-chart">
<div class="text-[13px] text-base-content-muted">Plays per month</div>

<BarChart data={months} x=month_label y=plays yFmt=num0 sort=false showAllXAxisLabels=false chartAreaHeight=150 echartsOptions={{backgroundColor: 'transparent', xAxis: {axisLabel: {alignMinLabel: 'left', alignMaxLabel: 'right'}}, yAxis: {minInterval: 1}}} emptySet=pass emptyMessage="No months to show." />

</div>
</div>
</Card>

<div class="stat-cards four item">
<Card><BigValue data={figures} value=plays title="Plays" fmt=num0 /></Card>
<Card><BigValue data={figures} value=rank title="Rank" comparison=rank_note comparisonDelta=false comparisonTitle="" /></Card>
<Card><BigValue data={figures} value=share title="Share" comparison=share_note comparisonDelta=false comparisonTitle="" /></Card>
<Card><BigValue data={figures} value=top_month title="Most played month" comparison=top_month_note comparisonDelta=false comparisonTitle="" /></Card>
</div>

{:else}

<Card>

<Value data={chosen} column=note />

<BackToCharts />

</Card>

{/if}

<div class="grid grid-cols-1 gap-6 {more.length > 0 ? 'lg:grid-cols-3' : chosen[0]?.state === 'found' ? 'lg:grid-cols-2' : ''}">

{#if chosen[0]?.state === 'found'}

{#if more.error || more.length > 0}

<RankedList data={more} title="More by this artist" id=track_id name=name link=link detail=album empty="No other song by this artist." />

{/if}

{#if place_state[0]?.state === 'never' || place_state[0]?.state === 'before'}

<Card title="Where the plays start">

<Value data={place_state} column=note />

</Card>

{:else}

<BarList data={places} title="Where the plays start" key=place_id name=started_from link=link detail=kind rows={8} empty="No plays to count.">

{#if place_state[0]?.state === 'partly'}

<div class="list-note"><Value data={place_state} column=note /></div>

{/if}

</BarList>

{/if}

{/if}

<RankedList data={matches} title="Every song" note="With a counted play, most played first" id=track_id name=name link=link detail=artist perPage={10} empty="No song to list.">
<div slot="before">

<TextInput name=find title="Find a song" placeholder="Part of a name" defaultValue="" />

</div>
</RankedList>

</div>

<Details title="How this is counted">

Every figure is for all time and counts plays in New Zealand days. A skipped or a short play is not one.

The rank is among every song with a counted play. A tie goes to the name that sorts first, and between two months to the earlier one.

The other songs by this artist are the 7 most played with the same primary artist.

Spotify gives no starting place for Liked Songs, radio, search or the queue, so those plays are under "Not recorded".

</Details>

</div>

</Settled>
