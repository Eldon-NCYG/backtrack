---
title: Artist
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
-- Which artist the address asks for: the one place this page reads its address, and the
-- one piece of JavaScript in its queries. Every other query reads this one.
--
-- The stamp is empty until the page has read its address: while the site is built, and in
-- the browser until the page is up. After that it is 'id=' and the ID in the address,
-- which is nothing when the address names no artist. Every query below hands the stamp it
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

```sql artists
-- Every artist who is the primary artist of a song with a counted play, most played
-- first: the list to pick from, and each artist's rank and share of all counted plays.
--
-- The plays are counted before the name is joined, and each artist has one name, so no
-- play is dropped or repeated. A tie goes to the name that sorts first, then to the ID,
-- as on the Charts page, so a rank here is the rank there for all time.
--
-- A name that is empty shows as one that is missing does.
with counted as (
    select
        artist_id,
        count(*) as plays
    from backtrack.plays
    where
        is_counted
        and artist_id is not null
    group by artist_id
),

names as (
    select distinct
        artist_id,
        artist_name
    from backtrack.plays
    where artist_id is not null
),

total as (
    select count(*) as plays
    from backtrack.plays
    where is_counted
)

select
    counted.artist_id,
    coalesce(nullif(names.artist_name, ''), '(no name)') as artist_name,
    cast(
        row_number() over (
            order by
                counted.plays desc,
                coalesce(names.artist_name, '(no name)'),
                counted.artist_id
        ) as integer
    ) as place,
    cast(counted.plays as integer) as plays,
    counted.plays / total.plays as share,
    '/artist/?id=' || url_encode(counted.artist_id) as link
from counted
cross join total
left join names
    on counted.artist_id = names.artist_id
order by place
```

```sql matches
-- The list under the figures: every artist, or only the ones the text box asks for.
--
-- The text box's words arrive here and nowhere else on the page. Evidence doubles every
-- single quote in them, so they stay a text. An artist is listed when the name holds
-- what was typed, whatever its case and its accents. With nothing typed every one is
-- listed. `contains` looks for the typed text as it is: a `%` or a `_` in it is no
-- wildcard.
with typed as (
    select strip_accents(lower(trim('${inputs.find}'))) as words
)

select
    everything.place,
    everything.artist_name,
    everything.plays,
    everything.link
from ${artists} as everything
cross join typed
where contains(strip_accents(lower(everything.artist_name)), typed.words)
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
-- The artist the page shows, as one row whatever the address says: the one asked for, or
-- the most played one when the address names none. An ID no artist in the list has is
-- 'missing', and a warehouse with no artist to show is 'none': each has a sentence, and
-- no figure.
with address as (
    select
        stamp,
        substr(stamp, 4) as asked_id
    from ${asked}
),

artists as (
    select
        artist_id,
        artist_name,
        place,
        plays,
        share
    from ${artists}
),

ranked as (
    select count(*) as artists
    from artists
),

picked as (
    select
        address.stamp,
        address.asked_id,
        coalesce(nullif(address.asked_id, ''), most_played.artist_id) as artist_id
    from address
    left join artists as most_played
        on most_played.place = 1
)

select
    picked.stamp,
    case
        when artists.artist_id is not null then 'found'
        when picked.asked_id = '' then 'none'
        else 'missing'
    end as state,
    case
        when artists.artist_id is not null then ''
        when picked.asked_id = '' then 'No artist has a counted play yet.'
        else 'Not found: no artist with a counted play has this ID.'
    end as note,
    artists.artist_id,
    artists.artist_name,
    artists.place,
    artists.plays,
    artists.share,
    ranked.artists
from picked
cross join ranked
left join artists
    on picked.artist_id = artists.artist_id
```

```sql months
-- The artist's counted plays in every New Zealand month the warehouse holds, zero
-- included, so the bars add up to the plays total. A play's month is its day's, as
-- dim_date has it.
with chosen as (
    select
        stamp,
        artist_id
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
        on plays.artist_id = chosen.artist_id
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
-- empty when there is no artist to show.
--
-- A play is the artist's when they are the primary artist of its song, and only a counted
-- play is in any figure. The first day is the earliest first play of their songs, each
-- read from the first-play mart. The most played month goes to the earlier month on a
-- tie.
--
-- The warehouse holds no artist photo, so the cover is an album's, picked by the Charts
-- page's rule: of the albums that have an image and that the artist is the primary artist
-- of, the one with the most counted plays of the artist's songs. An artist with no such
-- album gets the most played of the albums their songs are on. A tie goes to the album
-- name that sorts first.
with chosen as (
    select
        stamp,
        artist_id,
        place,
        plays,
        share,
        artists
    from ${chosen}
),

own_plays as (
    select
        plays.track_id,
        plays.album_id,
        plays.date_nz
    from backtrack.plays as plays
    inner join chosen
        on plays.artist_id = chosen.artist_id
    where plays.is_counted
),

spans as (
    select
        count(distinct track_id) as songs,
        max(date_nz) as last_day
    from own_plays
),

own_songs as (
    select distinct track_id
    from own_plays
),

first_played as (
    select min(first_plays.first_day) as first_day
    from backtrack.first_plays as first_plays
    inner join own_songs
        on first_plays.track_id = own_songs.track_id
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

album_plays as (
    select
        own_plays.album_id,
        albums.album_name,
        coalesce(albums.artist_id = chosen.artist_id, false) as is_own,
        count(*) as plays
    from own_plays
    cross join chosen
    inner join backtrack.albums as albums
        on own_plays.album_id = albums.album_id
    where albums.image_url != ''
    group by
        own_plays.album_id,
        albums.album_name,
        albums.artist_id,
        chosen.artist_id
),

cover_album as (
    select album_id
    from album_plays
    order by
        is_own desc,
        plays desc,
        album_name,
        album_id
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
    first_days.day_label as first_day_label,
    last_days.day_label as last_day_label,
    chosen.plays,
    cast(floor(shared.tenths / 10) as integer)
    || '.'
    || shared.tenths % 10
    || '% of all plays' as share_note,
    '#' || format('{:,}', chosen.place) as rank,
    case chosen.artists
        when 1 then 'The only artist with a play'
        else 'Among ' || format('{:,}', chosen.artists) || ' artists'
    end as rank_note,
    cast(spans.songs as integer) as songs,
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
left join cover_album
    on true
left join ${covers} as covers
    on
        covers.link_kind = 'album'
        and cover_album.album_id = covers.item_id
left join ${covers} as no_cover
    on no_cover.link_kind = 'none'
left join backtrack.days as first_days
    on first_played.first_day = first_days.day
left join backtrack.days as last_days
    on spans.last_day = last_days.day
```

```sql songs
-- The artist's 7 most played songs: each song's counted plays, its album and the day of
-- its first play, which is the first-play mart's own. A tie goes to the name that sorts
-- first, then to the ID.
with chosen as (
    select
        stamp,
        artist_id
    from ${chosen}
    where state = 'found'
),

counted as (
    select
        plays.track_id,
        count(*) as plays
    from backtrack.plays as plays
    inner join chosen
        on plays.artist_id = chosen.artist_id
    where plays.is_counted
    group by plays.track_id
),

-- Each song's name and album, once: both are the song's own, the same on every play.
described as (
    select distinct
        plays.track_id,
        coalesce(nullif(plays.track_name, ''), '(no name)') as name,
        plays.album_id
    from backtrack.plays as plays
    inner join chosen
        on plays.artist_id = chosen.artist_id
),

ranked as (
    select
        counted.track_id,
        described.name,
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
    -- "Yet" is said only of a song with no album. An album whose name is missing or empty
    -- is "(no name)", as on the Charts page.
    case
        when ranked.album_id is null then '(no album yet)'
        else coalesce(nullif(albums.album_name, ''), '(no name)')
    end as album,
    first_days.day_label as first_day_label,
    cast(ranked.plays as integer) as plays,
    '/song/?id=' || url_encode(ranked.track_id) as link
from ranked
cross join chosen
left join backtrack.albums as albums
    on ranked.album_id = albums.album_id
left join ${covers} as covers
    on
        covers.link_kind = 'album'
        and ranked.album_id = covers.item_id
left join ${covers} as no_cover
    on no_cover.link_kind = 'none'
left join backtrack.first_plays as first_plays
    on ranked.track_id = first_plays.track_id
left join backtrack.days as first_days
    on first_plays.first_day = first_days.day
where ranked.place between 1 and 7
order by ranked.place
```

```sql place_state
-- Whether the artist's plays say where they were started from, as one row whatever the
-- address says. Only the sync records it, so the starting places count from the first
-- sync day: the day of the first play, of anything, that says where it was started from.
with chosen as (
    select
        stamp,
        artist_id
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
        on plays.artist_id = chosen.artist_id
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
-- Where the artist's counted plays were started from, from the first sync day on. Each
-- playlist the warehouse has a name for is a group of its own, most played first, then
-- four groups that are always listed, zero included: a play started from an album, from
-- an artist's page, from a playlist with no name here, which is one Spotify made, and a
-- play that does not say. A kind of starting place this page has no group for would be
-- under "Not recorded".
--
-- A play's playlist is looked up in a list that has each one once, and never joined to a
-- list that could drop or repeat the play. Every play is in one group, so the counts add
-- up to the artist's counted plays since the first sync day.
with chosen as (
    select
        stamp,
        artist_id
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
        on plays.artist_id = chosen.artist_id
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

<div style="display: {chosen.error || (chosen[0]?.stamp && (chosen[0].state !== 'found' || ((figures.error || figures[0]?.stamp === chosen[0].stamp) && (months.error || months[0]?.stamp === chosen[0].stamp) && (songs.error || songs[0]?.stamp === chosen[0].stamp) && (place_state.error || place_state[0]?.stamp === chosen[0].stamp) && (places.error || places[0]?.stamp === chosen[0].stamp)))) ? 'contents' : 'none'}">

{#if chosen[0]?.state === 'found'}

## <Value data={chosen} column=artist_name />

{@html figures[0]?.cover ?? ''}

First played on <Value data={figures} column=first_day_label /> and last played on <Value data={figures} column=last_day_label />. Every figure is for all time and counts plays in New Zealand days: a skipped or a short play is not one, and a play is the artist's when they are the primary artist of its song.

<BigValue data={figures} value=plays title="Plays, all time" fmt=num0 comparison=share_note comparisonDelta=false comparisonTitle="" />
<BigValue data={figures} value=rank title="Rank, all time" comparison=rank_note comparisonDelta=false comparisonTitle="" />
<BigValue data={figures} value=songs title="Different songs played" fmt=num0 />
<BigValue data={figures} value=top_month title="Most played month" comparison=top_month_note comparisonDelta=false comparisonTitle="" />

## Plays per month

<BarChart data={months} x=month_label y=plays sort=false showAllXAxisLabels=false title="Plays per month, all time" yAxisTitle="Plays" yFmt=num0 echartsOptions={{yAxis: {minInterval: 1}}} emptySet=pass emptyMessage="No months to show." />

## Most played songs

The 7 most played. A tie goes to the name that sorts first.

<DataTable data={songs} rows=7 downloadable=false sortable=false emptySet=pass emptyMessage="No songs to show.">
    <Column id=place title="#" align=left fmt=num0 />
    <Column id=cover title="Cover" contentType=html />
    <Column id=link title="Song" contentType=link linkLabel=name wrap=true />
    <Column id=album title="Album" wrap=true />
    <Column id=first_day_label title="First played" />
    <Column id=plays title="Plays" fmt=num0 />
</DataTable>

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

## Every artist

Every artist with a counted play, most played first. Type part of a name to shorten the list, and pick a name to open that artist here.

<TextInput name=find title="Find an artist" placeholder="Part of a name" defaultValue="" />

<DataTable data={matches} rows=10 downloadable=false sortable=false emptySet=pass emptyMessage="No artist to list.">
    <Column id=place title="#" align=left fmt=num0 />
    <Column id=link title="Artist" contentType=link linkLabel=artist_name wrap=true />
    <Column id=plays title="Plays" fmt=num0 />
</DataTable>
