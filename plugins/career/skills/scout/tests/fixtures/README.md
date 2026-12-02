# Fixtures

`getro_board_page.html` and `getro_api_search.json` have the shape of a live Getro board,
recorded on 2026-12-01: the page's `__NEXT_DATA__` block (camelCase keys) and the answer of
`POST api.getro.com/api/v2/collections/<id>/search/jobs` (snake_case keys). The field names
and nesting are as recorded. Every value (organisations, titles, links, ids, pay) was replaced
with a made-up one, so no real employer or posting is in this repository.

`open-to-work.txt` is a made-up post by a made-up person.
