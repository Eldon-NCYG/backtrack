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
-- long. Each instant is turned into its count of microseconds and one count is taken
-- from the other, so the length is the time that passed, whatever zone the site is built
-- in. Taking one instant from the other goes by that zone's calendar, in whole days and
-- then the rest, and a day the clocks change is 23 or 25 hours long: a session of a day
-- or more that ran across one came out an hour wrong when built in New Zealand.
select
    session_id,
    strftime(date_nz, '%Y-%m-%d') as date_nz,
    tracks_played,
    cast((epoch_us(ended_at) - epoch_us(started_at)) // 60000000 as integer) as minutes
from marts.fct_sessions
