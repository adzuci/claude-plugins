#!/usr/bin/env python3
"""radar tls: inventory, check, fix, diff, report.

  python3 radar_tls.py inventory <scope ...> [--config-dir DIR] [--cloud aws:ACCOUNT|gcp:PROJECT] [--cdn cloudflare:ZONE_ID]
                                 [--no-cloud] [--max-targets N] [--no-subdomains] [--orca-json FILE]
                                 [--origin HOST=ADDR] [--origin-check] [--allow-range CIDR] [--max-hosts N] [--no-probe]
  python3 radar_tls.py check <host[:port]> [--origin ADDR] [--allow-range CIDR] [--platform-suffix S]
  python3 radar_tls.py fix <issue-id> [--cdn cloudflare:ZONE_ID] [--allow-range CIDR] [--no-probe]
  python3 radar_tls.py diff [--domain DOMAIN|all]
  python3 radar_tls.py report [--domain DOMAIN|all] [--html]
  python3 radar_tls.py setup                  (which tools are missing, and how to install them)
  python3 radar_tls.py confirm aws|gcp        (a person, in their own terminal; never an agent)

Read-only. `fix` prints a draft and stops: this file has no code path that applies a change, opens a pull
request or calls a write API. State lives in ~/.config/radar (0700 folder, 0600 files), never in a repo.
"""
import argparse
import datetime
import difflib
import html
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common    # noqa: E402
import confirm   # noqa: E402
import discover  # noqa: E402
import probe     # noqa: E402
import rules     # noqa: E402
import setup_check  # noqa: E402
import subdomains  # noqa: E402

NO_LOGS = "No logs were available, client impact is unknown."
SEPARATE = ("Raising a minimum TLS version is hardening that drops old clients. It is a separate change from enabling "
            "post-quantum key exchange. Treat them as two separate fixes with separate diffs.")
STOP = ("STOP. Nothing was applied, no pull request was opened and no write API was called. "
        "Reply yes for finding %s to go further. A yes for one finding does not cover any other finding.")
PROTO_LABEL = {"1.0": "TLSv1", "1.1": "TLSv1.1", "1.2": "TLSv1.2", "1.3": "TLSv1.3"}


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------- building records ----------

def where(c):
    return "%s:%d" % (c["file"], c["line"]) if c.get("file") else "%s (%s)" % (c.get("resource"), c.get("field"))


def apply_config(rec, e):
    """Copy discovery facts into the record: named fields only, each with its tag."""
    rec["sources"] = list(e.get("sources", []))
    rec["config"] = e.get("config", [])
    d, o, eff = discover.in_effect(rec["config"])
    rec["default_setting"] = d and {"value": d["value"], "min_version": d["min_version"], "where": where(d), "tag": d["tag"]}
    rec["override_setting"] = o and {"value": o["value"], "min_version": o["min_version"], "where": where(o), "tag": o["tag"]}
    rec["in_effect"] = eff
    chosen = o or d
    if chosen and chosen.get("min_version"):
        rec["config_min_version"] = {"value": chosen["min_version"], "tag": chosen["tag"], "where": where(chosen)}
    for c in rec["config"]:
        if c["kind"] == "origin_transport":
            plain = c["value"] in ("http-only", "off", "flexible")
            rec["origin_transport"] = {"value": "http" if plain else "https" if c["value"] != "match-viewer" else None,
                                       "setting": c["value"], "tag": c["tag"], "where": where(c)}
    for k in ("group_detail", "address_count", "dns"):
        if e.get(k):
            rec[k] = e[k]
    if rec.get("group_detail"):
        rec["group"] = rec["group_detail"]["value"]
    rec["not_probed"] = e.get("not_probed")
    return rec


def note_recheck(rec):
    """Say whether the live probe agrees with the config value that is in effect."""
    cfg, eff = rec.get("config_min_version"), rec.get("in_effect")
    live = [v for v in rules.VERSIONS if rec["versions"][v]["accepted"] is True]
    if cfg and eff and live:
        agree = min(live) == cfg["value"]
        eff["live"] = "live probe %s: lowest accepted version is TLS %s, config says %s" % (
            "agrees" if agree else "disagrees", min(live), cfg["value"])
        eff["live_tag"] = "L"
    elif eff:
        eff["live"] = "not re-checked against deployed state"
        eff["live_tag"] = "U"


def min_accepted(rec):
    live = [v for v in rules.VERSIONS if rec["versions"][v]["accepted"] is True]
    return min(live) if live else "?"


# ---------- state ----------

def load(name):
    path = common.state_path(name)
    if not os.path.isfile(path) or os.path.islink(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def save_inventory(endpoints, meta):
    for cur, prev in (("inventory.json", "previous.json"), ("meta.json", "previous-meta.json")):
        p = common.state_path(cur)
        if os.path.isfile(p) and not os.path.islink(p):
            os.replace(p, common.state_path(prev))
    common.write_private(common.state_path("meta.json"), json.dumps(meta, indent=2, sort_keys=True))
    path = common.state_path("inventory.json")
    common.write_private(path, json.dumps(endpoints, indent=2, sort_keys=True))
    return path


def domain_file(which, domain):
    """Path of one domain's inventory. The name comes only from a validated domain."""
    domain = common.norm_host(domain)
    if len(domain) > 200 or common.is_ip(domain):
        raise common.RadarError("no inventory of its own for this name")
    return os.path.join(common.state_dir(common.DOMAIN_SUB), "%s-%s.json" % (which, domain))


def save_domains(endpoints, meta):
    for d in meta["claimed"]:
        if common.is_ip(d) or len(d) > 200 or any(d != p and common.under(d, p) for p in meta["claimed"]):
            continue
        path = domain_file("latest", d)
        if os.path.isfile(path) and not os.path.islink(path):
            os.replace(path, domain_file("previous", d))
        mine = [e for e in endpoints if common.under(e["host"], d)]
        common.write_private(path, json.dumps({"meta": dict(meta, scope=d, claimed=[d]), "endpoints": mine}, indent=2, sort_keys=True))


def load_domain(which, domain):
    """(endpoints, meta) for one domain, or for every stored domain with 'all'. (None, {}) when there is none."""
    if domain == "all":
        folder = common.state_dir(common.DOMAIN_SUB)
        paths = [os.path.join(folder, n) for n in sorted(os.listdir(folder)) if n.startswith(which + "-") and n.endswith(".json")]
    else:
        paths = [domain_file(which, domain)]
    eps, metas = {}, []
    for path in paths:
        if os.path.isfile(path) and not os.path.islink(path):
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            metas.append(data["meta"])
            for e in data["endpoints"]:
                eps.setdefault(e["finding_id"], e)
    if not metas:
        return None, {}
    return list(eps.values()), {"generated_at": ", ".join(sorted({m["generated_at"] for m in metas})),
                                "scope": ",".join(m["scope"] for m in metas),
                                "not_checked": list(dict.fromkeys(n for m in metas for n in m["not_checked"]))}


def everything():
    """The latest run plus the latest inventory of every stored domain; the latest run wins."""
    eps = {e["finding_id"]: e for e in load_domain("latest", "all")[0] or []}
    eps.update({e["finding_id"]: e for e in load("inventory.json") or []})
    return list(eps.values())


# ---------- rendering ----------

def table(rows, header):
    rows = [[common.clean(c, 70) for c in r] for r in rows]
    widths = [max(len(str(x)) for x in col) for col in zip(header, *rows)] if rows else [len(h) for h in header]
    fmt = "  ".join("%%-%ds" % w for w in widths)
    return [(fmt % tuple(r)).rstrip() for r in [header, ["-" * w for w in widths]] + rows]


def check_rows(rec):
    rows = []
    for v in rules.VERSIONS:
        r = rec["versions"][v]
        rows.append(["TLS " + v, r["result"], r["client"] or "none", r["tag"], r.get("note") or ""])
    neg = rec["evidence_tags"].get("negotiated_cipher", "U")
    rows.append(["normal handshake", "%s / %s" % (rec["negotiated_protocol"] or "none", rec["negotiated_cipher"] or "none"), "openssl", neg, ""])
    rows.append(["key exchange group", rec["kex_group"] or "unknown", "openssl", rec["evidence_tags"].get("kex_group", "U"), ""])
    pq = rec["pq_hybrid"]
    rows.append(["post-quantum hybrid", pq["value"], "openssl", pq["tag"], pq.get("group") or ""])
    c = rec["cert"]
    rows.append(["leaf key", "%s %s bits" % (c["key_type"], c["key_size"]) if c["key_type"] else "unknown", "openssl", c["tag"],
                 "signature " + str(c["sig_alg"]) if c["sig_alg"] else ""])
    rows.append(["leaf issuer", c["issuer"] or "unknown", "openssl", c["tag"], ""])
    rows.append(["leaf expiry", "%s (%s days)" % (c["not_after"], c["days_remaining"]) if c["not_after"] else "unknown", "openssl", c["tag"],
                 "" if c.get("name_match") is not False else "name mismatch" + (" (expected)" if rec["expected_mismatch"] else "")])
    p = rec["port80"]
    rows.append(["port 80", ("%s -> %s" % (p["status"], p["location"]) if p["location"] else str(p["status"])) if p["status"] else "no response", "curl", p["tag"],
                 p.get("note") or ("redirects to https" if p["redirect_https"] else "no https redirect")])
    h = rec["hsts"]
    rows.append(["HSTS", ("max-age=%s" % h["max_age"] if h["present"] else "not sent") if h["tag"] == "L" else "unknown", "curl", h["tag"], h.get("note", "")])
    g = rec.get("group_detail") or {"tag": "U", "basis": "not classified"}
    rows.append(["group", rec["group"] or "unknown", "dig, curl", g["tag"], g.get("basis", "")])
    o = rec["origin_direct"]
    rows.append(["origin direct", o["result"], "openssl" if o["tag"] == "L" else "none", o["tag"], o.get("note", "")])
    for key, label in (("default_setting", "default setting"), ("override_setting", "override setting")):
        s = rec.get(key)
        if s:
            rows.append([label, "%s (min TLS %s)" % (s["value"], s["min_version"]), "config", s["tag"], s["where"]])
    if rec.get("in_effect"):
        e = rec["in_effect"]
        rows.append(["in effect", e["which"], "config", e["tag"], e["reason"]])
        if e.get("live"):
            rows.append(["in effect re-check", e["live"], "probe", e["live_tag"], ""])
    if rec.get("origin_transport"):
        t = rec["origin_transport"]
        rows.append(["origin leg", t["setting"], "config", t["tag"], t["where"]])
    return rows


def render_check(rec):
    lines = ["radar tls check %s:%d   address checked and used: %s" % (rec["host"], rec["port"], rec["address_used"] or "none"),
             "Evidence: L live probe, C read from config, U unverified", ""]
    lines += table(check_rows(rec), ["check", "result", "client", "tag", "note"])
    lines += ["", "Status: %s" % rules.LABEL[rec["status"]]]
    lines += ["  - " + r for r in rec["reasons"]]
    for f in rec["findings"]:
        lines.append("Finding %s (%s, %s) [%s]" % (f["id"], f["severity"], f["kind"], f["tag"]))
    lines.append("Not checked:")
    nc = list(rec["not_checked"])
    if rec["origin_direct"]["result"] in ("not_run", "untested"):
        nc.append("origin direct: " + rec["origin_direct"]["note"])
    nc.append("IPv6 and other addresses of this name: one checked address is probed per run")
    lines += ["  - " + n for n in nc]
    return lines


def all_findings(endpoints):
    rank = {"red": 0, "amber": 1}
    rows = [(rank[f["severity"]], ep["host"], ep["port"], f) for ep in endpoints for f in ep["findings"]]
    return sorted(rows, key=lambda r: (r[0], r[1], r[2], r[3]["kind"]))


def report_parts(endpoints, meta):
    c = rules.counts(endpoints)
    def stag(s):   # tag for a summary row: the evidence behind the endpoints counted in it
        tags = {f["tag"] for e in endpoints if e["status"] == s for f in e["findings"]}
        return "U" if s == "unknown" or any(e.get("not_probed") or e.get("unreachable") for e in endpoints) and not c[s] \
            else "".join(sorted(tags)) or "L"
    summary = [[rules.LABEL[s], str(c[s]), stag(s)] for s in rules.ORDER]
    order = {s: i for i, s in enumerate(rules.ORDER)}
    ep_rows = []
    for ep in sorted(endpoints, key=lambda e: (order[e["status"]], e["host"], e["port"])):
        tags = "".join(sorted(set(ep["evidence_tags"].values()) | ({"C"} if ep["config"] else set())))
        ep_rows.append([ep["host"], str(ep["port"]), min_accepted(ep),
                        {True: "yes", False: "no", None: "?"}[ep["versions"]["1.3"]["accepted"]],
                        ep["kex_group"] or "?", "?" if ep["cert"]["days_remaining"] is None else str(ep["cert"]["days_remaining"]),
                        rules.LABEL[ep["status"]], tags])
    f_rows = [[f["id"], f["severity"], "%s:%d" % (h, p), f["reason"], f["tag"]] for _, h, p, f in all_findings(endpoints)]
    for ep in endpoints:
        if ep["status"] in ("unknown",) and not ep["findings"]:
            f_rows.append([ep["finding_id"], "unknown", "%s:%d" % (ep["host"], ep["port"]), "; ".join(ep["reasons"]), "U"])
    nc = list(meta.get("not_checked", []))
    for ep in endpoints:
        nc += ["%s:%d: %s" % (ep["host"], ep["port"], n) for n in ep["not_checked"]]
        if ep.get("not_probed"):
            nc.append("%s:%d: not probed, %s" % (ep["host"], ep["port"], ep["not_probed"]))
        elif ep["origin_direct"]["result"] in ("not_run", "untested"):
            nc.append("%s:%d: origin direct, %s" % (ep["host"], ep["port"], ep["origin_direct"]["note"]))
    return summary, ep_rows, f_rows, nc


EP_HEAD = ["host", "port", "min version", "TLS 1.3", "key exchange", "cert days", "status", "tags"]
F_HEAD = ["finding id", "severity", "endpoint", "reasons", "tag"]


def render_report(endpoints, meta):
    summary, ep_rows, f_rows, nc = report_parts(endpoints, meta)
    lines = ["radar tls report   generated %s   scope: %s" % (meta.get("generated_at"), meta.get("scope")),
             "Evidence: L live probe or list call this run, C read from config, U unverified", "", "Summary"]
    lines += table(summary, ["status", "endpoints", "tag"])
    lines += ["", "Endpoints"] + table(ep_rows, EP_HEAD)
    lines += ["", "Findings (red first)"] + (table(f_rows, F_HEAD) if f_rows else ["  none"])
    lines += ["", "Not checked"] + (["  - " + n for n in nc] or ["  - nothing skipped"])
    return lines


def render_html(endpoints, meta):
    summary, ep_rows, f_rows, nc = report_parts(endpoints, meta)
    esc = lambda v: html.escape(common.redact(common.clean(v, 400)), quote=True)   # noqa: E731

    def tbl(head, rows):
        body = "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % esc(c) for c in r) for r in rows)
        return "<table><tr>%s</tr>%s</table>" % ("".join("<th>%s</th>" % esc(h) for h in head), body)

    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>radar tls report</title>"
            "<style>body{font:14px/1.4 system-ui,sans-serif;margin:24px;max-width:1100px}table{border-collapse:collapse;margin:8px 0 20px}"
            "td,th{border:1px solid #999;padding:4px 8px;text-align:left;vertical-align:top}h2{margin-top:24px}</style></head><body>"
            "<h1>radar tls report</h1><p>Generated %s. Scope: %s. Evidence: L live, C config, U unverified.</p>"
            "<h2>Summary</h2>%s<h2>Endpoints</h2>%s<h2>Findings, red first</h2>%s<h2>Not checked</h2><ul>%s</ul></body></html>\n"
            % (esc(meta.get("generated_at")), esc(meta.get("scope")),
               tbl(["status", "endpoints", "tag"], summary),
               tbl(EP_HEAD, ep_rows), tbl(F_HEAD, f_rows), "".join("<li>%s</li>" % esc(n) for n in nc)))


# ---------- modes ----------

def cmd_check(a, log):
    host, port = common.parse_endpoint(a.endpoint)
    log["scope"] = "%s:%d" % (host, port)
    origin = None
    if a.origin:
        origin = common.norm_host(a.origin)
        if not common.is_ip(origin):
            raise common.RadarError("--origin must be an address typed by the user")
    rec = probe.probe(host, port, common.parse_ranges(a.allow_range), origin, [common.norm_host(s) for s in a.platform_suffix])
    log["endpoints"] = [rec]
    common.out("\n".join(render_check(rec)))
    return 0


def cmd_inventory(a, log):
    log["scope"] = ",".join(common.clean(s, 80) for s in a.scope)
    allow = common.parse_ranges(a.allow_range)
    typed = {}
    for item in a.origin:
        h, _, addr = item.partition("=")
        addr = common.norm_host(addr)
        if not common.is_ip(addr):
            raise common.RadarError("--origin takes HOST=ADDRESS")
        typed[common.norm_host(h)] = addr
    scope = discover.parse_scope(a.scope)
    typed_hosts, claimed = discover.claimed_names(scope)
    notes, cloud = [], list(a.cloud)
    if a.no_cloud:
        cloud = []
        notes.append("live cloud state: turned off with --no-cloud")
    elif not cloud:
        cloud = confirm.sources(notes, max_targets=a.max_targets)
    names = []
    if a.no_subdomains:
        notes.append("subdomains: lookups turned off with --no-subdomains")
    else:
        names = subdomains.find(claimed, notes, scope["zones"])
    if a.orca_json:
        names = names + subdomains.orca_import(a.orca_json, claimed, notes)
    else:
        notes.append("orca: off (needs --orca-json with a saved result, see SKILL.md; setup: mcp-docs.orca.security)")
        if subdomains.tool("orca-cli"):
            notes.append("orca: orca-cli is installed but it is a scanner, so this tool never runs it")
    by_key = {}                                # one name can come from a lookup and from Orca
    for e in names:
        m = by_key.setdefault((e["host"], e["port"]), {"host": e["host"], "port": e["port"], "sources": [], "config": []})
        m["sources"] += e["sources"]
        m["config"] += e["config"]
    disc = discover.discover(a.scope, a.config_dir, cloud, a.cdn, names=list(by_key.values()), say=common.out)
    disc["not_checked"] = disc["not_checked"] + notes
    subdomains.classify(disc, typed_hosts)
    todo = [e for e in disc["endpoints"] if not e.get("not_probed")]
    common.out("Endpoints found: %d. To probe: %d. Not probed: %d." % (len(disc["endpoints"]), len(todo), len(disc["endpoints"]) - len(todo)))
    if len(todo) > a.max_hosts:
        raise common.RadarError("%d hosts to probe is over the limit of %d; raise it with --max-hosts" % (len(todo), a.max_hosts))
    hints = dict(disc["dns_origins"])          # host -> address seen in a DNS record or the repo: a hint, not a target
    for o in disc["repo_origins"]:
        for h in o["hosts"]:
            hints.setdefault(h, o["address"])
    listed = set(disc["live_addresses"])       # addresses the named cloud account listed in this run
    suffixes = [common.norm_host(x) for x in a.platform_suffix]
    endpoints = []
    for e in disc["endpoints"]:
        rec = apply_config(probe.new_record(e["host"], e["port"]), e)
        if rec["not_probed"] or a.no_probe:
            rec["not_probed"] = rec["not_probed"] or "--no-probe was given"
            rec = probe.finish(rec)
        else:
            origin, hint = typed.get(e["host"]), hints.get(e["host"])
            if not origin and a.origin_check and hint in listed:
                origin = hint
            elif not origin and hint:
                rec["origin_direct"] = {"result": "untested", "tag": "U",
                                        "note": "an origin address appears only in a DNS record or the repo and was not listed by a named "
                                                "cloud account in this run; it may belong to someone else, so it was not probed"}
            try:
                rec = probe.probe(e["host"], e["port"], allow, origin, suffixes, rec=rec)
            except Exception as err:      # one host's failure marks that host only
                rec = apply_config(probe.new_record(e["host"], e["port"]), e)
                rec["not_probed"] = "probe failed (%s)" % type(err).__name__
                rec["not_checked"].append("all probes: " + rec["not_probed"])
                rec = probe.finish(rec)
        note_recheck(rec)
        endpoints.append(rec)
    log["endpoints"] = endpoints
    meta = {"generated_at": now_iso(), "scope": log["scope"], "not_checked": disc["not_checked"], "claimed": disc["claimed"],
            "certificates": disc["certificates"], "live_address_count": {"value": len(disc["live_addresses"]), "tag": "L" if cloud else "U"}}
    path = save_inventory(endpoints, meta)
    save_domains(endpoints, meta)
    c = rules.counts(endpoints)
    common.out("Status counts: " + ", ".join("%s %d" % (rules.LABEL[s], c[s]) for s in rules.ORDER))
    common.out("Inventory: " + path)
    return 0


def cmd_report(a, log):
    endpoints, meta = load_domain("latest", a.domain) if a.domain else (load("inventory.json"), load("meta.json") or {})
    if endpoints is None:
        common.out("No inventory yet. Run inventory first.")
        return 1
    log["scope"], log["endpoints"] = meta.get("scope", ""), endpoints
    common.out("\n".join(render_report(endpoints, meta)))
    if a.html:
        path = common.state_path("report.html")
        common.write_private(path, render_html(endpoints, meta))
        common.out("\nPage (local file, not published): " + path)
    return 0


def cmd_diff(a, log):
    if a.domain:
        cur, prev = load_domain("latest", a.domain)[0], load_domain("previous", a.domain)[0]
        if a.domain == "all" and prev is not None:      # a domain inventoried once has nothing to compare with
            stored = load_domain("previous", "all")[1]["scope"].split(",")
            cur = [e for e in cur if any(common.under(e["host"], d) for d in stored)]
    else:
        cur, prev = load("inventory.json"), load("previous.json")
    if cur is None:
        common.out("No inventory yet. Run inventory first.")
        return 1
    log["endpoints"] = cur
    if prev is None:
        common.out("No previous inventory to compare with.")
        return 0
    old, new = {e["finding_id"]: e for e in prev}, {e["finding_id"]: e for e in cur}
    rows = []
    for k in sorted(new.keys() - old.keys(), key=lambda k: new[k]["host"]):
        rows.append(["added", "%s:%d" % (new[k]["host"], new[k]["port"]), "", rules.LABEL[new[k]["status"]], "; ".join(new[k]["reasons"]), "L"])
    for k in sorted(old.keys() - new.keys(), key=lambda k: old[k]["host"]):
        rows.append(["removed", "%s:%d" % (old[k]["host"], old[k]["port"]), rules.LABEL[old[k]["status"]], "", "; ".join(old[k]["reasons"]), "U"])
    for k in sorted(new.keys() & old.keys(), key=lambda k: new[k]["host"]):
        o, n = old[k], new[k]
        if o["status"] != n["status"]:
            rows.append(["status changed", "%s:%d" % (n["host"], n["port"]), rules.LABEL[o["status"]], rules.LABEL[n["status"]],
                         "was: %s; now: %s" % ("; ".join(o["reasons"]), "; ".join(n["reasons"])), "L"])
        oi, ni = {f["id"] for f in o["findings"]}, {f["id"] for f in n["findings"]}
        for f in n["findings"]:
            if f["id"] not in oi:
                rows.append(["finding opened", "%s:%d" % (n["host"], n["port"]), "", f["id"], f["reason"], f["tag"]])
        for f in o["findings"]:
            if f["id"] not in ni and rules.disproved(n, f["kind"]):
                rows.append(["finding closed", "%s:%d" % (n["host"], n["port"]), f["id"], "", f["reason"], "L"])
            elif f["id"] not in ni:
                rows.append(["finding unverified", "%s:%d" % (n["host"], n["port"]), f["id"], "",
                             "no longer observed, but this run has no evidence that it is fixed: " + f["reason"], "U"])
    common.out("radar tls diff   latest against previous")
    common.out("\n".join(table(rows, ["change", "endpoint", "old", "new", "reasons", "tag"])) if rows else "No changes.")
    return 0


# ---------- fix: draft only ----------

def new_value(c, issue):
    """The replacement value for one setting and one issue, or None when no correct draft is known.

    Chosen by directive and by issue. A value that would be invalid for the directive, or equal to the current one,
    is never returned: the caller then says so and drafts nothing.
    """
    kind, value, directive = c["kind"], c["value"], c.get("directive")
    legacy = issue.startswith("tls1.") and issue.endswith("-accepted")     # raise the floor to 1.2
    want13 = issue == "no-tls13"                                           # turn TLS 1.3 on
    new = None
    if kind == "origin_transport" and issue == "origin-unencrypted":
        new = {"http-only": "https-only", "off": "strict", "flexible": "strict"}.get(value)
    elif kind == "protocols" and (legacy or want13):
        new = {"nginx_ssl_protocols": "TLSv1.2 TLSv1.3", "apache_sslprotocol": "-all +TLSv1.2 +TLSv1.3",
               "caddy_protocols": "tls1.2 tls1.3",
               "haproxy_ssl_min_ver": "TLSv1.2" if legacy else None}.get(directive)   # a minimum cannot switch 1.3 on
    elif kind == "tls_policy" and value.startswith("ELBSecurityPolicy"):
        new = "ELBSecurityPolicy-TLS13-1-2-2021-06" if legacy or want13 else None
    elif kind == "tls_policy" and legacy:                                  # plain minimum settings: only the floor moves
        if re.fullmatch(r"TLSv1(\.[01])?(_\d{4})?", value) or value == "SSLv3":
            new = "TLSv1.2_2021"
        elif re.fullmatch(r"TLS_1_[01]", value):
            new = "TLS_1_2"
        elif re.fullmatch(r"1\.[01]", value):
            new = "1.2"
    return new if new and new != value else None


def draft_diff(c, new):
    """Unified diff for one line, no context lines. The file is read as text, never written."""
    root = os.path.realpath(c["repo"])
    full = os.path.realpath(os.path.join(root, c["file"]))
    if not full.startswith(root + os.sep) or os.path.islink(os.path.join(root, c["file"])) or discover.denied(os.path.basename(full)):
        raise common.RadarError("the file is outside the repo, a symlink or a file that may hold secrets; no diff drafted")
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().split("\n")
    except OSError:
        raise common.RadarError("the file could not be read; no diff drafted")
    i = c["line"] - 1
    if i >= len(lines) or c["value"] not in lines[i]:
        raise common.RadarError("the file changed since the inventory; run inventory again")
    after = list(lines)
    after[i] = lines[i].replace(c["value"], new, 1)
    text = "\n".join(difflib.unified_diff(lines, after, "a/" + c["file"], "b/" + c["file"], n=0, lineterm=""))
    if common.has_secret(text):
        raise common.RadarError("a line in the draft looks like a secret; diff withheld")
    return text


def recheck(ep, kind, allow):
    """One live check of the finding. Returns (state, text, tag); state is 'stands', 'gone' or 'unknown'."""
    if ep.get("not_probed"):
        return "unknown", "not re-checked: this endpoint is not probed (%s)" % ep["not_probed"], "U"
    openssl = common.openssl_bin()
    addrs = common.resolve(ep["host"])
    if not openssl or not addrs or not all(common.address_ok(x, allow)[0] for x in addrs):
        return "unknown", "not re-checked: name does not resolve to an allowed address", "U"
    m = re.match(r"tls(1\.[01])-accepted", kind)
    v = m.group(1) if m else "1.3" if kind == "no-tls13" else None
    if v:
        r = probe.check_version(openssl, ep["host"], addrs[0], ep["port"], v, probe.capabilities(openssl))
        if r["accepted"] is None:
            return "unknown", "not re-checked: TLS %s %s (%s)" % (v, r["result"], r["note"]), "U"
        still = r["accepted"] if m else not r["accepted"]
        return ("stands" if still else "gone",
                "TLS %s is %s right now, so the finding %s" % (v, r["result"], "stands" if still else "no longer reproduces"), "L")
    if kind in ("rsa-under-3072", "cert-expiring"):
        base, _ = probe.attempt(probe.openssl_argv(openssl, addrs[0], ep["port"], ep["host"]), probe._p_openssl)
        if not base.get("cert") or base["cert"].get("key_type") is None:
            return "unknown", "not re-checked: the leaf certificate could not be read", "U"
        now = dict(ep, cert=dict(base["cert"], tag="L"))
        if any(i["kind"] == kind for i in rules.issues(now)):
            return "stands", "the leaf certificate read right now shows the finding stands", "L"
        if rules.disproved(now, kind):
            return "gone", "the leaf certificate read right now shows the finding no longer reproduces", "L"
        return "unknown", "not re-checked: the certificate was read but the value this finding depends on was not", "U"
    return "unknown", "not re-checked: this finding cannot be re-checked with one handshake from here", "U"


def cmd_fix(a, log):
    endpoints = everything()
    log["scope"] = common.clean(a.finding_id, 40)
    hit = [(ep, f) for ep in (endpoints or []) for f in ep["findings"] if f["id"] == a.finding_id]
    if not hit:
        common.out("Finding %s was not found in the latest inventory." % common.clean(a.finding_id, 40))
        for ep in endpoints or []:
            if ep["finding_id"] == a.finding_id:
                common.out("That id is an endpoint. Its findings: " + (", ".join(f["id"] for f in ep["findings"]) or "none"))
        return 1
    ep, f = hit[0]
    log["endpoints"] = [ep]
    kind = f["kind"]
    target = "%s:%d" % (ep["host"], ep["port"])
    o = common.out
    o("radar tls fix %s   %s   %s (%s) [%s]" % (f["id"], target, f["reason"], f["severity"], f["tag"]))

    o("\n1. Where the setting lives")
    wanted = ("origin_transport",) if kind == "origin-unencrypted" else ("tls_policy", "protocols") \
        if kind.startswith("tls1") or kind == "no-tls13" else ()
    places = [c for c in ep["config"] if c["kind"] in wanted]
    eff = ep.get("in_effect") or {}
    chosen = None
    for c in places:
        active = wanted == ("origin_transport",) or c["scope"] == eff.get("which")
        chosen = chosen or (c if active else None)
        o("  - %s = %s   scope %s%s [%s]" % (where(c), c["value"], c["scope"], ", in effect by config" if active else "", c["tag"]))
    if not places:
        o("  - not located: no repo, config directory or named cloud account in the inventory sets this [U]")
    state, text, tag = ("unknown", "not re-checked: --no-probe was given", "U") if a.no_probe \
        else recheck(ep, kind, common.parse_ranges(a.allow_range))
    o("  - deployed state: %s [%s]" % (text, tag))
    if state == "gone":
        o("\nThe finding no longer reproduces, so nothing is drafted: no diff, no validation step, no rollback.")
        o("Run inventory again to refresh the record.")
        o("\n" + STOP % f["id"])
        return 0
    if state == "unknown":
        o("  - the draft below rests on the inventory, not on a fresh check; confirm the finding before using it [U]")

    o("\n2. Who breaks")
    removed = [PROTO_LABEL[v] for v in ("1.0", "1.1")] if kind.startswith("tls1") else []
    counts = None
    if a.cdn and removed:
        try:
            counts = discover.tls_version_counts(a.cdn)
        except common.RadarError as e:
            o("  - count query not available: %s [U]" % e)
    if counts and sum(counts.values()):
        total = sum(counts.values())
        hit_n = sum(n for k, n in counts.items() if k in removed)
        o("  - %.3f%% of requests in the last 7 days used %s: %d of %d requests (counts only, from the named zone) [L]"
          % (100.0 * hit_n / total, " or ".join(removed), hit_n, total))
    else:
        o("  - " + NO_LOGS + " [U]")

    o("\n3. Smallest diff (draft, not written anywhere)")
    new = new_value(chosen, kind) if chosen else None
    if chosen and new and chosen.get("file"):
        try:
            o(draft_diff(chosen, new))
        except common.RadarError as e:
            o("  - %s" % e)
            new = None
    elif chosen and new:
        o("  request body for %s, not sent:" % chosen.get("field"))
        o("  " + json.dumps({"resource": chosen.get("resource"), chosen.get("field", "setting"): new}))
        if new == "strict":
            o("  note: strict makes the CDN check the origin's certificate, so the origin needs a valid one first")
    elif kind == "rsa-under-3072":
        o("  - no config diff: reissue the leaf certificate with an ECDSA P-256 key or an RSA key of 3072 bits or more")
    elif kind == "cert-expiring":
        o("  - no config diff: renew the leaf certificate, then check that automatic renewal is on")
    elif kind == "dangling-cname":
        o("  - no config diff: remove the DNS record, or point it at a target you still own")
    elif kind == "origin-reachable-directly":
        o("  - no config diff drafted: restrict the origin's inbound rule on port %d to the CDN's published ranges, or require "
          "authenticated origin pulls" % ep["port"])
    else:
        o("  - no diff drafted: the setting was not located, or its value is not one this tool can safely rewrite")

    o("\n4. Validation after the change")
    o("  python3 %s check %s" % (os.path.abspath(__file__), target))
    expect = {"tls1.0-accepted": "the TLS 1.0 row reads refused [L]", "tls1.1-accepted": "the TLS 1.1 row reads refused [L]",
              "no-tls13": "the TLS 1.3 row reads accepted [L]", "rsa-under-3072": "the leaf key row shows ECDSA or RSA 3072 or more",
              "cert-expiring": "the leaf expiry row shows more than 30 days", "origin-unencrypted": "run inventory again: no origin leg finding",
              "origin-reachable-directly": "with --origin ADDRESS, the origin direct row reads no_answer [L]"}
    o("  expected: %s, and finding %s is gone" % (expect.get(kind, "the finding is gone"), f["id"]))

    o("\n5. Rollback")
    if chosen and new:
        o("  restore %s to the value: %s" % (where(chosen), chosen["value"]))
    else:
        o("  nothing to roll back: no setting change was drafted")
    o("\n6. " + SEPARATE)
    o("\n7. " + STOP % f["id"])
    return 0


def cmd_confirm(a, log):
    log["scope"] = a.provider
    return confirm.confirm(a.provider)


def log_line(mode, log, result):
    eps = log.get("endpoints") or []
    c = rules.counts(eps)
    return "%s tls mode=%s scope=%s endpoints=%d %s unreachable=%d result=%s" % (
        now_iso(), mode, re.sub(r"\s+", "_", common.clean(log.get("scope") or "-", 300)) or "-", len(eps),
        " ".join("%s=%d" % (s, c[s]) for s in rules.ORDER), sum(1 for e in eps if e.get("unreachable")),
        re.sub(r"\s+", "_", common.clean(result, 160)))


def cmd_setup(a, log):
    for line in setup_check.lines(setup_check.check()):
        common.out(line)
    return 0


def need_tools():
    """Without openssl nothing can be probed. Any other missing tool leaves gaps, so say so and carry on."""
    todo = [r for r in setup_check.check() if r["required"] and r["state"] != "ok"]
    if any(r["name"] == "openssl" and r["state"] == "missing" for r in todo):
        raise common.RadarError("openssl is not installed; run setup for the install steps")
    if todo:
        common.out("Some results will be missing: %s. Run setup for the install steps."
                   % ", ".join("%s is %s" % (r["name"], "too old" if r["state"] == "old" else "missing") for r in todo), sys.stderr)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="radar_tls.py", description="radar tls (read-only)")
    sub = ap.add_subparsers(dest="mode", required=True)
    p = sub.add_parser("inventory")
    p.add_argument("scope", nargs="*")
    p.add_argument("--config-dir")
    p.add_argument("--cloud", action="append", default=[])
    p.add_argument("--no-cloud", action="store_true")
    p.add_argument("--max-targets", type=int, default=confirm.MAX_TARGETS)
    p.add_argument("--no-subdomains", action="store_true")
    p.add_argument("--orca-json", metavar="FILE")
    p.add_argument("--cdn")
    p.add_argument("--origin", action="append", default=[], metavar="HOST=ADDR")
    p.add_argument("--origin-check", action="store_true")
    p.add_argument("--allow-range", action="append", default=[])
    p.add_argument("--platform-suffix", action="append", default=[])
    p.add_argument("--max-hosts", type=int, default=common.MAX_HOSTS)
    p.add_argument("--no-probe", action="store_true")
    p = sub.add_parser("check")
    p.add_argument("endpoint")
    p.add_argument("--origin")
    p.add_argument("--allow-range", action="append", default=[])
    p.add_argument("--platform-suffix", action="append", default=[])
    p = sub.add_parser("fix")
    p.add_argument("finding_id")
    p.add_argument("--cdn")
    p.add_argument("--allow-range", action="append", default=[])
    p.add_argument("--no-probe", action="store_true")
    p = sub.add_parser("diff")
    p.add_argument("--domain")
    p = sub.add_parser("confirm")
    p.add_argument("provider", choices=("aws", "gcp"))
    sub.add_parser("setup")
    p = sub.add_parser("report")
    p.add_argument("--domain")
    p.add_argument("--html", action="store_true")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        if e.code:
            common.append_log(log_line("usage", {}, "fail:bad_arguments"))
        raise
    log, result, rc = {}, "ok", 0
    try:
        if a.mode in ("inventory", "check", "fix") and not getattr(a, "no_probe", False):
            need_tools()
        rc = {"inventory": cmd_inventory, "check": cmd_check, "fix": cmd_fix, "diff": cmd_diff, "report": cmd_report,
              "confirm": cmd_confirm, "setup": cmd_setup}[a.mode](a, log)
        if rc:
            result = "fail:nothing_to_do"
    except common.RadarError as e:
        result, rc = "fail:%s" % e, 2
        common.out("refused: %s" % e, sys.stderr)
    except Exception as e:   # the run log still gets its line; no traceback text, it could carry file content
        result, rc = "fail:%s" % type(e).__name__, 3
        common.out("failed: %s" % type(e).__name__, sys.stderr)
    finally:
        try:
            common.append_log(log_line(a.mode, log, result))
        except (common.RadarError, OSError) as e:
            common.out("run log not written: %s" % (e if isinstance(e, common.RadarError) else type(e).__name__), sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
