// Which artist, song or playlist a detail page's address asks for, with no Svelte in it, so node
// alone can test it.

/**
 * The one text of an address that may reach a detail page's queries: "id=" and the ID, which is
 * nothing when the address names no item. `page` is SvelteKit's page store. Call it in the
 * browser only: SvelteKit stops a build that reads an address's parameters.
 *
 * Two characters of the ID are changed on the way in. A single quote is doubled, so it can't end
 * the text it is put in. A NUL is read as a space: the browser's DuckDB can't take one inside a
 * query, and no ID has either, so such an address is "not found" like any unknown ID.
 */
export const idAt = ({ url }) =>
	'id=' +
	(url.searchParams.get('id') ?? '')
		.replaceAll("'", "''")
		.replaceAll(String.fromCharCode(0), ' ');
