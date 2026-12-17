# Data Store Discovery: GitHub + enterprise search

## GitHub (read-only)
Limit to the company's org: `gh search code --owner ORG "<query>"`.

| Looking for | Queries |
|---|---|
| Databases defined in IaC | `resource "google_sql_database_instance"`, `google_alloydb_cluster`, `google_spanner_instance`, `google_firestore_database`, `google_bigtable_instance`, `aws_db_instance`, `aws_rds_cluster`, `mongodbatlas_cluster` |
| Backup settings | `backup_configuration`, `retained_backups`, `point_in_time_recovery_enabled`, `transaction_log_retention_days`, `google_backup_dr_backup_plan`, `snapshot_schedule_policy`, `google_gke_backup_backup_plan`, `retention_policy`, `soft_delete_policy`, `backup_retention_period` |
| Backup jobs in code | `pg_dump`, `mysqldump`, `mongodump`, `gsutil cp`, `velero`, `CronJob` + `backup` |
| Ownership | `CODEOWNERS`, `owner =`, labels `team`/`owner`/`dr-tier` |
| Restore docs in repos | `filename:RUNBOOK`, `path:docs restore`, `disaster recovery`, `README restore` |

Owner from history: `gh api "repos/ORG/REPO/commits?path=PATH&per_page=20" --jq '.[].author.login' | sort | uniq -c | sort -rn`.

## Enterprise search, for example Glean (only if such a tool is present)
Search per data store name and per team. Useful queries:
- `"<db name>" backup`, `"<db name>" restore`, `"<db name>" runbook`
- `disaster recovery plan`, `business continuity plan`, `BIA`, `RTO RPO`
- `backup policy`, `data retention policy`, `restore test`, `DR test results`, `game day`
- `postmortem data loss`, `incident restore`
- people/org search: owning team, team lead, on-call rotation for the service

For each hit record title, URL, owner/last editor and last-updated date. Treat docs older than 12 months as Low confidence.

## Picking someone to ask
Prefer, in order: resource owner label → CODEOWNERS → top recent committers on the IaC file → runbook author/last editor → service on-call → team lead. Give one primary and one backup contact, the evidence for each, and a single concrete question. Skip people who appear to have left (no recent activity, marked inactive in Glean).
