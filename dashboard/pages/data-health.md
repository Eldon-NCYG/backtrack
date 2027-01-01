---
title: Data health
---

```sql build_warning
with counted as (
    select
        count(*) as results,
        count(*) filter (where outcome = 'failed') as failed
    from backtrack.build_results
)

select
    failed,
    printf('%,d', cast(failed as integer)) || ' of its '
        || printf('%,d', cast(results as integer)) || ' models and tests failed.'
        as what_failed
from counted
```

```sql sync
with judged as (
    select
        count(*) as days,
        coalesce(sum(least(runs, expected_runs)), 0) as runs_there,
        coalesce(sum(expected_runs), 0) as runs_expected,
        count(*) filter (where is_short) as short_days
    from backtrack.sync_days
    where
        day is not null
        and is_short is not null
),

status as (
    select
        runs,
        is_late,
        last_run_nz,
        last_load_nz,
        printf('%,d', cast(hours_before_load as integer)) as hours
    from backtrack.sync_status
)

select
    case
        when status.runs = 0 then '✗ No run'
        when status.is_late then '✗ Late'
        else '✓ On schedule'
    end as word,
    case
        when status.runs = 0 then 'no run is saved'
        else 'last run ' || status.last_run_nz
    end as last_run,
    case
        when status.runs = 0
            then 'The sync has saved no run, so there is nothing to judge.'
        when status.is_late
            then '✗ As of the last load, on ' || status.last_load_nz
                || ', the sync was late. Its last run, on ' || status.last_run_nz
                || ', was more than 8 hours before that load (' || status.hours
                || ' whole hours). The longest pause the schedule leaves is 7 hours 30 minutes.'
        else '✓ As of the last load, on ' || status.last_load_nz
            || ', the sync was on schedule. Its last run, on ' || status.last_run_nz
            || ', was no more than 8 hours before that load.'
            || ' The longest pause the schedule leaves is 7 hours 30 minutes.'
    end as sentence,
    case
        when judged.days = 0 then 'No day to judge'
        else printf('%,d', cast(judged.runs_there as integer))
            || ' of ' || printf('%,d', cast(judged.runs_expected as integer))
    end as expected_runs,
    -- The same verdict as the short days' own sentence.
    case
        when judged.days = 0 then '– No verdict'
        when judged.short_days = 0 then '✓ No short day'
        when judged.short_days = 1 then '▲ Short day'
        else '▲ Short days'
    end as runs_state,
    case
        when judged.days = 0 then 'no day in the last 30 has a verdict'
        when judged.days = 1 then 'expected runs, over 1 day with a verdict'
        else 'expected runs, over ' || printf('%,d', cast(judged.days as integer))
            || ' days with a verdict'
    end as expected_note
from status
cross join judged
```

```sql run_days
select
    day,
    -- A bar of no length has no number, so a day with no run says 0 beside its name.
    case
        when is_short then '▲ '
        else ''
    end || day_label || case
        when runs = 0 then ': 0'
        else ''
    end as day_label,
    cast(runs as integer) as runs,
    case
        when is_short then '▲ Short day'
        when is_short is null then 'No verdict'
        else 'Full day'
    end as verdict
from backtrack.sync_days
where day is not null
order by day
```

```sql expected_line
select
    cast(max(expected_runs) as integer) as runs,
    'Dashed line: the ' || printf('%,d', cast(max(expected_runs) as integer))
        || ' runs a whole day has' as label,
    -- Where the axis ends: the next ten above every bar and the line. Left alone it ends
    -- at the longest bar, so after a month with no run the line would be off the chart.
    -- It is a setting of the chart and not a count to show, so it is text. From 1,000 the
    -- text is no number to the chart, whose own end is then well past the line.
    printf('%,d', cast(ceil((greatest(max(runs), max(expected_runs)) + 1) / 10) * 10 as integer)) as axis_end
from backtrack.sync_days
where day is not null
```

```sql runs_note
with counted as (
    select
        count(*) filter (where day is not null) as days,
        count(*) filter (where is_short is not null) as judged,
        count(*) filter (where is_short) as short_days,
        max(expected_runs) as expected
    from backtrack.sync_days
)

select
    case
        when days = 0 then 'No run is saved, so there is no day to draw.'
        else 'Each bar is one New Zealand day, up to the day of the last load: the runs the'
            || ' sync saved that day, a run that brought back no plays included. A run that failed saved nothing, so it is'
            || ' not counted here: a day comes up short whether a run failed or never started.'
            || ' A day can also be short because the load read an old local copy: make load OFFLINE=1'
            || ' asks the bucket for no newer runs, so the days since that copy was last topped up'
            || ' show too few runs or none. A make load with the top-up puts them right.'
    end as bars,
    case
        when expected is null
            then 'None of these days is under the schedule the sync runs on now, so none'
                || ' has a verdict: each shows its count and no more.'
        else 'A whole day has ' || printf('%,d', cast(expected as integer))
            || ' runs, on the two days the clocks change too. A day with fewer is short:'
            || ' it is marked ▲ and listed under Short days with its number. More is no fault. A day'
            || ' before the schedule began has no verdict, and neither has the day of the'
            || ' last load, which was not over.'
    end as verdicts,
    case
        when judged = 0 then 'No day has a verdict, so there is none to call short.'
        when short_days = 0 then '✓ No short day in the days with a verdict.'
        when short_days = 1 then '▲ 1 short day in the days with a verdict.'
        else '▲ ' || printf('%,d', cast(short_days as integer))
            || ' short days in the days with a verdict.'
    end as short
from counted
```

```sql short_days
select
    '▲ ' || day_long as day,
    cast(runs as integer) as runs,
    cast(expected_runs as integer) as expected,
    cast(expected_runs - runs as integer) as missing
from backtrack.sync_days as days
where
    days.day is not null
    and is_short
-- Newest first, by the day itself: a bare `day` here would be the text above, and
-- '9 January' sorts after '31 December'.
order by days.day desc
```

```sql gap_totals
with counted as (
    select
        count(*) filter (where newest_first is not null) as gaps,
        count(*) filter (where newest_first is not null and not is_filled_by_export)
            as open_gaps,
        count(*) filter (where newest_first is not null and is_filled_by_export) as filled
    from backtrack.gaps
)

select
    cast(open_gaps as integer) as open_gaps,
    case
        when open_gaps = 0 then '✓ None open'
        else '⚠ Open'
    end as state,
    case
        when gaps = 0 then 'none found'
        when open_gaps = 0 then 'all ' || printf('%,d', cast(gaps as integer))
            || ' filled by the export'
        else 'of ' || printf('%,d', cast(gaps as integer)) || ' found, '
            || printf('%,d', cast(filled as integer)) || ' filled by the export'
    end as note
from counted
```

```sql gap_rows
select
    run_before_nz as run_before,
    found_at_nz as found_at,
    'This run brought back ' || printf('%,d', cast(plays as integer))
        || ' plays and none had been seen before, so plays between the two runs may be missing.'
        as what,
    case
        when is_filled_by_export then '✓ Filled by the export'
        else '⚠ Open'
    end as status
from backtrack.gaps
where newest_first is not null
order by newest_first
```

```sql nameless
with counted as (
    select
        count(*) filter (where playlist_id is not null) as played_from,
        count(*) filter (where playlist_id is not null and not has_name) as no_name
    from backtrack.playlists
)

select
    cast(no_name as integer) as no_name,
    case
        when played_from = 0 then '– Nothing to judge'
        when no_name = 0 then '✓ All named'
        else 'ℹ Information'
    end as state,
    case
        when played_from = 0 then 'no playlist played from yet'
        else 'of ' || printf('%,d', cast(played_from as integer)) || ' played from'
    end as note,
    case
        when played_from = 0 then 'No play has been started from a playlist yet.'
        when no_name = 0
            then 'Every playlist played from has a name: '
                || printf('%,d', cast(played_from as integer)) || ' in all.'
        else printf('%,d', cast(no_name as integer)) || ' of the '
            || printf('%,d', cast(played_from as integer))
            || ' playlists played from '
            || case
                when no_name = 1 then 'has'
                else 'have'
            end
            || ' no name. This is information, not a fault:'
            || ' the sync can''t read a playlist Spotify made, so it never gets a name.'
            || ' A playlist whose lookup failed shows here too.'
            || ' The other pages call each one "Spotify-made playlist".'
    end as sentence
from counted
```

```sql answers
select
    case
        when answered = 0 then 'Nothing to judge'
        when behind = 0 then '✓ Kept up'
        else '✗ Behind'
    end as word,
    case
        when answered = 0 then 'no playlist has an answer'
        else 'last saved ' || last_answer_nz
    end as last_saved,
    case
        when answered = 0
            then 'No play has come from a playlist that has an answer, so there is'
                || ' nothing to judge.'
        when behind = 0
            then '✓ The last playlist answer was saved on ' || last_answer_nz
                || '. The last play from a playlist that has an answer was on '
                || last_play_nz || '. Each of those playlists has an answer at least as'
                || ' new as its own last play, so answers have kept up.'
        else '✗ The last playlist answer was saved on ' || last_answer_nz
            || '. The last play from a playlist that has an answer was on '
            || last_play_nz || '. ' || printf('%,d', cast(behind as integer))
            || ' of the ' || printf('%,d', cast(answered as integer))
            || ' playlists with an answer have one older than their own last play, so'
            || ' answers have not kept up.'
    end as sentence
from backtrack.playlist_answers
```

```sql build
with counted as (
    select
        count(*) as results,
        count(*) filter (where outcome = 'failed') as failed,
        count(*) filter (where outcome = 'warned') as warned,
        count(*) filter (where outcome = 'skipped') as skipped,
        max(finished_at_nz) as finished_at_nz
    from backtrack.build_results
),

worded as (
    select
        results,
        failed,
        warned,
        skipped,
        finished_at_nz,
        printf('%,d', cast(warned as integer)) || ' warned' as warned_words,
        case
            when skipped = 1 then '1 was skipped'
            else printf('%,d', cast(skipped as integer)) || ' were skipped'
        end as skipped_words
    from counted
)

select
    case
        when failed > 0 then '✗ Failed'
        else '✓ Passed'
    end as word,
    'finished ' || finished_at_nz as finished,
    case
        when failed > 0
            then '✗ The last dbt build, finished on ' || finished_at_nz || ', failed: '
                || printf('%,d', cast(failed as integer)) || ' of its '
                || printf('%,d', cast(results as integer))
                || ' models and tests failed.'
        when warned > 0 and skipped > 0
            then '✓ The last dbt build, finished on ' || finished_at_nz
                || ', passed: no model or test failed, ' || warned_words || ' and '
                || skipped_words || '.'
        when warned > 0
            then '✓ The last dbt build, finished on ' || finished_at_nz
                || ', passed: no model or test failed, and ' || warned_words || '.'
        when skipped > 0
            then '✓ The last dbt build, finished on ' || finished_at_nz
                || ', passed: no model or test failed, and ' || skipped_words || '.'
        else '✓ The last dbt build, finished on ' || finished_at_nz
            || ', passed: no model or test failed.'
    end as sentence
from worded
```

```sql result_counts
with outcomes as (
    select
        1 as position,
        'passed' as outcome,
        '✓ Passed' as result
    union all
    select
        2 as position,
        'failed' as outcome,
        '✗ Failed' as result
    union all
    select
        3 as position,
        'warned' as outcome,
        '⚠ Warned' as result
    union all
    select
        4 as position,
        'skipped' as outcome,
        '– Skipped' as result
)

select
    outcomes.result,
    cast(count(results.outcome) as integer) as models_and_tests
from outcomes
left join backtrack.build_results as results
    on outcomes.outcome = results.outcome
group by
    outcomes.position,
    outcomes.result
order by outcomes.position
```

```sql not_passed
select
    name,
    case
        when kind = 'model' then 'Model'
        when kind = 'test' then 'Test'
        else kind
    end as kind,
    case
        when outcome = 'failed' then '✗ Failed'
        when outcome = 'warned' then '⚠ Warned'
        else '– Skipped'
    end as result
from backtrack.build_results
where outcome != 'passed'
order by
    case
        when outcome = 'failed' then 1
        when outcome = 'warned' then 2
        else 3
    end,
    kind,
    name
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
        page_plays.plays as from_the_sites_rows,
        recount.plays as in_the_marts
    from page_plays
    cross join backtrack.check_totals as recount
    union all
    select
        2 as position,
        'Different songs' as figure,
        page_plays.songs as from_the_sites_rows,
        recount.songs as in_the_marts
    from page_plays
    cross join backtrack.check_totals as recount
    union all
    select
        3 as position,
        'Sessions' as figure,
        page_sessions.sessions as from_the_sites_rows,
        recount.sessions as in_the_marts
    from page_sessions
    cross join backtrack.check_totals as recount
)

select
    figure,
    cast(from_the_sites_rows as integer) as from_the_sites_rows,
    cast(in_the_marts as integer) as in_the_marts,
    case
        when from_the_sites_rows = in_the_marts then '✓ Same'
        else '✗ Different'
    end as result
from figures
order by position
```

{#if build_warning[0]?.failed > 0}

<Alert status=warning>

⚠ The last dbt build failed: <Value data={build_warning} column=what_failed /> What this page shows may be wrong or out of date. [Data health](/data-health/) names what failed.

</Alert>

{/if}

This page is about the pipeline and not about a period, so it has no period filter. Every time on it is New Zealand time.

<div class="flex flex-col gap-6">

<div class="stat-cards six">
<StatusTile data={sync} title="Sync, as of the last load" value=word note=last_run />
<StatusTile data={sync} title="Runs in the last 30 days" value=expected_runs state=runs_state note=expected_note />
<StatusTile data={build} title="Last build" value=word note=finished />
<StatusTile data={gap_totals} title="Possible gaps still open" value=open_gaps state=state note=note />
<StatusTile data={nameless} title="Playlists with no name" value=no_name state=state note=note />
<StatusTile data={answers} title="Playlist answers" value=word note=last_saved />
</div>

<div class="grid grid-cols-1 gap-6 lg:grid-cols-3">
<div class="grid min-w-0 grid-rows-[auto_1fr] gap-6">
<Card title="The sync">
<h3 class="sentence-title">Sync status</h3>
<Status data={sync} column=sentence />
</Card>
<Card title="Playlists">
<h3 class="sentence-title">Playlists with no name</h3>
<Status data={nameless} column=sentence />
<h3 class="sentence-title">Playlist answers</h3>
<Status data={answers} column=sentence />
</Card>
</div>
<div class="grid min-w-0 lg:col-span-2">
<Card title="Runs per day" note="Runs saved on each of the last 30 days">

<BarChart data={run_days} x=day_label y=runs yFmt=num0 series=verdict sort=false swapXY=true labels=true seriesLabels=false labelFmt=num0 chartAreaHeight=130 seriesColors={{'Full day': 'primary', '▲ Short day': 'accent', 'No verdict': 'base-content-muted'}} subtitle={expected_line[0]?.label} yMax={Number(expected_line[0]?.axis_end) || undefined} yAxisTitle="Runs" echartsOptions={{backgroundColor: 'transparent', xAxis: {minInterval: 1}}} emptySet=pass emptyMessage="No run is saved yet.">
{#if expected_line[0]?.runs > 0}
    <ReferenceLine data={expected_line} y=runs hideValue=true />
{/if}
</BarChart>

</Card>
</div>
</div>

<div class="grid grid-cols-1 gap-6 lg:grid-cols-2">
<StatusList data={short_days} title="Short days" empty="No short day to list." name=day facts={{runs: 'Runs saved', expected: 'Expected', missing: 'Missing'}} rows={8}>
<Status data={runs_note} column=short />
</StatusList>
<StatusList data={gap_rows} title="Possible gaps" empty="No possible gap: no run brought back 50 plays it had not seen before." name=status facts={{run_before: 'Run before', found_at: 'Run that found it'}} detail=what rows={8} />
</div>

<div class="grid grid-cols-1 gap-6 lg:grid-cols-3">
<StatusList data={result_counts} title="The last dbt build" empty="The build gave no results." name=result count=models_and_tests countTitle="Models and tests" countOne="model or test">
<h3 class="sentence-title">Last build</h3>
<Status data={build} column=sentence />
</StatusList>
<StatusList data={not_passed} title="What did not pass" empty="Every model and test passed." name=name detail=kind status=result rows={10} />
<StatusList data={checks} title="The site's rows against the marts" empty="Nothing to check: the warehouse gave no figures." name=figure facts={{from_the_sites_rows: "From the site's rows", in_the_marts: 'Counted again from the marts'}} status=result />
</div>

<Details title="How this is counted">

Nothing here knows the time now. The sync is judged as of the last load: the last time `make load` filled the warehouse.

What the bars are: <Value data={runs_note} column=bars />

What a verdict is: <Value data={runs_note} column=verdicts />

Spotify hands the sync the last 50 plays and no more. When a run brings back 50 plays and has seen none of them before, plays older than those 50 may have been missed. Each such run is listed under Possible gaps, newest first, with the run before it. Nothing says a play was lost, only that one could have been. A gap is filled by the export when the export's last play is at or after the run that found it: the export then holds every play of that time.

Each run of the sync asks Spotify for the details of every playlist its plays were started from. Only playlists that have had an answer are judged: a playlist Spotify made never gets one. A playlist that was deleted or made private after its last play can't be answered again, so it can stay behind for good, though every other answer keeps up.

The last dbt build finished after the warehouse was last loaded: `make dashboard-build` makes sure of that before it builds, and writes no site when a load came later.

A build failed when a model or a test failed. A warning alone is not a failure. A model or a test is skipped when something it reads failed first. Each one that did not pass is named under What did not pass.

Each figure under The site's rows against the marts is counted twice, for all time: once in the browser, from the rows the site was built with, counted the way the pages count, and once by the warehouse, straight from the marts. A difference means the site's rows don't match the marts. It is not a check of each page's own queries.

Plays are counted plays: a skipped or a short play is not one. A session is counted when it has a counted play.

</Details>

</div>
