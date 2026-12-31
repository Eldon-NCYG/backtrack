// The rules of the period filter, with no Svelte in them, so node alone can test them: how an
// address is read, what a click does to the period picked, and what is kept for the visit.
//
// A choice is one of
//   { kind: 'year', year: '2025' }
//   { kind: 'months', first: '2025-01', last: '2025-06' }      one month has both the same
//   { kind: '7d' }, { kind: '30d' }, { kind: '12m' }, { kind: 'all' }
//   { kind: 'custom', from: '2025-11', to: '2026-02' }         either may be empty
//
// `held` is the months the warehouse holds, oldest first, each { month, first_day, last_day }
// as text. Days and months are only ever compared as text here. No day is worked out, and
// the browser's clock is never read.

const YEAR = '[0-9]{4}';
const MONTH = `${YEAR}-(?:0[1-9]|1[0-2])`;
const DAY = `${MONTH}-(?:0[1-9]|[12][0-9]|3[01])`;
const A_YEAR = new RegExp(`^${YEAR}$`);
const A_MONTH = new RegExp(`^${MONTH}$`);
const A_RANGE = new RegExp(`^(${MONTH})_(${MONTH})$`);
const A_BOX = new RegExp(`^(?:${YEAR}|${MONTH}|${DAY})?$`);

export const RECENT = [
	{ kind: '7d', label: 'Last 7 days' },
	{ kind: '30d', label: 'Last 30 days' },
	{ kind: '12m', label: 'Last 12 months' }
];
const WITH_NO_DAYS = ['all', ...RECENT.map((recent) => recent.kind)];

export const MONTH_NAMES = [
	'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'
].map((label, i) => ({ label, number: String(i + 1).padStart(2, '0') }));

/** The choice an address's parameters ask for, or null when they are none of the exact forms. */
export function readAddress(params) {
	const text = params.get('period') ?? '';
	if (WITH_NO_DAYS.includes(text)) return { kind: text };
	if (A_YEAR.test(text)) return { kind: 'year', year: text };
	if (A_MONTH.test(text)) return { kind: 'months', first: text, last: text };
	const range = text.match(A_RANGE);
	if (range) {
		const [, first, last] = range;
		// Two different months of one year, the earlier one first.
		if (first.slice(0, 4) === last.slice(0, 4) && first < last) {
			return { kind: 'months', first, last };
		}
	}
	if (text === 'custom') {
		const from = params.get('from') ?? '';
		const to = params.get('to') ?? '';
		if (A_BOX.test(from) && A_BOX.test(to) && !isReversed(from, to)) {
			return { kind: 'custom', from, to };
		}
	}
	return null;
}

/**
 * A choice as the address holds it, without the "?". The pages' queries read this same text,
 * so it holds digits, letters and = & _ - only.
 */
export function stampOf(choice) {
	switch (choice?.kind) {
		case undefined:
			return '';
		case 'year':
			return `period=${choice.year}`;
		case 'months':
			return choice.first === choice.last
				? `period=${choice.first}`
				: `period=${choice.first}_${choice.last}`;
		case 'custom':
			return `period=custom&from=${choice.from}&to=${choice.to}`;
		default:
			return `period=${choice.kind}`;
	}
}

/**
 * The choice the open page's address holds. `page` is SvelteKit's page store. A click writes
 * the address with no move to another page (`replaceState`), and then the store's `url` is
 * still the one the page was opened by: the click's own text is in its `state`, which comes
 * back with Back. Call it in the browser only: SvelteKit stops a build that reads an
 * address's parameters.
 */
export const choiceAt = ({ url, state }) =>
	readAddress(
		typeof state?.period === 'string' ? new URLSearchParams(state.period) : url.searchParams
	);

/**
 * The one text of an address that may reach a query: a period in one of the exact forms, or
 * nothing. It is written out again from what was read, never copied.
 */
export const stampAt = (page) => stampOf(choiceAt(page));

/** The month the pages open on: the month of the last day held. */
const current = (held) => {
	const { month } = held[held.length - 1];
	return { kind: 'months', first: month, last: month };
};

const monthsIn = (held, first, last) =>
	held.filter(({ month }) => month >= first && month <= last);

const isReversed = (from, to) => to !== '' && from > `${to}~`;

/** Whether a held day is in a custom range. '~' sorts after every digit and hyphen. */
const holdsCustom = ({ from, to }, held) =>
	held.some(({ first_day, last_day }) => {
		const start = from > first_day ? from : first_day;
		const end = to === '' || `${to}~` > last_day ? last_day : `${to}~`;
		return start <= end;
	});

/**
 * The choice as the pages show it, which is what their `period` query works out too: months
 * not held are cut from a range, and a period with no day held is the current month.
 */
export function resolve(choice, held) {
	if (!held.length) return null;
	switch (choice?.kind) {
		case undefined:
			return current(held);
		case 'year':
			return held.some(({ month }) => month.startsWith(choice.year)) ? choice : current(held);
		case 'months': {
			const months = monthsIn(held, choice.first, choice.last);
			if (!months.length) return current(held);
			return { kind: 'months', first: months[0].month, last: months[months.length - 1].month };
		}
		case 'custom':
			return holdsCustom(choice, held) ? choice : current(held);
		default:
			return choice;
	}
}

/** The years held, newest first. */
export const yearsOf = (held) =>
	[...new Set(held.map(({ month }) => month.slice(0, 4)))].reverse();

/** The year a choice is in, or null when it is not a year or months of one. */
export const yearOf = (choice) =>
	choice?.kind === 'year' ? choice.year : choice?.kind === 'months' ? choice.first.slice(0, 4) : null;

export const isOneMonth = (choice) => choice?.kind === 'months' && choice.first === choice.last;

/** What a click on a month does: `month` is "2025-06". */
export function clickMonth(choice, month, held) {
	if (!held.some((one) => one.month === month)) return choice;
	if (isOneMonth(choice) && choice.first.slice(0, 4) === month.slice(0, 4)) {
		const [first, last] = [choice.first, month].sort();
		return { kind: 'months', first, last };
	}
	return { kind: 'months', first: month, last: month };
}

/** What a click on a year does: months stay picked, cut to those the new year holds. */
export function clickYear(choice, year, held) {
	if (yearOf(choice) === year) return choice;
	if (choice?.kind === 'months') {
		const months = monthsIn(held, year + choice.first.slice(4), year + choice.last.slice(4));
		if (months.length) {
			return { kind: 'months', first: months[0].month, last: months[months.length - 1].month };
		}
	}
	return { kind: 'year', year };
}

/** What is wrong with the two boxes of a custom range, or '' when they can be shown. */
export function customProblem(from, to, held) {
	for (const text of [from, to]) {
		if (!A_BOX.test(text)) return `"${text}" is not a day, a month or a year.`;
	}
	if (isReversed(from, to)) return 'The first day is after the last.';
	if (!holdsCustom({ from, to }, held)) return 'The data holds no day in that range.';
	return '';
}

// The last period of this visit, for the way back from a page that has none in its address.
// The browser tab's own memory, gone when the tab is closed. What is read back is checked by
// the same patterns as an address. A browser that refuses the memory only loses this.
const KEPT_AS = 'backtrack-period';

export function remember(stamp, storage = () => sessionStorage) {
	try {
		storage().setItem(KEPT_AS, stamp);
	} catch {
		// nothing is kept
	}
}

export function recall(storage = () => sessionStorage) {
	try {
		return stampOf(readAddress(new URLSearchParams(storage().getItem(KEPT_AS) ?? '')));
	} catch {
		return '';
	}
}
