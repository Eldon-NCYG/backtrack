-- fct_sessions: one row per listening session.
--
-- A fact table has one row for each thing that happened and is counted. Here the thing is
-- a session: a run of one user's plays with no gap of more than 30 minutes (ADR 0026).
-- "Sessions per day" and "tracks per session" are counted from this table.
--
-- int_sessions has already put every play in its session, so there is no rule left to
-- apply: this model groups the plays by session and keeps what describes each group.
--
-- There is no duration column. A session's length depends on whether played_at is the
-- start or the end of a play, which is still open (docs/data-sources.md), so the table
-- says when the first and the last play were and leaves the sum to phase 3.
--
-- Nothing here reads the clock or the session's time zone.

with plays as (

    -- The play's New Zealand day, worked out once, in staging, with the zone named.
    select
        user_id,
        played_at,
        track_id,
        date_nz
    from {{ ref('stg_plays') }}

),

sessions as (

    select
        user_id,
        played_at,
        track_id,
        session_id
    from {{ ref('int_sessions') }}

),

plays_in_sessions as (

    -- Each play beside its session. Both sides have one row per play, so joining on the
    -- play's whole key gives one row per play.
    select
        sessions.session_id,
        plays.user_id,
        plays.played_at,
        plays.date_nz
    from plays
    inner join sessions
        on plays.user_id = sessions.user_id
        and plays.played_at = sessions.played_at
        and plays.track_id = sessions.track_id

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
    -- count(*) is a bigint, and a session never needs one.
    cast(count(*) as integer) as tracks_played
from plays_in_sessions
group by
    session_id,
    user_id
