<script context="module">
	// What a style, or the quotes round an address in one, would read as something else, and
	// the percent code an address may hold in its place.
	const CODES = {
		'"': '%22',
		"'": '%27',
		'<': '%3C',
		'>': '%3E',
		'\\': '%5C',
		'(': '%28',
		')': '%29',
		' ': '%20',
		'\t': '%09',
		'\n': '%0A',
		'\f': '%0C',
		'\r': '%0D'
	};

	const inAStyle = (address) =>
		address.replace(/["'<>\\() \t\n\f\r]/g, (character) => CODES[character]);

	// The first letter or digit of the first two words: "Night Ferry" is NF. A name with
	// neither gives its first character, and no name gives a question mark.
	const initialsOf = (name) => {
		const text = (name ?? '').trim();
		if (text === '' || text === '(no name)') return '?';
		const letters = text
			.split(/\s+/)
			.map((word) => word.match(/[\p{L}\p{N}]/u)?.[0])
			.filter(Boolean);
		return (letters.length ? letters.slice(0, 2).join('') : Array.from(text)[0]).toUpperCase();
	};

	// A muted colour that is always the same for the same ID.
	const tileOf = (id) => {
		let hash = 0;
		for (const character of id ?? '') hash = (hash * 31 + character.codePointAt(0)) % 360;
		return `hsl(${hash}, 28%, 28%)`;
	};
</script>

<script>
	// The cover of a song, an artist, an album or a playlist: a square that opens its album or
	// playlist on Spotify. The page's query takes linkKind, linkId and image from
	// `backtrack.covers`.
	//
	// The image is shown whole, with nothing over it (docs/data-sources.md). It is a
	// background laid over the item's initials, and not an image element: an address that is
	// missing, dead or slow draws nothing, so the initials are what shows, and no browser has
	// an image to mark as broken. A playlist's address stops working within a day, so for a
	// playlist that is the usual case.
	//
	// Svelte writes the name and the ID as text, whatever is in them.
	export let id = '';
	export let name = '';
	export let linkKind = null;
	export let linkId = null;
	export let image = null;
	export let size = 40;

	$: address = image ? inAStyle(image) : '';
	// Spotify's guidelines ask for corners of 4 px on small artwork and 8 px on large.
	$: box = `width: ${size}px; height: ${size}px; border-radius: ${size > 64 ? 8 : 4}px; font-size: ${Math.round(size * 0.36)}px; background-color: ${tileOf(id)}`;
</script>

{#if linkKind && linkId}
	<a
		class="cover"
		href="https://open.spotify.com/{linkKind}/{encodeURIComponent(linkId)}"
		target="_blank"
		rel="noopener noreferrer"
		title="Open on Spotify"
		aria-label="Cover of {name || 'an item with no name'}: open on Spotify"
		style={box}
	>
		<span class="initials" aria-hidden="true">{initialsOf(name)}</span>
		{#if address}
			<span class="image" style="background-image: url('{address}')"></span>
		{/if}
	</a>
{:else}
	<span class="cover" title="No cover" style={box}>
		<span class="initials" aria-hidden="true">{initialsOf(name)}</span>
	</span>
{/if}

<style>
	.cover {
		position: relative;
		display: grid;
		flex: none;
		place-items: center;
		overflow: hidden;
		text-decoration: none !important;
	}

	.cover:focus-visible {
		outline: 2px solid #84b9f3;
		outline-offset: 2px;
	}

	.initials {
		color: #efefef;
		font-weight: 600;
		line-height: 1;
	}

	/* "contain" fits the whole image in the square, so it is never cropped. */
	.image {
		position: absolute;
		inset: 0;
		background: center / contain no-repeat;
	}
</style>
