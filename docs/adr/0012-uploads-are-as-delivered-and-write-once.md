# 0012: The sync uploads each response as delivered, and can never overwrite

- **Status:** accepted
- **Date:** 2026-12-09

## Context

The sync landed its files in a local folder. [ADR 0005](0005-cloud-sync-in-phase-1.md) moved it to GitHub Actions and gave the workflow a role that can do one thing: `s3:PutObject` under `raw/`, and only when the request sends `If-None-Match`. It can't read, list, overwrite or delete.

Two choices were left for this step. [ADR 0006](0006-sync-keeps-no-cursor.md) left open whether to gzip each file, and [ADR 0008](0008-sync-fetches-playlist-details.md) left open whether to bundle a run's playlist answers into one file. The upload code raised three more: what does the uploading, how the sync knows to upload, and what happens when an upload fails.

The workflow's logs are public. AWS's error messages quote the bucket's name and the role's ARN, and both hold the account ID.

## Decision

- **As delivered.** Each response is uploaded byte for byte as `.json`: no gzip, and one object per plays response and per playlist answer. The key is `raw/` plus the layout every raw zone already uses, so a plays response is `raw/spotify_api/recently_played/dt=<fetch date>/<fetch time>.json`.
- **boto3, inside the sync.** The sync uploads from memory with one `put_object` call. Nothing is written to the runner's disk first.
- **Write-once.** Every upload sends `If-None-Match: *`, so S3 refuses a name that is taken with a 412. The sync never checks first, because it can't.
- **An explicit switch.** The sync uploads only when `SYNC_TARGET=s3`, which only the workflow sets. Without it, it lands in the local folder as before.
- **boto3 does the retrying:** its standard mode, three attempts in all, with a 5 second connect timeout and a 20 second read timeout.
- **A 412 is read two ways.** On the first attempt it means another response holds this second's name, and the run fails, as it does locally. After a retry it means this upload's own earlier attempt was saved and the answer was lost, so it counts as saved. Only this run writes that name.
- **Quiet logs.** A failed upload prints AWS's short error code, such as `AccessDenied`, or the kind of failure when AWS never answered. It never prints AWS's message. A good upload doesn't print where the file went.

## Alternatives considered

- **Gzip each file:** about 9 times smaller, and DuckDB reads gzip directly. But storage as delivered is about 0.9 GB a year, a few US cents a month. Gzip would put a transform into the one step that can't be redone, change the layout the fake data shares, and objects can't be rewritten if it went wrong.
- **Bundle a run's playlist answers:** fewer tiny objects, but a new file format for the loader and a reversal of ADR 0008, to save storage that costs almost nothing.
- **An AWS CLI step in the workflow:** no new Python dependency. But the CLI prints AWS's own error text into a public log, and the upload logic would sit in shell that pytest can't reach.
- **Upload whenever `RAW_BUCKET` is set:** no new setting. But my laptop sets `RAW_BUCKET` for `make load`, so a run by hand would try to upload with a read-only role.
- **S3 only, no local landing:** one code path, but no way to collect plays by hand if GitHub Actions is down.
- **Our own retry loop,** like the one for Spotify: one style of retry, but more code, and a list of retryable AWS errors to keep up to date.
- **No retry within a run:** the next hourly run asks for the same window anyway, but a busy hour plus one dropped connection would become a gap.

## Consequences

- The project depends on boto3. CI never signs in to AWS: tests answer the S3 client's calls with botocore's `Stubber`.
- Two targets to keep tested. Both go through the same plays and playlist steps, and differ only in the function that saves one file.
- The sync needs two more settings on the workflow, `RAW_BUCKET` and `AWS_REGION`. `RAW_ROOT` isn't needed there.
- The raw zone grows by about 0.9 GB a year, plus a few small playlist objects per run. If that ever matters, compressing is a new ADR and a new prefix, not a rewrite of what is stored.
- Reading a 412 after a retry as saved is only safe while one sync runs at a time. If two runs fetched in the same second, the second could take the first's object for its own. So the workflow must never run two syncs at once (a concurrency group, set when it is built). Two responses fetched in the same second hold the same plays, so even then nothing would be lost.
- The upload can't be proven from my laptop, whose role is read-only by design. The first manual run of the workflow proves it.
- Plays collected by hand in the local raw zone are not in the bucket. Uploading them is a bulk upload, so it is a dry run first (ADR 0005).
