"""Generate fake data for development, tests and CI: `make fake`.

Each source's fake is in that source's folder, and this file runs them in turn and
writes what they build, all of it under data/fake/.

First the API: a week of fake recently-played responses and playlist answers, in the
same layout as the real raw zone (see api/fake_api.py).

It also writes a fake export, the download as Spotify would deliver it, beside the fake
raw zone and never in it (see export/fake_export.py). Its records carry a made-up `ip_addr`,
and a raw zone never holds one:

    data/fake/export/Streaming_History_Audio_<year>.json

Then it lands the cleaned copy of that export in the fake raw zone, in the folder of the
generator's fixed delivery date, with `ip_addr` dropped. The export's uploader does the
cleaning and the landing (see export/upload_export.py): this file only calls it.

Last it writes fake answers to the track lookups, for the fake export's own tracks, into
the fake raw zone's folder for them (see lookups/fake_tracks.py): most found, one not found, and
one track left with no answer, as if not looked up yet:

    data/fake/raw/spotify_api/tracks/found/<track id>.json
    data/fake/raw/spotify_api/tracks/not_found/<track id>.json

Everything comes from a seeded random generator and a fixed start date, so the same
seed always gives the same files. The export and the answers each draw from a generator
of their own, so neither can move the API's files. Nothing here reads RAW_ROOT or
touches real plays.

The path is relative, like every path the Makefile uses: run it from the repo root.
"""

import argparse
import shutil
import sys

from ingestion.api.fake_api import (
    build_playlist_answers,
    build_responses,
    playlists_in,
    write_playlist_answers,
    write_responses,
)
from ingestion.export import fake_export, upload_export
from ingestion.export.fake_export import FAKE_EXPORT_DIR
from ingestion.lookups import fake_tracks
from ingestion.raw_zone import EXPORT_DIR, PLAYLIST_DIR, SOURCE_DIR, TRACK_DIR
from ingestion.zones import FAKE_RAW_ROOT


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate fake recently-played responses.")
    parser.add_argument("--seed", type=int, default=1, help="same seed, same files (default 1)")
    parser.add_argument(
        "--days", type=int, default=7, help="days of listening (default 7; fewer may miss cases)"
    )
    args = parser.parse_args()
    if args.days < 1:
        parser.error("--days must be at least 1")

    responses = build_responses(args.seed, args.days)
    answers = build_playlist_answers(args.seed, args.days)
    # Built from the finished responses, so the export holds the same plays the API returned.
    export = fake_export.build_export(args.seed, responses)
    # Built from the finished export and responses, with a generator of their own.
    lookups = fake_tracks.build_answers(args.seed, export, responses)

    # The clean-up below deletes five folders. If any folder on the way to them were a
    # symlink, the delete would follow it out of the fake data, possibly into real plays
    # or the real download.
    target = FAKE_RAW_ROOT / SOURCE_DIR
    playlist_target = FAKE_RAW_ROOT / PLAYLIST_DIR
    # Where the cleaned fake export lands in the fake raw zone: every delivery's folder.
    export_target = FAKE_RAW_ROOT / EXPORT_DIR
    # Where the fake answers to the track lookups land: beside the plays and the playlists.
    track_target = FAKE_RAW_ROOT / TRACK_DIR
    on_the_way = (
        FAKE_RAW_ROOT.parent,
        FAKE_RAW_ROOT,
        target.parent,
        playlist_target.parent,
        export_target.parent,
        track_target.parent,
    )
    # The download's folder sits in data/fake too, which on_the_way already covers.
    cleared = (target, playlist_target, export_target, track_target, FAKE_EXPORT_DIR)
    for folder in (*on_the_way, *cleared):
        if folder.is_symlink():
            sys.exit(f"Refusing to run: {folder} is a symlink. Fake data needs a real folder.")

    # Start clean, so files from an earlier run with other settings don't linger. The
    # fake raw zone is write-once to the uploader, so a cleaned file left from an earlier
    # run would be kept as "already there": clearing the folder is what makes two runs
    # give the same files.
    for folder in cleared:
        if folder.exists():
            shutil.rmtree(folder)
    write_responses(FAKE_RAW_ROOT, responses)
    write_playlist_answers(FAKE_RAW_ROOT, answers)
    # The fake download goes beside the fake raw zone, never in it: it holds `ip_addr`.
    fake_export.write_export(FAKE_EXPORT_DIR, export)
    # The fake raw zone gets the cleaned copy, landed by the uploader's own functions:
    # the same cleaning, proof and landing `make upload FAKE=1 CONFIRM=1` does.
    try:
        landed_in, landed, _ = upload_export.land_fake()
    except upload_export.UploadError as problem:
        sys.exit(f"Could not land the cleaned fake export: {problem}")
    # The fake answers to the track lookups, as `make enrich` would have saved them.
    fake_tracks.write_answers(FAKE_RAW_ROOT, lookups)

    items = [item for _, response in responses for item in response["items"]]
    distinct = {(item["played_at"], item["track"]["id"]) for item in items}
    played = sorted(item["played_at"] for item in items)
    empty = sum(1 for _, response in responses if not response["items"])
    print(f"Wrote {len(responses)} fake responses to {target} (seed {args.seed})")
    print(f"Plays: {len(distinct)} distinct, across {len(items)} rows in all responses")
    print(f"Date range: {played[0]} to {played[-1]}")
    print(f"Empty responses: {empty}")

    played_from = {playlist_id for _, r in responses for playlist_id in playlists_in(r)}
    answered = {playlist_id for _, playlist_id, _ in answers}
    names = {(playlist_id, details["name"]) for _, playlist_id, details in answers}
    print(f"Playlist answers: {len(answers)}, written to {playlist_target}")
    print(
        f"  {len(played_from)} playlists played from, "
        f"{len(played_from - answered)} never readable, "
        f"{len(names) - len(answered)} renamed part-way"
    )

    records = [record for _, file_records in export for record in file_records]
    # The export stops before the week does, so it holds most of the API's plays, not all.
    also_in_api = fake_export.shared_plays(export, responses)
    print(f"Wrote {len(export)} fake export files to {FAKE_EXPORT_DIR}")
    print(
        f"Export records: {len(records)}, "
        f"holding {also_in_api} of the API's {len(distinct)} plays too"
    )
    print(f"Export date range: {records[0]['ts']} to {records[-1]['ts']}")
    print(f"Landed {landed} cleaned fake export files, with ip_addr dropped, in {landed_in}")

    own = fake_tracks.own_tracks(export, responses)
    found = sum(1 for lookup in lookups if lookup.found)
    print(
        f"Wrote {len(lookups)} fake track answers to {track_target}: "
        f"{found} found, {len(lookups) - found} not found"
    )
    print(
        f"  {len(own)} tracks only the fake export has, "
        f"{len(own) - len(lookups)} not looked up yet"
    )


if __name__ == "__main__":
    main()
