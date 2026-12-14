# Phases

| Phase | Scope | Done when |
|---|---|---|
| 1. Local MVP | API sync every 30 minutes (EventBridge Scheduler + Lambda → S3) → DuckDB → dbt → local dashboard | `make all` on a fresh clone builds everything from fake data, and my dashboard shows what I played yesterday |
| 2. Backfill, automated + cloud | Lifetime export backfill, MotherDuck, orchestration, public dashboard | The dashboard shows June 2022, and yesterday's plays appear on the public dashboard with no manual steps |
| 3. Photos | Photo metadata joined to plays | Any day shows plays and photos in order |
| 4. Google Timeline | Places and trips joined to plays and photos | The day view shows where I was, what I played and my photos |
| 5. Front end + other people | Timeline UI, accounts, more music services | Someone else can upload their exports and see only their own timeline |

The phase 1 sync pauses from 2 am to 8 am, Auckland time ([ADR 0018](../adr/0018-sync-pauses-from-2-to-8-am.md)).

The specs: [phase 1](phase-1-local-mvp.md), [phase 2](phase-2-automated-cloud.md) and [the later phases](later-phases.md).
