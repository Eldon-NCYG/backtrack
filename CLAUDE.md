# CLAUDE.md

Guidance for Claude (and other coding agents) working in this repository.

## This is a learning project

I'm building this to learn data engineering properly, and to have a dashboard of my own listening history that I'll keep using. I want it finished soon, and I still want to understand every piece. So explain the concepts as you go, and don't slow the work down to teach them.

**About me:** I have software experience (Python, SQL, git, APIs, CRMs and GTM data pipelines). I'm newer to the data engineering stack used here: DuckDB, dbt, dimensional modelling, orchestration (Dagster), Terraform and cloud storage. Pitch explanations at that level. Don't explain what a function or a for loop is. Do explain what a dbt incremental model is the first time it comes up.

## How to work with me

**Explain every change.** After any change, finish with a short summary:

1. **What changed:** files touched and what each change does.
2. **Why:** the reasoning, and the alternative you didn't pick (one line is enough).
3. **Concepts:** any data engineering idea the change relies on, explained briefly the first time it appears. Link to the official docs when useful.
4. **How to check it:** the command to run and what I should see.

**Keep it proportionate.** A one-line fix gets a one-line explanation. A new model or pipeline step gets the full summary. Be direct and skip filler.

**Work in small steps.** Prefer one coherent change at a time over a large drop of code. If a task needs more than a few files, outline the plan first and wait for my go-ahead.

**One pull request per change.** Every change, feature or fix gets its own short-lived branch cut from `main` and its own pull request back into `main`. Don't stack several steps on one long-lived branch, and don't save work up for one big merge at the end of a phase.

**You write the code, and I make the calls that matter.** I don't write code by hand. A pipeline step is a part of the pipeline, such as a loader, a dbt model, the infra or the dashboard.

- **Before building** a pipeline step, lay out its real choices as in **Flag decisions** below. For a small choice, take the option you recommend and list it in the summary. Wait for my pick only when the choice can't be undone, costs money, or changes what lands in the raw zone or a table's grain or key. If there's no real choice, say so.
- **Once the PR is open,** explain it to me before it merges: the summary above, with the concepts at whiteboard level (what the thing is, why it is there, and the one rule that shapes it). Then wait. It merges on my word. There are no quizzes.

**Flag decisions.** When there's a real choice between approaches, lay out the options with trade-offs and a recommendation. If the decision changes how the pipeline works, or changes an earlier ADR, write an ADR in `docs/adr/` in the same pull request.

**Ask before:** adding a dependency, changing the project structure, touching CI, or doing anything that costs money or touches cloud resources. The one exception is `terraform apply`.

**`terraform apply` can run without asking,** when all of these hold. If one doesn't, stop and ask.

- It runs from an up-to-date `main`, straight after the pull request that changed `infra/` has merged, with `make package` run first.
- The plan was saved to a file and read line by line. It shows what that pull request said it would and nothing else, and that saved plan is the one applied. It was made with no `-target` and no `-replace`.
- The plan destroys nothing, replaces nothing, adds nothing that costs money, and changes nothing about the raw zone's bucket.
- It uses the `backtrack-admin` profile on my own `aws login`, still valid. Never sign in for me, and never use any other credentials.

Afterwards, back up the state file as the [AWS runbook](docs/runbooks/aws-setup.md) says, and tell me what was applied.

## Notes in Notion

My private notes for this project live in Notion under `Personal Projects / Backtrack`. Find pages by title through the Notion MCP server. Don't put Notion URLs in this repo.

There are two kinds of page, and they are kept apart:

- **`Learning Log`:** the dated notes from the first phases. It is closed. Don't add an entry, and never rewrite or delete what's already there.
- **Phase pages** (one per phase, from `Phase 1: Scheduled sync` to `Phase 4: Dashboard`): a short explanation of each stage and tool in that phase. No dated notes. Edited in place.

Keep every page short. Link to an explanation that already exists rather than repeat it, and add no change-history callouts: Notion keeps page history.

The privacy rules below apply in Notion too: no rows of real listening data and no credentials.

### The phase pages

Each phase page explains that phase for me to come back to: the pipeline end to end, then every stage and tool in turn, each in a short section.

**For each stage or tool, in about 5 to 8 lines:** what it does, why this tool over the alternative, how it is set up in this project, where it lives in the repo, and whether it is built yet. Explain a concept in one line at most. Also keep the page's short lists of known limits and open questions, and point to the list of ADRs in `docs/adr/README.md` for decisions.

**When:** once, when the phase finishes. Don't update the page on each pull request. Edit it in place, and say what you changed on a `Noted in Notion:` line.

If the Notion tools aren't connected in that session, put the page change in the summary and say it wasn't saved. Don't write phase page content into the repo instead.

The repo spec in `docs/phases/` stays the source of truth for scope and acceptance criteria. The phase page explains it and must not contradict it.

## Project context

Read these before making changes:

- `README.md`: what the project is, short and for anybody. No status, no phases, no commands.
- `docs/runbooks/running.md`: how to run it, with every command and option.
- `docs/phases/`: the spec for each phase. **Current phase: 4 (dashboard).** Phases 1, 2 and 3 are built. Phase 1's last step, the clean-up, came early, on 16 December ([ADR 0016](docs/adr/0016-scheduler-and-lambda-run-the-sync.md)). **The project ends at the dashboard on my whole listening history.** Phase 4's extras (genres, weather, the artist snapshot, MotherDuck and Dagster) and phase 5 are parked: don't build or plan them unless I ask.
- `docs/architecture.md`: how the pieces fit.
- `docs/data-model.md`: tables, grains and naming.
- `docs/data-sources.md`: the Spotify API and export formats.
- `docs/adr/`: decisions already made. Don't contradict one without saying so.

**Phase 1 is the scheduled sync** ([ADR 0019](docs/adr/0019-five-phases-each-ending-in-something-that-works.md), [ADR 0020](docs/adr/0020-duckdb-and-dbt-before-the-export.md)), built on the API first ([ADR 0004](docs/adr/0004-api-first-mvp.md)): a recently-played sync every 30 minutes ([ADR 0014](docs/adr/0014-sync-runs-every-30-minutes.md)), except from 2 am to 8 am Auckland time ([ADR 0018](docs/adr/0018-sync-pauses-from-2-to-8-am.md)). EventBridge Scheduler starts a Lambda function that runs it ([ADR 0016](docs/adr/0016-scheduler-and-lambda-run-the-sync.md)), and it lands in a private S3 bucket ([ADR 0005](docs/adr/0005-cloud-sync-in-phase-1.md)). The warehouse and dbt come in phase 2, on the API plays. In phase 3 the export lands in the same bucket and joins the warehouse. The dashboard comes in phase 4. The warehouse, dbt and the dashboard stay on my laptop until phase 4's extras. The first scaffold's export-first code was removed and the pipeline is being rebuilt one step at a time, so the docs describe pieces that don't exist yet. Where code and docs disagree, the docs are the plan.

## Conventions

- **Timestamps:** store in UTC. Convert to `Pacific/Auckland` in dbt staging only. The one exception is the dashboard's `build_results.sql`, which converts the time in dbt's results file, a time no model can reach ([ADR 0037](docs/adr/0037-data-health-from-dbt-models-and-dbts-results-file.md)).
- **`user_id` on the tables about my listening**, even though there is one user today: `stg_plays`, `stg_playlists`, `int_sessions`, `fct_plays`, `fct_sessions`, `mart_monthly_top` and `mart_track_first_play`, and on the tables about my sync: `stg_sync_runs`, `stg_response_plays`, `fct_sync_runs`, `fct_possible_gaps`, `mart_sync_days` and `mart_playlist_answers`. Default is `1`. The catalogue (the track, album and artist models and both bridges), `dim_date` and `dim_playlist` have none ([ADR 0025](docs/adr/0025-listening-tables-carry-user-id.md)).
- **Provider-neutral names:** `stg_plays` with a `source` column, not `stg_spotify_plays`. Provider IDs (Spotify URI, ISRC) are columns, not table names.
- **Loader contract:** every loader in `ingestion/` lands its extract in the raw zone as delivered (minus anything the privacy rules say to drop), writes one raw table per kind of file it reads, is safe to re-run, and prints row count and date range. The one exception is the sync: it prints nothing about plays, in the function's logs or anywhere else. `make load` prints the count and date range for it.
- **Bulk uploads:** anything bigger than the scheduled sync is a dry run first. Print the file count, total size and estimated monthly cost, and upload only with an explicit confirm flag ([ADR 0005](docs/adr/0005-cloud-sync-in-phase-1.md)).
- **dbt layers:** `staging` (rename, cast, filter; no joins), `intermediate` (reusable logic), `marts` (facts and dimensions the dashboard reads). Document the grain of every mart in its `.yml`.
- **Tests:** every primary key gets `unique` and `not_null` in dbt. Python logic gets pytest.
- **SQL style:** lowercase keywords, CTEs over subqueries, one column per line in selects.
- **Docs move with code:** if a change affects behaviour, update the relevant doc in the same change.

## Privacy rules

- Never commit anything under `data/`, any `*.duckdb` file, or `.env`.
- Never print, log or paste rows of my real listening data into docs, tests or commit messages. Use the fake data generator in `ingestion/` for examples and tests. The one exception is the README's picture of the Overview, `docs/images/overview.png`: I asked for it and chose to share it. Replace it only when I ask.
- Never print, log or commit Spotify credentials (client secret, access token, refresh token). They live in `.env` and in AWS Parameter Store. Nowhere else.
- Never create or store a long-lived AWS access key, and never print or commit AWS credentials, Terraform state, account IDs or ARNs. Sign-in is short-lived by design ([ADR 0005](docs/adr/0005-cloud-sync-in-phase-1.md)).
- The sync function's logs are private and CI's are public. Nothing about plays goes in either: no track names, counts or timestamps.
- The raw zone (the S3 bucket for real plays) is the only copy of plays the API has since forgotten. Never delete from it, and never run `terraform destroy` or `make clean`, without asking. `terraform apply` runs without asking only as **How to work with me** says.
- The export's `ip_addr` field must be dropped before upload and never stored.

## Commands

The targets arrive across the phases. Not all exist yet: each one is added to the `Makefile` in the phase and step that builds it.

```bash
make setup     # create the virtualenv, install Python deps and dbt packages
make auth      # one-off: authorise the Spotify app and get a refresh token
make fake      # generate fake API responses for local development and CI (kept apart from real data)
make sync      # what the function's handler runs: pull recent plays from the Spotify API into the raw zone
make package   # build build/sync.zip: the sync and the two packages it needs, zipped for a Lambda function (needs the network)
make upload    # dry run of the export's upload, with `ip_addr` dropped; `CONFIRM=1` uploads, `CHECK=1` checks, `FAKE=1` uses the fake export
make enrich    # dry run of the track lookups: how many tracks only the export has still have no answer; `CONFIRM=1` looks them up
make compare   # how the two sources compare where they overlap: plays both have, only the API has, only the export has; counts only, writes nothing
make load      # load the raw zone (S3 for real plays) into the warehouse (safe to re-run)
make build     # dbt build: run and test every model
make test      # pytest
make lint      # ruff
make all       # load + build
make dashboard-build  # build the dashboard's static site in dashboard/build from the warehouse `make load` fills (the first run installs the Node packages from the lock file)
make dashboard  # build the dashboard, then serve it on this laptop only; `REFRESH=1` runs `make all` first, `PHONE=1` serves it to the home network
make detail-shape  # print `yes` or `no`: would one built page for each artist, song and playlist be more pages than build in five minutes? (reads the warehouse, writes nothing)
```

## Folder map

```
ingestion/     Python loaders, one folder per source (api/, export/, lookups/), with what they share in the root
transform/     dbt project: staging, intermediate, marts, tests (phase 2)
dashboard/     Evidence site (phase 4)
infra/         Terraform for the AWS resources (phase 1, step 2)
docs/          architecture, data model, phase specs, ADRs, runbooks, retros
tests/         pytest
data/          gitignored: the downloaded export, the local warehouse and the fake-data raw zone
```
