-- The Data health page's recount: three headline figures counted straight from the marts,
-- by the warehouse, in one row. The page shows each beside the figure the pages work out
-- in the browser from plays.sql and sessions.sql. The two must be the same.
--
-- Nothing here is joined, so a join that repeats or loses a play in plays.sql shows up as
-- a difference. Plays and songs are fct_plays' counted rows. Sessions are fct_sessions'
-- rows with a counted play.
with plays as (
    select
        count(*) as plays,
        count(distinct track_id) as songs
    from marts.fct_plays
    where is_counted
),

sessions as (
    select count(*) as sessions
    from marts.fct_sessions
    where tracks_played > 0
)

select
    cast(plays.plays as integer) as plays,
    cast(plays.songs as integer) as songs,
    cast(sessions.sessions as integer) as sessions
from plays
cross join sessions
