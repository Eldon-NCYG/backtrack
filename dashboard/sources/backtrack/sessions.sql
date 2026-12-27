-- Every listening session: fct_sessions, one row per session.
--
-- date_nz is the day the session started, made text: a session that runs past midnight
-- stays on that day. tracks_played is how many of its plays count, and is 0 for a session
-- of skips alone. A page counts a session only when tracks_played is above 0.
--
-- minutes is how long the session ran: ended_at less started_at, in whole minutes, rounded
-- down. It is worked out here, by the warehouse, and the two instants are left out, so no
-- page can work a length, a day or an hour out of one. The two are the ends of the
-- session's first and last play, counted or not, so a session of one play is 0 minutes
-- long. Taking one instant from the other gives the same answer in any time zone, and
-- epoch() turns it into seconds.
select
    session_id,
    strftime(date_nz, '%Y-%m-%d') as date_nz,
    tracks_played,
    cast(floor(epoch(ended_at - started_at) / 60) as integer) as minutes
from marts.fct_sessions
