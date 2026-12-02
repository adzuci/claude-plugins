# career plugin

Job search tools. Two skills:

## Skills

### `/career:market-sweep`

Runs a full job market intelligence sweep for a senior technical candidate, produces a structured report with tier-ranked role list, writes it to the vault, runs an automated recruiter review, and improves the report in-place. Optionally sets up a weekly scheduled agent to keep the report current.

Every role in an active tier is read on the employer's own hiring board (Greenhouse, Ashby, Lever, Workday), with its posted pay or "Pay not posted", whether the employer can hire in the candidate's state, and a "Not Covered" section listing boards that refused.

**Designed for:** Staff/Director/Principal-level engineering, data, and analytics candidates targeting remote US roles at $150k+.

### `/career:scout`

Finds three to five best-fit jobs for one person and the way in to each.

1. Walks you through exporting your LinkedIn connections (Settings & Privacy > Data privacy > Get a copy of your data > Connections). It never signs in or scrapes for you.
2. Collects the candidate's profile links, location, pay floor and target titles.
3. Reads postings on employers' own hiring boards and checks pay transparency and whether the employer can hire in the candidate's state.
4. Matches referral paths against your `Connections.csv`, as name, title and employer only.
5. Writes one private page: a Claude artifact where one is available, otherwise a single self-contained HTML file.

`/career:scout apollo` adds one step: it shows how many referral contacts it could confirm with Apollo, asks for an explicit yes, and spends at most 5 credits per run. It never reveals or stores emails or phone numbers.

Privacy: professional facts only, no contact details on the page, and nothing is sent, applied to or posted.

The skill is plain Markdown steps with standard-library Python helpers, so it runs in Claude Code, Claude.ai and Codex. Without Python, each step says how to do the same thing by hand.

| File | Purpose |
| --- | --- |
| `skills/scout/scripts/ats_scan.py` | Read Greenhouse, Ashby, Lever and Workday boards; record what did not answer |
| `skills/scout/scripts/match_connections.py` | Match `Connections.csv` to employers; leaves the email and URL columns behind |
| `skills/scout/scripts/build_page.py` | Build the single-file page; refuses emails and phone numbers |
| `skills/scout/scripts/check_page.py` | Score a page against the 20 checks in `skills/scout/evals/README.md` |

## Install

```
claude plugin marketplace add adzuci/claude-plugins
claude plugin install career@adzuci-plugins
```

Then run `/career:market-sweep` or `/career:scout` and answer the setup questions.

## Tests and evals

```bash
python -m pytest plugins/career -q
```

The eval plan, checks and pass rules are in `skills/scout/evals/README.md`; behaviour cases are in `skills/scout/evals/cases/`.
