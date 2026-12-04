"""radar tls confirmed cloud identities: which signed-in accounts an inventory may read.

The user confirms once, in their own terminal, with `radar_tls.py confirm aws|gcp`. An agent never runs it.
Before that only the identity call and the names of projects or profiles are read, and only by `confirm` itself.
"""
import datetime
import json
import os
import re
import shlex
import shutil
import sys

import common
import discover

FILE = "cloud-confirmed.json"
DAYS = 30                # a confirmation older than this asks again
MAX_TARGETS = 50         # projects or profiles per provider in one run; --max-targets raises it
INSTALL = {"aws": "brew install awscli", "gcp": "brew install --cask gcloud-cli"}


# Set by coding agents in the shells they run. Process names are matched exactly and case matters: "claude" and "codex"
# are the agents, "Claude" is the desktop app, whose own terminal panel a person may use.
AGENT_ENV = ("CLAUDECODE", "CODEX_THREAD_ID", "CODEX_SANDBOX", "CODEX_SANDBOX_NETWORK_DISABLED", "CODEX_CI", "GEMINI_CLI",
             "CURSOR_AGENT", "OPENCODE", "CLINE_ACTIVE", "AUGMENT_AGENT", "GOOSE_TERMINAL", "ANTIGRAVITY_AGENT", "AI_AGENT")
AGENT_PROCESSES = {"claude", "codex", "gemini", "cursor-agent", "opencode", "aider", "goose", "amp", "copilot", "droid", "crush",
                   "qwen", "auggie"}


def ancestors():
    """Program names of the parent processes, nearest first, or None when they cannot be read."""
    rc, out, _ = common.run(["/bin/ps", "-axo", "pid=,ppid=,comm="])
    table = {int(p[0]): (int(p[1]), os.path.basename(p[2])) for p in (line.split(None, 2) for line in out.split("\n"))
             if len(p) == 3 and p[0].isdigit() and p[1].isdigit()}
    pid, names = os.getppid(), []
    if rc != 0 or pid not in table:
        return None
    while pid in table and len(names) < 100:
        names.append(table[pid][1].strip())
        pid = table[pid][0]
    return names


def agent_running(environ):
    parents = ancestors()
    return any(environ.get(v) for v in AGENT_ENV) or parents is None or bool(AGENT_PROCESSES & set(parents))


def command(provider):
    return "python3 %s confirm %s" % (shlex.quote(os.path.join(os.path.dirname(os.path.abspath(__file__)), "radar_tls.py")), provider)


def installed(provider):
    return bool(shutil.which(discover.CLOUD_BIN[provider], path=common.TOOL_PATH))


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def load():
    path = os.path.join(common.STATE_ROOT, FILE)
    common.state_dir()
    if not os.path.isfile(path) or os.path.islink(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _stable(arn):
    """The CLI makes a new session name for each assumed role; the role is the identity."""
    return re.sub(r"/botocore-session-\d+$", "", common.clean(arn, 300))


def live(provider, runner):
    """The identity call and the names only. {'names': [...], 'targets': {name: {'account', 'identity'}}, 'notes': [...]}"""
    notes, targets = [], {}
    if provider == "aws":
        rc, out, _ = runner(discover.cloud_argv("aws", ("configure", "list-profiles")), 30, discover.cloud_env())
        if rc != 0:
            raise common.RadarError("profiles could not be listed")
        names = sorted({n.strip() for n in out.split("\n") if n.strip()})
        for n in names:
            try:
                who = discover._cloud_json("aws", ("sts", "get-caller-identity"), ("--profile=" + n,), runner)
                if not re.fullmatch(r"\d{12}", str(who.get("Account"))):
                    raise common.RadarError("no account id")
                targets[n] = {"account": str(who["Account"]), "identity": _stable(who.get("Arn"))}
            except (common.RadarError, AttributeError):
                notes.append("cloud:aws: profile %s: not signed in, or its name is not usable; sign in yourself to include it" % common.clean(n, 80))
    else:
        rows = discover._cloud_json("gcp", ("auth", "list"), (), runner)
        active = [common.clean(r.get("account")) for r in rows if r.get("status") == "ACTIVE"]
        if len(active) != 1:
            raise common.RadarError("no single signed-in account")
        ids = {str(p.get("projectId")) for p in discover._cloud_json("gcp", ("projects", "list"), (), runner)}
        names = sorted(i for i in ids if re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", i) and not i.startswith("sys-"))
        if len(ids) > len(names):
            notes.append("cloud:gcp: %d projects skipped (script projects, or ids this tool does not accept)" % (len(ids) - len(names)))
        targets = {n: {"account": n, "identity": active[0]} for n in names}
    return {"names": names, "targets": targets, "notes": notes}


def describe(provider, found):
    lines = []
    for ident in sorted({t["identity"] for t in found["targets"].values()}):
        mine = [n for n, t in sorted(found["targets"].items()) if t["identity"] == ident]
        accounts = sorted({found["targets"][n]["account"] for n in mine})
        lines.append("Cloud %s: signed in as %s%s" % (provider, ident, ", account " + ", ".join(accounts) if provider == "aws" else ""))
        lines.append("  %s: %s" % ("profiles" if provider == "aws" else "projects", ", ".join(mine)))
    return lines


def _fresh(saved, now):
    try:
        age = now - datetime.datetime.fromisoformat(saved["confirmed_at"])
        return datetime.timedelta(0) <= age <= datetime.timedelta(days=DAYS)
    except (KeyError, TypeError, ValueError):
        return False


def sources(not_checked, runner=common.run, say=common.out, max_targets=MAX_TARGETS, now=None):
    """Cloud sources for this run: [(spec, profile)] for confirmed identities only. Nothing is ever confirmed here."""
    found, saved = [], load()
    for provider in ("aws", "gcp"):
        if not installed(provider):
            not_checked.append("cloud:%s: CLI not installed; to install it yourself: %s" % (provider, INSTALL[provider]))
            continue
        ask = "run this in your own terminal: " + command(provider)
        rec = saved.get(provider)
        if not isinstance(rec, dict):
            not_checked.append("cloud:%s: not confirmed, nothing was read; %s" % (provider, ask))
            continue
        if not _fresh(rec, now or _now()):
            not_checked.append("cloud:%s: the confirmation is older than %d days, nothing was read; %s" % (provider, DAYS, ask))
            continue
        try:
            cur = live(provider, runner)
        except (common.RadarError, AttributeError, TypeError) as e:
            not_checked.append("cloud:%s: identity could not be checked (%s); sign in yourself and run again"
                               % (provider, e if isinstance(e, common.RadarError) else "unexpected output"))
            continue
        not_checked += cur["notes"]
        old = rec.get("targets") or {}
        if cur["names"] != rec.get("names") or any(old.get(n) != t for n, t in cur["targets"].items()):
            not_checked.append("cloud:%s: the identity, or its projects or profiles, changed since it was confirmed; nothing was "
                               "listed; %s" % (provider, ask))
            continue
        for line in describe(provider, cur):
            say(line)
        seen, todo = set(), []
        for n, t in sorted(cur["targets"].items()):
            key = (t["account"], t["identity"])
            if key not in seen:          # two profiles with one identity see the same things
                seen.add(key)
                todo.append(("%s:%s" % (provider, t["account"]), n if provider == "aws" else None))
        if len(todo) > max_targets:
            not_checked.append("cloud:%s: %d projects or profiles skipped, over the limit of %d (--max-targets raises it): %s"
                               % (provider, len(todo) - max_targets, max_targets,
                                  ", ".join(p or s.split(":")[1] for s, p in todo[max_targets:][:50])))
        found += todo[:max_targets]
    return found


def confirm(provider, runner=common.run, environ=None):
    """Show the identity and what would be read, then save it only if the user types the ids back."""
    environ = os.environ if environ is None else environ
    if not (sys.stdin.isatty() and sys.stdout.isatty()) or agent_running(environ):
        raise common.RadarError("confirm needs a person at an interactive terminal. Agents must not run it. In your own terminal: "
                                + command(provider))
    cur = live(provider, runner)
    for line in describe(provider, cur) + cur["notes"]:
        common.out(line)
    if not cur["targets"]:
        raise common.RadarError("nothing to confirm")
    common.out("An inventory would read load balancers, TLS policies, certificates, public addresses, CDN settings and DNS names "
               "in all of these. It changes nothing. It asks again after %d days or if this list changes." % DAYS)
    if provider == "aws":
        wanted = sorted({t["account"] for t in cur["targets"].values()})
        common.out("Type each account ID to confirm (%d in all), one per line." % len(wanted))
    else:
        wanted = cur["names"][:1]
        common.out("To confirm all %d projects, type the ID of the first one in the list." % len(cur["names"]))
    for want in wanted:
        if sys.stdin.readline().strip() != want:
            raise common.RadarError("that did not match; nothing was confirmed")
    data = load()
    data[provider] = {"names": cur["names"], "targets": cur["targets"], "confirmed_at": _now().isoformat()}
    common.write_private(os.path.join(common.STATE_ROOT, FILE), json.dumps(data, indent=2, sort_keys=True))
    common.out("Confirmed. Later inventories read these until something changes.")
    return 0
