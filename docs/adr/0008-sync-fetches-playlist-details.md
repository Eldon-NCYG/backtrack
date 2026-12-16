# 0008: The sync also fetches playlist details

- **Status:** accepted
- **Date:** 2026-11-30
- **Changed by:** [ADR 0010](0010-playlist-as-its-own-dimension.md). It settles the consequence left open below: `dim_playlist` keeps the latest name (type 1).
- **Changed by:** [ADR 0019](0019-five-phases-each-ending-in-something-that-works.md). The `make enrich` lookups this keeps apart from the sync move to phases 3 and 4.

## Context

A play started from a playlist carries only the playlist's URI. Grouping plays by playlist needs its name, and the name comes from a second call, `GET /v1/playlists/{id}`, one per playlist.

The phase 2 plan keeps lookups like this out of the hourly sync. Artists and tracks are looked up later by a separate step (`make enrich`), so that a failed lookup can never stop plays from landing. Playlists differ from artists and tracks in two ways:

- **Only the sync run knows which playlists to ask about.** [ADR 0005](0005-cloud-sync-in-phase-1.md) gives the workflow a role that can only add objects to the bucket. A later step in the cloud couldn't read the plays back to find the playlist IDs. The sync run has the response in memory.
- **A playlist changes.** It can be renamed, made private or deleted. An artist lookup gives the same answer next month. A playlist lookup may give a different one, or none.

## Decision

After the plays file is saved, the same run asks for the details of each playlist in that response, once each, and saves every answer as delivered, as its own file:

```
spotify_api/playlists/dt=<fetch date>/<fetch time>_<playlist id>.json
```

- **Plays first.** Nothing in the playlist step can change the plays file, the exit code or the success line. A playlist with a bad answer is skipped, and the rest are still asked about. A request that gives up after its retries ends the lookups for that run, and so does two minutes spent on them. Either way one warning line gives a short reason. The run still exits 0.
- **Details, not contents.** A `fields` filter asks for the name, description, owner, images and a few flags, and leaves out the track list. An answer over 64 KB is not saved.
- **Unreadable playlists are skipped.** A 403 or 404 means this app can't read that playlist. Playlists made by Spotify answer 404 to an app in development mode. Nothing is saved and nothing is printed.
- **No state.** Like the plays ([ADR 0006](0006-sync-keeps-no-cursor.md)), every run asks again and never looks at an earlier file.
- **Nothing about playlists is printed:** no names, IDs or counts.
- **The token gains two scopes,** `playlist-read-private` and `playlist-read-collaborative`, so private and shared playlists can be looked up. Both only read.

This overrides the phase 2 plan's rule for playlists only. Artist and track lookups stay in `make enrich`.

## Alternatives considered

- **A separate command on my laptop:** the sync stays untouched and each playlist is fetched once. But it runs only when I run it, so a playlist renamed or deleted before then is missed, and its files have no way into a bucket my laptop can't write to.
- **Wait for week 9 enrichment:** the same problem, for longer.
- **Fail the run when a lookup fails:** a red run and an email make the failure hard to miss. But a run that saved the plays would be reported as failed, and an outage on one endpoint would look like lost plays.
- **No `fields` filter:** closer to "as delivered", but one answer was about 218 KB against about 700 bytes, because it carries the track list. A handful of playlists every hour would be gigabytes a year of data no model reads.
- **Keep the one scope:** no re-authorising, but only public playlists would get a name.

## Consequences

- The sync does more in the one step that can't be redone. Two things hold that in check: the plays are on disk before the first lookup, and the playlist step never raises. A test covers each.
- A failing lookup is not a red run. It shows as a warning line in the log, and later as playlists without a name on the data health page.
- The raw zone gains many small files: a handful per run, about 700 bytes each, so tens of megabytes and tens of thousands of objects a year. They stay one object per answer, not bundled ([ADR 0012](0012-uploads-are-as-delivered-and-write-once.md)).
- Because every run saves the details again, the raw zone records a playlist's name over time. Whether `dim_playlist` keeps the latest name or every version is decided when it is modelled.
- Playlists made by Spotify get no details. They stay a bare URI, and `dim_playlist` has to cope with a playlist that has no name.
- Each run makes a few more requests, counted against the same development mode limits. A 429 ends the lookups for that run and never touches the plays.
- The refresh token can now read my private playlists. It still can't change anything. `make auth` has to be run again once: a token from before this change reads public playlists only.
- The fake data generator writes playlist files in the same layout, so `dim_playlist` can be built from fake data. Its three playlists cover the awkward cases: one is never readable, one is renamed part-way and one is private.
