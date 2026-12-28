{#
    An instant written out as New Zealand time, in text: `5 December 2026, 08:17`.

    The dashboard's Data health page shows when the sync last ran, when the warehouse was
    last loaded and when a playlist answer was last saved. A page never works out a day or
    an hour itself: the browser would use its own time zone. So the text is made here, in
    staging, with the zone named, and a page only shows it (ADR 0037).

    `at time zone 'Pacific/Auckland'` turns the instant into the date and time a New
    Zealand clock showed, daylight saving included. strftime then writes it out: the day
    with no leading zero, the month's name, the year, and the time on a 24-hour clock. In
    the hour that happens twice when the clocks go back, two instants an hour apart give
    the same text.

    The format is written once, here, so every such text on the page reads the same way.
    The text is for showing only: it does not sort in time order, so a model that needs
    the order keeps the instant beside it.

    `column` is the name of a timestamptz column, such as fetched_at.
#}
{% macro nz_text(column) -%}
    strftime({{ column }} at time zone 'Pacific/Auckland', '%-d %B %Y, %H:%M')
{%- endmacro %}
