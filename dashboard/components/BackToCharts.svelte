<script>
	// The way back from a detail page that has nothing to show: the Charts page, at the last
	// period of this visit. A plain link would open it on the current month, and the period
	// would be forgotten there.
	import { onMount } from 'svelte';
	import { recall } from '$lib/period.js';

	let stamp = '';
	onMount(() => (stamp = recall()));
</script>

<p class="markdown"><a href={stamp ? `/charts/?${stamp}` : '/charts/'}>Back to Charts</a></p>
