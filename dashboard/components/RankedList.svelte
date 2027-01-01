<script>
	// A top list in a card: rank, cover, name over a muted second line, and plays under their title. `data` is a
	// page's query. The other props name its columns, but for `title` and `empty`, the sentence
	// shown when the query has answered with no rows.
	import { QueryLoad } from '@evidence-dev/core-components';
	import { fmt } from '@evidence-dev/component-utilities/formatting';
	import Card from '$lib/Card.svelte';
	import Cover from '$lib/Cover.svelte';

	export let data;
	export let title;
	export let empty;
	export let id;
	export let name;
	export let link;
	export let detail = undefined;
	export let detailLink = undefined;
</script>

<Card {title}>
	<QueryLoad {data} height={400} let:loaded>
		<div class="plays-title" aria-hidden="true">Plays</div>
		<ol>
			{#each loaded as row (row[id])}
				<li>
					<span class="rank">{fmt(row.rank, 'num0')}</span>
					<Cover
						id={row[id]}
						name={row[name]}
						linkKind={row.cover_kind}
						linkId={row.cover_id}
						image={row.cover_image}
					/>
					<span class="names">
						<a class="name" href={row[link]}>{row[name]}</a>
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
					<span class="plays">
						{fmt(row.plays, 'num0')}
						<span class="sr-only">{#if row.plays === 1}play{:else}plays{/if}</span>
					</span>
				</li>
			{/each}
		</ol>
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
		flex: none;
		width: 18px;
		color: #9c9c9c;
		font-size: 12px;
		font-variant-numeric: tabular-nums;
		text-align: right;
	}

	.names {
		flex: 1;
		min-width: 0;
		font-size: 14px;
		line-height: 1.4;
		overflow-wrap: anywhere;
	}

	.name {
		font-weight: 500;
	}

	.second-line {
		display: block;
	}

	.plays {
		flex: none;
		font-size: 14px;
		font-variant-numeric: tabular-nums;
	}

	/* The numbers end at the right edge of the card, and so does their title. */
	.plays-title {
		margin-bottom: 8px;
		color: #9c9c9c;
		font-size: 12px;
		line-height: 1.4;
		text-align: right;
	}

	.message {
		margin: 0;
		color: #9c9c9c;
		font-size: 13px;
	}
</style>
