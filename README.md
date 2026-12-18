# claude-plugins

[![CI](https://github.com/adzuci/claude-plugins/actions/workflows/ci.yml/badge.svg)](https://github.com/adzuci/claude-plugins/actions/workflows/ci.yml)
[![Tests](https://github.com/adzuci/claude-plugins/actions/workflows/tests.yml/badge.svg)](https://github.com/adzuci/claude-plugins/actions/workflows/tests.yml)
[![GitHub Pages](https://img.shields.io/badge/site-GitHub%20Pages-2359d1)](https://adzuci.github.io/claude-plugins/)

Public Claude Code and Codex plugins for local-first AI workflows.

The flagship plugin is **`memory`**: a setup skill for creating a local, git-backed Obsidian vault that captures durable notes from AI working sessions. The **`productivity`** plugin builds on that vault with task capture, session hygiene, daily planning, and a weekly AI coach; **`learning`** adds a weekly engineering self-retro that reflects your own work back as a ranked learning plan; **`career`** adds a job-market intelligence sweep and a job scout that finds a referral path for each best-fit role; **`local-ai`** helps experiment with local models across hardware you control; and **`house`** runs a weekly house-manager agent over your email, calendar, and Nest thermostats.

The [companion site](https://adzuci.github.io/claude-plugins/) has a post per plugin: [Memory as reliability practice](https://adzuci.github.io/claude-plugins/memory.html) · [An operating loop for AI-assisted work](https://adzuci.github.io/claude-plugins/productivity.html) · [Reflecting your own work back as a learning plan](https://adzuci.github.io/claude-plugins/learning.html) · [Two Macs, one local model pool](https://adzuci.github.io/claude-plugins/local-ai.html)

![Memory setup architecture](docs/assets/memory-system-diagram.svg)

## Why This Exists

AI sessions can be useful in the moment and still disappear as soon as the thread ends. The assistant helped debug a strange failure, compare trade-offs, draft a review, or clarify a decision, but the useful context stayed trapped in a transcript.

`memory` is a small attempt to make that context durable without making it mysterious:

- Obsidian for plain Markdown that stays inspectable
- git for auditable history
- explicit setup gates before anything writes to dotfiles
- Claude Code session capture as the first-class path
- compatibility notes for Codex and Antigravity so the memory belongs to the person, not one assistant

The goal is not a grand second-brain system. The goal is lower re-orientation cost: fewer repeated explanations, fewer lost decisions, and a clearer trail from “we figured this out” to “we can reuse this later.”

## What the `memory` Plugin Does

| Skill | Purpose |
| --- | --- |
| `/memory:memory-setup` | Set up an Obsidian-backed memory vault with Claude Code session capture and optional Codex/Antigravity importers. |
| `/memory:memory-setup crypt` | Encrypt sensitive vault dirs with git-crypt; the key is handed to your password manager, never committed. See `plugins/memory/skills/memory-setup/references/encryption.md` for what it does and does not protect. |

Setup also offers scheduled git sync (obsidian-git settings plus a launchd agent on macOS; a ready-made cron line elsewhere) so the vault converges across machines without manual pushes.

The default Claude Code path sets up:

- a local Obsidian vault under a user-selected parent directory
- `claudian` and `obsidian-git` as Obsidian community plugins
- a `SessionEnd` hook in `~/.claude/settings.json`
- a managed memory block in `~/.claude/CLAUDE.md`

Current support note: the setup flow has been tested on macOS. Linux and Windows compatibility reports and PRs are very welcome.

## What the `productivity` Plugin Does

| Skill | Purpose |
| --- | --- |
| `/productivity:productivity-setup` | Install managed local copies of the core skills for each detected Claude Code and Codex client, record the vault in `~/.config/adzuci-productivity/config.json`, and schedule the Friday AI Coach. |
| `/productivity:todo` | Capture durable tasks in the vault's Kanban `backlog.md` — idempotent, with explicit urgent promotion. |
| `/productivity:ai-coach` | Weekly report-only review of curated session notes for repeated friction and reusable workflows. |
| `/productivity:slack-response-monitor` | Find unresolved Slack asks using an authenticated MCP connector or capable CLI, verify full thread context, and draft a concise link-backed digest without replying. |
| `/productivity:wrapup` | Pre-`/clear` hygiene check: uncommitted work, unpushed commits, open loose ends. |
| `/productivity:daily-wrapup` | End-of-day review, tomorrow preview, and goal capture into the vault session note. |
| `/productivity:budgetclaw-setup` | Claude Code spend monitoring with local macOS notifications. |
| `/productivity:setup-ccflare` | Install public local Claude usage analytics on macOS; no company access required. |
| `/productivity:premortem` | Assume a plan or unattended job already failed, rank the specific ways it failed, and give a fix or stop rule for each. Read-only. |
| `/productivity:independent-review` | Review a pull request, branch, or diff you did not write: run the repo's own checks and return a fixed-format `APPROVE` or `CHANGES REQUIRED` verdict. |
| `/productivity:unattended-run-review` | Score an overnight or unattended agent run out of 35 from its records, across seven dimensions, and turn the two lowest into improvements. |

It also ships `create-agent` and the `agent-ops-setup`/`agent-ops-report` pair for privacy-safe scheduled-agent operations. See `plugins/productivity/README.md` for details.

## What the `learning` Plugin Does

| Skill | Purpose |
| --- | --- |
| `/learning:self-retro` | Generate a weekly engineering self-retro and ranked learning plan. Auto-detects its environment: reads local Claude Code sessions when present, or GitHub/Jira/Glean signals in a cloud/web routine. |
| `/learning:learning-setup` | Schedule the weekly run with the caller-native scheduler and choose where reports are stored (a git-backed vault, with a running meta index). |

The self-retro idea is [Harshit Pandey's](https://www.linkedin.com/in/harshit-pandey-84779114a/): keep the retro focused on where you actually spend your time and end in concrete next steps. Reports are report-only and cite specific session or PR evidence for every claim. See `plugins/learning/README.md` and `plugins/learning/skills/self-retro/references/web-routine.md` for the cloud-routine prompt.

## What the `house` Plugin Does

| Skill | Purpose |
| --- | --- |
| `/house:house-setup` | Install the managed `/hm` skill, helper scripts, a vault agent note, and a weekly schedule. |
| `/house:house-setup nest` | Connect Nest thermostats via Google's Smart Device Management API; tokens go to the macOS Keychain. |
| `/house:house-setup notify` | Connect the Twilio CLI for urgent SMS or one-way voice alerts. |
| `/house:hm` | Run the weekly digest on demand (also installed as a local `/hm`). |

The agent is read-only against email and calendar, never sends or deletes anything, and keeps all secrets out of config files and chat. See `plugins/house/README.md`.

## What the `tools` Plugin Does

| Skill | Purpose |
| --- | --- |
| `/tools:tailscale-setup` | Check, install, verify, and use Tailscale on macOS so your own machines (including NVIDIA PAIR peers) can reach each other over a private tailnet. Sign-in is always done by you in the app; the bundled doctor script is read-only. |

See `plugins/tools/README.md`.

## What the `radar` Plugin Does

`/radar:tls` lists which endpoints accept which TLS versions, checks certificates and post-quantum key exchange, and drafts a fix for one finding. `/radar:attack-surface` lists the ways into a system, `/radar:threat-model` ranks what could go wrong, and `/radar:lifeboat` assesses BCP/DR and maps GCP and AWS backups to DR tiers. Those four are read-only. `/radar:sweep` sets up opt-in macOS desktop alerts from security feeds, backtested before any feed is enabled. See `plugins/radar/README.md`.

## What the `local-ai` Plugin Does

| Skill | Purpose |
| --- | --- |
| `/local-ai:pair-setup` | Install, pair, verify, diagnose, or remove NVIDIA PAIR on two Apple Silicon Macs. |
| `/local-ai:local-model-pick` | Recommend an Ollama model from the host's memory budget and optionally pull it. |
| `/local-ai:litellm-setup` | Create a secret-free local LiteLLM route and optionally install a pinned version in an isolated environment. |

The plugin is intentionally experimental. PAIR's current OpenAI-compatible proxy does not preserve structured tool calls, so the setup is suitable for plain completion experiments rather than agent workloads until the upstream issue is fixed. See `plugins/local-ai/README.md` and the [companion post](https://adzuci.github.io/claude-plugins/local-ai.html) for the trust boundary and verification ladder.

## Install

Claude Code marketplace metadata lives in `.claude-plugin/marketplace.json`.

Codex marketplace metadata lives in `.agents/plugins/marketplace.json`.

For Codex:

```bash
codex plugin marketplace add adzuci/claude-plugins
codex plugin add memory@adzuci-plugins
```

For Claude Code:

```bash
claude plugin marketplace add adzuci/claude-plugins
claude plugin install memory@adzuci-plugins
```

Then invoke the setup skill:

```text
/memory:memory-setup
```

The other plugins install the same way (`claude plugin install productivity@adzuci-plugins`, `claude plugin install learning@adzuci-plugins`, `claude plugin install career@adzuci-plugins`, `claude plugin install local-ai@adzuci-plugins`, `claude plugin install house@adzuci-plugins`, `claude plugin install tools@adzuci-plugins`, `claude plugin install radar@adzuci-plugins`).

## Safety Model

This skill is intentionally cautious because it touches personal knowledge and local configuration.

- It explains the trade-offs before setup.
- It runs read-only preflight checks first.
- It asks before installing Obsidian.
- It backs up settings before editing.
- It keeps generated memory in plain Markdown.
- It is designed to be rerunnable and idempotent where possible.

The repo includes CI for Python tests, bundled scripts, and plugin metadata:

- discover and run the full pytest suite on Python 3.9 and 3.11
- install root, skill-script, and skill-test requirements automatically
- compile all bundled Python under `plugins/`
- validate marketplace and plugin JSON
- verify the static site references existing assets

## Repository Structure

```text
.claude-plugin/
  marketplace.json
.agents/
  plugins/
    marketplace.json
.github/
  workflows/
    ci.yml
    tests.yml
docs/
  index.html          # blog landing page
  memory.html  productivity.html  learning.html  career.html
  assets/
plugins/
  memory/
    .claude-plugin/plugin.json
    .codex-plugin/plugin.json
    README.md
    skills/memory-setup/
      SKILL.md
      scripts/
      templates/
      references/
      tests/
  productivity/
    .claude-plugin/plugin.json
    README.md
    skills/
      productivity-setup/  todo/  ai-coach/  slack-response-monitor/
      wrapup/  daily-wrapup/  budgetclaw-setup/  setup-ccflare/
      create-agent/  agent-ops-setup/  agent-ops-report/
      premortem/  independent-review/  unattended-run-review/
  local-ai/
    .claude-plugin/plugin.json
    .codex-plugin/plugin.json
    README.md
    skills/
      pair-setup/  local-model-pick/  litellm-setup/
  learning/
    .claude-plugin/plugin.json
    README.md
    skills/
      self-retro/          # SKILL.md, parse_sessions.py, references/, agents/, tests/
      learning-setup/      # SKILL.md, agents/
  career/
    .claude-plugin/plugin.json
    .codex-plugin/plugin.json
    skills/
      market-sweep/        # SKILL.md, references/
      scout/               # SKILL.md, scripts/, examples/, evals/, agents/, tests/
  house/
    .claude-plugin/plugin.json
    .codex-plugin/plugin.json
    README.md
    skills/
      house-setup/         # SKILL.md, scripts/, agents/, tests/
      hm/                  # SKILL.md, agents/
  tools/
    .claude-plugin/plugin.json
    .codex-plugin/plugin.json
    README.md
    skills/
      tailscale-setup/     # SKILL.md, scripts/, agents/, tests/
  radar/
    .claude-plugin/plugin.json
    .codex-plugin/plugin.json
    README.md
    skills/
      tls/                 # SKILL.md, scripts/, agents/, tests/
      attack-surface/      # SKILL.md, agents/
      threat-model/        # SKILL.md, agents/
      lifeboat/            # SKILL.md, scripts/, references/, templates/, agents/, tests/
      sweep/               # SKILL.md, scripts/, assets/, agents/, evals/, tests/
```

## Development

This repo is intentionally small, but the bar for changes is still: can someone else install it, understand what it writes, and recover cleanly if something goes wrong?

Run the skill tests:

```bash
python3 -m pip install -r tests/requirements.txt
python3 -m pytest -q
```

Validate the plugin metadata with the CLI available in your environment:

```bash
claude plugin validate .
```

## Contributing

If this workflow is useful, please open an issue or PR. The most valuable feedback is concrete:

- setup failures on a real machine
- Linux or Windows compatibility fixes
- missing preflight checks
- unclear install instructions
- unsafe or surprising writes
- compatibility fixes for Claude Code, Codex, Antigravity, Obsidian, or git

Small, focused PRs are welcome. Please include the command you ran, the environment you tested on, and whether `python3 -m pytest -q` passed.

## License

MIT
