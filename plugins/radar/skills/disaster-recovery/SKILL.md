---
name: disaster-recovery
description: Assess a company's Business Continuity & Disaster Recovery (BCP/DR) process, inventory backups/replication across Google Cloud (GCP), map each workload to a DR plan tier with RTO/RPO targets, and produce a scored risk register with remediation. Use when asked to review BCP, DR, BCDR, backup coverage, resilience, RTO/RPO gaps, ransomware recoverability, or "are our GCP backups enough", or types /radar:disaster-recovery.
argument-hint: '<gcp projects | org id | DR docs>'
---

# BCP/DR Assessment (GCP)

Produces three deliverables:
1. **Process maturity scorecard** — how good the BCP/DR *program* is (governance, BIA, plans, testing).
2. **Backup → DR plan map** — every GCP workload, its protection mechanisms, achievable RPO/RTO vs. required tier.
3. **Risk register** — scored gaps (likelihood × impact) with owners and remediation.

All GCP discovery is **read-only**. Never create, modify, restore, or delete resources. If a command would mutate state, stop.

## Workflow

### Step 1 — Scope & inputs
Ask (or infer from provided docs) and record:
- GCP org ID / folder / project list in scope (`gcloud projects list` if unknown).
- Existing BCP/DR documents, BIA, runbooks, last DR test reports. Read any provided.
- Business-critical services and owners. If no BIA exists, that is itself a **Critical** finding; draft tiers from the inferred criticality and label them *assumed*.
- Regulatory drivers (SOC 2, ISO 22301, ISO 27001 A.5.29/5.30, HIPAA, PCI DSS 12.10, DORA, FFIEC).

### Step 2 — Process maturity assessment
Score each domain 0–5 using `references/maturity-model.md`. Base scores on evidence (documents, test records, interviews), not claims. Cite the evidence for each score.

### Step 3 — GCP inventory
Run the collector (read-only):
```bash
bash scripts/gcp_inventory.sh -p "proj-a proj-b" -o ./dr-out
# or all accessible projects:
bash scripts/gcp_inventory.sh -o ./dr-out
```
It writes per-project JSON for: Compute disks + snapshot schedules + snapshots, Backup and DR Service (vaults, plans, associations, data sources), Cloud SQL (backup config, PITR, HA, replicas), AlloyDB, Spanner (backups, multi-region config), Firestore/Datastore (PITR, backup schedules), Bigtable (backups, replication), GCS (location type, versioning, retention/lock, soft delete), BigQuery (dataset location, time travel), GKE (Backup for GKE plans), Filestore backups, Memorystore persistence, KMS key locations, and Cloud DNS. Failures for disabled APIs are logged, not fatal.

Then normalize:
```bash
python3 scripts/analyze.py ./dr-out --tiers tiers.yaml > ./dr-out/dr_map.md
```
`tiers.yaml` (optional) maps resources/labels to DR tiers — see `templates/tiers.example.yaml`. Without it, the script uses resource labels `dr-tier`/`criticality`, else marks `UNTIERED` (a finding).

### Step 4 — Map backups to the DR plan
For each workload, fill the mapping in `templates/dr-mapping.md`:
- Required tier (from BIA) → target RTO/RPO (`references/gcp-dr-controls.md` tier table).
- Protection actually present (from inventory).
- **Achievable** RPO/RTO given that protection (use the heuristics in `references/gcp-dr-controls.md`).
- Gap = achievable worse than target, or protection missing, or protection in same failure domain (same region/project/KMS key).

### Step 5 — Risk identification & scoring
Apply the checks in `references/risk-checks.md`. Score each finding with `references/risk-scoring.md` (Likelihood 1–5 × Impact 1–5). Every finding needs: ID, affected resources, evidence (command output/file), risk score, recommendation, suggested owner, effort.

Always explicitly evaluate:
- **Ransomware/insider deletion**: are backups immutable (Backup vault enforced retention, bucket lock, retention policy) and in a separate project/admin boundary?
- **Regional outage**: is anything Tier 0/1 single-region with same-region backups?
- **Restore never tested**: no evidence of restore = assume RTO unknown.
- **Dependencies**: KMS keys, IAM, DNS, secrets, CI/CD, IaC state — are they recoverable too?

### Step 6 — Report
Produce `dr-out/report.md` from `templates/report.md`: executive summary (top 5 risks, overall maturity, % of Tier 0/1 workloads meeting RPO/RTO), scorecard, DR map, risk register, 30/60/90-day roadmap. If the user wants something to share, offer to publish it as a document.

## Rules
- Read-only. Never print secrets or key material.
- Distinguish **verified** (seen in config) from **claimed** (in docs) from **assumed**.
- Configuration ≠ recoverability: a backup with no tested restore caps maturity at 2 for that domain.
- Be specific: name resources, regions, retention values.
