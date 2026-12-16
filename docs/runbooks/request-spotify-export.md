# Runbook: request the Spotify export

The export is phase 3's input: phase 3 uploads it to the S3 raw zone and loads it ([ADR 0020](../adr/0020-duckdb-and-dbt-before-the-export.md)).

**When to ask:** during phase 2, after the sync has started, so it arrives before phase 3 starts. An export requested after the sync started overlaps the API data, so it fills any gaps the sync left.

1. In a web browser (not the app), go to spotify.com/account/privacy and log in.
2. Under **Download your data**, tick **Extended streaming history**. The other options can stay unticked.
3. Click **Request data**, then confirm using the link in the email Spotify sends.
4. Wait for the second email. Spotify says up to 30 days; it's usually a few days. The download link expires, so download it soon.
5. Unzip it and copy the `Streaming_History_Audio_*.json` files into `data/export/`.
6. Run the uploader dry first (phase 3, step 3). Check that the printed date range starts when you expect and ends after the first sync, then upload with the confirm flag (phase 3, step 4). It drops `ip_addr` before anything leaves the laptop.

Never commit these files. `data/` is gitignored.
