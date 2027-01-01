<script>
	// One status figure in a card: its title, its figure, and one muted line.
	// `data` is a page's query with one row, and `value`, `state` and `note` name its columns.
	// The figure is a status in words with its icon. Or it is a count, and then `state` names
	// the words and the icon that say how it stands.
	import { QueryLoad } from '@evidence-dev/core-components';
	import { fmt } from '@evidence-dev/component-utilities/formatting';
	import Card from '$lib/Card.svelte';
	import Status from '$lib/Status.svelte';

	export let data;
	export let title;
	export let value;
	export let state = undefined;
	export let note;

	const written = (value) => (typeof value === 'number' ? fmt(value, 'num0') : value);
</script>

<!-- The three parts are those of Evidence's BigValue, so look.css gives them one look. -->
<Card>
	<QueryLoad {data} height={80} let:loaded>
		{@const figure = written(loaded[0]?.[value])}
		<div>
			<p>{title}</p>
			<div class="figure">
				{#if state}
					<span>{figure}</span>
					<span class="tag"><Status text={loaded[0]?.[state]} always /></span>
				{:else}
					<Status text={figure} always />
				{/if}
			</div>
			<p>{loaded[0]?.[note] ?? ''}</p>
		</div>
		<p slot="error" role="alert">{title}: this figure could not be read.</p>
	</QueryLoad>
</Card>

<style>
	.figure {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 4px 8px;
		margin-top: 6px;
	}
</style>
