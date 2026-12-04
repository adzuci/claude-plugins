#!/usr/bin/env python3
"""Tests for radar tls. Run: python3 test_tls.py

Everything runs against recorded fixtures, fakes, or servers on 127.0.0.1. No public host, cloud account
or provider API is contacted, and no token is read.
"""
import builtins
import contextlib
import datetime
import glob
import hashlib
import io
import ipaddress
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
import warnings

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path[:0] = [HERE, SCRIPTS]
import common     # noqa: E402
import confirm    # noqa: E402
import discover   # noqa: E402
import localtls   # noqa: E402
import probe      # noqa: E402
import radar_tls  # noqa: E402
import rules      # noqa: E402
import setup_check  # noqa: E402
import subdomains  # noqa: E402

warnings.simplefilter("ignore")
LOOP = [ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")]
LOOP_FLAGS = ["--allow-range", "127.0.0.0/8", "--allow-range", "::1/128"]
DASHES = "[" + "".join(chr(c) for c in (0x2012, 0x2013, 0x2014, 0x2015, 0x2212)) + "]"
KEY_HEADER = "-----BEGIN RSA " + "PRIVATE KEY-----"      # split so secret scanners do not read it as a key
BEARER = "Bearer abcdefghijklmnop0123456789"
SECRET_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|(?i:bearer\s+[a-z0-9._~+/=-]{8,})")
OPENSSL = common.openssl_bin()


def _blocked(*a, **k):
    raise AssertionError("a test reached for the network, a cloud CLI or a lookup tool")


# Nothing in this file may reach a lookup service, an installed CLI or public DNS: each test names its own fake.
subdomains.ct_fetch = lambda domain: []
subdomains.tool = lambda name: None
DNS_LOOKUP = subdomains.dns_lookup
subdomains.dns_lookup = lambda host: {"status": "ok", "cnames": []}
confirm.installed = lambda provider: False
_real_run = common.subprocess.run


def _guarded_run(argv, *a, **k):
    if os.path.basename(argv[0]) in ("aws", "gcloud", "subfinder", "orca-cli"):
        _blocked()
    return _real_run(argv, *a, **k)


common.subprocess.run = _guarded_run


def load_case(name):
    """Fixture file -> endpoint record, through the same parsers and assembly the live probe uses."""
    text = open(os.path.join(HERE, "fixtures", name + ".txt"), encoding="utf-8").read()
    meta = dict(re.findall(r"^# (\w+): (.*)$", text, re.M))
    now = datetime.datetime.strptime(meta["now"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    sections = {}
    for m in re.finditer(r"^=== (\S+) client=(\S+) rc=(-?\d+)\n(.*?)(?=^=== |\Z)", text, re.M | re.S):
        sections[m.group(1)] = (m.group(2), int(m.group(3)), m.group(4))

    def ossl(key):
        _, rc, raw = sections[key]
        r = probe.parse_openssl(raw, now=now)
        r["timeout"] = rc == -9
        return r

    res = {"default": ossl("default"), "versions": {}, "origin": None}
    if res["default"]["connected"]:
        for v in probe.VER:
            res["versions"][v] = probe.version_result(v, sections["v" + v][0], ossl("v" + v))
        res["pq"] = ossl("pq")
        res["port80"] = {"refused": True}
        res["https"] = probe._p_head(sections["head443"][1], sections["head443"][2], "")
        if "origin" in sections:
            o = ossl("origin")
            res["origin"] = {"result": "answered" if o["cipher"] else "no_answer", "tag": "L", "address": "192.0.2.20",
                             "note": "origin reachable directly"}
    rec = probe.new_record(meta["host"], 443)
    group = {"value": meta.get("group", "direct"), "cdn": None, "tag": "L" if meta.get("group") else "U", "basis": "fixture"}
    suffixes = [meta["platform_suffix"]] if meta.get("platform_suffix") else []
    return probe.assemble(rec, res, suffixes, classify=lambda h, hd: group), meta, sections


class StateCase(unittest.TestCase):
    """Base: private state goes to a temp folder, never the real ~/.config/radar."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self._root = common.STATE_ROOT
        common.STATE_ROOT = os.path.join(self.tmp, "radar")
        self.addCleanup(self._restore)

    def _restore(self):
        common.STATE_ROOT = self._root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = radar_tls.main(list(args))
        return rc, out.getvalue() + err.getvalue()

    def make_repo(self):
        repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(repo, "nginx"))
        os.makedirs(os.path.join(repo, ".terraform"))
        w = lambda rel, text: open(os.path.join(repo, rel), "w").write(text)   # noqa: E731
        w("main.tf", 'resource "aws_lb_listener" "https" {\n  port       = 443\n  protocol   = "HTTPS"\n'
                     '  ssl_policy = "ELBSecurityPolicy-2016-08"\n}\n\n'
                     'resource "aws_cloudfront_distribution" "site" {\n  domain_name = "cdn.example.com"\n'
                     '  origin_protocol_policy = "http-only"\n  minimum_protocol_version = "TLSv1.2_2021"\n'
                     '  origin_address = "192.0.2.77"\n}\n\n'
                     'resource "aws_acm_certificate" "other" {\n  domain_name = "shop.example.net"\n  ssl_policy = "ELBSecurityPolicy-2016-08"\n}\n')
        w("nginx/nginx.conf", "http {\n    ssl_protocols TLSv1 TLSv1.1 TLSv1.2;\n    ssl_ciphers HIGH:!aNULL;\n"
                              "    server {\n        listen 443 ssl;\n        server_name www.example.com;\n"
                              "        ssl_protocols TLSv1.2 TLSv1.3;\n    }\n"
                              "    server {\n        listen 443 ssl;\n        server_name api.example.com;\n    }\n}\n")
        for rel in ("terraform.tfstate", "prod.tfvars", ".env", "server.key", "tls.pem", ".terraform/x.tf", "db-credentials.json"):
            w(rel, 'ssl_policy = "ELBSecurityPolicy-2016-08"\n%s\npassword = "hunter2hunter2"\n' % KEY_HEADER)
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        open(os.path.join(outside, "leak.tf"), "w").write('ssl_policy = "ELBSecurityPolicy-2016-08"\n')
        os.symlink(os.path.join(outside, "leak.tf"), os.path.join(repo, "link.tf"))
        os.symlink(outside, os.path.join(repo, "linkdir"))
        return repo


# ---------- status table, from recorded probe output ----------

class StatusTable(unittest.TestCase):
    def check(self, name, kinds=()):
        rec, meta, _ = load_case(name)
        self.assertEqual(rec["status"], meta["expected"], rec["reasons"])
        self.assertEqual(sorted(f["kind"] for f in rec["findings"]), sorted(kinds))
        self.assertTrue(all(re.search(r"\[[LCU]\]$", r) for r in rec["reasons"]), rec["reasons"])
        return rec

    def test_accepts_tls10_is_red(self):
        rec = self.check("accepts-tls10", ["tls1.0-accepted", "tls1.1-accepted"])
        self.assertEqual(rec["versions"]["1.0"], dict(rec["versions"]["1.0"], accepted=True, client="openssl", tag="L"))

    def test_accepts_tls11_not_tls10_is_red(self):
        rec = self.check("accepts-tls11-not-tls10", ["tls1.1-accepted"])
        self.assertIs(rec["versions"]["1.0"]["accepted"], False)

    def test_tls12_only_is_amber(self):
        self.check("tls12-only", ["no-tls13"])

    def test_rsa_2048_is_amber(self):
        rec = self.check("rsa2048-with-tls13", ["rsa-under-3072"])
        self.assertEqual((rec["cert"]["key_type"], rec["cert"]["key_size"]), ("RSA", 2048))

    def test_cert_expiring_is_amber(self):
        rec = self.check("cert-expires-10-days", ["cert-expiring"])
        self.assertIn(rec["cert"]["days_remaining"], (9, 10))

    def test_green(self):
        rec = self.check("tls12-tls13-no-pq")
        self.assertEqual(rec["pq_hybrid"]["value"], "not_negotiated")
        self.assertEqual((rec["hsts"]["present"], rec["hsts"]["max_age"]), (True, 31536000))

    def test_green_plus(self):
        rec = self.check("tls13-pq-hybrid")
        self.assertEqual(rec["pq_hybrid"], {"value": "negotiated", "group": "X25519MLKEM768", "tag": "L"})
        self.assertEqual(rec["cert"]["key_type"], "ECDSA")

    def test_unreachable_is_unknown(self):
        rec = self.check("unreachable")
        self.assertTrue(rec["unreachable"])
        self.assertTrue(all(v["tag"] == "U" and v["accepted"] is None for v in rec["versions"].values()))

    def test_cdn_origin_answers_is_amber(self):
        rec = self.check("cdn-origin-answers", ["origin-reachable-directly"])
        self.assertIn("origin reachable directly", " ".join(rec["reasons"]))

    def test_expected_mismatch_recorded_and_not_lowered(self):
        rec = self.check("expected-mismatch")
        self.assertIs(rec["expected_mismatch"], True)
        self.assertIs(rec["cert"]["name_match"], False)
        self.assertIn("expected", " ".join(rec["reasons"]))

    def test_untested_old_version_is_never_green(self):
        rec, _, _ = load_case("tls13-pq-hybrid")
        rec["versions"]["1.0"] = probe.version_result("1.0", None, {}, "neither client can offer TLS 1.0")
        st, reasons = rules.status(rec)
        self.assertEqual(st, "unknown")
        self.assertIn("TLS 1.0 untested", " ".join(reasons))
        rec["versions"]["1.1"]["accepted"] = True      # worst wins: a red rule still beats unknown
        self.assertEqual(rules.status(rec)[0], "red")

    def test_worst_status_wins(self):
        rec, _, _ = load_case("rsa2048-with-tls13")
        rec["origin_transport"] = {"value": "http", "tag": "C"}
        st, reasons = rules.status(rec)
        self.assertEqual(st, "red")
        self.assertIn("[C]", " ".join(reasons))

    def test_config_claim_is_red_tagged_c_and_never_l(self):
        rec = probe.new_record("api.example.com", 443)
        rec["config_min_version"] = {"value": "1.0", "tag": "C"}
        rec["not_probed"] = "test"
        rec = probe.finish(rec)
        self.assertEqual(rec["status"], "red")
        self.assertEqual({f["tag"] for f in rec["findings"]}, {"C"})
        self.assertEqual(rec["evidence_tags"]["versions.1.0"], "U")

    def test_cdn_origin_unknown_is_tagged_u(self):
        rec, _, _ = load_case("cdn-origin-answers")
        rec["origin_direct"] = probe.new_record("x.example.com", 443)["origin_direct"]
        rec = probe.finish(rec)
        self.assertEqual(rec["evidence_tags"]["origin_direct"], "U")
        self.assertIn("origin not checked", " ".join(rec["reasons"]))

    def test_ids_are_stable(self):
        a, _, _ = load_case("accepts-tls10")
        b, _, _ = load_case("accepts-tls10")
        b["probed_at"] = "2031-01-01T00:00:00Z"
        b["versions"] = dict(reversed(list(b["versions"].items())))
        b = probe.finish(b)
        self.assertEqual(sorted(f["id"] for f in a["findings"]), sorted(f["id"] for f in b["findings"]))
        self.assertEqual(a["finding_id"], rules.endpoint_id("EXAMPLE.com.", 443))
        self.assertNotEqual(rules.issue_id("example.com", 443, "no-tls13"), rules.issue_id("example.com", 8443, "no-tls13"))
        c, _, _ = load_case("tls12-only")     # a different issue on the same endpoint keeps the endpoint id
        self.assertEqual(a["finding_id"], c["finding_id"])


# ---------- client fallback ----------

class ClientFallback(unittest.TestCase):
    def setUp(self):
        text = open(os.path.join(HERE, "fixtures", "client-capability.txt"), encoding="utf-8").read()
        self.obs = {m.group(1): (m.group(3), bytes.fromhex(m.group(2)))
                    for m in re.finditer(r"^=== (\S+) hello=(\w*)\n(.*?)(?=^=== |\Z)", text, re.M | re.S)}

    def test_openssl_unsupported_selects_curl(self):
        client, why = probe.choose_client("1.0", {"openssl": self.obs["openssl-unable"], "curl": self.obs["curl-able"]})
        self.assertEqual(client, "curl")
        _, _, sections = load_case("accepts-tls10")
        _, rc, raw = sections["v1.0-curl"]
        r = probe.version_result("1.0", client, probe.parse_curl_tls(raw, rc))
        self.assertEqual((r["client"], r["accepted"], r["tag"]), ("curl", True, "L"))

    def test_curl_reports_refusal_only_after_a_real_offer(self):
        _, _, sections = load_case("tls12-only")
        _, rc, raw = sections["v1.0-curl"]
        r = probe.version_result("1.0", "curl", probe.parse_curl_tls(raw, rc))
        self.assertEqual((r["client"], r["accepted"], r["result"], r["tag"]), ("curl", False, "refused", "L"))

    def test_openssl_works_selects_openssl(self):
        client, _ = probe.choose_client("1.0", {"openssl": self.obs["openssl-able"], "curl": self.obs["curl-able"]})
        self.assertEqual(client, "openssl")
        _, _, sections = load_case("accepts-tls10")
        r = probe.version_result("1.0", client, probe.parse_openssl(sections["v1.0"][2]))
        self.assertEqual((r["client"], r["accepted"]), ("openssl", True))

    def test_neither_client_is_untested_u(self):
        client, why = probe.choose_client("1.0", {"openssl": self.obs["openssl-unable"], "curl": self.obs["curl-unable"]})
        self.assertIsNone(client)
        r = probe.version_result("1.0", client, {}, why)
        self.assertEqual((r["result"], r["tag"], r["accepted"], r["client"]), ("untested", "U", None, None))
        self.assertIn("openssl", r["note"])

    def test_refused_connection_is_not_a_capability_signal(self):
        # "Connection refused" from a closed port says nothing: no ClientHello was seen, so the client is not trusted.
        self.assertEqual(probe.can_offer("1.0", "connect:errno=61", b"")[0], False)
        self.assertEqual(probe.can_offer("1.0", "", bytes.fromhex("1603010065010000610301"))[0], True)
        self.assertEqual(probe.can_offer("1.0", "", bytes.fromhex("1603010065010000610303"))[0], False)   # sent a 1.2 hello instead

    def test_local_failure_never_reads_as_server_refusal(self):
        raw = self.obs["openssl-unable"][0] + "\nCONNECTED(00000003)\nNew, (NONE), Cipher is (NONE)\n"
        r = probe.version_result("1.0", "openssl", probe.parse_openssl(raw))
        self.assertEqual((r["result"], r["accepted"], r["tag"]), ("untested", None, "U"))

    @unittest.skipUnless(OPENSSL, "openssl not installed")
    def test_live_sniff_matches_this_machine(self):
        caps = probe.capabilities(OPENSSL)
        for v, (client, why) in caps.items():
            self.assertIn(client, ("openssl", "curl", None))
            self.assertTrue(why)


# ---------- input, addresses, commands ----------

class Inputs(unittest.TestCase):
    def test_hostnames(self):
        self.assertEqual(common.parse_endpoint("Example.COM.:8443"), ("example.com", 8443))
        self.assertEqual(common.parse_endpoint("example.com"), ("example.com", 443))
        self.assertEqual(common.norm_host("b" + chr(0xfc) + "cher.example"), "xn--bcher-kva.example")
        for bad in ("-evil.example.com", "--version", "a b.example.com", "a;b.example.com", "$(id).example.com", "a_b.example.com",
                    "example.com:0", "example.com:70000", "example.com:-1", "", "a." * 130 + "com", "exa\nmple.com"):
            with self.assertRaises(common.RadarError, msg=bad):
                common.parse_endpoint(bad)

    def test_addresses(self):
        ok = lambda a, allow=(): common.address_ok(a, allow)[0]   # noqa: E731
        self.assertTrue(ok("93.184.216.34"))
        for a in ("10.0.0.1", "127.0.0.1", "192.168.1.1", "100.64.0.1", "::1", "::ffff:10.0.0.1", "fd00::1", "192.0.2.10", "0.0.0.0"):
            self.assertFalse(ok(a), a)
        self.assertTrue(ok("10.1.2.3", common.parse_ranges(["10.1.0.0/16"])))
        self.assertFalse(ok("10.2.2.3", common.parse_ranges(["10.1.0.0/16"])))
        self.assertTrue(ok("::ffff:10.1.2.3", common.parse_ranges(["10.1.0.0/16"])))
        for a in ("169.254.169.254", "fe80::1", "::ffff:169.254.169.254"):     # link-local: refused even when a range names it
            self.assertFalse(ok(a, common.parse_ranges(["169.254.0.0/16", "fe80::/32"])), a)

    def test_private_target_is_listed_not_probed(self):
        rec = probe.probe("127.0.0.1", 9)
        self.assertEqual(rec["status"], "unknown")
        self.assertIn("address refused", rec["not_probed"])
        self.assertTrue(rec["not_checked"])

    def test_command_lines(self):
        argv = probe.curl_tls_argv("example.com", "192.0.2.10", 443, "1.0")
        self.assertEqual(argv[:2], ["/usr/bin/curl", "-q"])
        for flag in ("--noproxy", "--proto", "--max-time", "--resolve", "--tlsv1.0", "--tls-max"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--resolve") + 1], "example.com:443:192.0.2.10")
        self.assertEqual(argv[argv.index("--max-time") + 1], "8")
        for argv in (argv, probe.curl_head_argv("http", "example.com", "192.0.2.10", 80)):
            self.assertFalse({"-L", "--location", "-b", "--cookie", "-c", "--cookie-jar", "-x", "--proxy"} & set(argv))
        o = probe.openssl_argv("/usr/bin/openssl", "192.0.2.10", 443, "example.com", "1.0")
        self.assertEqual(o[2:6], ["-connect", "192.0.2.10:443", "-servername", "example.com"])
        self.assertFalse(any(re.search(r"(?i)token|secret|key|pass|proxy", k) for k in common.PROBE_ENV))
        with self.assertRaises(common.RadarError):
            common.run("echo hi")        # a shell string is refused

    def test_default_limits(self):
        self.assertEqual((common.TIMEOUT, common.MAX_PARALLEL, common.RETRIES, common.MAX_HOSTS), (8, 4, 1, 200))


# ---------- limits, against a local fake server ----------

@unittest.skipUnless(OPENSSL, "openssl not installed")
class Limits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._timeout = common.TIMEOUT

    def tearDown(self):
        common.TIMEOUT = self._timeout

    def test_timeout_retry_and_parallel_cap(self):
        srv = localtls.LocalTLS(hang=True)
        self.addCleanup(srv.close)
        common.TIMEOUT = 1                       # the shipped value is 8; shortened here so the test is quick
        argv = probe.openssl_argv(OPENSSL, "127.0.0.1", srv.port, "localhost")
        t0 = time.time()
        parsed, attempts = probe.attempt(argv, probe._p_openssl)
        took = time.time() - t0
        self.assertEqual(attempts, 2)            # one retry, then give up
        self.assertEqual(srv.connections, 2)
        self.assertTrue(parsed["timeout"])
        self.assertTrue(1.8 <= took < 4, took)   # two tries of one second each
        threads = [threading.Thread(target=probe.attempt, args=(argv, probe._p_openssl)) for _ in range(10)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(srv.connections, 22)
        self.assertLessEqual(srv.max_active, 4)  # never more than 4 probes open at once
        self.assertGreaterEqual(srv.max_active, 2)

    def test_one_handshake_per_check_and_unreachable_stops_early(self):
        cert, key = localtls.make_cert(OPENSSL, self.tmp, "localhost")
        srv = localtls.LocalTLS(cert, key)
        self.addCleanup(srv.close)
        rec = probe.probe("localhost", srv.port, LOOP)
        self.assertEqual(rec["address_used"], "127.0.0.1")
        # normal handshake, four versions, hybrid group, HTTPS HEAD: seven checks, seven connections
        if probe.openssl_ok(OPENSSL) and os.path.isfile(common.CURL):
            self.assertEqual(srv.connections, 7)
            self.assertEqual(rec["status"], "green_plus", rec["reasons"])
        self.assertIs(rec["cert"]["name_match"], True)
        dead = localtls.LocalTLS(hang=True)
        port = dead.port
        dead.close()
        rec = probe.probe("localhost", port, LOOP)
        self.assertEqual((rec["status"], rec["unreachable"]), ("unknown", True))

    def test_tls10_positive_control(self):
        """A server that really speaks only TLS 1.0: the probe must see 'accepted', with either client."""
        cert, key = localtls.make_cert(OPENSSL, self.tmp, "localhost", "rsa")
        try:
            srv = localtls.LocalTLS(cert, key, "1.0", "1.0")
        except Exception as e:
            self.skipTest("this Python cannot serve TLS 1.0: %s" % type(e).__name__)
        self.addCleanup(srv.close)
        rec = probe.probe("localhost", srv.port, LOOP)
        if rec["versions"]["1.0"]["result"] == "untested":
            self.assertEqual(rec["status"], "unknown")      # the honest outcome when no client can offer it
            self.skipTest("no client on this machine can offer TLS 1.0")
        self.assertEqual((rec["versions"]["1.0"]["accepted"], rec["versions"]["1.0"]["tag"]), (True, "L"))
        self.assertEqual(rec["versions"]["1.2"]["result"], "refused")
        self.assertEqual(rec["status"], "red")
        r, _ = probe.attempt(probe.curl_tls_argv("localhost", "127.0.0.1", srv.port, "1.0"), probe._p_curl)
        if probe.can_offer("1.0", *probe.sniff(
                lambda p: probe.curl_tls_argv("127.0.0.1", "127.0.0.1", p, "1.0")))[0]:
            self.assertEqual(probe.version_result("1.0", "curl", r)["accepted"], True)   # the curl fallback sees it too
        # negative control: a 1.2 and 1.3 server refuses 1.0, and that refusal is tagged L only because the offer was real
        c2, k2 = localtls.make_cert(OPENSSL, self.tmp, "localhost", "ec")
        srv2 = localtls.LocalTLS(c2, k2)
        self.addCleanup(srv2.close)
        rec2 = probe.probe("localhost", srv2.port, LOOP)
        self.assertEqual((rec2["versions"]["1.0"]["result"], rec2["versions"]["1.0"]["tag"]), ("refused", "L"))

    def test_origin_check_is_one_handshake_and_off_by_default(self):
        cert, key = localtls.make_cert(OPENSSL, self.tmp, "localhost")
        srv = localtls.LocalTLS(cert, key)
        self.addCleanup(srv.close)
        self.assertEqual(probe.new_record("localhost", 443)["origin_direct"]["result"], "not_run")
        r = probe.origin_check(OPENSSL, "localhost", srv.port, "127.0.0.1", LOOP)
        self.assertEqual((r["result"], r["note"], srv.connections), ("answered", "origin reachable directly", 1))
        self.assertEqual(probe.origin_check(OPENSSL, "localhost", srv.port, "127.0.0.1")["result"], "untested")
        self.assertEqual(srv.connections, 1)


# ---------- repo and config discovery ----------

class RepoDiscovery(StateCase):
    def test_secret_files_and_symlinks_are_never_opened(self):
        repo = self.make_repo()
        opened, real_open = [], builtins.open

        def spy(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        builtins.open = spy
        try:
            result = discover.discover([repo, "example.com"])
        finally:
            builtins.open = real_open
        names = sorted(os.path.relpath(p, repo) for p in opened if str(p).startswith(repo))
        self.assertEqual(names, ["main.tf", "nginx/nginx.conf"])
        text = json.dumps(result)
        self.assertNotIn("hunter2", text)
        self.assertNotIn("PRIVATE KEY", text)
        self.assertIn("2 symlink skipped, never opened", text)
        self.assertIn("secret file skipped, never opened", text)

    def test_endpoints_defaults_overrides_and_scope(self):
        result = discover.discover([self.make_repo(), "example.com"])
        eps = {e["host"]: e for e in result["endpoints"]}
        www = radar_tls.apply_config(probe.new_record("www.example.com", 443), eps["www.example.com"])
        self.assertEqual((www["default_setting"]["min_version"], www["override_setting"]["min_version"]), ("1.0", "1.2"))
        self.assertEqual((www["in_effect"]["which"], www["in_effect"]["tag"], www["config_min_version"]["value"]), ("override", "C", "1.2"))
        self.assertEqual(www["override_setting"]["where"], "nginx/nginx.conf:7")
        api = radar_tls.apply_config(probe.new_record("api.example.com", 443), eps["api.example.com"])
        self.assertEqual((api["in_effect"]["which"], api["config_min_version"]["value"]), ("default", "1.0"))
        cdn = radar_tls.apply_config(probe.new_record("cdn.example.com", 443), eps["cdn.example.com"])
        self.assertEqual((cdn["origin_transport"]["value"], cdn["origin_transport"]["tag"]), ("http", "C"))
        # outside the typed domain, and config with no hostname: listed, never probed
        self.assertEqual(eps["shop.example.net"]["not_probed"], "outside the domains typed in the scope")
        lb = [e for h, e in eps.items() if h.startswith("config:")][0]
        self.assertIn("config only", lb["not_probed"])
        self.assertEqual(lb["config"][0]["line"], 4)
        # an origin address seen only in the repo is untested, never a probe target
        self.assertEqual(result["repo_origins"][0]["tag"], "U")
        self.assertEqual(result["dns_origins"], {})

    def test_repo_path_or_label_alone_claims_nothing(self):
        result = discover.discover([self.make_repo(), "team-payments"])
        self.assertEqual(result["claimed"], [])
        self.assertTrue(all(e.get("not_probed") for e in result["endpoints"]))
        self.assertIn("a label claims nothing", " ".join(result["not_checked"]))

    def test_inventory_stops_over_host_limit(self):
        rc, out = self.run_cli("inventory", "a.example.com", "b.example.com", "c.example.com", "--max-hosts", "2", "--no-probe")
        self.assertEqual(rc, 2)
        self.assertIn("To probe: 3", out)
        self.assertIn("over the limit", out)


# ---------- cloud and provider API, with fakes only ----------

class FakeCloud:
    def __init__(self, account="123456789012"):
        self.calls, self.account = [], account

    def __call__(self, argv, timeout, env):
        self.calls.append(argv)
        self.env = env
        cmd = " ".join(argv[1:3])
        data = {
            "sts get-caller-identity": {"Account": self.account},
            "elbv2 describe-load-balancers": {"LoadBalancers": [{"LoadBalancerArn": "arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/web/abc",
                                                                 "DNSName": "web-1.us-east-1.elb.example.com", "AvailabilityZones": [
                                                                     {"LoadBalancerAddresses": [{"IpAddress": "192.0.2.5"}]}, {"LoadBalancerAddresses": [{"IpAddress": "192.0.2.6"}]}]}]},
            "elbv2 describe-listeners": {"Listeners": [{"Port": 443, "Protocol": "HTTPS", "SslPolicy": "ELBSecurityPolicy-2016-08",
                                                        "ListenerArn": "arn:aws:elasticloadbalancing:us-east-1:123456789012:listener/app/web/abc/def"}]},
            "ec2 describe-addresses": {"Addresses": [{"PublicIp": "192.0.2.9"}]},
            "acm list-certificates": {"CertificateSummaryList": [{"DomainName": "www.example.com", "KeyAlgorithm": "RSA-2048"}]},
            "cloudfront list-distributions": {"DistributionList": {"Items": [
                {"Id": "E1EXAMPLE", "DomainName": "d1.cdn.example.com", "Aliases": {"Items": ["static.example.com"]},
                 "ViewerCertificate": {"CloudFrontDefaultCertificate": False, "MinimumProtocolVersion": "TLSv1.2_2021"},
                 "Origins": {"Items": [{"CustomOriginConfig": {"OriginProtocolPolicy": "http-only"}}]}}]}},
            "s3api list-buckets": {"Buckets": [{"Name": "a"}]},
            "ec2 describe-regions": {"Regions": [{"RegionName": "us-east-1"}]},
            "elbv2 describe-ssl-policies": {"SslPolicies": []},
            "route53 list-hosted-zones": {"HostedZones": [{"Id": "/hostedzone/Z1", "Name": "example.org."},
                                                          {"Id": "/hostedzone/Z2", "Name": "x.", "Config": {"PrivateZone": True}}]},
            "route53 list-resource-record-sets": {"ResourceRecordSets": [{"Name": "shop.example.org."}, {"Name": "\\052.example.org."}]},
        }[cmd]
        return 0, json.dumps(data), ""


class Cloud(unittest.TestCase):
    def setUp(self):
        self._which = shutil.which
        shutil.which = lambda name, path=None: "/opt/fake/" + name
        self.addCleanup(lambda: setattr(shutil, "which", self._which))

    def test_only_listed_commands(self):
        for cmd in (("secretsmanager", "get-secret-value"), ("acm", "export-certificate"), ("elbv2", "modify-listener"),
                    ("sts", "get-session-token"), ("s3api", "get-object")):
            with self.assertRaises(common.RadarError):
                discover.cloud_argv("aws", cmd)
        with self.assertRaises(common.RadarError):
            discover.cloud_argv("gcp", ("auth", "print-access-token"))
        with self.assertRaises(common.RadarError):
            discover.cloud_argv("aws", ("ec2", "describe-addresses"), ("--profile", "x"))
        verbs = [c for cmds in discover.CLOUD_COMMANDS.values() for c in cmds]
        self.assertTrue(all(re.match(r"(list|describe|get-caller-identity)", c[-1]) for c in verbs), verbs)

    def test_identity_mismatch_stops_before_listing(self):
        fake, nc = FakeCloud(account="999999999999"), []
        eps, addrs, certs = discover.discover_cloud("aws:123456789012", nc, fake)
        self.assertEqual((eps, addrs, certs), ({}, [], []))
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("does not match", nc[0])

    def test_listing_is_tagged_l_and_counts_come_from_the_api(self):
        fake, nc = FakeCloud(), []
        result = discover.discover(["example.org"], cloud=["aws:123456789012"], runner=fake)
        eps = {e["host"]: e for e in result["endpoints"]}
        lb = eps["web-1.us-east-1.elb.example.com"]
        self.assertTrue(lb["claimed"] and not lb.get("not_probed"))        # listed live by the named account: may be probed
        self.assertEqual((lb["config"][0]["tag"], lb["config"][0]["min_version"]), ("L", "1.0"))
        self.assertEqual(lb["address_count"]["value"], 2)
        rec = radar_tls.apply_config(probe.new_record("static.example.com", 443), eps["static.example.com"])
        self.assertEqual((rec["default_setting"]["min_version"], rec["override_setting"]["min_version"], rec["in_effect"]["which"]),
                         ("1.0", "1.2", "override"))
        self.assertEqual(rec["origin_transport"], dict(rec["origin_transport"], value="http", tag="L"))
        self.assertEqual(result["live_addresses"], ["192.0.2.9"])
        for argv in fake.calls:
            self.assertIn(tuple(argv[1:3]), discover.CLOUD_COMMANDS["aws"])
        self.assertFalse(any(re.search(r"(?i)token|secret|key", k) for k in fake.env))

    def test_no_flag_means_no_cloud_call(self):
        fake = FakeCloud()
        result = discover.discover(["example.com"], runner=fake)
        self.assertEqual(fake.calls, [])
        self.assertIn("no --cloud flag", " ".join(result["not_checked"]))


class ProviderApi(unittest.TestCase):
    ZONE = "0123456789abcdef0123456789abcdef"
    ENV = {discover.CDN_TOKEN_ENV: "t0ken" * 8}

    def fetch(self, path, token, body=None):
        self.calls.append((path, body))
        self.assertEqual(token, self.ENV[discover.CDN_TOKEN_ENV])
        if body:
            return {"data": {"viewer": {"zones": [{"httpRequests1dGroups": [
                {"sum": {"requests": 1000, "clientSSLMap": [{"clientSSLProtocol": "TLSv1", "requests": 5},
                                                             {"clientSSLProtocol": "TLSv1.2", "requests": 295},
                                                             {"clientSSLProtocol": "TLSv1.3", "requests": 700}]}}]}]}}}
        if path.endswith("min_tls_version"):
            return {"result": {"value": "1.0"}}
        if path.endswith("/settings/ssl"):
            return {"result": {"value": "flexible"}}
        if "dns_records" in path:
            return {"result": [{"type": "A", "name": "www.example.com", "content": "192.0.2.44", "proxied": True},
                               {"type": "A", "name": "direct.example.com", "content": "192.0.2.45", "proxied": False},
                               {"type": "TXT", "name": "example.com", "content": "v=spf1"}]}
        return {"result": {"name": self.zone_name}}

    def setUp(self):
        self.calls, self.zone_name = [], "example.com"

    def test_records_split_by_proxied_flag(self):
        result = discover.discover(["zone:example.com"], cdn="cloudflare:" + self.ZONE, fetch=self.fetch, environ=self.ENV)
        eps = {e["host"]: e for e in result["endpoints"]}
        self.assertEqual(eps["www.example.com"]["group_detail"], dict(eps["www.example.com"]["group_detail"], value="cdn_proxied", tag="L"))
        self.assertEqual(eps["direct.example.com"]["group_detail"]["value"], "direct")
        self.assertEqual(result["dns_origins"], {"www.example.com": "192.0.2.44"})     # a hint only, never a target by itself
        rec = radar_tls.apply_config(probe.new_record("www.example.com", 443), eps["www.example.com"])
        self.assertEqual((rec["origin_transport"]["value"], rec["config_min_version"]["value"], rec["in_effect"]["which"]), ("http", "1.0", "default"))
        self.assertNotIn(self.ENV[discover.CDN_TOKEN_ENV], json.dumps(result))
        self.assertTrue(all(body is None and discover.CDN_GET_PATHS.match(p) for p, body in self.calls))

    def test_zone_must_be_a_typed_domain_and_paths_are_fixed(self):
        self.zone_name = "example.net"
        result = discover.discover(["zone:example.com"], cdn="cloudflare:" + self.ZONE, fetch=self.fetch, environ=self.ENV)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("not a domain typed in the scope", " ".join(result["not_checked"]))
        with self.assertRaises(common.RadarError):
            discover.cdn_get("/client/v4/user/tokens", "x", self.fetch)
        with self.assertRaises(common.RadarError):
            discover.cdn_get("/client/v4/zones/%s/dns_records/export" % self.ZONE, "x", self.fetch)

    def test_token_only_from_the_named_variable_when_flag_is_given(self):
        result = discover.discover(["zone:example.com"], cdn="cloudflare:" + self.ZONE, fetch=self.fetch, environ={})
        self.assertEqual(self.calls, [])
        self.assertIn("no usable token", " ".join(result["not_checked"]))
        discover.discover(["zone:example.com"], fetch=self.fetch, environ=self.ENV)     # no flag: the token is not read or sent
        self.assertEqual(self.calls, [])
        self.assertEqual(discover.CDN_API_HOST, "api.cloudflare.com")

    def test_counts_only(self):
        counts = discover.tls_version_counts("cloudflare:" + self.ZONE, self.fetch, self.ENV, datetime.date(2026, 12, 3))
        self.assertEqual(counts, {"TLSv1": 5, "TLSv1.2": 295, "TLSv1.3": 700})
        path, body = self.calls[0]
        self.assertEqual(path, "/client/v4/graphql")
        self.assertEqual(json.loads(body)["query"], discover.CDN_COUNT_QUERY)
        v = json.loads(body)["variables"]
        self.assertEqual((v["since"], v["until"]), ("2026-11-27", "2026-12-03"))      # seven calendar dates, not eight
        self.assertNotRegex(discover.CDN_COUNT_QUERY, r"(?i)clientIP|clientRequestPath|uri|userAgent|mutation")


# ---------- state, modes, output ----------

class Modes(StateCase):
    def inventory(self, *extra):
        self.repo = getattr(self, "repo", None) or self.make_repo()
        return self.run_cli("inventory", self.repo, "example.com", "--no-probe", *extra)

    def test_private_state_and_previous_copy(self):
        rc, out = self.inventory()
        self.assertEqual(rc, 0, out)
        sub = os.path.join(common.STATE_ROOT, "radar-tls")
        self.assertEqual(stat.S_IMODE(os.stat(common.STATE_ROOT).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(sub).st_mode), 0o700)
        first = open(os.path.join(sub, "inventory.json")).read()
        self.assertIsInstance(json.loads(first), list)
        self.inventory()
        self.assertEqual(open(os.path.join(sub, "previous.json")).read(), first)
        self.run_cli("report", "--html")
        files = glob.glob(os.path.join(sub, "*")) + [os.path.join(common.STATE_ROOT, "run.log")]
        self.assertEqual(len(files), 6)
        for f in files:
            self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600, f)
        self.assertFalse(glob.glob(os.path.join(sub, "*.tmp.*")))
        self.assertFalse([f for f in os.listdir(self.repo) if "inventory" in f or "report" in f or f.endswith(".log")])

    def test_symlinked_state_is_refused(self):
        os.makedirs(os.path.join(self.tmp, "elsewhere"))
        os.symlink(os.path.join(self.tmp, "elsewhere"), common.STATE_ROOT)
        with self.assertRaises(common.RadarError):
            common.state_dir()
        os.unlink(common.STATE_ROOT)
        sub = common.state_dir()
        os.symlink(os.path.join(self.tmp, "elsewhere", "x"), os.path.join(sub, "inventory.json"))
        with self.assertRaises(common.RadarError):
            common.write_private(os.path.join(sub, "inventory.json"), "[]")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "elsewhere", "x")))

    def test_report_has_four_parts_and_tags_on_every_row(self):
        self.inventory()
        rc, out = self.run_cli("report")
        self.assertEqual(rc, 0)
        idx = [out.index(h) for h in ("\nSummary\n", "\nEndpoints\n", "\nFindings (red first)\n", "\nNot checked\n")]
        self.assertEqual(idx, sorted(idx))
        findings = out[idx[2]:idx[3]].strip().split("\n")[3:]
        sev = [("red" in l.split()[1], l) for l in findings]
        self.assertTrue(sev[0][0])
        self.assertEqual([s for s, _ in sev], sorted([s for s, _ in sev], reverse=True))    # red first
        for block in (out[idx[0]:idx[1]], out[idx[1]:idx[2]], out[idx[2]:idx[3]]):
            for row in block.strip().split("\n")[3:]:
                self.assertRegex(row, r"\s[LCU]{1,3}$", row)
        self.assertIn("not probed, outside the domains typed in the scope", out[idx[3]:])

    def test_check_output_tags_every_row(self):
        rec, _, _ = load_case("accepts-tls10")
        lines = radar_tls.render_check(rec)
        start = next(i for i, l in enumerate(lines) if l.startswith("-----")) + 1
        rows = lines[start:lines.index("", start)]
        self.assertGreaterEqual(len(rows), 12)
        for row in rows:
            self.assertRegex(row, r"\s(openssl|curl|none|dig, curl|config|probe)\s+[LCU]\b", row)
        self.assertIn("TLS 1.0", rows[0])
        self.assertIn("Not checked:", lines)

    def test_diff(self):
        rc, out = self.run_cli("diff")
        self.assertEqual(rc, 1)
        self.inventory()
        rc, out = self.run_cli("diff")
        self.assertIn("No previous inventory", out)
        conf = os.path.join(self.repo, "nginx", "nginx.conf")
        text = open(conf).read()
        open(conf, "w").write(text.replace("ssl_protocols TLSv1 TLSv1.1 TLSv1.2;", "ssl_protocols TLSv1.2 TLSv1.3;"))
        rc, out = self.run_cli("inventory", self.repo, "example.com", "new.example.com", "--no-probe")
        rc, out = self.run_cli("diff")
        self.assertRegex(out, r"added\s+new\.example\.com:443")
        self.assertRegex(out, r"status changed\s+api\.example\.com:443\s+red\s+unknown")
        # config now says 1.2, but nothing was probed: the old finding is unverified, not closed
        self.assertRegex(out, r"finding unverified\s+api\.example\.com:443\s+" + rules.issue_id("api.example.com", 443, "tls1.0-accepted"))
        self.assertNotIn("finding closed", out)
        self.assertNotRegex(out, r"removed\s+api\.example\.com")       # a changed finding is not a removal plus an addition

    def test_fix_drafts_and_stops(self):
        self.inventory()
        before = {p: hashlib.sha256(open(p, "rb").read()).hexdigest()
                  for p in glob.glob(os.path.join(self.repo, "**"), recursive=True) if os.path.isfile(p)}
        fid = rules.issue_id("api.example.com", 443, "tls1.0-accepted")
        rc, out = self.run_cli("fix", fid, "--no-probe")
        self.assertEqual(rc, 0, out)
        order = [out.index(s) for s in ("1. Where the setting lives", "nginx/nginx.conf:2", "2. Who breaks", radar_tls.NO_LOGS,
                                        "3. Smallest diff", "-    ssl_protocols TLSv1 TLSv1.1 TLSv1.2;", "+    ssl_protocols TLSv1.2 TLSv1.3;",
                                        "4. Validation", " check api.example.com:443", "5. Rollback",
                                        "restore nginx/nginx.conf:2 to the value: TLSv1 TLSv1.1 TLSv1.2",
                                        "separate change from enabling post-quantum", "STOP. Nothing was applied",
                                        "Reply yes for finding %s" % fid)]
        self.assertEqual(order, sorted(order))
        self.assertIn("not re-checked", out)
        after = {p: hashlib.sha256(open(p, "rb").read()).hexdigest()
                 for p in glob.glob(os.path.join(self.repo, "**"), recursive=True) if os.path.isfile(p)}
        self.assertEqual(before, after)                                 # nothing in the repo was written or added
        self.assertEqual(len(glob.glob(os.path.join(common.STATE_ROOT, "radar-tls", "*"))), 2)   # and no patch file anywhere
        rc, out = self.run_cli("fix", "tls-0000000000")
        self.assertEqual(rc, 1)
        self.assertIn("was not found", out)

    def test_fix_withholds_a_diff_that_holds_a_secret(self):
        self.repo = self.make_repo()
        conf = os.path.join(self.repo, "nginx", "nginx.conf")
        text = open(conf).read()
        open(conf, "w").write(text.replace("ssl_protocols TLSv1 TLSv1.1 TLSv1.2;",
                                           "ssl_protocols TLSv1 TLSv1.1 TLSv1.2; # password=hunter2hunter2"))
        self.inventory()
        rc, out = self.run_cli("fix", rules.issue_id("api.example.com", 443, "tls1.0-accepted"), "--no-probe")
        self.assertIn("looks like a secret; diff withheld", out)
        self.assertNotIn("hunter2", out)
        self.assertIn("STOP. Nothing was applied", out)

    def test_fix_prints_counts_only(self):
        self.inventory()
        api = ProviderApi("test_counts_only")
        api.setUp()
        real = discover.tls_version_counts
        discover.tls_version_counts = lambda spec: real(spec, api.fetch, api.ENV)
        self.addCleanup(lambda: setattr(discover, "tls_version_counts", real))
        rc, out = self.run_cli("fix", rules.issue_id("api.example.com", 443, "tls1.0-accepted"), "--no-probe", "--cdn", "cloudflare:" + api.ZONE)
        self.assertIn("0.500% of requests in the last 7 days used TLSv1 or TLSv1.1: 5 of 1000 requests", out)
        self.assertNotIn(api.ENV[discover.CDN_TOKEN_ENV], out)
        self.assertNotIn(radar_tls.NO_LOGS, out)

    def test_run_log_one_line_per_run_even_on_failure(self):
        self.inventory()
        self.run_cli("report")
        self.run_cli("check", "--", "-bad-host")
        self.run_cli("fix", "tls-0000000000")
        lines = open(os.path.join(common.STATE_ROOT, "run.log")).read().strip().split("\n")
        self.assertEqual(len(lines), 4)
        self.assertRegex(lines[0], r"^\d{4}-\d\d-\d\dT[\d:]+Z tls mode=inventory scope=\S+ endpoints=6 red=\d+ amber=\d+ unknown=\d+ "
                                   r"green=\d+ green_plus=\d+ unreachable=0 result=ok$")
        self.assertRegex(lines[2], r"mode=check .* result=fail:invalid_hostname$")
        self.assertRegex(lines[3], r"mode=fix .* result=fail:")

    def test_no_secret_shapes_in_any_mode_output(self):
        self.inventory()
        sub = os.path.join(common.STATE_ROOT, "radar-tls")
        inv = json.load(open(os.path.join(sub, "inventory.json")))
        poisoned, _, _ = load_case("accepts-tls10")
        poisoned["cert"]["issuer"] = "CN=x " + KEY_HEADER + " <script>alert(1)</script>\x1b[31m"
        poisoned["port80"] = {"status": 301, "location": "https://example.com/?a=" + BEARER, "redirect_https": True, "tag": "L", "note": BEARER}
        poisoned["reasons"].append("Authorization: " + BEARER + " [L]")
        poisoned["findings"][0]["reason"] += " <script>alert(1)</script> " + BEARER
        poisoned["not_checked"].append(KEY_HEADER)
        common.write_private(os.path.join(sub, "inventory.json"), json.dumps(inv + [poisoned]))
        real = probe.probe
        radar_tls.probe.probe = lambda *a, **k: poisoned
        self.addCleanup(lambda: setattr(probe, "probe", real))
        outputs = [self.run_cli("check", "example.com")[1], self.run_cli("report", "--html")[1], self.run_cli("diff")[1],
                   self.run_cli("fix", poisoned["findings"][0]["id"], "--no-probe")[1], self.inventory()[1],
                   open(os.path.join(sub, "report.html")).read(), open(os.path.join(common.STATE_ROOT, "run.log")).read()]
        for text in outputs:
            self.assertTrue(text)
            for line in text.split("\n"):
                self.assertIsNone(SECRET_RE.search(line), line)
                self.assertNotIn("\x1b", line)
        page = outputs[5]
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotRegex(page, r"(?i)https?://|src=|href=|<link|@import")      # one local file, no remote assets


# ---------- wrong statuses, wrong drafts and probes out of scope ----------

class Regressions(StateCase):
    ABORT = ("CONNECTED(00000003)\n00AA:error:0A000172:SSL routines:tls12_check_peer_sigalg:legacy sigalg disallowed or unsupported:"
             "ssl/t1_lib.c:1:\n---\nSSL handshake has read 1200 bytes and written 126 bytes\nNew, (NONE), Cipher is (NONE)\n")

    def test_client_abort_is_untested_not_refused(self):
        r = probe.version_result("1.0", "openssl", probe.parse_openssl(self.ABORT))
        self.assertEqual((r["result"], r["accepted"], r["tag"]), ("untested", None, "U"))
        rec, _, _ = load_case("tls12-tls13-no-pq")
        rec["versions"]["1.0"] = r
        self.assertEqual(probe.finish(rec)["status"], "unknown")
        bare = probe.version_result("1.1", "curl", probe.parse_curl_tls("* Connected to example.com (192.0.2.10) port 443\ncurl: (35) error", 35))
        self.assertEqual(bare["result"], "untested")
        closed = "CONNECTED(00000003)\nSSL handshake has read 0 bytes and written 126 bytes\nNew, (NONE), Cipher is (NONE)\nwrite:errno=54\n"
        r = probe.version_result("1.0", "openssl", probe.parse_openssl(closed))
        self.assertEqual((r["result"], r["tag"]), ("refused", "L"))
        self.assertIn("closed the connection after the ClientHello", r["note"])
        _, _, sections = load_case("tls12-only")           # a real alert from the peer is still a refusal
        self.assertEqual(probe.version_result("1.0", "openssl", probe.parse_openssl(sections["v1.0"][2]))["note"], "server sent a TLS alert")

    def test_green_needs_complete_live_evidence(self):
        rec, _, _ = load_case("tls12-tls13-no-pq")
        rec["cert"].update(key_type="RSA", key_size=None)
        self.assertEqual(rules.status(rec)[0], "unknown")
        rec, _, _ = load_case("tls12-tls13-no-pq")
        rec["versions"]["1.1"]["tag"] = "U"
        st, reasons = rules.status(rec)
        self.assertEqual(st, "unknown")
        self.assertIn("not verified live", " ".join(reasons))
        rec, _, _ = load_case("tls13-pq-hybrid")
        rec["cert"]["tag"] = "U"
        self.assertEqual(rules.status(rec)[0], "unknown")

    def _inventory_with(self, disc, *flags):
        seen = {}
        real_d, real_p = discover.discover, probe.probe

        def fake_probe(host, port, allow=(), origin=None, suffixes=(), rec=None, openssl=None):
            seen[host] = origin
            if host == "boom.example.com":
                raise ValueError("bad header")
            return probe.finish(rec)

        discover.discover = lambda *a, **k: disc
        probe.probe = fake_probe
        try:
            rc, out = self.run_cli("inventory", "example.com", *flags)
        finally:
            discover.discover, probe.probe = real_d, real_p
        inv = json.load(open(os.path.join(common.STATE_ROOT, "radar-tls", "inventory.json")))
        return rc, seen, {e["host"]: e for e in inv}

    def _disc(self, live=()):
        ep = lambda h: {"host": h, "port": 443, "sources": ["dns:cloudflare"], "config": []}   # noqa: E731
        return {"endpoints": [ep("boom.example.com"), ep("www.example.com")], "claimed": ["example.com"], "not_checked": [],
                "dns_origins": {"www.example.com": "192.0.2.44"}, "live_addresses": list(live), "repo_origins": [], "certificates": []}

    def test_dns_record_address_needs_a_cloud_listing(self):
        rc, seen, inv = self._inventory_with(self._disc(), "--origin-check")
        self.assertIsNone(seen["www.example.com"])                       # a DNS record alone never becomes a target
        self.assertEqual(inv["www.example.com"]["origin_direct"]["result"], "untested")
        self.assertEqual(inv["www.example.com"]["origin_direct"]["tag"], "U")
        rc, seen, _ = self._inventory_with(self._disc(live=["192.0.2.44"]))
        self.assertIsNone(seen["www.example.com"])                       # listed, but the flag is off
        rc, seen, _ = self._inventory_with(self._disc(live=["192.0.2.44"]), "--origin-check")
        self.assertEqual(seen["www.example.com"], "192.0.2.44")          # nit 1: the cloud listing is now used
        rc, seen, _ = self._inventory_with(self._disc(), "--origin", "www.example.com=192.0.2.50")
        self.assertEqual(seen["www.example.com"], "192.0.2.50")          # typed by the user

    def test_location_header(self):
        loc, https, note = probe.safe_location("https://user:OpaqueExamplePassword@example.com:8443/x?t=1")
        self.assertEqual((loc, https), ("https://example.com:8443/x", True))
        self.assertIn("credentials", note)
        for bad in ("http://[::1", "https://example.com:notaport/", "//", "javascript:alert(1)", "\x00"):
            probe.safe_location(bad)                                      # never raises
        rec, _, _ = load_case("tls12-tls13-no-pq")
        res = {"default": {"connected": True}, "versions": {}, "port80": {"status": 301, "headers": {
            "location": "https://user:OpaqueExamplePassword@example.com/"}}}
        out = probe.assemble(probe.new_record("example.com", 443), res, classify=lambda h, hd: {"value": "direct", "tag": "U"})
        self.assertNotIn("OpaqueExamplePassword", json.dumps(out) + "\n".join(radar_tls.render_check(out)))
        res["port80"]["headers"]["location"] = "http://[::1"
        probe.assemble(probe.new_record("example.com", 443), res, classify=lambda h, hd: {"value": "direct", "tag": "U"})

    def test_one_bad_host_does_not_stop_the_inventory(self):
        rc, seen, inv = self._inventory_with(self._disc())
        self.assertEqual(rc, 0)
        self.assertEqual(inv["boom.example.com"]["status"], "unknown")
        self.assertIn("probe failed (ValueError)", inv["boom.example.com"]["not_probed"])
        self.assertIn("www.example.com", inv)

    def test_missing_evidence_is_not_a_closed_finding(self):
        old, _, _ = load_case("accepts-tls10")
        gone, _, _ = load_case("unreachable")
        fixed, _, _ = load_case("tls12-tls13-no-pq")
        sub = common.state_dir()
        common.write_private(os.path.join(sub, "previous.json"), json.dumps([old]))
        common.write_private(os.path.join(sub, "inventory.json"), json.dumps([gone]))
        rc, out = self.run_cli("diff")
        self.assertNotIn("finding closed", out)
        self.assertEqual(len(re.findall(r"finding unverified .* U$", out, re.M)), 2)
        common.write_private(os.path.join(sub, "inventory.json"), json.dumps([fixed]))
        rc, out = self.run_cli("diff")
        self.assertEqual(len(re.findall(r"finding closed .* L$", out, re.M)), 2)     # a live refusal does close it

    def test_no_invalid_or_no_op_drafts(self):
        nv = lambda directive, value, issue, kind="protocols": radar_tls.new_value(   # noqa: E731
            {"kind": kind, "directive": directive, "value": value}, issue)
        self.assertIsNone(nv("haproxy_ssl_min_ver", "TLSv1.2", "no-tls13"))
        self.assertEqual(nv("haproxy_ssl_min_ver", "TLSv1.0", "tls1.0-accepted"), "TLSv1.2")
        for value in ("1.2", "TLS_1_2", "TLSv1.2_2021"):
            self.assertIsNone(nv("policy", value, "no-tls13", "tls_policy"), value)
        self.assertEqual(nv("policy", "1.0", "tls1.0-accepted", "tls_policy"), "1.2")
        self.assertEqual(nv("nginx_ssl_protocols", "TLSv1.2", "no-tls13"), "TLSv1.2 TLSv1.3")
        self.assertIsNone(nv("nginx_ssl_protocols", "TLSv1.2 TLSv1.3", "no-tls13"))          # already right: no no-op diff
        self.assertIsNone(nv("nginx_ssl_protocols", "TLSv1 TLSv1.2", "cert-expiring"))
        self.assertEqual(nv("cdn_ssl_mode", "flexible", "origin-unencrypted", "origin_transport"), "strict")
        # end to end: an HAProxy minimum cannot fix a missing TLS 1.3, so nothing is drafted
        repo = os.path.join(self.tmp, "ha")
        os.makedirs(repo)
        open(os.path.join(repo, "haproxy.cfg"), "w").write("frontend fe\n    bind :443 ssl crt x ssl-min-ver TLSv1.2\n")
        rec, _, _ = load_case("tls12-only")
        rec["config"] = [{"kind": "protocols", "directive": "haproxy_ssl_min_ver", "value": "TLSv1.2", "min_version": "1.2",
                          "file": "haproxy.cfg", "line": 2, "scope": "default", "tag": "C", "repo": repo, "resource": "(file)"}]
        rec["in_effect"] = {"which": "default", "reason": "", "tag": "C"}
        common.write_private(os.path.join(common.state_dir(), "inventory.json"), json.dumps([rec]))
        rc, out = self.run_cli("fix", rec["findings"][0]["id"], "--no-probe")
        self.assertIn("no diff drafted", out)
        self.assertNotIn("TLSv1.2 TLSv1.3", out)
        self.assertIn("nothing to roll back", out)

    def test_disproved_finding_gets_no_draft(self):
        repo = self.make_repo()
        self.run_cli("inventory", repo, "example.com", "--no-probe")
        fid = rules.issue_id("api.example.com", 443, "tls1.0-accepted")
        real = radar_tls.recheck
        self.addCleanup(lambda: setattr(radar_tls, "recheck", real))
        radar_tls.recheck = lambda ep, kind, allow: ("gone", "TLS 1.0 is refused right now, so the finding no longer reproduces", "L")
        rc, out = self.run_cli("fix", fid)
        self.assertIn("nothing is drafted", out)
        for absent in ("ssl_protocols", "Rollback", "Validation", "restore "):
            self.assertNotIn(absent, out)
        self.assertIn("STOP. Nothing was applied", out)
        radar_tls.recheck = lambda ep, kind, allow: ("stands", "TLS 1.0 is accepted right now, so the finding stands", "L")
        rc, out = self.run_cli("fix", fid)
        self.assertIn("+    ssl_protocols TLSv1.2 TLSv1.3;", out)
        rc, out = self.run_cli("fix", fid, "--no-probe")
        self.assertIn("rests on the inventory, not on a fresh check", out)

    @unittest.skipUnless(OPENSSL, "openssl not installed")
    def test_certificate_findings_are_rechecked_live(self):
        cert, key = localtls.make_cert(OPENSSL, self.tmp, "localhost", "ec")
        srv = localtls.LocalTLS(cert, key)
        self.addCleanup(srv.close)
        ep = {"host": "localhost", "port": srv.port}
        self.assertEqual(radar_tls.recheck(ep, "rsa-under-3072", LOOP)[0], "gone")      # the server now has an EC key
        self.assertEqual(srv.connections, 1)
        self.assertEqual(radar_tls.recheck(ep, "origin-unencrypted", LOOP)[0], "unknown")

    def test_forbidden_roots_and_secret_names(self):
        repo = self.make_repo()
        open(os.path.join(repo, "passwords.yaml"), "w").write("ssl_policy: ELBSecurityPolicy-2016-08\n")
        open(os.path.join(repo, "api-token.json"), "w").write('{"ssl_policy": "ELBSecurityPolicy-2016-08"}\n')
        os.makedirs(os.path.join(repo, "secrets"))
        open(os.path.join(repo, "secrets", "lb.tf"), "w").write('ssl_policy = "ELBSecurityPolicy-2016-08"\n')
        opened, real_open = [], builtins.open

        def spy(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        link = os.path.join(self.tmp, "link-to-tf")
        os.symlink(os.path.join(repo, ".terraform"), link)
        good = os.path.join(self.tmp, "link-to-repo")
        os.symlink(repo, good)
        builtins.open = spy
        try:
            for root in (os.path.join(repo, ".terraform"), link):
                nc = []
                found, _ = discover.discover_files(root, "config dir", nc)
                self.assertEqual(found, {})
                self.assertIn("refused", nc[0])
            nc = []
            found, _ = discover.discover_files(good, "repo", nc)        # a typed symlink is fine when it resolves somewhere allowed
            self.assertIn(("www.example.com", 443), found)
        finally:
            builtins.open = real_open
        names = {os.path.basename(p) for p in opened if p.startswith(self.tmp)}
        self.assertEqual(names, {"main.tf", "nginx.conf"})

    def test_address_rules(self):
        wide = common.parse_ranges(["169.254.0.0/16", "224.0.0.0/8", "ff00::/32", "127.0.0.0/8"])
        for a in ("224.0.0.1", "ff02::1", "::127.0.0.1", "::10.0.0.1", "64:ff9b::a9fe:a9fe", "64:ff9b::a00:1", "fe80::1%en0"):
            self.assertFalse(common.address_ok(a, wide)[0], a)
        self.assertTrue(common.address_ok("64:ff9b::5db8:d822")[0])       # NAT64 form of a public IPv4 address
        self.assertTrue(common.address_ok("::1", common.parse_ranges(["::1/128"]))[0])
        for too_wide in ("0.0.0.0/0", "::/0", "10.0.0.0/7"):
            with self.assertRaises(common.RadarError):
                common.parse_ranges([too_wide])

    def test_zone_and_scope_must_be_claimable(self):
        for z in ("zone:org", "zone:co.uk", "zone:github.io", "zone:cloudfront.net", "zone:amazonaws.com", "zone:com.au"):
            with self.assertRaises(common.RadarError, msg=z):
                discover.parse_scope([z])
        scope = discover.parse_scope(["github.io", "org", "example.com", "192.0.2.1"])
        self.assertEqual([h for h, _ in scope["hosts"]], ["example.com", "192.0.2.1"])
        self.assertEqual(scope["labels"], ["github.io", "org"])
        rc, out = self.run_cli("inventory", "zone:org", "--no-probe")
        self.assertEqual(rc, 2)

    def test_provider_api_redirects_off_and_certificates_checked(self):
        import http.server
        import ssl
        import urllib.error
        hits = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append((self.path, self.headers.get("Authorization")))
                self.send_response(302 if self.path == "/start" else 200)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        import urllib.request
        req = urllib.request.Request("http://127.0.0.1:%d/start" % srv.server_port, headers={"Authorization": "Bearer local-test-value"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            discover.cdn_opener().open(req, timeout=5)
        self.assertEqual(cm.exception.code, 302)
        self.assertEqual([p for p, _ in hits], ["/start"])                 # the redirect was not followed, the token went nowhere else
        ctx = discover.cdn_context()
        self.assertEqual((ctx.verify_mode, ctx.check_hostname), (ssl.CERT_REQUIRED, True))
        handlers = discover.cdn_opener().handlers
        https = [h for h in handlers if isinstance(h, urllib.request.HTTPSHandler)]
        self.assertEqual(len(https), 1)
        self.assertEqual(https[0]._context.verify_mode, ssl.CERT_REQUIRED)
        self.assertFalse([h for h in handlers if type(h) is urllib.request.HTTPRedirectHandler])
        src = open(os.path.join(SCRIPTS, "discover.py")).read()
        self.assertIn("opener = cdn_opener()", src)
        self.assertNotRegex(src, r"urlopen\(|_create_unverified_context|CERT_NONE")

    def test_more_secret_shapes_are_redacted(self):
        for text in ("ghp_" + "a1B2" * 9, "xoxb-1234567890-abcdefghij", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc",
                     "https://user:hunter2hunter2@example.com/"):
            self.assertTrue(common.has_secret(text), text)
            self.assertNotIn(text, common.redact(text))


class Evidence(StateCase):
    def test_closed_needs_live_evidence_for_every_kind(self):
        base = probe.new_record("example.com", 443)
        weak = {       # evidence that looks like a fix but is config-only, unverified or missing
            "tls1.0-accepted": {"versions": {"1.0": {"accepted": False, "tag": "U"}}},
            "tls1.1-accepted": {"versions": {"1.1": {"accepted": None, "tag": "U"}}},
            "no-tls13": {"versions": {"1.3": {"accepted": True, "tag": "C"}}},
            "rsa-under-3072": {"cert": {"key_type": "RSA", "key_size": None, "tag": "L"}},
            "cert-expiring": {"cert": {"key_type": "ECDSA", "days_remaining": None, "tag": "L"}},
            "origin-reachable-directly": {"origin_direct": {"result": "no_answer", "tag": "U"}},
            "origin-unencrypted": {"origin_transport": {"value": "https", "tag": "C"}},
        }
        strong = {
            "tls1.0-accepted": {"versions": {"1.0": {"accepted": False, "tag": "L"}}},
            "tls1.1-accepted": {"versions": {"1.1": {"accepted": False, "tag": "L"}}},
            "no-tls13": {"versions": {"1.3": {"accepted": True, "tag": "L"}}},
            "rsa-under-3072": {"cert": {"key_type": "RSA", "key_size": 4096, "tag": "L"}},
            "cert-expiring": {"cert": {"key_type": "ECDSA", "days_remaining": 80, "tag": "L"}},
            "origin-reachable-directly": {"origin_direct": {"result": "no_answer", "tag": "L"}},
            "origin-unencrypted": {"origin_transport": {"value": "https", "tag": "L"}},
        }
        for kind in weak:
            self.assertFalse(rules.disproved(dict(base, **weak[kind]), kind), kind)
            self.assertTrue(rules.disproved(dict(base, **strong[kind]), kind), kind)
        self.assertFalse(rules.disproved(dict(base, cert={"key_type": "RSA", "key_size": 4096, "tag": "C"}), "rsa-under-3072"))
        # the reported case through diff: origin http [C] then https [C]
        old = probe.finish(dict(probe.new_record("cdn.example.com", 443), origin_transport={"value": "http", "tag": "C"}, not_probed="x"))
        new = probe.finish(dict(probe.new_record("cdn.example.com", 443), origin_transport={"value": "https", "tag": "C"}, not_probed="x"))
        sub = common.state_dir()
        common.write_private(os.path.join(sub, "previous.json"), json.dumps([old]))
        common.write_private(os.path.join(sub, "inventory.json"), json.dumps([new]))
        rc, out = self.run_cli("diff")
        self.assertNotIn("finding closed", out)
        self.assertRegex(out, r"finding unverified .* U\n")

    def test_recheck_with_a_missing_measurement_is_unknown(self):
        real_attempt, real_resolve, real_bin = probe.attempt, common.resolve, common.openssl_bin
        common.resolve = lambda host: ["93.184.216.34"]
        common.openssl_bin = lambda: "/opt/fake/openssl"

        def restore():
            probe.attempt, common.resolve, common.openssl_bin = real_attempt, real_resolve, real_bin

        self.addCleanup(restore)
        ep = {"host": "example.com", "port": 443}
        cases = [("rsa-under-3072", {"key_type": "RSA", "key_size": None, "days_remaining": 80}, "unknown", "U"),
                 ("cert-expiring", {"key_type": "ECDSA", "key_size": 256, "days_remaining": None}, "unknown", "U"),
                 ("rsa-under-3072", {"key_type": "RSA", "key_size": 2048, "days_remaining": 80}, "stands", "L"),
                 ("rsa-under-3072", {"key_type": "RSA", "key_size": 4096, "days_remaining": None}, "gone", "L"),
                 ("cert-expiring", {"key_type": "ECDSA", "key_size": 256, "days_remaining": 80}, "gone", "L"),
                 ("cert-expiring", {"key_type": "ECDSA", "key_size": 256, "days_remaining": 3}, "stands", "L")]
        for kind, cert, state, tag in cases:
            probe.attempt = lambda argv, parse, cert=cert: ({"connected": True, "cipher": "x", "cert": cert}, 1)
            got = radar_tls.recheck(ep, kind, ())
            self.assertEqual((got[0], got[2]), (state, tag), (kind, cert))

    def test_provider_suffix_zones_are_refused(self):
        for z in ("zone:us-east-1.elb.amazonaws.com", "zone:eu-west-1.amazonaws.com", "zone:someone.github.io", "zone:d1.cloudfront.net",
                  "zone:amazonaws.com", "zone:co.uk"):
            with self.assertRaises(common.RadarError, msg=z):
                discover.parse_scope([z])
        self.assertEqual(discover.parse_scope(["zone:example.co.uk"])["zones"], ["example.co.uk"])     # under a registry suffix: fine
        conf = os.path.join(self.tmp, "conf")
        os.makedirs(conf)
        open(os.path.join(conf, "nginx.conf"), "w").write(
            "server {\n    server_name other-tenant.us-east-1.elb.amazonaws.com;\n    ssl_protocols TLSv1;\n}\n"
            "server {\n    server_name deeper.mine.us-east-1.elb.amazonaws.com;\n    ssl_protocols TLSv1;\n}\n")
        result = discover.discover(["mine.us-east-1.elb.amazonaws.com"], config_dir=conf)       # a single typed hostname there
        eps = {e["host"]: e.get("not_probed") for e in result["endpoints"]}
        self.assertIsNone(eps["mine.us-east-1.elb.amazonaws.com"])
        self.assertEqual(eps["other-tenant.us-east-1.elb.amazonaws.com"], "outside the domains typed in the scope")
        self.assertEqual(eps["deeper.mine.us-east-1.elb.amazonaws.com"], "outside the domains typed in the scope")
        self.assertEqual(result["claimed"], [])

    def test_unprobeable_dns_names_are_skipped_and_counted(self):
        api = ProviderApi("test_counts_only")
        api.setUp()
        real = api.fetch

        def fetch(path, token, body=None):
            data = real(path, token, body)
            if "dns_records" in path:
                data["result"] = [{"type": "CNAME", "name": "selector1._domainkey.example.com", "content": "x.example.net", "proxied": False},
                                  {"type": "A", "name": "-bad.example.com", "content": "192.0.2.1", "proxied": False}] + data["result"]
            return data

        result = discover.discover(["zone:example.com"], cdn="cloudflare:" + api.ZONE, fetch=fetch, environ=api.ENV)
        hosts = {e["host"] for e in result["endpoints"]}
        self.assertTrue({"www.example.com", "direct.example.com"} <= hosts)      # later records are still listed
        self.assertIn("2 records skipped, their names are not probeable hostnames", " ".join(result["not_checked"]))


# ---------- confirmed identities, subdomains, Orca, one inventory per domain ----------

class FakeClouds:
    """aws with two profiles and gcloud with two projects. Extra fields must never be needed."""

    def __init__(self):
        self.calls, self.profiles, self.projects = [], ["dev", "prod"], ["proj-one", "proj-two"]
        self.account, self.expired, self.deny = "123456789012", (), ()

    def __call__(self, argv, timeout, env):
        self.calls.append(argv[1:])
        cmd = " ".join(a for a in argv[1:4] if not a.startswith("-"))
        profile = next((a[10:] for a in argv if a.startswith("--profile=")), None)
        if any(cmd.startswith(d) for d in self.deny) or profile in self.expired:
            return 255, "", "AccessDenied secret detail"
        if cmd == "configure list-profiles":
            return 0, "\n".join(self.profiles) + "\n", ""
        if cmd == "sts get-caller-identity":
            return 0, json.dumps({"Account": self.account if profile == "dev" else "210987654321", "Arn": "arn:aws:iam::%s:user/a" % profile}), ""
        data = {"auth list": [{"account": "user@example.com", "status": "ACTIVE"}],
                "projects list": [{"projectId": p} for p in self.projects],
                "compute ssl-policies list": [{"name": "modern", "minTlsVersion": "TLS_1_2"}],
                "compute target-https-proxies list": [{"selfLink": "px", "name": "px", "sslPolicy": "x/modern"}],
                "compute forwarding-rules list": [{"target": "px", "loadBalancingScheme": "EXTERNAL", "IPAddress": "192.0.2.7", "portRange": "443-443"}],
                "compute ssl-certificates list": [{"name": "c", "managed": {"domains": ["cert.example.com"]}}],
                "dns managed-zones list": [{"name": "z", "visibility": "public"}, {"name": "inside", "visibility": "private"}],
                "dns record-sets list": [{"name": "app.example.com."}]}
        if cmd.startswith("projects describe"):
            return 0, json.dumps({"projectId": argv[3]}), ""
        return 0, json.dumps(data.get(cmd, {} if "aws" in argv[0] else [])), ""


class Tty(io.StringIO):
    def isatty(self):
        return True


class Confirmed(StateCase):
    def setUp(self):
        super().setUp()
        which, inst = shutil.which, confirm.installed
        shutil.which = lambda name, path=None: "/opt/fake/" + name
        confirm.installed = lambda provider: True
        self.addCleanup(lambda: (setattr(shutil, "which", which), setattr(confirm, "installed", inst)))
        self.fake = FakeClouds()
        self.parents = ["python3", "-zsh", "login", "Terminal"]
        real = getattr(confirm, "ancestors", None)
        confirm.ancestors = lambda: self.parents
        self.addCleanup(lambda: setattr(confirm, "ancestors", real))

    def confirm(self, provider, typed, environ=None):
        stdin, out = sys.stdin, Tty()
        sys.stdin = Tty(typed)
        try:
            with contextlib.redirect_stdout(out):
                confirm.confirm(provider, self.fake, environ or {})
        finally:
            sys.stdin = stdin
        return out.getvalue()

    def sources(self, **k):
        notes, said = [], []
        return confirm.sources(notes, self.fake, said.append, **k), " ".join(notes), " ".join(said)

    def test_nothing_is_confirmed_without_a_person_at_a_terminal(self):
        for provider in ("aws", "gcp"):
            rc, out = self.run_cli("confirm", provider)          # stdout is captured here, so this is not a terminal
            self.assertEqual(rc, 2)
            self.assertIn("interactive terminal", out)
        with self.assertRaises(common.RadarError):
            self.confirm("aws", "123456789012\n210987654321\n", {"CLAUDECODE": "1"})
        rc, out = self.run_cli("inventory", "example.com", "--no-probe")
        self.assertEqual(rc, 0, out)
        self.assertEqual(confirm.load(), {})
        report = self.run_cli("report")[1]
        self.assertIn("cloud:aws: not confirmed, nothing was read; run this in your own terminal: " + confirm.command("aws"), report)
        self.assertEqual(self.fake.calls, [])
        with self.assertRaises(SystemExit):                       # there is no yes flag
            self.run_cli("confirm", "aws", "--yes")

    def test_agent_with_a_terminal_cannot_confirm(self):
        typed = "123456789012\n210987654321\n"
        for var in ("CODEX_THREAD_ID", "CLAUDECODE", "GEMINI_CLI", "CURSOR_AGENT"):
            with self.assertRaises(common.RadarError, msg=var):
                self.confirm("aws", typed, {var: "1"})
        for parents in (["zsh", "codex", "node"], ["zsh", "claude", "disclaimer", "Claude"], None):     # None: could not be read
            self.parents = parents
            with self.assertRaises(common.RadarError, msg=parents):
                self.confirm("aws", typed)
        self.assertEqual((confirm.load(), self.fake.calls), ({}, []))
        self.parents = ["python3", "zsh", "Claude"]               # a person in the desktop app's own terminal panel
        self.confirm("aws", typed)
        self.assertIn("aws", confirm.load())

    def test_unreadable_attached_policy_is_unknown_not_red(self):
        def record(result, host):
            e = next(e for e in result["endpoints"] if e["host"] == host)
            return probe.finish(radar_tls.apply_config(probe.new_record(host, 443), e))

        self.fake.deny = ("compute ssl-policies",)
        rec = record(discover.discover([], cloud=["gcp:proj-one"], runner=self.fake), "192.0.2.7")
        self.assertEqual((rec["status"], rec["findings"], rec["config_min_version"], rec["in_effect"]["tag"]), ("unknown", [], None, "U"))
        self.assertIsNone(rec["default_setting"])
        plain = FakeClouds()
        real = plain.__call__

        def no_policy(argv, timeout, env):                        # nothing attached: the platform default applies
            rc, out, err = real(argv, timeout, env)
            return rc, out.replace("x/modern", ""), err

        rec = record(discover.discover([], cloud=["gcp:proj-one"], runner=no_policy), "192.0.2.7")
        self.assertEqual((rec["status"], rec["config_min_version"]["value"]), ("red", "1.0"))
        aws = FakeCloud()

        def custom(argv, timeout, env):                           # AWS: a policy name that was not listed
            rc, out, err = aws(argv, timeout, env)
            return rc, out.replace("ELBSecurityPolicy-2016-08", "custom").replace("TLSv1.2_2021", "unheard-of"), err

        result = discover.discover([], cloud=["aws:123456789012"], runner=custom)
        for host in ("web-1.us-east-1.elb.example.com", "static.example.com"):
            rec = record(result, host)
            self.assertFalse([f for f in rec["findings"] if f["kind"].startswith("tls1")], host)
            self.assertEqual((rec["config_min_version"], rec["in_effect"]["tag"]), (None, "U"), host)

    def test_ids_must_be_typed(self):
        for typed in ("", "\n", "yes\n", "123456789012\n", "123456789012\nyes\n"):
            with self.assertRaises(common.RadarError):
                self.confirm("aws", typed)
        self.assertEqual(confirm.load(), {})
        self.confirm("aws", "123456789012\n210987654321\n")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(common.STATE_ROOT, confirm.FILE)).st_mode), 0o600)

    def test_changed_new_or_old_asks_again(self):
        self.confirm("aws", "123456789012\n210987654321\n")
        got, notes, said = self.sources()
        self.assertEqual(got, [("aws:123456789012", "dev"), ("aws:210987654321", "prod")])
        late = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=31)
        self.assertEqual(self.sources(now=late)[0], [])
        self.fake.profiles.append("new")
        got, notes, _ = self.sources()
        self.assertEqual(got, [])
        self.assertIn("changed since it was confirmed", notes)
        self.fake.profiles.remove("new")
        self.fake.account = "999999999999"
        self.assertEqual(self.sources()[0], [])

    def test_only_identity_and_names_before_confirmation(self):
        for provider, typed in (("aws", "x\n"), ("gcp", "x\n")):
            with self.assertRaises(common.RadarError):
                self.confirm(provider, typed)
        seen = {tuple(c[:2]) for c in self.fake.calls}
        self.assertEqual(seen, {("configure", "list-profiles"), ("sts", "get-caller-identity"), ("auth", "list"), ("projects", "list")})

    def test_expired_login_is_not_checked(self):
        self.confirm("aws", "123456789012\n210987654321\n")
        self.fake.expired = ("prod",)
        got, notes, _ = self.sources()
        self.assertEqual(got, [("aws:123456789012", "dev")])
        self.assertIn("profile prod: not signed in", notes)

    def test_identity_is_printed_first_and_no_cloud_turns_it_off(self):
        self.confirm("gcp", "proj-one\n")
        _, _, said = self.sources()
        self.assertRegex(said, r"signed in as user@example.com.*proj-one, proj-two")
        real = confirm.sources
        confirm.sources = _blocked
        try:
            rc, out = self.run_cli("inventory", "example.com", "--no-probe", "--no-cloud")
        finally:
            confirm.sources = real
        self.assertEqual(rc, 0, out)

    def test_target_cap_and_denied_calls_are_not_checked(self):
        self.confirm("gcp", "proj-one\n")
        got, notes, _ = self.sources(max_targets=1)
        self.assertEqual(len(got), 1)
        self.assertIn("1 projects or profiles skipped, over the limit of 1 (--max-targets raises it): proj-two", notes)
        self.fake.deny = ("compute ssl-certificates",)
        result = discover.discover(["example.com"], cloud=got, runner=self.fake)
        self.assertIn("compute ssl-certificates list: failed or denied", " ".join(result["not_checked"]))
        self.assertNotIn("secret detail", json.dumps(result))
        eps = {e["host"]: e for e in result["endpoints"]}
        self.assertTrue(eps["192.0.2.7"]["claimed"])              # the rest of the project is still listed
        self.assertIn("dns:clouddns", eps["app.example.com"]["sources"])
        self.assertFalse(any("--zone=inside" in c for c in self.fake.calls))

    def test_custom_hostnames_need_a_typed_domain(self):
        fake = FakeCloud()
        eps = {e["host"]: e for e in discover.discover(["example.org"], cloud=["aws:123456789012"], runner=fake)["endpoints"]}
        self.assertNotIn("not_probed", eps["web-1.us-east-1.elb.example.com"])
        self.assertIn("outside the domains typed", eps["static.example.com"]["not_probed"])
        self.assertNotIn("not_probed", eps["shop.example.org"])   # a Route 53 name under the typed domain
        self.assertFalse(any("--hosted-zone-id=/hostedzone/Z2" in c for c in fake.calls))

    def test_every_command_is_a_projected_read(self):
        banned = r"lambda|functions?|apikeys?|api-keys|apigateway|instances?|instance-templates|ecs|task-def|cloudformation|templates?|" \
                 r"ssm|parameters?|secrets?|secretsmanager|deployment-manager|runtimeconfig|kms|iam"
        for provider, cmds in discover.CLOUD_COMMANDS.items():
            for cmd, fields in cmds.items():
                self.assertRegex(cmd[-1], r"^(list|describe|get-caller-identity)")
                self.assertNotRegex(" ".join(cmd), r"\b(create|delete|update|put|modify|set|add|remove|import|export|start|run|login)\b")
                self.assertFalse([p for p in cmd if re.fullmatch(banned, p) or re.search(r"function|api-key|user-data|secret|parameter|template", p)], cmd)
                argv = discover.cloud_argv(provider, cmd)
                if cmd == ("configure", "list-profiles"):         # plain names, no fields to project
                    continue
                self.assertTrue(fields)
                self.assertNotIn("@", fields)
                self.assertIn("--query=" + fields if provider == "aws" else "--format=json(%s)" % fields, argv)
        self.assertNotIn("Header", discover.CLOUD_COMMANDS["aws"][("cloudfront", "list-distributions")])
        for bad in ("--query=x", "--format=json", "--endpoint-url=http://x", "--filter=x"):
            with self.assertRaises(common.RadarError):
                discover.cloud_argv("aws", ("ec2", "describe-addresses"), (bad,))


class Subdomains(StateCase):
    ROWS = [{"common_name": "example.com", "name_value": "www.example.com\n*.example.com\napi.example.com"},
            {"common_name": "API.example.com", "name_value": "notexample.com\nevil.example.com.example.net\n-x.example.com\nme@example.com"}]

    def test_passive_and_only_typed_public_domains_are_sent(self):
        sent, said, notes = [], [], []
        got = subdomains.find(["example.com", "a.example.com", "db.corp", "192.0.2.1"], notes, (), lambda t: said.append((t, len(sent))),
                              fetch=lambda d: sent.append(d) or self.ROWS)
        self.assertEqual(sent, ["example.com"])
        self.assertEqual(said[0][1], 0)                           # said before the first lookup
        self.assertIn("Sending example.com to: crt.sh", said[0][0])
        self.assertEqual([e["host"] for e in got], ["api.example.com", "example.com", "www.example.com"])
        self.assertIn("to install it yourself: " + subdomains.INSTALL, " ".join(notes))

    def test_tools_run_passive_with_an_empty_home(self):
        seen = {}

        def runner(argv, timeout, env):
            seen.update(argv=argv, env=env, files=os.listdir(env["HOME"]))
            return 0, "new.example.com\nother.example.net\n", ""

        tool = subdomains.tool
        self.addCleanup(lambda: setattr(subdomains, "tool", tool))
        subdomains.tool = lambda n: "/opt/fake/" + n if n == "subfinder" else None
        got = subdomains.find(["example.com"], [], (), lambda t: None, runner, lambda d: [])
        self.assertEqual([e["host"] for e in got], ["new.example.com"])
        self.assertEqual(seen["argv"], ["/opt/fake/subfinder", "-silent", "-duc", "-d", "example.com"])
        self.assertEqual(seen["files"], [])
        self.assertFalse(os.path.exists(seen["env"]["HOME"]))
        self.assertNotEqual(seen["env"]["HOME"], os.path.expanduser("~"))

    def test_internal_names_and_single_hosts_are_never_sent(self):
        sent, real = [], subdomains.ct_fetch
        self.addCleanup(lambda: setattr(subdomains, "ct_fetch", real))
        subdomains.ct_fetch = lambda d: sent.append(d) or []
        self.run_cli("inventory", "vault.corp.example.com", "www.example.com", "zone:eu.corp.example.com", "zone:x.internal.example.org", "--no-probe")
        self.assertEqual(sent, [])
        self.run_cli("inventory", "example.co.uk", "vault.example.com", "zone:dev.example.org", "a.example.com.au", "--no-probe")
        self.assertEqual(sorted(sent), ["dev.example.org", "example.co.uk"])
        for label in ("corp", "internal", "intranet", "lan", "local", "private"):
            self.assertEqual(subdomains.lookup_domains(["a.%s.example.com" % label, label + ".com"], ["a.%s.example.com" % label]), [])

    def test_subfinder_is_the_only_lookup_tool(self):
        for path in glob.glob(os.path.join(SCRIPTS, "*.*")) + glob.glob(os.path.join(os.path.dirname(HERE), "*.md")):
            with open(path, encoding="utf-8") as fh:
                self.assertNotIn("ama" + "ss", fh.read().lower(), path)

    def test_every_outside_target_must_be_a_known_cdn(self):
        out = lambda *c: subdomains.outside(c, ["example.com"], {"lb.example.org"})   # noqa: E731
        self.assertIsNone(out("d1.cloudfront.net"))
        self.assertIsNone(out("a.example.com", "x.edgekey.net", "y.akamaiedge.net"))
        self.assertEqual(out("help.example.net", "d1.cloudfront.net"), "help.example.net")
        self.assertEqual(out("d1.cloudfront.net", "help.example.net"), "help.example.net")
        self.assertEqual(out("lb.example.org", "help.example.net"), "help.example.net")
        self.assertEqual(out("notcloudfront.net"), "notcloudfront.net")

    def test_cloud_values_cannot_name_a_file_or_an_option(self):
        which = shutil.which
        shutil.which = lambda name, path=None: "/opt/fake/" + name
        self.addCleanup(lambda: setattr(shutil, "which", which))
        values = ("file:///etc/passwd", "fileb:///etc/passwd", "-x", "--debug", "@/etc/passwd", "")
        for v in values:
            for opt in ("",) + tuple("--%s=" % o for o in ("project", "profile", "region", "zone", "hosted-zone-id")):
                for provider, cmd in (("aws", ("elbv2", "describe-listeners")), ("gcp", ("dns", "record-sets", "list"))):
                    with self.assertRaises(common.RadarError, msg=opt + v):
                        discover.cloud_argv(provider, cmd, (opt + v,))
        for v in ("team:prod", "me@example.com", "Dev Account/Admin", "a+b"):      # valid AWS profile names
            self.assertIn("--profile=" + v, discover.cloud_argv("aws", ("sts", "get-caller-identity"), ("--profile=" + v,)))
        for v in ("https://example.com/x", "a\nb", "a b://c"):
            with self.assertRaises(common.RadarError, msg=v):
                discover.cloud_argv("aws", ("sts", "get-caller-identity"), ("--profile=" + v,))
        arn = "arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/web/abc"
        self.assertIn(arn, discover.cloud_argv("aws", ("elbv2", "describe-listeners"), ("--load-balancer-arn", arn)))

    def test_docs_limit_the_one_off_flag_to_typed_ids(self):
        for name in ("SKILL.md",):
            with open(os.path.join(os.path.dirname(HERE), name), encoding="utf-8") as fh:
                self.assertIn("uses `--cloud` only with an ID the user typed", " ".join(fh.read().split()), name)

    def test_lookups_can_be_switched_off_and_one_failure_is_noted(self):
        real = subdomains.ct_fetch
        self.addCleanup(lambda: setattr(subdomains, "ct_fetch", real))
        subdomains.ct_fetch = _blocked
        rc, out = self.run_cli("inventory", "example.com", "--no-probe", "--no-subdomains")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("Sending", out)
        rc, out = self.run_cli("inventory", "example.com", "--no-probe")      # the fake raises: noted, not fatal
        self.assertEqual(rc, 0, out)
        self.assertIn("ct:crt.sh could not be read", self.run_cli("report")[1])

    def test_third_party_and_dangling_names(self):
        ans = {"shop.example.com": ("ok", ["shops.example.net"]), "old.example.com": ("nxdomain", ["gone.example.net"]),
               "dead.example.com": ("nxdomain", []), "lb.example.com": ("ok", ["lb-1.example.org"]), "typed.example.com": ("ok", ["x.example.net"]),
               "odd.example.com": ("unknown", [])}
        eps = [{"host": h, "port": 443, "sources": ["ct:crt.sh"], "config": []} for h in ans]
        disc = {"endpoints": eps + [{"host": "lb-1.example.org", "port": 443, "sources": ["cloud:aws"], "config": [], "claimed": True}],
                "claimed": ["example.com"], "not_checked": []}
        subdomains.classify(disc, {"typed.example.com"}, lambda h: dict(zip(("status", "cnames"), ans[h])))
        got = {e["host"]: e for e in disc["endpoints"]}
        self.assertIn("third-party hosted", got["shop.example.com"]["not_probed"])
        self.assertNotIn("not_probed", got["lb.example.com"])     # points at the account's own load balancer
        self.assertNotIn("not_probed", got["typed.example.com"])
        self.assertIn("could not be checked", got["odd.example.com"]["not_probed"])
        self.assertNotIn("dead.example.com", got)
        rec = probe.finish(radar_tls.apply_config(probe.new_record("old.example.com", 443), got["old.example.com"]))
        self.assertEqual([f["kind"] for f in rec["findings"]], ["dangling-cname"])
        self.assertEqual(rec["status"], "amber")
        self.assertTrue(rules.disproved({"dns": {"dangling": False, "tag": "L"}}, "dangling-cname"))
        self.assertFalse(rules.disproved({}, "dangling-cname"))

    def test_dig_output_is_parsed(self):
        head = ";; ->>HEADER<<- opcode: QUERY, status: %s, id: 1\n"
        out = [head % "NXDOMAIN" + "old.example.com.\t300\tIN\tCNAME\tgone.example.net.\n"]
        real, isfile = common.run, os.path.isfile
        common.run = lambda argv, *a, **k: (0, out[0], "")
        os.path.isfile = lambda p: True
        try:
            self.assertEqual(DNS_LOOKUP("old.example.com"), {"status": "nxdomain", "cnames": ["gone.example.net"]})
            out[0] = head % "NOERROR" + "a.example.com. 300 IN A 192.0.2.1\n"
            self.assertEqual(DNS_LOOKUP("a.example.com")["status"], "ok")
            out[0] = head % "SERVFAIL"
            self.assertEqual(DNS_LOOKUP("a.example.com")["status"], "unknown")
        finally:
            common.run, os.path.isfile = real, isfile

    def test_host_limit_covers_found_names(self):
        real = subdomains.ct_fetch
        self.addCleanup(lambda: setattr(subdomains, "ct_fetch", real))
        subdomains.ct_fetch = lambda d: [{"name_value": "\n".join("h%d.example.com" % i for i in range(201))}]
        rc, out = self.run_cli("inventory", "zone:example.com", "--no-probe")
        self.assertEqual(rc, 2)
        self.assertIn("over the limit of 200", out)

    def test_orca_is_off_and_the_import_keeps_hosts_and_tls_only(self):
        path = os.path.join(self.tmp, "orca.json")
        json.dump({"data": [{"anything": "www.example.com", "v": "TLSv1.0", "alert": "Public database", "key": "hunter2hunter2"},
                            {"u": "https://api.example.com/x?t=1"}, {"n": "shop.example.net"}]}, open(path, "w"))
        notes = []
        got = subdomains.orca_import(path, ["example.com"], notes)
        self.assertEqual([e["host"] for e in got], ["api.example.com", "www.example.com"])
        self.assertEqual([(c["value"], c["tag"]) for c in got[1]["config"]], [("TLSv1.0", "C")])
        self.assertNotRegex(json.dumps([got, notes]), "hunter2|database|example.net")
        open(path, "w").write("[" * 200000)
        self.assertEqual(subdomains.orca_import(path, ["example.com"], notes), [])
        self.run_cli("inventory", "example.com", "--no-probe")
        self.assertIn("orca: off", self.run_cli("report")[1])

    def test_one_inventory_per_domain(self):
        inv = lambda *s: self.assertEqual(self.run_cli("inventory", *s, "--no-probe")[0], 0)   # noqa: E731
        inv("example.com", "zone:example.org")
        inv("example.com", "new.example.com")
        folder = os.path.join(common.STATE_ROOT, common.DOMAIN_SUB)
        self.assertEqual(sorted(os.listdir(folder)), ["latest-example.com.json", "latest-example.org.json", "previous-example.com.json"])
        for n in os.listdir(folder):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(folder, n)).st_mode), 0o600)
        out = self.run_cli("report", "--domain", "example.org")[1]
        self.assertIn("www.example.org", out)
        self.assertNotIn("example.com", out.replace("to install", ""))
        out = self.run_cli("report", "--domain", "all")[1]
        self.assertIn("new.example.com", out)
        self.assertIn("www.example.org", out)
        self.assertRegex(self.run_cli("diff", "--domain", "example.com")[1], r"added\s+new\.example\.com")
        out = self.run_cli("diff", "--domain", "all")[1]
        self.assertRegex(out, r"added\s+new\.example\.com")
        self.assertNotIn("example.org", out)
        self.assertEqual(self.run_cli("report", "--domain", "../../x")[0], 2)
        for bad in ("../x", "a/b.com", ".."):
            with self.assertRaises(common.RadarError):
                radar_tls.domain_file("latest", bad)


class Setup(StateCase):
    def rows(self, missing=(), old=False, platform="darwin"):
        return setup_check.check(lambda n: None if n in missing else "/bin/" + n, lambda p: not old, platform)

    def test_nothing_missing(self):
        self.assertIn("Everything is installed.", setup_check.lines(self.rows()))

    def test_required_tools_come_first_with_their_install_command(self):
        text = setup_check.lines(self.rows(("aws", "openssl")), "darwin", "/opt/homebrew/bin/brew")
        self.assertIn("brew install openssl", text[-2])
        self.assertIn("brew install awscli", text[-1])

    def test_old_openssl_and_missing_homebrew_are_reported(self):
        text = "\n".join(setup_check.lines(self.rows(old=True), "darwin", ""))
        self.assertRegex(text, r"openssl +required +old")
        self.assertIn("https://brew.sh", text)

    def test_install_commands_are_valid_shell(self):
        for platform in ("darwin", "linux"):
            for r in self.rows(platform=platform):
                if r["install"].startswith(("brew ", "sudo ")):
                    self.assertEqual(common.run(["/bin/sh", "-n", "-c", r["install"]])[0], 0, r["install"])

    def test_linux_gets_linux_commands(self):
        text = "\n".join(setup_check.lines(self.rows(("dig",), platform="linux"), "linux", ""))
        self.assertIn("sudo apt install dnsutils", text)
        self.assertNotIn("brew", text)

    def test_probing_stops_without_openssl_and_warns_for_the_rest(self):
        real = setup_check.check
        self.addCleanup(lambda: setattr(setup_check, "check", real))
        no_openssl, no_dig = self.rows(("openssl",)), self.rows(("dig",))
        setup_check.check = lambda: no_openssl
        rc, out = self.run_cli("check", "example.com")
        self.assertEqual(rc, 2)
        self.assertIn("run setup", out)
        setup_check.check = lambda: no_dig
        self.assertIn("dig is missing", self.run_cli("check", "10.0.0.1")[1])


class Hygiene(unittest.TestCase):
    FILES = sorted(glob.glob(os.path.join(HERE, "*")) + glob.glob(os.path.join(SCRIPTS, "*")) + glob.glob(os.path.join(HERE, "fixtures", "*"))
                   + glob.glob(os.path.join(os.path.dirname(HERE), "*.md")))

    def test_plain_hyphens_only(self):
        for path in self.FILES:
            if os.path.isfile(path):
                text = open(path, encoding="utf-8").read()
                self.assertNotRegex(text, DASHES, path)

    def test_no_code_path_that_applies_anything(self):
        for name in ("common.py", "rules.py", "probe.py", "discover.py", "radar_tls.py", "confirm.py", "subdomains.py", "setup_check.py"):
            src = open(os.path.join(SCRIPTS, name), encoding="utf-8").read()
            self.assertNotRegex(src, r"shell\s*=\s*True|os\.system|os\.popen|Popen|\beval\(|\bexec\(", name)
            self.assertNotRegex(src, r"\"(modify|put|create|delete|update|apply|deploy|push|commit|merge)[\w-]*\"", name)
            self.assertNotRegex(src, r"\"terraform\"|\"tofu\"|\"git\"|\"gh\"", name)
            if name != "common.py":
                self.assertNotIn("subprocess", src, name)
        cli = open(os.path.join(SCRIPTS, "radar_tls.py"), encoding="utf-8").read()
        writes = re.findall(r"open\([^)]*[\"'][wa]b?[\"']", cli) + re.findall(r"open\([^)]*[\"'][wa]b?[\"']",
                                                                               open(os.path.join(SCRIPTS, "discover.py")).read())
        self.assertEqual(writes, [])                 # the only writer is common.write_private, into the private folder
        self.assertNotIn('method="PUT"', open(os.path.join(SCRIPTS, "discover.py")).read())

    def test_fixtures_use_reserved_names_only(self):
        for path in glob.glob(os.path.join(HERE, "fixtures", "*.txt")):
            text = open(path, encoding="utf-8").read()
            hosts = set(re.findall(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|io|dev|app)\b", text))
            self.assertTrue(all(re.search(r"(^|\.)example\.(com|net|org)$", h) for h in hosts), (path, hosts))
            self.assertNotRegex(text, r"\b127\.0\.0\.1\b|PRIVATE KEY|Master-Key")


if __name__ == "__main__":
    unittest.main(verbosity=1)
