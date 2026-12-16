# 0009: Artists only through bridges

- **Status:** accepted
- **Date:** 2026-11-30
- **Changed by:** [ADR 0019](0019-five-phases-each-ending-in-something-that-works.md). The bridges are built in phase 3, after the track lookups that give export-only tracks their artist IDs.
- **Changed by:** [ADR 0020](0020-duckdb-and-dbt-before-the-export.md). The bridges are built in phase 2 from the API plays, and the export-only tracks get their bridge rows in phase 3, after the track lookups.

## Context

A track can have several artists, and so can an album. Every play carries both lists: the track's `artists` and the album's own `artists`. They aren't the same. On a compilation the album artist is "Various Artists" and each track's artist is the singer.

The draft data model credited artists two ways at once. `bridge_track_artist` answered "everything by X", and a `primary_artist_id` on `dim_track` made artist totals add up. It also kept display strings: `dim_track.artist_names` and `dim_album.album_artist_names`.

A design review pointed out that `primary_artist_id` is the bridge's first artist stored a second time. Each copy can be built wrong in its own way, and nothing checks that they agree.

## Decision

Artists are reached only through bridges.

- `bridge_track_artist` and `bridge_album_artist` have one row per credit, with `artist_position` in the order Spotify lists the artists. Position 0 is the primary artist.
- `dim_track` has no `primary_artist_id` or `artist_names`, and `dim_album` has no `album_artist_names`. A display string is built in the query with `string_agg(artist_name, ', ' order by artist_position)`.
- `dim_artist` is built from both lists, because an album artist such as "Various Artists" may never be credited on a track.
- A singular test fails any track or album that doesn't have exactly one position-0 row. Both bridges get a `relationships` test to `dim_artist`.
- Top artists counts track artists. Album artists are for album lists.

## Alternatives considered

- **`primary_artist_id` on `dim_track` (the draft):** primary-artist totals need no filter. But the primary artist is stored twice, and the column needs its own test to agree with the bridge, which is still needed for "everything by X".
- **`primary_artist_id` on `fct_plays`,** the way `album_id` is ([ADR 0007](0007-album-as-its-own-dimension.md)): one join from the fact. Still a second copy, now repeated on every play.
- **Album artists as a display string only:** no extra table. But nothing can list the albums an artist made, and two artists with the same name can't be told apart.

## Consequences

- Primary-artist totals take two joins, as before (`fct_plays` to a bridge to `dim_artist`), plus `artist_position = 0`. A query that leaves the filter out still runs and counts a two-artist track twice. No test can catch that, so every primary-artist query has to carry the filter.
- DuckDB numbers list items from 1, so a position built with `row_number()` or `generate_subscripts()` starts at 1 and a filter on 0 finds nothing. The position-0 test catches it.
- ADR 0007 ends by noting that `dim_track.primary_artist_id` points from one dimension to another (an outrigger). That column no longer exists.
- The fake generator's albums need an `artists` list when `stg_album_artists` is built in week 4.
- Phase 2: export-only tracks have no artist IDs until week 9 enrichment, so they have no bridge rows and drop out of inner-joined artist charts until then. That was equally true of `primary_artist_id`.
