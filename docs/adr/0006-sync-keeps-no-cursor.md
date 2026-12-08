# 0006: The sync keeps no cursor

- **Status:** accepted
- **Date:** 2026-11-29

## Context

The recently-played endpoint takes an `after` parameter, so a sync could ask only for plays newer than the last one it saved. That value is a cursor: a bookmark of how far the sync has read.

A cursor has to be remembered between runs. [ADR 0005](0005-cloud-sync-in-phase-1.md) runs the sync on GitHub Actions, where each run starts on a blank machine, and gives the workflow a role that can only add objects to the bucket. It can't read or list what is already there, on purpose. So the workflow has nowhere to keep a cursor and no way to work one out from the raw zone.

On 2026-11-28, before that was thought through, I chose to read the cursor from the newest raw file. That works on a laptop and not in the workflow.

## Decision

The sync keeps no cursor. Every run asks for the last 50 plays and saves the response as delivered, as one new file named for the fetch time. It never reads, compares or overwrites an earlier file.

Consecutive responses overlap, so a play appears in every file until 50 newer plays push it out. Removing the repeats is a downstream job, done from the raw zone, where it can be changed and re-run.

## Alternatives considered

- **`after` taken from the newest raw file:** less to store, but the workflow would need `s3:ListBucket` and `s3:GetObject`. A role that can read the bucket is a bigger thing to leak than one that can only add small files.
- **A cursor file in the bucket:** the same read access, plus permission to overwrite, which the raw zone's "nothing is overwritten" rule exists to avoid.
- **A cursor in a GitHub Actions variable or cache:** no AWS access needed, but caches expire, and a variable needs a token that can write to the repo's settings.
- **A cursor with a fallback to the last 50:** covers a lost cursor, but that is two code paths in the one step that can't be redone, and the fallback would rarely run.

A wrong cursor loses plays silently: one bad value and every later run asks for too little. Without one, the worst case is storing data twice.

## Consequences

- The sync has no state. A run can't be affected by the run before it, and a failed run needs no clean-up: the next one asks for the same window again.
- Running it twice in a row is harmless. Each run writes a new file and changes nothing else.
- The raw zone holds each play many times. In the fake data, 248 plays appear as 6,806 rows across 166 files. The step that removes the repeats needs a key for a play. `played_at` plus the track ID is the candidate, because two different tracks can share a `played_at` ([data-sources.md](../data-sources.md)). That key is confirmed when `make load` is built.
- Storage grows with the number of runs, not the number of plays: about 720 files a month. ADR 0005 expected well under a gigabyte in the first year. The first real response, on 2026-11-29, was about 100 KB for 50 plays, and about 11 KB gzipped. At 24 runs a day that is about 0.9 GB a year as delivered: under a gigabyte, but not well under. Stored that way it would still cost a few US cents a month. Each file is uploaded as delivered, without gzip ([ADR 0012](0012-uploads-are-as-delivered-and-write-once.md)).
- Gap detection doesn't need a cursor. A sync after the first whose 50 plays are all new means some plays may have been missed in between.
- The fake data generator already works this way: each fake response is the last 50 plays at its fetch time.
- An empty response is still saved. It records that the sync ran and found nothing.
