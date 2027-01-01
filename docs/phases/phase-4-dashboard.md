# Phase 4: dashboard

**Goal:** a dashboard over my whole listening history, first on my laptop, then public and kept fresh with no manual steps.

[Phase 2](phase-2-duckdb-and-dbt.md) builds the marts and [phase 3](phase-3-export-backfill.md) adds the export to them, so the dashboard is built once, on the whole history ([ADR 0019](../adr/0019-five-phases-each-ending-in-something-that-works.md), [ADR 0020](../adr/0020-duckdb-and-dbt-before-the-export.md)). Step 1 is the dashboard itself, and a place I could stop. Steps 2 to 5 are the extras.

**Built so far in step 1:** the Evidence project in `dashboard/`, with the Overview page (the period filter, the most played song with its plays over the period, five totals, new favourites, the top lists, plays over time and the listening clock, with covers), the Charts page (tabs for songs, artists, albums and playlists, each with a top 15, the top 4 over time and the number one of every month), the Habits page (session totals, the busiest hour and day, the listening clock, every day for a year, where plays start, how long sessions last and skips), the Data health page (the sync's status and its runs per day, possible gaps, playlists with no name, the playlist answers, the last dbt build's results, and a check that the rows the site was built with match the marts) and the three detail pages (one page each for an artist, a song and a playlist, for all time, showing the one its address asks for). `make dashboard-build` builds the static site from the warehouse `make build` reads, and `make dashboard` builds and serves it on my laptop (`REFRESH=1` runs `make all` first, `PHONE=1` serves it to the home network). CI builds the site from fake data in a job of its own. Each artist, song and playlist named on the Overview and the Charts page links to its detail page, wherever it has one. Every page warns at its top when the last dbt build had a failure. Every page of step 1 is built ([the dashboard plan](../../dashboard/README.md)). The site is dark only, with one header on every page and a few components of its own ([ADR 0038](../adr/0038-dark-only-with-a-few-components-of-our-own.md)): the Overview is laid out in that look, and the other pages have its frame and colours. The Overview, the Charts page and the Habits page share one period filter, and the page's address holds the period ([ADR 0039](../adr/0039-the-period-lives-in-the-address.md)).

## Scope

| Step | Deliverable | Acceptance criteria |
|---|---|---|
| 1 | Dashboard | Evidence running locally with the pages in [the dashboard plan](../../dashboard/README.md): Overview, Charts, the artist, song and playlist pages, Habits and Data health. The period filter reaches back to my first play, which gives the time machine and eras. Every number counts plays, not minutes ([ADR 0011](../adr/0011-count-plays-not-minutes.md)). The one exception is the length of a session on the Habits page, the time from its first play to its last ([ADR 0036](../adr/0036-a-sessions-length-is-the-time-from-its-first-play-to-its-last.md)). The data health page shows the sync's runs and possible gaps, and when a playlist answer was last saved beside when a play last came from a playlist. README updated. |
| 2 | Genres and weather | Artist genres and images (Spotify `GET /artists/{id}` first, MusicBrainz by ISRC where Spotify has none), hourly weather from Open-Meteo, `dim_artist` as a dbt snapshot, and the Genres page. More `make enrich` steps ([how the extras work](#how-the-extras-work)). |
| 3 | Cloud warehouse | The warehouse on MotherDuck. |
| 4 | Orchestration | Dagster runs load, enrich and build on a schedule, with retries, backfills and failure alerts. |
| 5 | Ship | The public dashboard, the data health page extended to cover the export and enrichment, and yearly totals reconciled against stats.fm with differences explained. |

## Done when

Yesterday's plays appear on the public dashboard with no manual steps, and it shows what I played in June 2022.

## How the extras work

Step 2's lookups work like phase 3's track lookups, under the same rules ([phase 3](phase-3-export-backfill.md#how-the-track-lookups-work)): each is a `make enrich` step, separate from the sync, cached in raw, landed as delivered, and nothing about tracks or artists goes in a public log. Each lands in raw (`raw.artists` and `raw.weather`), and dbt joins it onto the dimensions.

| Order | Lookup | Source | Looked up for | Why |
|---|---|---|---|---|
| 1 | Artist genres and images | Spotify `GET /artists/{id}` | Each artist not looked up before | The artist objects inside a play are the short version, with no genres or images. The full artist has a `genres` array and `images`, keyed on the same `artist_id` as `dim_artist`, so no matching is needed. |
| 2 | Fallback genres | MusicBrainz: ISRC → recordings → credited artists → their genres | Only artists Spotify returns with an empty `genres` array | Spotify leaves artists it hasn't classified empty, and small artists often are. |
| 3 | Weather | Open-Meteo historical weather API | One fixed location, by the hour | To relate listening to weather. |

The order matters: the fallback only fills the gaps Spotify leaves. Genres belong to the artist, so a new song by an artist already looked up costs no call. If Spotify stops returning `genres` before step 2, MusicBrainz becomes the only genre source for every artist.

`dim_artist` becomes a dbt snapshot, so each play joins to the genres its artist had at the time.

### Source limits

Checked against each provider's docs on 2026-11-29.

- **Spotify:** one request per artist, because development mode removed the batch endpoint (`GET /artists?ids=`). `GET /artists/{id}` is still available.
  - The February 2026 changes removed artist `followers` and `popularity`, not `genres`. But the API reference marks `genres` as deprecated, and developers report artists coming back with fewer genres or none, so it could go without much notice.
  - The same development mode limits as phase 3's track lookups apply: going over returns HTTP 429 with `QUOTA_EXCEEDED`.
- **MusicBrainz:** an average of 1 request per second per IP. Above that it declines every request with HTTP 503 until the rate drops. Each request needs a User-Agent with an app name, version and a contact URL or email; a blank or library-default User-Agent is throttled. Use the repo URL as the contact, not a personal email.
  - `/ws/2/isrc/<isrc>` returns the recordings with that ISRC, and accepts the same `inc=` values as a recording lookup (`artist-credits` for the artists).
  - `inc=genres` returns only tags from MusicBrainz's genre list. `inc=tags` returns every tag, genres included.
- **Open-Meteo:** no API key for non-commercial use, under 600 calls a minute, 5,000 an hour and 10,000 a day. One request covers a date range for one location, from 1940 on, so the backfill takes a handful of calls. The data is CC BY 4.0, so the public dashboard credits it.

### Rules for the extras

- **What the lookups reveal.** The MusicBrainz fallback shows MusicBrainz which songs are in my history, but not when I played them. Spotify already knows.
- **Images are URLs.** Artist photos are stored as links, never downloaded, and the public dashboard (step 5) shows them the way Spotify requires ([data-sources.md](../data-sources.md)).
- **Weather location.** The coordinates live in `.env`, not in the repo. Until location arrives in phase 5, the weather is for one fixed place.
- **Write an ADR before building** the genre sources and matching (see the open questions below).

## Out of scope

Photos and location (phase 5).

## Open questions

- Which Evidence? **Answered:** legacy Evidence, pinned at exact versions ([ADR 0030](../adr/0030-legacy-evidence-pinned.md)). It reads the local DuckDB file and builds a static site, and a trial against the fake warehouse proved it. Evidence Core, the current version, lists no connector for a local DuckDB file.
- Spotify's development mode stopped returning artist `popularity` and `followers` in 2026. What does the `dim_artist` snapshot track without them?
- Genres, for the ADR before step 2:
  - Does Spotify still return `genres` when step 2 starts, and for what share of my artists? A live `GET /artists/{id}` for a well-known artist answers the first part. Profiling the artist responses answers the second.
  - Spotify and MusicBrainz name genres differently. Genre rows carry a `source` column either way. Are the two lists also mapped onto one?
  - How are several genres per artist stored: a `bridge_artist_genre` table or a list column?
  - Which artist's genres does a play count under: the primary artist's, or every credited artist's? It's the same trade-off as artist credit in [the data model](../data-model.md): counting every artist's genres means genre totals add up to more than total plays.
  - The dashboard plan assumes about eight genre families, with each play counted under its primary artist so the shares add up to 100% ([dashboard plan](../../dashboard/README.md)). The ADR confirms or changes both.
- Which `dim_artist` columns should start a new snapshot row? A changed genre should. A changed artist photo probably shouldn't, or every new photo becomes a new version of the artist. A dbt snapshot's `check_cols` setting chooses the columns. Any column left out keeps the value it had when the row was written, so the current photo would come from staging instead.
- For the MusicBrainz fallback:
  - How does a MusicBrainz artist map to a Spotify `artist_id`? By position and name in the artist credits, or by the Spotify link in the artist's URL relationships (`inc=url-rels`)?
  - What happens to an ISRC with no recording, or one that returns several?
- Does Dagster also take the sync over from EventBridge Scheduler, or leave it there? Decide in an ADR when step 4 starts.
