# 0038: The dashboard is dark only, with a few components of our own

- **Status:** accepted
- **Date:** 2026-12-30
- **Changed by:** [ADR 0039](0039-the-period-lives-in-the-address.md). The period filter is a component of our own, and so is the one that keeps a page's figures on one period.

## Context

Every page of phase 4's step 1 was built from Evidence's stock components, in Evidence's own look. Once I had used it on my own data, three things were wrong with it:

- It looked plain and squeezed. The page was a narrow column between a sidebar and a table of contents.
- The names of songs and artists were links in a blue that was hard to read.
- The Overview had no song art.

The mockup the pages were planned on ([dashboard plan](../../dashboard/README.md)) has none of these faults. Evidence's settings reach only part of the way to it: they change colours and fonts. They can't change the frame round a page, put a figure in a card, or draw a cover.

Until now a page could use nothing but stock components, with two exceptions: the new favourites' cards and the covers.

## Decision

**1. Dark only.** The site has one set of colours, the mockup's. Evidence keeps a light and a dark set, so each colour is given one value for both, and the switch between them is off.

**2. A few components of our own, for three things.** They are in `dashboard/components/`:

- **The frame:** a header in place of Evidence's header and sidebar. `dashboard/pages/+layout.svelte` replaces the layout in Evidence's template to draw it.
- **The cards:** a box with a title, and a top list in such a box.
- **The covers:** a square with the image over the item's initials.

**3. Everything else stays stock.** Every chart, table and picker is Evidence's, with new colours. We write no chart of our own.

**4. A cover is picked in one source query,** `dashboard/sources/backtrack/covers.sql`, for every song, artist, album and playlist. A page joins it to rows it has already counted and ranked.

## Why

- I asked for the mockup's look, in dark only, with covers on the Overview, and agreed to our own code for the frame and the cards to get it.
- One set of colours is half the work to choose and to check, and it can't be wrong in the appearance I never use.
- Each component is small and draws what it is handed. What a page counts stays in its SQL, where the tests read it.
- The layout is Evidence's own component with its parts switched off, not a copy of it. So what else it does, such as the moment between two pages and the screen for an error, is still Evidence's.

## Alternatives considered

- **Evidence's look with new colours only.** No code of our own, and nothing that depends on how Evidence is built inside. But the sidebar, the narrow column and the plain lists would stay, and the Overview's covers would need markup written into its queries, as on the Charts page.
- **Light and dark.** Two sets of colours to choose, and every page to check twice, for a look I don't use.
- **A cover as an image element,** with a script that hides it when it fails to load. The browser shows its broken-image mark until the script runs. With the initials behind a background there is nothing to hide.

## Consequences

- The dashboard plan's rule on stock components is narrower: our own components are for the frame, the cards and the covers.
- The layout and the styles lean on names inside Evidence that it does not promise to keep. The versions are pinned ([ADR 0030](0030-legacy-evidence-pinned.md)), so they move only in a change of their own, and that change has to look at every page again.
- If the layout did not reach a build, Evidence would use its own and the build would pass. So the tests that build the site look for our header on every page.
- A query that fails in the layout stops the build, as one behind a `<Value>` does. What the build prints then is "Internal Error", with no word of which query.
- The frame, the width and the colours are on every page. Only the Overview is laid out in cards so far, and only it takes its covers from the new query. The Charts page and the detail pages still write theirs in their own queries, and a test holds the Charts page's picks and the new query's equal.
- One thing differs for now. An item whose album or playlist has no image keeps its link on the Overview, where the cover shows its initials. The Charts page draws a plain square with no link.
- Since 31 December 2026 the Charts and the Habits pages are laid out in cards too, and the Charts page takes its covers from the new query. So the two lines above are now about the detail pages alone. Where plays start on the Habits page is rows of our own, `BarList`, with a thin bar under each group's plays and share. The bar shows the share again and has no axis, so it is part of a list and not a chart of our own.
- The three detail pages followed the same day. They are laid out in cards and take their covers from the new query, so no page writes a cover in its own queries, and an item whose album or playlist has no image keeps its link everywhere. Only Data health still has the frame and the colours alone.
- Data health came last, also on 31 December 2026, so every page is laid out in cards. It has three more components: `Status`, a status in words behind an icon drawn in the component, `StatusTile`, a status figure in a card, and `StatusList`, a list in a card whose rows have a status. Its five stock tables became such lists: with their own lines, widths and scroll box they were the last part of the site that looked different, and on a phone their last column was out of sight. So the third point of the decision is now about charts, tabs and text boxes: no page has a stock table.
- The site still asks no other server for a font, a script or a style. A cover's image and DuckDB's Parquet reader are the only requests that leave it, as before.
