# 0007: Album as its own dimension

- **Status:** accepted
- **Date:** 2026-11-29
- **Changed by:** [ADR 0009](0009-artists-only-through-bridges.md). `dim_track.primary_artist_id` is gone, so the outrigger in the last consequence no longer exists. The album decision is unchanged.
- **Changed by:** [ADR 0019](0019-five-phases-each-ending-in-something-that-works.md). `dim_album` is built in phase 3, after the track lookups that give export-only plays their album ID.
- **Changed by:** [ADR 0020](0020-duckdb-and-dbt-before-the-export.md). `dim_album` is built in phase 2 from the API plays, and the export-only albums join it in phase 3, after the track lookups.

## Context

Every play from the API carries its track's album: the album's ID, name, type (album, single or compilation), release date, number of tracks, cover art URLs and its own list of artists. The first draft of the data model folded these columns into `dim_track`. Its reasoning was that a track has exactly one album, so a separate table would only add a join, and that splitting the album out would be snowflaking.

Two things changed that:

- **The album has more data of its own now.** The dashboard will show album covers, so the cover URL is needed. `total_tracks` and the album's artists are in every play too. None of these depend on the track.
- **Folded in, album columns are cleaned once per track, not once per album.** `stg_tracks` keeps the newest copy of each track. If Spotify changes an album's cover, a track heard yesterday gets the new URL, and a track from the same album last heard a month ago keeps the old one. A query then shows two covers for one album, depending on which track's row it reads.

A Spotify track ID belongs to one album release and doesn't move to another. So a play's album is fixed as soon as the play is known.

## Decision

The album gets its own dimension, `dim_album`. It has one row per Spotify album ID and is built in phase 1, week 5, alongside `dim_track`.

- `stg_albums` unpacks the album object inside each track and keeps the newest copy of each album.
- `fct_plays` carries `album_id`, a foreign key to `dim_album`. The album is one join from the fact, like every other dimension, so the model stays a star: `dim_album` doesn't hang off `dim_track`.
- `dim_track` keeps `album_id` and nothing else from the album, so an album's tracks can still be listed. The album's name, type, release year, track count and cover live only on `dim_album`.
- Two tests guard the link:
  - `fct_plays.album_id` equals `dim_track.album_id` for every play.
  - A `relationships` test checks that every `fct_plays.album_id` exists in `dim_album`.

## Alternatives considered

- **Folded into `dim_track` (the first draft):** track and album take a single join. But the album's columns repeat on every track, and two tracks from the same album can disagree.
- **Snowflaked (`fct_plays` → `dim_track` → `dim_album`):** each album is stored once. But every album question goes through the track in two joins, which is the shape the first draft was right to avoid.
- **Both (album columns on `dim_track` and a `dim_album`):** convenient for either kind of question. But the same columns live in two tables, and both have to be built from `stg_albums` to stay in step.

## Consequences

- Top albums and album covers are one join from `fct_plays`. There's no fan-out, because each play has exactly one album.
- Questions about a track and its album together (what I played this week, with covers) take two joins from the fact instead of one.
- One row is one Spotify release. A deluxe edition and the standard edition are different albums with different track IDs, so they're counted separately. Merging them would need a grouping key that Spotify doesn't provide. Revisit this if top albums looks split.
- Phase 2: plays that only the export has get no album ID until week 9 enrichment looks up their tracks. Until then, `fct_plays.album_id` is either:
  - null, which dbt's `relationships` test skips, or
  - a pointer to an "unknown album" row, so inner joins keep the play.

  Decide in week 7.
- `dim_track.primary_artist_id` still points from one dimension to another, which Kimball calls an outrigger. Primary-artist totals for the eras chart go through `dim_track`. The same argument could put `primary_artist_id` on `fct_plays`. That isn't decided here.
- The fake generator's albums need `album_type`, `total_tracks` and `images` when `stg_albums` is built in week 4.
