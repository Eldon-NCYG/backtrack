<script>
	// A list in a card whose rows have a status: a name, its figures in words, a second line,
	// and a status or a count at the end.
	// `data` is a page's query, whose rows show in its own order. `name`, `detail`, `status` and
	// `count` name its columns. `countTitle` stands over the counts, and `countOne` is what a
	// screen reader hears after a count of one. `facts` gives each figure's column the words in front of it. A name can be a status too: the mark in front of
	// it is its icon. `empty` is the sentence shown when the query has answered with no rows, and
	// `rows` how many rows show before a button gives the rest. What the page puts inside stands
	// over the rows.
	import { QueryLoad } from '@evidence-dev/core-components';
	import { fmt } from '@evidence-dev/component-utilities/formatting';
	import Card from '$lib/Card.svelte';
	import Status from '$lib/Status.svelte';

	export let data;
	export let title;
	export let empty;
	export let name;
	export let facts = {};
	export let detail = undefined;
	export let status = undefined;
	export let count = undefined;
	export let countTitle = '';
	export let countOne = '';
	export let rows = undefined;

	const written = (value) => (typeof value === 'number' ? fmt(value, 'num0') : value);

	let open = false;
</script>

<Card {title}>
	{#if $$slots.default}
		<div class="over"><slot /></div>
	{/if}
	<QueryLoad {data} height={120} let:loaded>
		{#if count}
			<div class="titles" aria-hidden="true">{countTitle}</div>
		{/if}
		<ul>
			{#each loaded.slice(0, rows && !open ? rows : loaded.length) as row}
				<li>
					<div class="names">
						<div class="name"><Status text={row[name]} /></div>
						{#if Object.keys(facts).length}
							<div class="second-line facts-in-words">
								{#each Object.entries(facts) as [column, label]}
									<span>{label} <b>{written(row[column])}</b></span>
								{/each}
							</div>
						{/if}
						{#if detail}
							<div class="second-line">{row[detail]}</div>
						{/if}
					</div>
					{#if status}
						<div class="end"><Status text={row[status]} /></div>
					{/if}
					{#if count}
						<div class="end">
							{fmt(row[count], 'num0')}
							<span class="sr-only"
								>{row[count] === 1 ? countOne : countTitle.toLowerCase()}</span
							>
						</div>
					{/if}
				</li>
			{/each}
		</ul>
		{#if rows && loaded.length > rows}
			<button type="button" class="more" aria-expanded={open} on:click={() => (open = !open)}>
				{open ? `Show the first ${rows}` : `Show all ${fmt(loaded.length, 'num0')}`}
			</button>
		{/if}
		<p slot="empty" class="message">{empty}</p>
		<p slot="error" class="message" role="alert">These rows could not be read.</p>
	</QueryLoad>
</Card>

<style>
	/* A sentence over the rows. */
	.over {
		margin-bottom: 16px;
	}

	ul {
		display: grid;
		gap: 12px;
		margin: 0;
		padding: 0;
		list-style: none;
	}

	li {
		display: flex;
		align-items: flex-start;
		gap: 16px;
	}

	.titles {
		margin-bottom: 8px;
		color: #9c9c9c;
		font-size: 12px;
		line-height: 1.4;
		text-align: right;
	}

	.names {
		flex: 1;
		min-width: 0;
		overflow-wrap: anywhere;
	}

	.name {
		font-size: 14px;
		font-weight: 500;
		line-height: 1.4;
	}

	/* Beside each other, or a line each where there is no room. */
	.facts-in-words {
		display: flex;
		flex-wrap: wrap;
		gap: 0 14px;
	}

	.facts-in-words b {
		color: #efefef;
		font-weight: 500;
	}

	.end {
		flex: none;
		font-size: 14px;
		font-variant-numeric: tabular-nums;
		line-height: 1.4;
		text-align: right;
	}

	.message {
		margin: 0;
		color: #9c9c9c;
		font-size: 13px;
	}
</style>
