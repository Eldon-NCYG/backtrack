<script>
	// The frame round every page, in place of the one in Evidence's template: Evidence's own
	// layout with its header, sidebar, breadcrumbs and table of contents switched off, and
	// ours above and below the page. Evidence copies this file over its own when a build
	// starts.
	import '@evidence-dev/tailwind/fonts.css';
	import '../app.css';
	import '$lib/look.css';
	import { browser } from '$app/environment';
	import { EvidenceDefaultLayout } from '@evidence-dev/core-components';
	import Header from '$lib/Header.svelte';

	export let data;

	// The day in the header. A page's queries are Evidence's to run; the layout has to run
	// its own. While the site is built this gives the rows at once, and Evidence saves them
	// with the page. In the browser they are read from there, so the header needs no query.
	// A query that fails here stops the build.
	const FRESHNESS = 'select last_day_long from backtrack.freshness';
	$: saved = data.data?.header_freshness;
	$: answer = browser ? saved : data.__db.query(FRESHNESS, { query_name: 'header_freshness' });
	$: lastDay = answer?.[0]?.last_day_long ?? '';
</script>

<svelte:head>
	<!-- A cover comes from Spotify's image server. This keeps the site's address out of the
	request for it. -->
	<meta name="referrer" content="no-referrer" />
</svelte:head>

<!-- maxWidth holds Evidence's own padding, 48 px on each side: the content is 1280 px. -->
<EvidenceDefaultLayout {data} hideHeader hideSidebar hideBreadcrumbs hideTOC maxWidth="1376">
	<Header {lastDay} />
	<svelte:fragment slot="content">
		<slot />
		<footer class="from-spotify">
			<span>Names and covers from</span>
			<img src="/spotify-logo.svg" alt="Spotify" width="88" height="24" />
		</footer>
	</svelte:fragment>
</EvidenceDefaultLayout>

<style>
	/* The gap clears the space Spotify's guidelines ask for round the logo, which is half
	the height of its icon. They ask for 70 px of width at least. */
	.from-spotify {
		display: flex;
		align-items: center;
		gap: 14px;
		margin-top: 40px;
		padding: 20px 0 14px;
		border-top: 1px solid #222222;
		color: #9c9c9c;
		font-size: 12px;
	}
</style>
