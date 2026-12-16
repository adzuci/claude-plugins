from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

sfw = pytest.importorskip("radar_sweep")

SKILL = Path(__file__).resolve().parent.parent

RSS = b"""<rss><channel>
<item><title>Polynomial-time factoring claimed</title>
<guid>https://news.ycombinator.com/item?id=111</guid>
<comments>https://news.ycombinator.com/item?id=111</comments>
<pubDate>Tue, 01 Dec 2026 10:00:00 +0000</pubDate></item>
<item><title>Show HN: my todo app</title>
<guid>https://news.ycombinator.com/item?id=222</guid>
<pubDate>Fri, 04 Dec 2026 10:00:00 +0000</pubDate></item>
</channel></rss>"""

ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>CVE-2026-1 (rack): bad parse</title><id>https://example.test/a/1</id>
<link href="https://example.test/advisories/1"/><updated>2026-12-03T00:00:00Z</updated></entry>
</feed>"""

FEED = {"name": "t", "url": "https://example.test/rss", "tier": "red", "title_regex": "factor"}


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr(sfw, "CONFIG", str(tmp_path / "config" / "feeds.json"))
    monkeypatch.setattr(sfw, "STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(sfw, "get", lambda url: RSS)
    monkeypatch.setattr(sfw.time, "sleep", lambda s: None)
    sent = []
    monkeypatch.setattr(sfw, "notify", lambda *a: sent.append(a))
    return tmp_path, sent


# parsing


def test_parse_rss_and_atom():
    rss = sfw.parse_feed(RSS)
    assert [i["id"] for i in rss] == [
        "https://news.ycombinator.com/item?id=111",
        "https://news.ycombinator.com/item?id=222",
    ]
    assert rss[0]["link"] == "https://news.ycombinator.com/item?id=111" and rss[0]["date"].day == 1
    atom = sfw.parse_feed(ATOM)[0]
    assert atom["id"] == "https://example.test/a/1"
    assert atom["link"] == "https://example.test/advisories/1" and atom["date"].year == 2026


NARROW, BROAD = sfw.PRESETS["crypto"]


@pytest.mark.parametrize("title", ["P = BQP proof", "Breaks RSA-2048", "ECDSA nonce bug", "Shor on 4000 qubits"])
def test_broad_filter_matches(title):
    assert BROAD["tier"] == "amber" and sfw.matching(BROAD, [{"title": title}])
    assert not sfw.matching(BROAD, [{"title": "Carsharing in Berlin"}])


@pytest.mark.parametrize(
    "title",
    [
        "OpenAI Discloses P=BQP to Intelligence Community",
        "Yes, P-256 is probably cooked",
        "Cloudflare CEO suggests RSA and ECC compromised",
        "Factoring RSA-2048 in polynomial time",
    ],
)
def test_narrow_filter_matches_claimed_breaks(title):
    assert NARROW["tier"] == "red" and sfw.matching(NARROW, [{"title": title}])


@pytest.mark.parametrize(
    "title",
    [
        "OpenSSH adds support for composite ML-DSA 87 / ECDSA p384",
        "Tailscale now supports post-quantum key exchange",
        "Caddy enables PQC key exchange by default",
    ],
)
def test_narrow_filter_rejects_routine_crypto_news(title):
    assert not sfw.matching(NARROW, [{"title": title}])
    assert sfw.matching(BROAD, [{"title": title}])


# config loading


def test_missing_config_falls_back_to_crypto_preset(home):
    feeds = sfw.load_config()
    assert [f["name"] for f in feeds] == ["hn-crypto-narrow", "hn-crypto-broad"]
    assert [f["tier"] for f in feeds] == ["red", "amber"]
    assert all(f["url"].startswith("https://hnrss.org/newest?") for f in feeds)


def test_config_file_is_loaded(home):
    sfw.save_config([FEED])
    assert sfw.load_config() == [FEED]


@pytest.mark.parametrize(
    "patch",
    [{"tier": "green"}, {"title_regex": "("}, {"url": "file:///etc/passwd"}, {"name": "has space"}, {"url": ""}],
)
def test_invalid_feed_is_rejected(home, patch):
    Path(sfw.CONFIG).parent.mkdir(parents=True)
    Path(sfw.CONFIG).write_text(json.dumps({"feeds": [dict(FEED, **patch)]}))
    with pytest.raises(sfw.ConfigError):
        sfw.load_config()
    assert sfw.main([]) == 2


def test_duplicate_names_and_bad_json_are_rejected(home):
    Path(sfw.CONFIG).parent.mkdir(parents=True)
    for bad in (json.dumps({"feeds": [FEED, FEED]}), "[]", "not json", json.dumps({"feeds": ["x"]})):
        Path(sfw.CONFIG).write_text(bad)
        with pytest.raises(sfw.ConfigError):
            sfw.load_config()


def test_every_preset_feed_is_valid():
    names = [sfw.validate_feed(f)["name"] for feeds in sfw.PRESETS.values() for f in feeds]
    assert len(names) == len(set(names))


def test_init_writes_presets_and_keeps_existing(home):
    sfw.save_config([FEED])
    assert sfw.main(["init", "kubernetes,ruby-rails"]) == 0
    names = [f["name"] for f in sfw.load_config()]
    assert names == ["t", "k8s-official-cve", "rails-security-announce", "ruby-lang-security"]
    assert sfw.main(["init", "crypto,nope"]) == 2
    assert [f["name"] for f in sfw.load_config()] == names


# polling


def test_dry_run_writes_no_state_and_sends_nothing(home, capsys):
    tmp, sent = home
    sfw.save_config([FEED])
    assert sfw.main(["--dry-run"]) == 0
    assert not (tmp / "state").exists() and sent == []
    assert "WOULD SEED [t] Polynomial-time factoring claimed" in capsys.readouterr().out


def test_first_run_seeds_silently_then_notifies_new(home):
    tmp, sent = home
    sfw.save_config([FEED])
    assert sfw.main([]) == 0
    seen = tmp / "state" / "seen.txt"
    assert sent == [] and sorted(seen.read_text().split()) == [
        "https://news.ycombinator.com/item?id=111", "https://news.ycombinator.com/item?id=222"]
    seen.write_text("https://news.ycombinator.com/item?id=222\n")
    assert sfw.main([]) == 0
    assert len(sent) == 1 and sent[0][1] == "Polynomial-time factoring claimed"
    assert sfw.main([]) == 0
    assert len(sent) == 1


def test_feed_added_later_is_seeded_silently(home):
    tmp, sent = home
    sfw.save_config([FEED])
    sfw.main([])
    sfw.save_config([FEED, dict(FEED, name="later", url="https://example.test/other", title_regex="todo")])
    assert sfw.main([]) == 0
    assert sent == []
    assert len((tmp / "state" / "seen.txt").read_text().split()) == 2


def test_notify_existing_and_disabled_feed(home):
    _, sent = home
    sfw.save_config([dict(FEED, enabled=False)])
    assert sfw.main(["--notify-existing"]) == 0 and sent == []
    sfw.save_config([FEED])
    assert sfw.main(["--notify-existing"]) == 0 and len(sent) == 1


def test_all_feeds_failing_exits_1(home, monkeypatch):
    sfw.save_config([FEED])

    def boom(url):
        raise OSError("HTTP Error 502")

    monkeypatch.setattr(sfw, "get", boom)
    assert sfw.main([]) == 1


def test_get_retries_three_times(monkeypatch):
    calls = []

    def urlopen(req, timeout):
        calls.append(req.full_url)
        raise OSError("502")

    monkeypatch.setattr(sfw.time, "sleep", lambda s: None)
    monkeypatch.setattr(sfw.urllib.request, "urlopen", urlopen)
    with pytest.raises(OSError):
        sfw.get("https://example.test/rss")
    assert len(calls) == 3


# tier emoji


def test_tier_emoji_prefix(home):
    _, sent = home
    assert sfw.notify_title(dict(FEED, tier="red")) == "\U0001f534 [t]"
    assert sfw.notify_title(dict(FEED, tier="amber")) == "\U0001f7e0 [t]"
    sfw.save_config([dict(FEED, tier="amber")])
    sfw.main(["--notify-existing"])
    assert sent[0][0].startswith("\U0001f7e0 ")
    sfw.main(["--test"])
    assert sent[-1][0].startswith("\U0001f534 ")


# add and backtest


def dated_items(n, days):
    start = sfw.parse_date("2026-12-01T00:00:00Z")
    day = sfw.parse_date("2026-12-02T00:00:00Z") - start
    return [
        {"id": str(i), "title": "factor %d" % i, "link": "", "date": start + day * (days * i / max(n - 1, 1))}
        for i in range(n)
    ]


def test_backtest_rate_and_window():
    res = sfw.backtest(FEED, sfw.parse_feed(RSS))
    assert res["items"] == 2 and res["matches"] == 1 and res["days"] == 3.0
    assert res["rate"] == pytest.approx(1 / 3) and res["caution"] is False
    assert res["titles"] == ["Polynomial-time factoring claimed"]


def test_backtest_caution_threshold():
    assert sfw.backtest(FEED, dated_items(20, 10))["caution"] is False  # exactly 2.0 per day
    assert sfw.backtest(FEED, dated_items(21, 10))["caution"] is True
    # a span under one day counts as one day
    assert sfw.backtest(FEED, dated_items(3, 0))["rate"] == 3.0


def test_backtest_without_dates_is_a_caution():
    res = sfw.backtest(FEED, [{"id": "1", "title": "factor", "link": "", "date": None}])
    assert res["rate"] is None and res["caution"] is True


def test_add_saves_disabled_prints_backtest_then_enable(home, capsys):
    _, sent = home
    sfw.save_config([FEED])
    assert sfw.main(["add", "new", "https://example.test/new", "--tier", "amber", "--regex", "factor|todo"]) == 0
    out = capsys.readouterr().out
    assert "window: 2026-12-01 to 2026-12-04" in out and "limited to what the feed returns" in out
    assert "matches: 2, rate 0.67 per day" in out and "- Show HN: my todo app" in out
    assert "CAUTION" not in out and "DISABLED" in out
    new = sfw.load_config()[1]
    assert new["enabled"] is False and new["tier"] == "amber"
    sfw.main(["--notify-existing"])
    assert all(t[0] != "\U0001f7e0 [new]" for t in sent)
    assert sfw.main(["enable", "new"]) == 0
    assert "enabled" not in sfw.load_config()[1]
    assert sfw.main(["remove", "new"]) == 0
    assert [f["name"] for f in sfw.load_config()] == ["t"]


def test_add_without_config_does_not_pull_in_default_feeds(home):
    assert sfw.main(["add", "only", "https://example.test/n"]) == 0
    assert [f["name"] for f in sfw.load_config()] == ["only"]


def test_add_prints_caution_above_threshold(home, monkeypatch, capsys):
    noisy = "".join(
        "<item><title>factor %d</title><guid>g%d</guid><pubDate>Tue, 01 Dec 2026 10:%02d:00 +0000</pubDate></item>"
        % (i, i, i)
        for i in range(5)
    )
    monkeypatch.setattr(sfw, "get", lambda url: ("<rss><channel>%s</channel></rss>" % noisy).encode())
    assert sfw.main(["add", "noisy", "https://example.test/n"]) == 0
    out = capsys.readouterr().out
    assert "rate 5.00 per day" in out and "CAUTION" in out
    assert sfw.load_config()[-1]["enabled"] is False


def test_add_rejects_bad_input_and_fetch_failure(home, monkeypatch):
    sfw.save_config([FEED])
    assert sfw.main(["add", "t", "https://example.test/x"]) == 2
    assert sfw.main(["add", "x", "file:///etc/passwd"]) == 2
    assert sfw.main(["add", "x", "https://example.test/x", "--regex", "("]) == 2

    def boom(url):
        raise OSError("502")

    monkeypatch.setattr(sfw, "get", boom)
    assert sfw.main(["add", "x", "https://example.test/x"]) == 1
    assert [f["name"] for f in sfw.load_config()] == ["t"]


# portability


def test_shipped_files_are_portable():
    tpl = (SKILL / "assets" / "io.github.adzuci.radar-sweep.plist.template").read_text()
    assert "__HOME__" in tpl and "<string>io.github.adzuci.radar-sweep</string>" in tpl
    shipped = [
        p
        for p in SKILL.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    ]
    assert len(shipped) >= 3
    for path in shipped:
        text = path.read_text()
        low = text.lower()
        # built from parts so this file does not contain the words it forbids
        for bad in ("/" + "Users/", "apol" + "lo", "sec-" + "feed-watch"):
            assert bad.lower() not in low, (path, bad)
    paths = re.findall(r"<string>(/[^<]*)</string>", tpl)
    assert paths == ["/usr/bin/env"], paths
    for s in re.findall(r"<string>([^<]*/[^<]*)</string>", tpl):
        assert s.startswith(("__HOME__", "/usr/bin/env")) or ":" in s, s


# review fixes: identifier-less entry, item link scheme, regex loosening


def test_entry_without_identifier_is_skipped_and_next_entry_survives():
    data = b"""<rss><channel>
<item><title>No id, no link</title></item>
<item><title>Valid</title><guid>https://example.test/2</guid></item>
</channel></rss>"""
    assert [i["id"] for i in sfw.parse_feed(data)] == ["https://example.test/2"]


@pytest.fixture
def run_capture(monkeypatch):
    calls = []
    monkeypatch.setattr(sfw.shutil, "which", lambda name: sys.executable)
    monkeypatch.setattr(sfw.subprocess, "run", lambda args, **kw: calls.append(args))
    return calls


@pytest.mark.parametrize("url", ["https://example.test/a", "http://example.test/a"])
def test_notify_opens_http_and_https_links(run_capture, url):
    sfw.notify("t", "m", url)
    assert "-open" in run_capture[0] and url in run_capture[0]


@pytest.mark.parametrize("url", [
    "file:///Applications/Calculator.app", "x-apple.systempreferences:com.apple.preference",
    "javascript:alert(1)", "ssh://host", "", "not a url"])
def test_notify_drops_open_for_other_schemes_but_still_notifies(run_capture, url):
    sfw.notify("t", "m", url)
    assert len(run_capture) == 1 and "-open" not in run_capture[0] and "-message" in run_capture[0]


def test_loosening_title_regex_does_not_flood(home):
    _, sent = home
    sfw.save_config([FEED])
    assert sfw.main([]) == 0 and sent == []
    sfw.save_config([dict(FEED, title_regex=".")])
    assert sfw.main([]) == 0
    assert sent == []


def test_loosened_regex_still_notifies_for_items_that_arrive_later(home, monkeypatch):
    _, sent = home
    sfw.save_config([FEED])
    sfw.main([])
    newer = RSS.replace(b"</channel>", b"<item><title>Todo app 2</title><guid>https://news.ycombinator.com/item?id=333</guid></item></channel>")
    monkeypatch.setattr(sfw, "get", lambda url: newer)
    sfw.save_config([dict(FEED, title_regex=".")])
    assert sfw.main([]) == 0
    assert [a[1] for a in sent] == ["Todo app 2"]


def test_feeds_sharing_an_id_space_each_get_their_own_match(home):
    tmp, sent = home
    narrow = dict(FEED, name="narrow", title_regex="nomatchxyz")
    broad = dict(FEED, name="broad", url="https://example.test/other", title_regex="todo")
    sfw.save_config([narrow])
    sfw.main([])
    sfw.save_config([narrow, broad])
    (tmp / "state" / "seeded.txt").write_text(broad["url"] + "\n" + narrow["url"] + "\n")
    (tmp / "state" / "seen.txt").write_text("")
    assert sfw.main([]) == 0
    assert [a[1] for a in sent] == ["Show HN: my todo app"]


# history


def _history(tmp):
    p = tmp / "state" / "history.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_poll_records_seeded_then_notified_rows(home):
    tmp, sent = home
    sfw.save_config([FEED])
    sfw.main([])
    rows = _history(tmp)
    assert [r["status"] for r in rows] == ["seeded"] and sent == []
    r = rows[0]
    assert r["feed"] == "t" and r["tier"] == "red" and r["title"] == "Polynomial-time factoring claimed"
    assert r["link"] == "https://news.ycombinator.com/item?id=111"
    assert r["published"].startswith("2026-12-01") and r["at"]
    (tmp / "state" / "seen.txt").write_text("")
    sfw.main([])
    assert [r["status"] for r in _history(tmp)] == ["seeded", "notified"]


def test_dry_run_writes_no_history(home):
    tmp, _ = home
    sfw.save_config([FEED])
    sfw.main(["--dry-run"])
    assert _history(tmp) == []


def _write_history(tmp, n):
    (tmp / "state").mkdir(parents=True, exist_ok=True)
    rows = [{"at": f"2026-12-0{1 + i % 7}T10:00:00+00:00", "feed": "hn-crypto-narrow", "tier": "red",
             "title": f"item {i}", "link": f"https://news.ycombinator.com/item?id={i}",
             "published": "2026-12-01T09:00:00+00:00", "status": "seeded" if i == 3 else "notified"}
            for i in range(n)]
    with open(tmp / "state" / "history.jsonl", "w") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
        fh.write("not json\n")


def test_history_shows_last_n_notified_with_date_link_and_source(home, capsys):
    tmp, _ = home
    _write_history(tmp, 12)
    assert sfw.main(["history", "-n", "10"]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 10
    assert "item 11" in out[-1] and "https://news.ycombinator.com/item?id=11" in out[-1]
    assert "hn-crypto-narrow" in out[-1] and "news.ycombinator.com" in out[-1]
    assert "2026-12-01" in out[-1] and "item 3" not in "\n".join(out)


def test_history_all_includes_seeded_and_empty_is_explained(home, capsys):
    tmp, _ = home
    assert sfw.main(["history"]) == 0
    assert "no history yet" in capsys.readouterr().out
    _write_history(tmp, 5)
    sfw.main(["history", "--all", "-n", "10"])
    out = capsys.readouterr().out
    assert "item 3" in out and "seeded" in out
