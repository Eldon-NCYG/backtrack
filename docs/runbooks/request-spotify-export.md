# Runbook: request the Spotify export, and upload it

The export is phase 3's input: phase 3 uploads it to the S3 raw zone and loads it ([ADR 0020](../adr/0020-duckdb-and-dbt-before-the-export.md)).

**When to ask:** during phase 2, after the sync has started, so it arrives before phase 3 starts. An export requested after the sync started overlaps the API data, so it fills any gaps the sync left.

## Request it

1. In a web browser (not the app), go to spotify.com/account/privacy and log in.
2. Under **Download your data**, tick **Extended streaming history**. The other options can stay unticked.
3. Click **Request data**, then confirm using the link in the email Spotify sends.
4. Wait for the second email. Spotify says up to 30 days; it's usually a few days. The download link expires, so download it soon. Note the day that email comes: it is the export's delivery date.
5. Unzip it.

Never commit these files. `data/` is gitignored.

## Upload it

The uploader is `make upload` (phase 3, step 3). It drops `ip_addr` before anything leaves the laptop: each audio file is cleaned here, and every run first proves, on every file, that the cleaned copy is the original with that one field dropped and nothing else changed. One file that fails stops the run before it talks to AWS.

It uses the upload permission (phase 3, step 2), which is applied, and needs its profile's name in `.env` as `UPLOAD_PROFILE`: `backtrack-upload`, the upload-only profile the [AWS runbook](aws-setup.md) sets up. The real upload is done once (phase 3, step 4). Mine has landed and passed its check. Objects in the bucket can't be changed or removed afterwards, so read the dry run before confirming.

1. **Copy the audio files.** Copy the `Streaming_History_Audio_*.json` files from the unzipped folder into `data/export/`. The video files and the PDF stay behind: only the audio files go up ([ADR 0027](../adr/0027-one-folder-per-export-delivery.md)).
2. **Set the delivery date.** In `.env`, set `EXPORT_DELIVERED` to the day of the second email, written `YYYY-MM-DD`. It names the delivery's folder in the bucket. There is no default, and the uploader stops without it. It also stops if the date is earlier than the newest play in the files: the folder can't be renamed once it is written, so check the year.
3. **Sign in.** `aws login --profile backtrack-admin`, if the last sign-in has expired. Never run `aws login` with any other profile.
4. **Dry run.** `make upload`. It reads, cleans and proves every file, prints what would go up, and sends nothing. It makes no call to AWS.
5. **Read what it printed.** Stop if a line is not what you expect:
   - **Files to upload:** the number of audio files in the download.
   - **Files left out:** none, or only files you copied by mistake, such as a video file. A hidden file, such as the `.DS_Store` a Mac leaves in a folder, is not counted and never goes up.
   - **Total size after cleaning** and **Estimated cost:** a little under the size of the files on disk, and cents a month.
   - **Destination:** `raw/spotify_export/streaming_history/delivered=<the date you set>/`.
   - **Rows** and **Date range:** the range starts when you first used Spotify and ends after the first sync.
6. **Confirm.** `make upload CONFIRM=1`. It proves every file again, then sends one upload per file. S3 refuses a name that is already taken, and the uploader counts that file as already there and goes on. So a run that stopped part-way is finished by running the same command again.
7. **Check.** `make upload CHECK=1`. It reads the delivery's folder back with the read-only profile: the object names must match the file names, each object must be byte for byte the file as cleaned here, and no object holds `ip_addr`. It downloads every object in the folder to look, one with no file here too, and says so if one was too big to read. It must end with `Check passed`. This check, not the upload's exit code, is what says the upload is right.

Keep the download until the export has been loaded and its row count and date range match the dry run's (phase 3, step 5). It still holds `ip_addr`, so it is deleted after that, by hand. My real export has been loaded, the two matched, and its download is deleted.

`make load` is that load. With the read-only profile it tops up the local copy of the raw zone with the export's files, then builds `raw.plays_export` from the newest delivery and prints its row count, its date range and a profile of it: the podcast share, the nulls by field and the exact duplicates. `make load OFFLINE=1` skips the top-up and loads the copy that is already here. If a top-up stops part-way through a delivery, the copy here is marked as incomplete (a file named `incomplete.mark` in the delivery's folder) and no load reads it: run `make load` again without `OFFLINE=1`, and the top-up finishes the copy and takes the mark away.

To try any of this without real plays, add `FAKE=1`: `make upload FAKE=1`, `make upload FAKE=1 CONFIRM=1` and `make upload FAKE=1 CHECK=1` work on the fake export `make fake` wrote and the fake raw zone, and never reach AWS.

## If the upload was wrong

A wrong delivery date, a file that should not have gone up, or a check that fails. While the download is still on the laptop it can be put right:

1. I remove the delivery's folder from the bucket myself, by hand, in the console, with the admin sign-in. The bucket keeps versions, so this means deleting every version of each object in the folder, not only the object: a plain delete leaves the old version behind.
2. Then the upload again, under the same date: dry run, confirm, check.

`make load` only adds to its local copy of the raw zone, so a delivery it has already copied down stays on the laptop. If a wrong delivery was copied down, I delete its folder from the local copy (`RAW_ROOT`) by hand as well, before the next load: the loader reads the newest delivery it finds there.

This is the one exception to "never delete from the raw zone". No coding agent ever does it, and no role the pipeline uses can.

Once the download has been deleted there is nothing left to upload again. A wrong delivery then means a new export from Spotify, which lands under its own date, in a folder of its own.
