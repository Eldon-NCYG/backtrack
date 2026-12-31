---
title: Playlist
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
-- Which playlist the address asks for: the one place this page reads its address, and the
-- one piece of JavaScript in its queries. Every other query reads this one.
--
-- The stamp is empty until the page has read its address: while the site is built, and in
-- the browser until the page is up. After that it is what components/item.js gives: 'id='
-- and the ID in the address, which is nothing when the address names no playlist. Every query
-- that shows the playlist holds this text, so components/Settled.svelte can tell the rows of this
-- address from the rows of the last one.
select
    '${_mounted ? idAt($page) : ''}' as stamp
```

```sql first_sync
-- The first sync day: the day of the first play, of anything, that says where it was
-- started from. Only the sync records which playlist a play came from, so no figure on
-- this page counts a day before it. No such play gives a row of nulls.
with first_sync as (
    select min(date_nz) as first_day
    from backtrack.plays
    where context_type is not null
)

select
    first_sync.first_day,
    days.day_label as first_day_label,
    days.year_month as first_month
from first_sync
left join backtrack.days as days
    on first_sync.first_day = days.day
```

```sql playlists
-- Every playlist a counted play was started from, most played first: the list to pick
-- from, and each playlist's rank and its share of the counted plays since the first sync
-- day, started from a playlist or not.
--
-- The plays are counted before the name is looked up, in a list that has each playlist
-- once, so no play is dropped or repeated. A playlist with no name here is one Spotify
-- made. A tie goes to the name that sorts first, then to the ID, as on the Charts page,
-- so the plays, the share and the rank here are that page's Playlists figures for all
-- time.
--
-- A name that is empty shows as one that is missing does, and a playlist with no owner
-- has none, not an empty one.
with counted as (
    select
        playlist_id,
        count(*) as plays
    from backtrack.plays
    where
        is_counted
        and playlist_id is not null
    group by playlist_id
),

names as (
    select
        playlist_id,
        min(playlist_name) as playlist_name,
        min(owner_name) as owner_name
    from backtrack.playlists
    where playlist_id is not null
    group by playlist_id
),

total as (
    select count(*) as plays
    from backtrack.plays as plays
    cross join ${first_sync} as first_sync
    where
        plays.is_counted
        and plays.date_nz >= first_sync.first_day
)

select
    counted.playlist_id,
    coalesce(nullif(names.playlist_name, ''), '(no name)') as name,
    nullif(names.owner_name, '') as owner,
    cast(
        row_number() over (
            order by
                counted.plays desc,
                coalesce(names.playlist_name, '(no name)'),
                counted.playlist_id
        ) as integer
    ) as place,
    cast(counted.plays as integer) as plays,
    counted.plays / nullif(total.plays, 0) as share,
    '/playlist/?id=' || url_encode(counted.playlist_id) as link
from counted
cross join total
left join names
    on counted.playlist_id = names.playlist_id
order by place
```

```sql matches
-- The list to pick from: every playlist, or only the ones the text box asks for.
--
-- The text box's words arrive here and nowhere else on the page. Evidence doubles every
-- single quote in them, so they stay a text. A playlist is listed when its name or its
-- owner's holds what was typed, whatever its case and its accents. With nothing typed
-- every one is listed. `contains` looks for the typed text as it is: a `%` or a `_` in
-- it is no wildcard.
with typed as (
    select strip_accents(lower(trim('${inputs.find}'))) as words
)

select
    everything.place as rank,
    everything.playlist_id,
    everything.name,
    everything.owner,
    everything.plays,
    everything.link,
    covers.link_kind as cover_kind,
    covers.link_id as cover_id,
    covers.image_url as cover_image
from ${playlists} as everything
cross join typed
left join backtrack.covers as covers
    on covers.kind = 'playlist'
    and everything.playlist_id = covers.item_id
where
    contains(strip_accents(lower(everything.name)), typed.words)
    or contains(strip_accents(lower(coalesce(everything.owner, ''))), typed.words)
order by everything.place
```

```sql chosen
-- The playlist the page shows, as one row whatever the address says: the one asked for,
-- or the most played one when the address names none. An ID no playlist in the list has
-- is 'missing', and a warehouse with no playlist to show is 'none': each has a sentence,
-- and no figure.
with address as (
    select
        stamp,
        substr(stamp, 4) as asked_id
    from ${asked}
),

playlists as (
    select
        playlist_id,
        name,
        owner,
        place,
        plays,
        share
    from ${playlists}
),

ranked as (
    select count(*) as playlists
    from playlists
),

picked as (
    select
        address.stamp,
        address.asked_id,
        coalesce(nullif(address.asked_id, ''), most_played.playlist_id) as playlist_id
    from address
    left join playlists as most_played
        on most_played.place = 1
)

select
    picked.stamp,
    case
        when playlists.playlist_id is not null then 'found'
        when picked.asked_id = '' then 'none'
        else 'missing'
    end as state,
    case
        when playlists.playlist_id is not null then ''
        when picked.asked_id = '' then
            'No playlist has a counted play yet. Only the sync records which playlist a play '
            || 'came from.'
        else 'Not found: no playlist with a counted play has this ID.'
    end as note,
    playlists.playlist_id,
    playlists.name,
    playlists.owner,
    playlists.place,
    playlists.plays,
    playlists.share,
    ranked.playlists
from picked
cross join ranked
left join playlists
    on picked.playlist_id = playlists.playlist_id
```

```sql months
-- The counted plays started from the playlist in every New Zealand month the warehouse
-- holds from the first sync day's month on, zero included, so the bars add up to the
-- plays total. A play's month is its day's, as dim_date has it.
with chosen as (
    select playlist_id
    from ${chosen}
    where state = 'found'
),

months as (
    select distinct
        days.year_month,
        days.month_label
    from backtrack.days as days
    cross join ${first_sync} as first_sync
    where days.year_month >= first_sync.first_month
),

counted as (
    select
        days.year_month,
        count(*) as plays
    from backtrack.plays as plays
    inner join chosen
        on plays.playlist_id = chosen.playlist_id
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
-- The header and the five totals, as one row whatever the address says: every figure is
-- empty when there is no playlist to show.
--
-- Only a counted play is in any figure, and a play is the playlist's when it was started
-- from it. The share is out of every counted play since the first sync day. The most
-- played month goes to the earlier month on a tie. The first and the last day are those of
-- the plays started from it. The cover is the playlist's own.
with chosen as (
    select
        playlist_id,
        place,
        plays,
        share,
        playlists
    from ${chosen}
),

spans as (
    select
        count(distinct plays.track_id) as songs,
        min(plays.date_nz) as first_day,
        max(plays.date_nz) as last_day
    from backtrack.plays as plays
    inner join chosen
        on plays.playlist_id = chosen.playlist_id
    where plays.is_counted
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

-- The share of the counted plays since the first sync day, in tenths of a percent, as a
-- whole number.
shared as (
    select cast(round(1000.0 * share) as integer) as tenths
    from chosen
)

select
    first_days.day_label as first_day_label,
    last_days.day_label as last_day_label,
    first_sync.first_day_label as since_label,
    'Counted since the first play that says where it was started from, on '
    || first_sync.first_day_label
    || '. Older plays don''t say which playlist they came from.' as since_note,
    chosen.plays,
    cast(floor(shared.tenths / 10) as integer)
    || '.'
    || shared.tenths % 10
    || '%' as share,
    'of plays since then' as share_note,
    '#' || format('{:,}', chosen.place) as rank,
    case chosen.playlists
        when 1 then 'The only playlist with a play'
        else 'Among ' || format('{:,}', chosen.playlists) || ' playlists'
    end as rank_note,
    cast(spans.songs as integer) as songs,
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
cross join shared
cross join ${first_sync} as first_sync
left join top_month
    on true
left join backtrack.days as first_days
    on spans.first_day = first_days.day
left join backtrack.days as last_days
    on spans.last_day = last_days.day
left join backtrack.covers as covers
    on covers.kind = 'playlist'
    and chosen.playlist_id = covers.item_id
```

```sql songs
-- The 7 songs most played from the playlist: each song's counted plays started from it,
-- with its primary artist. A tie goes to the name that sorts first, then to the ID.
with chosen as (
    select playlist_id
    from ${chosen}
    where state = 'found'
),

counted as (
    select
        plays.track_id,
        count(*) as plays
    from backtrack.plays as plays
    inner join chosen
        on plays.playlist_id = chosen.playlist_id
    where plays.is_counted
    group by plays.track_id
),

-- Each song's name and primary artist, once: both are the song's own, the same on every
-- play.
described as (
    select distinct
        plays.track_id,
        coalesce(nullif(plays.track_name, ''), '(no name)') as name,
        case
            when plays.artist_id is null then '(no artist yet)'
            else coalesce(nullif(plays.artist_name, ''), '(no name)')
        end as artist,
        plays.artist_id
    from backtrack.plays as plays
    inner join chosen
        on plays.playlist_id = chosen.playlist_id
),

ranked as (
    select
        counted.track_id,
        described.name,
        described.artist,
        described.artist_id,
        counted.plays,
        row_number() over (
            order by
                counted.plays desc,
                described.name,
                counted.track_id
        ) as place
    from counted
    inner join described
        on counted.track_id = described.track_id
)

select
    cast(ranked.place as integer) as rank,
    ranked.track_id,
    ranked.name,
    ranked.artist,
    '/artist/?id=' || url_encode(ranked.artist_id) as artist_link,
    cast(ranked.plays as integer) as plays,
    '/song/?id=' || url_encode(ranked.track_id) as link,
    covers.link_kind as cover_kind,
    covers.link_id as cover_id,
    covers.image_url as cover_image
from ranked
left join backtrack.covers as covers
    on covers.kind = 'song'
    and ranked.track_id = covers.item_id
where ranked.place between 1 and 7
order by ranked.place
```

{#if build_warning[0]?.failed > 0}

<Alert status=warning>

⚠ The last dbt build failed: <Value data={build_warning} column=what_failed /> What this page shows may be wrong or out of date. [Data health](/data-health/) names what failed.

</Alert>

{/if}

<Settled stampAt={idAt} queries={{chosen, figures, months, songs}} let:chosen let:figures let:months let:songs>

<div class="flex flex-col gap-6 pt-2">

{#if chosen[0]?.state === 'found'}

<Card>
<div class="flex flex-wrap items-center gap-6">
<Cover id={chosen[0].playlist_id} name={chosen[0].name} linkKind={figures[0]?.cover_kind} linkId={figures[0]?.cover_id} image={figures[0]?.cover_image} size={200} />
<div class="number-one">
<div class="text-[13px] text-base-content-muted">Playlist</div>
<h2 class="mt-1 text-3xl font-semibold leading-tight"><Value data={chosen} column=name /></h2>
{#if chosen[0].owner}<div class="mt-1 text-base">By {chosen[0].owner}</div>{/if}
<div class="mt-4 text-[13px] text-base-content-muted"><span class="text-xl font-semibold text-base-content">{fmt(chosen[0].plays, 'num0')}</span> {#if chosen[0].plays === 1}play{:else}plays{/if}{#if !figures.error}{' since '}{figures[0]?.since_label}{/if}</div>

{#if figures.error}

<p class="mt-4 text-[13px] text-base-content-muted" role="alert">These figures could not be read.</p>

{:else}

<div class="facts">
<span>First played</span>
<div>{figures[0]?.first_day_label}</div>
<span>Last played</span>
<div>{figures[0]?.last_day_label}</div>
</div>
<div class="list-note"><Value data={figures} column=since_note /></div>

{/if}

</div>
<div class="number-one-chart">
<div class="text-[13px] text-base-content-muted">Plays per month</div>

<BarChart data={months} x=month_label y=plays yFmt=num0 sort=false showAllXAxisLabels=false chartAreaHeight=150 echartsOptions={{backgroundColor: 'transparent', xAxis: {axisLabel: {alignMinLabel: 'left', alignMaxLabel: 'right'}}, yAxis: {minInterval: 1}}} emptySet=pass emptyMessage="No months to show." />

</div>
</div>
</Card>

<div class="stat-cards item">
<Card><BigValue data={figures} value=plays title="Plays" fmt=num0 /></Card>
<Card><BigValue data={figures} value=rank title="Rank" comparison=rank_note comparisonDelta=false comparisonTitle="" /></Card>
<Card><BigValue data={figures} value=share title="Share" comparison=share_note comparisonDelta=false comparisonTitle="" /></Card>
<Card><BigValue data={figures} value=top_month title="Most played month" comparison=top_month_note comparisonDelta=false comparisonTitle="" /></Card>
<Card><BigValue data={figures} value=songs title="Different songs" fmt=num0 /></Card>
</div>

{:else}

<Card>

<Value data={chosen} column=note />

<BackToCharts />

</Card>

{/if}

<div class="grid grid-cols-1 gap-6 {chosen[0]?.state === 'found' ? 'lg:grid-cols-2' : ''}">

{#if chosen[0]?.state === 'found'}

<RankedList data={songs} title="Most played songs" id=track_id name=name link=link detail=artist detailLink=artist_link empty="No songs to show." />

{/if}

<RankedList data={matches} title="Every playlist" note="With a counted play started from it, most played first" id=playlist_id name=name link=link detail=owner perPage={10} empty="No playlist to list.">
<div slot="before">

<TextInput name=find title="Find a playlist" placeholder="Part of a name" defaultValue="" />

</div>
</RankedList>

</div>

<Details title="How this is counted">

Every figure counts plays in New Zealand days, and a play is the playlist's when it was started from it. A skipped or a short play is not one.

The share is out of every counted play since the first play that says where it was started from.

The rank is among every playlist with a counted play. A tie goes to the name that sorts first, and between two months to the earlier one.

The songs are the 7 most played from this playlist.

</Details>

</div>

</Settled>
