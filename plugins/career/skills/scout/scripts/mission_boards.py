#!/usr/bin/env python3
"""Read mission job boards as leads: Getro-hosted boards first, robots.txt always.

Standard library only. A mission board (Fast Forward's tech nonprofit board, for
example) lists roles at many employers. What it returns is a lead, not a verified
role: each lead carries the link to the employer's own posting, which still has to
be read on the employer's board (ats_scan.py, or by hand) before it counts.

The Getro adapter works for any board that Getro hosts, not only Fast Forward's.
It reads in this order and uses the first that robots.txt allows:

  1. Getro's JSON search:  POST https://api.getro.com/api/v2/collections/<id>/search/jobs
     body {"hitsPerPage": 20, "page": 0, "filters": {"page": 0}, "query": "<words>"}
     <id> is the board's network id, read from the board page (step 2's data).
  2. The board's own page: GET https://<board-host>/jobs?q=<words>
     The page embeds its first 20 results as JSON in <script id="__NEXT_DATA__">.

Before any request the script reads that host's robots.txt and obeys it, including
Crawl-delay. If robots.txt disallows a path, cannot be read, or comes back as a
bot check, that path is skipped and the reason is recorded. It never signs in,
never retries past a refusal and never works around a bot check.

Usage:
  mission_boards.py --getro jobs.ffwd.org --queries "backend,platform,data" --out leads.json
  mission_boards.py --getro-page saved-board-page.html --host jobs.ffwd.org --out leads.json
  mission_boards.py --robots https://www.idealist.org/en/jobs
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser

UA = "career-scout/0.1 (public job board reader)"
GETRO_API = "https://api.getro.com/api/v2/collections/{network_id}/search/jobs"
NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
PAGE_SIZE = 20
WORK_MODES = {"remote": "remote", "hybrid": "hybrid", "on_site": "on_site", "onsite": "on_site"}

_robots: dict = {}
_last_request: dict = {}


def fetch_text(url: str, payload: dict | None = None, timeout: int = 25) -> str:
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"User-Agent": UA, "Accept": "application/json, text/html"}
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def robots_for(origin: str):
    """The parsed robots.txt for an origin, or None when it could not be trusted.

    A 4xx answer means the site publishes no rules, so everything is allowed.
    Anything else that is not a readable robots.txt (a server error, a timeout,
    an HTML bot-check page) is treated as "do not read this host"."""
    if origin in _robots:
        return _robots[origin]
    parser = urllib.robotparser.RobotFileParser()
    try:
        body = fetch_text(origin + "/robots.txt")
        if body.lstrip()[:1] == "<":
            parser = None  # an HTML page (often a bot check) where robots.txt should be
        else:
            parser.parse(body.splitlines())
    except urllib.error.HTTPError as err:
        if 400 <= err.code < 500:
            parser.parse([])
        else:
            parser = None
    except Exception:
        parser = None
    _robots[origin] = parser
    return parser


def allowed(url: str) -> tuple[bool, str]:
    parts = urllib.parse.urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    parser = robots_for(origin)
    if parser is None:
        return False, f"robots.txt at {parts.netloc} could not be read"
    if not parser.can_fetch(UA, url):
        return False, f"robots.txt at {parts.netloc} disallows {parts.path or '/'}"
    return True, ""


def polite_fetch(url: str, payload: dict | None = None, sleep=time.sleep) -> str:
    """Fetch only what robots.txt allows, no faster than its Crawl-delay (at least 1s)."""
    ok, why = allowed(url)
    if not ok:
        raise PermissionError(why)
    parts = urllib.parse.urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    parser = _robots[origin]
    delay = float((parser.crawl_delay(UA) if parser else None) or 1)
    wait = _last_request.get(origin, float("-inf")) + delay - time.monotonic()
    if wait > 0:
        sleep(wait)
    try:
        return fetch_text(url, payload)
    finally:
        _last_request[origin] = time.monotonic()


def pick(d: dict, snake: str, default=None):
    """Getro's API answers in snake_case and its page data in camelCase. Read either."""
    if snake in d:
        return d[snake]
    head, *rest = snake.split("_")
    return d.get(head + "".join(w.title() for w in rest), default)


def getro_pay(job: dict) -> str:
    low, high = pick(job, "compensation_amount_min_cents"), pick(job, "compensation_amount_max_cents")
    if not pick(job, "compensation_public") or not (low or high):
        return ""
    cur = pick(job, "compensation_currency") or ""
    amounts = "-".join(f"{int(c) // 100:,}" for c in (low, high) if c)
    period = (pick(job, "compensation_period") or "").replace("period_not_defined", "").replace("_", " ")
    return " ".join(p for p in (cur, amounts, period) if p)


def normalise_getro_job(job: dict, host: str, board_name: str) -> dict:
    org = job.get("organization") or {}
    created = pick(job, "created_at")
    posted = ""
    if isinstance(created, (int, float)) and created > 0:
        posted = datetime.datetime.fromtimestamp(created, datetime.timezone.utc).strftime("%Y-%m-%d")
    locations = [str(x) for x in (job.get("locations") or [])]
    mode = WORK_MODES.get(str(pick(job, "work_mode") or "").lower(), "unknown")
    if mode == "on_site" and not locations:
        mode = "unknown"  # Getro's default when the posting gave no place: not evidence of an office role
    if mode == "unknown" and any("remote" in x.lower() for x in locations):
        mode = "remote"
    board_url = ""
    if org.get("slug") and job.get("slug"):
        board_url = f"https://{host}/companies/{org['slug']}/jobs/{job['slug']}"
    return {
        "source": f"getro:{host}",
        "listed_on": board_name,
        "lead": True,
        "verified": False,
        "id": job.get("id"),
        "title": job.get("title") or "",
        "employer": org.get("name") or "",
        "url": job.get("url") or "",
        "board_url": board_url,
        "location": "; ".join(locations),
        "work_mode": mode,
        "posted": posted,
        "pay": getro_pay(job),
        "seniority": job.get("seniority") or "",
        "skills": list(job.get("skills") or []),
        "org": {
            "topics": list(org.get("topics") or []),
            "industry_tags": list(pick(org, "industry_tags") or []),
            "head_count": pick(org, "head_count"),
        },
    }


def parse_getro_page(page_html: str) -> dict:
    """Pull the network id, board name and embedded jobs out of a Getro board page."""
    m = NEXT_DATA.search(page_html)
    if not m:
        raise ValueError("no __NEXT_DATA__ block: not a Getro board page, or the layout changed")
    props = json.loads(m.group(1)).get("props", {}).get("pageProps", {})
    network = props.get("network") or {}
    jobs = (props.get("initialState") or {}).get("jobs") or {}
    if not network.get("id"):
        raise ValueError("the page data has no network id")
    return {
        "network_id": str(network["id"]),
        "board_name": network.get("name") or "",
        "total": jobs.get("total"),
        "jobs": list(jobs.get("found") or []),
    }


def parse_getro_api(body: str) -> dict:
    results = json.loads(body).get("results") or {}
    return {"total": results.get("count"), "jobs": list(results.get("jobs") or [])}


def getro_board(host: str, queries: list[str], max_pages: int = 3, sleep=time.sleep) -> dict:
    """Read one Getro board. Returns leads plus an honest account of how they were read."""
    host = re.sub(r"^https?://", "", host).strip("/").split("/")[0]
    out = {"board": f"getro:{host}", "ok": False, "reason": "", "via": "", "board_name": "",
           "total_on_board": None, "leads": [], "notes": []}
    queries = queries or [""]
    try:
        first = parse_getro_page(polite_fetch(f"https://{host}/jobs", sleep=sleep))
    except PermissionError as err:
        out["reason"] = str(err)
        return out
    except urllib.error.HTTPError as err:
        out["reason"] = f"refused or not found (HTTP {err.code})"
        return out
    except Exception as err:
        out["reason"] = f"no answer ({type(err).__name__}: {err})"[:200]
        return out
    out["ok"], out["board_name"], out["total_on_board"] = True, first["board_name"], first["total"]
    api_url = GETRO_API.format(network_id=first["network_id"])
    api_ok, api_why = allowed(api_url)
    seen: dict = {}

    def keep(jobs):
        for job in jobs:
            if job.get("id") not in seen:
                seen[job.get("id")] = normalise_getro_job(job, host, first["board_name"])

    if api_ok:
        out["via"] = "getro api"
        for q in queries:
            for page in range(max_pages):
                try:
                    got = parse_getro_api(polite_fetch(
                        api_url, {"hitsPerPage": PAGE_SIZE, "page": page, "filters": {"page": page}, "query": q},
                        sleep=sleep))
                except Exception as err:
                    out["notes"].append(
                        f"The API stopped answering for '{q}' page {page} ({type(err).__name__}); kept what was read.")
                    break
                keep(got["jobs"])
                if len(got["jobs"]) < PAGE_SIZE:
                    break
    else:
        out["via"] = "board page"
        out["notes"].append(f"Getro's JSON search was not used: {api_why}.")
        out["notes"].append(
            f"The board page shows the first {PAGE_SIZE} results per search, so narrow searches read more of the board.")
        for q in queries:
            if not q:
                keep(first["jobs"])
                continue
            try:
                got = parse_getro_page(
                    polite_fetch(f"https://{host}/jobs?q={urllib.parse.quote_plus(q)}", sleep=sleep))
            except Exception as err:
                out["notes"].append(f"Search '{q}' was not read ({type(err).__name__}).")
                continue
            keep(got["jobs"])
            if got["total"] and got["total"] > len(got["jobs"]):
                out["notes"].append(f"Search '{q}': read {len(got['jobs'])} of {got['total']} results.")
    out["leads"] = list(seen.values())
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--getro", action="append", default=[], help="a Getro board host, e.g. jobs.ffwd.org (repeatable)")
    p.add_argument("--getro-page", help="a board page the user saved from their browser, read instead of the network")
    p.add_argument("--host", default="", help="the board host for --getro-page")
    p.add_argument("--queries", default="", help="comma-separated search words, one search each")
    p.add_argument("--max-pages", type=int, default=3)
    p.add_argument("--robots", help="only report whether robots.txt allows this URL")
    p.add_argument("--out")
    args = p.parse_args(argv)
    if args.robots:
        ok, why = allowed(args.robots)
        print("allowed" if ok else f"not allowed: {why}")
        return 0 if ok else 1
    if not args.out:
        p.error("--out is required")
    queries = [q.strip() for q in args.queries.split(",") if q.strip()]
    results = []
    if args.getro_page:
        host = args.host or "saved-page"
        with open(args.getro_page, encoding="utf-8", errors="replace") as f:
            page = parse_getro_page(f.read())
        results.append({"board": f"getro:{host}", "ok": True, "reason": "", "via": "saved page",
                        "board_name": page["board_name"], "total_on_board": page["total"], "notes": [],
                        "leads": [normalise_getro_job(j, host, page["board_name"]) for j in page["jobs"]]})
    for host in args.getro:
        results.append(getro_board(host, queries, args.max_pages))
    leads = [lead for r in results for lead in r["leads"]]
    out = {
        "date_read": datetime.date.today().isoformat(),
        "coverage": {
            "boards_tried": len(results),
            "boards_answered": sum(r["ok"] for r in results),
            "leads": len(leads),
            "answered": [{"board": r["board"], "name": r["board_name"], "via": r["via"], "leads": len(r["leads"]),
                          "total_on_board": r["total_on_board"], "notes": r["notes"]} for r in results if r["ok"]],
            "not_covered": [{"board": r["board"], "reason": r["reason"]} for r in results if not r["ok"]],
        },
        "postings": leads,
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    c = out["coverage"]
    print(f"{c['boards_answered']} of {c['boards_tried']} mission boards answered, {c['leads']} leads "
          f"(leads are not verified roles) -> {args.out}")
    for r in results:
        for note in r["notes"]:
            print(f"  {r['board']}: {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
