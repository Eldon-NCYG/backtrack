-- Every listening session: fct_sessions, one row per session.
--
-- date_nz is the day the session started, made text: a session that runs past midnight
-- stays on that day. tracks_played is how many of its plays count, and is 0 for a session
-- of skips alone. A page counts a session only when tracks_played is above 0.
select
    session_id,
    strftime(date_nz, '%Y-%m-%d') as date_nz,
    tracks_played
from marts.fct_sessions
