# 0018: The sync pauses from 2 am to 8 am, Auckland time

- **Status:** accepted
- **Date:** 2026-12-15
- **Changes:** [ADR 0014](0014-sync-runs-every-30-minutes.md), [ADR 0015](0015-heartbeat-from-a-ping-service.md) and [ADR 0016](0016-scheduler-and-lambda-run-the-sync.md). The sync no longer runs in every hour of the day, and its schedule follows Auckland's clock, not UTC. The heartbeat's check expects its pings at the same times, not every 30 minutes. The two minutes, the function and the ping service stand.
- **Changed by:** [ADR 0020](0020-duckdb-and-dbt-before-the-export.md). The export that fills the gaps is uploaded and loaded in phase 3, not phase 2.

## Context

EventBridge Scheduler starts the sync at minutes 17 and 47 of every hour ([ADR 0016](0016-scheduler-and-lambda-run-the-sync.md)). That is 48 runs a day. Each run saves Spotify's last 50 plays as one file of about 100 KB, whether or not anything new was played.

I asked for the pause on 2026-12-14, from 2 am to 7 am, in my words "because im definitely sleep druing 2 - 7 am". On 2026-12-15 I moved its end to 8 am, in my words "how about we do 2am to 8 am". That is 12 runs a night. When nothing plays in those hours, each one saves a file that repeats the one before.

Pausing saves no money. The sync already costs about US$0 inside AWS's free allowances. What it saves is files: a quarter fewer in the raw zone, and `make load` reads every one of them on a full refresh.

The heartbeat's check expects a ping every 30 minutes ([ADR 0015](0015-heartbeat-from-a-ping-service.md)). Left as it is, it would email me every night at about 3:47 am, two hours after the last run.

## Decision

The sync does not run from 2 am to 8 am, Auckland time, every day.

- **Schedule:** `cron(17,47 0-1,8-23 * * ? *)` in `Pacific/Auckland`. The hours are midnight and 1 am, then 8 am to 11 pm. Minutes 17 and 47 stay ([ADR 0014](0014-sync-runs-every-30-minutes.md)). The last run of the night is at 1:47 am and the first of the morning is at 8:17 am.
- **Whose clock:** Auckland's, set as the schedule's time zone. My reason: "Auckland clock because I live in auckland." Scheduler follows daylight saving in the zone it is given, so the quiet hours are 2 am to 8 am on my clock all year.
- **The UTC rule still holds:** the convention to store timestamps in UTC is about stored data. A schedule's time zone stores nothing.
- **Heartbeat:** the same check moves from a period of 30 minutes to a cron schedule, `17,47 0-1,8-23 * * *`, time zone `Pacific/Auckland`, with the same 90 minutes of grace. A cron schedule tells the service the times to expect a ping at. The check is edited in place, so its ping URL stays. It is switched before the schedule changes, which is safe: a check that gets more pings than it expects stays up. In running hours the alert still comes two hours after the last ping. After the quiet hours it comes at 9:47 am if the 8:17 am run never arrives.
- **A late night:** on a night I'm still up and listening after 2 am, I start one run by hand before bed. It is one line in the AWS runbook and no code.

Only the schedule's expression and its time zone change in AWS. The function, its roles, the retry policy and the alarm stay as they are. The alarm counts a period with no runs as fine, so the quiet hours don't set it off.

## Alternatives considered

- **Fixed UTC hours,** `cron(17,47 0-12,19-23 * * ? *)` in UTC: nothing in ADR 0016 is reversed. But New Zealand is 13 hours ahead of UTC in summer and 12 in winter. The quiet hours would be 2 am to 8 am in summer and drift to 1 am to 7 am in winter.
- **Keep the check's simple schedule and widen the grace to 6 hours:** one number to change. But the alert would then come six and a half hours after the last sync at any time of day, long after plays have left the 150-minute window.
- **No line for a late night:** accept the gap, which `make load` flags and the phase 2 export fills. But the hand run is one line in a runbook and no code, and it keeps the plays.
- **Leave it running:** the runs are free and they cover a night that isn't usual. But every usual night adds 12 files that repeat the one before, and they are kept for good.

## Consequences

- The gap between the last run of the night and the first of the morning is 6 hours 30 minutes. Spotify holds only the last 50 plays, a window of 150 minutes of non-stop listening at three minutes a track ([ADR 0014](0014-sync-runs-every-30-minutes.md)). If music plays through the quiet hours and no run is started by hand, the 8:17 am run sees only the last 50. The older plays are gone until the phase 2 export.
- Daylight saving skips no run and doubles none. New Zealand's clocks go forward at 2 am in late September and back at 3 am in early April. Both are inside the quiet hours, so no run falls on a time that doesn't exist or happens twice.
- On those two nights the real gap is not 6 hours 30 minutes. It is 5 hours 30 minutes in late September and 7 hours 30 minutes in early April.
- 36 runs a day, not 48: about 1,080 plays responses a month and about 1.3 GB a year as delivered, down from 1,440 and 1.8 GB in ADR 0014.
- It reverses ADR 0016's choice of UTC for the schedule. Seen in UTC, the run times now move by an hour twice a year: the 1:47 am run is at 12:47 UTC in summer and 13:47 UTC in winter. The function's logs are stamped in UTC, so that is where it shows.
- After the quiet hours the heartbeat's alert comes at 9:47 am, 8 hours after the last sync, if the 8:17 am run never arrives. In running hours it is still two hours.
- The phase 1 spec's promise of an alert after two hours without a sync now holds in running hours only.
- A run started by hand in the quiet hours pings too. The check takes it, and next expects the 8:17 am run as before.
- The older ADRs are left as written. The next three points say what each stops describing.
- [ADR 0014](0014-sync-runs-every-30-minutes.md) no longer describes the hours the sync runs in (every hour, UTC) or how many files it saves (1,440 a month and 1.8 GB a year). The 30 minutes between runs and the two minutes stand.
- [ADR 0015](0015-heartbeat-from-a-ping-service.md) no longer describes the check's schedule (a ping every 30 minutes) or when the alert comes after the quiet hours. The service, the grace and the two hours in running hours stand.
- [ADR 0016](0016-scheduler-and-lambda-run-the-sync.md) no longer describes the schedule's expression or its clock (`cron(17,47 * * * ? *)` in UTC), or its count of 1,440 invocations a month. The rest of it stands.
