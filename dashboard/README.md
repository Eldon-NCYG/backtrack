# Dashboard

Evidence site, set up in phase 4, step 1, after phases 2 and 3 build the marts on the whole history. It will read only from the `marts` schema. It is built on legacy Evidence, pinned at exact versions ([ADR 0030](../docs/adr/0030-legacy-evidence-pinned.md)).

The look was agreed on a clickable mockup with made-up data, kept in my private notes. This page is the plan the site is built against.

## Rules for every page

- **Plays, not minutes.** Every number and ranking counts plays ([ADR 0011](../docs/adr/0011-count-plays-not-minutes.md)).
- **One period picker.** Last 7 days, last 30 days, a calendar month, last 12 months, all time, or a custom range. Days are NZ days (`date_nz`), hours are NZ hours (`hour_nz`), and weeks start on Monday.
- **A grain.** Charts over time can show days, weeks or months.
- **Compared with the period before.** Totals and ranks are compared with the period of the same length just before it, or the month before for a calendar month. Anything not ranked then shows as new. All time has no comparison.
- **Playlists only since the first sync.** Only the sync records which playlist a play came from, so a period before the first sync shows an empty state, not zero. Playlists that Spotify made show as "Spotify-made playlist", and a total of all plays never comes from a join to `dim_playlist` ([ADR 0010](../docs/adr/0010-playlist-as-its-own-dimension.md)).
- **Images are URLs**, shown the way Spotify requires ([data-sources.md](../docs/data-sources.md)).
- **Charts:**
  - One y-axis per chart.
  - A legend whenever a chart has two or more series.
  - A tooltip on hover on every chart.
  - Each series keeps its colour when a filter changes.
  - Status colours always come with an icon and a word.

## Pages

| Page | Phase | What it shows |
|---|---|---|
| Overview | 4, step 1 | Five totals: plays, different songs, different artists, songs new to me, and sessions. Then new favourites (below); top songs, artists and playlists; plays per day, week or month; and the listening clock. A genre mix is added in step 2. |
| Charts | 4, step 1 | Tabs for songs, artists, albums and playlists. Each tab has a top 15 with rank movement, cover, plays, share and a small trend line; the top 4 over time; and the number one of each month. |
| Detail pages | 4, step 1 | One each for an artist, a song and a playlist. The artist page has totals, plays per month for all time, the artist's most played songs with the date each was first played, and where they're played from. Genres are added in step 2. |
| Habits | 4, step 1 | Session totals, the listening clock (day of week by hour, in NZ time), every day for a year, where plays start, how long sessions last, and skips. Skips come from the export, so they stop on the day it was requested. |
| Data health | 4, step 1 | Sync status and runs per day, possible gaps, dbt test results, playlists with no name, and when a playlist answer was last saved beside when a play last came from a playlist. Step 5 adds Dagster's runs, genre coverage, and where the plays come from (export, sync and their overlap). |
| Genres | 4, step 2 | Each genre family's share of plays over time, the biggest movers, and, inside one family, its genres and top artists. |

The mockup draws only the artist detail page; the song and playlist pages follow its layout. It doesn't draw the playlist answer check on the data health page yet.

The time machine and eras aren't pages of their own. The export is in before the dashboard is built, so the period picker reaches back to my first play, any month can be picked, and the Charts page's number one of each month shows the eras.

## New favourites

A song I've just found and play over and over. The rule:

- A song qualifies when its first play ever falls inside the period.
- It's ranked by its plays in the 14 days from that first play, even when those days run past the end of the period. A song found on the last day of the period competes on equal terms with one found on the first.
- It needs at least 8 plays in those 14 days.
- A song first played less than 14 days ago shows as "Still counting", with its plays so far.
- The top five show as cards, each with a bar for every one of the 14 days.

Each song's first play comes from `mart_track_first_play`: one row per song per user, with `first_played_at` and its NZ day, `first_played_date_nz`. A song's first play is its first counted play, so a skipped or a short play is never one ([ADR 0035](../docs/adr/0035-a-songs-first-play-is-its-first-counted-play.md)). No page works it out in its own query.

Phase 3 loads the export before the dashboard is built, so a song's first play ever is its real first play, not its first play since the sync started. The same goes for the "songs new to me" total.

## Open questions

- Where is each song's first play worked out: a column on `fct_plays`, a mart of its own, or the page's own query? **Answered:** a mart of its own, `mart_track_first_play`, and the first play is the first counted play ([ADR 0035](../docs/adr/0035-a-songs-first-play-is-its-first-counted-play.md)).
- Genres: the mockup groups them into about eight families and counts each play under its primary artist, so the shares add up to 100%. The genre ADR before phase 4's step 2 decides both ([phase 4](../docs/phases/phase-4-dashboard.md#open-questions)).
