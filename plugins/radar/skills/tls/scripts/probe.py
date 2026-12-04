#!/usr/bin/env python3
"""radar tls probe: one host and port, one handshake per check.

Usage: python3 probe.py host[:port] [--allow-range CIDR] [--origin ADDR] [--platform-suffix S]
Prints the endpoint record as JSON. Read-only: it opens handshakes and sends HEAD requests, nothing else.
The address is resolved once, checked, and every check connects to that checked address.
"""
import datetime
import json
import os
import re
import socket
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402
import rules   # noqa: E402

HYBRID = "X25519MLKEM768"
PQ_GROUPS = HYBRID + ":X25519:secp256r1:secp384r1"
# version -> (openssl flag, curl flags, expected ClientHello version bytes, protocol name)
VER = {
    "1.0": ("-tls1", ["--tlsv1.0", "--tls-max", "1.0"], b"\x03\x01", "TLSv1"),
    "1.1": ("-tls1_1", ["--tlsv1.1", "--tls-max", "1.1"], b"\x03\x02", "TLSv1.1"),
    "1.2": ("-tls1_2", ["--tlsv1.2", "--tls-max", "1.2"], b"\x03\x03", "TLSv1.2"),
    "1.3": ("-tls1_3", ["--tlsv1.3", "--tls-max", "1.3"], b"\x03\x03", "TLSv1.3"),
}
UNSUPPORTED_RE = re.compile(
    r"no protocols available|unsupported protocol|unknown option|option .{0,40} is unknown|unrecognized option"
    r"|protocol[^\n]{0,40}not supported|unsupported ssl|is disabled|no such option", re.I)
LOCAL_ONLY_RE = re.compile(r"no protocols available|unknown option|option .{0,40} is unknown|unrecognized option|"
                           r"Call to SSL_CONF_cmd", re.I)

# A refusal is only recorded on a signal from the server: one of these alerts, or a close right after our ClientHello.
PEER_ALERT_RE = re.compile(r"alert (?:protocol version|handshake failure|insufficient security)|SSL alert number (?:40|70|71)\b", re.I)
PEER_CLOSE_RE = re.compile(r"unexpected eof|errno=(?:54|104)\b|Connection reset|SSL_ERROR_SYSCALL", re.I)

_sem = threading.BoundedSemaphore(common.MAX_PARALLEL)
_caps = {}
_caps_lock = threading.Lock()
PROVIDERS = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "providers.json"), encoding="utf-8"))


# ---------- command lines (argument lists only) ----------

def hostport(addr, port):
    return ("[%s]:%d" if ":" in addr else "%s:%d") % (addr, port)


def openssl_argv(openssl, addr, port, sni, version=None, groups=None):
    argv = [openssl, "s_client", "-connect", hostport(addr, port)]
    argv += ["-noservername"] if common.is_ip(sni) else ["-servername", sni, "-verify_hostname", sni]
    if version:
        argv.append(VER[version][0])
        if version in ("1.0", "1.1"):
            argv += ["-cipher", "DEFAULT:@SECLEVEL=0"]   # modern builds only offer 1.0 and 1.1 at level 0
    if groups:
        argv += ["-groups", groups]
    return argv


def curl_base(host, addr, port):
    pin = "%s:%d:%s" % (host, port, "[%s]" % addr if ":" in addr else addr)
    return [common.CURL, "-q", "--noproxy", "*", "--proto", "=http,https", "--max-time", str(common.TIMEOUT),
            "--resolve", pin, "-sS"]


def url(scheme, host, port):
    return "%s://%s:%d/" % (scheme, "[%s]" % host if ":" in host else host, port)


def curl_tls_argv(host, addr, port, version):
    """Fallback client for a version openssl cannot offer. -k: this tests the protocol, not trust."""
    return curl_base(host, addr, port) + ["-k", "-v", "-I", "-o", "/dev/null"] + VER[version][1] + [url("https", host, port)]


def curl_head_argv(scheme, host, addr, port):
    return curl_base(host, addr, port) + ["-k", "-I", url(scheme, host, port)]


# ---------- parsers (pure; the tests feed them recorded output) ----------

def parse_openssl(text, now=None):
    """Parse s_client output (stdout plus stderr)."""
    r = {"connected": "CONNECTED(" in text, "protocol": None, "cipher": None, "group": None, "cert": None,
         "name_match": None, "local_only": bool(LOCAL_ONLY_RE.search(text)), "timeout": False, "rejected": None}
    io = re.search(r"SSL handshake has read (\d+) bytes and written (\d+) bytes", text)
    if PEER_ALERT_RE.search(text):
        r["rejected"] = "server sent a TLS alert"
    elif io and int(io.group(1)) > 0 and re.search(r"ssl_choose_client_version:unsupported protocol", text):
        r["rejected"] = "server answered with a different protocol version"
    elif io and int(io.group(1)) == 0 and int(io.group(2)) >= 40 and PEER_CLOSE_RE.search(text):
        r["rejected"] = "server closed the connection after the ClientHello, no alert"
    m = re.search(r"^New, (\S+), Cipher is (\S+)", text, re.M)
    if m and m.group(2) != "(NONE)":
        r["cipher"] = common.clean(m.group(2), 80)
        p = re.search(r"^\s*Protocol\s*:\s*(\S+)", text, re.M)
        r["protocol"] = common.clean(p.group(1) if p else m.group(1), 20)
    g = re.search(r"^Negotiated TLS1\.3 group: (\S+)", text, re.M) or re.search(r"^(?:Peer|Server) Temp Key: ([^,\n]+)", text, re.M)
    if g and r["cipher"]:
        r["group"] = common.clean(g.group(1), 60)
    leaf = re.search(r"^ 0 s:.*\n((?:   .*\n)+)", text, re.M)
    if leaf and r["cipher"]:
        block = leaf.group(1)
        cert = {"key_type": None, "key_size": None, "sig_alg": None, "issuer": None, "not_after": None, "days_remaining": None}
        a = re.search(r"a:PKEY: ([^,;]+), \(?([\w-]+)\)?(?: \(bit\))?; sigalg: (\S+)", block)
        if a:
            kt, size = a.group(1).strip(), a.group(2)
            cert["key_type"] = {"rsaEncryption": "RSA", "id-ecPublicKey": "ECDSA", "EC": "ECDSA"}.get(kt, common.clean(kt, 30))
            curves = {"prime256v1": 256, "secp256r1": 256, "secp384r1": 384, "secp521r1": 521}
            cert["key_size"] = int(size) if size.isdigit() else curves.get(size)
            cert["sig_alg"] = common.clean(a.group(3), 60)
        i = re.search(r"^   i:(.*)$", block, re.M)
        if i:
            cert["issuer"] = common.clean(i.group(1), 160)
        v = re.search(r"NotAfter: (\w{3}\s+\d+ \d\d:\d\d:\d\d \d{4}) GMT", block)
        if v:
            try:
                na = datetime.datetime.strptime(" ".join(v.group(1).split()), "%b %d %H:%M:%S %Y").replace(tzinfo=datetime.timezone.utc)
                cert["not_after"] = na.strftime("%Y-%m-%dT%H:%M:%SZ")
                cert["days_remaining"] = (na - (now or datetime.datetime.now(datetime.timezone.utc))).days
            except ValueError:
                pass
        r["cert"] = cert
        r["name_match"] = not re.search(r"hostname mismatch|num=62:", text, re.I)
    return r


def parse_curl_tls(stderr, rc):
    m = re.search(r"SSL connection using (TLSv[\d.]+) / (\S+)", stderr)
    rejected = None
    if PEER_ALERT_RE.search(stderr):
        rejected = "server sent a TLS alert"
    elif "Client hello" in stderr and "Server hello" not in stderr and PEER_CLOSE_RE.search(stderr):
        rejected = "server closed the connection after the ClientHello, no alert"
    return {"rejected": rejected, "connected": "Connected to " in stderr, "protocol": m.group(1) if m else None,
            "cipher": common.clean(m.group(2), 80) if m else None, "group": None, "cert": None,
            "local_only": bool(LOCAL_ONLY_RE.search(stderr)), "timeout": rc in (28, -9)}


def parse_headers(stdout):
    """Status line and a few named headers from a HEAD response. Nothing else is kept."""
    lines = stdout.replace("\r", "").split("\n")
    m = re.match(r"HTTP/\S+ (\d{3})", lines[0]) if lines else None
    h = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            h.setdefault(k.strip().lower(), v.strip())
    return (int(m.group(1)) if m else None), h


def safe_location(value):
    """(text, is_https, note) from a Location header: scheme, host, port and path only. Never raises."""
    if not value:
        return None, False, ""
    try:
        parts = urlsplit(value)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return None, False, "Location header could not be parsed"
    if parts.scheme not in ("http", "https") or not host:
        return common.clean(parts.path, 200) or None, False, "relative or non-web Location"
    text = "%s://%s%s%s" % (parts.scheme, "[%s]" % host if ":" in host else host, ":%d" % port if port else "", parts.path)
    dropped = [n for n, v in (("credentials", parts.username or parts.password), ("query string", parts.query)) if v]
    return common.clean(text, 200), parts.scheme == "https", ("dropped from Location: " + ", ".join(dropped)) if dropped else ""


def hello_version(data):
    """TLS version bytes a client put in its ClientHello, or None when the bytes are not a ClientHello."""
    if len(data) >= 11 and data[0] == 0x16 and data[5] == 0x01:
        return bytes(data[9:11])
    return None


def can_offer(version, stderr, hello):
    """(able, reason) for one client, from what it printed and what it actually sent to a local listener."""
    if UNSUPPORTED_RE.search(stderr or ""):
        return False, "client reports TLS %s unsupported or disabled" % version
    if hello_version(hello or b"") == VER[version][2]:
        return True, "ClientHello for TLS %s seen on a local listener" % version
    return False, "no ClientHello for TLS %s was sent" % version


def choose_client(version, observed):
    """observed: {'openssl': (stderr, hello_bytes), 'curl': (...)}. Returns (client or None, reason)."""
    why = []
    for name in ("openssl", "curl"):
        if name in observed:
            able, reason = can_offer(version, *observed[name])
            if able:
                return name, reason
            why.append("%s: %s" % (name, reason))
    return None, "; ".join(why) or "no client available"


# ---------- client capability: does the client really send that ClientHello? ----------

def sniff(make_argv):
    """Run a client against a short-lived listener on 127.0.0.1. Returns (stderr, first bytes it sent)."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv.settimeout(4)
    got = [b""]

    def serve():
        try:
            conn, _ = srv.accept()
            conn.settimeout(2)
            got[0] = conn.recv(64)
            conn.close()
        except OSError:
            pass

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    rc, out, err = common.run(make_argv(srv.getsockname()[1]), timeout=5)
    t.join(5)
    srv.close()
    return err, got[0]


def openssl_ok(openssl):
    """True when the client is OpenSSL 3.5 or later (needed for the hybrid group and the output this parser reads)."""
    m = re.match(r"OpenSSL (\d+)\.(\d+)", common.run([openssl, "version"], timeout=5)[1])
    return bool(m) and (int(m.group(1)), int(m.group(2))) >= (3, 5)


def capabilities(openssl=None):
    """Which client can offer each version, decided once per run. {version: (client or None, reason)}"""
    openssl = openssl or common.openssl_bin()
    with _caps_lock:
        if openssl in _caps:
            return _caps[openssl]
        caps = {}
        for v in VER:
            obs = {}
            if openssl:
                obs["openssl"] = sniff(lambda p: openssl_argv(openssl, "127.0.0.1", p, "127.0.0.1", v))
            if choose_client(v, obs)[0] is None and os.path.isfile(common.CURL):
                obs["curl"] = sniff(lambda p: curl_tls_argv("127.0.0.1", "127.0.0.1", p, v))
            caps[v] = choose_client(v, obs)
        _caps[openssl] = caps
        return caps


# ---------- running checks: 4 at once, 8 seconds, one retry ----------

def attempt(argv, parse):
    """One check. Retries once on timeout or connection error. Returns (parsed, attempts)."""
    parsed = None
    for n in range(1 + common.RETRIES):
        with _sem:
            rc, out, err = common.run(argv, timeout=common.TIMEOUT)
        parsed = parse(rc, out, err)
        if parsed.get("connected") and not parsed.get("timeout"):
            return parsed, n + 1
    return parsed, 1 + common.RETRIES


def _p_openssl(rc, out, err):
    r = parse_openssl(out + "\n" + err)
    r["timeout"] = rc == -9
    return r


def _p_curl(rc, out, err):
    return parse_curl_tls(err, rc)


def _p_head(rc, out, err):
    status, headers = parse_headers(out)
    return {"connected": status is not None, "timeout": rc in (28, -9), "refused": rc == 7, "status": status, "headers": headers}


def version_result(version, client, parsed, why=""):
    """Turn one version check into the stored entry. 'refused' needs a client proven able to offer it."""
    if client is None:
        return {"accepted": None, "result": "untested", "client": None, "tag": "U", "note": why}
    if not parsed.get("connected") or parsed.get("timeout"):
        return {"accepted": None, "result": "unreachable", "client": client, "tag": "U", "note": "no answer after one retry"}
    if parsed.get("cipher") and parsed.get("protocol") == VER[version][3]:
        return {"accepted": True, "result": "accepted", "client": client, "tag": "L", "note": parsed["cipher"]}
    if parsed.get("local_only"):
        return {"accepted": None, "result": "untested", "client": client, "tag": "U",
                "note": "client could not offer TLS %s on this connection" % version}
    if parsed.get("rejected"):
        return {"accepted": False, "result": "refused", "client": client, "tag": "L", "note": parsed["rejected"]}
    return {"accepted": None, "result": "untested", "client": client, "tag": "U",
            "note": "handshake failed without a rejection signal from the server; the client may have aborted"}


def check_version(openssl, host, addr, port, version, caps):
    client, why = caps[version]
    if client == "openssl":
        parsed, _ = attempt(openssl_argv(openssl, addr, port, host, version), _p_openssl)
    elif client == "curl":
        parsed, _ = attempt(curl_tls_argv(host, addr, port, version), _p_curl)
    else:
        parsed = {}
    return version_result(version, client, parsed, why)


def classify_group(host, headers):
    """cdn_proxied or direct, from a live CNAME lookup and response headers. No marker means direct, tagged U."""
    for name, label in PROVIDERS["cdn_response_headers"].items():
        if name in headers:
            return {"value": "cdn_proxied", "cdn": label, "tag": "L", "basis": "response header " + name}
    server = headers.get("server", "").lower()
    for marker, label in PROVIDERS["cdn_server_headers"].items():
        if marker in server:
            return {"value": "cdn_proxied", "cdn": label, "tag": "L", "basis": "server header"}
    if not common.is_ip(host) and os.path.isfile(common.DIG):
        rc, out, _ = common.run([common.DIG, "+short", "+time=3", "+tries=1", "CNAME", host], timeout=common.TIMEOUT)
        target = out.strip().split("\n")[0].rstrip(".").lower() if rc == 0 else ""
        for suffix, label in PROVIDERS["cdn_cname_suffixes"].items():
            if target and common.under(target, suffix):
                return {"value": "cdn_proxied", "cdn": label, "tag": "L", "basis": "CNAME target"}
    return {"value": "direct", "cdn": None, "tag": "U", "basis": "no CDN marker seen; absence is not proof"}


def origin_check(openssl, host, port, origin_addr, allow=()):
    """One handshake straight to a typed or live-listed origin address with the hostname as SNI. No HTTP request."""
    ok, reason = common.address_ok(origin_addr, allow)
    if not ok:
        return {"result": "untested", "tag": "U", "note": "origin address refused: " + reason}
    parsed, _ = attempt(openssl_argv(openssl, origin_addr, port, host), _p_openssl)
    if parsed.get("cipher"):
        return {"result": "answered", "tag": "L", "address": origin_addr, "name_match": parsed.get("name_match"),
                "note": "origin reachable directly"}
    return {"result": "no_answer", "tag": "L", "address": origin_addr, "note": "origin did not complete a handshake"}


def new_record(host, port):
    return {"finding_id": rules.endpoint_id(host, port), "host": host, "port": port, "sources": [], "group": None,
            "group_detail": None, "addresses": [], "address_used": None,
            "versions": {v: {"accepted": None, "result": "untested", "client": None, "tag": "U", "note": "not probed"} for v in VER},
            "negotiated_protocol": None, "negotiated_cipher": None, "kex_group": None,
            "pq_hybrid": {"value": "unknown", "group": None, "tag": "U"},
            "cert": {"key_type": None, "key_size": None, "sig_alg": None, "issuer": None, "not_after": None,
                     "days_remaining": None, "name_match": None, "tag": "U"},
            "port80": {"status": None, "location": None, "redirect_https": None, "tag": "U", "note": "not checked"},
            "hsts": {"present": None, "max_age": None, "tag": "U", "note": "not checked"},
            "origin_direct": {"result": "not_run", "tag": "U", "note": "origin check is off (needs --origin or --origin-check)"},
            "origin_transport": None, "config_min_version": None, "config": [],
            "default_setting": None, "override_setting": None, "in_effect": None,
            "expected_mismatch": False, "unreachable": False, "not_probed": None, "not_checked": [],
            "status": "unknown", "reasons": [], "findings": [], "evidence_tags": {}, "probed_at": None}


def finish(rec):
    """Compute status, issues and the per-field evidence tags. Pure."""
    rec["status"], rec["reasons"] = rules.status(rec)
    rec["findings"] = rules.issues(rec)
    tags = {"versions." + v: r["tag"] for v, r in rec["versions"].items()}
    neg = "L" if rec["negotiated_cipher"] else "U"
    tags.update({"negotiated_protocol": neg, "negotiated_cipher": neg, "kex_group": "L" if rec["kex_group"] else "U",
                 "pq_hybrid": rec["pq_hybrid"]["tag"], "cert": rec["cert"]["tag"], "port80": rec["port80"]["tag"],
                 "hsts": rec["hsts"]["tag"], "origin_direct": rec["origin_direct"]["tag"],
                 "group": (rec.get("group_detail") or {}).get("tag", "U")})
    for key in ("origin_transport", "config_min_version", "default_setting", "override_setting", "dns"):
        if rec.get(key):
            tags[key] = rec[key].get("tag", "C")
    rec["evidence_tags"] = tags
    return rec


def probe(host, port=443, allow=(), origin=None, platform_suffixes=(), rec=None, openssl=None):
    """Probe one endpoint and return its record. 'origin' must be typed by the user or listed live by a named account."""
    rec = rec or new_record(host, port)
    rec["probed_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    openssl = openssl or common.openssl_bin()
    if not openssl:
        rec["not_probed"] = "openssl not found"
        rec["not_checked"].append("all probes: openssl not found")
        return finish(rec)
    if not openssl_ok(openssl):
        rec["not_checked"].append("openssl is older than 3.5 or not OpenSSL: version and group results may come back untested")
    addrs = common.resolve(host)
    rec["addresses"] = addrs
    if not addrs:
        rec["unreachable"] = True
        rec["not_checked"].append("all probes: name did not resolve")
        return finish(rec)
    for a in addrs:
        ok, reason = common.address_ok(a, allow)
        if not ok:
            rec["not_probed"] = "address refused: " + reason
            rec["not_checked"].append("all probes: " + rec["not_probed"])
            return finish(rec)
    addr = rec["address_used"] = addrs[0]

    # check 1: normal handshake (protocol, cipher, group, leaf certificate)
    res = {"default": attempt(openssl_argv(openssl, addr, port, host), _p_openssl)[0], "versions": {}, "origin": None}
    if res["default"].get("connected") and not res["default"].get("timeout"):
        caps = capabilities(openssl)
        with ThreadPoolExecutor(max_workers=common.MAX_PARALLEL) as pool:
            vf = {v: pool.submit(check_version, openssl, host, addr, port, v, caps) for v in VER}
            pqf = pool.submit(attempt, openssl_argv(openssl, addr, port, host, groups=PQ_GROUPS), _p_openssl)
            h80 = pool.submit(attempt, curl_head_argv("http", host, addr, 80), _p_head)
            h443 = pool.submit(attempt, curl_head_argv("https", host, addr, port), _p_head)
            of = pool.submit(origin_check, openssl, host, port, origin, allow) if origin else None
        res.update(versions={v: f.result() for v, f in vf.items()}, pq=pqf.result()[0], port80=h80.result()[0],
                   https=h443.result()[0], origin=of.result() if of else None)
    return assemble(rec, res, platform_suffixes)


def assemble(rec, res, platform_suffixes=(), classify=classify_group):
    """Turn parsed check results into the record. No network use except the CNAME lookup inside classify."""
    host = rec["host"]
    base = res["default"]
    if not base.get("connected") or base.get("timeout"):
        rec["unreachable"] = True
        for v in VER:
            rec["versions"][v] = {"accepted": None, "result": "unreachable", "client": None, "tag": "U", "note": "no answer after one retry"}
        rec["not_checked"].append("all other checks: endpoint unreachable after one retry")
        return finish(rec)
    if base.get("cipher"):
        rec["negotiated_protocol"], rec["negotiated_cipher"], rec["kex_group"] = base["protocol"], base["cipher"], base["group"]
        if base.get("cert"):
            rec["cert"] = dict(base["cert"], name_match=None if common.is_ip(host) else base.get("name_match"), tag="L")
    else:
        rec["not_checked"].append("negotiated cipher, key exchange group and leaf certificate: the normal handshake did not complete")
    rec["versions"].update(res["versions"])

    pq = res.get("pq") or {}
    if pq.get("local_only"):
        rec["pq_hybrid"] = {"value": "not_offered_by_client", "group": None, "tag": "U"}
    elif pq.get("cipher"):
        hybrid = "MLKEM" in (pq.get("group") or "").upper()
        rec["pq_hybrid"] = {"value": "negotiated" if hybrid else "not_negotiated", "group": pq.get("group"), "tag": "L"}

    r80 = res.get("port80") or {}
    if r80.get("status"):
        loc, https, note = safe_location(r80["headers"].get("location"))
        rec["port80"] = {"status": r80["status"], "location": loc,
                         "redirect_https": bool(https and 300 <= r80["status"] < 400), "tag": "L", "note": note}
    elif r80.get("refused"):
        rec["port80"] = {"status": None, "location": None, "redirect_https": False, "tag": "L", "note": "port 80 closed"}
    else:
        rec["port80"]["note"] = "no answer on port 80 after one retry"

    r443 = res.get("https") or {}
    headers = r443.get("headers") or {}
    if r443.get("status"):
        hsts = headers.get("strict-transport-security")
        m = re.search(r"max-age\s*=\s*\"?(\d+)", hsts or "", re.I)
        rec["hsts"] = {"present": hsts is not None, "max_age": int(m.group(1)) if m else None, "tag": "L", "note": ""}
    else:
        rec["hsts"]["note"] = "no HTTP answer on the TLS port"
    if (rec.get("group_detail") or {}).get("tag") != "L":      # a provider listing, when present, already decided this
        rec["group_detail"] = classify(host, headers)
    rec["group"] = rec["group_detail"]["value"]
    if res.get("origin"):
        rec["origin_direct"] = res["origin"]
    if rec["cert"].get("name_match") is False and any(common.under(host, s) for s in list(platform_suffixes) + PROVIDERS["platform_suffixes"]):
        rec["expected_mismatch"] = True
    return finish(rec)


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="radar tls probe (read-only)")
    ap.add_argument("endpoint")
    ap.add_argument("--allow-range", action="append", default=[])
    ap.add_argument("--origin")
    ap.add_argument("--platform-suffix", action="append", default=[])
    a = ap.parse_args(argv)
    try:
        host, port = common.parse_endpoint(a.endpoint)
        origin = common.norm_host(a.origin) if a.origin else None
        if origin and not common.is_ip(origin):
            raise common.RadarError("--origin must be an address")
        rec = probe(host, port, common.parse_ranges(a.allow_range), origin, [common.norm_host(s) for s in a.platform_suffix])
    except common.RadarError as e:
        common.out("refused: %s" % e, sys.stderr)
        return 2
    common.out(json.dumps(rec, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
