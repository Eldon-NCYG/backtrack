-- stg_playlists: one row per playlist per user.
--
-- The sync saves the details of every playlist a play was started from, each time it runs
-- (ADR 0008). So raw.playlists_api has a playlist's answer many times over: one row for
-- each saved answer. This model keeps one answer for each user and playlist, the one
-- fetched last, and pulls the playlist's own fields out of the JSON. A renamed playlist
-- shows its new name, because its newest answer carries it.
--
-- There is a user_id: these are the playlists one user plays from, and each user's sync
-- saves its own answers (ADR 0025).
--
-- A playlist that never got an answer has no row here. A playlist made by Spotify can't
-- be read, so the sync saves nothing for it. Staging doesn't join, so it can't add the
-- missing ones: dim_playlist does, from the plays (ADR 0010).

with source as (

    select
        user_id,
        fetched_at,
        playlist_id,
        answer,
        source_file
    from {{ source('raw', 'playlists_api') }}

),

latest as (

    -- One answer per user and playlist: the newest fetch, and of two fetched at the same
    -- instant the one whose file name sorts last, so the kept answer never depends on the
    -- order the rows are read in. row_number() and qualify work as they do in
    -- macros/keep_newest_copy.sql.
    --
    -- This is that macro's rule written out, not a call to keep_newest_copy. The macro
    -- also sorts by `position`, a play's place in its response, and this table has no
    -- such column: an answer is a whole file. source_file never repeats here:
    -- assert_raw_playlists_api_key_is_unique, a test on the raw table that lives in
    -- transform/tests/, checks source_file across the whole table, not only within one
    -- user and playlist. So the two columns below already put the answers in one fixed
    -- order.
    select
        user_id,
        fetched_at,
        playlist_id,
        answer
    from source
    qualify row_number() over (
        partition by
            user_id,
            playlist_id
        order by
            fetched_at desc,
            source_file desc
    ) = 1

)

select
    user_id,
    playlist_id,
    -- `->>` reads a field as text, as in stg_plays.
    answer ->> 'name' as playlist_name,
    -- As delivered. Most playlists have an empty string here and some have a null: an
    -- empty string stays empty and a null stays null.
    answer ->> 'description' as description,
    -- The owner is an object of its own, one level down.
    answer -> 'owner' ->> 'display_name' as owner_name,
    -- `->>` gives the text `true` or `false`, so each flag is cast back to a boolean. A
    -- null stays null: Spotify's docs allow one for `public`.
    cast(answer ->> 'public' as boolean) as is_public,
    cast(answer ->> 'collaborative' as boolean) as is_collaborative,
    -- The cover: the first image in the list, as in stg_albums. An empty list and a null
    -- both have nothing at place 0, which gives a null.
    answer -> 'images' -> 0 ->> 'url' as image_url,
    -- Spotify's version stamp for the playlist. It changes when the playlist is edited.
    answer ->> 'snapshot_id' as snapshot_id,
    -- When the kept answer was fetched, which says how fresh these details are. An
    -- instant, unchanged from raw.
    fetched_at as last_fetched_at,
    -- The same instant as New Zealand time, in text, for the dashboard's Data health page
    -- to show as it is (macros/nz_text.sql, ADR 0037). A page never turns an instant into
    -- a day or an hour itself.
    {{ nz_text('fetched_at') }} as last_fetched_at_nz
from latest
