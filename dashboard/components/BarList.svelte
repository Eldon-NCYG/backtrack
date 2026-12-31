<script>
	// A few groups in a card, a row each: its words over a muted second line, its plays and its
	// share, and under them a bar as long as the share.
	// `data` is a page's query, whose rows show in its own order, with `plays` and `share`.
	// `name`, `link` and `detail` name its columns, and `key` the one that tells rows apart when
	// two can have the same name. `empty` is the sentence shown when the query has answered with
	// no rows. `rows` is how many rows show before a button gives the rest. What the page puts
	// inside stands under the rows.
	import { QueryLoad } from '@evidence-dev/core-components';
	import { fmt } from '@evidence-dev/component-utilities/formatting';
	import Card from '$lib/Card.svelte';

	export let data;
	export let title;
	export let note = '';
	export let empty;
	export let name;
	export let key = name;
	export let link = undefined;
	export let detail = undefined;
	export let rows = undefined;

	let open = false;
</script>

<Card {title} {note}>
	<QueryLoad {data} height={200} let:loaded>
		<div class="titles row" aria-hidden="true">
			<span></span>
			<span class="plays">Plays</span>
			<span class="share">Share</span>
		</div>
		<ul>
			{#each loaded.slice(0, rows && !open ? rows : loaded.length) as row (row[key])}
				<li class="row">
					<span class="names">
						{#if link && row[link]}
							<a href={row[link]}>{row[name]}</a>
						{:else}
							{row[name]}
						{/if}
						{#if detail && row[detail]}
							<span class="second-line">{row[detail]}</span>
						{/if}
					</span>
					<span class="plays">
						{fmt(row.plays, 'num0')}
						<span class="sr-only">{#if row.plays === 1}play{:else}plays{/if}</span>
					</span>
					<span class="share">
						{fmt(row.share, 'pct1')}
						<span class="sr-only">of the plays</span>
					</span>
					<span class="track" aria-hidden="true">
						<span class="bar" style="width: {100 * row.share}%"></span>
					</span>
				</li>
			{/each}
		</ul>
		{#if rows && loaded.length > rows}
			<button type="button" class="more" aria-expanded={open} on:click={() => (open = !open)}>
				{open ? `Show the first ${rows}` : `Show all ${fmt(loaded.length, 'num0')}`}
			</button>
		{/if}
		<p slot="empty" class="message">{empty}</p>
		<p slot="error" class="message" role="alert">These figures could not be read.</p>
	</QueryLoad>
	<slot />
</Card>

<style>
	ul {
		display: grid;
		gap: 12px;
		margin: 0;
		padding: 0;
		list-style: none;
	}

	.row {
		display: grid;
		grid-template-columns: minmax(0, 1fr) auto 48px;
		gap: 6px 12px;
		align-items: baseline;
	}

	.titles {
		margin-bottom: 8px;
		color: #9c9c9c;
		font-size: 12px;
		line-height: 1.4;
	}

	.titles span {
		font-size: 12px;
	}

	.names {
		min-width: 0;
		font-size: 14px;
		line-height: 1.4;
		overflow-wrap: anywhere;
	}

	.second-line {
		display: block;
	}

	.plays {
		font-size: 14px;
	}

	.share {
		color: #9c9c9c;
		font-size: 12px;
	}

	.plays,
	.share {
		font-variant-numeric: tabular-nums;
		text-align: right;
	}

	.track {
		grid-column: 1 / -1;
		height: 6px;
		border-radius: 3px;
		background: #262626;
	}

	/* The first colour of the charts. */
	.bar {
		display: block;
		height: 100%;
		border-radius: 3px;
		background: #338ced;
	}

	.message {
		margin: 0;
		color: #9c9c9c;
		font-size: 13px;
	}
</style>
