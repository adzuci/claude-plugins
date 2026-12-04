"""radar tls subdomains: passive lookups for a typed domain, DNS checks on what comes back, and the Orca import.

No brute force, no wordlists, no zone transfers. Everything returned by a service or a file is untrusted data.
"""
import concurrent.futures
import json
import os
import re
import shutil
import tempfile
import urllib.parse
import urllib.request

import common
import discover

CT_HOST = "crt.sh"                      # fixed; only a typed domain is sent
CT_TIMEOUT, TOOL_TIMEOUT = 60, 300      # seconds
MAX_REPLY = 20 * 1024 * 1024
MAX_LOOKUPS = 1000                      # names checked in DNS per run
INTERNAL = ("local", "localhost", "internal", "corp", "lan", "home", "intranet", "private", "arpa", "test", "invalid", "onion")
INTERNAL_LABELS = {"corp", "internal", "intranet", "lan", "local", "private"}      # anywhere in the name
PASSIVE = {"ct:" + CT_HOST, "subfinder"}
INSTALL = "brew install subfinder"
NAME_RE = re.compile(r"(?<![\w.*@-])[a-z0-9_*][a-z0-9_*.-]{2,252}", re.I)


def ct_fetch(domain):
    url = "https://%s/?%s" % (CT_HOST, urllib.parse.urlencode({"q": "%." + domain, "output": "json"}))
    with discover.cdn_opener().open(urllib.request.Request(url, headers={"User-Agent": "radar-tls"}), timeout=CT_TIMEOUT) as resp:
        raw = resp.read(MAX_REPLY + 1)
    if len(raw) > MAX_REPLY:
        raise common.RadarError("the reply was too large")
    return json.loads(raw.decode("utf-8", "replace"))


def tool(name):
    return shutil.which(name, path=common.TOOL_PATH + ":" + os.path.expanduser("~/go/bin"))


def tool_argv(binary, domain):
    return [binary, "-silent", "-duc", "-d", domain]       # passive by default; -duc turns its update check off


def run_tool(binary, domain, runner):
    """Run with an empty home folder, so saved API keys and settings are out of reach."""
    with tempfile.TemporaryDirectory(prefix="radar-") as home:
        env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": home, "XDG_CONFIG_HOME": home, "XDG_CACHE_HOME": home}
        rc, out, _ = runner(tool_argv(binary, domain), TOOL_TIMEOUT, env)
    if rc != 0:
        raise common.RadarError("failed or timed out")
    return NAME_RE.findall(out)


def keep(raw, domain):
    """A valid name under the typed domain, or None. Wildcard entries are dropped."""
    try:
        host = common.norm_host(raw)
    except common.RadarError:
        return None
    return host if common.under(host, domain) and not common.is_ip(host) else None


def registered(name):
    """example.com or example.co.uk, not a host under one."""
    parent = name.split(".", 1)[-1]
    return name.count(".") == 1 or (name.count(".") == 2 and not discover.claimable(parent) and not discover.provider_shared(parent))


def lookup_domains(claimed, zones=()):
    """What may be sent out: typed zones and typed registered domains, never an internal name."""
    ok = [d for d in claimed if "." in d and not common.is_ip(d) and (d in zones or registered(d))
          and d.rsplit(".", 1)[-1] not in INTERNAL and not INTERNAL_LABELS & set(d.split("."))]
    return [d for d in ok if not any(d != p and common.under(d, p) for p in ok)]


def find(claimed, not_checked, zones=(), say=common.out, runner=common.run, fetch=None):
    """Endpoints for names found under each typed domain. Says which services get the domain before the first lookup."""
    fetch, found = fetch or ct_fetch, {}
    name = "subfinder" if tool("subfinder") else None
    domains = lookup_domains(claimed, zones)
    for d in sorted(set(claimed) - set(domains)):
        not_checked.append("subdomains of %s: not looked up (only a zone: item or a registered domain is, never an internal name or one covered by its parent)" % d)
    if not domains:
        return []
    say("Sending %s to: %s%s. Turn this off with --no-subdomains." % (
        ", ".join(domains), CT_HOST + " (certificate transparency)",
        ", and the public sources that %s queries" % name if name else ""))
    if not name:
        not_checked.append("subdomains: subfinder not installed, so only certificate transparency was used; "
                           "to install it yourself: " + INSTALL)
    for d in domains:
        for source in ["ct:" + CT_HOST] + ([name] if name else []):
            try:
                if source == name:
                    raw = run_tool(tool(name), d, runner)
                else:
                    raw = [n for row in fetch(d) for k in ("name_value", "common_name") for n in str(row.get(k) or "").split("\n")]
            except Exception as e:       # one source failing never stops the inventory
                not_checked.append("subdomains of %s: %s %s" % (d, source, e if isinstance(e, common.RadarError) else "could not be read"))
                continue
            for host in {keep(n, d) for n in raw} - {None}:
                e = found.setdefault(host, {"host": host, "port": 443, "sources": [], "config": []})
                e["sources"].append(source)
    return [found[h] for h in sorted(found)]


# ---------- DNS checks: third-party hosting and dangling records ----------

def dns_lookup(host):
    """{'status': ok|nxdomain|nodata|unknown, 'cnames': [...]} from dig."""
    cnames, status = [], "unknown"
    if not os.path.isfile(common.DIG):
        return {"status": status, "cnames": cnames}
    for rtype in ("A", "AAAA"):
        rc, out, _ = common.run([common.DIG, "+noall", "+comments", "+answer", "+time=3", "+tries=1", host, rtype])
        m = re.search(r"status: (\w+)", out)
        if rc != 0 or not m or m.group(1) not in ("NOERROR", "NXDOMAIN"):
            return {"status": "unknown", "cnames": []}
        cnames = [common.clean(t, 253).rstrip(".").lower() for t in re.findall(r"^\S+\s+\d+\s+IN\s+CNAME\s+(\S+)", out, re.M)]
        if m.group(1) == "NXDOMAIN":     # with a CNAME in the answer, it is the target that does not exist
            return {"status": "nxdomain", "cnames": cnames}
        if re.search(r"^\S+\s+\d+\s+IN\s+(?:A|AAAA)\s", out, re.M):
            return {"status": "ok", "cnames": cnames}
        status = "nodata"
    return {"status": status, "cnames": cnames}


def outside(cnames, claimed, own):
    """The first CNAME target that is not under a typed domain, the account's own, or on a known CDN. None when all are."""
    for c in cnames:
        mine = c in own or (c.startswith("dualstack.") and c[10:] in own)
        if not mine and not any(common.under(c, d) for d in list(claimed) + list(discover.PROVIDERS["cdn_cname_suffixes"])):
            return c
    return None


def classify(disc, typed, lookup=None):
    """Mark third-party hosted and dangling names, and drop looked-up names that do not resolve. Edits disc in place."""
    lookup = lookup or dns_lookup
    own = {e["host"] for e in disc["endpoints"] if e.get("claimed")}
    todo = [e for e in disc["endpoints"] if not e.get("not_probed") and not e.get("claimed") and not common.is_ip(e["host"])]
    todo.sort(key=lambda e: (e["host"] not in typed, set(e["sources"]) <= PASSIVE))     # typed and listed names first
    for e in todo[MAX_LOOKUPS:]:
        e["not_probed"] = "over the limit of %d DNS lookups in one run" % MAX_LOOKUPS
    todo, gone = todo[:MAX_LOOKUPS], set()
    with concurrent.futures.ThreadPoolExecutor(common.MAX_PARALLEL) as pool:
        answers = list(pool.map(lambda e: lookup(e["host"]), todo))
    for e, r in zip(todo, answers):
        user = e["host"] in typed
        if r["status"] == "unknown":
            if not user:
                e["not_probed"] = "its DNS record could not be checked for third-party hosting"
            continue
        dangling = r["status"] == "nxdomain" and bool(r["cnames"])
        e["dns"] = {"dangling": dangling, "target": r["cnames"][-1] if r["cnames"] else None, "tag": "L"}
        third = outside(r["cnames"], disc["claimed"], own)
        if dangling:
            e["not_probed"] = "dangling CNAME, its target does not exist"
        elif r["status"] != "ok" and set(e["sources"]) <= PASSIVE:
            gone.add(id(e))
        elif third and not user:
            e["dns"]["third_party"] = third
            e["not_probed"] = "third-party hosted, its CNAME points to %s; type the name in the scope to probe it" % third
    if gone:
        disc["not_checked"].append("subdomains: %d names found in lookups do not resolve and were dropped" % len(gone))
        disc["endpoints"] = [e for e in disc["endpoints"] if id(e) not in gone]


# ---------- Orca: a saved result only ----------

TLS_VALUE = re.compile(r"(?:TLS|SSL)[ _v]*[123](?:[._][0-3])?", re.I)


def orca_import(path, claimed, not_checked):
    """Hostnames under a typed domain, and TLS version values next to them, from a saved Orca JSON result.

    Orca's docs do not publish the result fields, so nothing is read by field name. Every other value is discarded.
    """
    found, dropped = {}, 0
    try:
        if not os.path.isfile(path) or discover.denied(os.path.basename(path)) or discover.forbidden_root(os.path.realpath(path)):
            raise common.RadarError("not a file this tool may open")
        if os.path.getsize(path) > discover.MAX_FILE * 10:
            raise common.RadarError("the file is over 10 MB")
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            stack = [json.load(fh)]
        while stack:
            node = stack.pop()
            values = list(node.values()) if isinstance(node, dict) else node if isinstance(node, list) else []
            stack += [v for v in values if isinstance(v, (dict, list))]
            texts = [v.strip() for v in values if isinstance(v, str) and len(v) < 2000]
            hosts = set()
            for t in texts:
                if re.match(r"https?://", t):
                    try:
                        t = urllib.parse.urlsplit(t).hostname or ""
                    except ValueError:
                        continue
                host = next((k for k in (keep(t, d) for d in claimed) if k), None)
                if host:
                    hosts.add(host)
                elif re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,24}", t):
                    dropped += 1
            for h in hosts:
                e = found.setdefault(h, {"host": h, "port": 443, "sources": ["orca"], "config": []})
                for t in {t for t in texts if len(hosts) == 1 and isinstance(node, dict) and TLS_VALUE.fullmatch(t)}:
                    e["config"].append({"kind": "orca_tls", "value": common.clean(t, 20), "min_version": None, "scope": "import", "tag": "C",
                                        "source": "orca", "resource": "saved Orca result", "field": "TLS value beside the hostname"})
        not_checked.append("orca: %d hostnames kept from the saved result, %d name-like values outside the typed domains discarded"
                           % (len(found), dropped))
    except (common.RadarError, OSError, ValueError, RecursionError) as e:
        not_checked.append("orca: the saved result could not be used (%s)" % (e if isinstance(e, common.RadarError) else "not readable JSON"))
    return [found[h] for h in sorted(found)]
