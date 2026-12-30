# 0036: A session's length is the time from its first play to its last, in whole minutes

- **Status:** accepted
- **Date:** 2026-12-28
- **Changes:** [ADR 0011](0011-count-plays-not-minutes.md) and [ADR 0032](0032-one-row-per-play-from-the-api-and-the-export.md). One page shows time: the Habits page shows how long a session lasted. Every count and every ranking still counts plays.

## Context

The dashboard plan's Habits page shows how long my sessions last: a typical session, the longest one, and how many sessions fall in each of five lengths ([dashboard plan](../../dashboard/README.md)).

Two earlier decisions read as if it could not. [ADR 0011](0011-count-plays-not-minutes.md) says no page shows minutes or hours listened. [ADR 0032](0032-one-row-per-play-from-the-api-and-the-export.md) says a session has no length in minutes yet, and that nothing builds one. `fct_sessions` has no length column. It has two instants, `started_at` and `ended_at`, the session's first and last `played_at`.

A length could be built two ways. One adds up how long each play ran, the export's `ms_played`. The other takes the time that passed between the session's two instants.

The questions: does the dashboard show how long a session lasted, and if it does, which length?

## Decision

**A session's length is the time from its first play to its last.** It is `ended_at` less `started_at`, the two instants `fct_sessions` holds, in whole minutes, rounded down.

- **It is worked out in the `sessions.sql` source query** (`dashboard/sources/backtrack/sessions.sql`), by the warehouse, when the site is built. No dbt model changes, and no page reads either instant.
- **It is the time that passed between the two instants.** Each instant is turned into a count of microseconds and one count is taken from the other. So the length is the same whatever time zone the site is built in, and whether or not the clocks changed during the session.
- **It is elapsed time, not minutes listened.** A pause inside a session is part of its length, up to the 30 minutes that would end the session.
- **The Habits page is the one place the dashboard shows time.** It shows the typical session, the longest session and the lengths sessions fall in, and it compares the first two with the period before.

**Every count and every ranking on the dashboard still counts plays.** No page shows minutes or hours listened to a song, an artist or a playlist, or in a period.

What the length leaves out, and what it keeps:

- **It leaves out the first song's own playing time.** A play's time marks its end ([ADR 0032](0032-one-row-per-play-from-the-api-and-the-export.md)). So the length runs from the end of the session's first play to the end of its last, and it is short by however long the first song played. Only `ms_played` says how long that was, and only for the export's plays, so it is left out of every session alike. A session of one play is 0 minutes long.
- **A skipped play at a session's edge still counts towards it.** A session is made of every play in it, counted or not ([ADR 0032](0032-one-row-per-play-from-the-api-and-the-export.md)). A skipped play is in no count of plays. When it is the session's first or last play, the length still runs to it. Leaving it out would need a second rule for where a session starts and ends: one for the session, and another for its length.

## Why

- **The two instants are there for every session.** The sync's plays and the export's each have a `played_at`. So a session from last night has a length, as one from years ago has.
- **`ms_played` is not.** Only the export has it ([ADR 0011](0011-count-plays-not-minutes.md)). A length built on it would stop where the export stops: every session after that would have none until the next export came.
- **It answers the page's question.** How long I listen in one go is the time from starting to stopping. That is the time that passed, not the playing times added up.
- **It keeps ADR 0011's reason.** That ADR counts plays because a play is there for every play I'll ever have, and a listen time is not. The time between two plays is there for every session, for the same reason.

## Alternatives considered

- **No lengths at all,** as ADR 0011's words read. Every figure would count plays, with no exception to explain. But the Habits page would lose the typical session, the longest session and the chart of lengths, which the dashboard plan lists for the page. Plays per session alone does not say how long a session lasted.
- **The sum of `ms_played`.** It would be minutes listened, with the pauses left out. But only the export's plays have it, so every session after the export's last play would have no length.
- **A column on `fct_sessions`.** A dbt test could hold it. But one page reads it, it is one subtraction of two columns the fact has, and the source query is tested with the page.

## Consequences

- ADR 0011 and ADR 0032 each gain a `Changed by` pointer to this ADR. Their own text is not rewritten.
- The dashboard plan's rule "Plays, not minutes", the data model's line on `fct_sessions` and the phase 4 spec name the one exception.
- The warehouse holds no length. A query on `fct_sessions` works it out from the two instants, as the source query does.
- A session that runs through a clock change shows the time that passed, not the difference between its two clock times.
- A length is a little short of the time spent listening, by the first song's playing time, and a session of one play shows as 0 minutes. The Habits page says so beside the figures.
- If every play ever gains a listen time, minutes listened can be built then. It would be a new figure with an ADR of its own, and this length would stand beside it.
