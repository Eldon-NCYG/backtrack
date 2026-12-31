<script>
	// The period filter of the Overview, the Charts and the Habits pages: a row of years, a row
	// of months and the recent periods. The page's address holds what is picked. A click only
	// writes the address, and the page's queries read it from there. The rules are in period.js.
	// `months` is the page's query of the months the warehouse holds, and `period` the one of
	// the days picked.
	import { onMount, tick } from 'svelte';
	import { replaceState } from '$app/navigation';
	import { page } from '$app/stores';
	import {
		MONTH_NAMES,
		RECENT,
		choiceAt,
		clickMonth,
		clickYear,
		customProblem,
		isOneMonth,
		resolve,
		stampOf,
		yearOf,
		yearsOf
	} from '$lib/period.js';

	export let months;
	export let period;

	let mounted = false;
	onMount(() => (mounted = true));

	// The last list of months that held any. A query has no rows for a moment when it runs
	// again, and buttons made afresh would lose the keyboard's focus.
	let held = [];
	$: if (months?.length > 0) {
		held = months
			.map(({ year_month, first_day, last_day }) => ({ month: year_month, first_day, last_day }))
			.sort((a, b) => (a.month < b.month ? -1 : 1));
	}

	// Nothing is picked until the page is up: the address is not known while the site is built.
	$: choice = mounted ? resolve(choiceAt($page), held) : null;
	$: year = yearOf(choice);
	$: heldMonths = new Set(held.map(({ month }) => month));

	// A click writes the address in place of the page's own entry, so Back leaves the page. It
	// is not a move to another page, `goto`: Evidence takes the whole page away during a move,
	// and with it the last figures and the keyboard's focus.
	function pick(next) {
		const period = stampOf(next);
		if (period && period !== stampOf(choice)) replaceState(`?${period}`, { period });
	}

	const isPicked = (month, picked) =>
		picked?.kind === 'months' && month >= picked.first && month <= picked.last;

	// The two boxes of a custom range. They follow the address, and hold what is typed until
	// it is a range that can be shown.
	let from = '';
	let to = '';
	let problem = '';
	$: followAddress(choice);

	function followAddress(now) {
		if (now?.kind !== 'custom') return;
		({ from, to } = now);
		problem = '';
	}

	// Custom starts on what is picked: a year or months as they are written, a recent period
	// by its first and last day, and all time as two empty boxes. A recent period has no days
	// until its query has answered: a click before that does nothing.
	function startCustom() {
		if (choice?.kind === 'custom' || !held.length) return;
		let ends = { from: '', to: '' };
		if (choice.kind === 'year') ends = { from: choice.year, to: choice.year };
		else if (choice.kind === 'months') ends = { from: choice.first, to: choice.last };
		else if (choice.kind !== 'all') {
			if (period[0]?.kind !== choice.kind) return;
			ends = { from: period[0].start_day, to: period[0].end_day };
		}
		pick({ kind: 'custom', ...ends });
	}

	function typed() {
		[from, to] = [from.trim(), to.trim()];
		problem = customProblem(from, to, held);
		if (!problem) pick({ kind: 'custom', from, to });
	}

	// On a phone a row is wider than the screen and scrolls inside itself: keep what is picked
	// in sight.
	let rows;
	$: if (rows && choice) showPicked();

	async function showPicked() {
		await tick();
		for (const row of rows?.querySelectorAll('.row') ?? []) {
			const picked = [...row.querySelectorAll('[aria-pressed="true"]')];
			if (!picked.length || row.scrollWidth <= row.clientWidth) continue;
			// A button's place is counted from its row, which is `position: relative`.
			const left = picked[0].offsetLeft;
			const right = picked[picked.length - 1].offsetLeft + picked[picked.length - 1].offsetWidth;
			if (left < row.scrollLeft || right > row.scrollLeft + row.clientWidth) {
				row.scrollLeft = left - 24;
			}
		}
	}
</script>

<div class="period-filter" bind:this={rows}>
	<fieldset>
		<legend class="sr-only">Year</legend>
		<div class="row">
			<button
				type="button"
				aria-pressed={choice?.kind === 'all'}
				on:click={() => pick({ kind: 'all' })}>All time</button
			>
			{#each yearsOf(held) as one (one)}
				<button
					type="button"
					aria-pressed={year === one}
					on:click={() => pick(clickYear(choice, one, held))}>{one}</button
				>
			{/each}
		</div>
	</fieldset>

	{#if year}
		<fieldset>
			<legend class="sr-only">Months of {year}</legend>
			<div class="row">
				<button
					type="button"
					aria-pressed={choice.kind === 'year'}
					on:click={() => pick({ kind: 'year', year })}>Whole year</button
				>
				{#each MONTH_NAMES as { label, number } (number)}
					<button
						type="button"
						aria-pressed={isPicked(`${year}-${number}`, choice)}
						disabled={!heldMonths.has(`${year}-${number}`)}
						on:click={() => pick(clickMonth(choice, `${year}-${number}`, held))}>{label}</button
					>
				{/each}
			</div>
		</fieldset>
		<p class="hint" class:unseen={!isOneMonth(choice)}>Click another month to make a range</p>
	{/if}

	<fieldset class="recent">
		<legend class="sr-only">Recent and custom periods</legend>
		<div class="row">
			<span class="label" aria-hidden="true">Recent:</span>
			{#each RECENT as { kind, label } (kind)}
				<button
					type="button"
					aria-pressed={choice?.kind === kind}
					on:click={() => pick({ kind })}>{label}</button
				>
			{/each}
			<button type="button" aria-pressed={choice?.kind === 'custom'} on:click={startCustom}
				>Custom</button
			>
		</div>
	</fieldset>

	{#if choice?.kind === 'custom'}
		<div class="custom">
			<label>From <input type="text" bind:value={from} on:change={typed} placeholder="2026-12-25" autocomplete="off" aria-invalid={problem !== ''} aria-describedby="custom-help" /></label>
			<label>To <input type="text" bind:value={to} on:change={typed} placeholder="2026-12-25" autocomplete="off" aria-invalid={problem !== ''} aria-describedby="custom-help" /></label>
			<p class="hint" id="custom-help">
				Type each end as a day, like 2026-12-25, and press Enter. A month (2026-12) or a year
				(2026) stands for all of it, and an empty box is the first or the last day.
			</p>
			<p class="problem" role="alert">
				{#if problem}⚠ {problem} The figures are still of the last range.{/if}
			</p>
		</div>
	{/if}
</div>

<style>
	.period-filter {
		display: flex;
		flex-direction: column;
		gap: 10px;
		margin: 4px 0 12px;
	}

	fieldset {
		min-width: 0;
		margin: 0;
		padding: 0;
		border: 0;
	}

	/* A row wider than the screen scrolls inside itself. The padding holds the focus ring. */
	.row {
		position: relative;
		display: flex;
		align-items: center;
		gap: 8px;
		margin: 0 -4px;
		padding: 4px;
		overflow-x: auto;
		scrollbar-width: thin;
		scrollbar-color: #333333 transparent;
	}

	button {
		position: relative;
		flex: none;
		height: 36px;
		padding: 0 14px;
		border: 1px solid #333333;
		border-radius: 999px;
		background: transparent;
		color: #c2c2c2;
		font-size: 13px;
		white-space: nowrap;
	}

	button:hover:not(:disabled) {
		border-color: #9c9c9c;
		color: #efefef;
	}

	/* Picked is a filled pill with a bar under its word: not a colour alone. */
	button[aria-pressed='true'],
	button[aria-pressed='true']:hover:not(:disabled) {
		border-color: #efefef;
		background: #efefef;
		color: #0b0b0b;
	}

	button[aria-pressed='true']::after {
		content: '';
		position: absolute;
		right: 14px;
		bottom: 6px;
		left: 14px;
		height: 2px;
		border-radius: 1px;
		background: #0b0b0b;
	}

	button:disabled {
		border-style: dashed;
		border-color: #262626;
		color: #8a8a8a;
		cursor: not-allowed;
	}

	.recent button {
		height: 30px;
		padding: 0 12px;
		font-size: 12px;
	}

	.recent button[aria-pressed='true']::after {
		right: 12px;
		bottom: 4px;
		left: 12px;
	}

	.label,
	.hint,
	label {
		color: #9c9c9c;
		font-size: 12px;
	}

	.label {
		flex: none;
	}

	.hint {
		margin: 0;
	}

	/* The hint keeps its place, so the page doesn't jump between a month and a range. */
	.unseen {
		visibility: hidden;
	}

	.custom {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 8px 16px;
	}

	.custom .hint,
	.problem {
		flex-basis: 100%;
	}

	label {
		display: inline-flex;
		align-items: center;
		gap: 8px;
	}

	input {
		box-sizing: border-box;
		width: 128px;
		padding: 0 12px;
		border: 1px solid #333333;
		border-radius: 8px;
		color: #efefef;
	}

	input:focus-visible {
		outline: 2px solid #84b9f3;
		outline-offset: 1px;
	}

	input[aria-invalid='true'] {
		border-color: #d28e05;
	}

	.problem {
		margin: 0;
		color: #efefef;
		font-size: 12px;
	}

	.problem:empty {
		display: none;
	}
</style>
