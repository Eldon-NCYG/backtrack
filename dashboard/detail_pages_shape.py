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

Run it with `make detail-shape`, and in no other way. Only `make` reads `.env`: run by
hand, this file would answer for the fake warehouse without a word. `FAKE=1` after it asks
about the fake one on purpose. It asks the loader's own rule which warehouse to read
(ingestion/warehouse_path.py), takes no argument and has no setting of its own. The
warehouse is opened read-only and asked one query.

Whatever goes wrong (no warehouse, one another program has open, models not built yet,
no way to the loader's code), it prints one fixed line on stderr and exits 1.
"""

import sys

try:
    import duckdb

    from ingestion.warehouse_path import warehouse_path
except ImportError:  # run by its path: `main` then stops on its one line
    duckdb = warehouse_path = None

# The largest number of detail pages tried with which `make dashboard-build` built the
# whole site in under 5 minutes. Measured on my laptop on 28 December 2026, on a made-up
# history of 12 years and 250,000 plays, with one built page for each artist, song and
# playlist: 600 pages took 285 seconds and 1,000 took 400. Other work ran on the laptop
# beside both builds, which slows a build and so can only make this number too low.
THRESHOLD = 600

NO_ANSWER = (
    "No answer: the warehouse could not be read. Run `make all`, close whatever has it "
    "open, and run `make detail-shape` again."
)

# One row, one number: the songs, playlists and primary artists with a counted play, added
# up. count(distinct ...) leaves out a play with no playlist, and the inner join a song
# with no artist yet. Each count is one row even with no play, so the sum is never empty.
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
