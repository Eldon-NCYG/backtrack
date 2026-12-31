# 0039: The period lives in the page's address

- **Status:** accepted
- **Date:** 2026-12-31
- **Changes:** [ADR 0038](0038-dark-only-with-a-few-components-of-our-own.md), which left every picker to Evidence. The period filter is our own. The Charts page's tabs and the detail pages' text boxes are still Evidence's.

## Context

The Overview, the Charts and the Habits pages each had a row of buttons for the period, a list of months, two boxes for a custom range and, on two of them, buttons for days, weeks or months. They were Evidence's own, and three things about them got in the way:

- Evidence keeps what is picked in the page. It was gone after a refresh, after the browser's Back, and on the next page.
- To see a month took two controls, and to see a whole year took typing its dates.
- A month that was not over was compared with the whole month before it, so it looked like a fall until its last day.

## Decision

**1. One filter of years and months, with the recent periods under it.** A click picks a year or a month, and a second month makes a range. `dashboard/components/period.js` holds the rules, in plain JavaScript that runs without a browser.

**2. The address holds the period,** as `?period=2025`, `2025-06`, `2025-01_2025-06`, `7d`, `30d`, `12m`, `all`, or `custom` with `from` and `to`. A click replaces the address of the page that is open, and adds no step to the browser's history. The header's links to the three pages carry the period, and the tab's session storage remembers it for the pages that have no filter.

**3. The address is checked twice.** The JavaScript hands on a text only when all of it has one of those forms. The page's `period` query checks the text again. Anything else, and any period with no day in the warehouse, is the month of the last day held.

**4. A period that is not over is compared like with like.** It is compared with the same number of days from the start of the month, the year or the run of months before it, and never past that one's end. With data to 8 November, November is compared with 1 to 8 October. The page names the days. A finished period is compared with the whole one before it. Nothing is compared when the warehouse does not hold every day of the earlier stretch.

**5. The page picks days or months for its charts:** days for 92 days or fewer, months for more. Weeks are gone.

**6. The figures change together.** `Settled.svelte` keeps the last period's figures until every query has answered for the new one.

## Why

- An address is the one place a refresh, a bookmark, Back and a link all read, and I can see it.
- The address is text anyone can write, and it ends up inside a query. A list of whole forms is short enough to test in full, and the second check means a mistake in the first shows the current month and nothing else.
- Days are still counted by the warehouse and compared in SQL, where the tests read them. The browser does no arithmetic on dates and never reads its own clock.

## Alternatives considered

- **Evidence's own buttons and lists.** Nothing of ours to look after, but they can't be set from an address, and a range of months would take two lists.
- **SvelteKit's `goto` for a click.** The usual way to change an address. Evidence takes the whole page away during a move, so each click blanked the page and lost the keyboard's place. `replaceState` changes the address and leaves the page up.
- **Session storage only.** It outlives a refresh, but a bookmark or a link would not hold the period, and two tabs could not be told apart by their addresses.
- **Comparing an unfinished month with the whole one before.** Simple, and wrong on every day but the last.
- **One shared file for the filter's queries.** Evidence allows it, but the tests read only the queries written on a page. The three pages hold copies, and a test keeps them equal.

## Consequences

- A period can be bookmarked and linked to. Which tab of the Charts page is open is not in the address, and is still lost on Back.
- The filter and the component that holds the figures lean on how SvelteKit and Evidence work inside: `replaceState` with its page state, and the text a query object carries. A new version of either could break them, so both stay pinned ([ADR 0030](0030-legacy-evidence-pinned.md)).
- The unfinished month's comparison changed. Every finished period has the figures it had before.
- A chart by weeks can't be asked for any more.
