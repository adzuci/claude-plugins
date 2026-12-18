#!/usr/bin/env python3
"""Build the scout page: one self-contained HTML file from a brief.json.

Standard library only. The page has no scripts, no external fonts, images or
stylesheets, and follows light and dark themes. The same file can be opened from
disk, attached to a message, or published as a Claude artifact.

Usage:
  build_page.py brief.json page.html

The builder refuses to write the page if any text in the brief looks like an email
address or a phone number. See examples/brief.example.json for the fields.
"""
from __future__ import annotations

import html
import json
import re
import sys

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<![\d$,.])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)")
STATE_LABEL = {
    "yes": "Hires in {state}",
    "no": "Does not hire in {state}",
    "unknown": "{state} hiring not stated: ask first",
}

CSS = """
:root{--bg:#f6f4ef;--card:#ffffff;--ink:#1c1b19;--ink2:#55524c;--line:#dcd8cf;--accent:#1f5f4a;--accent-ink:#ffffff;
--warn:#8a5a00;--warn-bg:#fbf1d9;--ok:#1f5f4a;--ok-bg:#e3f0ea;--no:#9b2c2c;--no-bg:#f7e3e3}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#151614;--card:#1e201d;--ink:#eceae4;--ink2:#a9a69e;
--line:#34362f;--accent:#7fc8ac;--accent-ink:#10231c;--warn:#e0a73a;--warn-bg:#33290f;--ok:#7fc8ac;--ok-bg:#16302a;--no:#f0a3a3;--no-bg:#3a1c1c}}
:root[data-theme="dark"]{--bg:#151614;--card:#1e201d;--ink:#eceae4;--ink2:#a9a69e;--line:#34362f;--accent:#7fc8ac;
--accent-ink:#10231c;--warn:#e0a73a;--warn-bg:#33290f;--ok:#7fc8ac;--ok-bg:#16302a;--no:#f0a3a3;--no-bg:#3a1c1c}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:17px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:860px;margin:0 auto;padding:28px 16px 56px}
h1{font-size:30px;line-height:1.2;margin:6px 0 8px;text-wrap:balance}
h2{font-size:22px;margin:40px 0 6px}
h3{font-size:19px;margin:0}
h4{font-size:13px;letter-spacing:.06em;text-transform:uppercase;color:var(--ink2);margin:16px 0 4px}
p{margin:6px 0}
.kicker,.sub,.meta,small{color:var(--ink2);font-size:14px}
.start{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;margin-top:20px}
.box,.fit{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px}
.box ul,.fit ul{margin:4px 0;padding-left:20px}
.fit{margin-top:14px}
.fit header{display:flex;gap:12px;align-items:flex-start}
.rank{flex:none;width:34px;height:34px;border-radius:50%;background:var(--accent);color:var(--accent-ink);
display:grid;place-items:center;font-weight:700}
.tags{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 2px}
.tag{font-size:13px;padding:3px 9px;border-radius:999px;border:1px solid var(--line);color:var(--ink2)}
.tag.ok{background:var(--ok-bg);color:var(--ok);border-color:transparent}
.tag.warn{background:var(--warn-bg);color:var(--warn);border-color:transparent}
.tag.no{background:var(--no-bg);color:var(--no);border-color:transparent}
.path{border-left:3px solid var(--accent);padding-left:12px;margin-top:6px}
a{color:var(--accent)}
a.btn{display:inline-block;margin-top:12px;padding:11px 16px;min-height:44px;border-radius:8px;background:var(--accent);
color:var(--accent-ink);text-decoration:none;font-weight:600}
table{width:100%;border-collapse:collapse;margin-top:10px;background:var(--card);border:1px solid var(--line);border-radius:10px}
th,td{text-align:left;padding:10px 12px;border-top:1px solid var(--line);vertical-align:top;font-size:15px}
th{border-top:0;font-size:13px;color:var(--ink2)}
footer{margin-top:40px;color:var(--ink2);font-size:14px;border-top:1px solid var(--line);padding-top:14px}
@media (max-width:640px){h1{font-size:25px}table,tbody,tr,td{display:block;width:100%}thead{display:none}
tr{border-top:1px solid var(--line);padding:8px 0}td{border:0;padding:3px 12px}td::before{content:attr(data-l) ": ";color:var(--ink2);font-size:13px}}
"""


def e(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from strings(v)


def contact_details(brief: dict) -> list[str]:
    found = []
    for s in strings(brief):
        if s.startswith(("http://", "https://")):
            if "linkedin.com/in/" in s and s not in brief.get("candidate", {}).get("profile_links", []):
                found.append(s)
            continue
        found += EMAIL.findall(s) + PHONE.findall(s)
    return found


def ul(items) -> str:
    return "<ul>" + "".join(f"<li>{e(i)}</li>" for i in items) + "</ul>" if items else ""


def state_tag(value: str, state: str) -> str:
    value = value if value in STATE_LABEL else "unknown"
    cls = {"yes": "ok", "no": "no", "unknown": "warn"}[value]
    return f'<span class="tag {cls}" data-state="{value}">{e(STATE_LABEL[value].format(state=state))}</span>'


def pay_tag(pay: str) -> str:
    if pay:
        return f'<span class="tag" data-pay="posted">{e(pay)}</span>'
    return '<span class="tag warn" data-pay="not-posted">Pay not posted</span>'


def people_line(people) -> str:
    if not people:
        return ""
    out = []
    for p in people:
        origin = "from your connections file" if p.get("source") == "csv" else "named by you"
        status = "employer confirmed" if p.get("confirmed") else "current employer not confirmed"
        role = f", {e(p['position'])}" if p.get("position") else ""
        out.append(f"<li><strong>{e(p['name'])}</strong>{role} <small>({origin}; {status})</small></li>")
    return "<ul>" + "".join(out) + "</ul>"


def fit_card(n: int, f: dict, state: str) -> str:
    ref = f.get("referral") or {}
    return f"""<article class="fit" data-employer="{e(f['employer'])}">
<header><div class="rank">{n}</div><div><h3>{e(f['employer'])}</h3><div>{e(f['title'])}</div>
<div class="meta">{e(f.get('location', ''))}{' · first posted ' + e(f['posted']) if f.get('posted') else ''}</div></div></header>
<div class="tags">{pay_tag(f.get('pay', ''))}{state_tag(f.get('state_hiring', 'unknown'), state)}</div>
<p>{e(f.get('summary', ''))}</p>
{f'<p class="sub">{e(f["state_note"])}</p>' if f.get('state_note') else ''}
{'<h4>Against your criteria</h4>' + ul(f['criteria_tags']) if f.get('criteria_tags') else ''}
<h4>Why you fit</h4>{ul(f.get('why_fit'))}
<h4>Check first</h4>{ul(f.get('check_first')) or '<p>Nothing flagged.</p>'}
<h4>Referral path</h4><div class="path" data-referral="{e(ref.get('type', 'none'))}"><p>{e(ref.get('path', 'No known contact yet.'))}</p>
{people_line(ref.get('people'))}<p><strong>Next step:</strong> {e(ref.get('next_step', 'Apply on the posting.'))}</p></div>
<a class="btn" href="{e(f['url'])}" rel="noopener noreferrer">Read the posting</a>
</article>"""


def more_table(rows, state: str) -> str:
    if not rows:
        return ""
    body = ""
    for r in rows:
        body += (f'<tr><td data-l="Role"><a href="{e(r["url"])}" rel="noopener noreferrer">{e(r["employer"])}: {e(r["title"])}</a></td>'
                 f'<td data-l="Where">{e(r.get("location", ""))}</td><td data-l="Pay">{e(r.get("pay") or "Pay not posted")}</td>'
                 f'<td data-l="{e(state)}">{e(r.get("state_hiring", "unknown"))}</td><td data-l="Note">{e(r.get("note", ""))}</td></tr>')
    return (f'<h2>More roles worth a look</h2><p class="sub">Each was read on the employer\'s own hiring board.</p>'
            f'<table><thead><tr><th>Role</th><th>Where</th><th>Pay</th><th>Hires in {e(state)}</th><th>Note</th></tr></thead>'
            f'<tbody>{body}</tbody></table>')


def build(brief: dict) -> str:
    bad = contact_details(brief)
    if bad:
        raise SystemExit("refusing to build: contact details found in the brief (" + ", ".join(sorted(set(bad))[:5]) + ")")
    c, run = brief["candidate"], brief.get("run", {})
    state = c.get("state", "your state")
    fits = brief.get("best_fits", [])
    title = brief.get("title") or f"{c['first_name']}'s Scout Brief"
    week = ul(brief.get("this_week"))
    not_cov = "".join(f"<li><strong>{e(n['what'])}</strong>: {e(n['why'])}</li>" for n in brief.get("not_covered", []))
    if run.get("connections_csv"):
        conn = (f"Referral paths were matched against a connections file of {e(run.get('connections_rows', 0))} people. "
                "A match means connected on LinkedIn, not how well you know each other.")
    else:
        conn = ("No connections file was supplied, so no person was matched from LinkedIn. "
                "Each referral path says where to look instead.")
    ap = run.get("lookup", {})
    lookup = (f"Contact lookups: {e(ap.get('credits_spent', 0))} credits spent"
              + (f" ({e(ap.get('consent'))})." if ap.get("consent") else "."))
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>{e(title)}</title><style>{CSS}</style></head><body><main>
<div class="kicker">Scout brief · read {e(brief['date_read'])} · private</div>
<h1>{e(brief.get('headline') or f'{len(fits)} best fits, and a way in for each')}</h1>
<p class="sub">For {e(c['first_name'])}. {e(c.get('location', ''))}. Target: {e(', '.join(c.get('titles', [])))}.
Pay floor: {e(c.get('pay_floor_text') or 'not set')}. Nothing has been sent to anyone.</p>
<section class="start">
<div class="box"><h4>This week</h4>{week}</div>
<div class="box"><h4>How it was checked</h4><p>{e(brief.get('coverage', ''))}</p></div>
<div class="box"><h4>Your network</h4><p id="connections-note">{conn}</p></div>
</section>
<h2>Best fits</h2><p class="sub">{e(brief.get('ranked_by') or 'Ranked by fit with the role and by how good the way in is.')}</p>
{''.join(fit_card(i + 1, f, state) for i, f in enumerate(fits))}
{more_table(brief.get('more_roles'), state)}
<h2 id="not-covered">What was not covered</h2>
<ul>{not_cov or '<li>Nothing was skipped.</li>'}</ul>
<footer><p>Professional facts only. This page holds no email addresses, phone numbers or home addresses.
Nothing has been sent, applied to or posted. {lookup}</p>
<p>Pay and dates are what each employer posted on {e(brief['date_read'])}. Postings change: read the posting before you act.</p></footer>
</main></body></html>
"""


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print(__doc__)
        return 2
    with open(argv[0], encoding="utf-8") as f:
        brief = json.load(f)
    page = build(brief)
    with open(argv[1], "w", encoding="utf-8") as f:
        f.write(page)
    print(f"wrote {argv[1]} ({len(page.encode()) // 1024} KB, {len(brief.get('best_fits', []))} best fits)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
