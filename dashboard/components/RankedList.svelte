<script>
	// A list in a card: rank, cover, name over a muted second line, and plays under their title.
	// `data` is a page's query. `id`, `name`, `link`, `detail` and `detailLink` name its columns.
	// A name or a second line whose row has no address is plain text. `empty` is the sentence
	// shown when the query has answered with no rows.
	//
	// More a list can have: `share` and `trend` name a share of the plays and a list of
	// {part, plays}. `above` names a text column, such as a month, which stands over the name in
	// place of the rank. `rows` is how many rows show before a button gives the rest. `perPage` is
	// how many show at a time, with buttons to the other pages, for a list of thousands. `key`
	// names the column that tells rows apart, when two can have the same item. What the page puts
	// in the slot `before` stands over the rows, and what else it puts inside stands under them.
	import { QueryLoad, Sparkline } from '@evidence-dev/core-components';
	import { fmt } from '@evidence-dev/component-utilities/formatting';
	import Card from '$lib/Card.svelte';
	import Cover from '$lib/Cover.svelte';

	export let data;
	export let title;
	export let note = '';
	export let empty;
	export let id;
	export let key = id;
	export let name;
	export let link = undefined;
	export let detail = undefined;
	export let detailLink = undefined;
	export let above = undefined;
	export let size = 40;
	export let share = undefined;
	export let trend = undefined;
	export let rows = undefined;
	export let perPage = undefined;

	let open = false;

	// The first row of the page shown. Another query, as when a name is typed, starts at the top.
	let start = 0;
	$: asked = data?.originalText;
	$: asked, (start = 0);

	// To the page that starts at `to`, when the list has one. A button that leads nowhere can
	// still be pressed, and does nothing: a disabled one would lose the keyboard's place.
	const go = (to, count) => {
		if (to >= 0 && to < count) start = to;
	};
</script>

<Card {title} {note}>
	<slot name="before" />
	<QueryLoad {data} height={400} let:loaded>
		<div class:wide={share || trend} style="--cover: {size}px">
			<div class="titles" aria-hidden="true">
				{#if trend}<span class="trend">Trend</span>{/if}
				<span class="plays">Plays</span>
				{#if share}<span class="share">Share</span>{/if}
			</div>
			<ol>
				{#each loaded.slice(start, start + (perPage ?? (rows && !open ? rows : loaded.length))) as row (row[key])}
					<li>
						{#if !above}
							<span class="rank">{fmt(row.rank, 'num0')}</span>
						{/if}
						<span class="picture">
							{#if row[id]}
								<Cover
									id={row[id]}
									name={row[name]}
									linkKind={row.cover_kind}
									linkId={row.cover_id}
									image={row.cover_image}
									{size}
								/>
							{/if}
						</span>
						<span class="names">
							{#if above}
								<span class="second-line">{row[above]}</span>
							{/if}
							{#if row[link]}
								<a class="name" href={row[link]}>{row[name]}</a>
							{:else}
								<span class="name" class:nothing={!row[id]}>{row[name]}</span>
							{/if}
							{#if detail && row[detail]}
								<span class="second-line">
									{#if detailLink && row[detailLink]}
										<a href={row[detailLink]}>{row[detail]}</a>
									{:else}
										{row[detail]}
									{/if}
								</span>
							{/if}
						</span>
						{#if trend}
							<span class="trend" aria-hidden="true">
								{#if row[trend]}
									<Sparkline
										data={[...row[trend]]}
										dateCol="part"
										valueCol="plays"
										width={90}
										height={19}
										interactive={false}
									/>
								{/if}
							</span>
						{/if}
						<span class="plays">
							{#if row[id]}
								{fmt(row.plays, 'num0')}
								<span class="sr-only">{#if row.plays === 1}play{:else}plays{/if}</span>
							{/if}
						</span>
						{#if share}
							<span class="share">
								{fmt(row[share], 'pct1')}
								<span class="sr-only">of the plays</span>
							</span>
						{/if}
					</li>
				{/each}
			</ol>
			{#if rows && loaded.length > rows}
				<button
					type="button"
					class="more"
					aria-expanded={open}
					on:click={() => (open = !open)}>
					{open ? `Show the first ${rows}` : `Show all ${fmt(loaded.length, 'num0')}`}
				</button>
			{/if}
			{#if perPage && loaded.length > perPage}
				<div class="pages">
					<button
						type="button"
						class="more"
						aria-disabled={start === 0}
						on:click={() => go(0, loaded.length)}>First</button
					>
					<button
						type="button"
						class="more"
						aria-disabled={start === 0}
						on:click={() => go(start - perPage, loaded.length)}>Previous</button
					>
					<button
						type="button"
						class="more"
						aria-disabled={start + perPage >= loaded.length}
						on:click={() => go(start + perPage, loaded.length)}>Next</button
					>
					<button
						type="button"
						class="more"
						aria-disabled={start + perPage >= loaded.length}
						on:click={() =>
							go(perPage * Math.floor((loaded.length - 1) / perPage), loaded.length)}
						>Last</button
					>
					<span class="shown" role="status">
						{fmt(start + 1, 'num0')} to {fmt(Math.min(start + perPage, loaded.length), 'num0')} of
						{fmt(loaded.length, 'num0')}
					</span>
				</div>
			{/if}
		</div>
		<p slot="empty" class="message">{empty}</p>
		<p slot="error" class="message" role="alert">These figures could not be read.</p>
	</QueryLoad>
	<slot />
</Card>

<style>
	ol {
		display: grid;
		gap: 12px;
		margin: 0;
		padding: 0;
		list-style: none;
	}

	li {
		display: flex;
		align-items: center;
		gap: 12px;
		min-width: 0;
	}

	.rank {
		grid-area: rank;
		flex: none;
		width: 18px;
		color: #9c9c9c;
		font-size: 12px;
		font-variant-numeric: tabular-nums;
		text-align: right;
	}

	/* A month with nothing played has no cover, and its words still line up with the others'. */
	.picture {
		grid-area: cover;
		flex: none;
		width: var(--cover);
	}

	.names {
		grid-area: names;
		flex: 1;
		min-width: 0;
		font-size: 14px;
		line-height: 1.4;
		overflow-wrap: anywhere;
	}

	.name {
		font-weight: 500;
	}

	.nothing {
		color: #9c9c9c;
		font-weight: 400;
	}

	.second-line {
		display: block;
	}

	.trend {
		grid-area: trend;
		line-height: 1;
	}

	.plays {
		grid-area: plays;
		flex: none;
		font-size: 14px;
	}

	.share {
		grid-area: share;
		color: #9c9c9c;
		font-size: 12px;
	}

	.plays,
	.share {
		font-variant-numeric: tabular-nums;
		text-align: right;
	}

	/* The numbers end at the right edge of the card, and so do their titles. */
	.titles {
		margin-bottom: 8px;
		color: #9c9c9c;
		font-size: 12px;
		line-height: 1.4;
		text-align: right;
	}

	.titles span {
		font-size: 12px;
	}

	.titles .trend {
		text-align: left;
	}

	/* With a share and a trend: on a phone the share goes under the plays and the trend under
	   the name. With more room each has a column of its own. */
	.wide li,
	.wide .titles {
		display: grid;
		grid-template:
			'rank cover names plays' auto
			'rank cover trend share' auto
			/ 18px var(--cover) minmax(0, 1fr) auto;
		gap: 2px 12px;
		align-items: center;
	}

	@media (min-width: 768px) {
		.wide li,
		.wide .titles {
			grid-template:
				'rank cover names trend plays share' auto
				/ 18px var(--cover) minmax(0, 1fr) 90px 44px 44px;
		}
	}

	.pages {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 8px;
		margin-top: 16px;
	}

	.shown {
		margin-left: auto;
		color: #9c9c9c;
		font-size: 12px;
		font-variant-numeric: tabular-nums;
	}

	.message {
		margin: 0;
		color: #9c9c9c;
		font-size: 13px;
	}
</style>
