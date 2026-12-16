# Phase 5: photos and Google Timeline

Outline only. It gets a full spec when it starts. Photos come first, then Google Timeline, in one phase ([ADR 0019](../adr/0019-five-phases-each-ending-in-something-that-works.md)).

## Photos

- **Sources:** Google Takeout (photos with JSON sidecar files holding taken time and GPS). Apple Photos metadata via `osxphotos`. Not the Google Photos API, which since 2025 only lets apps read photos they created.
- **Build:** photo adapters into `raw.photos` (metadata only), thumbnails in private storage, `stg_photos`, shared `dim_place`, photo events in `fct_life_events`, a day view page in the dashboard.
- **Photos are done when:** any day shows plays and photos in order.

## Google Timeline

- **Sources:** the Timeline export from Google Maps on the phone, plus older Takeout history if available. One adapter per format version. Check the current export steps before starting; this product changed in 2024.
- **Build:** `raw.location_points`, `stg_visits`, `stg_trips`, visits and trips in `fct_life_events`, joins such as songs played on road trips, and a map on the day view.

## Done when

The day view shows where I was, what I played and my photos, with a map.

## Shared model: `fct_life_events`

`user_id, event_id, event_type, source, started_at, ended_at, local_tz, place_id, lat, lon, ref_id`

A thin index over every event type. Each type keeps its own detailed fact table.

## Privacy

In phase 5, privacy is the main design constraint. Location and photos stay private or local. Anything public uses generated fake data.
