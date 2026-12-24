# 0021: Raw keeps every copy of a play, and staging removes the repeats

- **Status:** accepted
- **Date:** 2026-12-15
- **Changes:** [ADR 0005](0005-cloud-sync-in-phase-1.md) and [ADR 0006](0006-sync-keeps-no-cursor.md). The repeats are removed in `stg_plays`, not by `make load`, and the key of a play holds in the fake data, with real data still to confirm it. The rest of both stands.
- **Changed by:** [ADR 0032](0032-one-row-per-play-from-the-api-and-the-export.md). `stg_plays` reads the export too. It removes the export's repeats by a rule of their own, and a play both sources have becomes one row under the export's time. Raw still keeps every copy, and the API's repeats are removed as before.

## Context

The sync keeps no cursor ([ADR 0006](0006-sync-keeps-no-cursor.md)). Every run saves the last 50 plays, so consecutive responses overlap, and a play is in every response until 50 newer plays push it out. In the fake data, 248 plays appear as 6,806 rows across 166 files. ADR 0006 left removing the repeats to a step after the sync, and ADR 0005 expected `make load` to do it. The phase 2 spec kept the question open until `make load` was built.

Removing a repeat needs a key for a play. `played_at` alone isn't one: two different tracks can carry the same `played_at` ([data-sources.md](../data-sources.md)). `played_at` plus the track ID is the candidate.

## Decision

`raw.plays_api` keeps one row for every play in every saved response, as delivered. Each row says which response it came from: `source_file`, `fetched_at` and `position`, the play's place in the response's `items`. A play that was in ten responses has ten rows.

`stg_plays` removes the repeats, keeping one row for each `played_at` plus the track ID.

`make load` checks the key every time it runs: it counts the responses that hold the same `played_at` and track ID twice. That count should be 0, and it is for the fake week.

## Why

I took the recommendation and gave no reason of my own, so these are the recommendation's reasons.

- The raw table stays a copy of the raw zone: one row per item of each file, each traced to its file. Nothing is dropped before I can look at it, and the warehouse can always be rebuilt the same way.
- Removing repeats is logic, and logic belongs in dbt, where it is tested and can be changed and run again without loading again.
- The checks `make load` prints need the copies. A possible gap is a full response whose plays are all new, and the key check looks inside one response: both read the rows response by response.

## Alternatives considered

- **`make load` drops the repeats:** `raw.plays_api` would hold one row per play and staging would have less to do. But the loader would hold logic that dbt can't test, a row couldn't say which responses held it, and a change to the key would mean changing the loader and loading again.
- **One row per response, with its plays as a JSON list:** the closest copy of the files. But every model after it would unpack the list first, and the checks `make load` prints would need it unpacked too.

## Consequences

- `raw.plays_api` grows with the runs, not the plays: up to 50 rows a run, and 36 runs a day. Its own key is `source_file` plus `position`. The key of a play, `played_at` plus the track ID, is the grain of `stg_plays`.
- Until `stg_plays` is built (phase 2, step 3), counting the rows of `raw.plays_api` counts copies, not plays. `make load` prints both.
- ADR 0005 expected `make load` to remove the duplicates. `stg_plays` does it instead.
- ADR 0006 said the key would be confirmed when `make load` was built. It holds in the fake data. On real data it is confirmed at the first real load, which needs `make load` to read the bucket.
- The phase 2 spec's question on where the repeats are removed is closed. Its question on the key stays open until the first real load.
