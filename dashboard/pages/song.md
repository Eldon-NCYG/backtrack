---
title: Song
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
-- Which song the address asks for: the one place this page reads its address, and the one
-- piece of JavaScript in its queries. Every other query reads this one.
--
-- The stamp is empty until the page has read its address: while the site is built, and in
-- the browser until the page is up. After that it is 'id=' and the ID in the address,
-- which is nothing when the address names no song. Every query below hands the stamp it
-- was run with on, so the page can tell rows it worked out for this address from rows
-- saved when the site was built.
--
-- Two characters of the ID are changed on the way in. A single quote is doubled, so it
-- cannot end the text. A NUL is read as a space: the browser's DuckDB cannot take one
-- inside a query, and no ID has either, so such an address is "not found" like any
-- unknown ID.
select
    '${_mounted ? 'id=' + ($page.url.searchParams.get('id') ?? '').replaceAll("'", "''").replaceAll(String.fromCharCode(0), ' ') : ''}' as stamp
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
-- The list under the figures: every song, or only the ones the text box asks for.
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
    everything.place,
    everything.name,
    everything.artist,
    everything.plays,
    everything.link
from ${songs} as everything
cross join typed
where
    contains(strip_accents(lower(everything.name)), typed.words)
    or contains(strip_accents(lower(everything.artist)), typed.words)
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
    select
        stamp,
        track_id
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
-- The header and the totals, as one row whatever the address says: every figure is empty
-- when there is no song to show.
--
-- Only a counted play is in any figure. The first day is the first-play mart's own, so a
-- song first met as a skip shows its first counted play. The most played month goes to
-- the earlier month on a tie. The cover is the song's album's, and the artist is the
-- song's primary artist: a song with no artist yet has no page to link to.
with chosen as (
    select
        stamp,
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
    chosen.stamp,
    coalesce(covers.cover, no_cover.cover) as cover,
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
    || '% of all plays' as share_note,
    '#' || format('{:,}', chosen.place) as rank,
    case chosen.songs
        when 1 then 'The only song with a play'
        else 'Among ' || format('{:,}', chosen.songs) || ' songs'
    end as rank_note,
    top_month.month_label as top_month,
    case top_month.plays
        when 1 then '1 play'
        else format('{:,}', top_month.plays) || ' plays'
    end as top_month_note
from chosen
cross join spans
cross join first_played
cross join shared
left join top_month
    on true
left join backtrack.albums as albums
    on chosen.album_id = albums.album_id
left join ${covers} as covers
    on
        covers.link_kind = 'album'
        and chosen.album_id = covers.item_id
left join ${covers} as no_cover
    on no_cover.link_kind = 'none'
left join backtrack.days as first_days
    on first_played.first_day = first_days.day
left join backtrack.days as last_days
    on spans.last_day = last_days.day
```

```sql place_state
-- Whether the song's plays say where they were started from, as one row whatever the
-- address says. Only the sync records it, so the starting places count from the first
-- sync day: the day of the first play, of anything, that says where it was started from.
with chosen as (
    select
        stamp,
        track_id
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
        chosen.stamp,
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
    stamp,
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
-- playlist the warehouse has a name for is a group of its own, most played first, then
-- four groups that are always listed, zero included: a play started from an album, from
-- an artist's page, from a playlist with no name here, which is one Spotify made, and a
-- play that does not say. A kind of starting place this page has no group for would be
-- under "Not recorded".
--
-- A play's playlist is looked up in a list that has each one once, and never joined to a
-- list that could drop or repeat the play. Every play is in one group, so the counts add
-- up to the song's counted plays since the first sync day.
with chosen as (
    select
        stamp,
        track_id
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
    chosen.stamp,
    listed.started_from,
    listed.kind,
    cast(listed.plays as integer) as plays,
    listed.plays / nullif(total.plays, 0) as share
from listed
cross join total
cross join chosen
order by
    listed.position,
    listed.plays desc,
    listed.started_from,
    listed.playlist_id
```

{#if build_warning[0]?.failed > 0}

<Alert status=warning>

⚠ The last dbt build failed: <Value data={build_warning} column=what_failed /> What this page shows may be wrong or out of date. [Data health](/data-health/) names what failed.

</Alert>

{/if}

Data as of <Value data={freshness} column=last_day_long />

<div style="display: {chosen.error || (chosen[0]?.stamp && (chosen[0].state !== 'found' || ((figures.error || figures[0]?.stamp === chosen[0].stamp) && (months.error || months[0]?.stamp === chosen[0].stamp) && (place_state.error || place_state[0]?.stamp === chosen[0].stamp) && (places.error || places[0]?.stamp === chosen[0].stamp)))) ? 'contents' : 'none'}">

{#if chosen[0]?.state === 'found'}

## <Value data={chosen} column=name />

{@html figures[0]?.cover ?? ''}

On the album <Value data={figures} column=album />. First played on <Value data={figures} column=first_day_label /> and last played on <Value data={figures} column=last_day_label />. Every figure is for all time and counts plays in New Zealand days: a skipped or a short play is not one.

<BigValue data={figures} value=artist title="Artist" link={figures[0]?.artist_link} />
<BigValue data={figures} value=plays title="Plays, all time" fmt=num0 comparison=share_note comparisonDelta=false comparisonTitle="" />
<BigValue data={figures} value=rank title="Rank, all time" comparison=rank_note comparisonDelta=false comparisonTitle="" />
<BigValue data={figures} value=top_month title="Most played month" comparison=top_month_note comparisonDelta=false comparisonTitle="" />

## Plays per month

<BarChart data={months} x=month_label y=plays sort=false showAllXAxisLabels=false title="Plays per month, all time" yAxisTitle="Plays" yFmt=num0 echartsOptions={{yAxis: {minInterval: 1}}} emptySet=pass emptyMessage="No months to show." />

## Where the plays start

{#if place_state[0]?.state === 'never' || place_state[0]?.state === 'before'}

<Value data={place_state} column=note />

{:else}

<DataTable data={places} rows=all downloadable=false sortable=false emptySet=pass emptyMessage="No plays to count.">
    <Column id=started_from title="Started from" wrap=true />
    <Column id=kind title="Kind" />
    <Column id=plays title="Plays" fmt=num0 />
    <Column id=share title="Share" fmt=pct1 />
</DataTable>

{#if place_state[0]?.state === 'partly'}

<Value data={place_state} column=note />

{/if}

Spotify gives no starting place for Liked Songs, radio, search or the queue, so those plays are under "Not recorded".

{/if}

{:else}

<Value data={chosen} column=note />

[Back to Charts](/charts/)

{/if}

</div>

## Every song

Every song with a counted play, most played first. Type part of a song's or an artist's name to shorten the list, and pick a name to open that song here.

<TextInput name=find title="Find a song" placeholder="Part of a name" defaultValue="" />

<DataTable data={matches} rows=10 downloadable=false sortable=false emptySet=pass emptyMessage="No song to list.">
    <Column id=place title="#" align=left fmt=num0 />
    <Column id=link title="Song" contentType=link linkLabel=name wrap=true />
    <Column id=artist title="By" wrap=true />
    <Column id=plays title="Plays" fmt=num0 />
</DataTable>
