---
title: Playlist
sidebar_link: false
---

<meta name="referrer" content="no-referrer" />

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

```sql freshness
select
    last_day,
    last_day_long
from backtrack.freshness
```

```sql asked
-- Which playlist the address asks for: the one place this page reads its address, and the
-- one piece of JavaScript in its queries. Every other query reads this one.
--
-- The stamp is empty until the page has read its address: while the site is built, and in
-- the browser until the page is up. After that it is 'id=' and the ID in the address,
-- which is nothing when the address names no playlist. Every query below hands the stamp
-- it was run with on, so the page can tell rows it worked out for this address from rows
-- saved when the site was built.
--
-- Two characters of the ID are changed on the way in. A single quote is doubled, so it
-- cannot end the text. A NUL is read as a space: the browser's DuckDB cannot take one
-- inside a query, and no ID has either, so such an address is "not found" like any
-- unknown ID.
select
    '${_mounted ? 'id=' + ($page.url.searchParams.get('id') ?? '').replaceAll("'", "''").replaceAll(String.fromCharCode(0), ' ') : ''}' as stamp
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
-- The list under the figures: every playlist, or only the ones the text box asks for.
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
    everything.place,
    everything.name,
    everything.owner,
    everything.plays,
    everything.link
from ${playlists} as everything
cross join typed
where
    contains(strip_accents(lower(everything.name)), typed.words)
    or contains(strip_accents(lower(coalesce(everything.owner, ''))), typed.words)
order by everything.place
```

```sql covers
-- The cover of every album and every playlist, and one row of the kind 'none' for a song
-- with no album yet. This is the one piece of markup the page writes, and it is the Charts
-- page's, word for word: a square that shows the image and opens its album or playlist on
-- Spotify. Only the image's address and the ID in the link go into it, never a name.
--
-- The ID has the five characters that mean something in markup written out as entities,
-- so it cannot end the attribute it is put in. The address sits in a style, inside
-- url('…'), so it is read twice: as an attribute and then as a style. Its & is written as
-- an entity. Every character that could end the address there, or that a style reads as
-- something else (both quotes, the angle and round brackets, the backslash, a space, a
-- tab and the three line breaks), is written as its percent code, which an address may
-- hold in place of the character. The backslash and the breaks are named by number, as
-- chr() takes them.
with images as (
    select
        'album' as link_kind,
        album_id as item_id,
        nullif(image_url, '') as image_url
    from backtrack.albums
    where album_id is not null
    union all
    select
        'playlist' as link_kind,
        playlist_id as item_id,
        nullif(image_url, '') as image_url
    from backtrack.playlists
    where playlist_id is not null
    union all
    select
        'none' as link_kind,
        null as item_id,
        null as image_url
),

escaped as (
    select
        link_kind,
        item_id,
        replace(replace(replace(replace(replace(
            item_id,
            '&', '&amp;'), '<', '&lt;'), '>', '&gt;'), '"', '&quot;'), '''', '&#39;'
        ) as link_id,
        replace(replace(replace(replace(replace(replace(replace(replace(replace(
            replace(replace(replace(replace(
                image_url,
                '&', '&amp;'), '"', '%22'), '''', '%27'), '<', '%3C'),
            '>', '%3E'), chr(92), '%5C'), '(', '%28'), ')', '%29'), ' ', '%20'),
            chr(9), '%09'), chr(10), '%0A'), chr(12), '%0C'), chr(13), '%0D'
        ) as image_url
    from images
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
    link_kind,
    item_id,
    case
        when image_url is null then
            '<span title="No cover" style="display: block; width: 40px; height: 40px; background: rgba(128, 128, 128, 0.25)"></span>'
        else
            '<a href="https://open.spotify.com/' || link_kind || '/' || link_id || '" target="_blank" rel="noopener noreferrer" title="Open on Spotify" aria-label="Cover: open on Spotify" style="display: block; width: 40px; height: 40px; background: rgba(128, 128, 128, 0.25) url(''' || image_url || ''') center / contain no-repeat"></a>'
    end as cover
from escaped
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
    select
        stamp,
        playlist_id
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
    chosen.stamp,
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
-- The header and the four totals, as one row whatever the address says: every figure is
-- empty when there is no playlist to show.
--
-- Only a counted play is in any figure, and a play is the playlist's when it was started
-- from it. The share is out of every counted play since the first sync day. The most
-- played month goes to the earlier month on a tie. The cover is the playlist's own.
with chosen as (
    select
        stamp,
        playlist_id,
        owner,
        place,
        plays,
        share,
        playlists
    from ${chosen}
),

spans as (
    select count(distinct plays.track_id) as songs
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
    chosen.stamp,
    coalesce(covers.cover, no_cover.cover) as cover,
    coalesce('By ' || chosen.owner || '. ', '') as owner_note,
    'Counted since the first play that says where it was started from, on '
    || first_sync.first_day_label
    || '. Older plays don''t say which playlist they came from.' as since_note,
    chosen.plays,
    cast(floor(shared.tenths / 10) as integer)
    || '.'
    || shared.tenths % 10
    || '% of plays since then' as share_note,
    '#' || format('{:,}', chosen.place) as rank,
    case chosen.playlists
        when 1 then 'The only playlist with a play'
        else 'Among ' || format('{:,}', chosen.playlists) || ' playlists'
    end as rank_note,
    cast(spans.songs as integer) as songs,
    top_month.month_label as top_month,
    case top_month.plays
        when 1 then '1 play'
        else format('{:,}', top_month.plays) || ' plays'
    end as top_month_note
from chosen
cross join spans
cross join shared
cross join ${first_sync} as first_sync
left join top_month
    on true
left join ${covers} as covers
    on
        covers.link_kind = 'playlist'
        and chosen.playlist_id = covers.item_id
left join ${covers} as no_cover
    on no_cover.link_kind = 'none'
```

```sql songs
-- The 7 songs most played from the playlist: each song's counted plays started from it,
-- with its primary artist. A tie goes to the name that sorts first, then to the ID.
with chosen as (
    select
        stamp,
        playlist_id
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

-- Each song's name, album and primary artist, once: all three are the song's own, the
-- same on every play.
described as (
    select distinct
        plays.track_id,
        coalesce(nullif(plays.track_name, ''), '(no name)') as name,
        case
            when plays.artist_id is null then '(no artist yet)'
            else coalesce(nullif(plays.artist_name, ''), '(no name)')
        end as artist,
        plays.album_id
    from backtrack.plays as plays
    inner join chosen
        on plays.playlist_id = chosen.playlist_id
),

ranked as (
    select
        counted.track_id,
        described.name,
        described.artist,
        described.album_id,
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
    chosen.stamp,
    cast(ranked.place as integer) as place,
    coalesce(covers.cover, no_cover.cover) as cover,
    ranked.name,
    ranked.artist,
    cast(ranked.plays as integer) as plays,
    '/song/?id=' || url_encode(ranked.track_id) as link
from ranked
cross join chosen
left join ${covers} as covers
    on
        covers.link_kind = 'album'
        and ranked.album_id = covers.item_id
left join ${covers} as no_cover
    on no_cover.link_kind = 'none'
where ranked.place between 1 and 7
order by ranked.place
```

{#if build_warning[0]?.failed > 0}

<Alert status=warning>

⚠ The last dbt build failed: <Value data={build_warning} column=what_failed /> What this page shows may be wrong or out of date. [Data health](/data-health/) names what failed.

</Alert>

{/if}

Data as of <Value data={freshness} column=last_day_long />

<div style="display: {chosen.error || (chosen[0]?.stamp && (chosen[0].state !== 'found' || ((figures.error || figures[0]?.stamp === chosen[0].stamp) && (months.error || months[0]?.stamp === chosen[0].stamp) && (songs.error || songs[0]?.stamp === chosen[0].stamp)))) ? 'contents' : 'none'}">

{#if chosen[0]?.state === 'found'}

## <Value data={chosen} column=name />

{@html figures[0]?.cover ?? ''}

<Value data={figures} column=owner_note /> <Value data={figures} column=since_note /> Every figure counts plays in New Zealand days: a skipped or a short play is not one, and a play is the playlist's when it was started from it.

<BigValue data={figures} value=plays title="Plays, since the first sync" fmt=num0 comparison=share_note comparisonDelta=false comparisonTitle="" />
<BigValue data={figures} value=rank title="Rank, since the first sync" comparison=rank_note comparisonDelta=false comparisonTitle="" />
<BigValue data={figures} value=songs title="Different songs played" fmt=num0 />
<BigValue data={figures} value=top_month title="Most played month" comparison=top_month_note comparisonDelta=false comparisonTitle="" />

## Plays per month

<BarChart data={months} x=month_label y=plays sort=false showAllXAxisLabels=false title="Plays per month, since the first sync" yAxisTitle="Plays" yFmt=num0 echartsOptions={{yAxis: {minInterval: 1}}} emptySet=pass emptyMessage="No months to show." />

## Most played songs

The 7 most played from this playlist. A tie goes to the name that sorts first.

<DataTable data={songs} rows=7 downloadable=false sortable=false emptySet=pass emptyMessage="No songs to show.">
    <Column id=place title="#" align=left fmt=num0 />
    <Column id=cover title="Cover" contentType=html />
    <Column id=link title="Song" contentType=link linkLabel=name wrap=true />
    <Column id=artist title="By" wrap=true />
    <Column id=plays title="Plays" fmt=num0 />
</DataTable>

{:else}

<Value data={chosen} column=note />

[Back to Charts](/charts/)

{/if}

</div>

## Every playlist

Every playlist a counted play was started from, most played first. Type part of a playlist's or an owner's name to shorten the list, and pick a name to open that playlist here.

<TextInput name=find title="Find a playlist" placeholder="Part of a name" defaultValue="" />

<DataTable data={matches} rows=10 downloadable=false sortable=false emptySet=pass emptyMessage="No playlist to list.">
    <Column id=place title="#" align=left fmt=num0 />
    <Column id=link title="Playlist" contentType=link linkLabel=name wrap=true />
    <Column id=owner title="By" wrap=true />
    <Column id=plays title="Plays" fmt=num0 />
</DataTable>
