# CLAUDE.md

Guidance for Claude (and other coding agents) working in this repository.

## This is a learning project

I'm building this to learn data engineering properly and to have a portfolio project I can explain in interviews. Shipping fast matters less than understanding every piece.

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

**I decide, you write the code.** I don't write code by hand. I learn by making the decisions and explaining the result back. A pipeline step is a part of the pipeline, such as a loader, a dbt model, the infra or the dashboard.

- **Before building** a pipeline step, lay out its real choices as in **Flag decisions** below. Wait for my pick and my reason before writing the code. If there's no real choice, say so.
- **Once the PR is open** for a new or changed pipeline step, quiz me with three to five short questions about it and correct what I get wrong. A small fix gets one question or none. If the step is worth a `Learning Log` entry, write it after the quiz, from my corrected answers, in my words where you can, and end the quiz with its `Noted in Notion:` line.

**Flag decisions.** When there's a real choice between approaches, lay out the options with trade-offs and a recommendation. If it's a decision worth defending in an interview, suggest an ADR in `docs/adr/` and offer to draft it.

**Ask before:** adding a dependency, changing the project structure, touching CI, or doing anything that costs money or touches cloud resources.

## Notes in Notion

My private notes for this project live in Notion under `Personal Projects / Backtrack`. Find pages by title through the Notion MCP server. Don't put Notion URLs in this repo.

There are two kinds of page, and they are kept apart:

- **`Learning Log`:** every dated note goes here, whichever phase it belongs to. Append only.
- **Phase pages** (one per phase, from `Phase 1: Scheduled sync` to `Phase 4: Dashboard`; phase 5 gets one when it starts): a short explanation of each stage and tool in that phase. No dated notes. Edited in place.

Keep every page short. Link to an explanation that already exists rather than repeat it, and add no change-history callouts: Notion keeps page history.

The privacy rules below apply in Notion too: no rows of real listening data and no credentials.

If the Notion tools aren't connected in a session, put the note or the page change in the summary and say it wasn't saved. Don't write notes or phase page content into the repo instead.

### The learning log

**When:** at the end of a step (a commit-sized piece of work, or a question that took real explaining), if it taught something worth keeping. Most small changes don't. Skip those rather than pad the page.

**What is worth a note:**

- **Concept:** an idea I met for the first time, written in terms of how this project uses it (not a textbook definition).
- **Gotcha:** something that broke or surprised us, and what fixed it.
- **Decision:** the choice and the why in one line, linking to the ADR rather than restating it.
- **Story seed:** a hard problem worth a STAR interview story later. Label it `Story seed`.

**How:** append a dated entry (`### YYYY-MM-DD: topic`, then one or two bullets of one line each, each labelled as one of the kinds above) to the `Learning Log` page. Append only: never rewrite or delete what's already there. Link to repo docs rather than copying them. Then add a `Noted in Notion:` line to the change summary saying what you added, so I can reword it in my own words.

### The phase pages

Each phase page explains that phase for me to study from and to explain in an interview: the pipeline end to end, then every stage and tool in turn, each in a short section.

**For each stage or tool, in about 5 to 8 lines:** what it does, why this tool over the alternative, how it is set up in this project, where it lives in the repo, and whether it is built yet. Explain a concept in one line at most, or link to the Learning Log entry that covers it. Also keep the page's short lists of known limits and open questions, and point to the list of ADRs in `docs/adr/README.md` for decisions.

**When:** update the page in the same step that changes what it describes: a tool is added or swapped, a stage is built, a decision changes how a stage works, an open question is answered. A step that changes nothing the page describes leaves it alone. It is a living page, so edit it in place and keep its status lines current. Say what you changed on a `Noted in Notion:` line.

The repo spec in `docs/phases/` stays the source of truth for scope and acceptance criteria. The phase page explains it and must not contradict it.

## Project context

Read these before making changes:

- `README.md`: what the project is and how to run it.
- `docs/phases/`: the spec for each phase. **Current phase: 2 (DuckDB and dbt).** Phase 1's last step, the clean-up, came early, on 16 December ([ADR 0016](docs/adr/0016-scheduler-and-lambda-run-the-sync.md)). Don't build phase 3+ features unless I ask.
- `docs/architecture.md`: how the pieces fit.
- `docs/data-model.md`: tables, grains and naming.
- `docs/data-sources.md`: the Spotify API and export formats.
- `docs/adr/`: decisions already made. Don't contradict one without saying so.

**Phase 1 is the scheduled sync** ([ADR 0019](docs/adr/0019-five-phases-each-ending-in-something-that-works.md), [ADR 0020](docs/adr/0020-duckdb-and-dbt-before-the-export.md)), built on the API first ([ADR 0004](docs/adr/0004-api-first-mvp.md)): a recently-played sync every 30 minutes ([ADR 0014](docs/adr/0014-sync-runs-every-30-minutes.md)), except from 2 am to 8 am Auckland time ([ADR 0018](docs/adr/0018-sync-pauses-from-2-to-8-am.md)). EventBridge Scheduler starts a Lambda function that runs it ([ADR 0016](docs/adr/0016-scheduler-and-lambda-run-the-sync.md)), and it lands in a private S3 bucket ([ADR 0005](docs/adr/0005-cloud-sync-in-phase-1.md)). The warehouse and dbt come in phase 2, on the API plays. In phase 3 the export lands in the same bucket and joins the warehouse. The dashboard comes in phase 4. The warehouse, dbt and the dashboard stay on my laptop until phase 4's extras. The first scaffold's export-first code was removed and the pipeline is being rebuilt one step at a time, so the docs describe pieces that don't exist yet. Where code and docs disagree, the docs are the plan.

## Conventions

- **Timestamps:** store in UTC. Convert to `Pacific/Auckland` in dbt staging only.
- **`user_id` on the tables about my listening**, even though there is one user today: `stg_plays`, `stg_playlists`, `int_sessions`, `fct_plays`, `fct_sessions` and `mart_monthly_top`. Default is `1`. The catalogue (the track, album and artist models and both bridges), `dim_date` and `dim_playlist` have none ([ADR 0025](docs/adr/0025-listening-tables-carry-user-id.md)).
- **Provider-neutral names:** `stg_plays` with a `source` column, not `stg_spotify_plays`. Provider IDs (Spotify URI, ISRC) are columns, not table names.
- **Loader contract:** every loader in `ingestion/` lands its extract in the raw zone as delivered (minus anything the privacy rules say to drop), writes one raw table per kind of file it reads, is safe to re-run, and prints row count and date range. The one exception is the sync: it prints nothing about plays, in the function's logs or anywhere else. `make load` prints the count and date range for it.
- **Bulk uploads:** anything bigger than the scheduled sync is a dry run first. Print the file count, total size and estimated monthly cost, and upload only with an explicit confirm flag ([ADR 0005](docs/adr/0005-cloud-sync-in-phase-1.md)).
- **dbt layers:** `staging` (rename, cast, filter; no joins), `intermediate` (reusable logic), `marts` (facts and dimensions the dashboard reads). Document the grain of every mart in its `.yml`.
- **Tests:** every primary key gets `unique` and `not_null` in dbt. Python logic gets pytest.
- **SQL style:** lowercase keywords, CTEs over subqueries, one column per line in selects.
- **Docs move with code:** if a change affects behaviour, update the relevant doc in the same change.

## Privacy rules

- Never commit anything under `data/`, any `*.duckdb` file, or `.env`.
- Never print, log or paste rows of my real listening data into docs, tests or commit messages. Use the fake data generator in `ingestion/` for examples and tests.
- Never print, log or commit Spotify credentials (client secret, access token, refresh token). They live in `.env` and in AWS Parameter Store. Nowhere else.
- Never create or store a long-lived AWS access key, and never print or commit AWS credentials, Terraform state, account IDs or ARNs. Sign-in is short-lived by design ([ADR 0005](docs/adr/0005-cloud-sync-in-phase-1.md)).
- The sync function's logs are private and CI's are public. Nothing about plays goes in either: no track names, counts or timestamps.
- The raw zone (the S3 bucket for real plays) is the only copy of plays the API has since forgotten. Never delete from it, and never run `terraform apply`, `terraform destroy` or `make clean`, without asking.
- The export's `ip_addr` field must be dropped before upload and never stored.

## Commands

The targets arrive across the phases. Not all exist yet: each one is added to the `Makefile` in the phase and step that builds it.

```bash
make setup     # create the virtualenv, install Python deps and dbt packages
make auth      # one-off: authorise the Spotify app and get a refresh token
make fake      # generate fake API responses for local development and CI (kept apart from real data)
make sync      # what the function's handler runs: pull recent plays from the Spotify API into the raw zone
make package   # build build/sync.zip: the sync and the two packages it needs, zipped for a Lambda function (needs the network)
make load      # load the raw zone (S3 for real plays) into the warehouse (safe to re-run)
make build     # dbt build: run and test every model
make test      # pytest
make lint      # ruff
make all       # load + build
```

## Folder map

```
ingestion/     Python loaders (one per source) and the fake data generator
transform/     dbt project: staging, intermediate, marts, tests (phase 2)
dashboard/     Evidence site (phase 4)
infra/         Terraform for the AWS resources (phase 1, step 2)
docs/          architecture, data model, phase specs, ADRs, runbooks, retros
tests/         pytest
data/          gitignored: the downloaded export, the local warehouse and the fake-data raw zone
```
