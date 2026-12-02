# Mission sources

Where to find roles at organisations with a mission, and how each source is read. Used by `/career:scout` (step 3) and `/career:market-sweep` (step 1b).

## Rules for every source

1. **A mission board gives leads, not verified roles.** Each lead links to the employer's own posting. Read that posting on the employer's board before the role counts, as for any other lead.
2. **Read robots.txt first, on the day.** If it disallows the path, do not read it. If robots.txt cannot be read, or the site answers with a bot check, do not read the site. With Python: `python3 scripts/mission_boards.py --robots <url>`.
3. **No sign-in and no way round a bot check.** No accounts, no saved cookies, no CAPTCHA solving, no changing the user agent to look like a browser, no retrying past a refusal.
4. **Never use a key or token found in a page's source.** Some boards load their data with a key embedded in the page. That key is the site's, not a public feed.
5. **Go slowly.** One request at a time, at least a second apart, or the site's `Crawl-delay` if it is longer.
6. **Say what was not read.** A source that refused, was disallowed or needed a browser goes in "What was not covered" (scout) or "Not Covered" (market sweep), with the reason, so the user can look by hand.
7. **If a source cannot be read, the user can.** Ask them to open it in their own browser and paste the rows, or save the page.

The robots.txt answers below were read on 2026-12-01. They change, so the check in rule 2 is what counts.

## Getro boards (Fast Forward and others)

Getro hosts job boards for networks: funders, accelerators and communities. Fast Forward's tech nonprofit board at `https://jobs.ffwd.org/jobs` is one. The adapter in `scripts/mission_boards.py` works for any of them: pass the board's host.

```bash
python3 scripts/mission_boards.py --getro jobs.ffwd.org --queries "backend,platform,data" --out leads.json
```

How to tell a board is Getro's: the page source has a `<script id="__NEXT_DATA__">` block whose `props.pageProps.network` holds an `id` and a `name`, and job links look like `/companies/<org>/jobs/<id>-<title>`.

Two ways in, tried in this order:

| Way | Pattern | Returns |
| --- | --- | --- |
| JSON search | `POST https://api.getro.com/api/v2/collections/<network id>/search/jobs` with body `{"hitsPerPage": 20, "page": 0, "filters": {"page": 0}, "query": "<words>"}` | `results.jobs` (20 per page, snake_case keys) and `results.count` |
| Board page | `GET https://<board host>/jobs?q=<words>` | The first 20 results, as JSON inside `__NEXT_DATA__` at `props.pageProps.initialState.jobs.found` (camelCase keys), with `jobs.total` |

The network id comes from the board page (`props.pageProps.network.id`), so the page is always read first.

**On 2026-12-01 `api.getro.com/robots.txt` disallowed everything (`Disallow: /`), so the JSON search is not used and the script reads the board page.** `jobs.ffwd.org/robots.txt` allowed the page with `Crawl-delay: 1`. The script checks both each run and takes the JSON search only if robots.txt allows it.

Limits of the page: it shows 20 results per search and its `page` parameter does nothing, so run several narrow searches (one per work type) rather than one broad one. The script reports "read 20 of N" for each search.

Each job carries: title, the organisation's name, topics and industry tags, work mode, locations, seniority, skills, pay when the employer published it, the date it was added, and `url`, the link to the employer's own posting. Getro reports `on_site` when a posting names no place; the script records that as `unknown`.

Without Python: open `https://<board host>/jobs?q=<words>` with whatever web reader you have and read the list. If the reader cannot run the page, ask the user to save the page from their browser and run `--getro-page saved.html --host <board host>`, or to paste the rows.

Being listed on Fast Forward's board is a fact worth recording ("Listed on Fast Forward's tech nonprofit board"). It is not proof that an organisation is a nonprofit: confirm that separately (see "Nonprofit status").

## B Corp directory (a company fact, not a job board)

B Lab's directory at `https://www.bcorporation.net/en-us/find-a-b-corp/` says whether a company is a certified B Corp. Use it to fill the `b_corp` fact for an employer already on the list. It lists no jobs.

- Search the directory for the company's name and open its profile page. Record `b_corp: yes` with "B Corp directory, read <date>: certified" only when the profile is the same company (check the website on the profile against the employer's).
- Not found is `no` with "not listed on <date>". A directory that would not load is `unknown`.
- A "B Corp" badge on the company's own site is a claim. The directory is the fact.
- A public benefit corporation is a legal form and is not the same thing as B Corp certification. Record which one the source says.
- robots.txt allowed the site and carried content signals (`search=yes, ai-train=no, use=reference`). Read one profile at a time to answer one question, and do not copy the directory.
- A plain fetch of the directory page on 2026-12-01 returned an empty shell: the search runs in the browser. Use a reader that runs the page, or ask the user to look the company up and say what the profile shows. If neither happens the answer is `unknown`, and the tag says so.

## Tech Jobs for Good

`https://www.techjobsforgood.com/jobs/` lists technical roles at nonprofits, public agencies and mission companies. No public feed is documented. The listing page is plain HTML, so any web reader works: the list shows title, organisation and location, each row links to a job page at `/jobs/<number>/`, and the job page links out to the employer's posting. robots.txt allowed everything. Narrow the list with the site's own search and filters rather than reading every page.

## Climatebase

`https://climatebase.org/jobs` lists climate roles. On 2026-12-01 the site answered automated requests, including the one for robots.txt, with a security check page. **Do not read it by script and do not try to get past the check.** Ask the user to search it in their own browser and paste the roles they like, and list Climatebase under what was not covered. Employers found this way are then read on their own boards as usual.

## 80,000 Hours

`https://jobs.80000hours.org/` lists roles the 80,000 Hours team has picked in the problem areas it writes about. robots.txt allowed everything. The board draws its list in the browser from a hosted search service, so a plain page fetch returns no jobs (checked 2026-12-01), and the search key in the page is the site's own (rule 4). Read it with a reader that runs the page; if you have none, ask the user to filter the board (problem area, role type, location) and paste the rows. Each row links to the employer's posting. Record the board's problem-area label as "listed under <area> on the 80,000 Hours board": it is the board's view, not a fact about the employer.

## Idealist

`https://www.idealist.org/en/jobs` lists jobs at nonprofits, mostly non-technical, so search with the work type (`?q=backend+engineer`) and the remote filter. robots.txt allowed the job pages and disallowed only its third-party sign-in path. The results are drawn in the browser from a hosted search service, so a plain page fetch returns no jobs (checked 2026-12-01), and the search key in the page is the site's own (rule 4). Read the public search results with a reader that runs the page, or ask the user to paste the rows. Applying or saving a job needs an account: do neither. Many listings are applied to through Idealist itself; look for the organisation's own careers page and read the role there when there is one, and say so when there is not.

## All Tech Is Human: Responsible Tech Job Board

`https://alltechishuman.org/responsible-tech-job-board` lists roles in responsible tech: trust and safety, AI governance, tech policy, privacy and public interest technology. It has filters for region, experience, field, type and salary.

There is no public feed. The page holds no jobs in its HTML: a script on the page loads them from a hosted table using an access key embedded in the page source. That key is the site's own. **Do not copy or call it** (rule 4). robots.txt allowed the page and disallowed `/api/`.

How to read it:

1. With a browser tool that runs the page without signing in, open the page, set the filters that match the search criteria (region and type for location, field for the kind of work, experience for level, salary for the pay floor), and read the rows as shown. Each row links to the employer's posting.
2. Without one, ask the user to open the page, set those filters and paste the rows.
3. If neither happens, list the board under what was not covered.

No fixture or adapter ships for this board because there is no stable public feed to record.

## Nonprofit status

Wanted as a fact for the mission tag. Sources, best first:

- The employer's own posting or About page saying it is a 501(c)(3) or a registered charity, with the link.
- A public register: the IRS Tax Exempt Organization Search in the US, or the country's charity register.
- Otherwise `unknown`. A mission-sounding name, a `.org` address or a listing on a mission board is not proof.

## What a mission tag may say

Facts only: what the organisation does (in its own words or the board's topic labels, with which), `nonprofit: yes / no / unknown`, `b_corp: yes / no / unknown`, where each was read, and which board listed it. No "impactful", "meaningful" or "great mission". If the user named a mission area, the tag says whether what the organisation does matches it, and on what words.
