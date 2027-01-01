# Data sources

What Spotify gives us, and what to watch out for. Everything comes from two places: the Web API, which knows my last 50 plays, and the lifetime export, which goes back to my first. How the files are stored is in [architecture.md](architecture.md), and the tables they become are in [data-model.md](data-model.md).

## The two sources

| | Web API | Export |
|---|---|---|
| Reach | Last 50 plays | Account lifetime |
| Arrives | On request | Up to 30 days after asking |
| Play time, in UTC | `played_at` (the play's end, to the millisecond) | `ts` (the play's end, to the second) |
| How long I listened | No, only the track's full length | `ms_played` |
| Skips, shuffle, start and end reasons | No | Yes |
| Track, artist and album IDs, ISRC | Yes | Track URI and names only |
| Playlist it was played from | Yes | No |
| Podcasts | No | Yes, and audiobooks (left out in staging) |

The API also leaves out short and skipped plays, so only plays of 30 seconds or more that weren't skipped are counted ([ADR 0032](adr/0032-one-row-per-play-from-the-api-and-the-export.md)).

## Recently played

`GET /v1/me/player/recently-played`, scope `user-read-recently-played`. The sync asks for all 50.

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

- `before` and `after` only move within the last 50 plays, so they can't reach further back. `after` is exclusive.
- With nothing to return, `items` is empty and `cursors` is null. It is not an error.
- Two different tracks can have the same `played_at`. The key of a play is `played_at` plus the track ID ([ADR 0021](adr/0021-staging-removes-the-repeats.md)). The same play comes back in many responses, and sometimes twice in one, so `stg_plays` keeps one of each.
- `context` is what the play was started from: a playlist, an album, an artist, or null.
- Album covers come with each play. Artist photos don't.

## Playlists

A play carries only its playlist's URI, so the sync looks up the rest ([ADR 0008](adr/0008-sync-fetches-playlist-details.md)).

- `GET /v1/playlists/{id}`, with a `fields` filter that leaves out the track list. That takes an answer from about 218 KB to 700 bytes.
- Public playlists need no extra scope. Private and shared ones need `playlist-read-private` and `playlist-read-collaborative`.
- Playlists made by Spotify answer 404, so they have no name here. A 403 is treated the same way.
- `snapshot_id` changes whenever the playlist does.

## Track lookups

The export has no album ID, artist IDs or ISRC, so `make enrich` asks for each track that only the export has ([ADR 0031](adr/0031-track-lookups-land-on-the-laptop-only.md)).

- `GET /v1/tracks/{id}`, one request per track. It needs no scope.
- The `id` in an answer can differ from the one asked for, because Spotify swaps in the version for my country. So each answer is saved under the ID that was asked for.
- A 404 means the track is gone from Spotify. That is saved too, so it isn't asked for again.
- A 429 means one of two things. A rate limit clears after a short wait. A used-up quota has `"reason": "QUOTA_EXCEEDED"` in its body, and Spotify says not to retry until the `Retry-After` time has passed, which can be much longer.

## The export

Requested from Spotify's privacy page as **Extended streaming history** ([how to request it](runbooks/request-spotify-export.md)). The download holds `Streaming_History_Audio_*.json` files, each a list of plays. It also holds video files and a PDF, which are left out ([ADR 0027](adr/0027-one-folder-per-export-delivery.md)).

Every record has the same 23 fields:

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

The uploaded copy is not byte for byte the delivered file: it is written back as compact JSON with `ip_addr` dropped, with everything else the same and in the same order.

## Access and limits

Checked against Spotify's developer docs on 2026-11-25 and 2026-12-24. Spotify tightened its rules in February 2026, so check again before relying on anything not listed here.

- A personal app runs in **development mode**. It needs Spotify Premium, and stops working if Premium lapses. It allows one app per developer and up to five users.
- An access token lasts 1 hour. The **refresh token lasts 6 months** from the day I approve the app, and refreshing neither extends it nor returns a new one ([setup](runbooks/spotify-api-setup.md)).
- A redirect address on my own machine must be `http://127.0.0.1:<port>`. `localhost` is rejected.
- There is one quota for the whole developer account, so the sync and the lookups share it. Its size isn't published.
- Development mode no longer returns popularity or follower counts, and the requests for many tracks or artists at once are gone. ISRCs are still returned, though Spotify marks them as deprecated.

## Images

- Covers and photos are links to Spotify's servers. Store the link and never download the image, because Spotify's terms forbid it. The README's screenshot is the exception.
- Show an image uncropped with nothing on top, link it to its page on Spotify, and show the Spotify logo ([design guidelines](https://developer.spotify.com/documentation/design)).
- On a dark background the logo is the white one, unaltered, at least 70 px wide and with clear space round it. Small covers get corners of 4 px and large ones 8 px.
- A playlist's image link expires in less than a day, so the dashboard shows the cover only while the last saved link still works.

## Fake data

`make fake` writes made-up versions of all of these, with the fields the pipeline reads and the awkward cases it has to cope with. They are for tests, CI and trying the project out. What each one holds is described in its generator: [plays and playlists](../ingestion/api/fake_api.py), [the export](../ingestion/export/fake_export.py) and [track lookups](../ingestion/lookups/fake_tracks.py).
