#!/usr/bin/env python3
"""Read public employer hiring boards and keep the postings that match a candidate.

Standard library only. Reads the public job feeds that Greenhouse, Ashby, Lever and
(where the employer allows it) Workday publish for their own careers pages. It never
signs in anywhere and sends nothing but a GET or a search request.

Usage:
  ats_scan.py --boards boards.txt --titles "senior,staff" --roles "backend,platform" \
      --locations "denver,colorado,remote" --state Colorado --state-abbr CO --out scan.json

boards.txt holds one board per line (blank lines and # comments are skipped):
  greenhouse:acme          boards-api.greenhouse.io/v1/boards/acme/jobs
  ashby:acme               api.ashbyhq.com/posting-api/job-board/acme
  lever:acme               api.lever.co/v0/postings/acme
  workday:acme.wd5/Careers acme.wd5.myworkdayjobs.com, site "Careers"

The output lists every board that was tried. A board that refused, timed out or was
not found is written under coverage.not_covered with the reason, so the report can
say what was not read.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import html
import json
import re
import sys
import urllib.error
import urllib.request

UA = "career-scout/0.1 (public job board reader)"
TAG = re.compile(r"<[^>]+>")
PAY = re.compile(
    r"\$\s?\d{2,3}(?:,\d{3}(?:\.\d{2})?|\.\d+\s?[kK]|\s?[kK])"
    r"\s*(?:-|–|—|to|and)\s*"
    r"\$?\s?\d{2,3}(?:,\d{3}(?:\.\d{2})?|\.\d+\s?[kK]|\s?[kK])"
)
RESTRICT = re.compile(
    r"(eligible (?:states|locations)|following (?:states|locations)|select (?:states|locations)"
    r"|unable to hire|not able to hire|cannot hire|do not hire|must (?:reside|live|be located|be based)"
    r"|residents of|hire in the following|excluding|in \d+ states)",
    re.I,
)


BOILERPLATE = re.compile(r"(lie detector|polygraph|unlawful|applicants:|equal opportunity|fair chance|e-verify)", re.I)


def fetch(url: str, payload: dict | None = None, timeout: int = 25):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def plain(text: str | None) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"</(p|div|li|h\d|ul|ol)>|<br\s*/?>", "\n", text, flags=re.I)
    text = html.unescape(TAG.sub(" ", text))
    text = re.sub(r"[ \t ]+", " ", text)
    return re.sub(r"\s*\n\s*", "\n", text).strip()


def money(cents) -> str:
    return f"${int(cents) // 100:,}"


def pay_from_text(text: str) -> str:
    m = PAY.search(text or "")
    return re.sub(r"\s+", " ", m.group(0)) if m else ""


def sentences(text: str):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", text or "") if s.strip()]


def state_check(text: str, location: str, state: str, abbr: str = "") -> dict:
    """A hint, not a verdict. The reader decides yes, no or unknown from the notes."""
    notes, named = [], False
    pat = re.compile(r"\b" + re.escape(state) + r"\b", re.I) if state else None
    if pat and pat.search(location or ""):
        named = True
    if abbr and re.search(r"(?<![A-Za-z])" + re.escape(abbr.upper()) + r"(?![A-Za-z])", location or ""):
        named = True
        notes.append(f"The posting's location is {location}.")
    for s in sentences(text):
        if BOILERPLATE.search(s):
            continue  # legal notices name states without saying anything about hiring there
        hit_state = bool(pat and pat.search(s))
        if hit_state or RESTRICT.search(s):
            named = named or hit_state
            if len(notes) < 4:
                notes.append(s[:320])
    hint = "named" if named else ("restricted" if notes else "not stated")
    return {"hint": hint, "notes": notes}


def keyword_hits(text: str, keywords: list[str]) -> list[str]:
    """Whole words only. Terms of one or two letters (Go, R, C) are matched with their
    exact capitals, so the English word "go" is not counted as the Go language."""
    out = []
    for k in keywords:
        flags = 0 if len(k) <= 2 else re.I
        if re.search(r"(?<![\w+#])" + re.escape(k) + r"(?![\w+#])", text, flags):
            out.append(k)
    return out


def greenhouse(name: str):
    data = fetch(f"https://boards-api.greenhouse.io/v1/boards/{name}/jobs?content=true&pay_transparency=true")
    for j in data.get("jobs", []):
        text = plain(j.get("content"))
        pay = ""
        ranges = j.get("pay_input_ranges") or []
        ranges = [r for r in ranges if r.get("min_cents") and r.get("max_cents")]
        if ranges:
            # Several ranges usually mean location tiers: show the whole span and say so.
            low, high = min(r["min_cents"] for r in ranges), max(r["max_cents"] for r in ranges)
            pay = f"{money(low)}-{money(high)} {ranges[0].get('currency_type', '')}".strip()
            if len(ranges) > 1:
                pay += f" (across {len(ranges)} posted ranges)"
        yield {
            "title": j.get("title", ""),
            "location": (j.get("location") or {}).get("name", ""),
            "url": j.get("absolute_url", ""),
            "posted": (j.get("first_published") or j.get("updated_at") or "")[:10],
            "pay": pay,
            "text": text,
        }


def ashby(name: str):
    data = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{name}?includeCompensation=true")
    for j in data.get("jobs", []):
        comp = j.get("compensation") or {}
        loc = j.get("location") or ""
        if j.get("isRemote") and "remote" not in loc.lower():
            loc += " (remote)"
        yield {
            "title": j.get("title", ""),
            "location": loc,
            "url": j.get("jobUrl", ""),
            "posted": (j.get("publishedAt") or "")[:10],
            "pay": comp.get("scrapeableCompensationSalarySummary") or comp.get("compensationTierSummary") or "",
            "text": j.get("descriptionPlain") or plain(j.get("descriptionHtml")),
        }


def lever(name: str):
    data = fetch(f"https://api.lever.co/v0/postings/{name}?mode=json")
    for j in data:
        cats = j.get("categories") or {}
        parts = [j.get("descriptionPlain") or ""]
        for block in j.get("lists") or []:
            parts.append(block.get("text", "") + "\n" + plain(block.get("content")))
        parts.append(j.get("additionalPlain") or "")
        sr = j.get("salaryRange") or {}
        pay = ""
        if sr.get("min") and sr.get("max"):
            pay = f"${int(sr['min']):,}-${int(sr['max']):,} {sr.get('currency', '')}".strip()
        posted = ""
        if j.get("createdAt"):
            posted = datetime.datetime.fromtimestamp(j["createdAt"] / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
        loc = cats.get("location", "")
        if j.get("workplaceType") == "remote" and "remote" not in loc.lower():
            loc += " (remote)"
        yield {"title": j.get("text", ""), "location": loc, "url": j.get("hostedUrl", ""),
               "posted": posted, "pay": pay, "text": "\n".join(p for p in parts if p)}


def workday(name: str, search_terms: list[str]):
    host, _, site = name.partition("/")
    tenant = host.split(".")[0]
    base = f"https://{host}.myworkdayjobs.com"
    seen = set()
    for term in search_terms[:3] or [""]:
        data = fetch(f"{base}/wday/cxs/{tenant}/{site}/jobs",
                     {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": term})
        for j in data.get("jobPostings", []):
            path = j.get("externalPath", "")
            if not path or path in seen:
                continue
            seen.add(path)
            yield {"title": j.get("title", ""), "location": j.get("locationsText", ""),
                   "url": f"{base}/{site}{path}", "posted": j.get("postedOn", ""), "pay": "",
                   "text": "", "_detail": f"{base}/wday/cxs/{tenant}/{site}{path}"}


READERS = {"greenhouse": greenhouse, "ashby": ashby, "lever": lever}


def any_term(value: str, terms: list[str]) -> bool:
    v = value.lower()
    return any(t in v for t in terms)


def scan_board(line: str, args) -> dict:
    kind, _, name = line.partition(":")
    kind, name = kind.strip().lower(), name.strip()
    result = {"board": f"{kind}:{name}", "ok": False, "reason": "", "postings": 0, "matches": []}
    try:
        if kind == "workday":
            jobs = list(workday(name, args.roles or args.titles))
        elif kind in READERS:
            jobs = list(READERS[kind](name))
        else:
            result["reason"] = "unknown board type"
            return result
    except urllib.error.HTTPError as e:
        result["reason"] = f"refused or not found (HTTP {e.code})"
        return result
    except Exception as e:  # timeouts, bad JSON, DNS
        result["reason"] = f"no answer ({type(e).__name__})"
        return result
    result["ok"], result["postings"] = True, len(jobs)
    for j in jobs:
        title = j["title"]
        detail = j.pop("_detail", None)
        if args.titles and not any_term(title, args.titles):
            continue
        if args.roles and not any_term(title, args.roles):
            continue
        if args.exclude and any_term(title, args.exclude):
            continue
        if args.locations and not any_term(j["location"], args.locations):
            continue
        if detail and len(result["matches"]) < 10:
            try:
                info = fetch(detail).get("jobPostingInfo", {})
                j["text"] = plain(info.get("jobDescription"))
                j["posted"] = info.get("startDate") or j["posted"]
            except Exception:
                j["text"] = ""
        text = j["text"]
        pay_source = "posting field" if j["pay"] else ""
        if not j["pay"]:
            j["pay"] = pay_from_text(text)
            pay_source = "posting text" if j["pay"] else "not posted"
        j["pay_source"] = pay_source
        j["board"] = result["board"]
        j["state"] = state_check(text, j["location"], args.state, args.state_abbr)
        j["keywords"] = keyword_hits(text, args.keywords)
        j["text"] = text[: args.text_chars]
        result["matches"].append(j)
    return result


def csv_terms(value: str) -> list[str]:
    return [t.strip().lower() for t in (value or "").split(",") if t.strip()]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--boards", required=True, help="file with one board per line")
    p.add_argument("--titles", default="", help="level words, any of (senior,staff,principal)")
    p.add_argument("--roles", default="", help="role words, any of (backend,platform,security)")
    p.add_argument("--exclude", default="", help="title words to drop (manager,intern)")
    p.add_argument("--locations", default="", help="location words, any of (denver,colorado,remote)")
    p.add_argument("--state", default="", help="the candidate's state, for the hiring check")
    p.add_argument("--state-abbr", default="", help="two-letter form, matched in the location only (CO)")
    p.add_argument("--keywords", default="", help="skills to look for, whole words")
    p.add_argument("--text-chars", type=int, default=6000)
    p.add_argument("--out", required=True)
    args = p.parse_args(argv)
    args.titles, args.roles = csv_terms(args.titles), csv_terms(args.roles)
    args.exclude, args.locations = csv_terms(args.exclude), csv_terms(args.locations)
    args.keywords = [k.strip() for k in args.keywords.split(",") if k.strip()]
    with open(args.boards, encoding="utf-8") as f:
        boards = [line.strip() for line in f if line.strip() and not line.lstrip().startswith("#")]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda b: scan_board(b, args), boards))
    matches = [m for r in results for m in r["matches"]]
    out = {
        "date_read": datetime.date.today().isoformat(),
        "coverage": {
            "boards_tried": len(results),
            "boards_answered": sum(r["ok"] for r in results),
            "postings_seen": sum(r["postings"] for r in results),
            "matches": len(matches),
            "answered": [{"board": r["board"], "postings": r["postings"], "matches": len(r["matches"])}
                         for r in results if r["ok"]],
            "not_covered": [{"board": r["board"], "reason": r["reason"]} for r in results if not r["ok"]],
        },
        "postings": matches,
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    c = out["coverage"]
    print(f"{c['boards_answered']} of {c['boards_tried']} boards answered, {c['postings_seen']} postings, "
          f"{c['matches']} matches, {len(c['not_covered'])} not covered -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
