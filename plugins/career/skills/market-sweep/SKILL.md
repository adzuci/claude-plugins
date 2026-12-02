---
name: market-sweep
description: Run a job market intelligence sweep for a senior technical candidate, produce a tier-ranked report in the vault, run an automated recruiter review, improve the report in-place, and optionally set up weekly automation.
---

# Market Sweep

Produces a structured job market intelligence report for a senior technical candidate targeting remote US roles. Writes the report to a vault, runs an automated recruiter review pass, improves the report in-place, and offers to schedule weekly repeats.

**Designed for:** Staff/Director/Principal-level engineering, data, and analytics candidates targeting remote US roles at $150k+. Generalizes to other disciplines via the criteria step.

If Auto mode is not active, suggest the user enable it with `/auto` before proceeding — the skill runs several sequential research and write operations.

---

## Step 0: Load or Collect Criteria (Gate)

Check the vault for a criteria file at `<vault>/career/search-criteria.md`. If it exists, read it and display a summary — ask the user to confirm it's current or update it. If it does not exist, ask the user for:

1. **Role types** — list of target titles (e.g., "Analytics Engineering Manager, Director of Analytics, Head of Data/Analytics, Principal Analytics Engineer")
2. **Location** — default "Remote US only"
3. **Compensation floor** — default "$150,000+ base"
4. **Stack keywords** — tools to prioritize in role matching (e.g., "dbt, Snowflake, Databricks, SQL, Python")
5. **Seniority** — title-level signals (e.g., "Manager, Director, Head, Principal, Staff, Lead")
6. **Priority filter** — any company type to weight highest (e.g., "Women-led companies: CEO/Co-founder/significant exec")
7. **Domain bonus** — industries or verticals that are a bonus fit (e.g., "B2B SaaS, Healthcare/Life Sciences, Data Platforms")
8. **Exclude** — hard filters to apply (e.g., "crypto/web3, junior/intern, on-site only, security clearance")
9. **Home state** — the US state the candidate lives in. "Remote US" postings often exclude some states, so Step 1f checks this one.
10. **Preferences** — five things, each saved with the words it came from:
    - **Mission and values** — fields the candidate wants to work on, whether a nonprofit or a B Corp matters, what they value in a team, and whether mission is ranked first
    - **Type of work** — backend, frontend, full-stack, platform, data and so on, and which are not wanted
    - **Must avoid** — industries or conditions that rule a role out
    - **Location order** — remote, hybrid and office in the candidate's order; ask, do not assume remote first
    - **Stack and learnable gaps** — what they work in now, and what they could learn on the job

**Preferences from pasted text.** The user may paste an "open to work" post, a bio or an About section instead of answering item 10. Work from the pasted text only. Never open a post or profile behind a sign-in: the user pastes it. If Python is available, `skills/scout/scripts/preferences.py post.txt --criteria <vault>/career/search-criteria.md` writes a first pass; read the text yourself as well. Each preference is saved with the sentence it came from, copied exactly. What the text does not say is asked, never assumed. Show the section to the user and get a yes before the sweep.

Save confirmed criteria to `<vault>/career/search-criteria.md` for reuse in future sweeps.

---

## Step 1: Research Sweep

Using web search, research the current job market for the candidate's criteria. The report is **market intelligence**, not a job board dump. Cover:

### 1a. Market Conditions
- Current macro hiring signals for the target role level (up/down vs. prior quarter)
- Any major layoffs or hiring surges in the target domain
- Volume indicators (e.g., total active remote listings on Glassdoor for target titles)
- What the market conditions mean specifically for a candidate at this level

### 1b. Priority Companies
Research companies matching the priority filter (e.g., women-led) with confirmed active roles:
- Verify CEO/founder identity for any "women-led" claim before including
- Search each company's careers page for active openings, not just aggregator listings
- Note whether the role is confirmed Remote US or has eligibility uncertainty

When the preferences name a mission, a nonprofit or a B Corp, collect leads from mission job boards as well: Getro boards such as Fast Forward's tech nonprofit board, Tech Jobs for Good, Climatebase, 80,000 Hours, Idealist and All Tech Is Human's Responsible Tech Job Board. `skills/scout/references/mission-sources.md` says how each is read, and `skills/scout/scripts/mission_boards.py --getro <board host>` reads any Getro board. Read each site's robots.txt first and obey it; no sign-in, and a CAPTCHA or security check means stop and list the source under Not Covered. A mission board gives leads: every role still goes through Step 1f. For each employer kept, record what it does, nonprofit yes / no / unknown, and B Corp yes / no / unknown (from the B Corp directory, not the company's own badge), with where each was read.

### 1c. Additional Strong Matches
Search beyond the priority filter for roles meeting comp and stack criteria at well-funded, stable companies.

### 1d. Stack & Market Trends
- What tools are appearing in senior JDs right now
- Any tool shifts (rising/falling) vs. prior period
- What differentiated expertise looks like at the director/staff level

### 1e. Compensation Intelligence
- Role-level comp benchmarks for target titles (sourced from Levels.fyi, Built In, Glassdoor)
- Any comp compression or expansion signals
- Negotiation considerations (location calibration, sign-on trends, equity changes)

### 1f. Verify Every Role on the Employer's Own Hiring Board
A role goes in an active tier only after it has been read on the employer's own hiring board on the day of the sweep. Aggregators and search results are leads, not proof: they keep closed roles and tag remote jobs with a city.

Most employers publish their board as a public feed. The posting links on the careers page show which system is in use:

| System | Public feed |
| --- | --- |
| Greenhouse | `https://boards-api.greenhouse.io/v1/boards/<id>/jobs?content=true&pay_transparency=true` |
| Ashby | `https://api.ashbyhq.com/posting-api/job-board/<id>?includeCompensation=true` |
| Lever | `https://api.lever.co/v0/postings/<id>?mode=json` |
| Workday | `https://<tenant>.wd<N>.myworkdayjobs.com/wday/cxs/<tenant>/<site>/jobs` (POST search; many tenants refuse) |

For each role, record from the posting itself:
- **Link and first-posted date.** Flag anything older than about four months as "confirm it is still being filled".
- **Pay transparency.** Take pay from the posting's pay field (Greenhouse `pay_input_ranges`, Ashby `compensation`, Lever `salaryRange`) or a range written in the text. Several ranges usually mean location tiers: give the span and say so. If there is none, write "Pay not posted". Benchmarks from Step 1e never stand in for a role's own posted pay.
- **Home-state eligibility.** `yes` if the role sits in the candidate's state, the posting or careers page lists the state, or the employer says it hires in every US state. `no` if the posting lists states and this one is missing. Otherwise `unknown`: "Remote, US" alone is unknown. Ignore legal notices that happen to name a state.

Keep a list of everything that could not be read: boards that refused or returned nothing (Workday tenants often do), careers pages that would not load, and employers whose system was not identified. It goes in the report's "Not Covered" section so the reader knows where to look by hand.

The `/career:scout` skill ships a script that does this scan (`skills/scout/scripts/ats_scan.py`); use it if Python is available.

### 1g. Tag Every Role Against the Preferences
Give each verified role one tag per criterion. Do not fold them into one score.

- **Mission** — facts only: what the organisation does, nonprofit yes / no / unknown, B Corp yes / no / unknown, and whether that matches a field the candidate named. No praise words.
- **Work type** — match, mixed or ruled out, from the title and from what the posting text spends its words on. A general title over mostly frontend work is frontend work.
- **Values** — the candidate's values the posting speaks to, with the sentence, or "not stated".
- **Location** — remote, hybrid or office, and its place in the candidate's order.
- **Stack** — tools the candidate has, and learnable gaps the posting asks for.

Roles the candidate ruled out go to "Excluded" with the reason. Within each tier, order by mission first when the candidate said mission matters most (then work type, location, stack, values); otherwise by work type first. State the order in the report and quote the sentence that set it. `skills/scout/scripts/score_roles.py` does the tagging and ordering if Python is available.

---

## Step 2: Write First Draft

Write a structured Markdown report to:
```
<vault>/reports/job-market-YYYY-MM-DD.md
```
Use today's date. Create the `reports/` directory if it does not exist.

**Required report structure:**

```markdown
# Job Market Intelligence Report
**Search Date:** [today]
**Prepared for:** [candidate name]
**Revision:** v1 — first draft

---
## Criteria Summary
[table of search criteria]

---
## Market Conditions ([Month Year])
[market analysis]

---
## Priority Companies Actively Hiring
[per company: CEO/leader name and verification, active role found or "no current opening", remote eligibility note, stack fit note]

---
## Curated Role List

[Every role line carries: link to the posting on the employer's own board, date read, posted pay or "Pay not posted", home-state eligibility (yes / no / unknown), and the five tags from Step 1g (mission, work type, values, location, stack). State once, above the tiers, the order roles are ranked in and why.]

### Tier 1: [Priority filter] + Confirmed Active + $[floor]+
[Only roles with confirmed active openings go here. Mark any with unknown home-state eligibility as "Conditional — verify before applying."]

### Tier 2: Strong Comp + Good Fit
[Confirmed active roles at strong companies that do not meet the priority filter]

### Tier 3: Monitor
[No confirmed role yet but high potential — set job alert, networking entry point. Include "Watch for:" entries here, NOT in Tier 1.]

### Excluded from Active List (Criteria Mismatch)
[Any role researched but excluded, with one-line reason]

---
## Not Covered
[Boards that refused or did not answer (name each, e.g. Workday tenants), mission boards and directories that robots.txt disallowed or that answered with a bot check, careers pages that would not load, and employers whose hiring system was not identified. Say how many boards were tried and how many answered.]

---
## Company Vitals (Tier 1)
[headcount, last funding round, ATS, approx time-to-offer for each Tier 1 company]

---
## Who to Reach at Tier 1 Companies
[per company: how to identify the hiring manager or internal recruiter, warm outreach approach]

---
## Stack & Market Trends
[tech stack signals, emerging tools in JDs, differentiation opportunities]

---
## Compensation Intelligence
[role-level benchmark table, active posting data points, comp trend signals]

---
## Application Strategy
1. [Specific positioning advice for this candidate's profile]
2. [Sequenced application order with timing rationale]
3. [Networking tactics specific to the companies found]
4. [Company-specific interview process notes]
5. [Negotiation considerations]

---
## How to Run This Report Weekly
[Instructions for using /schedule to set up a weekly sweep that writes dated reports to <vault>/reports/ — reference the /schedule skill]

---
## About This Report
*Generated by /career:market-sweep — [date]. Criteria: [one-line summary].*

**Sources consulted:**
[list all URLs used]
```

**Quality gates before writing:**
- Every Tier 1 entry must have a confirmed active opening (not "Watch for:"), read on the employer's own hiring board on the day of the sweep
- Every role in an active tier shows posted pay or "Pay not posted" — never a benchmark in place of the posting's own figure
- No role whose home-state eligibility is `no` appears in an active tier; `unknown` is marked Conditional
- The Not Covered section is present, even when it only says every board answered
- Every role in an active tier has a tag for mission, work type, values, location and stack; there is no combined score
- Every mission tag is factual and sourced: what the organisation does, nonprofit yes / no / unknown, B Corp yes / no / unknown
- No role of a work type, location or field the candidate ruled out appears in an active tier
- Every preference in the criteria file has the words it came from next to it
- Every "women-led" or priority filter claim must have the leader's name and role verified
- No role may appear in an active tier AND be excluded by a hard filter (e.g., not Remote US)
- Any claim about a named industry initiative must be verifiable — do not include unverifiable branded names

---

## Step 3: Recruiter Review

After the first draft is written, run an automated recruiter review by spawning a sub-agent with this prompt (adapt as needed):

> "You are a senior technical recruiter with 10+ years placing [target role type] talent at [target industries]. Read the job market report at `<vault>/reports/job-market-YYYY-MM-DD.md`. Review it for: (1) Tier contamination — Tier 1 entries that are unconfirmed or ineligible, (2) factual errors in company descriptions or leader verification, including any nonprofit or B Corp claim with no source, (3) roles that fail hard filters but slipped through, (4) roles with no employer-board link, no pay line, or no home-state eligibility answer, (5) missing intelligence a recruiter would always check (Glassdoor ratings, funding stage, time-to-offer, named contacts), (6) missing companies worth adding. Write your review to `<vault>/reports/recruiter-review-YYYY-MM-DD.md` using this structure: Overall Assessment, What Works, Issues to Fix (numbered), Missing Intelligence, Recommended Additions, Line-Level Edits."

Wait for the review agent to complete.

---

## Step 4: Apply Improvements

Read both the original report and the recruiter review. Apply all Issues to Fix and Recommended Additions to the original report. Mark the report as **Revision v2** in the header.

Key improvement priorities (in order):
1. Fix any Tier contamination (move unconfirmed "Watch for:" entries to Tier 3)
2. Fix any criteria-mismatch entries in active tiers (move to Excluded section)
3. Fix any factual errors in company descriptions
4. Add Company Vitals table if missing
5. Add Who to Reach section if missing
6. Add any missing companies identified in the review
7. Improve Application Strategy with sequencing and company-specific prep notes

Overwrite the original file in-place (do not create a new file). Update the revision line from v1 to v2.

---

## Step 5: Commit to Vault

```bash
git -C <vault> add reports/
git -C <vault> commit -m "feat: add job market intelligence report [date] (v2 with recruiter review)"
git -C <vault> push
```

---

## Step 6: Offer Weekly Schedule (Gate)

Present the user with the option to set up weekly automation:

> The report is complete. To run this sweep automatically every Sunday night and accumulate a time-series of market intelligence in your vault, use `/schedule` to create a weekly agent routine.
>
> **Suggested schedule:** `0 20 * * 0` (Sundays at 8pm PT)
> **Output:** `<vault>/reports/job-market-YYYY-MM-DD.md` (each week a new dated file)
> **Weekly prompt focus:** What changed vs. last week — new openings at priority companies, status changes, new women-led companies, comp signals.
>
> Run `/schedule` now to configure it, or skip and run `/career:market-sweep` manually whenever you want a fresh sweep.

---

## Idempotency

Re-running is safe:
- If `search-criteria.md` exists, it is read (not overwritten) unless the user explicitly updates it
- Report files are dated — each run creates a new file; existing reports are never overwritten
- The recruiter review file is also dated and is created fresh each run
- The git commit uses the dated filename so re-running on the same day appends nothing unexpected
