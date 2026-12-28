"""One question about the warehouse: too many detail pages to build one for each?

The detail pages (an artist's, a song's, a playlist's) can take one of two shapes: one
built page for each artist, song and playlist, or one page per kind that shows whichever
one is asked for. One built page each is only kept while the whole site still builds in
under 5 minutes. This counts the pages that shape would need, and compares the count with
the largest number that built in that time (THRESHOLD).

It prints one word and nothing else: `yes` when there are more pages than the threshold
(so: one page per kind), `no` when there are not (so: one built page each). The count
itself is never printed.

What gets a page: each song and each playlist with a counted play, and each artist who is
the primary artist of a song with one. They are counted by ID, so two with one name are two.

It asks the loader's own rule which warehouse to read (ingestion/warehouse_path.py), as
`make build` does. It takes no argument and has no setting of its own. The warehouse is
opened read-only and asked one query: nothing is written and nothing is sent anywhere.

Run it from the repo's root, by its path:

    PYTHONPATH=. .venv/bin/python dashboard/detail_pages_shape.py

Whatever goes wrong (no warehouse, one that another program has open, models not built
yet), it prints one fixed line on stderr, nothing on stdout, and exits 1.
"""

import sys

import duckdb

from ingestion.warehouse_path import warehouse_path

# The largest number of detail pages tried with which `make dashboard-build` built the
# whole site in under 5 minutes. Measured on my laptop on 28 December 2026, on a made-up
# history of 12 years and 250,000 plays, with one built page for each artist, song and
# playlist: 600 pages took 285 seconds and 1,000 took 400. Other work ran on the laptop
# beside both builds, which slows a build and so can only make this number too low.
THRESHOLD = 600

NO_ANSWER = (
    "No answer: the warehouse could not be read. Run `make all`, close whatever has it "
    "open, and try again."
)

# One row, one number: the songs, the playlists and the primary artists that have a
# counted play, added up. count(distinct ...) leaves out a play with no playlist, and the
# inner join leaves out a song with no artist yet. Each count is one row even with no
# play at all, so the sum is then 0 and never empty.
PAGES = """
    with counted as (
        select
            track_id,
            playlist_id
        from marts.fct_plays
        where is_counted
    ),

    own as (
        select
            count(distinct track_id) as songs,
            count(distinct playlist_id) as playlists
        from counted
    ),

    primary_artists as (
        select count(distinct bridge.artist_id) as artists
        from counted
        inner join marts.bridge_track_artist as bridge
            on counted.track_id = bridge.track_id
            and bridge.artist_position = 0
    )

    select own.songs + own.playlists + primary_artists.artists
    from own
    cross join primary_artists
"""


def answer() -> str:
    """`yes` when the warehouse needs more detail pages than the threshold, `no` otherwise."""
    con = duckdb.connect(str(warehouse_path()), read_only=True)
    try:
        (pages,) = con.execute(PAGES).fetchone()
    finally:
        con.close()
    return "yes" if pages > THRESHOLD else "no"


def main() -> None:
    try:
        word = answer()
    except Exception:
        print(NO_ANSWER, file=sys.stderr)
        sys.exit(1)
    print(word)


if __name__ == "__main__":
    main()
