# Heartbeat setup

Needed once, before the sync's schedule goes live. The heartbeat is how I hear that the sync has stopped: a late, dropped or disabled scheduled run is not a failed run, so GitHub sends no email for it. The why is in [ADR 0015](../adr/0015-heartbeat-from-a-ping-service.md).

## Set it up

1. Create an account at [Healthchecks.io](https://healthchecks.io). The free tier is enough for one check. Confirm that at sign-up.
2. Create one check with a simple schedule: **period 30 minutes, grace 90 minutes**. The sync runs every 30 minutes ([ADR 0014](../adr/0014-sync-runs-every-30-minutes.md)), so the alert comes two hours after the last ping. Two missed runs in a row raise no alert, and a third usually does.
3. Add email as the check's alert, to an address I read on my phone.
4. Store the check's ping URL as a repo secret. Run `gh secret set HEARTBEAT_URL` and paste the URL at the prompt, which doesn't echo. Treat the URL as a secret: anyone holding it can send pings in the sync's place. The secret must exist before the schedule is merged: without it the heartbeat step fails and every run goes red.
5. Fire drill, before the schedule is merged. Open the ping URL once in a browser, then leave it. The check goes up, and the alert email should arrive two hours later. This is the only proof the alert reaches me.

Never paste the ping URL into a file, a commit, a pull request or a chat.

## Check it

| Check | Expected |
|---|---|
| Trigger the sync workflow by hand (`gh workflow run sync`) | Goes green, and the check shows a ping at that time |
| `gh run list --workflow sync --event schedule` after the next :17 or :47 | A scheduled run, green. It can start some minutes late |
| Read that run's log | The heartbeat step prints nothing |

## When the alert email arrives

No sync has succeeded for two hours. Plays start leaving the 50-play window after about three hours of non-stop listening, so look the same day.

1. Run `gh run list --workflow sync --limit 10`.
2. **Recent runs are red:** read the failing step's one-line reason with `gh run view <id> --log-failed`.
   - `invalid_grant`: the refresh token has expired. Follow the [Spotify runbook](spotify-api-setup.md).
   - An upload error: check whether the budget action fired ([AWS runbook](aws-setup.md)).
   - Only the heartbeat step failed: the plays are saved. The ping service is down or the secret is wrong. `curl`'s exit code is in the log: 22 is an HTTP error and 28 a timeout.
3. **No recent scheduled runs:** the schedule has stopped. Check with `gh run list --workflow sync --event schedule`, because a run started by hand pings too and can hide this for two hours. Run `gh workflow enable sync`, or re-enable it in the Actions tab. GitHub disables schedules on a public repo after 60 days without activity in the repo.
4. **Runs are green but late or missing:** GitHub is delaying or dropping scheduled runs. Start one by hand with `gh workflow run sync`.
5. Once a run is green, the check goes back up on its own.

Any plays lost show up as a possible gap in `make load`, and the phase 2 export fills them.
