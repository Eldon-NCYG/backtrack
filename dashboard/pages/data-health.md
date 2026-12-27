---
title: Data health
sidebar_position: 2
---

```sql freshness
select
    last_day,
    last_day_long
from backtrack.freshness
```

```sql checks
with edges as (
    select
        min(day) as first_day,
        max(day) as last_day
    from backtrack.days
),

page_plays as (
    select
        count(*) as plays,
        count(distinct plays.track_id) as songs
    from backtrack.plays as plays
    cross join edges
    where
        plays.is_counted
        and plays.date_nz between edges.first_day and edges.last_day
),

page_sessions as (
    select count(*) as sessions
    from backtrack.sessions as sessions
    cross join edges
    where
        sessions.tracks_played > 0
        and sessions.date_nz between edges.first_day and edges.last_day
),

figures as (
    select
        1 as position,
        'Plays' as figure,
        page_plays.plays as on_the_pages,
        recount.plays as in_the_marts
    from page_plays
    cross join backtrack.check_totals as recount
    union all
    select
        2 as position,
        'Different songs' as figure,
        page_plays.songs as on_the_pages,
        recount.songs as in_the_marts
    from page_plays
    cross join backtrack.check_totals as recount
    union all
    select
        3 as position,
        'Sessions' as figure,
        page_sessions.sessions as on_the_pages,
        recount.sessions as in_the_marts
    from page_sessions
    cross join backtrack.check_totals as recount
)

select
    figure,
    cast(on_the_pages as integer) as on_the_pages,
    cast(in_the_marts as integer) as in_the_marts,
    case
        when on_the_pages = in_the_marts then '✓ Same'
        else '✗ Different'
    end as result
from figures
order by position
```

Data as of <Value data={freshness} column=last_day_long />

Each figure below is counted twice, for all time: once in the browser, from the rows the site was built with, counted the way the pages count, and once by the warehouse, straight from the marts. A difference means the site's rows don't match the marts. It is not a check of each page's own queries.

<DataTable data={checks} rows=all downloadable=false sortable=false emptySet=pass emptyMessage="Nothing to check: the warehouse gave no figures.">
    <Column id=figure title="Figure" />
    <Column id=on_the_pages title="On the pages" />
    <Column id=in_the_marts title="Counted again from the marts" />
    <Column id=result title="Check" />
</DataTable>

Plays are counted plays: a skipped or a short play is not one. A session is counted when it has a counted play.
