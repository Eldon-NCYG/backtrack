-- The cover of every song, artist, album and playlist: one row for each, by `kind` and
-- `item_id`, with what the cover opens on Spotify (`link_kind`, an album or a playlist, and
-- its ID, `link_id`) and the address of its image. components/Cover.svelte draws them.
--
-- A song's cover is its album's, and an album's and a playlist's are their own. The
-- warehouse holds no artist photo, so an artist's cover is an album's: of the albums that
-- have an image and that the artist is the primary artist of, the one with the most counted
-- plays of the artist's songs in the whole warehouse. An artist with no such album, whose
-- songs are only on other artists' albums such as a compilation, gets the most played of
-- those. A tie goes to the album name that sorts first, then to the ID. None of this
-- depends on the period picked, so the warehouse works it out once, for every page.
--
-- An item with no image is still a row, with a null address, and so is a song with no album
-- yet, whose link is null too. An empty address is no image.
--
-- The image is an address on Spotify's image server, as the warehouse holds it. The page
-- shows it from there: no image is downloaded or kept (docs/data-sources.md).
--
-- A source query that gives no rows breaks the build: Evidence saves a file the pages can't
-- read. So when the warehouse has no item at all, the last select gives one row of nulls,
-- which matches nothing.
with artist_album_plays as (
    select
        primary_artist.artist_id,
        tracks.album_id,
        count(*) as plays
    from marts.fct_plays as plays
    inner join marts.dim_track as tracks
        on plays.track_id = tracks.track_id
    inner join marts.bridge_track_artist as primary_artist
        on plays.track_id = primary_artist.track_id
        and primary_artist.artist_position = 0
    where plays.is_counted
    group by
        primary_artist.artist_id,
        tracks.album_id
),

artist_albums as (
    select
        artist_album_plays.artist_id,
        artist_album_plays.album_id,
        row_number() over (
            partition by artist_album_plays.artist_id
            order by
                coalesce(album_artist.artist_id = artist_album_plays.artist_id, false) desc,
                artist_album_plays.plays desc,
                albums.album_name,
                artist_album_plays.album_id
        ) as place
    from artist_album_plays
    inner join marts.dim_album as albums
        on artist_album_plays.album_id = albums.album_id
    left join marts.bridge_album_artist as album_artist
        on artist_album_plays.album_id = album_artist.album_id
        and album_artist.artist_position = 0
    where albums.album_image_url != ''
),

items as (
    select
        'song' as kind,
        track_id as item_id,
        'album' as link_kind,
        album_id as link_id
    from marts.dim_track
    union all
    select
        'artist' as kind,
        artists.artist_id as item_id,
        'album' as link_kind,
        artist_albums.album_id as link_id
    from marts.dim_artist as artists
    left join artist_albums
        on artists.artist_id = artist_albums.artist_id
        and artist_albums.place = 1
    union all
    select
        'album' as kind,
        album_id as item_id,
        'album' as link_kind,
        album_id as link_id
    from marts.dim_album
    union all
    select
        'playlist' as kind,
        playlist_id as item_id,
        'playlist' as link_kind,
        playlist_id as link_id
    from marts.dim_playlist
),

covers as (
    select
        items.kind,
        items.item_id,
        items.link_kind,
        items.link_id,
        nullif(coalesce(albums.album_image_url, playlists.image_url), '') as image_url
    from items
    left join marts.dim_album as albums
        on items.link_kind = 'album'
        and items.link_id = albums.album_id
    left join marts.dim_playlist as playlists
        on items.link_kind = 'playlist'
        and items.link_id = playlists.playlist_id
)

select
    kind,
    item_id,
    link_kind,
    link_id,
    image_url
from covers
union all
select
    null as kind,
    null as item_id,
    null as link_kind,
    null as link_id,
    null as image_url
from covers
having count(*) = 0
