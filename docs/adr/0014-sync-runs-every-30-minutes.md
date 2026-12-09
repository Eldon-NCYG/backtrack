# 0014: The sync runs every 30 minutes

- **Status:** accepted
- **Date:** 2026-12-10
- **Changes:** [ADR 0005](0005-cloud-sync-in-phase-1.md), which ran the sync every hour. Everything else in it stands.

## Context

The API holds only the last 50 plays. That is about three hours of non-stop listening at usual track lengths, and about 100 minutes when the tracks are two minutes long. A play that leaves the window before a sync saves it is gone until the phase 2 export.

[ADR 0005](0005-cloud-sync-in-phase-1.md) ran the sync every hour. GitHub can start a scheduled run late or drop it, most often on the hour. With hourly runs, one dropped run leaves a two-hour gap between syncs. That is inside the window at usual track lengths and outside it for short tracks.

A run costs little. GitHub Actions is free for a public repo, and each run adds one file of about 100 KB to the bucket, kept for good.

## Decision

The sync runs every 30 minutes, at minutes 17 and 47 of every hour, UTC. It is one cron line in `.github/workflows/sync.yml`.

Neither minute is :00, when GitHub is busiest. The heartbeat still alerts after two hours without a successful sync ([ADR 0015](0015-heartbeat-from-a-ping-service.md)), so three runs in a row can go missing before it fires.

## Alternatives considered

- **Every hour,** as ADR 0005 said: half the files and no docs to change. But it survives one dropped run at usual track lengths and none with short tracks, and one dropped run can trip the two-hour alert minutes before the next run clears it.
- **Every 15 minutes:** the most room, about eight dropped runs in a row. But it is four times the files, about 3.6 GB a year, each almost the same as the one before. `make load` rebuilds from every file, so it would be the first thing to get slow.
- **Stay hourly and decide from a week of run history:** it would show how often GitHub really drops a run. But any play lost in that week stays lost until the export, and changing the cadence later is the same one line.

## Consequences

- At usual track lengths, three dropped runs in a row lose nothing. With two-minute tracks, two do. Four in a row during non-stop listening can still lose plays. `make load` flags the gap and the phase 2 export fills it.
- Twice the files: about 1,440 plays responses a month and about 1.8 GB a year as delivered, up from the 0.9 GB in [ADR 0006](0006-sync-keeps-no-cursor.md). Storage is still cents a month.
- `make load` reads twice the files on every full refresh. If that gets slow, it weighs on the open question of reading S3 directly or through a local mirror.
- Consecutive responses overlap more, so more repeats are removed downstream. Nothing about how they are removed changes.
- Runs are 30 minutes apart and a job is stopped after 15, so two runs never overlap.
- Older ADRs still say "the hourly sync". They are left as written.
- The fake data generator still invents one response an hour. The shape of a response doesn't depend on the cadence.
