# Runbook: set up Spotify API access

Needed once before the phase 1 sync can run, then again every 6 months.

The sync workflow is a phase 1 week 3 deliverable. Steps 1 to 5 can be done before it exists. The sync runs on GitHub Actions ([ADR 0005](../adr/0005-cloud-sync-in-phase-1.md)), so the credentials end up in two places: `.env` for `make auth`, and GitHub Actions secrets for the workflow.

## First time

1. Check the account has Spotify Premium. Development mode apps stop working without it.
2. Go to developer.spotify.com/dashboard and create an app. The name doesn't matter. Tick **Web API**. Set the redirect URI to `http://127.0.0.1:8888/callback`. Spotify rejects `localhost`.
3. Copy `.env.example` to `.env`. Paste the app's client ID and client secret into `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET`.
4. Run `make auth`. It opens Spotify's consent page asking for three permissions, all read-only: `user-read-recently-played`, `playlist-read-private` and `playlist-read-collaborative`. Approve it. A refresh token from before 2026-11-30 has only the first, so run `make auth` again to replace it. The helper saves the refresh token into `SPOTIFY_REFRESH_TOKEN` in `.env` itself and never prints it. Check that its last line reads `API check: Spotify answered the recently played request (HTTP 200).`
5. Run `make sync`. It should print `Sync ok: saved 1 response to ...`, and that file should exist under `RAW_ROOT`. It prints nothing about the plays themselves: open the file to see them. The details of the playlists they were started from land beside it, under `spotify_api/playlists/`.
6. Once the sync workflow exists, store the three values as GitHub Actions secrets. Run `gh secret set SPOTIFY_REFRESH_TOKEN` and paste the value at the prompt, which doesn't echo. Do the same for `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET`.
7. Trigger the sync workflow by hand and check it goes green. Then run `make load` and check that the printed row count is up to 50 and the date range ends today.

## Every 6 months

The refresh token expires 6 months after step 4, and using it doesn't extend it. Set a calendar reminder for 5 months.

1. Run `make auth` again. It replaces `SPOTIFY_REFRESH_TOKEN` in `.env`.
2. Update the GitHub secret: `gh secret set SPOTIFY_REFRESH_TOKEN`.
3. Trigger the sync workflow by hand and check it goes green.

If the sync starts failing with `invalid_grant`, the token has expired or been revoked. GitHub emails you about the failed run, and after two hours the heartbeat does too ([runbook](heartbeat-setup.md)). Re-authorise the same day: every hour it's down risks plays falling out of the 50-play window.

## Rules

- Never commit `.env`. It's gitignored.
- Never paste the client secret or refresh token into an issue, a commit message, a log or a chat.
- Never put them in a workflow file or a repo variable. Secrets only.
- If the client secret leaks, reset it from the app's settings on the dashboard, then repeat steps 3 to 7.
