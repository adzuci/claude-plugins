---
name: sweep
description: Manual-invocation only. Set up opt-in macOS desktop alerts from security RSS or Atom feeds. Presets are crypto for claimed breaks such as P = BQP or RSA factoring, kubernetes for official CVEs, ruby-rails for Rails and Ruby security posts and rubygems-advisories for RubySec, plus custom feeds that are backtested before they are enabled. Installs a per-user launchd agent. Run via /radar:sweep.
argument-hint: "[install | add <name> <url> [--tier red|amber] [--regex RE] | history [-n N] [--all] | status | rollback]"
disable-model-invocation: true
---

# Sweep

Poll the feeds in `~/.config/radar-sweep/feeds.json` every 600 seconds and
raise a macOS notification for each new item whose title matches that feed's
`title_regex`. A backtest runs before any feed is enabled. The notification title starts with a red circle for tier `red`
or an orange circle for tier `amber`, then the feed name. Clicking it opens the
item when `terminal-notifier` is present and the item link is `http` or `https`.
Any other link scheme is dropped and the notification still shows.

Every item a feed returns is recorded as seen, whether or not it matches
`title_regex`. Loosening a regex later therefore notifies only for items that
arrive after the change, never for the backlog. Do not hand-edit `title_regex`
in `feeds.json`: that skips the backtest and the validation. Use `remove` and
`add` so the new regex is backtested first.

## Usage

```text
/radar:sweep                 # Install, steps 1 to 12
/radar:sweep add <name> <url> [--tier red|amber] [--regex RE]
/radar:sweep history [-n N] [--all]   # History section only
/radar:sweep status          # Status section only
/radar:sweep rollback        # Rollback section only
```

## Presets

| Preset | Feeds | Tier |
| --------------------- | --------------------------------------------------------------------------- | ----------------------- |
| `crypto` | Two hnrss.org searches: P = BQP and factoring claims; breaks in deployed crypto | red narrow, amber broad |
| `kubernetes` | Kubernetes official CVE feed | amber |
| `ruby-rails` | Rails security announcements; ruby-lang.org news filtered to security posts | red, amber |
| `rubygems-advisories` | rubysec.com advisories for all gems, often above 2 per day | amber |

Each preset URL returned valid RSS or Atom with recent items on 2026-12-09. The
Google Groups feeds for kubernetes-security-announce and rubyonrails-security
returned 404 and are not presets. Print the exact URLs with the `presets`
command below.

## What Gets Installed

- `~/.config/radar-sweep/feeds.json`, written in step 3 from the user's answers
- `~/.local/share/radar-sweep/radar_sweep.py`
- `~/Library/LaunchAgents/io.github.adzuci.radar-sweep.plist`
- `~/.local/state/radar-sweep/`, created by the first run
- `~/Library/Logs/radar-sweep.log`

Everything is per user. Nothing needs `sudo`. The only network calls are
unauthenticated GETs to the feed URLs in `feeds.json`.

## Hard Rules

1. Ask what to watch before anything else. Do not run a command, write a file or pick a preset before the user answers step 1.
2. Never guess a feed URL. A URL goes into `feeds.json` only when it is a preset or the user typed it. If the user names a topic without a URL, ask for the URL. Do not invent one, and do not reuse one from memory.
3. Never enable a feed silently. Every feed outside the presets goes through `add`, which saves it disabled and prints a backtest. Show the user the window, the matching titles and the per-day rate, then wait for an explicit yes before `enable`. When the output contains `CAUTION`, say first that the feed will be noisy. Anything other than a yes means `remove`.
4. Steps 8 and 9 install files and load a launchd agent. Before step 8, show the user the paths above and the label `io.github.adzuci.radar-sweep`, then wait for an explicit yes. A yes to the skill invocation, to step 1 or to a feed is not that yes.
5. Never run `brew install`. If `terminal-notifier` is missing, tell the user they can run `brew install terminal-notifier` themselves, then continue with the built-in `osascript` fallback.
6. Never use `sudo`.
7. A `feed ... failed` line is not a setup failure. Feed hosts fail now and then, and hnrss.org returns transient 502s. The script retries three times per feed and exits 1 only when every feed fails. Rerun a failed command once after 30 seconds before reporting a problem.
8. Do not hand-edit `title_regex`. Use `remove` then `add` so the new regex is backtested.

## Commands

`SKILL_DIR` is the directory that contains this `SKILL.md`. Set both variables
at the start of each shell call:

```bash
SKILL_DIR="${CLAUDE_PLUGIN_ROOT}/skills/sweep"
RS="$SKILL_DIR/scripts/radar_sweep.py"
```

If `$RS` does not exist, set `SKILL_DIR` to the real directory of this file and
continue.

## Install

1. Ask the user what they want to watch. Use a multiple-choice question when the client supports one, otherwise ask in plain text. Offer exactly these choices and allow more than one: `crypto`, `kubernetes`, `ruby-rails`, `rubygems-advisories`, and a custom feed. For a custom feed ask for a short name, the feed URL, the keywords to match in titles and the tier. Join the keywords with `|` to form the regex. Wait for the answer.

1. Check preconditions and existing state. Stop if the first two lines are not `Darwin` and a `python3` path. If the agent is already loaded, say so and ask whether to reinstall over it. If `list` shows an existing `feeds.json`, show it and ask whether to keep it and add to it. Never delete it without asking.

   ```bash
   uname -s
   command -v python3
   command -v terminal-notifier || echo "terminal-notifier missing, osascript fallback will be used"
   launchctl list | grep radar-sweep || echo "no agent loaded"
   test -f "$HOME/.config/radar-sweep/feeds.json" && python3 -I "$RS" list
   ```

1. Write `feeds.json` from the answers. Tell the user you are writing it. Pass the chosen preset names as one comma-separated argument. Skip `init` when the user chose only a custom feed.

   ```bash
   python3 -I "$RS" presets
   python3 -I "$RS" init crypto,kubernetes
   ```

1. For each custom feed, follow the Add A Feed section below, including its confirmation.

1. Backtest every configured feed and show the user the output. Remove any feed that fails twice and say which one and why. If a preset feed shows `CAUTION`, say so and ask whether to keep it; on anything other than a yes, `remove` it.

   ```bash
   python3 -I "$RS" backtest
   ```

1. Dry run. This prints `WOULD SEED` or `WOULD NOTIFY` lines and a count, writes no state and sends no notification.

   ```bash
   python3 -I "$RS" --dry-run
   ```

1. Notification test. This fires one test notification and touches nothing else. Ask the user to confirm they saw it. If they did not, tell them to allow notifications in System Settings, Notifications, for `terminal-notifier` or for Script Editor when the fallback is in use, then repeat this step.

   ```bash
   python3 -I "$RS" --test
   ```

1. Stop and get the explicit yes described in Hard Rules. Then install the script and the plist with `$HOME` substituted, and lint the plist. Stop if `plutil` does not print `OK`.

   ```bash
   mkdir -p "$HOME/.local/share/radar-sweep" "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
   install -m 0755 "$RS" "$HOME/.local/share/radar-sweep/radar_sweep.py"
   sed "s|__HOME__|$HOME|g" "$SKILL_DIR/assets/io.github.adzuci.radar-sweep.plist.template" > "$HOME/Library/LaunchAgents/io.github.adzuci.radar-sweep.plist"
   plutil -lint "$HOME/Library/LaunchAgents/io.github.adzuci.radar-sweep.plist"
   ```

1. Load the agent. The `bootout` line clears an earlier copy and may print an error when none is loaded. Ignore that error.

   ```bash
   launchctl bootout "gui/$(id -u)/io.github.adzuci.radar-sweep" 2>/dev/null
   launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/io.github.adzuci.radar-sweep.plist"
   ```

1. Wait 30 seconds. The first run seeds every feed silently, so no notification is expected yet.

1. Run the commands in the Status section. Expect `state = ` in the first output, a non-empty `seen.txt` count and `seeded` lines in the log. If the log shows only `feed ... failed` lines, run the `kickstart` command from step 12 once and check again.

1. Replay test. Drop the newest seen id so one item looks new, then run the agent now. Expect one real notification whose title starts with a red or orange circle. If `seen.txt` was empty in step 11, skip this step and say so.

   ```bash
   sed -i '' '$d' "$HOME/.local/state/radar-sweep/seen.txt"
   launchctl kickstart "gui/$(id -u)/io.github.adzuci.radar-sweep"
   ```

## Add A Feed

Use the name, URL, tier and regex the user gave. The tier defaults to `amber`
and the regex to `.`, which matches every title.

1. Save the feed disabled and backtest it. Exit code 2 means bad input: show the error and stop. Exit code 1 means the fetch or parse failed and nothing was saved: retry once after 30 seconds, then report the failure and stop.

   ```bash
   python3 -I "$RS" add rails-blog "https://example.test/feed.xml" --tier amber --regex "security|CVE"
   ```

1. Show the user the backtest output unedited: the window, the note that the window is limited to what the feed returns, every matching title and the per-day rate.

1. If the output contains `CAUTION`, tell the user the rate is above 2 per day or unknown and that the feed will be noisy. Ask for an explicit yes to keep it. Without `CAUTION`, still ask the user to confirm.

1. On an explicit yes, enable the feed. On anything else, remove it.

   ```bash
   python3 -I "$RS" enable rails-blog
   python3 -I "$RS" remove rails-blog
   ```

1. Nothing needs a reload. The agent reads `feeds.json` on every poll and seeds a new feed silently on its first poll.

## History

Show the last items the watcher notified, newest last, with the time it fired,
the date the item was published, the feed name, the link host and the link. The
default is 10 items. `--all` also lists items that were only seeded silently and
marks each one `(seeded)`. Items are recorded in
`~/.local/state/radar-sweep/history.jsonl` from the first poll after this
version is installed, so older notifications are not listed. A dry run records
nothing.

```bash
python3 -I "$RS" history
python3 -I "$RS" history -n 25 --all
```

## Status

```bash
launchctl print "gui/$(id -u)/io.github.adzuci.radar-sweep" | grep -E "state =|last exit code"
python3 -I "$RS" list
wc -l "$HOME/.local/state/radar-sweep/seen.txt"
tail -n 5 "$HOME/Library/Logs/radar-sweep.log"
```

## Rollback

Run on request, or when the user says no after step 8 has already run.

```bash
launchctl bootout "gui/$(id -u)/io.github.adzuci.radar-sweep"
rm "$HOME/Library/LaunchAgents/io.github.adzuci.radar-sweep.plist"
```

Ask before removing the script, feed config, state and log as well:

```bash
rm -r "$HOME/.local/share/radar-sweep" "$HOME/.config/radar-sweep" "$HOME/.local/state/radar-sweep"
rm "$HOME/Library/Logs/radar-sweep.log"
```

## Output

Report in six lines or fewer: feeds enabled with tier, agent state, `seen.txt`
count, which notifier is in use, whether the user saw the test and replay
notifications, and the rollback command.
