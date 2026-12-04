"""Shared helpers for radar tls: validation, safe subprocess, private state, output hygiene.

Standard library only. Nothing here applies a change or calls a write API.
"""
import ipaddress
import os
import re
import socket
import subprocess
import sys
import unicodedata

TIMEOUT = 8          # seconds per probe
MAX_PARALLEL = 4     # probes at the same time
RETRIES = 1          # one retry on timeout or connection error
MAX_HOSTS = 200      # stop above this unless --max-hosts raises it

CURL = "/usr/bin/curl"
DIG = "/usr/bin/dig"
OPENSSL_CANDIDATES = ("/opt/homebrew/bin/openssl", "/usr/local/bin/openssl", "/usr/bin/openssl")
TOOL_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

# Fixed environment for openssl, curl and dig: no tokens, no proxy settings, no user config.
PROBE_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": "/var/empty"}

STATE_ROOT = os.path.join(os.path.expanduser("~"), ".config", "radar")
STATE_SUB = "radar-tls"
DOMAIN_SUB = "radar-tls-domains"     # one inventory per domain
RUN_LOG = "run.log"

HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]{8,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\b(?:pass(?:word|wd)?|secret|token|api[_-]?key|private[_-]?key|credential)s?\b\s*[=:]\s*[\"']?[^\s\"']{4,}"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,})"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"),
    re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+@"),
]
MIN_PREFIX = {4: 8, 6: 32}      # --allow-range may not be wider than this
NAT64 = ipaddress.ip_network("64:ff9b::/96")
V4_COMPAT = ipaddress.ip_network("::/96")


class RadarError(Exception):
    """A refusal or failure with a message that is safe to print."""


def clean(value, limit=200):
    """Strip control and format characters from untrusted text and cap its length."""
    text = "" if value is None else str(value)
    text = "".join(" " if ch in "\r\n\t" else ch for ch in text)
    text = "".join(ch for ch in text if not unicodedata.category(ch).startswith("C"))
    return text[:limit]


def has_secret(text):
    return any(p.search(text or "") for p in SECRET_PATTERNS)


def redact(text):
    for pat in SECRET_PATTERNS:
        text = pat.sub("[redacted]", text)
    return text


def out(text="", stream=None):
    """The only print path: control characters stripped, secret-shaped strings redacted."""
    stream = stream or sys.stdout
    for line in str(text).split("\n"):
        stream.write(redact(clean(line, 2000)) + "\n")


def norm_host(raw):
    """Return a validated lower-case ASCII hostname or IP literal, or raise RadarError."""
    host = str(raw).strip().rstrip(".").lower()
    if not host or host.startswith("-"):
        raise RadarError("invalid hostname")
    try:
        return str(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        pass
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise RadarError("invalid hostname")
    if not HOST_RE.match(host):
        raise RadarError("invalid hostname")
    return host


def norm_port(raw):
    text = str(raw)
    if not re.fullmatch(r"[0-9]{1,5}", text) or not 1 <= int(text) <= 65535:
        raise RadarError("invalid port")
    return int(text)


def parse_endpoint(text, default_port=443):
    """host, host:port or [v6]:port -> (host, port)."""
    text = str(text).strip()
    m = re.fullmatch(r"\[([0-9a-fA-F:.]+)\](?::(\d+))?", text)
    if m:
        return norm_host(m.group(1)), norm_port(m.group(2) or default_port)
    if text.count(":") == 1:
        host, port = text.split(":")
        return norm_host(host), norm_port(port)
    return norm_host(text), default_port


def is_ip(host):
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def under(host, domain):
    """Whole-label match: host is the domain or a name under it."""
    return host == domain or host.endswith("." + domain)


def parse_ranges(values):
    nets = []
    for v in values or ():
        try:
            net = ipaddress.ip_network(v, strict=False)
        except ValueError:
            raise RadarError("invalid --allow-range value")
        if net.prefixlen < MIN_PREFIX[net.version]:
            raise RadarError("--allow-range is too wide; name the exact range (at least /%d)" % MIN_PREFIX[net.version])
        nets.append(net)
    return nets


def address_ok(addr, allow=()):
    """(ok, reason). Global addresses pass; others need an exact allowed range; link-local never passes."""
    try:
        ip = ipaddress.ip_address(addr)      # a zone id such as fe80::1%en0 is refused here
    except ValueError:
        return False, "not an address"
    if "%" in str(addr):
        return False, "address with a zone id, refused"
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    elif ip.version == 6 and ip in NAT64:      # NAT64 wraps an IPv4 address: judge the address inside
        return address_ok(str(ipaddress.ip_address(int(ip) & 0xFFFFFFFF)), allow)
    elif ip.version == 6 and ip in V4_COMPAT and int(ip) > 1:
        return False, "IPv4-compatible IPv6 address, always refused"
    if ip.is_multicast:
        return False, "multicast address, always refused"
    if ip.is_link_local:
        return False, "link-local address, always refused"
    if ip.is_global:
        return True, "global"
    if any(ip.version == n.version and ip in n for n in allow):
        return True, "inside a range named with --allow-range"
    return False, "not globally routable (private, loopback, shared or reserved); needs --allow-range"


def resolve(host):
    """Resolve once. Returns a sorted list of unique addresses (empty when it does not resolve)."""
    if is_ip(host):
        return [host]
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        return []
    return sorted({i[4][0] for i in infos}, key=lambda a: (":" in a, a))


def run(argv, timeout=None, env=None):
    """Run one command from an argument list. Never a shell. Returns (rc, stdout, stderr).

    rc -9 means timeout, -1 means the program could not be started.
    """
    if not isinstance(argv, (list, tuple)) or not all(isinstance(a, str) for a in argv):
        raise RadarError("command must be a list of strings")
    try:
        p = subprocess.run(list(argv), stdin=subprocess.DEVNULL, capture_output=True, shell=False,
                           timeout=timeout or TIMEOUT, env=dict(env or PROBE_ENV),
                           text=True, errors="replace")
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return -9, "", "timeout"
    except OSError:
        return -1, "", "could not start " + os.path.basename(argv[0])


def openssl_bin():
    for path in OPENSSL_CANDIDATES:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


# ---- private state: ~/.config/radar (0700) with 0600 files, no symlinks ----

def state_dir(name=STATE_SUB):
    root = STATE_ROOT
    sub = os.path.join(root, name)
    for p in (os.path.dirname(root), root, sub):
        if os.path.islink(p):
            raise RadarError("state path is a symlink, refusing: " + p)
    for p in (root, sub):
        os.makedirs(p, mode=0o700, exist_ok=True)
        os.chmod(p, 0o700)
    return sub


def state_path(name):
    return os.path.join(state_dir(), name)


def write_private(path, text):
    """Atomic 0600 write: temp file in the same folder, then os.replace."""
    if os.path.islink(path):
        raise RadarError("target is a symlink, refusing: " + path)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def append_log(line):
    state_dir()
    path = os.path.join(STATE_ROOT, RUN_LOG)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(redact(clean(line, 1000)) + "\n")
    return path
