# Risk Checks

Automated (analyze.py): NO_BACKUP, MANUAL_BACKUP_ONLY, SAME_REGION_BACKUP, NO_CROSS_REGION, RPO_GAP, RTO_GAP, BACKUP_NOT_IMMUTABLE, NO_DELETION_PROTECTION, NO_CENTRAL_BACKUP, UNTIERED.

Manual — verify each and record evidence:

## Process
- P1 No BIA, or BIA older than 12 months.
- P2 RTO/RPO targets not defined per service, or not agreed by business owners.
- P3 No DR test in last 12 months for Tier 0/1; no restore test in last quarter.
- P4 Tests performed but achieved RTO/RPO not recorded or not compared to target.
- P5 Runbooks missing, stale, or reference decommissioned systems.
- P6 Single person dependency (key-person risk) for recovery.
- P7 No out-of-band comms / crisis plan if Google Workspace / Slack is down.
- P8 Lessons-learned actions open > 90 days.

## Data protection
- D1 Backup retention shorter than ransomware dwell time (recommend ≥ 30 days immutable).
- D2 Backup admins == production admins; no separation of duties.
- D3 Backups not monitored (failed jobs not alerted). Check Cloud Monitoring alerting policies / Backup and DR job reports.
- D4 Backup success ≠ restorable: no integrity/restore validation.
- D5 Data outside GCP (SaaS: Workspace, Salesforce, GitHub, Jira) not backed up.

## Dependencies
- X1 CMEK keys in same region/project as data; no key backup strategy; destroy-scheduled keys.
- X2 Secrets (Secret Manager) single-region replication.
- X3 IaC (Terraform) state bucket not versioned/backed up; IaC not covering all prod.
- X4 Container images (Artifact Registry) single region.
- X5 DNS: Cloud DNS zones and registrar access documented; TTLs allow failover.
- X6 IAM: break-glass accounts exist, tested, monitored; org policy recovery.
- X7 CI/CD (Cloud Build, GitHub) needed for recovery unavailable in same outage.
- X8 Quota/capacity in DR region not reserved (large instances, GPUs).
- X9 Network: DR-region VPC, interconnect/VPN, firewall rules pre-provisioned.

## Scenarios to walk through (tabletop)
1. Loss of primary region for 24 h.
2. Ransomware / compromised org admin deletes projects & backups.
3. Accidental `terraform destroy` / data corruption discovered 10 days later.
4. Critical SaaS/vendor outage.
5. Loss of key staff during incident.
