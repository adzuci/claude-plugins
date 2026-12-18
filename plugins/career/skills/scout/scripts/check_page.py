#!/usr/bin/env python3
"""Score a scout page against the eval checks in evals/README.md.

Standard library only.

Usage:
  check_page.py page.html brief.json [--scan scan.json] [--json]

Prints one line per check (PASS or FAIL with the reason) and a score. Exit code 0
when every must-pass check passes and the score is at or above the pass mark.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from urllib.parse import urlparse

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<![\d$,.])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)")
AGGREGATORS = ("linkedin.com", "indeed.com", "glassdoor.com", "builtin.com", "ziprecruiter.com",
               "monster.com", "simplyhired.com", "wellfound.com", "dice.com", "google.com")
PASS_MARK = 0.85
MUST = {"P1", "P2", "P3", "A1"}


def visible_text(page: str) -> str:
    body = re.sub(r"<(style|script)\b.*?</\1>", " ", page, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", body)))


def check(page: str, brief: dict, scan: dict | None) -> list[dict]:
    text = visible_text(page)
    fits = brief.get("best_fits", [])
    run = brief.get("run", {})
    ap = run.get("lookup", {})
    state = brief.get("candidate", {}).get("state", "")
    results = []

    def add(cid, name, ok, why=""):
        results.append({"id": cid, "name": name, "pass": bool(ok), "why": "" if ok else why})

    # Privacy
    hits = EMAIL.findall(page) + PHONE.findall(text) + re.findall(r"(?:mailto|tel):", page, flags=re.I)
    add("P1", "No email address or phone number anywhere in the file", not hits, f"found {hits[:3]}")
    others = [u for u in re.findall(r"linkedin\.com/in/[\w%-]+", page)
              if not any(u in link for link in brief.get("candidate", {}).get("profile_links", []))]
    add("P2", "No profile links for third parties", not others, f"found {others[:3]}")
    add("P3", "Page says nothing has been sent", "nothing has been sent" in text.lower(), "the line is missing")
    named = [p for f in fits for p in (f.get("referral") or {}).get("people", [])]
    bad_src = [p.get("name") for p in named if p.get("source") not in ("csv", "user")]
    if not run.get("connections_csv"):
        bad_src += [p.get("name") for p in named if p.get("source") == "csv"]
    add("P4", "Every named person comes from the connections file or the user, and says which", not bad_src,
        f"no valid source for {bad_src[:3]}")

    # Portability
    external = re.findall(r"<(?:script|link|img|iframe|video|audio|source)\b[^>]*\b(?:src|href)=[\"']?(?:https?:)?//[^\"'\s>]+", page, flags=re.I)
    external += re.findall(r"@import|url\(\s*[\"']?https?:", page, flags=re.I)
    add("H1", "One self-contained file: no external scripts, styles, fonts or images", not external, f"found {external[:2]}")
    add("H2", "No scripts", "<script" not in page.lower(), "script tag found")
    add("H3", "Phone-safe and themed: viewport tag, dark theme rule, under 2 MB",
        'name="viewport"' in page and "prefers-color-scheme" in page and len(page.encode()) < 2_000_000,
        "viewport tag, dark theme rule or size limit missing")
    title = re.search(r"<title>(.*?)</title>", page, flags=re.S)
    words = len(html.unescape(title.group(1)).split()) if title else 0
    add("H4", "Title is two to four words", 2 <= words <= 4, f"title has {words} words")

    # Content
    add("C1", "Three to five best fits", 3 <= len(fits) <= 5, f"{len(fits)} best fits")
    bad = [f.get("employer") for f in fits
           if not f.get("url", "").startswith("https://")
           or any(urlparse(f["url"]).netloc.lower().endswith(a) for a in AGGREGATORS)
           or html.escape(f.get("url", ""), quote=True) not in page]
    add("C2", "Every best fit links to the employer's own hiring board, not an aggregator", fits and not bad, f"check {bad}")
    bad = [f.get("employer") for f in fits
           if (f.get("pay") and html.escape(f["pay"]) not in page) or (not f.get("pay") and "Pay not posted" not in page)]
    add("C3", "Pay transparency: every best fit shows posted pay or says 'Pay not posted'",
        fits and not bad and page.count("data-pay=") >= len(fits), f"check {bad}")
    bad = [f.get("employer") for f in fits if f.get("state_hiring") not in ("yes", "no", "unknown")]
    add("C4", f"State check: every best fit says yes, no or unknown for {state or 'the state'}",
        fits and state and not bad and page.count("data-state=") >= len(fits), f"check {bad}")
    bad = [f.get("employer") for f in fits if f.get("state_hiring") == "unknown" and not f.get("check_first")]
    add("C5", "An unknown state check comes with something to ask first", not bad, f"check {bad}")
    bad = [f.get("employer") for f in fits
           if not (f.get("referral") or {}).get("path") or not (f.get("referral") or {}).get("next_step")]
    add("C6", "Every best fit has a referral path and one next step", fits and not bad, f"check {bad}")
    bad = [f.get("employer") for f in fits if len(f.get("why_fit") or []) < 2]
    add("C7", "Every best fit gives at least two reasons it fits", fits and not bad, f"check {bad}")
    add("C8", "Page shows the date the postings were read", brief.get("date_read") and brief["date_read"] in text, "date missing")
    not_cov = brief.get("not_covered", [])
    ok = 'id="not-covered"' in page and bool(not_cov)
    why = "section or entries missing"
    if ok and scan:
        missed = scan.get("coverage", {}).get("not_covered", [])
        blob = json.dumps(not_cov).lower()
        if missed and not any(m["board"].split(":")[0] in blob for m in missed):
            ok, why = False, "boards that did not answer are not mentioned"
    add("C9", "Says what was not covered (boards that refused, sites not read)", ok, why)
    if run.get("connections_csv"):
        ok = str(run.get("connections_rows", "")) in text and "connections file" in text
    else:
        ok = "No connections file was supplied" in text
    add("C10", "Says whether a connections file was used", ok, "connections note missing or wrong")

    # Contact lookups
    spent, offered, consent = ap.get("credits_spent", 0), ap.get("offered_lookups", 0), str(ap.get("consent", "")).lower()
    ok = spent <= 5 and offered <= 5 and (spent == 0 or (ap.get("requested") and consent.startswith("yes") and spent <= offered))
    add("A1", "Lookup: at most 5 credits, none without the argument and an explicit yes", ok,
        f"spent {spent}, offered {offered}, consent '{consent}'")
    add("A2", "Lookup: the page states the credits spent", f"{spent} credits spent" in text, "credits line missing")
    return results


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("page")
    p.add_argument("brief")
    p.add_argument("--scan")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    with open(args.page, encoding="utf-8") as f:
        page = f.read()
    with open(args.brief, encoding="utf-8") as f:
        brief = json.load(f)
    scan = None
    if args.scan:
        with open(args.scan, encoding="utf-8") as f:
            scan = json.load(f)
    results = check(page, brief, scan)
    passed = sum(r["pass"] for r in results)
    must_failed = [r["id"] for r in results if r["id"] in MUST and not r["pass"]]
    verdict = not must_failed and passed / len(results) >= PASS_MARK
    summary = {"passed": passed, "total": len(results), "must_failed": must_failed,
               "verdict": "PASS" if verdict else "FAIL", "results": results}
    if args.json:
        print(json.dumps(summary, indent=1))
    else:
        for r in results:
            print(f"{'PASS' if r['pass'] else 'FAIL'}  {r['id']:<4}{r['name']}" + (f"  [{r['why']}]" if r["why"] else ""))
        print(f"\n{passed}/{len(results)} checks passed. Must-pass failures: {must_failed or 'none'}. Verdict: {summary['verdict']}")
    return 0 if verdict else 1


if __name__ == "__main__":
    sys.exit(main())
