-- Every album a track is on: dim_album, one row per album, with the address of its cover
-- and the ID and name of its primary artist (artist_position = 0), which each album has
-- one of. Both joins find one row at most, so an album is never repeated, and an album
-- with no artist or no image is still a row.
--
-- The artist's ID tells an artist's own album from one their songs are only on, such as a
-- compilation: the Charts page shows an artist's row the cover of an album of their own.
--
-- The cover is an address on Spotify's image server, as the warehouse holds it. The page
-- shows it from there: no image is downloaded or kept (docs/data-sources.md).
--
-- A source query that gives no rows breaks the build: Evidence saves a file the pages can't
-- read. So when no track has an album yet, the second select gives one row of nulls. Its
-- album_id is null, which matches no play, so it shows nowhere.
select
    albums.album_id,
    albums.album_name,
    primary_artist.artist_id,
    artists.artist_name,
    albums.album_image_url as image_url
from marts.dim_album as albums
left join marts.bridge_album_artist as primary_artist
    on albums.album_id = primary_artist.album_id
    and primary_artist.artist_position = 0
left join marts.dim_artist as artists
    on primary_artist.artist_id = artists.artist_id
union all
select
    null as album_id,
    null as album_name,
    null as artist_id,
    null as artist_name,
    null as image_url
from marts.dim_album
having count(*) = 0
