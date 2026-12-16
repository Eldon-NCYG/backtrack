# Heartbeat setup

Needed once, before the sync's schedule goes live. The heartbeat is how I hear that the sync has stopped. A failed run emails me through the alarm, `backtrack-sync-errors` ([AWS runbook](aws-setup.md)). A run that never started is not a failed run, so the alarm stays quiet and the heartbeat covers it. The why is in [ADR 0015](../adr/0015-heartbeat-from-a-ping-service.md), and since [ADR 0016](../adr/0016-scheduler-and-lambda-run-the-sync.md) the sync's Lambda function sends the ping.

## Set it up

1. Create an account at [Healthchecks.io](https://healthchecks.io). The free tier is enough for one check. Confirm that at sign-up.
2. Create one check with a cron schedule: **cron expression `17,47 0-1,8-23 * * *`, time zone `Pacific/Auckland`, grace 90 minutes**. A cron schedule tells the service the times to expect a ping at, and the grace is how long after one of those times it waits before it alerts. These are the sync's times: every 30 minutes ([ADR 0014](../adr/0014-sync-runs-every-30-minutes.md)), except from 2 am to 8 am ([ADR 0018](../adr/0018-sync-pauses-from-2-to-8-am.md)). In running hours the alert comes two hours after the last ping. Two missed runs in a row raise no alert, and a third usually does. After the quiet hours it comes at 9:47 am if the 8:17 am run never arrives. Confirm when editing the check that the plan in use allows cron schedules. The check began with a simple schedule, period 30 minutes: edit that check in place, so its ping URL stays, and do it before the schedule's change is applied. A cron check that gets more pings than it expects stays up.
3. Add email as the check's alert, to an address I read on my phone.
4. Store the check's ping URL in its Parameter Store parameter, `/backtrack/sync/heartbeat_url`, the way "Putting the values in" in the [AWS runbook](aws-setup.md) describes. The function reads it there and pings after each successful sync. Treat the URL as a secret: anyone holding it can send pings in the sync's place. The parameter must hold the URL before the schedule goes live: without it every run fails. The repo secret stays until the clean-up, for the fallback workflow: run `gh secret set HEARTBEAT_URL` and paste the URL at the prompt, which doesn't echo.
5. Fire drill, before the schedule goes live. Open the ping URL once in a browser, then leave it. The check goes up, and the alert email should arrive 90 minutes after the next time on the check's schedule passes with no ping: within two hours in running hours, and at 9:47 am after a ping in the quiet hours. This is the only proof the alert reaches me.

Never paste the ping URL into a file, a commit, a pull request or a chat.

## Check it

| Check | Expected |
|---|---|
| The check's page, after the next :17 or :47 past the hour (Auckland time, never from 2 am to 8 am) | A ping from the function's scheduled run. Nobody started it |
| The function's log for that run ("The first scheduled run" in the [AWS runbook](aws-setup.md)) | The sync's one line, `Sync ok: saved 1 response.`, and no URL |
| The fallback, until the clean-up: trigger the sync workflow by hand (`gh workflow run sync`) | Goes green, and the check shows a ping at that time |

## When the alert email arrives

No sync has succeeded for two hours. An alert at 9:47 am means the morning's first run, at 8:17 am, never arrived. No ping from 1:47 am to 8:17 am is normal and raises no alert: the sync pauses then ([ADR 0018](../adr/0018-sync-pauses-from-2-to-8-am.md)). Plays start leaving the 50-play window after about three hours of non-stop listening, so look the same day.

1. Look for an email from the alarm, `backtrack-sync-errors`, in the alert inbox. It sorts the next two steps: the alarm emails when a run fails, and stays quiet when no run starts.
2. **The alarm emailed too:** runs start and fail. Read the sync's one-line reason in the function's log ("Its logs" in the [AWS runbook](aws-setup.md) says where). It sits just above the error the run ends with.
   - `invalid_grant`: the refresh token has expired. Follow the [Spotify runbook](spotify-api-setup.md).
   - An upload error: S3 refused the file. A run already going when the budget action fires ends this way, so check whether it fired ("About the budget action" in the AWS runbook). After that no run starts, which is step 3.
   - `Could not read the parameters` or `Missing or empty in Parameter Store`: a value is missing, or the function's role can't read it. "Putting the values in" in the AWS runbook says how to fill them.
   - `The plays are saved, but the heartbeat ping failed`: the plays are saved. The ping service is down or the URL in its parameter is wrong. The line ends with the last result: an HTTP status or the kind of error.
3. **No alarm email:** no run has started, so nothing failed. Either the schedule is paused, or the budget action has blocked the schedule's role and EventBridge Scheduler can't start the function. GitHub has nothing to re-enable: it schedules nothing since the cutover.
   - Check the schedule's state in the console. It should be enabled, and "Pausing it" in the AWS runbook says how to switch it back on.
   - Check Scheduler's metrics in CloudWatch, in the `AWS/Scheduler` namespace. They show whether it tried to start a run and whether the attempt failed.
   - If the budget action fired, AWS Budgets emailed the alert inbox too. "About the budget action" in the AWS runbook says how to lift the block.
4. **Meanwhile, until the clean-up,** fill the gap with the fallback: `gh workflow run sync`. It uses the same refresh token, and the budget action blocks its role too, so it helps only when the fault is in the function or the schedule. A run started by hand pings too, so it can hide a stopped schedule for two hours, or until 9:47 am when it ran in the quiet hours: the check going back up doesn't mean the schedule is fixed.
5. Once a run succeeds, the check goes back up on its own.

Any plays lost show up as a possible gap in `make load` (phase 3), and the phase 2 export fills them.
