# productivity plugin

Local-first task capture, session hygiene, end-of-day, and agent-operations workflows for Claude Code and Codex.

**Companion post:** [An operating loop for AI-assisted work](https://adzuci.github.io/claude-plugins/productivity.html)

## Skills

### `/productivity:productivity-setup`

Installs managed local copies of the portable core skills for every detected Claude Code and Codex client. After confirmation, it creates a Friday AI Coach schedule using the caller's native scheduler.

### `/productivity:ai-coach`

Reviews recent curated AI-work session notes for repeated friction, missed reusable workflows, and approval-safe memory candidates. Weekly mode writes a concise report to the user's Obsidian vault without changing durable memory.

### `/productivity:standup`

Drafts daily, weekly, or custom-range personal standups from Jira, an Obsidian backlog, and daily wrapup/session reports. The paste-ready block stays under 90 words and eight bullets; private notes identify evidence-backed tasks that should take under five minutes to close.

### `/productivity:slack-response-monitor`

Finds direct messages, mentions, thread replies, and clear unresolved Slack asks that likely need your response. It verifies full thread context, deduplicates against a privacy-minimal checkpoint, and produces a concise link-backed digest without replying on your behalf. It works with an authenticated Slack MCP connector or a capable workspace search CLI.

### `/productivity:todo`

Captures one or more durable action items in an Obsidian Kanban backlog. It asks a concise question only when the task is materially ambiguous, preserves links and proper nouns, supports explicit urgent items, and writes idempotently to `backlog.md` under `## Inbox`.

### `/productivity:wrapup`

Checks for loose ends before clearing context — uncommitted changes, unpushed commits, open PRs, incomplete tasks, running background jobs. Tells you it's safe to `/clear` or lists what to resolve first.

### `/productivity:daily-wrapup`

End-of-day operating loop. Reviews yesterday's goals, summarizes what you accomplished today, previews tomorrow's calendar, optionally checks your on-call schedule, surfaces outstanding requests, and helps you commit goals for tomorrow. Writes goal commits to your Obsidian vault session note (works with the `memory` plugin).

Use `/productivity:todo` for immediate capture, `/productivity:daily-wrapup` for daily reflection and next-day planning, and `/productivity:wrapup` to check whether an individual AI/repo session is safe to clear.

### `/productivity:budgetclaw-setup`

Installs [budgetclaw](https://github.com/RoninForge/budgetclaw) in monitor-only mode on macOS with local Notification Center alerts. Sets a daily spend cap and fires a debounced popup when you breach it — no external services.

### `/productivity:setup-ccflare`

Installs the public `tombii/better-ccflare` container on macOS for a local Claude Code analytics dashboard and centralized routing. It needs no company access, binds the dashboard to localhost, and disables stored request/response bodies. The packaged `/setup-ccflare` flow has not yet been tested end to end from this repository location.

### `/productivity:create-agent`

Guided interview that turns a job description into a ready-to-use Claude Code skill. Answer a few questions about the agent's purpose, audience, tools, and vault access — the skill writes a `SKILL.md` in `.claude/skills/<name>/` and optionally registers the agent in your Obsidian vault under `agents/<name>.md`.

### `/productivity:agent-ops-setup`

Initializes private local tracking for scheduled agents. It references explicitly supplied or safely discovered schedule definitions without copying their contents, creates an append-only JSONL run ledger, and establishes an Obsidian-compatible Markdown summary location. It does not install background collection.

### `/productivity:agent-ops-report`

Builds an on-demand operational report from agent run ledgers and optional Claude or Codex JSONL/session artifacts. It reports status, duration, measured tokens, source coverage, and explicit data gaps without emitting prompt content, response content, or absolute session paths.

### `/productivity:premortem`

Stress-tests a plan, a goal, a set of guardrails, or an unattended job before it runs. It assumes the plan already failed, lists up to ten specific failure modes (contradictions, gaps, loops, irreversible actions, injected instructions, environment, observability), ranks them, and gives a concrete fix or stop rule for each, ending in a one-line verdict. Read-only: it offers fixes and waits.

### `/productivity:independent-review`

Reviews a pull request, branch, or local diff that someone else (a person or another agent) wrote. It refuses to review its own session's work, runs the repository's own checks in a temporary worktree, and returns a fixed-format verdict (`APPROVE` or `CHANGES REQUIRED`) for one head commit, with every check reported as passed, failed, or not run. It posts the verdict on the pull request only when asked, and never merges or pushes.

### `/productivity:unattended-run-review`

Scores an unattended or overnight agent run the morning after, from records only (commits, pull requests, CI runs, your task tracker, notification logs, usage data). Seven dimensions are rated 1 to 5 against written anchors: verified output, continuity, escalation, what the owner was told, tracker truth, cost and waste, and safety. The total out of 35 maps to a recommendation on running unattended again, and the two lowest dimensions become ranked improvements. You name the records; anything missing is marked partly unmeasured, not guessed.

Use `/productivity:premortem` before an unattended run, `/productivity:independent-review` on what it produces, and `/productivity:unattended-run-review` to judge the run afterwards.

## Install

```
claude plugin marketplace add adzuci/claude-plugins
claude plugin install productivity@adzuci-plugins
```
