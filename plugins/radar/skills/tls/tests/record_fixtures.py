#!/usr/bin/env python3
"""Record raw client output against local servers on 127.0.0.1 and write one fixture file per case.

Usage: python3 record_fixtures.py. Rewrites fixtures/*.txt. Addresses are rewritten to the documentation
address 192.0.2.10 and port 443; the server name is example.com. No public host is contacted.
"""
import datetime
import os
import re
import sys
import tempfile
import warnings

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "scripts")]
import common    # noqa: E402
import localtls  # noqa: E402
import probe     # noqa: E402

warnings.simplefilter("ignore")
O = common.openssl_bin()
HOST = "example.com"
CASES = [  # name, expected, host, lo, hi, cert kind, days, groups, meta
    ("accepts-tls10", "red", HOST, "1.0", "1.3", "ec", 365, None, {}),
    ("accepts-tls11-not-tls10", "red", HOST, "1.1", "1.3", "ec", 365, None, {}),
    ("tls12-only", "amber", HOST, "1.2", "1.2", "ec", 365, None, {}),
    ("rsa2048-with-tls13", "amber", HOST, "1.2", "1.3", "rsa", 365, None, {}),
    ("cert-expires-10-days", "amber", HOST, "1.2", "1.3", "ec", 10, None, {}),
    ("tls12-tls13-no-pq", "green", HOST, "1.2", "1.3", "ec", 365, "X25519:secp256r1", {}),
    ("tls13-pq-hybrid", "green_plus", HOST, "1.2", "1.3", "ec", 365, None, {}),
    ("cdn-origin-answers", "amber", HOST, "1.2", "1.3", "ec", 365, None, {"group": "cdn_proxied", "origin": "1"}),
    ("expected-mismatch", "green_plus", "app.example.org", "1.2", "1.3", "ec", 365, None, {"platform_suffix": "example.org", "cert_name": "example.net"}),
]


SESSION_RE = re.compile(r"^\s*(Master-Key|Session-ID|Session-ID-ctx|Resumption PSK|TLS session ticket:|[0-9a-f]{4} - ).*\n", re.M)


def scrub(text, port):
    """Rewrite the local address and port to documentation values and drop session secrets (throwaway, but not kept)."""
    text = SESSION_RE.sub("", text)
    if port:
        text = text.replace("port %d" % port, "port 443").replace(":%d" % port, ":443")
    return text.replace("127.0.0.1", "192.0.2.10")


def section(name, client, argv, port):
    rc, out, err = common.run(argv)
    return "=== %s client=%s rc=%d\n%s\n" % (name, client, rc, scrub(out + "\n" + err, port).strip("\n"))


def main():
    tmp = tempfile.mkdtemp()
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for name, expected, host, lo, hi, kind, days, groups, meta in CASES:
        cert, key = localtls.make_cert(O, tmp, meta.get("cert_name", host), kind, days)
        srv = localtls.LocalTLS(cert, key, lo, hi, groups)
        p = srv.port
        head = ["# case: " + name, "# expected: " + expected, "# host: " + host, "# now: " + now,
                "# recorded from local test servers; names and addresses are reserved documentation values"]
        head += ["# %s: %s" % kv for kv in sorted(meta.items()) if kv[0] not in ("origin", "cert_name")]
        body = [section("default", "openssl", probe.openssl_argv(O, "127.0.0.1", p, host), p)]
        for v in probe.VER:
            body.append(section("v" + v, "openssl", probe.openssl_argv(O, "127.0.0.1", p, host, v), p))
        body.append(section("pq", "openssl", probe.openssl_argv(O, "127.0.0.1", p, host, groups=probe.PQ_GROUPS), p))
        body.append(section("head443", "curl", probe.curl_head_argv("https", host, "127.0.0.1", p), p))
        if meta.get("origin"):
            body.append(section("origin", "openssl", probe.openssl_argv(O, "127.0.0.1", p, host), p))
        if name == "accepts-tls10":
            body.append(section("v1.0-curl", "curl", probe.curl_tls_argv(host, "127.0.0.1", p, "1.0"), p))
        if name == "tls12-only":
            body.append(section("v1.0-curl", "curl", probe.curl_tls_argv(host, "127.0.0.1", p, "1.0"), p))
        srv.close()
        with open(os.path.join(HERE, "fixtures", name + ".txt"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(head) + "\n" + "".join(body))
    # unreachable: nothing listens on the port
    dead = localtls.LocalTLS(hang=True)
    port = dead.port
    dead.close()
    with open(os.path.join(HERE, "fixtures", "unreachable.txt"), "w", encoding="utf-8") as fh:
        fh.write("# case: unreachable\n# expected: unknown\n# host: %s\n# now: %s\n" % (HOST, now)
                 + section("default", "openssl", probe.openssl_argv(O, "127.0.0.1", port, HOST), port))
    # client capability: what each client printed and the first bytes it sent to a local listener
    def cap(label, make):
        err, hello = probe.sniff(make)
        return "=== %s hello=%s\n%s\n" % (label, hello[:11].hex(), re.sub(r":\d{5}\b|port \d{5}", ":443", scrub(err, 0)).strip("\n"))
    with open(os.path.join(HERE, "fixtures", "client-capability.txt"), "w", encoding="utf-8") as fh:
        fh.write("# case: client capability for TLS 1.0\n# recorded stderr and ClientHello bytes; the last section is written by hand\n"
                 + cap("openssl-unable", lambda p: [O, "s_client", "-connect", "127.0.0.1:%d" % p, "-tls1"])
                 + cap("openssl-able", lambda p: probe.openssl_argv(O, "127.0.0.1", p, "127.0.0.1", "1.0"))
                 + cap("curl-able", lambda p: probe.curl_tls_argv("127.0.0.1", "127.0.0.1", p, "1.0"))
                 + "=== curl-unable hello=\ncurl: option --tlsv1.0: is unknown\n")
    print("fixtures written")


if __name__ == "__main__":
    main()
