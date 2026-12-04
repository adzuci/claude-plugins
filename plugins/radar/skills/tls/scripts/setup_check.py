"""Which tools this skill needs, which are missing, and how to install them. Installs nothing."""
import os
import shutil
import sys

import common
import confirm
import probe
import subdomains

# name, required, what it is for, macOS install, Linux install
TOOLS = (
    ("openssl", True, "TLS probes; 3.5 or later for post-quantum results", "brew install openssl",
     "sudo apt install openssl  # 3.5 or later needs a recent release, such as Debian 13"),
    ("curl", True, "redirect and HSTS checks, and TLS 1.0 and 1.1 when openssl cannot offer them",
     "part of macOS (/usr/bin/curl); run Software Update if it is gone", "sudo apt install curl"),
    ("dig", True, "DNS records and CNAMEs", "part of macOS (/usr/bin/dig); run Software Update if it is gone",
     "sudo apt install dnsutils"),
    ("aws", False, "AWS inventory", confirm.INSTALL["aws"], "https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"),
    ("gcloud", False, "Google Cloud inventory", confirm.INSTALL["gcp"], "https://cloud.google.com/sdk/docs/install"),
    ("subfinder", False, "more subdomains than certificate logs alone", subdomains.INSTALL,
     "https://github.com/projectdiscovery/subfinder#installation"),
)


def find(name):
    if name == "openssl":
        return common.openssl_bin()
    if name in ("curl", "dig"):          # fixed paths, so a copy elsewhere does not count
        path = {"curl": common.CURL, "dig": common.DIG}[name]
        return path if os.access(path, os.X_OK) else None
    if name == "subfinder":
        return subdomains.tool(name)
    return shutil.which(name, path=common.TOOL_PATH)


def check(finder=find, recent=probe.openssl_ok, platform=sys.platform):
    """One row per tool: name, required, state (ok, old or missing), purpose, install."""
    rows = []
    for name, required, purpose, mac, linux in TOOLS:
        path = finder(name)
        state = "missing" if not path else "old" if name == "openssl" and not recent(path) else "ok"
        rows.append({"name": name, "required": required, "state": state, "purpose": purpose,
                     "install": mac if platform == "darwin" else linux})
    return rows


def lines(rows, platform=sys.platform, brew=None):
    out = ["%-10s %-9s %-8s %s" % ("tool", "needed", "state", "used for")]
    out += ["%-10s %-9s %-8s %s" % (r["name"], "required" if r["required"] else "optional", r["state"], r["purpose"]) for r in rows]
    todo = [r for r in rows if r["state"] != "ok"]
    if not todo:
        return out + ["", "Everything is installed."]
    brew = shutil.which("brew", path=common.TOOL_PATH) if brew is None else brew
    out += ["", "To install, required tools first. Run these yourself, then run setup again:"]
    if platform == "darwin" and not brew and any(r["install"].startswith("brew ") for r in todo):
        out.append("  Homebrew   https://brew.sh (needed for the brew commands below)")
    return out + ["  %-10s %s" % (r["name"], r["install"]) for r in sorted(todo, key=lambda r: not r["required"])]
