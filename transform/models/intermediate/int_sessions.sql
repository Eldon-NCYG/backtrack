-- int_sessions: one row per play, with the listening session the play belongs to.
--
-- This is an intermediate model: a step between staging and the marts that holds one
-- piece of logic more than one mart needs. Here that is the session rule. Both facts lean
-- on it: fct_plays reads it to say which session a play is in, and fct_sessions makes one
-- row per session from fct_plays' rows. So the rule is written once, in this file, and
-- the two can't disagree. The dashboard doesn't read it. It is a view in its own schema,
-- `intermediate`, so it can still be queried when a session looks wrong.
--
-- The session rule (ADR 0026): a play starts a new session when it is the user's first,
-- or when more than 30 minutes separate its played_at from the play before. Exactly 30
-- minutes is still the same session.
--
-- The rule did not change when the export joined in (ADR 0032). The plays are now the
-- two sources' together, and every one is in a session, counted or not: a skipped play
-- or a short one is something that happened in the sitting, so it keeps the sitting
-- together like any other. played_at marks the end of a play in both sources.
--
-- Finding runs like that is called gaps and islands: the rows are in order, a gap is a
-- jump of more than 30 minutes between two neighbours, and an island is the run of rows
-- between two gaps. A session is an island. It takes three steps, one CTE each:
-- 1. look back one row to get the play before (lag)
-- 2. flag each play that starts an island: no play before it, or a gap behind it
-- 3. give each play the start of its island: the newest flagged play at or before it
--
-- Every window below is `partition by user_id`, so one user's plays are never measured
-- against another's, and `order by played_at, track_id`, so two tracks with the same
-- played_at always sort the same way and the result is the same on every build.
--
-- Nothing here reads the clock or the session's time zone, so the same plays give the
-- same sessions, and the same IDs, on any machine.

with plays as (

    -- Only the play's key is needed: the rule looks at who played and when.
    select
        user_id,
        played_at,
        track_id
    from {{ ref('stg_plays') }}

),

with_previous as (

    -- lag() reads a column from the row before this one in the window's order. The
    -- user's first play has no row before it, so it gets a null.
    select
        user_id,
        played_at,
        track_id,
        lag(played_at) over (
            partition by user_id
            order by played_at, track_id
        ) as previous_played_at
    from plays

),

flagged as (

    -- True on the first play of each session. Taking one timestamptz from another gives
    -- an interval. `>` and not `>=`: a play exactly 30 minutes after the one before
    -- stays in the session, and one a millisecond later starts a new one.
    select
        user_id,
        played_at,
        track_id,
        previous_played_at is null
        or played_at - previous_played_at > interval 30 minute as starts_session
    from with_previous

),

with_session_start as (

    -- The start of a play's session is the played_at of the newest flagged play at or
    -- before it. The case gives a time for a flagged play and null for the rest, max()
    -- skips the nulls, and the frame (`rows between ...`) stops the window at the current
    -- row, so a play never sees a session that starts after it.
    select
        user_id,
        played_at,
        track_id,
        max(case when starts_session then played_at end) over (
            partition by user_id
            order by played_at, track_id
            rows between unbounded preceding and current row
        ) as session_started_at
    from flagged

)

select
    user_id,
    played_at,
    track_id,
    -- The session's ID: a hash of whose session it is and when it started (ADR 0026). A
    -- session's own key is two columns, and a hash folds them into one, so the built-in
    -- unique and relationships tests work on it and a join names one column. md5 gives
    -- 32 characters of text. The ID depends only on the session's first play, so it
    -- changes only when that play does. A session added earlier, which ends more than
    -- 30 minutes before this one starts, leaves it as it is, and phase 3 adds years of
    -- those.
    --
    -- epoch_us is the instant as a whole number of microseconds since 1970. Casting the
    -- timestamp to text instead would write it in the session's time zone, and the same
    -- session would get one ID on a laptop in Auckland and another in CI (UTC). The '|'
    -- keeps the two numbers apart: without it, user 1 at 17... and user 11 at 7... would
    -- run together into the same text.
    md5(
        cast(user_id as varchar) || '|' || cast(epoch_us(session_started_at) as varchar)
    ) as session_id,
    session_started_at
from with_session_start
