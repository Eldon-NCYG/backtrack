# Run Backtrack

How to run the project on a laptop, on made-up data or on your own. What the project is and why is in the [README](../../README.md), and how the pieces fit is in [architecture.md](../architecture.md).

## Commands

Needs [uv](https://docs.astral.sh/uv/) and `make`. uv installs the pinned Python (3.12) itself. The dashboard also needs Node 24 and npm.

To try it with no Spotify or AWS account, run `make setup`, `make fake`, `make all` and `make dashboard`, in that order.

```bash
make setup      # virtualenv + dependencies
make fake       # generate fake API responses, a fake export and fake track answers (kept apart from real data)
make load       # load the raw zone into the warehouse's raw tables (safe to re-run)
make build      # build and test the dbt models on the warehouse `make load` filled
make all        # make load, then make build
make dashboard-build  # build the dashboard's static site in dashboard/build from that warehouse (the first run installs the Node packages)
make dashboard  # build the dashboard, then serve it at http://127.0.0.1:8000
make compare    # how the two sources compare where they overlap, in counts and shares (writes nothing)
make detail-shape  # print `yes` or `no`: would one built page for each artist, song and playlist be more pages than build in five minutes? (reads the warehouse `make build` built, writes nothing)
make test       # pytest
make lint       # ruff

# For your own data. Not needed to try the project.
make auth       # one-off: authorise the Spotify app and get a refresh token
make sync       # what the Lambda function runs: save the recent plays to the raw zone
make package    # build build/sync.zip, the sync packaged as a Lambda function
make upload     # dry run of the export's upload
make enrich     # dry run of the track lookups: how many tracks only the export has still have no answer
```

## Options

| Option | Works with | What it does |
|---|---|---|
| `FAKE=1` | `load`, `build`, `all`, `compare`, `detail-shape`, `upload`, `enrich`, `dashboard-build`, `dashboard` | Uses the fake data whatever `.env` says. With `enrich` it is a dry run only |
| `OFFLINE=1` | `load`, `all` | Skips the top-up from S3 and loads what is already on the laptop. `make dashboard REFRESH=1 OFFLINE=1` works too |
| `CONFIRM=1` | `upload`, `enrich` | Does the real thing instead of a dry run |
| `CHECK=1` | `upload` | Reads the upload back and compares it |
| `REFRESH=1` | `dashboard` | Runs `make all` first, and stops if it fails |
| `PHONE=1` | `dashboard` | Serves the site to the home network and prints the address to open on a phone. The site has no login, so anyone on that network can open it |
| `DASHBOARD_PORT=8080` | `dashboard` | Serves on another port than 8000 |
| `TESTS=tests/test_sync.py` | `test` | Runs that part of the suite, not all of it. Takes whatever pytest does: files, a pattern, `-k` |

## Which data it uses

With no `.env`, `make load` loads the fake raw zone, `data/fake/raw`, into a warehouse of its own, `data/fake/listening.duckdb`. With one, `RAW_ROOT` is the folder of real raw files to load and `WAREHOUSE` is the DuckDB file they load into, both inside `data/`. `make load FAKE=1` loads the fake data whatever `.env` says. `make build` asks the loader for the same file ([ADR 0023](../adr/0023-one-rule-picks-the-warehouse.md)). Run before a load, it stops and says what to run first.

With `RAW_BUCKET` set too, `make load` first tops up `RAW_ROOT` from the S3 bucket: it downloads the files that aren't there yet ([ADR 0022](../adr/0022-make-load-tops-up-a-local-copy.md)). `make load OFFLINE=1` skips the top-up.

`make fake` also writes a fake export to `data/fake/export/`, a fake download with a made-up `ip_addr` in every record. It then lands the cleaned copy in the fake raw zone, with `ip_addr` dropped.

## Use your own data

1. Create a Spotify developer app and authorise it once: [spotify-api-setup.md](spotify-api-setup.md).
2. Set up the S3 bucket and the sync's Lambda function: [aws-setup.md](aws-setup.md).
3. Set up the heartbeat, which emails you when the sync goes quiet: [heartbeat-setup.md](heartbeat-setup.md). Do it before the schedule goes live, because a run fails without it.
4. Turn on the schedule, in [aws-setup.md](aws-setup.md) too.
5. Set `RAW_ROOT`, `WAREHOUSE` and `RAW_BUCKET` in `.env`, as [.env.example](../../.env.example) shows.
6. Run `make all` to load and build, then `make dashboard`.

The API only returns the last 50 plays, so history builds up from the first sync. EventBridge Scheduler starts the sync every 30 minutes, except from 2 am to 8 am Auckland time. Everything older comes from the lifetime export: [request-spotify-export.md](request-spotify-export.md).

**The export.** `make upload` is a dry run, `make upload CONFIRM=1` uploads and `make upload CHECK=1` reads the upload back and compares it. Then run `make all`, so the older plays reach the warehouse. Add `FAKE=1` and each works on the fake export and the fake raw zone, and never reaches AWS.

**The track lookups.** The export names a track but not its album or artist IDs, so `make enrich` asks Spotify for each track that only the export has. It reads the warehouse, so run `make load` first. It is a dry run: it prints how many tracks have no answer yet and an estimate of the time, and makes no request. `make enrich CONFIRM=1` looks them up, slowly, and stops itself on a 429. Run it again after the wait Spotify asks for and it carries on, because a saved answer is never asked for twice. Then run `make all`, so the answers reach the warehouse. The answers stay on the laptop and never reach the bucket ([ADR 0031](../adr/0031-track-lookups-land-on-the-laptop-only.md)). It prints counts only: no track name, track ID or ISRC.

**Comparing the two sources.** `make compare` reads the warehouse `make build` built, opened read-only, and prints counts and shares only: no track, no ID and no date. It stops with no numbers when a play from the days both sources cover is not in `fct_plays` yet, and says to run `make build`.

## The dashboard

`make dashboard-build` builds a static site in `dashboard/build` from the warehouse `make build` reads, and stops if there is no warehouse yet. It stops, too, when `make load` ran after the last `make build`, or that build was stopped part way or could not start: run `make build` first. The first run installs the Node packages from the lock file, at frozen versions ([ADR 0030](../adr/0030-legacy-evidence-pinned.md)).

`make dashboard` builds the site, then serves it on this laptop only, at `http://127.0.0.1:8000`, until Ctrl-C.

On a site built from the fake data it says the sync is late: the status is as of the load, and the fake responses' fetch times are weeks before any load.

How each page counts is in [dashboard/README.md](../../dashboard/README.md).

## What stays private

`data/` and `.env` are gitignored and nothing personal is committed. Spotify credentials live in two places only: `.env`, which is gitignored, and AWS Parameter Store, encrypted. The sync prints nothing about plays, and the function's logs are private. The export's IP address field is dropped before the upload, so it is never stored. Tests, CI and any public demo use generated fake data.
