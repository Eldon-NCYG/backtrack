{#
    Which copy of a thing is kept: the one fetched last.

    raw.plays_api holds a play once for every saved response it was in (ADR 0021), so a
    play, and the track, the album and the artists inside it, are all there many times.
    Each staging model keeps one copy of its own thing (ADR 0024). This macro is the rule
    for which one, written once, so every model picks the same way: a track and its
    artist credits always come from the same copy.

    A macro is a function written in Jinja, dbt's template language. A model calls it
    inside {{ }}, and dbt pastes what it returns into the model's SQL before DuckDB sees
    it. So this is not a SQL function: it writes the end of a select statement. The SQL a
    model becomes is in transform/target/compiled/ after a build.

    `per` is a list of the columns that say what one thing is, such as ['track_id'].
    `per | join(', ')` writes them out with commas between.

    row_number() numbers the copies of each thing, newest fetch first, and qualify keeps
    number 1. qualify is to a window function what having is to group by: a filter on its
    result, with no subquery.

    Two copies can share a fetched_at, so the file's name and then the place in the file
    break the tie. Without them the kept copy could change from run to run.

    The select it ends must read rows that still have fetched_at, source_file and
    position.

    Docs: https://docs.getdbt.com/docs/build/jinja-macros
#}
{% macro keep_newest_copy(per) -%}
    qualify row_number() over (
        partition by
            {{ per | join(',\n            ') }}
        order by
            fetched_at desc,
            source_file desc,
            position desc
    ) = 1
{%- endmacro %}
