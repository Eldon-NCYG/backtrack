# 0018: The sync pauses from 2 am to 7 am, Auckland time

- **Status:** accepted
- **Date:** 2026-12-14
- **Changes:** [ADR 0014](0014-sync-runs-every-30-minutes.md), [ADR 0015](0015-heartbeat-from-a-ping-service.md) and [ADR 0016](0016-scheduler-and-lambda-run-the-sync.md). The sync no longer runs in every hour of the day, and its schedule follows Auckland's clock, not UTC. The two minutes, the function and the ping service stand.

## Context

EventBridge Scheduler starts the sync at minutes 17 and 47 of every hour ([ADR 0016](0016-scheduler-and-lambda-run-the-sync.md)). That is 48 runs a day. Each run saves Spotify's last 50 plays as one file of about 100 KB, whether or not anything new was played.

I sleep from 2 am to 7 am. I asked for the pause on 2026-12-14, in my words "because im definitely sleep druing 2 - 7 am". Nothing plays then, so the 10 runs in those hours save 10 files that repeat the one before.

Pausing saves no money. The sync already costs about US$0 inside AWS's free allowances. What it saves is files: about a fifth fewer in the raw zone, and `make load` reads every one of them on a full refresh.

## Decision

The sync does not run from 2 am to 7 am, Auckland time, every day.

- **Schedule:** `cron(17,47 0-1,7-23 * * ? *)` in `Pacific/Auckland`. The hours are midnight and 1 am, then 7 am to 11 pm. Minutes 17 and 47 stay ([ADR 0014](0014-sync-runs-every-30-minutes.md)). The last run of the night is at 1:47 am and the first of the morning is at 7:17 am.
- **Whose clock:** Auckland's, set as the schedule's time zone. My reason: "Auckland clock because I live in auckland." Scheduler follows daylight saving in the zone it is given, so the quiet hours are 2 am to 7 am on my clock all year.
- **The UTC rule still holds:** the convention to store timestamps in UTC is about stored data. A schedule's time zone stores nothing.

Only the schedule's expression and its time zone change in AWS. The function, its roles, the retry policy and the alarm stay as they are.

## Alternatives considered

- **Fixed UTC hours,** `cron(17,47 0-12,18-23 * * ? *)` in UTC: nothing in ADR 0016 is reversed. But New Zealand is 13 hours ahead of UTC in summer and 12 in winter. The quiet hours would be 2 am to 7 am in summer and drift to 1 am to 6 am in winter.
- **Leave it running:** the runs are free and they cover a night that isn't usual. But every usual night adds 10 files that repeat the one before, and they are kept for good.

## Consequences

- The gap between the last run of the night and the first of the morning is 5 hours 30 minutes. Spotify holds only the last 50 plays, a window of 150 minutes of non-stop listening at three minutes a track ([ADR 0014](0014-sync-runs-every-30-minutes.md)). If music plays through the quiet hours, the 7:17 am run sees only the last 50. The older plays are gone until the phase 2 export.
- Daylight saving skips no run and doubles none. New Zealand's clocks go forward at 2 am in late September and back at 3 am in early April. Both are inside the quiet hours, so no run falls on a time that doesn't exist or happens twice.
- On those two nights the real gap is not 5 hours 30 minutes. It is 4 hours 30 minutes in late September and 6 hours 30 minutes in early April.
- 38 runs a day, not 48: about 1,140 plays responses a month and about 1.4 GB a year as delivered, down from 1,440 and 1.8 GB in ADR 0014.
- It reverses ADR 0016's choice of UTC for the schedule. Seen in UTC, the run times now move by an hour twice a year: the 1:47 am run is at 12:47 UTC in summer and 13:47 UTC in winter. The function's logs are stamped in UTC, so that is where it shows.
