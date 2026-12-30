# 0011: Count plays, not minutes

- **Status:** accepted
- **Date:** 2026-12-03
- **Changed by:** [ADR 0019](0019-five-phases-each-ending-in-something-that-works.md). The export is loaded and the overlap compared in phase 3, and the check against stats.fm is at the end of phase 4.
- **Changed by:** [ADR 0032](0032-one-row-per-play-from-the-api-and-the-export.md). The overlap was compared: the API lists a play when 30 seconds or more were played and it was not skipped. So a number counts the counted rows of `fct_plays` (`is_counted`), not every row, and a skipped or a short play stays in `fct_plays` uncounted. Plays are still counted, not minutes.
- **Changed by:** [ADR 0036](0036-a-sessions-length-is-the-time-from-its-first-play-to-its-last.md). One page shows time: the Habits page shows how long a session lasted, the time from its first play to its last. That is not minutes listened, and every count and every ranking still counts plays.

## Context

The dashboard has to measure how much I listened to a song, an artist, a playlist or a genre. There are two candidate measures, the number of plays or the time spent listening. Only plays are available for every play I'll ever have:

- **The API has no listen time.** A recently played item carries the track's full length (`duration_ms`), not how long I listened ([data-sources.md](../data-sources.md)). Every play from the first sync on comes from the API.
- **The export's listen time stops at the export.** `ms_played` is real, but the export is a one-off file that ends on the day it was requested. Every play after that is an API play again.

So minutes would be real before the export date, and missing or guessed after it, and the dashboard is used most for recent weeks.

## Decision

Every number and ranking on the dashboard counts plays: rows of `fct_plays`. No page shows minutes or hours listened.

`ms_played` is still loaded from the export in phase 2 and kept on `fct_plays`, null for API plays. The 30-second stream flag comes from it, and it can be used for profiling. It isn't added up into listening time.

## Alternatives considered

- **Minutes, guessed from `duration_ms` after the export date:** every chart gets a minutes figure. But it assumes every API play ran to the end, which overstates listening, and the charts would change meaning on the export date with nothing on the page to show it.
- **Minutes only where `ms_played` exists:** accurate. But nothing after the export date would have a value, and that's the part I look at most.
- **Both, with a switch:** twice the charts to build and test, and the minutes half still has the same hole.

## Consequences

- Every chart and ranking means the same thing across my whole history, so a June 2022 chart and last week's can be compared.
- A long song and a short one count the same. A play is a play.
- Spotify Wrapped leads with minutes, so my numbers can't be checked against it on that. The week 11 check against stats.fm compares play counts.
- What counts as a play may differ either side of the export date. The export records short plays and skips with their `ms_played`, and the stream flag can drop them, but nothing yet says whether the API lists a track I skipped after a few seconds. Compare the overlap in week 7, before choosing whether the dashboard counts every play or only streams.
- If a later export or an API change brings listen time for every play, minutes can be revisited. `ms_played` stays in the warehouse for that.
