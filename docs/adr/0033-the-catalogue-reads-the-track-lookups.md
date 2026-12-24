# 0033: The catalogue reads the track lookups: the API's copy wins, then a lookup's answer, then the export's name

- **Status:** accepted
- **Date:** 2026-12-24
- **Changes:** [ADR 0032](0032-one-row-per-play-from-the-api-and-the-export.md). A track only the export has is no longer always a name: with a found lookup answer it has its ISRC, its length, its album and its artists. `stg_tracks.source` is `api`, `lookup` or `export`, and `export` now means a name and nothing else. A play only the export has carries the album of its track in `fct_plays`, and the test that a play's album matches its track's leaves no play out. The union in `stg_plays`, its key and the rule for a counted play stand.

## Context

Phase 3, step 8 rebuilds the marts on the whole history. Until now a track only the export has was a name: no ISRC, no length, no album and no artists ([ADR 0032](0032-one-row-per-play-from-the-api-and-the-export.md)). So a count by album or by artist was short for the years before the sync.

The track lookups ask Spotify about each of those tracks, and `make load` reads the answers into `raw.tracks` ([ADR 0031](0031-track-lookups-land-on-the-laptop-only.md)). No model read that table. This step makes the catalogue's four staging models read it: `stg_tracks`, `stg_albums`, `stg_track_artists` and `stg_album_artists`.

What was already fixed:

- A found answer is a whole track, in the shape of the track inside a play: its ISRC, its length, its artists and its album, with the album's own artists.
- `raw.tracks` has one row per answer, keyed on `track_id`, the ID that was asked for. The `id` inside the answer can be another one, when Spotify has relinked the track. `found` is false for a track Spotify answered 404 for, whose answer is an error object.
- An answer carries no fetch time: `raw.tracks` has no `fetched_at`.
- Staging keeps one copy of each track and each album, the one fetched last, and a track and its credits come from the same copy ([ADR 0024](0024-staging-holds-the-play-only.md)). Staging has no joins ([data model](../data-model.md)).
- Artists are reached through the bridges, and every track with artists has exactly one at position 0 ([ADR 0009](0009-artists-only-through-bridges.md)).
- A play carries its own `album_id`, joined straight to `dim_album`, and a test fails the build when it differs from its track's ([ADR 0007](0007-album-as-its-own-dimension.md)). The export gives no album ID, so a play only the export has carried none, and that test let every such play pass ([ADR 0032](0032-one-row-per-play-from-the-api-and-the-export.md)).

That leaves five questions:

- A track can now be described three times over: by the API's plays, by a lookup's answer and by the export's name. Which one is kept?
- Under which ID is a relinked answer read?
- An album can be in the API's plays and in several answers. Which copy is kept?
- What becomes of a track with no answer yet, or a not-found one?
- Where does a play only the export has get its album?

## Decision

**1. The API's copy wins, then a lookup's answer, then the export's name.** One row per track, from the first of these that exists:

- the API's newest copy, when a play the API returned carries the track. `source` is `api`.
- otherwise the lookup's answer, when Spotify had the track. `source` is `lookup`.
- otherwise the name on the export's newest record, with no ISRC, no length and no album. `source` is `export`.

The track's credits come from the same copy as its row: the API's, or the answer's. A track whose `source` is `export` has none.

**2. A lookup's row is keyed on the ID that was asked for.** That is `raw.tracks.track_id`, the ID the export's plays carry. The `id` and the `uri` inside the answer are never read, so a relinked answer describes the track that was asked for, and no row of any model is keyed on the other ID. The row's `track_uri` is `spotify:track:` and then the ID asked for.

**3. An album keeps the API's copy, and otherwise one answer's.** The album inside a found answer is read the way the album inside a play is. When the API's plays carry the album, the API's newest copy is kept. When only answers carry it, one for each of its tracks that was looked up, the answer whose file name sorts last is kept. An answer's file is named for its track's ID, so that is the answer for the highest track ID, and it is the same on every build. The album's credits come from the same copy as its row.

**4. A track with no answer, or a not-found one, stays a name.** It keeps the row [ADR 0032](0032-one-row-per-play-from-the-api-and-the-export.md) gave it, with `source` `export`, and has no rows in the bridges. No test fails on it: the test that a track has one primary artist leaves out an `export` track while the bridge holds nothing for it, and no other track. A track a lookup describes is held to that test, as the API's are.

**5. A play only the export has takes the album of its track, in `fct_plays`.** `stg_plays` is unchanged: the export gives no album ID, and staging has no joins. `fct_plays` joins each play to its track in `stg_tracks`, on the track ID, and a play only the export has carries that track's `album_id`:

- the API's album, for a track the API has returned at some other time.
- the album in the lookup's answer, for a track a lookup describes.
- none, for a track that is still only a name.

A play only the export has is an `export` row of `stg_plays` with no `fetched_at`. A play the API has keeps the album its own row says, with an export record or without.

The test that a play's album matches its track's leaves no play out any more. A play of a track that has an album must carry it, and only a play of a track with no album may have none.

**How it is built.** Each of the four models puts the API's copies and the found answers one under the other (`union all`), with a number beside each row, `source_rank`: 1 for the API and 2 for a lookup. The macro that keeps the newest copy, `keep_newest_copy`, sorts on that number first. So the pick between the two sources is written once, beside the rule for the newest copy, and every model picks the same way. There is no join.

**What goes with it:**

- `raw.tracks` is declared as a dbt source, the fourth. Its key, `track_id`, has the built-in `unique` and `not_null` tests, and each other column has `not_null`.
- A row read from an answer has no `fetched_at`, in all four models. Its `source_file` is the answer's file.
- `dim_artist` keeps the name on the credit fetched last. A credit from an answer has no fetch time and comes after every credit that has one, so the API's name for an artist wins over a lookup's. Among credits with no fetch time the rest of the order decides, as it does for a tie: a track's credit before an album's, then the highest track or album ID.
- A blank name falls back to the export's. Spotify can answer for a track it has pulled with its fields empty. When the kept copy's name is null or blank, the track takes the name its newest export record gives it, when the export names it, and has no name otherwise. Every other column stays the kept copy's, and `source` still says whose row it is. A length of 0 is read as no length.
- A found answer is a track whether or not a play points at it. The lookups only ask about a track the export plays, so this is a track whose every record has no readable time, which `stg_plays` drops. It is a row of `dim_track` with no play.
- The album in a found answer is an album whether or not the answer's track is kept. An answer for a track the API has returned since loses to the API's copy, and its album is still read, as the album on an older copy of a play is.

## Why

- **The API over a lookup.** Both are Spotify describing the same track. The API's copy came with a play and is fetched again every time the track is played, so it is the fresher of the two and it is the one the play's own `album_id` came from. Keeping it means a track both describe never disagrees with its plays. The lookups only ask about tracks the API never carried, so the two meet only when a later sync brings a track that was looked up before.
- **Not "the newest copy wins".** That is the rule among the API's copies, and it needs a fetch time on each. An answer has none. A fixed order between the sources needs nothing added to `raw.tracks`, and the answers already saved keep working.
- **The ID asked for.** It is the ID the plays carry. A row keyed on the answer's own ID would be a track no play points at, and the plays' track would stay a name.
- **The file name among answers.** Nothing in an answer says which of two is newer. The file name is fixed, so every build keeps the same answer, and it is how the macro already breaks a tie between the API's copies.
- **In the macro.** The four models must pick the same copy, or a track's credits could come from another copy than its row. The macro is where that rule already lives.
- **The album through the track, in the fact.** A lookup answers about a track, so the album reaches the play through its track. Staging has no joins, and `fct_plays` already joins each play to its session.
- **From `stg_tracks`, not `dim_track`.** The two have the same rows. The album test compares `fct_plays` with `dim_track`, and dbt skips what is built from a table when a test on everything that table was built from fails. While `fct_plays` is not built from `dim_track`, a failure of the album test skips no model, as before.

## Alternatives considered

- **Add a fetch time to `raw.tracks`** and let the newest copy win across both sources. One rule for everything. But the loader and the table would change, and an answer's file carries no time to read: the lookups would have to save one, and the answers already saved have none.
- **A lookup's answer over the API's copy.** No reason to: the answer is fetched once and the API's copy on every play.
- **Key a relinked answer on its own `id`.** The ID Spotify plays now. But the export's plays carry the old one, so they would find no album and no artists.
- **Join the answers on in an intermediate model.** Staging stays as it was. But the catalogue would then be split over two layers, and the rule for which copy is kept would be written twice.
- **Fill the album in `stg_plays`.** One place for every column of a play. But it is a join in staging.
- **Leave the play's album empty and reach the album through `dim_track`.** No join in the fact. But the dashboard joins `fct_plays` straight to `dim_album` ([ADR 0007](0007-album-as-its-own-dimension.md)), so the years before the sync would have no album.
- **Leave out a found answer no play points at.** `dim_track` would hold played tracks only. But every one of the four models would have to read the export to know, and the case can't happen while the lookups ask only about the export's tracks.

## Consequences

- The catalogue is built and tested on fake data. The first real lookups are loaded, so on my real warehouse `raw.tracks` holds the answers saved so far, and a track not looked up yet is still a name. The first real build of the whole history has run: a real `make all` passed, every model and every test, on those answers.
- `stg_tracks.source` has a third value, `lookup`. `export` now means exactly "a name and nothing else": a track not looked up yet, or one Spotify didn't have.
- A track that is looked up after a build changes from `export` to `lookup` on the next one, and gains its album and its bridge rows. Nothing keeps the old row: the marts are made again whole.
- A track the lookups answered and a later sync then carries changes from `lookup` to `api`. Its details can change with it, where the two copies differ.
- A play only the export has follows its track. When the track's album changes, because a lookup answers later or a later sync returns the track on another album, the play's album changes with it on the next build. A play the API has keeps the album it was played on.
- The album test reads `fct_plays` and `dim_track` and no longer `stg_plays`. A track the API returned on two albums still fails it, on purpose.
- A relinked track is one track here, under the old ID. If the API later plays it under the new ID, that is a second row of `dim_track`: the two IDs are not merged. Nothing handles this.
- A known limit, not handled: a found answer with an empty artist list, or one that names the same artist twice, would fail the build's tests, loudly. The first fails the test that a track has one primary artist, and the second the bridge's key test. The same shape from the API always would have. The first real build passed its tests on the answers saved so far, and none of those answers has an empty artist list or a blank track name. The limit stands for the answers not fetched yet.
- `dbt build` has 6 more tests, all on `raw.tracks`: 118 tests and 17 models, `PASS=135`.
