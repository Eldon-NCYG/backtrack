<script>
	// A status in words behind its icon. The queries write a mark in front of the words, such as
	// "✓ Passed", and the mark is drawn here as an icon with a shape of its own, so no status is
	// told by its colour alone. A text with no mark is shown as it is, or behind the dash when
	// it is told to `always` have an icon.
	// `text` is the text. Or `data` is a page's query and `column` the text in its one row.
	import { QueryLoad } from '@evidence-dev/core-components';

	export let text = '';
	export let data = undefined;
	export let column = undefined;
	export let always = false;

	const KINDS = {
		'✓': 'good',
		'✗': 'bad',
		'⚠': 'warning',
		'▲': 'short',
		'–': 'none',
		'ℹ': 'information'
	};

	$: said = `${text ?? ''}`;
	$: mark = said.slice(0, 1);
	$: kind = KINDS[mark] ?? (always ? 'none' : '');
	$: words = KINDS[mark] ? said.slice(1).trim() : said;
</script>

{#if data}
	<QueryLoad {data} height={24} let:loaded>
		<svelte:self text={loaded[0]?.[column]} {always} />
		<span slot="error" role="alert">This could not be read.</span>
	</QueryLoad>
{:else}
	<span class="status">
		{#if kind}
			<svg class="icon {kind}" viewBox="0 0 16 16" aria-hidden="true">
				{#if kind === 'good'}
					<circle cx="8" cy="8" r="7" /><path d="M4.8 8.3l2.2 2.2 4.2-4.6" />
				{:else if kind === 'bad'}
					<circle cx="8" cy="8" r="7" /><path d="M5.4 5.4l5.2 5.2M10.6 5.4l-5.2 5.2" />
				{:else if kind === 'warning'}
					<path d="M8 1.6L15 14.2H1z" /><path d="M8 6v4M8 12v.2" />
				{:else if kind === 'short'}
					<path class="filled" d="M8 3l6 10.4H2z" />
				{:else if kind === 'none'}
					<circle cx="8" cy="8" r="7" /><path d="M5 8h6" />
				{:else if kind === 'information'}
					<circle cx="8" cy="8" r="7" /><path d="M8 7.4v4M8 4.8v.2" />
				{/if}
			</svg>
		{/if}
		<span>{words}</span>
	</span>
{/if}

<style>
	/* The words of a long sentence line up beside the icon and not under it. */
	.status {
		display: flex;
		align-items: flex-start;
		gap: 0.45em;
		min-width: 0;
		overflow-wrap: anywhere;
	}

	/* As tall as the letters, in the middle of the first line whatever its size. */
	.icon {
		flex: none;
		width: 1em;
		height: 1lh;
		fill: none;
		stroke: currentColor;
		stroke-width: 1.6;
		stroke-linecap: round;
		stroke-linejoin: round;
	}

	.filled {
		fill: currentColor;
	}

	.good {
		color: #2fbf47;
	}

	.bad {
		color: #f08a8a;
	}

	.warning {
		color: #fbb315;
	}

	/* The chart's colour for a short day. */
	.short {
		color: #e76624;
	}

	.none {
		color: #9c9c9c;
	}

	.information {
		color: #84b9f3;
	}
</style>
