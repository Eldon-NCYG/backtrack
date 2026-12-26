-- mart_track_first_play: one row per track per user, with when the user first played it.
--
-- This is a summary mart, like mart_monthly_top: a table worked out from the star schema
-- ahead of time, in the shape the dashboard reads. The Overview counts the songs that are
-- new in a period and ranks new favourites from the day each song was first played, and
-- the artist page shows that day beside each song. Nothing new is stored here: every row
-- can be worked out again from fct_plays.
--
-- A song's first play is its first counted play (ADR 0035): a play of 30 seconds or more
-- that was not skipped, or any play only the API has (ADR 0032, fct_plays.is_counted). A
-- two-second skip is a row of fct_plays and is not when I first heard the song. So a track
-- whose plays were all skipped or short has no row here, and every track with a counted
-- play has exactly one for each user who has one.
--
-- The day is the first play's own date_nz, carried from fct_plays, where it was carried
-- from staging. It is not worked out again from first_played_at: staging is the one place
-- that names the zone, and a play at half past eight in the morning in New Zealand is
-- still on the day before in UTC.
--
-- A test of its own, assert_mart_track_first_play_is_the_first_counted_play, finds each
-- pair's first counted play in fct_plays another way and compares it with this table.
--
-- There is a user_id: these are one user's plays (ADR 0025).
--
-- Nothing here reads the clock or the session's time zone.

with counted_plays as (

    -- The counted plays. The filter is here, before anything is picked, so a play that
    -- doesn't count can never be a first play.
    select
        user_id,
        track_id,
        played_at,
        date_nz
    from {{ ref('fct_plays') }}
    where is_counted

)

select
    user_id,
    track_id,
    -- The earliest of the pair's counted plays. min() over a group keeps the lowest value.
    min(played_at) as first_played_at,
    -- The New Zealand day of that same play. arg_min(a, b) gives the `a` of the row with
    -- the lowest `b`, so this is the date_nz of the row min(played_at) came from. One user
    -- can't have two plays of one track at one played_at (the key of fct_plays), so there
    -- is one such row and the answer is the same on every build.
    arg_min(date_nz, played_at) as first_played_date_nz
from counted_plays
group by
    user_id,
    track_id
