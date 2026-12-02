# Phase 2: backfill, automated + cloud

**Goal:** my whole listening history is in, the pipeline runs itself off my laptop, and the dashboard is public.

**Estimate:** about 5 weeks, part time.

## Scope

| Week | Deliverable | Acceptance criteria |
|---|---|---|
| 7 | Backfill | The export loader builds `raw.plays_export` from the real export. Re-running gives identical row counts. `ip_addr` is never stored. Data profiled: date range, podcast share, nulls. `stg_plays` unions export and API; the export wins where they overlap. The 30-second stream flag is added. The dashboard's period picker reaches back to the first play, which gives the time machine and eras ([dashboard plan](../../dashboard/README.md)). Plays are compared where the export and the API overlap, to see whether both count the same plays ([ADR 0011](../adr/0011-count-plays-not-minutes.md)). |
| 8 | Cloud | The export's raw files join the API plays in the S3 raw zone from phase 1, uploaded after a dry run ([ADR 0005](../adr/0005-cloud-sync-in-phase-1.md)). Warehouse on MotherDuck. |
| 9 | Enrichment | Track metadata (including ISRC and album cover) for tracks that only appear in the export, artist genres (Spotify first, MusicBrainz where Spotify has none) and artist images, hourly weather. `dim_artist` as a dbt snapshot. The Genres dashboard page. |
| 10 | Orchestration | GitHub Actions adds a nightly build beside the hourly sync from phase 1. Then Dagster takes over both, with retries, backfills and failure alerts. |
| 11 | Ship | Public dashboard, the data health page extended to cover the export and enrichment, yearly totals reconciled against stats.fm with differences explained. |

## Done when

The dashboard shows what I played in June 2022, and yesterday's plays appear on the public dashboard with no manual steps.

## Before starting

Request the export a week or two before phase 1 ends, because it takes days to arrive. It must be requested after the hourly sync started, so the two overlap and the export fills any gaps the hourly sync left. See [the runbook](../runbooks/request-spotify-export.md).

## Week 9: how enrichment works

Enrichment looks up IDs the warehouse already holds in other sources, to add attributes the plays don't carry. The plays themselves never change. Each lookup lands in raw (`raw.tracks`, `raw.artists` and `raw.weather` in [the architecture](../architecture.md)), and dbt joins it onto the dimensions.

| Step | Lookup | Source | Looked up for | Why |
|---|---|---|---|---|
| 1 | Track metadata | Spotify `GET /tracks/{id}` | Each track that only appears in the export | Export-only tracks carry a URI and names only: no ISRC, album ID, album cover or artist IDs, so they get no bridge rows, and their plays no `album_id` ([ADR 0007](../adr/0007-album-as-its-own-dimension.md)). API plays already have all of it, album cover included, from phase 1. |
| 2 | Artist genres and images | Spotify `GET /artists/{id}` | Each artist not looked up before | The artist objects inside a play are the short version, with no genres or images. The full artist has a `genres` array and `images`, keyed on the same `artist_id` as `dim_artist`, so no matching is needed. |
| 3 | Fallback genres | MusicBrainz: ISRC → recordings → credited artists → their genres | Only artists Spotify returns with an empty `genres` array | Spotify leaves artists it hasn't classified empty, and small artists often are. |
| 4 | Weather | Open-Meteo historical weather API | One fixed location, by the hour | To relate listening to weather. |

The order matters: step 2 needs the artist IDs that step 1 finds, and step 3 only fills step 2's gaps. Genres belong to the artist, so a new song by an artist already looked up costs no call. If Spotify stops returning `genres` before week 9, step 3 becomes the only genre source for every artist.

`dim_artist` becomes a dbt snapshot, so each play joins to the genres its artist had at the time.

### A run

1. **Find what's missing.** Anti-join the IDs in the warehouse against what raw already holds. This is the cache: nothing is looked up twice, re-runs are safe, and a run that stops part way picks up where it left off.
2. **Call each source within its limits.** The first run covers the whole export and can take hours. Later runs only look up new tracks and new artists.
3. **Land each response as delivered,** like the sync, so staging can parse new fields later without fetching again.
4. **Unpack in dbt.** Staging parses the responses and the marts join them in.

### Source limits

Checked against each provider's docs on 2026-11-29.

- **Spotify:** one request per track or artist, because development mode removed the batch endpoints (`GET /tracks?ids=`, `GET /artists?ids=`). `GET /tracks/{id}` and `GET /artists/{id}` are still available.
  - The February 2026 changes removed artist `followers` and `popularity`, not `genres`. But the API reference marks `genres` as deprecated, and developers report artists coming back with fewer genres or none, so it could go without much notice.
  - Development mode limits are counted per developer account, across endpoint groups Spotify doesn't publish. Going over returns HTTP 429 with `QUOTA_EXCEEDED`.
- **MusicBrainz:** an average of 1 request per second per IP. Above that it declines every request with HTTP 503 until the rate drops. Each request needs a User-Agent with an app name, version and a contact URL or email; a blank or library-default User-Agent is throttled. Use the repo URL as the contact, not a personal email.
  - `/ws/2/isrc/<isrc>` returns the recordings with that ISRC, and accepts the same `inc=` values as a recording lookup (`artist-credits` for the artists).
  - `inc=genres` returns only tags from MusicBrainz's genre list. `inc=tags` returns every tag, genres included.
- **Open-Meteo:** no API key for non-commercial use, under 600 calls a minute, 5,000 an hour and 10,000 a day. One request covers a date range for one location, from 1940 on, so the backfill takes a handful of calls. The data is CC BY 4.0, so the public dashboard credits it.

### Rules carried over

- **Separate from the sync.** Enrichment is its own step (`make enrich`), never part of the hourly sync. Plays can't be fetched again once the API forgets them, and artists can be looked up any time. A failed or rate-limited lookup must never stop plays from landing, and lookups could count against the same limit as the sync. The one exception is playlist details, which the sync fetches itself from phase 1, after the plays are saved ([ADR 0008](../adr/0008-sync-fetches-playlist-details.md)): only the sync run knows which playlists were played, and a playlist can be renamed or deleted.
- **Public logs.** If enrichment runs on GitHub Actions (week 10), its logs are public. Like the sync, it prints nothing about tracks or artists: no names, IDs, ISRCs or counts.
- **What the lookups reveal.** The MusicBrainz fallback shows MusicBrainz which songs are in my history, but not when I played them. Spotify already knows.
- **Images are URLs.** Album covers and artist photos are stored as links, never downloaded, and the public dashboard (week 11) shows them the way Spotify requires ([data-sources.md](../data-sources.md)).
- **Weather location.** The coordinates live in `.env`, not in the repo. Until location arrives in a later phase, the weather is for one fixed place.
- **Write an ADR before building** the genre sources and matching (see the open questions below).

## Out of scope

Photos, location, the front end and other users (phases 3 to 5).

## Open questions

- What does the export's earliest `ts` look like? That decides the start of `dim_date`.
- Are there exact duplicate plays (same `ts` and track) in the export? Check during profiling and decide how `stg_plays` handles them.
- Does API `played_at` mark the start or the end of a play? The union needs the answer to match plays across the two sources. See [data-sources.md](../data-sources.md).
- Spotify's development mode stopped returning artist `popularity` and `followers` in 2026. What does the `dim_artist` snapshot track without them?
- Genres, for the week 9 ADR:
  - Does Spotify still return `genres` when week 9 starts, and for what share of my artists? A live `GET /artists/{id}` for a well-known artist answers the first part. Profiling the artist responses answers the second.
  - Spotify and MusicBrainz name genres differently. Genre rows carry a `source` column either way. Are the two lists also mapped onto one?
  - How are several genres per artist stored: a `bridge_artist_genre` table or a list column?
  - Which artist's genres does a play count under: the primary artist's, or every credited artist's? It's the same trade-off as artist credit in [the data model](../data-model.md): counting every artist's genres means genre totals add up to more than total plays.
  - The dashboard plan assumes about eight genre families, with each play counted under its primary artist so the shares add up to 100% ([dashboard plan](../../dashboard/README.md)). The ADR confirms or changes both.
- Which `dim_artist` columns should start a new snapshot row? A changed genre should. A changed artist photo probably shouldn't, or every new photo becomes a new version of the artist. A dbt snapshot's `check_cols` setting chooses the columns. Any column left out keeps the value it had when the row was written, so the current photo would come from staging instead.
- For the MusicBrainz fallback:
  - How does a MusicBrainz artist map to a Spotify `artist_id`? By position and name in the artist credits, or by the Spotify link in the artist's URL relationships (`inc=url-rels`)?
  - What happens to an ISRC with no recording, or one that returns several?
