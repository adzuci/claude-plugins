#!/usr/bin/env python3
"""Tag each role against the user's stated preferences and put the roles in order.

Standard library only, no network. There is no single score. Every role gets one
tag per criterion (mission, work type, values, location, stack), each with the
evidence it rests on, and the order is a plain sort on those tags in a stated
sequence: mission first when the user said mission matters most, otherwise work
type first. Anyone can see why a role sits where it does.

Mission tags are facts, not praise: what the organisation does, whether it is a
nonprofit, whether it is a certified B Corp, and where each fact was read. A fact
that was not read is "unknown".

Usage:
  score_roles.py --prefs prefs.json --roles leads.json [--facts facts.json] --top 5 --out ranked.json

--roles takes the output of mission_boards.py or ats_scan.py (a "postings" list).
--facts is optional: {"Employer name": {"does": "...", "nonprofit": true, "nonprofit_source": "...",
                                         "b_corp": false, "b_corp_source": "..."}}
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import preferences as pref  # noqa: E402

# Words that show what the day-to-day work is, beyond the type names themselves.
BODY_TERMS = {
    "frontend": ["react", "vue", "angular", "css", "html", "tailwind", "figma", "design system", "pixel", "web ui"],
    "backend": ["postgresql", "postgres", "sql", "queues", "django", "rails", "microservices", "database", "databases"],
    "platform": ["kubernetes", "terraform", "ci/cd", "observability", "deploy pipeline"],
    "data": ["dbt", "airflow", "warehouse", "etl", "spark"],
    "mobile": ["swift", "kotlin", "react native"],
}
YES_NO = {True: "yes", False: "no", None: "unknown"}


def count(text: str, terms: list[str]) -> int:
    return sum(len(pref.word_re(t).findall(text)) for t in terms)


def type_terms(kind: str) -> list[str]:
    return pref.WORK_TYPES.get(kind, [kind]) + BODY_TERMS.get(kind, [])


def values_of(bucket) -> list[str]:
    return [i["value"] for i in bucket or []]


def role_text(role: dict) -> str:
    return " ".join([role.get("text") or "", " ".join(role.get("skills") or [])])


def mission_tag(role: dict, prefs: dict, facts: dict) -> dict:
    org, fact = role.get("org") or {}, facts.get(role.get("employer", ""), {})
    does = fact.get("does") or ", ".join(org.get("topics") or []) or ", ".join((org.get("industry_tags") or [])[:4])
    does_source = ("company facts" if fact.get("does") else
                   f"topics on {role.get('listed_on') or 'the board'}" if does else "")
    nonprofit, b_corp = YES_NO[fact.get("nonprofit")], YES_NO[fact.get("b_corp")]
    matched = [area for area in values_of(prefs.get("mission"))
               if does and any(pref.word_re(t).search(does) for t in pref.MISSION_AREAS.get(area, [area]))]
    wanted_types = values_of(prefs.get("org_types"))
    if "nonprofit" in wanted_types and nonprofit == "yes":
        matched.append("nonprofit")
    if "b corp" in wanted_types and b_corp == "yes":
        matched.append("b corp")
    status = "match" if matched else ("none" if does else "unknown")
    head = {"match": "matches your " + ", ".join(matched), "none": "no match with what you named",
            "unknown": "what it does was not read"}[status]
    label = f"Mission: {head}. Does: {does or 'not stated'}. Nonprofit: {nonprofit}. B Corp: {b_corp}."
    if role.get("listed_on"):
        label += f" Listed on {role['listed_on']}."
    return {"status": status, "matched": matched, "does": does or "not stated", "does_source": does_source,
            "nonprofit": nonprofit, "nonprofit_source": fact.get("nonprofit_source", ""),
            "b_corp": b_corp, "b_corp_source": fact.get("b_corp_source", ""),
            "listed_on": role.get("listed_on", ""), "label": label}


def work_type_tag(role: dict, prefs: dict) -> dict:
    want, avoid = values_of(prefs["work_type"]["want"]), values_of(prefs["work_type"]["avoid"])
    title, body = role.get("title", ""), role_text(role)
    in_title = pref.hits(title, pref.WORK_TYPES)
    title_want = [k for k in in_title if k in want]
    title_avoid = [k for k in in_title if k in avoid]
    body_want = sum(count(body, type_terms(k)) for k in want)
    body_avoid = sum(count(body, type_terms(k)) for k in avoid)
    evidence = f"title names {', '.join(in_title) or 'no work type'}; posting text has {body_want} wanted-type and {body_avoid} unwanted-type words"
    if title_avoid and not title_want and "full-stack" not in in_title:
        status = "avoid"
    elif title_avoid or ("full-stack" in in_title and "full-stack" not in want):
        status = "mixed"
    elif title_want:
        status = "mixed" if body_avoid >= 3 and body_avoid > 2 * body_want else "match"
    elif body_avoid >= 2 and body_avoid > body_want:
        status = "avoid"
    elif body_want and body_want > body_avoid:
        status = "match"
    else:
        status = "unknown"
    return {"status": status, "evidence": evidence, "label": f"Work type: {status} ({evidence})"}


def location_tag(role: dict, prefs: dict) -> dict:
    order, ruled_out = values_of(prefs.get("location_order")), values_of(prefs.get("location_avoid"))
    mode = {"on_site": "office"}.get(role.get("work_mode", ""), role.get("work_mode", "")) or "unknown"
    if mode == "unknown":
        found = pref.hits(role.get("location", ""), pref.LOCATION_MODES)
        mode = found[0] if found else "unknown"
    if mode in ruled_out:
        status, rank = "ruled out", None
    elif mode in order:
        rank = order.index(mode) + 1
        status = f"choice {rank} of {len(order)}"
    else:
        status, rank = ("unknown" if mode == "unknown" else "not in your order"), None
    place = role.get("location") or "place not stated"
    return {"status": status, "mode": mode, "rank": rank, "label": f"Location: {mode} ({place}), {status}"}


def values_tag(role: dict, prefs: dict) -> dict:
    found = []
    for value in values_of(prefs.get("values")):
        for sentence, _ in pref.spans(role.get("text") or ""):
            if any(pref.word_re(t).search(sentence) for t in pref.VALUES.get(value, [value])):
                found.append({"value": value, "evidence": sentence[:240]})
                break
    label = "Values: " + (", ".join(f["value"] for f in found) if found else "nothing in the posting speaks to your values")
    return {"status": "match" if found else "not stated", "matched": found, "label": label}


def stack_tag(role: dict, prefs: dict) -> dict:
    body = role_text(role)
    have = [t for t in values_of(prefs["stack"]["have"]) if pref.word_re(t, short_exact=True).search(body)]
    gaps = [t for t in values_of(prefs["stack"]["learnable"]) if pref.word_re(t, short_exact=True).search(body)]
    label = f"Stack: has {', '.join(have) or 'none named'}; learnable gap {', '.join(gaps) or 'none named'}"
    return {"have": have, "learnable": gaps, "label": label}


def avoid_hits(role: dict, prefs: dict, mission: dict) -> tuple[list[str], list[str]]:
    """(reasons to drop, things to check first). An unwanted field in what the organisation
    does or in the title drops the role. The same word only in the posting text is a flag."""
    org = role.get("org") or {}
    about = " ".join([role.get("title", ""), mission["does"], " ".join(org.get("industry_tags") or [])])
    drop, check = [], []
    for area in values_of(prefs.get("avoid")):
        terms = pref.AVOID_AREAS.get(area, [area])
        if any(pref.word_re(t).search(about) for t in terms):
            drop.append(f"must avoid: {area}")
        elif any(pref.word_re(t).search(role.get("text") or "") for t in terms):
            check.append(f"The posting mentions {area}, which you said to avoid. Read that part before going further.")
    return drop, check


def rank_roles(roles: list[dict], prefs: dict, facts: dict | None = None, top: int = 5) -> dict:
    facts = facts or {}
    mission_first = bool(prefs.get("mission_first"))
    order_len = len(prefs.get("location_order") or [])
    ranked, excluded = [], []
    for role in roles:
        mission = mission_tag(role, prefs, facts)
        tags = {"mission": mission, "work_type": work_type_tag(role, prefs), "values": values_tag(role, prefs),
                "location": location_tag(role, prefs), "stack": stack_tag(role, prefs)}
        drop, check = avoid_hits(role, prefs, mission)
        if tags["work_type"]["status"] == "avoid":
            drop.append("work type you ruled out (" + tags["work_type"]["evidence"] + ")")
        if tags["location"]["status"] == "ruled out":
            drop.append(f"location you ruled out ({tags['location']['mode']})")
        entry = {"employer": role.get("employer", ""), "title": role.get("title", ""), "url": role.get("url", ""),
                 "verified": bool(role.get("verified", not role.get("lead", False))), "tags": tags, "check_first": check}
        if not entry["verified"]:
            entry["check_first"].append("This is a lead from a mission board. Read the posting on the employer's own board before it counts.")
        if drop:
            excluded.append({"employer": entry["employer"], "title": entry["title"], "reasons": drop})
            continue
        keys = {
            "mission": {"match": 0, "unknown": 1, "none": 2}[mission["status"]],
            "work type": {"match": 0, "mixed": 1, "unknown": 2}[tags["work_type"]["status"]],
            "location": (tags["location"]["rank"] or order_len + 1),
            "stack": -len(tags["stack"]["have"]),
            "values": -len(tags["values"]["matched"]),
        }
        entry["_keys"] = keys
        ranked.append(entry)
    sequence = (["mission", "work type", "location", "stack", "values"] if mission_first
                else ["work type", "location", "mission", "stack", "values"])
    ranked.sort(key=lambda r: [r["_keys"][k] for k in sequence])
    for n, entry in enumerate(ranked, 1):
        entry["rank"] = n
        del entry["_keys"]
    return {
        "ranked_by": sequence,
        "mission_first": mission_first,
        "mission_first_quote": (prefs.get("mission_first") or {}).get("quote", ""),
        "top": ranked[:top],
        "more": ranked[top:],
        "excluded": excluded,
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--prefs", required=True)
    p.add_argument("--roles", required=True)
    p.add_argument("--facts")
    p.add_argument("--top", type=int, default=5)
    p.add_argument("--out", required=True)
    args = p.parse_args(argv)
    with open(args.prefs, encoding="utf-8") as f:
        prefs = json.load(f)
    with open(args.roles, encoding="utf-8") as f:
        data = json.load(f)
    roles = data.get("postings", []) if isinstance(data, dict) else data
    facts = {}
    if args.facts:
        with open(args.facts, encoding="utf-8") as f:
            facts = json.load(f)
    result = rank_roles(roles, prefs, facts, args.top)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    print("Ranked by: " + ", then ".join(result["ranked_by"]) + ".")
    for r in result["top"]:
        t = r["tags"]
        print(f"{r['rank']}. {r['employer']}: {r['title']}")
        for key in ("mission", "work_type", "values", "location", "stack"):
            print(f"   {t[key]['label']}")
    print(f"{len(result['more'])} more ranked, {len(result['excluded'])} excluded -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
