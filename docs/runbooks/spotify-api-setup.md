# Runbook: set up Spotify API access

Needed once before the phase 1 sync can run, then again every 6 months.

The sync is a phase 1, step 3 deliverable. Steps 1 to 5 can be done before it exists. EventBridge Scheduler starts a Lambda function that runs the sync ([ADR 0016](../adr/0016-scheduler-and-lambda-run-the-sync.md)). A GitHub Actions workflow ran it first ([ADR 0005](../adr/0005-cloud-sync-in-phase-1.md)), and it stays as a fallback started by hand until the clean-up, a later pull request that deletes it and its secrets. So the credentials live in three places: `.env` for `make auth`, AWS Parameter Store for the function and, until the clean-up, GitHub Actions secrets for the workflow.

## First time

1. Check the account has Spotify Premium. Development mode apps stop working without it.
2. Go to developer.spotify.com/dashboard and create an app. The name doesn't matter. Tick **Web API**. Set the redirect URI to `http://127.0.0.1:8888/callback`. Spotify rejects `localhost`.
3. Copy `.env.example` to `.env`. Paste the app's client ID and client secret into `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET`.
4. Run `make auth`. It opens Spotify's consent page asking for three permissions, all read-only: `user-read-recently-played`, `playlist-read-private` and `playlist-read-collaborative`. Approve it. A refresh token from before 2026-11-30 has only the first, so run `make auth` again to replace it. The helper saves the refresh token into `SPOTIFY_REFRESH_TOKEN` in `.env` itself and never prints it. Check that its last line reads `API check: Spotify answered the recently played request (HTTP 200).`
5. Run `make sync`. It should print `Sync ok: saved 1 response to ...`, and that file should exist under `RAW_ROOT`. It prints nothing about the plays themselves: open the file to see them. The details of the playlists they were started from land beside it, under `spotify_api/playlists/`.
6. Once the sync function exists, put the three values into its Parameter Store parameters, the way "Putting the values in" in the [AWS runbook](aws-setup.md) describes. The fallback workflow reads its own copies from the repo secrets, so until the clean-up store them there too: run `gh secret set SPOTIFY_REFRESH_TOKEN` and paste the value at the prompt, which doesn't echo. Do the same for `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET`.
7. Check the next scheduled run, at the next :17 or :47 past the hour (Auckland time, never from 2 am to 8 am), the way "The first scheduled run" in the AWS runbook describes. Then run `make load` and check that the printed row count is up to 50 and the date range ends today.

## Every 6 months

The refresh token expires 6 months after step 4, and using it doesn't extend it. Set a calendar reminder for 5 months.

1. Run `make auth` again. It replaces `SPOTIFY_REFRESH_TOKEN` in `.env`.
2. Replace the value of the parameter `/backtrack/sync/spotify_refresh_token`, the way "Putting the values in" in the [AWS runbook](aws-setup.md) describes. The function reads its parameters at the start of every run, so the next run uses the new token.
3. Update the repo secret too, until the clean-up: `gh secret set SPOTIFY_REFRESH_TOKEN`. The fallback workflow reads that copy.
4. Check the next scheduled run, at the next :17 or :47 past the hour (Auckland time, never from 2 am to 8 am), the way "The first scheduled run" in the AWS runbook describes. A workflow run started by hand is not the check: it proves the repo secret, not the parameter the function reads.

If the sync starts failing with `invalid_grant`, the token has expired or been revoked. The alarm, `backtrack-sync-errors`, emails you about the failed run ([AWS runbook](aws-setup.md)), and after two hours the heartbeat does too ([runbook](heartbeat-setup.md)). Re-authorise the same day: every hour it's down risks plays falling out of the 50-play window.

## Rules

- Never commit `.env`. It's gitignored.
- Never paste the client secret or refresh token into an issue, a commit message, a log or a chat.
- Never put them in a workflow file or a repo variable. Secrets only.
- If the client secret leaks, reset it from the app's settings on the dashboard, then repeat steps 3 to 7.
