-- The one source query at the grain of a play: exactly the rows of fct_plays, each with the
-- names a page shows. Every page filters these rows by the period picked and counts them
-- in the browser, so nothing here is counted or filtered.
--
-- Each join finds one row at most, so a play is never repeated:
-- - its day in dim_date, for the day of the week (1 is Monday, 7 is Sunday);
-- - its track in dim_track, for the track's name and the album it is on. The album is the
--   track's and not the play's own, so every play of a track is under one album, and a
--   track with no album yet has none;
-- - its track's primary artist only (artist_position = 0), then that artist's name. A track
--   with several artists is still one row, and a track with no artist yet has no artist.
-- The album's and the playlist's names are not joined here. albums.sql and playlists.sql
-- have them, for the lists that show them: a total of all plays never comes from a join to
-- dim_playlist (ADR 0010).
--
-- A page counts a play only when is_counted is true: a skipped or a short play is a row
-- here and is in no figure. date_nz is text and hour_nz a whole number, both from dbt. The
-- play's own instant is left out, so no page can work a day or an hour out of it.
select
    strftime(plays.date_nz, '%Y-%m-%d') as date_nz,
    plays.hour_nz,
    days.day_of_week,
    plays.track_id,
    tracks.track_name,
    tracks.album_id,
    primary_artist.artist_id,
    artists.artist_name,
    plays.session_id,
    plays.playlist_id,
    plays.context_type,
    plays.is_counted,
    plays.skipped,
    plays.ms_played
from marts.fct_plays as plays
left join marts.dim_date as days
    on plays.date_nz = days.date_day
left join marts.dim_track as tracks
    on plays.track_id = tracks.track_id
left join marts.bridge_track_artist as primary_artist
    on plays.track_id = primary_artist.track_id
    and primary_artist.artist_position = 0
left join marts.dim_artist as artists
    on primary_artist.artist_id = artists.artist_id
