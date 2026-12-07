# Radar

`radar` checks the security of a system without changing it. It has three skills: a TLS inventory, an attack surface list and a threat model.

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

## What the TLS skill does and does not do

- It never applies a fix, and cloud accounts are only listed.
- It reads an AWS or Google Cloud account after you run `confirm` in your own terminal.
- It tests only hosts you name, names under a domain you name, and endpoints in those cloud accounts.
- Subdomain lookups send the domain to crt.sh and, if installed, subfinder's sources. `--no-subdomains` turns them off.
- Results stay in `~/.config/radar`.

Get the owner's permission before you scan hosts that are not yours.

The AWS, Google Cloud, Cloudflare, Orca and subfinder code has been tested only against fakes. Check its first results by hand.

## Development

```bash
python3 -m pytest plugins/radar -q
```

The tests cover the TLS skill. They use recorded output and servers on 127.0.0.1.
