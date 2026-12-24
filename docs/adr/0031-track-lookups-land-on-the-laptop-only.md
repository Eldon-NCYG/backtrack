# 0031: The track lookups' answers land on my laptop only, and the long run may go at any time

- **Status:** accepted
- **Date:** 2026-12-24

## Context

Phase 3, step 7 looks up each track that only the export has, one Spotify request per track (`make enrich`). The phase 3 spec left two questions open:

- Where do the answers land?
- When may the first long run go?

What was already fixed:

- The loader contract says every loader lands its extract in the raw zone, and for real plays the raw zone is the S3 bucket. The bucket is the only copy of plays the API has since forgotten ([ADR 0005](0005-cloud-sync-in-phase-1.md)).
- My laptop can read the bucket ([ADR 0022](0022-make-load-tops-up-a-local-copy.md)) and add the export's files to it ([ADR 0028](0028-a-separate-role-uploads-the-export.md)), and nothing else. ADR 0028 left it open whether the lookups get a permission of their own.
- The lookups are never part of the sync ([ADR 0008](0008-sync-fetches-playlist-details.md)).
- The sync pauses from 2 am to 8 am Auckland time ([ADR 0018](0018-sync-pauses-from-2-to-8-am.md)).
- Spotify counts a personal app's requests against a quota for the whole developer account, so the lookups and the sync share it. Its size is not published ([data-sources.md](../data-sources.md)).

## Decision

- **The answers land in the raw zone on my laptop, and nowhere else.** They go in a folder of their own under `RAW_ROOT`, `spotify_api/tracks/`. Nothing is uploaded, and `make enrich` makes no AWS client.
- **One file per track, named for the ID that was asked for.** A track Spotify has is `spotify_api/tracks/found/<track id>.json`. A track it no longer has, a 404, is `spotify_api/tracks/not_found/<track id>.json`. Each file is the response body as Spotify sent it.
- **This is an exception to the loader contract.** The contract's reason is that the bucket keeps what can't be fetched again. A lookup can be asked again at any time. A play can't.
- **`make load` reads the folder into `raw.tracks`, with no top-up.** Nothing in the bucket is listed or fetched for it. A key in the bucket that would land in that folder is passed over.
- **The long run may go at any time, slowly.** `make enrich CONFIRM=1` pauses 2 seconds between requests. Without `CONFIRM=1` it is a dry run.
- **It stops itself.** A rate limit (a 429 with no `reason`) is waited for as `Retry-After` says, and the third in a row stops the run. A used-up quota (a 429 whose body says `QUOTA_EXCEEDED`) stops it at once, with no retry. So does a 429 that asks for a wait of more than 300 seconds.
- **A stopped run carries on when it is run again.** A saved answer is never asked for twice.

## Why

I picked both on 2026-12-24, each from two options. I took the recommended option each time and gave no reason of my own. The recommendation's reasons:

- No Terraform, no `terraform apply` and no cost. Losing the laptop loses some hours of lookups and no data.
- The sync makes a handful of requests each half hour, and a sync run that fails is caught up by the next one. So a slow run beside it is safe, and the laptop doesn't have to be awake at night.

## Alternatives considered

- **S3, through one more prefix on the upload role:** the bucket stays the one home of everything fetched. But it needs a Terraform change and an apply. Landing thousands of small objects is also a bulk upload, so it needs a dry run and a confirm flag of its own ([ADR 0005](0005-cloud-sync-in-phase-1.md)).
- **Only in the sync's quiet hours, 2 am to 8 am Auckland:** the run can't take quota from the sync. But the laptop has to be awake at night, and the first run may need several nights.

## Consequences

- `RAW_ROOT` now holds files that are in no bucket. [ADR 0022](0022-make-load-tops-up-a-local-copy.md) says the local copy can be deleted and fetched again. That is still true of the API's files and the export's. Deleted answers are not fetched: `make enrich` asks Spotify for them again.
- The fake raw zone has the same folder. `make fake` writes fake answers into it.
- The phase 3 spec's two questions on the lookups are answered. So is the point ADR 0028 left open: the lookups get no permission in AWS.
- `ingestion/raw_zone.py` gains the folder and the path of an answer. That file is in the sync's Lambda zip, so the next `terraform apply` shows new code for the function. What the sync does is unchanged.
- A 404 is remembered. If Spotify brings a track back, its file has to be deleted by hand before it is asked for again.
- The file's name is the only record of the ID that was asked for. Spotify can answer with another `id`, when it has relinked the track.
- A track has at most one answer: one file, in one of the two folders. An answer carries no fetch time, in its name or beside it. So there is no newest copy to pick among lookups, as there is among the API's plays.
- The first real run has happened. It stopped by design when Spotify answered that the app's quota was used up (a 429 with `QUOTA_EXCEEDED`), and the answers it saved are kept. The rest are looked up in later runs, each picking up where the last stopped.
- The sync's first run after that stop was not refused, going by the function's invocation and error counts alone. Whether its playlist lookups were refused was not checked.
- If the answers ever move to the bucket, that is a new ADR, an upload permission and a top-up for the folder.
