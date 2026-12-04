"""Status table and stable ids for radar tls. Pure functions, no I/O."""
import hashlib

ORDER = ["red", "amber", "unknown", "green", "green_plus"]   # worst first
LABEL = {"red": "red", "amber": "amber", "unknown": "unknown", "green": "green", "green_plus": "green plus"}
VERSIONS = ("1.0", "1.1", "1.2", "1.3")


def _h(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]


def endpoint_id(host, port):
    """Stable per endpoint: host, port and the fixed type 'endpoint'. Used to match runs in diff."""
    return "ep-" + _h("%s:%s|endpoint" % (str(host).lower().rstrip("."), port))


def issue_id(host, port, kind):
    """Stable per issue: host, port and issue kind. No date, no ordering."""
    return "tls-" + _h("%s:%s|%s" % (str(host).lower().rstrip("."), port, kind))


def _ver(ep, v):
    return (ep.get("versions") or {}).get(v) or {}


def issues(ep):
    """Red and amber issues for one endpoint record, each with its own stable id and evidence tag."""
    host, port = ep.get("host"), ep.get("port")
    found = []

    def add(kind, sev, reason, tag):
        found.append({"id": issue_id(host, port, kind), "kind": kind, "severity": sev,
                      "reason": reason, "tag": tag})

    cfg = ep.get("config_min_version") or {}
    for v in ("1.0", "1.1"):
        r = _ver(ep, v)
        if r.get("accepted") is True:
            add("tls%s-accepted" % v, "red", "TLS %s is accepted (client %s)" % (v, r.get("client")), r.get("tag", "L"))
        elif r.get("accepted") is None and cfg.get("value") and cfg["value"] <= v:
            add("tls%s-accepted" % v, "red",
                "config sets minimum TLS %s, so TLS %s is allowed; not verified by a probe" % (cfg["value"], v),
                cfg.get("tag", "C"))
    ot = ep.get("origin_transport") or {}
    if ot.get("value") == "http":
        add("origin-unencrypted", "red", "traffic to the origin is sent unencrypted", ot.get("tag", "C"))

    v12, v13 = _ver(ep, "1.2"), _ver(ep, "1.3")
    lower_open = any(_ver(ep, v).get("accepted") is True for v in ("1.0", "1.1"))
    if v12.get("accepted") is True and v13.get("accepted") is False and not lower_open:
        add("no-tls13", "amber", "TLS 1.2 is the minimum and TLS 1.3 is not accepted", v13.get("tag", "L"))
    cert = ep.get("cert") or {}
    if cert.get("key_type") == "RSA" and isinstance(cert.get("key_size"), int) and cert["key_size"] < 3072:
        add("rsa-under-3072", "amber", "leaf key is RSA %d bits, under 3072" % cert["key_size"], cert.get("tag", "L"))
    days = cert.get("days_remaining")
    if isinstance(days, int) and days <= 30:
        add("cert-expiring", "amber",
            "certificate expired %d days ago" % -days if days < 0 else "certificate expires in %d days" % days,
            cert.get("tag", "L"))
    od = ep.get("origin_direct") or {}
    if od.get("result") == "answered":
        add("origin-reachable-directly", "amber", "origin reachable directly, around the CDN", od.get("tag", "L"))
    dns = ep.get("dns") or {}
    if dns.get("dangling") is True:
        add("dangling-cname", "amber", "CNAME points to %s, which does not exist; someone else may be able to claim it"
            % dns.get("target"), dns.get("tag", "L"))
    return found


def status(ep):
    """Return (status, reasons). Worst status wins; green needs TLS 1.0 and 1.1 verified refused."""
    found = issues(ep)
    reasons = ["%s [%s]" % (i["reason"], i["tag"]) for i in found]
    if any(i["severity"] == "red" for i in found):
        return "red", reasons
    notes = []
    for v in ("1.0", "1.1"):
        r = _ver(ep, v)
        if r.get("accepted") is False and r.get("tag") != "L":
            notes.append("TLS %s refusal is not verified live [U]" % v)
        elif r.get("accepted") is None:
            notes.append("TLS %s %s: %s [U]" % (v, r.get("result") or "untested", r.get("note") or "no result"))
    if any(i["severity"] == "amber" for i in found):
        return "amber", reasons + notes
    if ep.get("unreachable"):
        return "unknown", reasons + ["endpoint unreachable after one retry [U]"]
    if ep.get("not_probed"):
        return "unknown", reasons + ["not probed: %s [U]" % ep["not_probed"]]
    if notes:
        return "unknown", reasons + notes
    v12, v13 = _ver(ep, "1.2"), _ver(ep, "1.3")
    if v12.get("accepted") is None or v13.get("accepted") is None or v12.get("tag") != "L" or v13.get("tag") != "L":
        return "unknown", reasons + ["TLS 1.2 or 1.3 result missing or not verified live [U]"]
    if v13.get("accepted") is False:
        return "unknown", reasons + ["no TLS version was accepted [L]"]
    cert = ep.get("cert") or {}
    if cert.get("key_type") is None or not isinstance(cert.get("days_remaining"), int) or cert.get("tag") != "L" \
            or (cert["key_type"] == "RSA" and not isinstance(cert.get("key_size"), int)):
        return "unknown", reasons + ["leaf certificate could not be read, amber rules not decided [U]"]
    extra = []
    od = ep.get("origin_direct") or {}
    if ep.get("group") == "cdn_proxied" and od.get("result") != "no_answer":
        extra.append("origin not checked, direct reachability unknown [U]")
    if ep.get("expected_mismatch"):
        extra.append("certificate name mismatch is expected on this platform hostname, not raised [L]")
    elif cert.get("name_match") is False:
        extra.append("certificate name does not match the hostname (no status rule covers this) [L]")
    pq = ep.get("pq_hybrid") or {}
    if pq.get("value") == "negotiated":
        return "green_plus", ["TLS 1.3 accepted with post-quantum hybrid group %s [L]" % pq.get("group")] + extra
    low = "TLS 1.2 minimum" if v12.get("accepted") else "TLS 1.3 only"
    return "green", ["%s, TLS 1.3 accepted, TLS 1.0 and 1.1 refused [L]" % low] + extra


def disproved(ep, kind):
    """True only when this record holds live (L) evidence, for this exact finding, that the issue is gone.

    Missing evidence, a missing measurement or a config-only (C) value is never a fix. Used by diff and by fix.
    """
    cert = ep.get("cert") or {}
    if kind.startswith("tls1.") and kind.endswith("-accepted"):
        r = _ver(ep, kind[3:6])
        return r.get("accepted") is False and r.get("tag") == "L"
    if kind == "no-tls13":
        r = _ver(ep, "1.3")
        return r.get("accepted") is True and r.get("tag") == "L"
    if kind == "rsa-under-3072":
        if cert.get("tag") != "L" or cert.get("key_type") is None:
            return False
        return cert["key_type"] != "RSA" or (isinstance(cert.get("key_size"), int) and cert["key_size"] >= 3072)
    if kind == "cert-expiring":
        return cert.get("tag") == "L" and isinstance(cert.get("days_remaining"), int) and cert["days_remaining"] > 30
    if kind == "origin-reachable-directly":
        od = ep.get("origin_direct") or {}
        return od.get("result") == "no_answer" and od.get("tag") == "L"
    if kind == "origin-unencrypted":
        ot = ep.get("origin_transport") or {}
        return ot.get("value") == "https" and ot.get("tag") == "L"
    if kind == "dangling-cname":
        dns = ep.get("dns") or {}
        return dns.get("dangling") is False and dns.get("tag") == "L"
    return False


def counts(endpoints):
    c = {s: 0 for s in ORDER}
    for ep in endpoints:
        c[ep.get("status", "unknown")] = c.get(ep.get("status", "unknown"), 0) + 1
    return c
