#!/usr/bin/env python3
"""radar tls discovery: build the endpoint list from the scope, in a fixed source order.

Usage: python3 discover.py <scope> [...] [--config-dir DIR] [--cloud aws:ACCOUNT|gcp:PROJECT] [--cdn cloudflare:ZONE_ID]
Scope items: a hostname (host or host:port), zone:<domain>, or a path to an infrastructure-as-code repo.
Prints JSON. Read-only: it reads config files as text and, only when a flag names the provider and the
account or project, runs commands from the exact lists below. It never runs anything from a repo.

Files that hold secrets are never opened, by this script or by the agent running the skill:
*.tfstate*, *.tfvars*, .terraform/, .env*, *.pem, *.key, *.p12, *.pfx and anything named like a credential.
"""
import concurrent.futures
import fnmatch
import json
import os
import re
import shutil
import ssl
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

DENY_FILES = ("*.tfstate*", "*.tfvars*", ".env*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
              "id_rsa*", "id_ed25519*", "id_ecdsa*", "*credential*", "*secret*", ".netrc", "*.kdbx", "*.gpg",
              "*password*", "*passwd*", "*token*", "*apikey*", "*api-key*", "*api_key*", "*private-key*", "*private_key*", "*privatekey*", "*.htpasswd")
DENY_DIRS = (".git", ".terraform", "node_modules", ".venv", "__pycache__")
IAC_SUFFIX = (".tf", ".tf.json", ".hcl")
CONF_SUFFIX = (".conf", ".cfg", ".yaml", ".yml", ".json", ".toml", ".vhost")
CONF_NAMES = ("caddyfile", "nginx.conf", "haproxy.cfg", "httpd.conf")
MAX_FILE = 1024 * 1024

V = r"[\"']?([A-Za-z0-9_.-]{1,80})[\"']?"
# kind, regex. Only the captured, tightly bounded field is kept; the line itself is never stored.
PATTERNS = [
    ("tls_policy", "policy", re.compile(r"^\s*[\"']?(?:ssl_policy|SslPolicy|minimum_protocol_version|MinimumProtocolVersion|"
                              r"min(?:imum)?_tls_version|MinimumTlsVersion|minTlsVersion)[\"']?\s*[=:]\s*" + V + r",?\s*$")),
    ("origin_transport", "origin_protocol_policy", re.compile(r"^\s*[\"']?(?:origin_protocol_policy|OriginProtocolPolicy)[\"']?\s*[=:]\s*[\"']?(http-only|https-only|match-viewer)[\"']?,?\s*$")),
    ("origin_transport", "cdn_ssl_mode", re.compile(r"^\s*ssl\s*=\s*\"(off|flexible|full|strict)\"\s*$")),
    ("protocols", "nginx_ssl_protocols", re.compile(r"^\s*ssl_protocols\s+([A-Za-z0-9. ]{1,80});")),
    ("protocols", "apache_sslprotocol", re.compile(r"^\s*SSLProtocol\s+([A-Za-z0-9.+ -]{1,80})\s*$")),
    ("protocols", "haproxy_ssl_min_ver", re.compile(r"\bssl-min-ver\s+(TLSv1\.[0-3])\b")),
    ("protocols", "caddy_protocols", re.compile(r"^\s*protocols\s+(tls1\.[0-3](?:\s+tls1\.[0-3])?)\s*$")),
    ("ciphers", "ciphers", re.compile(r"^\s*(?:ssl_ciphers|SSLCipherSuite)\s+[\"']?([A-Za-z0-9_:!+@=. -]{1,400})[\"']?;?\s*$")),
    ("host", "host", re.compile(r"^\s*[\"']?(?:domain_name|hostname|server_name|ServerName|name|host)[\"']?\s*[=:]?\s*[\"']?([a-z0-9][a-z0-9.-]{0,251}\.[a-z]{2,24})[\"']?[;,]?\s*$", re.I)),
    ("port", "port", re.compile(r"^\s*(?:port|Port)\s*[=:]\s*[\"']?(\d{1,5})[\"']?,?\s*$")),
    ("port", "listen", re.compile(r"^\s*listen\s+(?:[\d.]+:|\[[0-9a-f:]+\]:)?(\d{1,5})\b[^;]*\bssl\b")),
    ("certificate_ref", "certificate_ref", re.compile(r"^\s*(?:certificate_arn|acm_certificate_arn|ssl_certificates?)\s*=\s*\[?\s*([A-Za-z0-9_.\[\]-]{1,120})")),
    ("origin_address", "origin_address", re.compile(r"^\s*(?:origin_address|ip_address|address|content|value)\s*=\s*\"(\d{1,3}(?:\.\d{1,3}){3})\"\s*$")),
]
BLOCK_RE = re.compile(r"^\s*(?:resource\s+\"([\w-]+)\"\s+\"([\w-]+)\"|(\w[\w-]*))[^{};#]*\{\s*$")
SIMPLE_VERSION = re.compile(r"(?:TLS)?[_v-]?1[._-]([0-3])(?!\d)", re.I)

# Exact command lists, each with the only fields it returns. A command not on its list is refused, whatever verb it
# starts with. The projection is added by cloud_argv, because some list calls otherwise return secrets (a CDN origin's
# custom headers, a listener's sign-in settings, TXT records). Never add calls that list functions, API keys, instance
# user data, task definitions, templates, parameters or secrets.
CLOUD_COMMANDS = {
    "aws": {
        ("sts", "get-caller-identity"): "{Account:Account,Arn:Arn}",
        ("configure", "list-profiles"): None,       # prints profile names only; it has no fields to project
        ("ec2", "describe-regions"): "{Regions:Regions[].{RegionName:RegionName}}",
        ("ec2", "describe-addresses"): "{Addresses:Addresses[].{PublicIp:PublicIp}}",
        ("elbv2", "describe-load-balancers"):
            "{LoadBalancers:LoadBalancers[].{LoadBalancerArn:LoadBalancerArn,DNSName:DNSName,AvailabilityZones:"
            "AvailabilityZones[].{LoadBalancerAddresses:LoadBalancerAddresses[].{IpAddress:IpAddress}}}}",
        ("elbv2", "describe-listeners"):
            "{Listeners:Listeners[].{Port:Port,Protocol:Protocol,SslPolicy:SslPolicy,ListenerArn:ListenerArn}}",
        ("elbv2", "describe-ssl-policies"): "{SslPolicies:SslPolicies[].{Name:Name,SslProtocols:SslProtocols}}",
        ("acm", "list-certificates"):
            "{CertificateSummaryList:CertificateSummaryList[].{DomainName:DomainName,KeyAlgorithm:KeyAlgorithm,NotAfter:NotAfter}}",
        ("cloudfront", "list-distributions"):
            "{DistributionList:{Items:DistributionList.Items[].{Id:Id,DomainName:DomainName,Aliases:{Items:Aliases.Items},"
            "ViewerCertificate:{CloudFrontDefaultCertificate:ViewerCertificate.CloudFrontDefaultCertificate,"
            "MinimumProtocolVersion:ViewerCertificate.MinimumProtocolVersion},"
            "Origins:{Items:Origins.Items[].{CustomOriginConfig:{OriginProtocolPolicy:CustomOriginConfig.OriginProtocolPolicy}}}}}}",
        ("s3api", "list-buckets"): "{Buckets:Buckets[].{CreationDate:CreationDate}}",
        ("route53", "list-hosted-zones"): "{HostedZones:HostedZones[].{Id:Id,Name:Name,Config:{PrivateZone:Config.PrivateZone}}}",
        ("route53", "list-resource-record-sets"):
            "{ResourceRecordSets:ResourceRecordSets[?Type=='A'||Type=='AAAA'||Type=='CNAME'].{Name:Name}}",
    },
    "gcp": {
        ("auth", "list"): "account,status",
        ("projects", "list"): "projectId",
        ("projects", "describe"): "projectId",
        ("compute", "forwarding-rules", "list"): "target,loadBalancingScheme,IPAddress,portRange",
        ("compute", "target-https-proxies", "list"): "selfLink,name,sslPolicy",
        ("compute", "target-ssl-proxies", "list"): "selfLink,name,sslPolicy",
        ("compute", "ssl-policies", "list"): "name,minTlsVersion",
        ("compute", "ssl-certificates", "list"): "name,type,expireTime,managed.domains",
        ("compute", "addresses", "list"): "addressType,address",
        ("dns", "managed-zones", "list"): "name,visibility",
        ("dns", "record-sets", "list"): "name",
    },
}
# Every other argument must match one of these in full. The CLIs read a file when a value looks like file:// or fileb://,
# and values such as zone names come from a cloud reply, so each kind has its own narrow pattern.
PROJECT = r"[a-z][a-z0-9-]{4,28}[a-z0-9]"
ARG_RES = [re.compile(p) for p in (
    r"arn:aws[a-z-]*:elasticloadbalancing:[A-Za-z0-9:/_.-]{1,280}", PROJECT, "--project=" + PROJECT,
    r"--profile=(?!.*://)[A-Za-z0-9_][A-Za-z0-9_.=:@+/ -]{0,127}", r"--region=[a-z]{2}(?:-[a-z]+)+-\d",
    r"--zone=[a-z][a-z0-9-]{0,62}", r"--hosted-zone-id=(?:/hostedzone/)?[A-Z0-9]{1,40}")]
GCP_RECORDS = "--filter=type=(A AAAA CNAME)"
ACM_KEYS = ("--includes", "keyTypes=RSA_1024,RSA_2048,RSA_3072,RSA_4096,EC_prime256v1,EC_secp384r1,EC_secp521r1")
FIXED_ARGS = ("--load-balancer-arn", GCP_RECORDS) + ACM_KEYS
CLOUD_BIN = {"aws": "aws", "gcp": "gcloud"}

PROVIDERS = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "providers.json"), encoding="utf-8"))

CDN_API_HOST = "api.cloudflare.com"          # fixed; the token is sent nowhere else
CDN_TOKEN_ENV = "RADAR_TLS_CDN_TOKEN"        # the one variable read, and only when --cdn names the provider
CDN_GET_PATHS = re.compile(r"^/client/v4/zones/[0-9a-f]{32}(?:|/dns_records\?per_page=100&page=\d{1,3}|"
                           r"/settings/min_tls_version|/settings/ssl)$")
CDN_COUNT_QUERY = ("query($zone:String!,$since:Date!,$until:Date!){viewer{zones(filter:{zoneTag:$zone}){"
                   "httpRequests1dGroups(limit:7,filter:{date_geq:$since,date_leq:$until}){"
                   "sum{requests clientSSLMap{clientSSLProtocol requests}}}}}}")


# ---------- policy names to minimum versions ----------

def policy_min(value):
    """Minimum TLS version a policy or setting value allows, or None when the name is not understood."""
    v = str(value)
    if re.fullmatch(r"ELBSecurityPolicy-\d{4}-\d{2}", v) or v in ("TLSv1", "TLSv1_2016", "SSLv3", "TLS_1_0", "TLS1_0"):
        return "1.0"
    m = re.search(r"TLS13-1-([0-3])", v) or re.search(r"TLS-1-([0-3])", v) or re.fullmatch(r"TLSv1\.([0-3])(?:_\d{4})?", v) \
        or re.fullmatch(r"1\.([0-3])", v) or SIMPLE_VERSION.fullmatch(v)
    return "1." + m.group(1) if m else None


def protocols_min(value):
    """Lowest version enabled by an nginx, Apache, HAProxy or Caddy protocol list."""
    names = {"tlsv1": "1.0", "tlsv1.0": "1.0", "tls1.0": "1.0", "tlsv1.1": "1.1", "tls1.1": "1.1",
             "tlsv1.2": "1.2", "tls1.2": "1.2", "tlsv1.3": "1.3", "tls1.3": "1.3"}
    on = set()
    for tok in str(value).lower().split():
        if tok in ("all", "+all"):
            on |= {"1.0", "1.1", "1.2", "1.3"}
        elif tok.startswith("-"):
            on.discard(names.get(tok[1:]))
        elif names.get(tok.lstrip("+")):
            on.add(names[tok.lstrip("+")])
    return min(on) if on else None


# ---------- repo and config files: read as text, never executed ----------

def denied(name):
    low = name.lower()
    return any(fnmatch.fnmatch(low, pat) for pat in DENY_FILES)


def wanted(name):
    low = name.lower()
    return low.endswith(IAC_SUFFIX + CONF_SUFFIX) or low in CONF_NAMES


def forbidden_root(real):
    """True when any part of the resolved path is a forbidden folder (.terraform, .git and the like)."""
    return any(part in DENY_DIRS for part in real.split(os.sep) if part)


def walk(root, skipped):
    """Yield config files under root. Symlinks and secret-bearing files are skipped and counted, never opened."""
    root = os.path.realpath(root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        keep = []
        for d in sorted(dirnames):
            full = os.path.join(dirpath, d)
            if os.path.islink(full):
                skipped["symlink"] += 1
            elif d in DENY_DIRS or denied(d):
                skipped["denied_dir"] += 1
            else:
                keep.append(d)
        dirnames[:] = keep
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            if os.path.islink(full):
                skipped["symlink"] += 1
            elif denied(name):
                skipped["secret_file"] += 1
            elif wanted(name) and os.path.isfile(full):
                if os.path.getsize(full) > MAX_FILE:
                    skipped["too_large"] += 1
                else:
                    yield full, os.path.relpath(full, root)


def scan_file(full, rel):
    """Return blocks: [{'name', 'line', 'scope', 'items': [{'kind','value','line'}]}]. Only named fields are kept."""
    source = "iac" if rel.lower().endswith(IAC_SUFFIX) else "webconfig"
    top = {"name": "(file)", "line": 1, "scope": "default", "items": [], "file": rel, "source": source}
    blocks, stack = [top], [top]
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().split("\n")
    except OSError:
        return []
    for no, line in enumerate(lines, 1):
        if line.lstrip().startswith(("#", "//")):
            continue
        b = BLOCK_RE.match(line)
        if b:
            name = "%s.%s" % (b.group(1), b.group(2)) if b.group(1) else b.group(3)
            if b.group(1) or name == "server":
                # a block of its own: a terraform resource, or an nginx server (a per-host override)
                scope = "default" if re.search(r"zone_setting|default", name) else "override"
                blk = {"name": name, "line": no, "scope": scope, "items": [], "file": rel, "source": source}
                blocks.append(blk)
                stack.append(blk)
            else:
                stack.append(stack[-1])
            continue
        if line.strip().startswith("}") and len(stack) > 1:
            stack.pop()
        for kind, directive, pat in PATTERNS:
            m = pat.search(line)
            if m:
                stack[-1]["items"].append({"kind": kind, "directive": directive, "value": common.clean(m.group(1), 400), "line": no})
                break
    return [b for b in blocks if b["items"]]


def setting_from(block, item):
    kind, value = item["kind"], item["value"]
    minv = protocols_min(value) if kind == "protocols" else policy_min(value) if kind == "tls_policy" else None
    return {"kind": kind, "directive": item.get("directive"), "value": value, "min_version": minv, "file": block["file"], "line": item["line"],
            "resource": block["name"], "scope": block["scope"], "source": block["source"], "tag": "C",
            "repo": block.get("repo")}


def discover_files(root, source_label, not_checked):
    """Endpoints and config-only items from one repo or config directory."""
    skipped = {"symlink": 0, "secret_file": 0, "denied_dir": 0, "too_large": 0}
    found, repo_origins = {}, []
    if not os.path.isdir(root):
        not_checked.append("%s: path is not a directory" % source_label)
        return found, repo_origins
    root = os.path.realpath(root)        # a typed root may be a symlink; what counts is where it resolves to
    if forbidden_root(root):
        not_checked.append("%s: refused, the resolved path is inside a folder that may hold secrets or state" % source_label)
        return found, repo_origins
    for full, rel in walk(root, skipped):
        blocks = scan_file(full, rel)
        for b in blocks:
            b["repo"] = root
        defaults = [setting_from(b, i) for b in blocks if b["scope"] == "default" for i in b["items"]
                    if i["kind"] in ("tls_policy", "protocols", "origin_transport", "ciphers")]
        for b in blocks:
            hosts = []
            for i in b["items"]:
                if i["kind"] == "host":
                    try:
                        hosts.append(common.norm_host(i["value"]))
                    except common.RadarError:
                        pass
            ports = [int(i["value"]) for i in b["items"] if i["kind"] == "port" and 0 < int(i["value"]) < 65536]
            settings = [setting_from(b, i) for i in b["items"] if i["kind"] in ("tls_policy", "protocols", "origin_transport", "ciphers")]
            for i in b["items"]:
                if i["kind"] == "origin_address":
                    repo_origins.append({"address": i["value"], "file": rel, "line": i["line"], "hosts": hosts, "tag": "U"})
            if not hosts and (b["scope"] == "default" or not settings):
                continue
            port = next((p for p in ports if p != 80), 443)
            names = hosts or ["config:%s#%s" % (rel, b["name"])]
            for h in names:
                e = found.setdefault((h, port), {"host": h, "port": port, "sources": [], "config": []})
                if b["source"] not in e["sources"]:
                    e["sources"].append(b["source"])
                own = [dict(s, scope="override") for s in settings] if hosts else settings
                e["config"] += own + ([d for d in defaults if d not in e["config"] and d not in own] if hosts else [])
    for key, n in sorted(skipped.items()):
        if n:
            not_checked.append("%s: %d %s skipped, never opened" % (source_label, n, key.replace("_", " ")))
    return found, repo_origins


def in_effect(config):
    """Pick default, override and the one in effect from an endpoint's TLS settings (protocol settings only)."""
    tls = [c for c in config if c["kind"] in ("tls_policy", "protocols")]
    default = next((c for c in tls if c["scope"] == "default"), None)
    override = next((c for c in tls if c["scope"] == "override"), None)
    if override:
        return default, override, {"which": "override", "reason": "a per-host or per-resource value replaces the platform default",
                                   "tag": override["tag"]}
    if default:
        return default, None, {"which": "default", "reason": "no per-host override was found", "tag": default["tag"]}
    return None, None, None


# ---------- live cloud state: exact commands, named account only ----------

def cloud_argv(provider, command, extra=()):
    if tuple(command) not in CLOUD_COMMANDS.get(provider, ()):
        raise common.RadarError("command is not on the allowed list: %s %s" % (provider, " ".join(command)))
    if not all(a in FIXED_ARGS or any(p.fullmatch(a) for p in ARG_RES) for a in extra):
        raise common.RadarError("argument refused")
    binary = shutil.which(CLOUD_BIN[provider], path=common.TOOL_PATH)
    if not binary:
        raise common.RadarError("%s CLI not installed" % CLOUD_BIN[provider])
    fields = CLOUD_COMMANDS[provider][tuple(command)]
    if provider == "aws":
        return [binary] + list(command) + list(extra) + (["--query=" + fields] if fields else []) + ["--output", "json", "--no-cli-pager"]
    return [binary] + list(command) + list(extra) + ["--format=json(%s)" % fields]


def cloud_env():
    """The CLI's existing login only: home folder and path. No token or credential variables are passed."""
    return {"PATH": common.TOOL_PATH, "HOME": os.path.expanduser("~"), "LC_ALL": "C",
            "CLOUDSDK_CORE_DISABLE_PROMPTS": "1", "AWS_EC2_METADATA_DISABLED": "true"}


def _cloud_json(provider, command, extra, runner):
    rc, out, _ = runner(cloud_argv(provider, command, extra), 30, cloud_env())
    if rc != 0:
        raise common.RadarError("%s %s failed (not signed in, or no permission)" % (provider, " ".join(command)))
    try:
        return json.loads(out)
    except ValueError:
        raise common.RadarError("%s %s returned no JSON" % (provider, " ".join(command)))


class _Account:
    """What one account or project lists. A failed or denied call is counted and the rest carries on."""

    def __init__(self, provider, runner, fixed=()):
        self.provider, self.runner, self.fixed, self.src = provider, runner, tuple(fixed), "cloud:" + provider
        self.eps, self.addrs, self.certs, self.failed = {}, [], [], {}

    def rows(self, command, key=None, extra=(), place=""):
        try:
            data = _cloud_json(self.provider, command, tuple(extra) + self.fixed, self.runner)
            for part in (key or "").split(".") if key else ():
                data = (data or {}).get(part)
            return [r for r in data or [] if isinstance(r, dict)]
        except (common.RadarError, AttributeError, TypeError):
            self.failed.setdefault(" ".join(command), []).append(place or "all")
            return []

    def ep(self, host, port=443, own=False, source=None):
        """own: a name or address the provider gave this account. Custom hostnames are listed, and probed only
        under a typed domain, because they can belong to a customer."""
        try:
            host, port = common.norm_host(host), common.norm_port(port)
        except common.RadarError:        # a wildcard or a name with an underscore: not a probeable hostname
            self.failed.setdefault("names that are not probeable hostnames", []).append("skipped")
            return {"config": []}
        e = self.eps.setdefault((host, port), {"host": host, "port": port, "sources": [], "config": []})
        if (source or self.src) not in e["sources"]:
            e["sources"].append(source or self.src)
        if own:
            e["claimed"] = True
        return e

    def policy(self, e, value, minv, scope, resource, field, kind="tls_policy"):
        e["config"].append({"kind": kind, "value": value, "min_version": minv, "scope": scope,
                            "tag": "U" if kind == "tls_policy" and minv is None else "L",      # a policy that was not read
                            "source": self.src, "resource": resource, "field": field})

    def notes(self):
        out = []
        for what, places in sorted(self.failed.items()):
            named = sorted(set(places) - {"all", "skipped"})
            out.append("%s: %s" % (what, "%d skipped" % len(places) if "skipped" in places
                                   else "failed or denied" + (" in " + ", ".join(named) if named else "")))
        return out


def _list_aws(acc, not_checked):
    regions = [r["RegionName"] for r in acc.rows(("ec2", "describe-regions"), "Regions", ["--region=us-east-1"])
               if re.fullmatch(r"[a-z]{2}(-[a-z]+)+-\d", str(r.get("RegionName")))]
    if not regions:
        not_checked.append("cloud:aws: regions could not be listed; only the default region was read")
    mins = {}
    for p in acc.rows(("elbv2", "describe-ssl-policies"), "SslPolicies", ["--region=" + regions[0]] if regions else ()):
        protos = " ".join(str(x) for x in p.get("SslProtocols") or [])
        mins[p.get("Name")] = protocols_min(protos)
    for region in regions or [""]:
        at = ["--region=" + region] if region else []
        for lb in acc.rows(("elbv2", "describe-load-balancers"), "LoadBalancers", at, region):
            n = sum(len(z.get("LoadBalancerAddresses") or []) for z in lb.get("AvailabilityZones") or [])
            for li in acc.rows(("elbv2", "describe-listeners"), "Listeners",
                               ["--load-balancer-arn", str(lb.get("LoadBalancerArn", ""))] + at, region):
                if li.get("Protocol") in ("HTTPS", "TLS"):
                    e = acc.ep(lb.get("DNSName", ""), li.get("Port", 443), own=True)
                    pol = common.clean(li.get("SslPolicy"), 80)
                    acc.policy(e, pol, policy_min(pol) or mins.get(pol), "override", common.clean(li.get("ListenerArn"), 200),
                               "elbv2 listener field SslPolicy")
                    e["address_count"] = {"value": n or None, "tag": "L", "basis": "LoadBalancerAddresses in the API output"
                                          if n else "the API does not list addresses for this load balancer type"}
        acc.addrs += [str(a["PublicIp"]) for a in acc.rows(("ec2", "describe-addresses"), "Addresses", at, region) if a.get("PublicIp")]
        for c in acc.rows(("acm", "list-certificates"), "CertificateSummaryList", list(ACM_KEYS) + at, region):
            acc.certs.append({"name": common.clean(c.get("DomainName"), 253), "key": common.clean(c.get("KeyAlgorithm"), 30),
                              "not_after": common.clean(c.get("NotAfter"), 40), "tag": "L"})
            acc.ep(c.get("DomainName"), source="certificate:aws")
    for d in acc.rows(("cloudfront", "list-distributions"), "DistributionList.Items"):
        vc = d.get("ViewerCertificate") or {}
        pol = common.clean(vc.get("MinimumProtocolVersion"), 40)
        plain = any((o.get("CustomOriginConfig") or {}).get("OriginProtocolPolicy") == "http-only"
                    for o in ((d.get("Origins") or {}).get("Items") or []))
        res = "distribution " + common.clean(d.get("Id"), 40)
        for i, name in enumerate([d.get("DomainName")] + list((d.get("Aliases") or {}).get("Items") or [])):
            e = acc.ep(name, own=i == 0)
            acc.policy(e, "TLSv1", "1.0", "default", res, "platform default with the default certificate")
            if not vc.get("CloudFrontDefaultCertificate"):
                acc.policy(e, pol, policy_min(pol), "override", res, "ViewerCertificate.MinimumProtocolVersion")
            if plain:
                acc.policy(e, "http-only", None, "override", res, "Origins CustomOriginConfig.OriginProtocolPolicy", "origin_transport")
    for z in acc.rows(("route53", "list-hosted-zones"), "HostedZones"):
        if not (z.get("Config") or {}).get("PrivateZone"):
            for r in acc.rows(("route53", "list-resource-record-sets"), "ResourceRecordSets",
                              ["--hosted-zone-id=" + str(z.get("Id"))], common.clean(z.get("Name"), 100)):
                acc.ep(r.get("Name"), source="dns:route53")
    n = len(acc.rows(("s3api", "list-buckets"), "Buckets"))
    not_checked.append("object storage: %d buckets listed; a bucket's minimum TLS lives in its bucket policy, which is not read" % n)


def _list_gcp(acc):
    policies = {p.get("name"): p for p in acc.rows(("compute", "ssl-policies", "list"))}
    proxies = {p.get("selfLink"): p for kind in ("target-https-proxies", "target-ssl-proxies")
               for p in acc.rows(("compute", kind, "list"))}
    for fr in acc.rows(("compute", "forwarding-rules", "list")):
        px = proxies.get(fr.get("target"))
        if not px or not str(fr.get("loadBalancingScheme", "")).startswith("EXTERNAL"):
            continue
        e = acc.ep(fr.get("IPAddress", ""), str(fr.get("portRange", "443")).split("-")[0], own=True)
        res = "target proxy " + common.clean(px.get("name"), 80)
        pname = str(px.get("sslPolicy") or "").rsplit("/", 1)[-1]
        if not pname:
            acc.policy(e, "TLS_1_0", "1.0", "default", res, "platform default when no sslPolicy is set")
        else:                            # attached but not readable: the minimum stays unknown
            val = common.clean((policies.get(pname) or {}).get("minTlsVersion"), 20) or "not read"
            acc.policy(e, val, policy_min(val), "override", res, "sslPolicy %s field minTlsVersion" % common.clean(pname, 80))
        e["address_count"] = {"value": 1, "tag": "L", "basis": "one forwarding rule address in the API output"}
    acc.addrs += [str(a["address"]) for a in acc.rows(("compute", "addresses", "list"))
                  if a.get("addressType") == "EXTERNAL" and a.get("address")]
    for c in acc.rows(("compute", "ssl-certificates", "list")):
        acc.certs.append({"name": common.clean(c.get("name"), 80), "key": common.clean(c.get("type"), 30),
                          "not_after": common.clean(c.get("expireTime"), 40), "tag": "L"})
        for name in (c.get("managed") or {}).get("domains") or []:
            acc.ep(name, source="certificate:gcp")
    for z in acc.rows(("dns", "managed-zones", "list")):
        if z.get("visibility", "public") == "public":
            for r in acc.rows(("dns", "record-sets", "list"), None, ["--zone=" + str(z.get("name")), GCP_RECORDS], common.clean(z.get("name"), 100)):
                acc.ep(r.get("name"), source="dns:clouddns")


def discover_cloud(spec, not_checked, runner=common.run, profile=None, say=None):
    """spec is aws:<12 digit account> or gcp:<project id>. Returns (endpoints, live origin addresses, certificates).

    The live identity is checked before any listing, and printed first when `say` is given.
    """
    provider, _, ident = spec.partition(":")
    acc = _Account(provider, runner)
    try:
        if provider == "aws" and re.fullmatch(r"\d{12}", ident):
            acc.fixed = ("--profile=" + profile,) if profile else ()
            who = _cloud_json("aws", ("sts", "get-caller-identity"), acc.fixed, runner)
            if str(who.get("Account")) != ident:
                raise common.RadarError("signed-in account does not match the account named for this run; stopped before any listing")
            if say:
                say("Cloud aws: signed in as %s, account %s, default profile" % (common.clean(who.get("Arn")), ident))
            _list_aws(acc, not_checked)
        elif provider == "gcp" and re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", ident):
            if say:
                who = _cloud_json("gcp", ("auth", "list"), (), runner)
                active = [common.clean(w.get("account")) for w in who if w.get("status") == "ACTIVE"]
                say("Cloud gcp: signed in as %s, project %s" % (", ".join(active) or "unknown", ident))
            who = _cloud_json("gcp", ("projects", "describe"), (ident,), runner)
            if who.get("projectId") != ident:
                raise common.RadarError("signed-in identity cannot see the project named for this run; stopped before any listing")
            acc.fixed = ("--project=" + ident,)
            _list_gcp(acc)
        else:
            raise common.RadarError("flag must be aws:<12 digit account id> or gcp:<project id>")
    except (common.RadarError, LookupError, ValueError, TypeError, AttributeError) as e:
        not_checked.append("%s: %s" % (acc.src, e if isinstance(e, common.RadarError) else "unexpected API output"))
    not_checked += ["cloud:%s: %s" % (spec, n) for n in acc.notes()]
    return acc.eps, acc.addrs, acc.certs


# ---------- CDN and DNS provider API: GET only, plus one fixed count query ----------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def cdn_context():
    """TLS settings for the provider API, stated rather than left to defaults: certificate and hostname checks on."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def cdn_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(),
                                       urllib.request.HTTPSHandler(context=cdn_context()))


def cdn_fetch(path, token, body=None):
    """HTTPS to the fixed API host with certificate checks on, redirects off and no proxy. Token goes in a header only."""
    opener = cdn_opener()
    req = urllib.request.Request("https://%s%s" % (CDN_API_HOST, path), data=body, method="POST" if body else "GET",
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with opener.open(req, timeout=common.TIMEOUT) as resp:
        return json.loads(resp.read(4 * 1024 * 1024).decode("utf-8", "replace"))


def cdn_token(environ=None):
    token = (environ if environ is not None else os.environ).get(CDN_TOKEN_ENV, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,200}", token):
        raise common.RadarError("no usable token in %s (use a read-only token)" % CDN_TOKEN_ENV)
    return token


def cdn_spec(spec):
    provider, _, zone = spec.partition(":")
    if provider != "cloudflare" or not re.fullmatch(r"[0-9a-f]{32}", zone):
        raise common.RadarError("flag must be cloudflare:<32 hex zone id>")
    return zone


def cdn_get(path, token, fetch):
    if not CDN_GET_PATHS.match(path):
        raise common.RadarError("API path is not on the allowed list")
    try:
        return fetch(path, token)
    except common.RadarError:
        raise
    except Exception:
        raise common.RadarError("provider API request failed")


def discover_cdn(spec, claimed, not_checked, fetch=cdn_fetch, environ=None):
    """List the zone's DNS records and split them by the provider's own proxied flag.

    Returns (endpoints, origin hints). A hint is a proxied record's address. It is not a probe target on its own:
    the record may be stale and point at someone else's server.
    """
    eps, origins = {}, {}
    try:
        zone = cdn_spec(spec)
        token = cdn_token(environ)
        base = "/client/v4/zones/" + zone
        name = common.norm_host((cdn_get(base, token, fetch).get("result") or {}).get("name", ""))
        if not any(common.under(name, d) for d in claimed):
            raise common.RadarError("the zone behind that id is not a domain typed in the scope; stopped")
        minv = common.clean((cdn_get(base + "/settings/min_tls_version", token, fetch).get("result") or {}).get("value"), 10)
        mode = common.clean((cdn_get(base + "/settings/ssl", token, fetch).get("result") or {}).get("value"), 20)
        skipped = 0
        for page in range(1, 51):
            recs = cdn_get(base + "/dns_records?per_page=100&page=%d" % page, token, fetch).get("result") or []
            for r in recs:
                if r.get("type") not in ("A", "AAAA", "CNAME"):
                    continue
                try:
                    host = common.norm_host(str(r.get("name", "")).replace("*.", ""))
                except common.RadarError:      # for example a DKIM name with an underscore: not a probeable hostname
                    skipped += 1
                    continue
                proxied = bool(r.get("proxied"))
                e = eps.setdefault((host, 443), {"host": host, "port": 443, "sources": ["dns:cloudflare"], "config": []})
                e["group_detail"] = {"value": "cdn_proxied" if proxied else "direct", "cdn": "cloudflare" if proxied else None,
                                     "tag": "L", "basis": "proxied flag in the provider's record listing"}
                if proxied:
                    e["config"] = [{"kind": "tls_policy", "value": minv, "min_version": policy_min(minv), "scope": "default",
                                    "tag": "L", "source": "dns:cloudflare", "resource": "zone " + name,
                                    "field": "zone setting min_tls_version"}]
                    if mode in ("off", "flexible"):
                        e["config"].append({"kind": "origin_transport", "value": mode, "scope": "default", "tag": "L",
                                            "source": "dns:cloudflare", "resource": "zone " + name, "field": "zone setting ssl"})
                    if r.get("type") in ("A", "AAAA") and common.is_ip(str(r.get("content", ""))):
                        origins.setdefault(host, str(r["content"]))
            if len(recs) < 100:
                break
        if skipped:
            not_checked.append("dns:cloudflare: %d records skipped, their names are not probeable hostnames" % skipped)
        not_checked.append("dns:cloudflare: per-hostname TLS overrides are not read; only the zone default is recorded")
    except common.RadarError as e:
        not_checked.append("dns:cloudflare: %s" % e)
    return eps, origins


def tls_version_counts(spec, fetch=cdn_fetch, environ=None, today=None):
    """Request counts per TLS version for the last 7 days from the named zone. Counts only, never log lines."""
    import datetime
    zone = cdn_spec(spec)
    token = cdn_token(environ)
    today = today or datetime.date.today()
    body = json.dumps({"query": CDN_COUNT_QUERY, "variables": {"zone": zone, "since": str(today - datetime.timedelta(days=6)),
                                                              "until": str(today)}}).encode("utf-8")
    try:
        data = fetch("/client/v4/graphql", token, body)
        groups = data["data"]["viewer"]["zones"][0]["httpRequests1dGroups"]
    except common.RadarError:
        raise
    except Exception:
        raise common.RadarError("count query failed")
    counts = {}
    for g in groups:
        for row in g["sum"]["clientSSLMap"]:
            key = common.clean(row.get("clientSSLProtocol"), 20)
            counts[key] = counts.get(key, 0) + int(row.get("requests", 0))
    return counts


# ---------- the scope and the ordered sources ----------

def provider_shared(domain):
    """True for a provider suffix that many tenants share (or a name under one): nothing under it can be claimed."""
    return any(common.under(domain, s) for s in PROVIDERS["provider_suffixes"])


def claimable(domain, zone=True):
    """A name the user can claim. Registry suffixes are refused as themselves; provider suffixes are refused with
    every zone under them, though a single hostname there may still be typed and then claims only itself."""
    if "." not in domain or domain in PROVIDERS["registry_suffixes"] or domain in PROVIDERS["provider_suffixes"] \
            or re.fullmatch(r"(?:com?|org|net|gov|edu|ac)\.[a-z]{2}", domain):
        return False
    return not (zone and provider_shared(domain))


def parse_scope(tokens):
    """Split scope items into hostnames, zones, repo paths and labels."""
    scope = {"hosts": [], "zones": [], "repos": [], "labels": []}
    for t in tokens:
        if t.startswith("zone:"):
            zone = common.norm_host(t[5:])
            if not claimable(zone):
                raise common.RadarError("zone refused: a single label or a shared suffix cannot be claimed")
            scope["zones"].append(zone)
        elif os.path.isdir(t):
            scope["repos"].append(t)
        else:
            try:
                host, port = common.parse_endpoint(t)
                if not common.is_ip(host) and not claimable(host, zone=False):
                    raise common.RadarError("a bare word or a shared suffix is a label, not a hostname")
                scope["hosts"].append((host, port))
            except common.RadarError:
                scope["labels"].append(common.clean(t, 60))
    return scope


def claimed_names(scope):
    """(typed hostnames, names that also claim everything under them). A typed hostname always claims itself."""
    typed = {h for h, _ in scope["hosts"]}
    return typed, sorted({h for h in typed if not provider_shared(h)} | set(scope["zones"]))


def discover(tokens, config_dir=None, cloud=(), cdn=None, runner=common.run, fetch=cdn_fetch, environ=None, names=(), say=None):
    """Run the sources in order. Returns {'endpoints': [...], 'claimed': [...], 'not_checked': [...], ...}.

    cloud holds flag values (aws:ACCOUNT, gcp:PROJECT) or (value, profile) pairs from a confirmed identity.
    names holds endpoint dicts from the subdomain lookup and the Orca import.
    """
    scope = parse_scope(tokens)
    not_checked, merged = [], {}
    typed, claimed = claimed_names(scope)
    dns_origins, repo_origins, certs = {}, [], []

    def merge(found):
        for key, e in found.items():
            m = merged.setdefault(key, {"host": e["host"], "port": e["port"], "sources": [], "config": []})
            m["sources"] += [s for s in e["sources"] if s not in m["sources"]]
            m["config"] += [c for c in e.get("config", []) if c not in m["config"]]
            for k in ("group_detail", "address_count", "claimed"):
                if k in e:
                    m[k] = e[k]

    merge({(h, p): {"host": h, "port": p, "sources": ["user"]} for h, p in scope["hosts"]})          # 1 user hostnames
    for z in scope["zones"]:                                                                         # 2 DNS zone records
        merge({(n, 443): {"host": n, "port": 443, "sources": ["zone"]} for n in (z, "www." + z)})
        if not cdn:
            not_checked.append("zone %s: DNS has no list call; only the apex, www and names found in other sources are "
                               "included (name a DNS provider with --cdn to list records)" % z)
    if cdn:
        found, live = discover_cdn(cdn, claimed, not_checked, fetch, environ)
        merge(found)
        dns_origins.update(live)
    for repo in scope["repos"]:                                                                      # 3 IaC repo
        found, ro = discover_files(repo, "repo", not_checked)
        merge(found)
        repo_origins += ro
    if not scope["repos"]:
        not_checked.append("infrastructure-as-code repo: none given")
    live_addresses = []

    def one(item):
        spec, profile = item if isinstance(item, tuple) else (item, None)
        notes = []
        return discover_cloud(spec, notes, runner, profile, None if isinstance(item, tuple) else say) + (notes,)

    with concurrent.futures.ThreadPoolExecutor(common.MAX_PARALLEL) as pool:                         # 4 live cloud, 6 CDN and storage
        listed = list(pool.map(one, cloud))
    for found, addrs, cs, notes in listed:
        merge(found)
        not_checked += notes
        live_addresses += addrs
        certs += cs
    if not cloud:
        not_checked.append("live cloud state, CDN distributions and object storage: no --cloud flag named a provider and account, "
                           "and no confirmed identity was used")
    if config_dir:                                                                                   # 5 web server config
        found, ro = discover_files(config_dir, "config dir", not_checked)
        merge(found)
        repo_origins += ro
    merge({(e["host"], e["port"]): e for e in names})                                                # 7 subdomains, Orca import
    for label in scope["labels"]:
        not_checked.append("scope item '%s' is not a hostname, zone or directory; a label claims nothing" % label)
    eps = []
    for (host, port), e in sorted(merged.items()):
        if host.startswith("config:"):
            e["not_probed"] = "config only, no hostname in the block"
        elif not (e.get("claimed") or host in typed or any(common.under(host, d) for d in claimed)):
            e["not_probed"] = "outside the domains typed in the scope"
        eps.append(e)
    return {"endpoints": eps, "claimed": claimed, "not_checked": not_checked, "dns_origins": dns_origins,
            "live_addresses": sorted(set(live_addresses)), "repo_origins": repo_origins, "certificates": certs}


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="radar tls discovery (read-only)")
    ap.add_argument("scope", nargs="+")
    ap.add_argument("--config-dir")
    ap.add_argument("--cloud", action="append", default=[])
    ap.add_argument("--cdn")
    a = ap.parse_args(argv)
    try:
        result = discover(a.scope, a.config_dir, a.cloud, a.cdn)
    except common.RadarError as e:
        common.out("refused: %s" % e, sys.stderr)
        return 2
    common.out(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
