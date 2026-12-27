-- Each song's first play: mart_track_first_play, one row per song. "Songs new to me" and
-- the new favourites read it. No page works a first play out for itself (ADR 0035).
--
-- The day is the mart's own first_played_date_nz, made text. The instant is left out.
--
-- A source query that gives no rows breaks the build: Evidence saves a file the pages can't
-- read. So when no play counts yet, the second select gives one row of nulls, which is no
-- song and is on no day.
select
    track_id,
    strftime(first_played_date_nz, '%Y-%m-%d') as first_day
from marts.mart_track_first_play
union all
select
    null as track_id,
    null as first_day
from marts.mart_track_first_play
having count(*) = 0
