<script>
	// One box on the page. A section's card has a title, with a muted line under it when there
	// is something to say; a figure's card has neither.
	export let title = '';
	export let note = '';
</script>

<section class="card">
	{#if title}
		<h2 class="title">{title}</h2>
	{/if}
	{#if note}
		<p class="note">{note}</p>
	{/if}
	{#if title || note}
		<div class="body"><slot /></div>
	{:else}
		<slot />
	{/if}
</section>

<style>
	/* min-width: a card in a grid may be narrower than what is in it, which then scrolls or
	   wraps inside the card and not across the page. */
	.card {
		box-sizing: border-box;
		min-width: 0;
		padding: 20px;
		border: 1px solid rgba(255, 255, 255, 0.1);
		border-radius: 12px;
		background: #191919;
	}

	.title {
		margin: 0;
		color: #efefef;
		font-size: 15px;
		font-weight: 600;
		line-height: 1.4;
	}

	.note {
		margin: 2px 0 0;
		color: #9c9c9c;
		font-size: 12px;
		line-height: 1.5;
	}

	.body {
		margin-top: 16px;
	}
</style>
