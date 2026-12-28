# Dashboard

Evidence site, set up in phase 4, step 1, after phases 2 and 3 build the marts on the whole history. It will read only from the `marts` schema. It is built on legacy Evidence, pinned at exact versions ([ADR 0030](../docs/adr/0030-legacy-evidence-pinned.md)).

The look was agreed on a clickable mockup with made-up data, kept in my private notes. This page is the plan the site is built against.

## Built so far

Three pages, and the two pickers.

| Page | File | What is built |
|---|---|---|
| Overview | `pages/index.md` | The period picker and the grain picker, the five totals, new favourites, top songs, artists and playlists, plays over time, and the listening clock. Covers, rank movement and the genre mix are not built. |
| Charts | `pages/charts.md` | Its own copy of the two pickers, and four tabs: songs, artists, albums and playlists. Each tab has a top 15 with rank movement, cover, plays, share and a small trend line; the top 4 over time; and the number one of every month. The Spotify logo beside the covers is not built. |
| Data health | `pages/data-health.md` | One check, that the rows the site was built with match the marts: three all-time figures counted in the browser from those rows, the way the pages count, beside the same figures counted by the warehouse from the marts. It does not check each page's own queries. It has no picker. The rest of the page is not built. |

Habits and the detail pages are not built yet. The nav lists the three in this order: the Overview, which Evidence's nav calls Home, then Charts, then Data health. The order is each page's own `sidebar_position`.

Every page starts with the freshness line: "Data as of" the last day of `dim_date`, which is the New Zealand day of the last sync that was loaded.

How the pages count:

- **One query at the grain of a play.** `sources/backtrack/plays.sql` hands the pages one row per play: exactly the rows of `fct_plays`, each with its song, its song's album and its primary artist. A page picks the period's rows and counts them in the browser, so the same rows serve every period. A play is counted when `is_counted` is true.
- **The pickers are on the Overview page**, above the totals. The period is a row of buttons, and starts on the last 30 days. A calendar month is picked from a list of the months the warehouse holds. A custom range is two typed days, such as `2026-12-25`: a month or a year in place of a day stands for all of it, an empty box is the first or the last day, and ends the wrong way round pick no days. Each box takes a whole day, month or year and nothing else: a day half typed, such as `2026-12-5`, picks no days too. So does a month or a day no calendar has, such as `2026-13` or `2026-12-32`. A day that is well formed but that its month does not have, such as `2026-02-31`, is not refused: it is compared as text like any day, so a range from it starts on 1 March and a range to it ends on 28 February. The grain is a second row of buttons: days, weeks or months. The Charts page carries its own copy of them, word for word, and a test fails when the two copies differ. Evidence can share a query between pages, so the copy is a choice: the rule tests and the test harness read only the query blocks written on a page itself, and sharing the pickers' queries would mean teaching both to follow shared files first.
- **"Last" counts back from the last day of `dim_date`**, the day in the freshness line, and not from today. The last 7 days are that day and the six before it. The last 12 months start the day after the same date a year earlier.
- **No day is worked out in the browser.** The warehouse hands each day over as text and as a count of days, and a page only compares those. A page never reads a play's instant or today's date, and uses neither of Evidence's own date pickers: the range they give ends a day early in New Zealand.
- **A session belongs to the day it started** (`fct_sessions.date_nz`) and counts when it has a counted play (`tracks_played` above 0). A session that runs past midnight at the edge of a period counts once, in the period it started in.
- **An artist's plays are the plays of the songs they are the primary artist of**, in the "different artists" total and in the top artists. A featured artist gets no play for the feature. A song with no artist yet is left out of the top artists.
- **The first sync is the first play that says where it was started from.** The top playlists show a note in place of the list when the period ends before that day, and say since when they count when the period starts before it.
- **A total's comparison is a line of words**: up or down by a percentage, "Same as", "About the same as" when the two differ by less than half a percent, "Up from none in" when the period before had none, or "No whole period before this one" when the warehouse does not hold every day of the period before. A part of a period is never compared with: the 7 days before must all be there, and a month is compared only with the whole calendar month before it.
- **The top lists hold ten rows.** A tie goes to the name that sorts first. These are the Overview's lists: the Charts page's table holds 15.
- **Numbers reach the browser as decimals.** Evidence saves every number that way, so a page makes a count a whole number again before it shows it.

How the Charts page counts, on top of that:

- **Four tabs, one set of cards.** The tabs are a row of buttons: Songs, which the page opens on, then Artists, Albums and Playlists. The page has one table, one chart and one list of number ones, and each of their queries reads which tab is picked. Every query names all four kinds whichever tab is picked, so a column that is not there fails the build behind every tab. Evidence's own tabs draw a tab's contents only once it is opened, so the build would check the first tab alone.
- **A top 15.** Each tab ranks its kind by counted plays in the period, most played first, and shows the first 15, or all of them when there are fewer. A tie goes to the name that sorts first. An artist's plays are counted as on the Overview. An album's plays are the plays of its songs. A play's album is its track's album (`dim_track.album_id`), and a song with no album yet is in the Songs tab with no cover and in no row of the Albums tab. A song with no artist yet is in no row of the Artists tab. A playlist's plays are the plays started from it, and a playlist Spotify made shows as "Spotify-made playlist". The plays are counted from the play rows before any name is joined, so no join can drop or repeat one.
- **Moved is the rank against the period before.** Each row's rank is set beside its rank in the same tab's ranking of the period before: "▲ 3" is up three places, "▼ 2" is down two, and "Same" is no change. "NEW" means the item had no counted play in the period before. Every item is ranked in the period before, not only its top 15, so an item that was 30th then still shows how far it moved. The marker is an arrow or a word with its number, never a colour alone. When the warehouse does not hold every day of the period before, no row has a marker and the page says there is no whole period before. All time has no markers, and the page says nothing is compared. On the Playlists tab a row is compared only when the period before has no day before the first sync.
- **Share has two denominators.** A row's share is its plays out of all the period's counted plays, as a percentage to one decimal: every counted play, whether or not it has an item of the tab's kind. So the songs' shares add up to 100% over every song, shown or not, and the artists' fall short by the plays of songs with no artist yet. On the Playlists tab it is out of the period's counted plays since the first sync day, from a playlist or not, counted from the play rows and never through `dim_playlist`.
- **The trend is the period in 12 parts.** Each row has a small line of its counted plays across the period cut into 12 parts, as equal as whole days allow, or one part per day when the period is shorter than 12 days, with 0 where it had none. On the Playlists tab the trend covers the period from the first sync day on: when the period starts before that day, the parts are cut by the same rule from the days since it, so no part lies before the first sync and each has a figure. A period of one day leaves the Trend cell blank, and so does a Playlists period with one day since the first sync: the trend is then one point, and Evidence's small line draws a line between points and no point. It is Evidence's own small line in a table, which draws along dates only, so each part is handed a made-up date, 1 to 12 January 2000, that puts the parts in order and is never shown or read. That line needs a column that holds a list, and Evidence warns at each build that it does not support one ("Evidence does not support DuckDB Struct or Array"): the table draws it all the same, and the build passes. The mockup's 12 bars are not built.
- **The top 4 over time.** A line chart of the table's first four rows across the period, one line each, by the grain picked. Every bucket of the period is on the axis, a bucket where an item had no play is 0, and fewer than four of a kind draws as many lines as there are. On the Playlists tab a bucket that ends before the first sync day has no point. The chart has a legend and a tooltip.
- **A colour belongs to a rank, not to an item.** Evidence's stock chart colours its lines in the order they are drawn, so the first colour is always the line of whatever is ranked first. When the period or the tab changes and another item takes first place, that item takes the first colour, and the item that held it changes colour. Each line's name starts with its rank, such as "#1", to say so. The chart keeps a colour with a name only when the page hands it a colour for each name (`seriesColors`), which this page does not do.
- **The number one of every month.** For each calendar month from the warehouse's first play to its last, newest first: the kind's most played item of that New Zealand month, with its plays and its cover. It does not follow the period picker. The songs' number ones are the rows `mart_monthly_top` ranks first, through `sources/backtrack/monthly_top.sql`. The mart gives songs that tie the same rank, so the page gives the tie to the name that sorts first. Artists, albums and playlists are counted by the page from the play rows, by `dim_date`'s months. A month with no counted play has a row that says so. On the Playlists tab the months start at the month of the first sync, and the page says since when.
- **Playlists only since the first sync, here too.** On the Playlists tab a period that ends before the first sync day shows one sentence in place of the top 15 and of the top 4 over time, and never a zero. The number one of every month stays on the page then, since it does not follow the period. A period that starts before it says since when it counts. On a warehouse the sync has not reached, the tab shows such a sentence for every period, and the number ones say that no month has one yet.
- **Covers.** A cover is the image at the URL the warehouse holds, drawn whole in a small square and never cropped, with nothing over it, and it opens its album or playlist on Spotify. A song's cover is its album's. The warehouse holds no artist photo, so an artist's row shows an album's cover and opens that album: of the albums that have an image and that the artist is the primary artist of, the one with the most counted plays of the artist's songs, in the whole warehouse and whatever period is picked. An artist with no such album, whose songs are only on other artists' albums such as a compilation, gets the most played of those. A tie goes to the album name that sorts first. A row with no cover shows a plain grey square, not a broken image. A cover is drawn as the background of that same square and not as an image element, so a cover whose address does not load leaves the plain square, in any browser: nothing is there for a browser to mark as a broken image. The link holds no text, so it carries words for what it is. The cover is the one piece of markup the page writes by hand, with the one tag that keeps the site's address out of a cover's request. Only the image's URL and the ID in the link go into it. The ID has the characters that mean something in markup written out first. The URL sits in a style, so the characters that could end it there, or that a style reads as something else, are written as percent codes, and a name is never put in markup. The Spotify logo beside the covers is not built: it comes with the styling pass.

Known limits:

- **A playlist's cover shows only while the address the last sync saved still works.** Spotify's API reference says the address of a playlist's image is temporary and expires in less than a day, and the warehouse holds the one the last sync saved for the playlist ([data-sources.md](../docs/data-sources.md)). A page opened later than that shows the grey square for the playlist. An album's cover has no such note in the reference.
- **A chart's axis shows every label after the appearance is switched.** When the site goes from light to dark or back while a page is open, the date labels are all drawn, each cut down to a character or two, such as "1…", until a picker is next changed. The Charts page's line chart and the Overview's bar chart both do it. Evidence's chart reads `showAllXAxisLabels=false` as not set when it draws again for the new appearance, and a change of picker hands it the setting afresh.

## How it is built and opened

Evidence turns SQL and Markdown into a **static site**: plain files a web server hands out, with no database behind them. It needs Node 24 and npm.

```bash
make dashboard-build            # build the site into dashboard/build
make dashboard                  # build it, then serve it at http://127.0.0.1:8000 until Ctrl-C
make dashboard REFRESH=1        # run `make all` first, and stop if it fails
make dashboard PHONE=1          # serve it to the home network, and print the address for the phone
```

A build has two steps:

1. **The source step** (`evidence sources --strict`) runs each query in `sources/backtrack/` on the warehouse and saves its rows as Parquet files under `.evidence/`. `--strict` makes a failed query stop the build.
2. **The build step** (`evidence build:strict`) writes the pages into `build/` and copies those Parquet files in. The browser then runs each page's own SQL on them. Strict makes the build stop when a component on a page shows an error: one handed no rows that has no empty state, or a `<Value>` whose query failed. A query that fails behind a table or a chart only draws an error box there, and Evidence still exits 0 and writes the site. So the Makefile reads the build's output, and when it names a failed query it removes the site and stops. The plain `evidence build` would write the site with the error on the page.

So the site shows the warehouse as it was when the site was built. `make dashboard` builds from what is already loaded, and `REFRESH=1` loads and builds the models first.

What is in this folder:

| File | What it is |
|---|---|
| `package.json`, `package-lock.json` | The three Evidence packages at exact versions, the two pins, and every package they bring, with its hash ([ADR 0030](../docs/adr/0030-legacy-evidence-pinned.md)) |
| `evidence.config.yaml` | Evidence's settings: the look, and the two plugins that are installed |
| `sources/backtrack/connection.yaml` | The one source: the warehouse, as a DuckDB file. It holds no path |
| `sources/backtrack/*.sql` | The source queries. Each reads the `marts` schema and nothing else |
| `pages/*.md` | The pages. Each reads `backtrack.<query>` and nothing else |

The rules the build keeps:

- **One warehouse rule.** The build asks the loader which warehouse to read, as `make build` does ([ADR 0023](../docs/adr/0023-one-rule-picks-the-warehouse.md)): the fake one with no `.env`, or with `FAKE=1`. With no warehouse it stops and says what to run first. It never builds an empty site.
- **The Node packages come from the lock file.** The first build runs `npm ci`, which installs exactly what `package-lock.json` lists, into `node_modules/`. `make setup` doesn't install them, so the tests need no Node.
- **Rows stay out of git.** `.evidence/` and `build/` hold copies of the marts' rows, which on the real warehouse are real plays. git ignores both, and `node_modules/`. Each build first removes the last site and the rows saved for it, so a site holds the rows of one warehouse only.
- **Nothing is sent or fetched to build or serve it.** Every Evidence command runs with usage statistics off and can't download a package. The site is served by Python's own web server. A browser that opens the Charts page asks Spotify's image server for each cover: the one thing a page fetches from anywhere else. The warehouse holds a cover as a URL and never as a file ([data-sources.md](../docs/data-sources.md)), and nothing about this site is sent with the request: the Charts page holds `<meta name="referrer" content="no-referrer">`, which tells the browser to leave out the address of the site and of the page that asked, in everything the page asks another server for. Without it a browser names the site, which with `PHONE=1` is the laptop's address on the home network. The tag is in the page's body and not in its head, where such a tag usually goes: Evidence writes each page's head itself and a page can't add to it. Chrome follows the tag there: a cover's request was seen to go out with no `Referer`, with the site opened on the laptop and by its address on the home network. Safari was not looked at.
- **On this laptop only, unless asked.** `make dashboard` listens on `127.0.0.1`. `PHONE=1` listens on the home network, with no login, so anyone on that network can open it.
- **Days are text.** A date reaches the browser as a timestamp at midnight UTC and can show as the day before. A source query hands a day over as text.
- **A page handles no rows on purpose.** A component handed no rows counts as an error too, so a page that can have none says what to show then: `emptySet` on the component, or an `{#if}` around it. That is checked when the site is built, with each page as it first loads. A picker that later leaves a chart with no rows is not an error.
- **A source query always gives a row.** Evidence saves a source query with no rows as a file the pages can't read, and the build stops. The four that could have none, `playlists.sql`, `first_plays.sql`, `albums.sql` and `monthly_top.sql`, give one row of nulls then, which matches nothing.

CI builds the site from fake data in a job of its own, so a source query that fails, a page that fails or a build that breaks fails there.

## Rules for every page

- **Plays, not minutes.** Every number and ranking counts plays ([ADR 0011](../docs/adr/0011-count-plays-not-minutes.md)).
- **Whole numbers.** A count or a rank is shown whole, with separators between its thousands and no decimal: 13,138, and not 13,138.0 or 13.1k. Evidence picks a format from a column's values when a number names none, so every number a page shows names its own, and a number in a sentence has its separators written by the query. A share keeps its one decimal.
- **One period picker.** Last 7 days, last 30 days, a calendar month, last 12 months, all time, or a custom range. "Last" counts back from the last day of `dim_date`, not from today. Days are NZ days (`date_nz`), hours are NZ hours (`hour_nz`), and weeks start on Monday.
- **A grain.** Charts over time can show days, weeks or months.
- **Compared with the period before.** Totals and ranks are compared with the period of the same length just before it, or the month before for a calendar month. Only a whole period is compared with: when the warehouse does not hold every day of the period before, the page says so and compares nothing. Anything not ranked then shows as new. All time has no comparison.
- **Playlists only since the first sync.** Only the sync records which playlist a play came from, so a period before the first sync shows an empty state, not zero. Playlists that Spotify made show as "Spotify-made playlist", and a total of all plays never comes from a join to `dim_playlist` ([ADR 0010](../docs/adr/0010-playlist-as-its-own-dimension.md)).
- **Images are URLs**, shown the way Spotify requires ([data-sources.md](../docs/data-sources.md)). The Charts page's covers are uncropped, with nothing over them, and open the album or playlist on Spotify. The Spotify logo beside them is not built yet.
- **Charts:**
  - One y-axis per chart.
  - A legend whenever a chart has two or more series.
  - A tooltip on hover on every chart.
  - Each series keeps its colour when a filter changes. The Charts page's top 4 does not yet: the stock chart colours lines in the order drawn, so a colour stays with a rank and not with an item.
  - Status colours always come with an icon and a word.

## Pages

| Page | Phase | What it shows |
|---|---|---|
| Overview | 4, step 1 | Five totals: plays, different songs, different artists, songs new to me, and sessions. Then new favourites (below); top songs, artists and playlists; plays per day, week or month; and the listening clock. A genre mix is added in step 2. |
| Charts | 4, step 1 | Tabs for songs, artists, albums and playlists. Each tab has a top 15 with rank movement, cover, plays, share and a small trend line; the top 4 over time; and the number one of each month. |
| Detail pages | 4, step 1 | One each for an artist, a song and a playlist. The artist page has totals, plays per month for all time, the artist's most played songs with the date each was first played, and where they're played from. Genres are added in step 2. |
| Habits | 4, step 1 | Session totals, the listening clock (day of week by hour, in NZ time), every day for a year, where plays start, how long sessions last, and skips. Skips come from the export, so they stop on the day it was requested. |
| Data health | 4, step 1 | Sync status and runs per day, possible gaps, dbt test results, playlists with no name, and when a playlist answer was last saved beside when a play last came from a playlist. Step 5 adds Dagster's runs, genre coverage, and where the plays come from (export, sync and their overlap). |
| Genres | 4, step 2 | Each genre family's share of plays over time, the biggest movers, and, inside one family, its genres and top artists. |

The mockup draws only the artist detail page; the song and playlist pages follow its layout. It doesn't draw the playlist answer check on the data health page yet.

The time machine and eras aren't pages of their own. The export is in before the dashboard is built, so the period picker reaches back to my first play, any month can be picked, and the Charts page's number one of each month shows the eras.

## New favourites

A song I've just found and play over and over. The rule:

- A song qualifies when its first play ever falls inside the period.
- It's ranked by its plays in the 14 days from that first play, even when those days run past the end of the period. A song found on the last day of the period competes on equal terms with one found on the first.
- It needs at least 8 plays in those 14 days.
- A song first played less than 14 days before the last day of `dim_date` shows as "Still counting", with its plays so far. It needs its 8 plays too: a song with fewer gets no card, however new it is.
- The top five show as cards, each with a bar for every one of the 14 days. A tie goes to the song found first.

Each song's first play comes from `mart_track_first_play`: one row per song per user, with `first_played_at` and its NZ day, `first_played_date_nz`. A song's first play is its first counted play, so a skipped or a short play is never one ([ADR 0035](../docs/adr/0035-a-songs-first-play-is-its-first-counted-play.md)). No page works it out in its own query.

Phase 3 loads the export before the dashboard is built, so a song's first play ever is its real first play, not its first play since the sync started. The same goes for the "songs new to me" total.

## Open questions

- Where is each song's first play worked out: a column on `fct_plays`, a mart of its own, or the page's own query? **Answered:** a mart of its own, `mart_track_first_play`, and the first play is the first counted play ([ADR 0035](../docs/adr/0035-a-songs-first-play-is-its-first-counted-play.md)).
- Genres: the mockup groups them into about eight families and counts each play under its primary artist, so the shares add up to 100%. The genre ADR before phase 4's step 2 decides both ([phase 4](../docs/phases/phase-4-dashboard.md#open-questions)).
