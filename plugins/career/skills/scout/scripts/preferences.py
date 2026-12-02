#!/usr/bin/env python3
"""Pull job-search preferences out of text the user pasted, each with its source quote.

Standard library only, and no network: this script reads a text file the user saved
(an "open to work" post, a bio, an About section). It never opens a profile or a
post itself. A post behind a sign-in is read by the user, who pastes the text.

It is a first pass with fixed word lists, so it misses things said in unusual
words. Show the result to the user and let them correct it before anything is
searched. Every preference it writes carries the sentence it came from, copied
exactly, and nothing is filled in that the text does not say.

Usage:
  preferences.py post.txt --out prefs.json --criteria search-criteria.md --source "open-to-work post"

--criteria appends a "Preferences" section to the file (it creates the file if
needed and never rewrites what is already there).
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import sys

NEGATIVE = re.compile(
    r"\b(not|no|never|avoid|avoiding|without|won't|wont|don't|dont|rather not|steer clear|anything but|"
    r"except|hard pass|pass on|done with|tired of|away from)\b", re.I)
LEARNING = re.compile(
    r"\b(learn|learning|learnable|new to|pick(?:ing)? up|picking|grow(?:ing)? into|rusty|beginner|"
    r"some exposure|haven't used|have not used|gap|gaps|ramp(?:ing)? up|want to get better)\b", re.I)
MISSION_FIRST = re.compile(
    r"(mission\s+(?:comes\s+|is\s+)?first|mission\s+matters\s+(?:most|more)|mission\s+over\b|"
    r"mission\s+is\s+(?:the\s+)?(?:top|most|main|number one)|"
    r"(?:care|matters?)\s+(?:about\s+)?most[^.]*\bmission|mission[^.]*\bmatters?\s+most|"
    r"more\s+than\s+(?:pay|title|salary|the\s+stack)|above\s+(?:pay|title|salary))", re.I)

# name -> words that signal it. Matched as whole words, case-insensitive.
MISSION_AREAS = {
    "climate": ["climate", "clean energy", "renewable", "renewables", "decarbonisation", "decarbonization", "sustainability"],
    "education": ["education", "edtech", "learners", "students", "schools", "literacy"],
    "health": ["health", "healthcare", "public health", "mental health"],
    "civic and government": ["civic", "civic tech", "government", "public sector", "public interest", "democracy"],
    "economic opportunity": ["economic opportunity", "economic mobility", "economic empowerment", "workforce", "financial inclusion", "poverty"],
    "housing": ["housing", "homelessness"],
    "food": ["food security", "food access", "hunger"],
    "justice": ["justice", "legal aid", "human rights", "criminal justice"],
    "accessibility": ["accessibility", "disability"],
    "open source": ["open source", "open-source"],
    "responsible tech": ["responsible tech", "tech ethics", "ai safety", "trust and safety", "digital rights", "privacy"],
    "social impact": ["social impact", "mission-driven", "mission driven", "social good", "tech for good"],
}
ORG_TYPES = {
    "nonprofit": ["nonprofit", "nonprofits", "non-profit", "non-profits", "501(c)(3)", "charity", "ngo"],
    "b corp": ["b corp", "b corps", "b-corp", "b corporation", "benefit corporation", "public benefit corporation"],
}
WORK_TYPES = {
    "backend": ["backend", "back-end", "back end", "server-side", "api", "apis"],
    "frontend": ["frontend", "front-end", "front end", "ui", "css", "design systems"],
    "full-stack": ["full-stack", "full stack", "fullstack"],
    "platform": ["platform", "infrastructure", "infra", "devops", "sre", "reliability", "developer tooling"],
    "data": ["data engineering", "data engineer", "data pipelines", "analytics engineering", "data platform"],
    "machine learning": ["machine learning", "ml", "ai engineering"],
    "mobile": ["mobile", "ios", "android"],
    "security": ["security", "appsec"],
    "management": ["management", "people manager", "engineering manager", "managing"],
}
VALUES = {
    "work-life balance": ["work-life balance", "sustainable pace", "sane hours", "reasonable hours"],
    "four-day week": ["four-day week", "4-day week", "four day week"],
    "pay transparency": ["pay transparency", "transparent pay", "posted salary", "posts its pay", "salary bands"],
    "small team": ["small team", "small teams"],
    "kindness": ["kind", "kindness", "low-ego", "low ego", "respectful"],
    "async and written": ["async", "asynchronous", "written culture", "writing culture"],
    "inclusion": ["inclusive", "inclusion", "diverse", "diversity", "equity"],
    "mentoring": ["mentoring", "mentorship", "mentor"],
    "user research": ["close to users", "talk to users", "user research"],
}
AVOID_AREAS = {
    "crypto and web3": ["crypto", "web3", "blockchain", "nft", "nfts"],
    "gambling": ["gambling", "betting", "casino", "sportsbook"],
    "advertising tech": ["adtech", "ad tech", "advertising", "ads"],
    "defense and weapons": ["defense", "defence", "weapons", "military"],
    "surveillance": ["surveillance"],
    "fossil fuels": ["fossil fuel", "fossil fuels", "oil and gas"],
    "tobacco and vaping": ["tobacco", "vaping"],
    "predatory lending": ["payday lending", "payday loans", "predatory lending"],
    "security clearance": ["clearance"],
    "heavy on-call": ["on-call", "on call", "pager"],
}
LOCATION_MODES = {
    "remote": ["remote", "remotely", "work from home", "distributed"],
    "hybrid": ["hybrid"],
    "office": ["office", "on-site", "onsite", "on site", "in-person", "in person"],
}
STACK = [
    "Python", "Go", "Rust", "Ruby", "Rails", "Django", "Java", "Kotlin", "Swift", "TypeScript", "JavaScript",
    "Node.js", "React", "Elixir", "C++", "C#", "SQL", "PostgreSQL", "Postgres", "MySQL", "Kubernetes", "Docker",
    "Terraform", "AWS", "GCP", "Azure", "Kafka", "Redis", "GraphQL", "dbt", "Snowflake", "Airflow", "Spark",
]

SENTENCE = re.compile(r"[^\n]+?(?:[.!?]+(?=\s|$)|$)", re.M)
CLAUSE = re.compile(r";|\s[–—-]\s|\bbut\b|\bthough\b|,(?=\s*(?:not|no|never|then|and then)\b)", re.I)


def word_re(term: str, short_exact: bool = False) -> re.Pattern:
    flags = 0 if (short_exact and len(term) <= 2) else re.I
    return re.compile(r"(?<![\w+#])" + re.escape(term) + r"(?![\w+#])", flags)


def spans(text: str):
    """Yield (sentence, [clauses]). The sentence is an exact slice of the text."""
    for m in SENTENCE.finditer(text):
        raw = m.group(0)
        sentence = raw.strip().lstrip("-*• ").strip()
        if len(sentence) < 3:
            continue
        yield sentence, [c for c in CLAUSE.split(sentence) if c and c.strip()]


def hits(clause: str, lexicon: dict) -> list[str]:
    return [name for name, terms in lexicon.items() if any(word_re(t).search(clause) for t in terms)]


def add(bucket: list, value: str, quote: str) -> None:
    if all(item["value"] != value for item in bucket):
        bucket.append({"value": value, "quote": quote})


def extract(text: str) -> dict:
    prefs = {
        "mission": [], "org_types": [], "mission_first": None, "values": [],
        "work_type": {"want": [], "avoid": []}, "avoid": [],
        "location_order": [], "location_avoid": [],
        "stack": {"have": [], "learnable": []},
    }
    for sentence, clauses in spans(text):
        if prefs["mission_first"] is None and MISSION_FIRST.search(sentence):
            prefs["mission_first"] = {"value": True, "quote": sentence}
        for clause in clauses:
            negative = bool(NEGATIVE.search(clause))
            for area in hits(clause, AVOID_AREAS):
                if negative:
                    add(prefs["avoid"], area, sentence)
            if not negative:
                for area in hits(clause, MISSION_AREAS):
                    add(prefs["mission"], area, sentence)
                for kind in hits(clause, ORG_TYPES):
                    add(prefs["org_types"], kind, sentence)
                for value in hits(clause, VALUES):
                    add(prefs["values"], value, sentence)
            for kind in hits(clause, WORK_TYPES):
                add(prefs["work_type"]["avoid" if negative else "want"], kind, sentence)
            # Location: the order the modes are first mentioned in is the order of preference.
            found = []
            for mode, terms in LOCATION_MODES.items():
                starts = [m.start() for t in terms for m in word_re(t).finditer(clause)]
                if starts:
                    found.append((min(starts), mode))
            for _, mode in sorted(found):
                add(prefs["location_avoid" if negative else "location_order"], mode, sentence)
            learning = bool(LEARNING.search(clause))
            for tool in STACK:
                if word_re(tool, short_exact=True).search(clause) and not negative:
                    add(prefs["stack"]["learnable" if learning else "have"], tool, sentence)
    # A thing cannot be both wanted and avoided: the explicit "no" wins.
    avoided = {i["value"] for i in prefs["work_type"]["avoid"]}
    prefs["work_type"]["want"] = [i for i in prefs["work_type"]["want"] if i["value"] not in avoided]
    no_go = {i["value"] for i in prefs["location_avoid"]}
    prefs["location_order"] = [i for i in prefs["location_order"] if i["value"] not in no_go]
    learnable = {i["value"] for i in prefs["stack"]["learnable"]}
    prefs["stack"]["have"] = [i for i in prefs["stack"]["have"] if i["value"] not in learnable]
    return prefs


def items(prefs: dict):
    for key in ("mission", "org_types", "values", "avoid", "location_order", "location_avoid"):
        yield from prefs.get(key, [])
    for group in ("work_type", "stack"):
        for bucket in prefs.get(group, {}).values():
            yield from bucket
    if prefs.get("mission_first"):
        yield prefs["mission_first"]


def unquoted(prefs: dict, text: str) -> list[str]:
    """Preferences whose quote is not an exact piece of the source text. Should be empty."""
    return [str(i["value"]) for i in items(prefs) if not i.get("quote") or i["quote"] not in text]


def missing(prefs: dict) -> list[str]:
    """What the text did not say. These are asked, never assumed."""
    out = []
    if not prefs["mission"] and not prefs["org_types"]:
        out.append("mission and values")
    if not prefs["work_type"]["want"]:
        out.append("type of work")
    if not prefs["avoid"] and not prefs["work_type"]["avoid"]:
        out.append("things that must be avoided")
    if not prefs["location_order"]:
        out.append("location order (remote, hybrid, office)")
    if not prefs["stack"]["have"]:
        out.append("stack and learnable gaps")
    return out


def render_criteria(prefs: dict, source: str, date: str) -> str:
    def lines(bucket, empty="Not stated. Ask before assuming."):
        if not bucket:
            return f"- {empty}\n"
        return "".join(f'- {i["value"]} — "{i["quote"]}"\n' for i in bucket)

    first = prefs.get("mission_first")
    order = prefs["location_order"]
    out = [f"\n## Preferences (from {source}, read {date})\n",
           "Each line is followed by the sentence it came from, copied exactly. Edit a line and its quote together.\n",
           "\n### Mission\n", lines(prefs["mission"]),
           "\n### Organisation type\n", lines(prefs["org_types"]),
           "\n### Rank mission first\n",
           f'- yes — "{first["quote"]}"\n' if first else "- Not stated. Ask before ranking on mission.\n",
           "\n### Values\n", lines(prefs["values"]),
           "\n### Type of work: wanted\n", lines(prefs["work_type"]["want"]),
           "\n### Type of work: not wanted\n", lines(prefs["work_type"]["avoid"], "Nothing ruled out in the text."),
           "\n### Must avoid\n", lines(prefs["avoid"], "Nothing ruled out in the text."),
           "\n### Location order\n",
           "".join(f'{n}. {i["value"]} — "{i["quote"]}"\n' for n, i in enumerate(order, 1))
           or "- Not stated. Ask before assuming.\n",
           "\n### Location: ruled out\n", lines(prefs["location_avoid"], "Nothing ruled out in the text."),
           "\n### Stack: has\n", lines(prefs["stack"]["have"]),
           "\n### Stack: learnable gaps\n", lines(prefs["stack"]["learnable"], "None named in the text.")]
    return "".join(out)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("text_file", help="a text file holding what the user pasted")
    p.add_argument("--source", default="pasted text", help='what the text is, e.g. "open-to-work post"')
    p.add_argument("--out", help="write the preferences as JSON")
    p.add_argument("--criteria", help="append a Preferences section to this search-criteria.md")
    args = p.parse_args(argv)
    if re.match(r"https?://", args.text_file):
        print("This script reads pasted text only. Ask the user to paste the post into a file.", file=sys.stderr)
        return 2
    with open(args.text_file, encoding="utf-8") as f:
        text = f.read()
    prefs = extract(text)
    bad = unquoted(prefs, text)
    if bad:
        print("refusing to write: no exact source quote for " + ", ".join(bad), file=sys.stderr)
        return 1
    prefs["source"], prefs["not_stated"] = args.source, missing(prefs)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(prefs, f, indent=1)
    if args.criteria:
        with open(args.criteria, "a", encoding="utf-8") as f:
            f.write(render_criteria(prefs, args.source, datetime.date.today().isoformat()))
    count = sum(1 for _ in items(prefs))
    print(f"{count} preferences, each with its source sentence. Not stated: {', '.join(prefs['not_stated']) or 'nothing'}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
