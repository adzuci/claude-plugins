#!/usr/bin/env python3
"""Match a LinkedIn Connections.csv against a list of employers.

Standard library only. Reads the file the user exported themselves. Keeps only
professional facts: name, company, position and the year connected. The email
column and the profile URL are never read into the result or written anywhere.

Usage:
  match_connections.py Connections.csv --employers "Acme, Globex" --out matches.json

A match means "connected on LinkedIn and the export lists this employer". It does not
say how well two people know each other, or that the person still works there.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys

NORM = re.compile(r"[^a-z0-9 ]")
SUFFIX = re.compile(r"\b(inc|llc|ltd|corp|corporation|co|company|group|the|io|com|hq|labs)\b")


def norm(name: str) -> str:
    return " ".join(SUFFIX.sub(" ", NORM.sub(" ", (name or "").lower().replace(".", " "))).split())


def load_connections(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        lines = f.read().splitlines()
    # The export starts with a few lines of notes before the header row.
    start = next((i for i, line in enumerate(lines) if line.lower().startswith("first name")), 0)
    rows = []
    for r in csv.DictReader(lines[start:]):
        name = f"{(r.get('First Name') or '').strip()} {(r.get('Last Name') or '').strip()}".strip()
        if not name:
            continue
        rows.append({
            "name": name,
            "company": (r.get("Company") or "").strip(),
            "position": (r.get("Position") or "").strip(),
            "connected_year": (r.get("Connected On") or "").strip()[-4:],
        })  # "Email Address" and "URL" are left behind on purpose
    return rows


def match(rows: list[dict], employers: list[str]) -> dict:
    keys = {norm(e): e for e in employers if norm(e)}
    out: dict[str, list[dict]] = {e: [] for e in employers}
    for r in rows:
        c = norm(r["company"])
        if not c:
            continue
        for key, label in keys.items():
            if c == key or c.startswith(key + " ") or key.startswith(c + " "):
                out[label].append({**r, "source": "csv", "confirmed": False})
                break
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("connections")
    p.add_argument("--employers", required=True, help="comma-separated employer names")
    p.add_argument("--out", required=True)
    args = p.parse_args(argv)
    employers = [e.strip() for e in args.employers.split(",") if e.strip()]
    rows = load_connections(args.connections)
    matches = match(rows, employers)
    no_company = sum(1 for r in rows if not r["company"])
    result = {"connections_read": len(rows), "without_company": no_company,
              "matched_people": sum(len(v) for v in matches.values()),
              "matches": {k: v for k, v in matches.items() if v}}
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    print(f"{result['matched_people']} matches at {len(result['matches'])} employers; "
          f"{no_company} of {len(rows)} rows had no company -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
