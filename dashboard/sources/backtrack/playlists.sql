-- Every playlist a play was started from: dim_playlist, one row per playlist, with its
-- owner's name and the address of its cover.
--
-- A playlist Spotify made can't be read by the sync, so it has no name, no owner and no
-- cover. It shows as "Spotify-made playlist", and has_name says which rows those are.
--
-- The cover is an address on Spotify's image server, as the warehouse holds it. The page
-- shows it from there: no image is downloaded or kept (docs/data-sources.md).
--
-- A source query that gives no rows breaks the build: Evidence saves a file the pages can't
-- read. So when no play was ever started from a playlist, the second select gives one row
-- of nulls. Its playlist_id is null, which matches no play, so it shows nowhere.
select
    playlist_id,
    coalesce(playlist_name, 'Spotify-made playlist') as playlist_name,
    playlist_name is not null as has_name,
    owner_name,
    image_url
from marts.dim_playlist
union all
select
    null as playlist_id,
    null as playlist_name,
    null as has_name,
    null as owner_name,
    null as image_url
from marts.dim_playlist
having count(*) = 0
