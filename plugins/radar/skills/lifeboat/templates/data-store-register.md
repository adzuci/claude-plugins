# Data Store Register

Confidence: **High** = seen in live config · **Medium** = in IaC or a current doc · **Low** = inferred or stale doc · **?** = unknown.

| Data store | Type | Location / project | Env | Tier | Owner (team / person) | Backup mechanism | Frequency / RPO | Retention | Immutable? | Cross-region copy | Restore doc | Last restore test | Confidence | Sources |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| prod-orders (example) | Cloud SQL Postgres | proj-prod / us-central1 | prod | 1 | Payments / J. Doe | Automated backups + PITR | daily + 7d PITR | 30 backups | No | No | [Runbook](link) | ? | Medium | GCP inventory; infra/terraform/sql.tf:42; Search: "Orders DB restore" |

## Open questions

| # | Data store | What is unclear | Suggested contact | Why this person | Question to send |
|---|---|---|---|---|---|
| 1 | prod-orders | Last restore test date | J. Doe | Last edited restore runbook; CODEOWNERS for sql.tf | "When was prod-orders last restored from backup, and how long did it take?" |
