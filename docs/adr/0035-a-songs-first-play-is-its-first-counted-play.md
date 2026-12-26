# 0035: A song's first play is its first counted play, and it is worked out in a mart of its own

- **Status:** accepted
- **Date:** 2026-12-26

## Context

The dashboard needs to know when I first played each song. The Overview counts the songs that are new to me in a period and ranks new favourites from the day each was first played. The artist page shows that date beside each song ([dashboard plan](../../dashboard/README.md)).

No table held it. The dashboard plan left the place open: a column on `fct_plays`, a mart of its own, or the page's own query. It sketched the last one, a window function over `fct_plays`.

There was a second question under the first. `fct_plays` holds every play the export recorded, and some of them don't count: a play that was skipped, or one that ran for less than 30 seconds ([ADR 0032](0032-one-row-per-play-from-the-api-and-the-export.md)). So a song's earliest row can be a two-second skip.

The questions: where is a song's first play worked out, and which play is the first?

## Decision

**A mart of its own, `mart_track_first_play`.** It is a table in `marts` with one row for each `user_id` and `track_id` that has a counted play.

- `first_played_at` is the earliest `played_at` among the pair's counted rows in `fct_plays`.
- `first_played_date_nz` is the `date_nz` of that same play. It is carried from `fct_plays` and not worked out again.
- It reads `fct_plays` and nothing else, and it carries `user_id` ([ADR 0025](0025-listening-tables-carry-user-id.md)).

**A song's first play is its first counted play.** A row of `fct_plays` where `is_counted` is false is never a first play. A track whose plays were all skipped or short has no row in the mart.

## Why

I approved the plan that recommended both on 2026-12-26, and gave no reason of my own. The recommendation's reasons:

For the first counted play:

- It is what "first heard" means. A two-second skip is not when I first heard a song.
- It agrees with every other number. Every count on the dashboard is a count of counted plays, so a song is new in the period that holds its first counted play, and that play is in the period's total.

For a mart:

- **More than one page reads it.** The Overview reads it twice, for the songs new to me and for new favourites, and the artist page reads it once. Worked out in one place, the three can't disagree.
- **It is tested where it is built.** A dbt test compares every row with `fct_plays` on every build. A page's query has no test.
- **`fct_plays` stays one row per play, with what that play says.** A song's first play describes a user and a track, not one play.

## Alternatives considered

- **The first row of any kind.** There would be no filter, and every track in `fct_plays` would have a row. But the first row could be a two-second skip, long before I played the song through. A song could then be new in a period where it has no counted play, and show among the songs new to me with no plays.
- **A column on `fct_plays`,** the same value on every play of the song. A page would still read one table. But the value repeats on every row, the fact gains a column that describes the track and not the play, and a page that lists songs has to remove the repeats again.
- **The page's own query,** a window function over `fct_plays`, as the dashboard plan sketched. There would be nothing to build. But each page would write the rule again, two pages could pick different rules, and no dbt test would hold either.

## Consequences

- The build has one more model and eight more tests: 18 models and 130 tests, `PASS=148` on the fake data.
- The dashboard's pages read a song's first play from this table. The dashboard plan's open question is answered, and its sketch of a window function in a page's query is replaced.
- New favourites count a song's plays in the 14 days from its first counted play.
- A track I only ever skipped has no row, so it is never a song new to me. It is still a row of `dim_track`, and its skips are still rows of `fct_plays`.
- The mart has no rule of its own for what counts: it reads `is_counted`. If that rule changes, the first plays move with it.
- When a play is added before a song's first play, as an export delivery can do, the song's row changes on the next build. The table is made again, whole, on every build.
- No first play is stored for an album or an artist. A page can take the earliest of their tracks' rows.
- The tables that carry `user_id` gain this one, in `CLAUDE.md`, in the data model and in ADR 0025's list.
