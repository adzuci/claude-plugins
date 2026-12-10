# Radar

`radar` checks the security of systems you run. It has four skills: a TLS inventory, an attack surface list, a threat model and opt-in desktop alerts from security feeds. The first three are read-only.

## Install

```bash
claude plugin marketplace add adzuci/claude-plugins
claude plugin install radar@adzuci-plugins
```

For Codex:

```bash
codex plugin marketplace add adzuci/claude-plugins
codex plugin add radar@adzuci-plugins
```

Then run `/radar:tls setup`. It lists the tools the TLS skill needs and how to install any that are missing.

## Commands

| Command | Purpose |
| --- | --- |
| `/radar:tls setup` | Check for openssl 3.5 or later, curl and dig, plus the optional aws, gcloud and subfinder. |
| `/radar:tls check <host>` | Test one endpoint: TLS 1.0 to 1.3, post-quantum key exchange, certificate, HSTS. |
| `/radar:tls inventory <scope>` | Find endpoints from hostnames, `zone:example.com`, an infrastructure repo or cloud accounts, and test each one. |
| `/radar:tls report` | Show the latest inventory, worst findings first. |
| `/radar:tls diff` | Show what changed since the previous inventory. |
| `/radar:tls fix <finding-id>` | Draft the smallest change for one finding, with validation and rollback steps. |
| `/radar:attack-surface <repo>` | List the entry points, who can reach each one and what authentication it has. |
| `/radar:attack-surface <repo> --since main` | List only the exposure a branch adds, removes or changes. |
| `/radar:threat-model <repo or design doc>` | Find realistic attack paths, check the existing controls and rank what to fix. |
| `/radar:sweep` | Set up macOS desktop alerts from security RSS or Atom feeds, with a backtest before any feed is enabled. |
| `/radar:sweep add <name> <url>` | Add a custom feed. It is saved disabled and backtested, then enabled only on your yes. |
| `/radar:sweep history` | Show the last alerts with the time each fired and its link. |
| `/radar:sweep status` | Show the agent state, the feeds and the last log lines. |
| `/radar:sweep rollback` | Unload the agent and remove its plist. |

## What the TLS skill does and does not do

- It never applies a fix, and cloud accounts are only listed.
- It reads an AWS or Google Cloud account after you run `confirm` in your own terminal.
- It tests only hosts you name, names under a domain you name, and endpoints in those cloud accounts.
- Subdomain lookups send the domain to crt.sh and, if installed, subfinder's sources. `--no-subdomains` turns them off.
- Results stay in `~/.config/radar`.

Get the owner's permission before you scan hosts that are not yours.

The AWS, Google Cloud, Cloudflare, Orca and subfinder code has been tested only against fakes. Check its first results by hand.

## What the sweep skill installs

`/radar:sweep` asks what to watch, backtests each feed, and installs nothing until you give an explicit yes. On that yes it writes these files, all per user and with no `sudo`:

- `~/.config/radar-sweep/feeds.json`
- `~/.local/share/radar-sweep/radar_sweep.py`
- `~/Library/LaunchAgents/io.github.adzuci.radar-sweep.plist`, which polls every 10 minutes
- `~/.local/state/radar-sweep/` and `~/Library/Logs/radar-sweep.log`

It only sends unauthenticated GET requests to the feed URLs in `feeds.json`. To remove it:

```bash
launchctl bootout "gui/$(id -u)/io.github.adzuci.radar-sweep"
rm "$HOME/Library/LaunchAgents/io.github.adzuci.radar-sweep.plist"
rm -r "$HOME/.local/share/radar-sweep" "$HOME/.config/radar-sweep" "$HOME/.local/state/radar-sweep" "$HOME/Library/Logs/radar-sweep.log"
```

## Development

```bash
python3 -m pytest plugins/radar -q
```

The tests cover the TLS and sweep skills. They use recorded output, servers on 127.0.0.1 and fake feeds, with no network.
