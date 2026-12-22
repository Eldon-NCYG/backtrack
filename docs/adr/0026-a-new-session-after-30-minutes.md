# 0026: A new session starts after more than 30 minutes without a play, and its ID is a hash of the user and its first play

- **Status:** accepted
- **Date:** 2026-12-22

## Context

The dashboard asks about listening sessions: how many in a day, and how many tracks in one. [The data model](../data-model.md) has always said a new session starts after a 30 minute gap, and nothing built it. Phase 2, step 4, builds it: `int_sessions` puts each play in a session, `fct_sessions` has one row per session, and each row of `fct_plays` points at its session.

Two things had to be pinned down: whether a play exactly 30 minutes after the one before is in the same session, and what a session's key is. The star schema drew `session_id` as an `int`. The marts are made again, whole, on every build, and phase 3 loads years of plays older than any here.

## Decision

**The rule.** A play starts a new session when it is the user's first play, or when its `played_at` is more than 30 minutes after the play before. Exactly 30 minutes is not a new session. Plays are put in order by `played_at`, then `track_id`, within one user, so two tracks with the same `played_at` are in one session, two users never share one, and the result is the same on every build. `int_sessions`, a view in the `intermediate` schema, holds the rule, and both facts read it.

**The ID.** `session_id` is the `md5` of `user_id`, a `|` and `epoch_us` of the session's first `played_at`. It is a `varchar`, on `int_sessions`, `fct_sessions` and `fct_plays`.

- `epoch_us` is the instant as a whole number of microseconds. The timestamp as text is never hashed: text is written in the session's time zone, so the same session would get one ID on my laptop (Auckland) and another in CI (UTC).
- The separator keeps the two numbers apart. Without it, user `1` with a start of `17…` and user `11` with a start of `7…` would be the same text.

## Why

I picked the ID from three options on 2026-12-21. I took the recommendation and gave no reason of my own. The recommendation's reasons:

- It is one column, so dbt's built-in `unique` and `relationships` tests work as they are, and a join from a play to its session names one column.
- A session's ID changes only when its first play changes. A session added earlier, which ends more than 30 minutes before the next one starts, changes no ID, and phase 3 adds years of those.

The rule itself was not a choice: the 30 minutes was already in the data model. Only its edge and the order of the plays are new.

## Alternatives considered

- **A running number:** the sessions counted in order, an `int` as the star schema drew it. Readable. But every build that adds an earlier session renumbers all the later ones, and phase 3 does exactly that, so nothing could keep one.
- **No ID at all:** the key is `user_id` and the start time, and `fct_plays` carries both. Nothing is made up. But the foreign key is two columns, so its test is a singular test and every join names two columns.

## Consequences

- The star schema's `session_id` is text on both facts, not an `int`, and the value says nothing by itself.
- A new play 30 minutes or less before a session's first play becomes that session's first play, so the session's start changes and its ID with it. That is by design: the ID says where the session starts.
- A new play between two sessions, 30 minutes or less from both, joins them into one instead. The joined session keeps the earlier ID and the later ID is gone.
- A session added earlier, which ends more than 30 minutes before the next one starts, leaves every ID as it was.
- Known limit: a single track longer than 30 minutes puts two `played_at` values more than 30 minutes apart, so it splits a session in the middle of continuous listening. Nothing is built for it. Phase 3 can revisit it once the export's `ms_played` settles whether `played_at` is the start or the end of a play.
- For the same open question `fct_sessions` has no duration column: it holds `started_at` and `ended_at`, the first and the last `played_at`.
