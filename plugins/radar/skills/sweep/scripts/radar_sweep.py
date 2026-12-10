#!/usr/bin/env python3
"""Poll RSS or Atom feeds, dedupe by item id, notify via terminal-notifier or osascript.

Feeds come from ~/.config/radar-sweep/feeds.json. Without that file the crypto preset is used.

  radar_sweep.py                    poll once; a feed polled for the first time is seeded silently
  radar_sweep.py --dry-run          print what would notify, write nothing, notify nothing
  radar_sweep.py --test             fire one fake notification, touch nothing else
  radar_sweep.py --notify-existing  notify for current items instead of silently seeding
  radar_sweep.py presets            list preset names and their feeds
  radar_sweep.py init a,b           write feeds.json from presets, keeping feeds already there
  radar_sweep.py list               show configured feeds
  radar_sweep.py add NAME URL [--tier red|amber] [--regex RE]
                                       save the feed DISABLED and print a backtest
  radar_sweep.py backtest [NAME]    backtest one configured feed, or all of them
  radar_sweep.py enable NAME        turn a feed on after the user said yes
  radar_sweep.py remove NAME        delete a feed from feeds.json
  radar_sweep.py history [-n N] [--all]  show recent notifications
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

HN = "https://hnrss.org/newest"
# client-side title filter: hnrss search is loose, this drops unrelated hits
CRYPTO_RE = (r"bqp|factor|\brsa\b|ecdsa|\becc\b|p-?256|p-?384|discrete log|sha-?256|post-quantum"
             r"|\bpqc\b|\bshor\b|quantum|cryptograph|\bnsa\b")
# narrow, red: claimed breaks only. BQP, polynomial time, factoring near a primitive,
# or a break word near a primitive in either order
NARROW_RE = (r"bqp|poly(nomial)?[- ]time|factor(ing|ed|s)?\b.*\b(rsa|ecc|ecdsa)"
             r"|\b(breaks?|broke|broken|cracked|cooked|compromised)\b.*\b(rsa|ecc|ecdsa|p-?256|sha-?256)"
             r"|\b(rsa|ecc|ecdsa|p-?256|sha-?256)\b.*\b(broken|cracked|cooked|compromised|breaks?)\b")
PRESETS = {
    "crypto": [
        # narrow, low threshold: the rumor itself and direct factoring claims
        {"name": "hn-crypto-narrow", "tier": "red", "title_regex": NARROW_RE,
         "url": HN + "?points=30&count=20&link=comments&q="
                "%22P+%3D+BQP%22+OR+BQP+OR+%22polynomial-time+factoring%22"
                "+OR+%22polynomial+time+factoring%22+OR+%22factoring+RSA%22+OR+%22breaks+RSA%22"},
        # broad, higher threshold: breaks in deployed crypto
        {"name": "hn-crypto-broad", "tier": "amber", "title_regex": CRYPTO_RE,
         "url": HN + "?points=150&count=20&link=comments&q="
                "RSA+OR+ECDSA+OR+P-256+OR+%22discrete+log%22+OR+SHA-256+OR+%22post-quantum%22"
                "+OR+%22quantum+attack%22+OR+%22cryptography+broken%22+OR+%22Shor%22"},
    ],
    "kubernetes": [
        {"name": "k8s-official-cve", "tier": "amber", "title_regex": ".",
         "url": "https://kubernetes.io/docs/reference/issues-security/official-cve-feed/feed.xml"},
    ],
    "ruby-rails": [
        {"name": "rails-security-announce", "tier": "red", "title_regex": ".",
         "url": "https://discuss.rubyonrails.org/c/security-announcements/9.rss"},
        {"name": "ruby-lang-security", "tier": "amber", "title_regex": r"security|vulnerab|CVE-\d",
         "url": "https://www.ruby-lang.org/en/feeds/news.rss"},
    ],
    "rubygems-advisories": [
        {"name": "rubysec-advisories", "tier": "amber", "title_regex": ".",
         "url": "https://rubysec.com/atom.xml"},
    ],
}
EMOJI = {"red": "\U0001F534", "amber": "\U0001F7E0"}
CAUTION_PER_DAY = 2.0
CONFIG = os.path.expanduser("~/.config/radar-sweep/feeds.json")
STATE_DIR = os.path.expanduser("~/.local/state/radar-sweep")
UA = "radar-sweep/1.0"


class ConfigError(Exception):
    pass


def validate_feed(f):
    for k in ("name", "url", "tier", "title_regex"):
        if not isinstance(f.get(k), str) or not f[k]:
            raise ConfigError(f"feed {f.get('name', '?')!r}: missing {k}")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", f["name"]):
        raise ConfigError(f"feed {f['name']!r}: name may use letters, digits, dot, dash, underscore")
    if f["tier"] not in EMOJI:
        raise ConfigError(f"feed {f['name']!r}: tier must be red or amber")
    if not f["url"].startswith(("https://", "http://")):
        raise ConfigError(f"feed {f['name']!r}: url must be http or https")
    try:
        re.compile(f["title_regex"])
    except re.error as e:
        raise ConfigError(f"feed {f['name']!r}: bad title_regex: {e}")
    return f


def load_config():
    if not os.path.exists(CONFIG):
        return [dict(f) for f in PRESETS["crypto"]]
    try:
        with open(CONFIG) as fh:
            feeds = json.load(fh)["feeds"]
        names = [validate_feed(f)["name"] for f in feeds]
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise ConfigError(f"{CONFIG}: expected an object with a feeds list: {e}")
    if len(names) != len(set(names)):
        raise ConfigError(f"{CONFIG}: duplicate feed names")
    return feeds


def save_config(feeds):
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    tmp = CONFIG + ".tmp"
    with open(tmp, "w") as fh:
        json.dump({"feeds": feeds}, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, CONFIG)


def get(url):
    for i in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read()
        except Exception:
            if i == 2:
                raise
            time.sleep(5 * (i + 1))


def parse_date(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_feed(data):
    """Return every item of an RSS or Atom document as dicts: id, title, link, date."""
    out = []
    for it in ET.fromstring(data).iter():
        if _local(it.tag) not in ("item", "entry"):
            continue
        text, href = {}, ""
        for c in it:
            k = _local(c.tag)
            text.setdefault(k, (c.text or "").strip())
            if k == "link" and c.get("href") and c.get("rel", "alternate") == "alternate" and not href:
                href = c.get("href")
        iid = "".join((text.get("guid") or text.get("id") or text.get("link") or href).split())
        if not iid:
            continue
        out.append({
            "id": iid,
            "title": text.get("title", ""),
            "link": text.get("comments") or text.get("link") or href or iid,
            "date": parse_date(text.get("pubDate") or text.get("published")
                               or text.get("updated") or text.get("date")),
        })
    return out


def matching(feed, items):
    rx = re.compile(feed["title_regex"], re.I)
    return [it for it in items if rx.search(it["title"])]


def backtest(feed, items):
    """Matches per day over the span of items the feed returned. rate is None without dates."""
    hits = matching(feed, items)
    dates = [it["date"] for it in items if it["date"]]
    res = {"items": len(items), "matches": len(hits), "titles": [h["title"] for h in hits],
           "start": None, "end": None, "days": None, "rate": None}
    if dates:
        res["start"], res["end"] = min(dates), max(dates)
        res["days"] = max((res["end"] - res["start"]).total_seconds() / 86400.0, 1.0)
        res["rate"] = len(hits) / res["days"]
    res["caution"] = res["rate"] is None or res["rate"] > CAUTION_PER_DAY
    return res


def print_backtest(feed, res):
    print(f"backtest {feed['name']} [{feed['tier']}] regex={feed['title_regex']!r}")
    if res["rate"] is None:
        print(f"  window: unknown, the feed returned {res['items']} item(s) without dates")
        print(f"  matches: {res['matches']}, rate unknown")
    else:
        print(f"  window: {res['start']:%Y-%m-%d} to {res['end']:%Y-%m-%d}, {res['days']:.1f} day(s), "
              f"{res['items']} item(s). The window is limited to what the feed returns.")
        print(f"  matches: {res['matches']}, rate {res['rate']:.2f} per day")
    for t in res["titles"]:
        print(f"  - {t}")
    if res["caution"]:
        print(f"  CAUTION: rate is unknown or above {CAUTION_PER_DAY:g} per day. This feed will be noisy. "
              "Keep it only on an explicit yes from the user.")
    else:
        print("  Rate is at or below the caution threshold. Still confirm with the user.")


def safe_link(url):
    """Item links come from an untrusted feed: only http and https may be opened on click."""
    try:
        p = urllib.parse.urlparse(url or "")
    except ValueError:
        return ""
    return url if p.scheme in ("http", "https") and p.netloc else ""


def notify(title, msg, url):
    tn = shutil.which("terminal-notifier") or "/opt/homebrew/bin/terminal-notifier"
    if os.path.exists(tn):
        args = [tn, "-title", title, "-message", msg, "-group", "radar-sweep", "-sound", "default"]
        link = safe_link(url)
        if link:
            args += ["-open", link]
        subprocess.run(args, check=False)
    else:
        esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
        subprocess.run(["osascript", "-e",
            f'display notification "{esc(msg)}" with title "{esc(title)}"'], check=False)


def notify_title(feed):
    return f"{EMOJI[feed['tier']]} [{feed['name']}]"


def read_lines(path):
    if not os.path.exists(path):
        return set()
    with open(path) as fh:
        return set(fh.read().split("\n")) - {""}


def poll(dry, notify_existing):
    feeds = [f for f in load_config() if f.get("enabled", True)]
    if not feeds:
        print("no enabled feeds")
        return 0
    seen_path, seeded_path = os.path.join(STATE_DIR, "seen.txt"), os.path.join(STATE_DIR, "seeded.txt")
    seen, seeded = read_lines(seen_path), read_lines(seeded_path)
    new_ids, quiet_ids, new_seeded, rows, ok, count = [], [], [], [], 0, 0
    for f in feeds:
        try:
            every = parse_feed(get(f["url"]))
            items = matching(f, every)
        except Exception as e:
            print(f"feed {f['name']} failed: {e}", file=sys.stderr)
            continue
        ok += 1
        matched = {it["id"] for it in items}
        quiet_ids += [it["id"] for it in every if it["id"] not in matched and it["id"] not in seen]
        # a feed polled for the first time is seeded silently so old items do not flood
        silent = f["url"] not in seeded and not notify_existing
        fresh = []
        for it in items:
            if it["id"] not in seen and it["id"] not in new_ids:
                new_ids.append(it["id"])
                fresh.append(it)
        count += len(fresh)
        for it in fresh:
            if dry:
                verb = "WOULD SEED" if silent else "WOULD NOTIFY"
                print(f"{verb} [{f['name']}] {it['title']} -> {it['link']}")
            else:
                if not silent:
                    notify(notify_title(f), it["title"], it["link"])
                rows.append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                             "feed": f["name"], "tier": f["tier"], "title": it["title"],
                             "link": it["link"],
                             "published": it["date"].isoformat(timespec="seconds") if it["date"] else None,
                             "status": "seeded" if silent else "notified"})
        if f["url"] not in seeded and f["url"] not in new_seeded:
            new_seeded.append(f["url"])
            if silent and not dry:
                print(f"feed {f['name']}: seeded {len(fresh)} item(s) silently")
    if ok == 0:
        return 1
    if dry:
        print(f"{count} new item(s), state untouched")
        return 0
    os.makedirs(STATE_DIR, exist_ok=True)
    # ids no feed matched are recorded too, after all feeds ran, so a feed sharing an id space
    # with another feed (the two hnrss searches) still gets its own match
    for iid in quiet_ids:
        if iid not in new_ids:
            new_ids.append(iid)
    for path, lines in ((seen_path, new_ids), (seeded_path, new_seeded)):
        with open(path, "a") as fh:
            for line in lines:
                fh.write(line + "\n")
    with open(os.path.join(STATE_DIR, "history.jsonl"), "a") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
    return 0


def cmd_history(a):
    path = os.path.join(STATE_DIR, "history.jsonl")
    rows = []
    if os.path.exists(path):
        with open(path) as fh:
            for line in fh:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    if not a.all:
        rows = [r for r in rows if r.get("status") == "notified"]
    if not rows:
        print("no history yet: items are recorded from the first poll after this version was installed")
        return 0
    for r in rows[-a.n:]:
        host = urllib.parse.urlparse(r.get("link", "")).netloc or "unknown"
        at = (r.get("at") or "")[:16].replace("T", " ") + "Z"
        pub = (r.get("published") or "n/a")[:10]
        tag = f"  ({r['status']})" if a.all else ""
        print(f"{at}  published {pub}  [{r.get('feed')}] {host}  {r.get('title')}  {r.get('link')}{tag}")
    return 0


def find(feeds, name):
    for f in feeds:
        if f["name"] == name:
            return f
    raise ConfigError(f"no feed named {name!r}")


def cmd_presets(a):
    for name, feeds in PRESETS.items():
        for f in feeds:
            print(f"{name}: {f['name']} [{f['tier']}] {f['url']}")
    return 0


def cmd_init(a):
    feeds = load_config() if os.path.exists(CONFIG) else []
    have = {f["name"] for f in feeds}
    wanted = [x for x in a.presets.split(",") if x]
    for p in wanted:
        if p not in PRESETS:
            raise ConfigError(f"unknown preset {p!r}, choose from {', '.join(PRESETS)}")
    for p in wanted:
        for f in PRESETS[p]:
            if f["name"] not in have:
                feeds.append(dict(f))
                have.add(f["name"])
                print(f"added {f['name']}")
    save_config(feeds)
    print(f"wrote {CONFIG} with {len(feeds)} feed(s)")
    return 0


def cmd_list(a):
    for f in load_config():
        state = "on" if f.get("enabled", True) else "DISABLED"
        print(f"{f['name']} [{f['tier']}] {state} regex={f['title_regex']!r} {f['url']}")
    return 0


def cmd_add(a):
    feeds = load_config() if os.path.exists(CONFIG) else []
    if any(f["name"] == a.name for f in feeds):
        raise ConfigError(f"feed {a.name!r} already exists")
    feed = validate_feed({"name": a.name, "url": a.url, "tier": a.tier,
                          "title_regex": a.regex, "enabled": False})
    try:
        items = parse_feed(get(a.url))
    except Exception as e:
        print(f"fetch or parse failed, feed not added: {e}", file=sys.stderr)
        return 1
    save_config(feeds + [feed])
    print_backtest(feed, backtest(feed, items))
    print(f"saved {a.name} DISABLED. After an explicit yes run: enable {a.name}. On a no run: remove {a.name}.")
    return 0


def cmd_backtest(a):
    feeds = load_config()
    rc = 0
    for f in ([find(feeds, a.name)] if a.name else feeds):
        try:
            print_backtest(f, backtest(f, parse_feed(get(f["url"]))))
        except Exception as e:
            print(f"feed {f['name']} failed: {e}", file=sys.stderr)
            rc = 1
    return rc


def cmd_enable(a):
    feeds = load_config()
    find(feeds, a.name).pop("enabled", None)
    save_config(feeds)
    print(f"enabled {a.name}")
    return 0


def cmd_remove(a):
    feeds = load_config()
    feeds.remove(find(feeds, a.name))
    save_config(feeds)
    print(f"removed {a.name}")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description="Watch security feeds and raise desktop notifications.")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--test", action="store_true")
    p.add_argument("--notify-existing", action="store_true")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("presets").set_defaults(fn=cmd_presets)
    s = sub.add_parser("init")
    s.add_argument("presets")
    s.set_defaults(fn=cmd_init)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    s = sub.add_parser("history")
    s.add_argument("-n", type=int, default=10)
    s.add_argument("--all", action="store_true", help="include items that were only seeded")
    s.set_defaults(fn=cmd_history)
    s = sub.add_parser("add")
    s.add_argument("name")
    s.add_argument("url")
    s.add_argument("--tier", choices=sorted(EMOJI), default="amber")
    s.add_argument("--regex", default=".")
    s.set_defaults(fn=cmd_add)
    s = sub.add_parser("backtest")
    s.add_argument("name", nargs="?")
    s.set_defaults(fn=cmd_backtest)
    s = sub.add_parser("enable")
    s.add_argument("name")
    s.set_defaults(fn=cmd_enable)
    s = sub.add_parser("remove")
    s.add_argument("name")
    s.set_defaults(fn=cmd_remove)
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if a.cmd:
            return a.fn(a)
        if a.test:
            notify(f"{EMOJI['red']} radar-sweep (test)", "radar-sweep test notification",
                   "https://news.ycombinator.com/")
            return 0
        return poll(a.dry_run, a.notify_existing)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
