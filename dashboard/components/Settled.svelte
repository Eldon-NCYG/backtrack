<script>
	// Holds a page's figures together. While the queries of a new period run, the last period's
	// figures stay on screen, dimmed, and all of them change at once when the last query has
	// answered. So no figure stands beside another period's, or under another period's name.
	// Before the page has read its address nothing is shown, so the period it opens on is
	// never one that was not asked for. On a detail page the item stands for the period.
	//
	// `queries` is every query that reads the period, by name, and any other whose rows must not
	// change before theirs. The page takes each one back
	// from here under the same name (`let:totals`), and draws that one.
	//
	// `tab` is the tab picked, on the page that has tabs. That page's queries write it as
	// '...' as tab, so rows of the last tab are never drawn as rows of the next one.
	//
	// `stampAt` is how the page's `asked` query reads its address: a period, or on a detail page
	// the item, which is `idAt` of item.js.
	import { onMount } from 'svelte';
	import { page } from '$app/stores';
	import { stampAt as periodAt } from '$lib/period.js';

	export let queries;
	export let tab = '';
	export let stampAt = periodAt;

	let mounted = false;
	onMount(() => (mounted = true));

	// A query that reads the period holds the text of the page's `asked` query, so its own text
	// says which address it is for. One with no such text is the same at every address.
	const isOf = (text, asked) => text.includes(asked) || !/'[^']*' as stamp\b/.test(text);

	// A query that failed has answered too: Evidence draws its error.
	const hasAnswered = (query, asked, tab) =>
		Boolean(query?.originalText) &&
		isOf(query.originalText, asked) &&
		[...query.originalText.matchAll(/'([^']*)' as tab\b/g)].every(([, one]) => one === tab) &&
		Boolean(query.error || (query.dataLoaded && query.lengthLoaded));

	$: asked = `'${mounted ? stampAt($page) : ''}' as stamp`;
	$: answered =
		mounted && Object.values(queries).every((query) => hasAnswered(query, asked, `${tab}`));

	let shown = queries;
	let open = false;
	$: if (answered) {
		shown = queries;
		open = true;
	}
</script>

<div class="settled" class:closed={!open} class:waiting={!answered} aria-busy={!answered}>
	<slot {...shown} />
</div>

<style>
	.closed {
		display: none;
	}

	/* A quick answer never dims the page. */
	.settled {
		transition: opacity 0.1s;
	}

	.waiting {
		opacity: 0.45;
		transition-delay: 0.25s;
	}
</style>
