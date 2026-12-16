# Phase 2: export to S3

**Goal:** the lifetime extended streaming history sits in the S3 raw zone beside the API plays, with no `ip_addr`.

The export is the only copy of the plays from before the first sync. Uploading it puts it in the raw zone with the API plays, so [phase 3](phase-3-duckdb-and-dbt.md) loads both from one place ([ADR 0019](../adr/0019-five-phases-each-ending-in-something-that-works.md)). The bucket is storage, so `ip_addr` is dropped before the upload, not at load time. Nothing is loaded into the warehouse in this phase.

## Before starting

The export ([runbook](../runbooks/request-spotify-export.md)). It must be requested after the sync started, so the two overlap and the export fills any gaps the sync left. Mine was requested after the sync started, and it has arrived.

## Scope

| Step | Deliverable | Acceptance criteria |
|---|---|---|
| 1 | A fake export | The fake data generator (`make fake`) also writes files in the export's format, inside the fake-data raw zone, so the uploader is built and tested without real plays. Its records carry a made-up `ip_addr`, so a test can prove the uploader drops it. |
| 2 | An upload permission | Terraform lets my laptop upload to one export prefix only, with no delete and no overwrite: write-once, as in [ADR 0012](../adr/0012-uploads-are-as-delivered-and-write-once.md). The [AWS runbook](../runbooks/aws-setup.md)'s checks gain one: the laptop can upload to the export prefix and nowhere else. |
| 3 | The uploader | It reads the downloaded export from a folder under `data/` (`EXPORT_GLOB`) and drops `ip_addr` from every record before anything leaves the laptop. Each file otherwise goes up as delivered, as the sync's responses do. It runs dry by default, printing the file count, total size and estimated monthly cost, and uploads only with a confirm flag ([ADR 0005](../adr/0005-cloud-sync-in-phase-1.md)'s rule for bulk uploads). A name already taken fails. On my laptop it prints the row count and date range, and nothing about plays goes anywhere public. Tested on the fake export. |
| 4 | Upload | The real export, uploaded once after a dry run. The runbook's check then confirms that the object count matches the file count and that no object holds `ip_addr`. |

## Done when

Every file of the real export is in the raw zone with no `ip_addr`, uploaded once after a dry run, and the runbook's check confirms both.

## Out of scope

- Loading the export into DuckDB, including `raw.plays_export` (phase 3).
- Track lookups for the tracks only the export has (phase 3), and genres and weather (phase 4).
- Photos and location (phase 5).

## Open questions

- What prefix and file layout does the export get in the bucket? Objects are write-once, so a second export later needs a prefix of its own.
- Is any other field dropped too, such as the user agent or `conn_country`?
- What happens to the downloaded original, which still holds `ip_addr`, after the upload?
- Does the upload use the laptop's read role with one more permission, or a separate upload role?
