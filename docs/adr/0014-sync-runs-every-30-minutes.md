# 0014: The sync runs every 30 minutes

- **Status:** accepted
- **Date:** 2026-12-10
- **Changes:** [ADR 0005](0005-cloud-sync-in-phase-1.md), which ran the sync every hour. Everything else in it stands.
- **Changed by:** [ADR 0016](0016-scheduler-and-lambda-run-the-sync.md). The schedule moves from the cron line in `sync.yml` to EventBridge Scheduler. The cadence and the two minutes stand.
- **Changed by:** [ADR 0018](0018-sync-pauses-from-2-to-8-am.md). The sync pauses from 2 am to 8 am, and its hours are read on Auckland's clock, not UTC.
- **Changed by:** [ADR 0020](0020-duckdb-and-dbt-before-the-export.md). The export that fills the gaps is uploaded and loaded in phase 3, not phase 2.

## Context

The API holds only the last 50 plays. That is 150 minutes of non-stop listening at three minutes a track, and 100 minutes at two. A play that leaves the window before a sync saves it is gone until the phase 2 export.

[ADR 0005](0005-cloud-sync-in-phase-1.md) ran the sync every hour. GitHub can start a scheduled run late or drop it, most often on the hour. With hourly runs, one dropped run leaves a two-hour gap between syncs. That is inside the window at three-minute tracks and outside it at two-minute tracks.

A run costs little. GitHub Actions is free for a public repo, and each run adds one file of about 100 KB to the bucket, kept for good.

## Decision

The sync runs every 30 minutes, at minutes 17 and 47 of every hour, UTC. It is one cron line in `.github/workflows/sync.yml`.

Neither minute is :00, when GitHub is busiest. The heartbeat still alerts after two hours without a successful sync ([ADR 0015](0015-heartbeat-from-a-ping-service.md)), so two runs in a row can go missing without an alert. A third usually trips it.

## Alternatives considered

- **Every hour,** as ADR 0005 said: half the files and no docs to change. But it survives one dropped run at three-minute tracks and none at two-minute tracks, and one dropped run can trip the two-hour alert minutes before the next run clears it.
- **Every 15 minutes:** the most room, nine dropped runs in a row at three-minute tracks. But it is four times the files, about 3.6 GB a year, each almost the same as the one before. `make load` rebuilds from every file, so it would be the first thing to get slow.
- **Stay hourly and decide from a week of run history:** it would show how often GitHub really drops a run. But any play lost in that week stays lost until the export, and changing the cadence later is the same one line.

## Consequences

- After a number of dropped runs in a row, the gap between two syncs is 30 minutes times that number plus one. At three-minute tracks, four dropped runs in a row lose nothing and a fifth loses plays. At two-minute tracks, two dropped runs in a row lose nothing and a third loses plays. A run that starts late eats into that room.
- When plays are lost, `make load` flags the gap and the phase 2 export fills it.
- Twice the files: about 1,440 plays responses a month and about 1.8 GB a year as delivered, up from the 0.9 GB in [ADR 0006](0006-sync-keeps-no-cursor.md). Storage is still cents a month.
- `make load` reads twice the files on every full refresh. If that gets slow, it weighs on the open question of reading S3 directly or through a local mirror.
- Consecutive responses overlap more, so more repeats are removed downstream. Nothing about how they are removed changes.
- Runs are 30 minutes apart and a job is stopped after 15, so two runs never overlap.
- Older ADRs still say "the hourly sync". They are left as written.
- The fake data generator still invents one response an hour. The shape of a response doesn't depend on the cadence.
