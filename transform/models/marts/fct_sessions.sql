-- fct_sessions: one row per listening session.
--
-- A fact table has one row for each thing that happened and is counted. Here the thing is
-- a session: a run of one user's plays with no gap of more than 30 minutes (ADR 0026).
-- "Sessions per day" and "tracks per session" are counted from this table.
--
-- int_sessions has already put every play in its session, and fct_plays carries that
-- session on each play, so there is no rule left to apply: this model groups the plays of
-- fct_plays by session and keeps what describes each group.
--
-- A session is made of every play, counted or not, so each play in fct_plays has its
-- session here. tracks_played counts the counted plays only (ADR 0032), and a session
-- whose plays were all skipped has a row with 0.
--
-- There is no duration column. played_at is the end of a play (ADR 0032), so a session's
-- length is from the start of its first play to ended_at, and only the export says how
-- long a play ran. The table says when the first and the last play ended.
--
-- Nothing here reads the clock or the session's time zone.

with plays as (

    -- One row per play, with its session, its New Zealand day and its two flags. The day
    -- was worked out once, in staging, with the zone named.
    select
        session_id,
        user_id,
        played_at,
        date_nz,
        skipped,
        is_counted
    from {{ ref('fct_plays') }}

)

select
    session_id,
    -- One session is one user's, so grouping by both columns makes the same groups as
    -- grouping by session_id alone.
    user_id,
    min(played_at) as started_at,
    max(played_at) as ended_at,
    -- The day the session started: the date_nz of its first play. arg_min(a, b) gives
    -- the `a` of the row with the lowest `b`. A session that runs over midnight belongs
    -- to the day it began on. The day is taken from the play, not worked out again from
    -- started_at, so the session and its first play can't land on different days.
    arg_min(date_nz, played_at) as date_nz,
    -- The session's counted plays. `filter (where ...)` makes an aggregate look at some
    -- of the group's rows only. count(*) is a bigint, and a session never needs one.
    cast(count(*) filter (where is_counted) as integer) as tracks_played,
    -- The plays the export says were skipped. count(skipped) counts the rows where
    -- skipped is not null. When it is 0, no play of the session says either way (the API
    -- never does), so the answer is null and not 0.
    case
        when count(skipped) > 0 then cast(count(*) filter (where skipped) as integer)
    end as skips
from plays
group by
    session_id,
    user_id
