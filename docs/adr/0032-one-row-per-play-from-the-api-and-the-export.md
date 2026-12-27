# 0032: A play both sources have is one row, the export's duplicates collapse, and a counted play is 30 seconds or more and not skipped

- **Status:** accepted
- **Date:** 2026-12-24
- **Changes:** [ADR 0011](0011-count-plays-not-minutes.md), [ADR 0021](0021-staging-removes-the-repeats.md) and [ADR 0024](0024-staging-holds-the-play-only.md). A count is the counted rows of `fct_plays`, not every row. `stg_plays` reads the export as well as the API, so `source` is `api` or `export`, it has three more columns, and it removes the export's repeats too. Plays are still counted and not minutes, raw still keeps every copy, and `stg_plays` still holds the play only, on the same key.
- **Changed by:** [ADR 0033](0033-the-catalogue-reads-the-track-lookups.md). A track only the export has is no longer always a name: with a found lookup answer it has its ISRC, its length, its album and its artists, and its rows in the bridges. `stg_tracks.source` is `api`, `lookup` or `export`. A play only the export has carries the album of its track in `fct_plays`, and the test that a play's album matches its track's leaves no play out. The union, its key and the rule for a counted play stand.
- **Changed by:** [ADR 0036](0036-a-sessions-length-is-the-time-from-its-first-play-to-its-last.md). A session has a length now: the time from its first play to its last, in whole minutes, worked out from `started_at` and `ended_at` in the dashboard's `sessions.sql` source query. `ms_played` is still not used for it.

## Context

Phase 3, step 6 puts the export's plays beside the API's in `stg_plays`. The two sources overlap: the sync was running before the export was asked for, so the plays of those weeks are in both. The phase 3 spec and [data-sources.md](../data-sources.md) left three questions open:

- When are an API play and an export record the same play, and which copy is kept?
- What happens to a record the export holds twice?
- What counts as a play, now that the export records skipped and short plays?

What was already fixed:

- The key of a play is `user_id`, `played_at` and `track_id` ([ADR 0024](0024-staging-holds-the-play-only.md)).
- Staging renames, casts and filters, and has no joins ([data model](../data-model.md)).
- Every number on the dashboard counts plays, not minutes ([ADR 0011](0011-count-plays-not-minutes.md)).
- A new session starts after more than 30 minutes without a play, and its ID is a hash of the user and its first play's time ([data model](../data-model.md)).

Before picking, I measured the real overlap, read-only, on 2026-12-24. The answers are written here as rules and shares. No count, date or track of mine is in this repo.

**1. `played_at` marks the end of a play.** It lines up with the export's `ts`, not with `ts` minus `ms_played`. A tolerance of 1 second holds at least 99% of the matches found within 120 seconds. In at least 90% of matches `played_at` is at or after `ts`: the API keeps milliseconds and the export whole seconds. Between 95% and 99% of the API's plays in the common window have an export record of the same track ID within the tolerance. The rest are not explained by a relinked track ID (none matched by track name) and are not bunched at the window's end. No record is inside the tolerance of two API plays, but some API play has two records inside it.

**2. The export holds duplicates.** Records equal in every field exist, under 0.1% of all records. Music records with the same `ts` and track that differ elsewhere exist too, between 0.1% and 1% of music records. `ms_played` is the field that differs most often, and the largest `ms_played` is tied in more than 1% of those groups.

**3. The API lists a play when 30 seconds or more were played and it was not skipped.** That rule agrees with what the API lists on at least 99% of the export's records that a saved response reached back past. "Ended by itself" (`reason_end` is `trackdone`) agrees on 95% to 99%. "30 seconds or more" alone agrees on under 90%: fewer than half of the export's plays of 30 seconds or more have an API play, because the API leaves out skipped plays however long they ran. At most 5% of plays under 30 seconds have one. Between 50% and 90% of the window's export music records fall inside a saved response's reach, so the sync had gaps the export fills.

## Decision

**1. Match play by play.** An API play and an export record are the same play when the user and the track ID are the same and the API's `played_at` is within 1 second of the export's `ts`. Either may be the later one, and exactly 1 second is a match. One row survives:

- `source` is `export`, and `played_at` is the export's `ts`.
- `ms_played`, `skipped` and `is_stream` are the export's.
- `context_type`, `context_uri`, `playlist_id` and `album_id` are the API's, because the export has no context and no album ID.

A play only one source has is kept as it is. A record matches at most one play, and a play at most one record. Each looks for the nearest of the other source, and a match needs both to pick each other. When two are equally near, an API play picks the earlier record and a record picks the later play. A play left over stays, as its own row.

**2. The export's duplicates collapse to one row.** Records equal in every field become one. Of the records with the same `ts` and track that differ elsewhere, the one with the largest `ms_played` is kept, then the one in the file whose name sorts first, then the one earliest in its file. The key stays `user_id`, `played_at` and `track_id`.

**3. A counted play is 30 seconds or more and not skipped.** Every music record of the export stays in `fct_plays`, and `fct_plays.is_counted` says whether it counts:

- true for a play only the API has. The API lists a play only when it counts.
- for a play the export has, true when `ms_played` is 30,000 or more and `skipped` is not true.

Every count leaves out the rest: `fct_sessions.tracks_played` and `mart_monthly_top.plays` count the rows where `is_counted` is true. A session is still made of every row, counted or not, and `fct_sessions.skips` counts its skipped plays.

**The match is built in `stg_plays`, with no join.** The two sources are put one under the other (`union all`) and window functions look along each user's plays of one track, in time order, for the nearest row of the other source. Staging's rule, no joins, stands.

**What goes with it:**

- A record with no track URI is a podcast episode or an audiobook chapter, and is filtered out in `stg_plays`. So is a record with no `ts`.
- `ms_played`, `skipped` and `is_stream` (`ms_played` is 30,000 or more) are new columns of `stg_plays` and `fct_plays`, null for a play only the API has. The export's other fields stay in raw.
- `fetched_at` is the API's fetch time whenever the API has the play, and null for a play only the export has. `source_file` is the export's file for a play the export has, and the response's for a play only the API has.
- A track only the export has is a row of `stg_tracks` and `dim_track` with its URI and the name on its newest record. It has no ISRC, no album and no length, and no rows in the bridges. `stg_tracks.source` says which tracks those are.
- A play only the export has carries no `album_id`, whatever its track's album is. The test that a play's album matches its track's leaves those plays out, and the test that a track has one primary artist leaves out a track only the export has while the bridge holds nothing for it. Changed by [ADR 0033](0033-the-catalogue-reads-the-track-lookups.md): that play now carries the album of its track in `fct_plays`, and the album test leaves no play out.
- `dim_date` has no new rule. It starts on the export's first day, and it still ends on the day of the last sync.
- The session rule is unchanged: a new session still starts after more than 30 minutes without a play, and every play is in one, counted or not.

## Why

I picked all three on 2026-12-24, the recommended option each time, and gave no reason of my own. The recommendation's reasons:

- **Pick 1.** Both times mark the end of a play, so they can be compared as they are, and 1 second covers at least 99% of the matches. The export has the listen time and the skip, and the API has the playlist a play was started from. A matched row keeps both. A play the export lacks is kept, and the measurements say there are some.
- **Pick 2.** The key holds without changing, so no model after `stg_plays` has to change its own. The longest listen is the one that says most about the play. The largest `ms_played` is tied often enough that the tie needs a rule, and a file name and a position are fixed, so every build keeps the same record.
- **Pick 3.** It is the API's own rule, so a count means the same thing on both sides of the export's last day. "30 seconds or more" alone was the earlier lean. The measurements contradicted it: the API leaves out a skipped play however long it ran, so those counts would jump at the export's end. Keeping every record in `fct_plays` means a skip is still there to be counted as a skip.
- **No join.** One model reads both raw tables and gives one row per play, and every model after it reads `stg_plays` as before. A window looks only at one user's plays of one track, so it can't repeat a row the way a join on a time range can.

## Alternatives considered

- **Cut over by date:** the export for everything up to its last `ts`, and the API after it. No matching and far less SQL. But every play in the overlap loses its playlist, and a play the export lacks is dropped.
- **Match, but keep the API's `played_at`:** the key of the rows that exist today doesn't move. But one table then holds two kinds of time, to the millisecond and to the second.
- **Match in an intermediate model, with a join:** staging stays a plain union. But `stg_plays` would then hold a play twice, its key would no longer be the play's, and every model that reads it would have to move to the new one.
- **Keep every record and widen the key** with the record's position in its file: nothing is dropped. But the key of `stg_plays` and `fct_plays` changes for every model after them.
- **Drop short and skipped plays in staging:** `fct_plays` stays one row per counted play and ADR 0011 stands as written. But skips are then in no model, only in raw.
- **Count every row:** nothing to decide. But the numbers jump at the export's end, because the API never lists a short or a skipped play.
- **Count 30 seconds or more, skipped or not:** one flag. But the API leaves out skipped plays, so the count would still jump.

## Consequences

- The union is built and tested on fake data. The first real build of the whole history has run: a real `make all` passed on it, every model and every test.
- `played_at` of a play both sources have moves to the export's second, so its key in `stg_plays` and `fct_plays` changes on the first build after the export is loaded. A session's ID changes with it when that play is the session's first, because the ID is made from that play's time. The marts are made again whole on every build, so nothing keeps an old key.
- `played_at` is to the millisecond for a play only the API has and to the second for a play the export has. Both are instants in UTC.
- The open questions on what `played_at` marks, on duplicates in the export and on whether the API lists a skipped track are answered.
- A session has no length in minutes yet. `ms_played` and the play's end would give one, and nothing builds it: plays are counted, not minutes.
- One track longer than 30 minutes still splits a session in two. `played_at` is the play's end, so the play's start could now be worked out from `ms_played`, and nothing does.
- A play only the export has has no `album_id`, and its track has no artists, until the track lookups are read into the catalogue (phase 3, step 8). Until then a count by album or by artist is short for the years before the sync. The models read them now ([ADR 0033](0033-the-catalogue-reads-the-track-lookups.md)), and the first real lookups are loaded. A track not looked up yet still has no album and no artists.
- A warehouse with export plays and no API play at all has no last day in `dim_date`, and so no calendar. It can't happen in this project, where the sync was running before the export was asked for.
- `dim_date` ends on the day of the last sync that was loaded. An export play on a later day than that would have no calendar day, and the build would fail, loudly, on the `relationships` test from `fct_plays.date_nz` to `dim_date`. It can't happen while the sync is loaded up to a later day than the export's last play.
- If two API plays of one track are both within 1 second of one record, the nearer one matches and the other stays as a play of its own. The measurements found no such record.
- When an API play has two records of the same track within 1 second of it, at different seconds, the nearer record takes its context, even when that record is a skip and the other one is the counted play. The count is right either way, and the playlist may sit on the wrong one of the two rows. Nothing handles this. It does occur in my real history. A play could be made to prefer a counted record, and that is not decided.
- The match is one round of nearest picks. In a chain, two plays and two records of one track inside two seconds, a play and a record can each pick a row that picked another, and both are then left unmatched, as rows of their own, though each has a row of the other source within 1 second. A test pins what a chain gives, so a change to it is seen.
- The fake export follows what was measured: its `ts` is the play's end in whole seconds, it holds skipped and short plays the fake API never returned, plays from a gap in the fake sync, an exact duplicate and two pairs that share a `ts` and a track. It stops before the fake API's week does, so some fake plays are the API's alone.
