# Data sources

Phase 1 collects from the Web API only ([ADR 0004](adr/0004-api-first-mvp.md)). Phase 2 loads the API plays into the warehouse, and phase 3 uploads the export to the same raw zone and loads it as the backfill ([ADR 0019](adr/0019-five-phases-each-ending-in-something-that-works.md), [ADR 0020](adr/0020-duckdb-and-dbt-before-the-export.md)).

## Spotify Web API: recently played (phase 1)

- `GET /v1/me/player/recently-played`, scope `user-read-recently-played`. Setup: [the runbook](runbooks/spotify-api-setup.md).
- Returns at most the **last 50 plays** (`limit` defaults to 20, so ask for 50). `before` and `after` (Unix ms) only move within those 50, one per request. It can't backfill.
- Each item has `played_at` (UTC), a full `track` object and a `context` (playlist, album, artist, or null).
- No `ms_played`, `skipped` or `reason_end`. Music only: the endpoint doesn't return podcast episodes.
- Keep `track.external_ids.isrc`. Phase 4's MusicBrainz genre fallback looks recordings up by it.
- Album cover art comes with every play, in `track.album.images`: URLs in several sizes, widest first. A track has no image of its own. The artists inside a play are the short version, with no images. Artist photos need `GET /artists/{id}` (phase 4).
- Images are links to Spotify's image server, not files. Store the URL, and don't download the images: Spotify's terms forbid copying its content. Wherever a cover or artist photo is shown, keep it uncropped with nothing on top, link it to the album or artist on Spotify, and show the Spotify logo ([design guidelines](https://developer.spotify.com/documentation/design)). The dashboard shows the logo at the foot of every page, from Spotify's own file, unaltered: the white one, which the guidelines give for a dark background, wider than the 70 px they ask for and with clear space round it. The guidelines ask for corners of 4 px on small artwork and 8 px on large, which the Overview's covers have.

```json
{
  "items": [{
    "played_at": "2026-11-24T21:05:00.000Z",
    "track": {
      "id": "4cOdK2wGLETKBW3PvgPWqT",
      "name": "Never Gonna Give You Up",
      "duration_ms": 213573,
      "external_ids": { "isrc": "GBARL9300135" },
      "artists": [{ "id": "0gxyHStUsqpMadRV0Di1Qt", "name": "Rick Astley" }],
      "album": { "id": "6N9PS4QXF1D0OWPk0SXTb4", "name": "Whenever You Need Somebody" }
    },
    "context": { "type": "playlist", "uri": "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M" }
  }],
  "cursors": { "after": "1795554300000", "before": "1795554000000" }
}
```

### What a live response showed

Checked against my own account on 2026-11-28, looking at field names, types and cursor behaviour only.

- `after` is exclusive: asking for plays after a given `played_at` doesn't return that play again.
- `cursors.after` equals the newest `played_at` in the response, as Unix milliseconds.
- When there is nothing to return, the response is `"items": []` with `"cursors": null` and `"next": null`. It is not an error.
- Two different tracks can carry the same `played_at`, to the millisecond. `played_at` alone can't identify a play. `played_at` plus the track ID can.
- `context` is null on some plays.
- Refreshing the access token doesn't return a new refresh token, so the stored one stays valid until it expires.

`make fake` generates responses with these same traits, from invented tracks. See `ingestion/api/fake_api.py`.

A fake album carries the fields of a real one that the track, album and artist models read: `album_type`, `artists` (the album's own list), `images`, `release_date`, `release_date_precision`, `total_tracks` and `uri`. The first three albums played in a fake week are awkward on purpose: a compilation whose album artist is on none of its tracks, an album whose release date is only a year, and an album with no images.

### What the first real load showed

The key of a play waited on real data. `make load` checks it every time it runs: it counts the responses that hold the same `played_at` and track ID twice. The first real load ran on 2026-12-18, across every response saved so far. It found none, as in the fake data: within a response, no two plays share the pair.

So `played_at` plus the track ID is the key of a play, and the one `stg_plays` removes the repeats on ([ADR 0021](adr/0021-staging-removes-the-repeats.md)). The same pair in two responses is one play, seen twice.

### Access and limits

Checked against Spotify's developer docs on 2026-11-25. Spotify tightened development mode in February 2026, so re-check before relying on anything not listed here.

- A personal app runs in **development mode**: the owner needs Spotify Premium, one app per developer, up to five authorised users. If Premium lapses the app stops working.
- Auth is the OAuth authorization code flow. Access tokens last 1 hour. The **refresh token lasts 6 months** from the day I approve the app, and refreshing doesn't extend it.
- A loopback redirect URI must use `http://127.0.0.1:<port>`. `localhost` is rejected.
- Development mode no longer returns track `popularity`, or artist `popularity` and `followers`. `external_ids` (ISRC) is still returned.
- The batch endpoints (`GET /tracks?ids=`, `GET /artists?ids=`) are gone. Lookups are one request per item.
- Checked again on 2026-12-24 for the track lookups: [what the docs say](#what-the-docs-say).

## Spotify Web API: playlist details (phase 1)

A play started from a playlist carries only the playlist's URI. The sync looks up the rest, after the plays are saved ([ADR 0008](adr/0008-sync-fetches-playlist-details.md)).

- `GET /v1/playlists/{id}`, with a `fields` filter that asks for the details and leaves out the track list: `name`, `description`, `owner`, `images`, `public`, `collaborative` and `snapshot_id`.
- Scopes: none for a public playlist. `playlist-read-private` and `playlist-read-collaborative` for my private and shared ones. Both only read.
- `snapshot_id` changes whenever the playlist does, so it shows whether two answers describe the same version.
- The playlist's image is a link, like an album cover. The same rules apply: store the URL, don't download it. Unlike an album cover's, the address is temporary: Spotify's API reference says it expires in less than a day. The warehouse holds the address the last sync saved for the playlist, so the dashboard shows a playlist's cover only while that address still works.

### What a live response showed

Checked against my own account on 2026-11-30, looking at status codes, sizes and field names only.

- A public playlist answers 200, even with only `user-read-recently-played` granted.
- A playlist made by Spotify answers 404. Development mode apps can't read Spotify's editorial and algorithmic playlists, so those stay a bare URI.
- One answer is about 700 bytes with the filter and about 218 KB without it. Unfiltered, the track list comes back under `items` (it was `tracks` before February 2026). Spotify's docs say it is only returned for playlists I own or collaborate on.

`make fake` writes playlist answers with these same fields, beside its fake plays. One of its three playlists never gets an answer, one is renamed part-way through the week and one is private. The private one also has an empty `images` list and a null `description`. Spotify's docs allow both, though my own playlists haven't shown either yet.

## Spotify extended streaming history (export, phase 3)

- Requested from Spotify's privacy settings, under Download your data → **Extended streaming history**, a separate package from the account data. Covers the lifetime of the account, and Spotify says it can take up to 30 days to arrive. See [the runbook](runbooks/request-spotify-export.md).
- Files: `Streaming_History_Audio_*.json`, each a JSON array with one object per play.
- The download also holds video files, `Streaming_History_Video_*.json`, and a PDF. Both are left out: only the audio files are uploaded ([ADR 0027](adr/0027-one-folder-per-export-delivery.md)).
- `ts` is when the stream ended, in UTC.
- Real files also contain `ip_addr` (dropped by the uploader before anything leaves the laptop, and never stored), podcast and audiobook fields, and `offline_timestamp`.

### The fields of a record

Checked on 2026-12-22, looking at file names, sizes, field names and types only. No values were read.

Every record has the same 23 fields, in this order. There is no user agent field.

| Field | Type |
|---|---|
| `ts` | text |
| `platform` | text |
| `ms_played` | integer |
| `conn_country` | text |
| `ip_addr` | text (dropped before the upload, never stored) |
| `master_metadata_track_name` | text or null |
| `master_metadata_album_artist_name` | text or null |
| `master_metadata_album_album_name` | text or null |
| `spotify_track_uri` | text or null |
| `episode_name` | text or null |
| `episode_show_name` | text or null |
| `spotify_episode_uri` | text or null |
| `audiobook_title` | text or null |
| `audiobook_uri` | text or null |
| `audiobook_chapter_uri` | text or null |
| `audiobook_chapter_title` | text or null |
| `reason_start` | text |
| `reason_end` | text |
| `shuffle` | true or false |
| `skipped` | true or false |
| `offline` | true or false |
| `offline_timestamp` | integer or null |
| `incognito_mode` | true, false or null |

A play of a track should fill the four track fields and leave the episode and audiobook fields null. A podcast episode should fill the three episode fields, and an audiobook the four audiobook fields, each with the track fields null. That is what the field names suggest, not something read off the values: the profile in phase 3, step 5 checks it.

An invented record, with the fields a track leaves null taken out:

```json
{
  "ts": "2026-11-24T21:05:00Z",
  "ms_played": 213573,
  "platform": "iOS 18.1 (iPhone16,1)",
  "conn_country": "NZ",
  "master_metadata_track_name": "Never Gonna Give You Up",
  "master_metadata_album_artist_name": "Rick Astley",
  "master_metadata_album_album_name": "Whenever You Need Somebody",
  "spotify_track_uri": "spotify:track:4cOdK2wGLETKBW3PvgPWqT",
  "reason_start": "trackdone",
  "reason_end": "trackdone",
  "shuffle": false,
  "skipped": false,
  "offline": false,
  "incognito_mode": false
}
```

### The fake export

`make fake` writes a fake export with these same 23 fields to `data/fake/export/`, beside the fake raw zone, never in it: a fake download, as Spotify would deliver it, so each record carries a made-up `ip_addr`, from the address ranges reserved for documentation (192.0.2.0/24, 198.51.100.0/24 and 203.0.113.0/24). See `ingestion/export/fake_export.py`.

The fake raw zone gets the cleaned copy: `make fake` then lands each file there with `ip_addr` dropped, using the uploader's own cleaning and its proof of it (`ingestion/export/upload_export.py`).

A cleaned file, fake or real, is written as compact JSON: the same records and fields in the same order, text that isn't ASCII kept as text, and no spacing between them. It holds what was delivered with `ip_addr` dropped, and is not byte for byte the delivered file.

It holds what the uploader, the loader and the union must cope with:

- Plays from long before the fake API's week, some of tracks the fake API never returned, with names that aren't ASCII.
- The fake API week's own plays, with the same track URIs, so the union can prove the export wins where the two overlap. Each ran 30 seconds or more and was not skipped, as a play the API lists did.
- A podcast episode and an audiobook chapter.
- An offline play with an `offline_timestamp`, a skipped play, a play under 30 seconds and a play in incognito mode.
- One pair of exact duplicates: a record written twice.

The overlap follows what the real one showed ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)):

- The fake export stops before the fake API's week does, so the week's last plays are the API's alone.
- Inside the week it holds a skipped play and a play under 30 seconds that the fake API never returned, and whole plays from a gap in the fake sync.
- One play of the week is recorded twice at the same `ts`, with two listen times, and the longer one is the one to keep.
- One pair of older records shares a `ts` and a track and is tied on `ms_played`, so only the file name and the position can pick between them.

The `ts` of a play the fake API also returned comes from one function, `overlap_ts`: the API's `played_at`, read as the play's end and cut to whole seconds. Both mark the end of a play, so the `ts` is at or just before the `played_at`, less than a second apart. That was an assumption when the fake export was first built, and the real overlap confirmed it.

## Spotify Web API: track lookups (phase 3)

The export names a track by its URI and three names. It has no ISRC, no album ID and no artist IDs. `make enrich` asks Spotify for each track that only the export has ([ADR 0031](adr/0031-track-lookups-land-on-the-laptop-only.md)).

- `GET /v1/tracks/{id}` ("Get Track"): "Get Spotify catalog information for a single track identified by its unique Spotify ID."
- One request per track. The batch endpoints ("Get Several ...") were removed in February 2026.
- The lookups send no `market`. Spotify's docs: "If a valid user access token is specified in the request header, the country associated with the user account will take priority over this parameter."
- Scopes: none. An app-only token (client credentials) "can only call endpoints that don't access user information, such as search and artist, album and track metadata", so it would work too. This project reuses the user token the sync already has.

### What the docs say

Checked against Spotify's developer docs on 2026-12-24.

- The response lists `album` (`id`, `name`, `album_type`, `total_tracks`, `images`, `release_date`, `artists`), `artists` (`id`, `name`), `duration_ms`, `external_ids` (`isrc`, `ean`, `upc`), `is_playable` and `restrictions`.
- The reference marks `external_ids` and `available_markets` as Deprecated.
- The February 2026 changelog removed `available_markets`, `linked_from` and `popularity` from the Track object. It removed `external_ids` too, and that was reverted in March 2026. So an answer can still carry the ISRC.
- Relinking applies when a market is in play, and the user's country is. So the `id` in an answer can differ from the ID that was asked for, and without `linked_from` the answer no longer says which track it was relinked from. That is why each answer is saved under the ID that was asked for.
- A rate limit and a quota error both return HTTP 429 with a `Retry-After` header. A quota error's body holds `"reason": "QUOTA_EXCEEDED"`. A rate limit's has no `reason`.
- "Personal apps are subject to a quota system that limits the total number of requests made across all apps belonging to a single developer account."
- On a quota error: "stop sending requests to the affected endpoints and don't retry automatically. Wait until the time specified in the Retry-After header has passed, which can be much longer than for a rate limit."
- The quota's size is not published, and the lookups share it with the sync. That is why a run is slow and stops at the first quota error.

### What my own responses showed

Checked on 2026-12-24 against the project's recent recently-played responses, as a yes-or-no check of field names only.

- A track in them still carries `external_ids.isrc`, `album.id` and `artists`.
- None carries `linked_from`.

### How the lookups use it

- A 200 is saved as delivered, in `spotify_api/tracks/found/<track id>.json` in the raw zone on my laptop.
- A 404 is an answer too: the track is gone from Spotify. Its error body is saved as delivered in `spotify_api/tracks/not_found/<track id>.json`, so it is not asked for again.
- A 429 with no `reason` is waited for as `Retry-After` says, or 30 seconds when the header is missing or isn't a whole number of seconds. The wait is never shorter than the 2 second pause. The third in a row stops the run.
- A 429 with `QUOTA_EXCEEDED`, or with any other `reason`, stops the run at once with no retry. So does one that asks for a wait of more than 300 seconds. Each of these stops says how long Spotify asked for, when it said.
- A 401 gets one new access token, and the same track is asked for again. A second 401 for that track stops the run. An access token lasts an hour, and a laptop that slept can be past it without knowing.
- An answer is saved only if it is one JSON object in UTF-8, which is what the load can read. Anything else stops the run and is not saved.
- Any other status, and a request that gets no answer, stops the run. It prints the status or the kind of error, never the body.
- It pauses 2 seconds between requests.

`make fake` writes fake answers with the same fields as a track in a fake plays response, for the tracks only the fake export has. One of them is not found, one is not looked up yet, and one found answer carries another `id` than the one asked for, like a relinked track.

## What each source gives

| | API (phase 1) | Export (phase 3) |
|---|---|---|
| Reach | Last 50 plays | Account lifetime |
| Arrives | On request | Up to 30 days after asking |
| Play time | `played_at` (the play's end, to the millisecond) | `ts` (the play's end, to the second) |
| How long I listened | No, only the track's `duration_ms` | `ms_played` |
| Skips, shuffle, start and end reasons | No | Yes |
| Track, artist and album IDs, ISRC | Yes | Track URI and names only |
| Podcasts | No | Yes (excluded in staging) |

## Open questions

- Does API `played_at` mark the start or the end of a play? The docs only say when the track was played. Before building the union in `stg_plays` (phase 3), compare plays that appear in both sources and record the answer in an ADR. **Answered:** the end. I compared the plays both sources have on 2026-12-24, and `played_at` lines up with the export's `ts`, not with `ts` minus `ms_played`. It is most often at or just after `ts`: the API keeps milliseconds and the export whole seconds. So the union matches an API play to an export record of the same track within 1 second ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)).
- Does the API leave out very short plays that the export keeps? Check the same way. **Answered:** yes, and skipped plays too, however long they ran. The API lists a play when 30 seconds or more were played and it was not skipped: of the rules I tried, that one agrees best with what the API listed. So a counted play is 30 seconds or more and not skipped, and every other music record stays in `fct_plays` uncounted ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)).
