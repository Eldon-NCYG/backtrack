<script>
	// The top of every page, in place of Evidence's own header and sidebar: the logo and the
	// name, the four pages, and the last day the warehouse holds. pages/+layout.svelte draws it.
	//
	// The links to the three pages with a period carry it: the open page's own, or from a page
	// that has none the last one of this visit.
	import { onMount } from 'svelte';
	import { page } from '$app/stores';
	import { recall, remember, stampAt } from '$lib/period.js';

	export let lastDay = '';

	const LINKS = [
		{ href: '/', label: 'Overview' },
		{ href: '/charts/', label: 'Charts' },
		{ href: '/habits/', label: 'Habits' },
		{ href: '/data-health/', label: 'Data health' }
	];
	const WITH_A_PERIOD = ['/', '/charts/', '/habits/'];
	// These have no link of their own. They are opened from a name, so they sit under Charts.
	const DETAIL_PAGES = ['/artist/', '/song/', '/playlist/'];

	// "/charts" and "/charts/" are one page.
	$: path = $page.url.pathname.replace(/\/*$/, '/');
	$: current = DETAIL_PAGES.includes(path) ? '/charts/' : path;

	// An address can't be read while the site is built, so a link has no period until the page
	// is up.
	let mounted = false;
	onMount(() => (mounted = true));
	$: hasPeriod = WITH_A_PERIOD.includes(path);
	$: stamp = !mounted ? '' : hasPeriod ? stampAt($page) : recall();
	$: if (mounted && hasPeriod) remember(stamp);

	const withPeriod = (href, carried) =>
		carried && WITH_A_PERIOD.includes(href) ? `${href}?${carried}` : href;
</script>

<header class="site-header">
	<div class="inner">
		<a class="home" href={withPeriod('/', stamp)}>
			<svg class="logo" width="28" height="28" viewBox="0 0 28 28" aria-hidden="true">
				<rect width="28" height="28" rx="7" fill="#efefef" />
				<rect x="6" y="12" width="3" height="10" rx="1" fill="#0b0b0b" />
				<rect x="10.5" y="7" width="3" height="15" rx="1" fill="#0b0b0b" />
				<rect x="15" y="10" width="3" height="12" rx="1" fill="#0b0b0b" />
				<rect x="19.5" y="15" width="3" height="7" rx="1" fill="#0b0b0b" />
			</svg>
			<span>Backtrack</span>
		</a>
		<nav aria-label="Pages">
			{#each LINKS as { href, label }}
				<a href={withPeriod(href, stamp)} aria-current={href === current ? 'page' : undefined}>{label}</a>
			{/each}
		</nav>
		{#if lastDay}
			<p class="last-day">Data to {lastDay}</p>
		{/if}
	</div>
</header>

<style>
	.site-header {
		border-bottom: 1px solid #222222;
		font-family: var(--ui-font-family, Inter, sans-serif);
	}

	/* The same 1280 px and the same side padding as the page below it. */
	.inner {
		box-sizing: border-box;
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 8px 28px;
		max-width: 1376px;
		margin: 0 auto;
		padding: 14px 24px;
	}

	.home {
		display: inline-flex;
		align-items: center;
		gap: 10px;
		color: #efefef;
		font-size: 17px;
		font-weight: 600;
		letter-spacing: -0.01em;
	}

	nav {
		display: flex;
		flex-wrap: wrap;
		gap: 4px;
	}

	nav a {
		padding: 7px 12px;
		border-radius: 999px;
		color: #c2c2c2;
		font-size: 13px;
		font-weight: 500;
		white-space: nowrap;
	}

	nav a:hover {
		color: #efefef;
	}

	nav a[aria-current] {
		background: #222222;
		color: #efefef;
	}

	a:focus-visible {
		outline: 2px solid #84b9f3;
		outline-offset: 2px;
	}

	.last-day {
		margin: 0 0 0 auto;
		color: #9c9c9c;
		font-size: 12px;
	}

	/* On a phone the pages go on a row of their own, under the name and the day. */
	@media (max-width: 767px) {
		nav {
			order: 3;
			width: 100%;
			margin: 0 -12px;
		}
	}

	@media (min-width: 640px) {
		.inner {
			padding: 14px 32px;
		}
	}

	@media (min-width: 768px) {
		.inner {
			padding: 14px 48px;
		}
	}
</style>
