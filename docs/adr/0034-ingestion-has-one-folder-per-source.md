# 0034: `ingestion/` has one folder per source, and what they share stays in the root

- **Status:** accepted
- **Date:** 2026-12-25

## Context

`ingestion/` was one flat folder of 15 files that do three different jobs:

- the API sync, which is the only part that runs in AWS: the auth helper, the sync and the Lambda function's handler.
- the export: its fake, its uploader and its part of the load.
- the track lookups: the lookups themselves, their part of the load and their fake answers.

The rest is used by more than one of them: the raw zone's layout, the loader that `make load` runs, the fake generator that `make fake` runs, the printer of the warehouse's path and the comparison of the two sources.

Nothing in the layout said which file belongs to which job, or which files go into the function's zip.

## Decision

**One folder per source, and what all three share stays in the root.**

```
ingestion/
  __init__.py  raw_zone.py  zones.py  raw_bucket.py  raw_files.py  load.py  fake.py  warehouse_path.py  compare_sources.py
  api/      __init__.py  auth.py  sync_recently_played.py  lambda_handler.py  load_api.py  fake_api.py
  export/   __init__.py  fake_export.py  upload_export.py  load_export.py
  lookups/  __init__.py  enrich_tracks.py  load_tracks.py  fake_tracks.py
```

- `api/` is the sync: its files go into the function's zip, with `ingestion/__init__.py` and `ingestion/raw_zone.py` from the root. The `Makefile` names the zip's files one by one, so a file added to `api/` later is not deployed unless that list names it. The API's part of the load and its fake are two such files.
- `export/` and `lookups/` run on my laptop only.
- The folders were made by a move and nothing else: no file was renamed, no file was split, and no file does anything it didn't do before. A moved file changes in its import lines, and the sync in one number more, how many folders up from its own file the repo is.
- Two files of the root were split afterwards, in a pull request of their own, because each did two jobs under one name (see Consequences). That is a move too: every function, class and constant keeps its name and its body.
- `tests/` keeps its flat layout.

## Why

- **By source.** It is how the docs already describe the pipeline: the API, the export, the lookups. A folder's name now says which job a file is part of.
- **The sync in its source's folder.** The files that run in AWS sit together, and the zip's file list reads as files of `api/` and two files of the root, each under the path it has in the repo. A test holds the list.
- **The shared files in the root.** Each serves more than one source, so it belongs to none of them.

## Alternatives considered

- **A folder for the export and one for the lookups, with the sync's files left in the root.** The function's handler path would not move, so no `terraform apply` would be needed. But the root would then hold the sync's files beside the shared ones, and still not say which is which.
- **Leave it flat.** Nothing to move and nothing to apply. But a reader still has to open a file to learn which job it does, and the zip's file list stays five names picked out of fifteen.

## Consequences

- The Lambda function's handler path gains the folder: `ingestion.api.lambda_handler.handler`. The function needs a new zip and one `terraform apply`, which is to follow the merge. The apply changes the function's code and its handler in place and destroys nothing. Until then the function keeps running the zip it has, on the path it has.
- A run that fails around the apply is caught up by the next one: every run saves the last 50 plays ([ADR 0006](0006-sync-keeps-no-cursor.md)).
- `make package` copies each of the sync's files into the folder it has in the repo, so the zip holds `ingestion/api/` too. It holds six files of `ingestion/` now, with `ingestion/api/__init__.py`, and is still built the same way every time.
- Every `make` target keeps its name, its flags and its output. After the move each ran the same file under its new path. Since the split, `make load` and `make fake` run the two runners (below).
- An import names the folder: `from ingestion.api import sync_recently_played`, `from ingestion.export import upload_export`, `from ingestion.lookups import load_tracks`.
- Two names in the root were misleading: `load_api.py` ran the whole of `make load`, the export's part and the lookups' included, and `fake_api.py` ran the whole of `make fake`. Each is split in two: a runner in the root, `load.py` and `fake.py`, and the API's own part in `api/`, under the old name. `make load` and `make fake` run the runners, and print what they printed. The two parts in `api/` run on my laptop only and stay out of the zip, so the split needs no `terraform apply`.
- `load_api.py` also held what every loader shares. That is three files of the root now, each with one job: `zones.py` is the rule that picks the fake zone or the real one ([ADR 0023](0023-one-rule-picks-the-warehouse.md)), `raw_bucket.py` is what a call to AWS needs first and the copy-down from the bucket, and `raw_files.py` finds raw files and reads them into the warehouse. None of the three imports a loader, so no file imports a file that imports it, and every import is at the top of its file.
