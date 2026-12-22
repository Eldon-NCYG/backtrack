# 0027: The export lands in one folder per delivery, and only its audio files go up

- **Status:** accepted
- **Date:** 2026-12-22
- **Changes:** [ADR 0003](0003-full-refresh-export-loader.md). The loader still rebuilds `raw.plays_export` from scratch on every run, and no longer rebuilds the raw zone folder: the raw zone is write-once now, so the loader tops up its local copy of it.

## Context

Phase 3 puts the lifetime export in the raw zone, beside the API plays. Its spec left one question open: what prefix and file layout does the export get in the bucket?

What was already fixed:

- The bucket's keys start `raw/`. The sync's files sit under `raw/spotify_api/`, a folder per fetch date, and `make load` lists that folder only ([ADR 0022](0022-make-load-tops-up-a-local-copy.md)).
- The bucket is write-once ([ADR 0012](0012-uploads-are-as-delivered-and-write-once.md)). A name that is taken can't be written again, and nothing in daily use can delete an object.
- An export is a complete lifetime snapshot ([ADR 0003](0003-full-refresh-export-loader.md)). A newer one holds everything an older one does, plus more.

What the download looks like. Only file names, sizes, field names and types were read, never values:

- The audio files are named `Streaming_History_Audio_<year>.json` or `Streaming_History_Audio_<year>_<n>.json`. Each is a JSON array of records.
- The same folder also holds video files, `Streaming_History_Video_*.json`, and a PDF.

ADR 0003 was written when the raw zone was a folder on my laptop. It says the loader "rebuilds the raw zone folder and `raw.plays_export` from scratch on every run". A loader can't rebuild a zone it can only read.

Two questions: where do an export's files go in a raw zone, and which of its files go?

## Decision

- **One folder per delivery.** In the bucket an export file is `raw/spotify_export/streaming_history/delivered=<YYYY-MM-DD>/<file name as Spotify sent it>`. The date is the day Spotify delivered that export. Every raw zone uses the same layout under its own root, and `ingestion/raw_zone.py` holds it in one function, as it holds the API's.
- **The file name is kept.** Each file goes up under the name Spotify gave it, so an object can always be matched to the file it came from.
- **The loader reads the newest delivery only.** A lifetime export holds everything the one before did, so reading two would count plays twice. An older delivery stays in the bucket and is never read.
- **Audio only.** Only the `Streaming_History_Audio_*.json` files go up. The video files and the PDF are left out, and the uploader's dry run will count them.
- **The loader rebuilds the table, not the raw zone.** It rebuilds `raw.plays_export` from scratch on every run, as ADR 0003 decided. The raw zone is write-once, so the loader never rebuilds a folder in it: it tops up its local copy of the export's files, the way it does the API's (ADR 0022), and loads from that.

## Why

I picked both on 2026-12-22: the layout from three options, and the files from two. Each time I took the recommendation and gave no reason of my own. The recommendation's reasons:

- A second export gets a folder of its own. It can never meet a name that is taken, in a zone where a taken name can't be written.
- The files don't split cleanly by year, so a folder per year would not say what is in it.
- The [runbook](../runbooks/request-spotify-export.md) and [the data sources doc](../data-sources.md) already name the audio files only.

## Alternatives considered

- **One folder per year:** it would look like the API's folder per fetch date. But the files don't split cleanly by year, and a second export would collide on the same names.
- **A flat folder:** the simplest layout. A second export would collide too, and its upload would fail on every name the first one took.
- **Audio and video:** Nothing from the export would be lost. But nothing in the plan reads the video plays, and the docs already name the audio files only.

## Consequences

- [ADR 0003](0003-full-refresh-export-loader.md) gains a `Changed by` pointer to this ADR. Its full refresh of `raw.plays_export` stands.
- The phase 3 spec's question on the prefix and layout is answered.
- The loader can find the newest delivery from the folder names alone: dates written this way sort as text.
- The delivery date isn't in the files, so the uploader has to be told it. How is decided when the uploader is built.
- A second export costs a second folder's storage, and the first is never read again. Nothing deletes it.
- The video plays are in the download only. If the download is deleted, they are gone until Spotify makes a new export.
- `ingestion/raw_zone.py` is one of the files in the sync function's zip. The next `terraform apply` gives the function new code: the same sync, plus a path function it never calls.
- `make load` lists `raw/spotify_api/` only, so the export's objects are invisible to it until the export loader is built (phase 3, step 5).
- The fake export follows the same split. `make fake` writes a fake download, with a made-up `ip_addr`, beside the fake raw zone. The fake raw zone gets the copy with `ip_addr` dropped, under this layout, when the uploader is built.
