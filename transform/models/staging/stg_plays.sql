-- stg_plays: one row per music play, from the two sources together.
--
-- A model is a select statement in a file. dbt wraps it in `create view` and names the
-- view after the file, so this one is staging.stg_plays. Nothing here is stored: the
-- query below runs each time the view is read.
--
-- Two raw tables hold plays. raw.plays_api has the plays the sync fetched, each once for
-- every saved response it was in (ADR 0021). raw.plays_export has the export's records,
-- which reach back years and also cover most of the sync's plays. This model puts the two
-- together so that each play is here once (ADR 0032). It takes five steps:
-- 1. the API's plays, one copy of each (api_plays)
-- 2. the export's music records, one of each (export_plays)
-- 3. both stacked into one list (both_sources)
-- 4. each play that both sources have, found (the four CTEs after it)
-- 5. one row for each play (the final select)
--
-- Staging has no joins, and this model has none. Finding the same play in two tables
-- sounds like a join. It is done here by stacking the two tables (`union all`) and letting
-- each row look at its neighbours with window functions, the way int_sessions looks back
-- one play. The alternative was to match in an intermediate model with a join, which
-- would leave stg_plays holding some plays twice (ADR 0032).
--
-- The play's own fields are here. The track's, album's and artists' details are left for
-- their own staging models (ADR 0024).

with api_source as (

    -- source() names a table dbt reads but doesn't build. It is declared in _sources.yml,
    -- and it is how dbt knows this model depends on the load.
    select
        user_id,
        fetched_at,
        position,
        played_at,
        track_id,
        item,
        source_file
    from {{ source('raw', 'plays_api') }}

),

api_readable as (

    -- The loader keeps a row even when it can't read the play's time or its track ID.
    -- Such a row can't be told apart from another play, so it stops here.
    select
        user_id,
        fetched_at,
        position,
        played_at,
        track_id,
        item,
        source_file
    from api_source
    where played_at is not null
        and track_id is not null

),

api_latest as (

    -- One copy of each play the API returned. A play is its user, its time and its track:
    -- two different tracks can carry the same played_at.
    --
    -- keep_newest_copy is a macro, in macros/keep_newest_copy.sql: dbt swaps the call
    -- below for the SQL it returns. That SQL numbers the copies of each play, newest
    -- fetch first, and keeps number 1, with the file's name and then the place in the
    -- file to break a tie. The rule is in a macro because the catalogue's staging models
    -- keep the newest copy of a track or an album in the same way.
    select
        user_id,
        fetched_at,
        played_at,
        track_id,
        item,
        source_file
    from api_readable
    {{ keep_newest_copy(per=['user_id', 'played_at', 'track_id']) }}

),

api_plays as (

    -- `->` steps into the JSON and gives JSON back. `->>` takes the last step and gives
    -- text. A play with no context has a null there, and both context columns are null.
    select
        user_id,
        played_at,
        track_id,
        item -> 'track' -> 'album' ->> 'id' as album_id,
        item -> 'context' ->> 'type' as context_type,
        item -> 'context' ->> 'uri' as context_uri,
        fetched_at,
        source_file
    from api_latest

),

export_source as (

    select
        user_id,
        position,
        ts,
        track_uri,
        record,
        source_file
    from {{ source('raw', 'plays_export') }}

),

export_music as (

    -- A record's track URI is spotify:track:<id>, and the part after the last colon is
    -- the ID the API gives the same track. regexp_extract gives the text the brackets
    -- matched, or an empty string when the URI has another shape, which nullif turns
    -- into a null.
    --
    -- `->>` gives text, so a number and a true-or-false are cast back. A JSON null comes
    -- out as a SQL null, and stays one.
    select
        user_id,
        -- The export's `ts` is when the play ended, to the second (ADR 0032).
        ts as played_at,
        nullif(regexp_extract(track_uri, '^spotify:track:(.+)$', 1), '') as track_id,
        cast(record ->> 'ms_played' as integer) as ms_played,
        cast(record ->> 'skipped' as boolean) as skipped,
        source_file,
        position
    from export_source
    -- A podcast episode or an audiobook chapter has no track URI: not a music play.
    where track_uri is not null

),

export_plays as (

    -- One record for each play the export holds. The export repeats some records, and
    -- holds some twice with the same time and track and another ms_played (ADR 0032).
    -- Of the records that share a user, a time and a track, the one that played longest
    -- is kept. The file's name and then the place in the file break a tie, earliest
    -- first, so the kept record is the same on every build.
    --
    -- qualify is to a window function what having is to group by: a filter on its
    -- result. `nulls last` puts a record with no ms_played behind every record with one.
    --
    -- As for the API's rows, a record with no readable time or track ID stops here.
    select
        user_id,
        played_at,
        track_id,
        ms_played,
        skipped,
        source_file
    from export_music
    where played_at is not null
        and track_id is not null
    qualify row_number() over (
        partition by
            user_id,
            played_at,
            track_id
        order by
            ms_played desc nulls last,
            source_file,
            position
    ) = 1

),

both_sources as (

    -- The two lists stacked into one. `union all` puts the rows of one select under the
    -- rows of the other. The columns line up by place, so each side says null for what
    -- only the other side knows. Nothing is matched yet: a play both sources have is in
    -- this list twice.
    --
    -- epoch_us is the instant as a whole number of microseconds since 1970, so the
    -- distance between two plays is a subtraction.
    select
        user_id,
        played_at,
        epoch_us(played_at) as played_us,
        track_id,
        'api' as source,
        album_id,
        context_type,
        context_uri,
        fetched_at,
        cast(null as integer) as ms_played,
        cast(null as boolean) as skipped,
        source_file
    from api_plays

    union all

    select
        user_id,
        played_at,
        epoch_us(played_at) as played_us,
        track_id,
        'export' as source,
        cast(null as varchar) as album_id,
        cast(null as varchar) as context_type,
        cast(null as varchar) as context_uri,
        cast(null as timestamptz) as fetched_at,
        ms_played,
        skipped,
        source_file
    from export_plays

),

with_neighbours as (

    -- Each row looks along the plays of its own user and track, in order of time, for
    -- the nearest row of each source before it and after it.
    --
    -- A named window (`window ... as`) is a window written once and used by name.
    -- before_this is every earlier row of the same user and track, and after_this every
    -- later one. When a play and a record carry the very same instant, the record sorts
    -- first: 'export' comes after 'api' in the alphabet, and the order is descending.
    --
    -- last_value over before_this gives the nearest earlier row, and first_value over
    -- after_this the nearest later one. `ignore nulls` makes each skip the rows where
    -- its argument is null, and the case is null for every row of the other source. So
    -- export_before is the time of the nearest earlier record, however many API plays
    -- lie between.
    select
        user_id,
        played_at,
        played_us,
        track_id,
        source,
        album_id,
        context_type,
        context_uri,
        fetched_at,
        ms_played,
        skipped,
        source_file,
        last_value(case when source = 'export' then played_us end ignore nulls)
            over before_this as export_before,
        first_value(case when source = 'export' then played_us end ignore nulls)
            over after_this as export_after,
        last_value(case when source = 'api' then played_us end ignore nulls)
            over before_this as api_before,
        first_value(case when source = 'api' then played_us end ignore nulls)
            over after_this as api_after
    from both_sources
    window
        before_this as (
            partition by
                user_id,
                track_id
            order by
                played_us,
                source desc
            rows between unbounded preceding and 1 preceding
        ),
        after_this as (
            partition by
                user_id,
                track_id
            order by
                played_us,
                source desc
            rows between 1 following and unbounded following
        )

),

with_other_source as (

    -- What matters to a row is the other source: a play looks at records, and a record
    -- at plays. The distance to each neighbour is in microseconds, and null when there
    -- is no such neighbour.
    select
        user_id,
        played_at,
        played_us,
        track_id,
        source,
        album_id,
        context_type,
        context_uri,
        fetched_at,
        ms_played,
        skipped,
        source_file,
        played_us - case when source = 'api' then export_before else api_before end
            as distance_before,
        case when source = 'api' then export_after else api_after end - played_us
            as distance_after
    from with_neighbours

),

with_pick as (

    -- Each row picks one row of the other source: the nearer of its two neighbours, if
    -- that one is within a second. 1,000,000 microseconds is the tolerance (ADR 0032):
    -- exactly a second is inside it.
    --
    -- When the two neighbours are equally near, a play picks the record before it and a
    -- record picks the play after it. The API's played_at is the same moment as the
    -- export's `ts` with the milliseconds kept, so a play belongs with the record at or
    -- just before it. Both sides break the tie the same way round, so they agree.
    --
    -- coalesce(a, b) gives b when a is null: with no neighbour on one side, the other
    -- side is the nearer one.
    select
        user_id,
        played_at,
        played_us,
        track_id,
        source,
        album_id,
        context_type,
        context_uri,
        fetched_at,
        ms_played,
        skipped,
        source_file,
        case
            when distance_before is null and distance_after is null then null
            when distance_before < coalesce(distance_after, distance_before + 1)
                then 'before'
            when distance_after < coalesce(distance_before, distance_after + 1)
                then 'after'
            when source = 'api' then 'before'
            else 'after'
        end as nearer_side,
        distance_before,
        distance_after
    from with_other_source

),

with_picked_time as (

    -- The time of the row this row picked, or null when the nearer neighbour is more
    -- than a second away, or there is none.
    select
        user_id,
        played_at,
        played_us,
        track_id,
        source,
        album_id,
        context_type,
        context_uri,
        fetched_at,
        ms_played,
        skipped,
        source_file,
        nearer_side,
        case
            when nearer_side = 'before' and distance_before <= 1000000
                then played_us - distance_before
            when nearer_side = 'after' and distance_after <= 1000000
                then played_us + distance_after
        end as picked_us
    from with_pick

),

with_partner as (

    -- A match takes two: a play and a record are the same play only when each picked
    -- the other. So each row now reads what the row it picked says: which row that one
    -- picked, and, for a play, the fields a record will take from it.
    --
    -- The same two windows as above find that row again. This time the case hands back
    -- a struct, a few named values held as one: {'a': 1, 'b': 2}. A struct is not null
    -- even when every value in it is, so `ignore nulls` skips the rows of the wrong
    -- source and nothing else. A plain context_type would not do: a play with no
    -- context has a null there, and the window would skip that play and hand back an
    -- older one.
    select
        user_id,
        played_at,
        played_us,
        track_id,
        source,
        album_id,
        context_type,
        context_uri,
        fetched_at,
        ms_played,
        skipped,
        source_file,
        nearer_side,
        picked_us,
        last_value(
            case when source = 'export' then {'picked_us': picked_us} end ignore nulls
        ) over before_this as record_before,
        first_value(
            case when source = 'export' then {'picked_us': picked_us} end ignore nulls
        ) over after_this as record_after,
        last_value(
            case
                when source = 'api' then {
                    'picked_us': picked_us,
                    'album_id': album_id,
                    'context_type': context_type,
                    'context_uri': context_uri,
                    'fetched_at': fetched_at
                }
            end ignore nulls
        ) over before_this as play_before,
        first_value(
            case
                when source = 'api' then {
                    'picked_us': picked_us,
                    'album_id': album_id,
                    'context_type': context_type,
                    'context_uri': context_uri,
                    'fetched_at': fetched_at
                }
            end ignore nulls
        ) over after_this as play_after
    from with_picked_time
    window
        before_this as (
            partition by
                user_id,
                track_id
            order by
                played_us,
                source desc
            rows between unbounded preceding and 1 preceding
        ),
        after_this as (
            partition by
                user_id,
                track_id
            order by
                played_us,
                source desc
            rows between 1 following and unbounded following
        )

),

matched as (

    -- is_matched is true on both rows of a play the two sources share: this row picked
    -- a row, and that row picked this one back. A dot reads one value out of a struct.
    -- A row that picked nothing has a null picked_us, the comparison is then null, and
    -- coalesce makes it false.
    --
    -- Each row picks at most one row, so a record is never matched to two plays, nor a
    -- play to two records. A row whose pick went elsewhere is kept as a play of its own.
    select
        user_id,
        played_at,
        track_id,
        source,
        album_id,
        context_type,
        context_uri,
        fetched_at,
        ms_played,
        skipped,
        source_file,
        -- The play a record picked: null for a play's own row.
        case
            when source = 'export' and nearer_side = 'before' then play_before
            when source = 'export' and nearer_side = 'after' then play_after
        end as picked_play,
        picked_us is not null
        and coalesce(
            case
                when source = 'api' and nearer_side = 'before' then record_before.picked_us
                when source = 'api' and nearer_side = 'after' then record_after.picked_us
                when source = 'export' and nearer_side = 'before' then play_before.picked_us
                when source = 'export' and nearer_side = 'after' then play_after.picked_us
            end = played_us,
            false
        ) as is_matched
    from with_partner

),

plays as (

    -- One row per play. Of a matched pair the record's row is kept, and it takes the
    -- play's album, context and fetch time, which the export doesn't have. The play's
    -- own row is dropped. Every other row is a play only one source has, and is kept
    -- as it is.
    select
        user_id,
        played_at,
        track_id,
        source,
        case when is_matched then picked_play.album_id else album_id end as album_id,
        case when is_matched then picked_play.context_type else context_type end
            as context_type,
        case when is_matched then picked_play.context_uri else context_uri end
            as context_uri,
        case when is_matched then picked_play.fetched_at else fetched_at end as fetched_at,
        ms_played,
        skipped,
        source_file
    from matched
    where not (source = 'api' and is_matched)

)

select
    user_id,
    -- When the play ended: an instant. A play the export has carries the export's time,
    -- to the second. A play only the API has carries the API's, to the millisecond.
    -- There is no local-time column.
    played_at,
    -- The play's calendar day in New Zealand. `at time zone` names the zone, so the
    -- answer is the same wherever this runs. A plain cast(played_at as date) would use
    -- the session's time zone: right on a laptop in Auckland, a day out in CI (UTC) for
    -- any play in the New Zealand morning.
    cast(played_at at time zone 'Pacific/Auckland' as date) as date_nz,
    -- The play's hour of the day in New Zealand, from 0 to 23: the dashboard's listening
    -- clock counts plays by it. The zone is named here too, so the answer is the same
    -- wherever this runs. A plain extract(hour from played_at) would give the hour in the
    -- session's time zone. extract gives a bigint, so it is cast to an integer like
    -- user_id. When the clocks go back, the hour from 2 to 3 comes twice and both are
    -- hour 2. When they go forward, that day has no hour 2.
    cast(extract(hour from played_at at time zone 'Pacific/Auckland') as integer) as hour_nz,
    track_id,
    album_id,
    context_type,
    context_uri,
    -- A playlist's URI ends in its ID: spotify:playlist:<id>, or the older
    -- spotify:user:<name>:playlist:<id>. Part -1 is the last one. Null for any other
    -- context, and for none (ADR 0010).
    case
        when context_type = 'playlist' then nullif(split_part(context_uri, ':', -1), '')
    end as playlist_id,
    -- Which source the row's time and file are from: 'export' for every play the export
    -- has, 'api' for a play only the API has.
    source,
    -- How long the track played, in milliseconds, and whether it was skipped. Only the
    -- export says, so both are null for a play only the API has.
    ms_played,
    skipped,
    -- The 30-second flag: true when the track played for 30 seconds or more. Null when
    -- ms_played is.
    ms_played >= 30000 as is_stream,
    -- When the sync fetched the response the API's copy was kept from: the last
    -- response the play was in. Null for a play only the export has, which no sync
    -- fetched.
    fetched_at,
    -- The file the row's time came from: the export's file for a play the export has,
    -- the response for a play only the API has.
    source_file
from plays
