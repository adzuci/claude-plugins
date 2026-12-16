# GCP DR Controls & Tier Mapping

## Default tiers (override with company BIA)
| Tier | Example | RPO | RTO | Pattern | Cross-region required |
|---|---|---|---|---|---|
| 0 Mission-critical | payments, auth | ~0 | ≤15 min | Active-active / hot standby, multi-region | Yes |
| 1 Critical | core customer app | ≤15 min | ≤1 h | Warm standby, cross-region replica | Yes |
| 2 Important | internal ops, reporting | ≤4 h | ≤8 h | Pilot light / backup + IaC | Yes (backups) |
| 3 Standard | dev tooling | ≤24 h | ≤3 d | Backup & restore | No |
| 4 Non-critical | sandboxes | ≤7 d | best effort | Rebuild from IaC | No |

## Achievable RPO/RTO heuristics
| Service | Mechanism | Achievable RPO | Achievable RTO (typical) |
|---|---|---|---|
| Compute Engine | Snapshot schedule every N h | N h | 30–120 min per VM (+ app config) |
| | Async PD replication (cross-region) | <1 min | 15–60 min failover |
| | Regional PD | 0 (zonal failure only) | minutes |
| Backup and DR Service | Backup plan w/ vault | per schedule | depends on size; test it |
| Cloud SQL | Automated daily backup | ≤24 h | 30 min–hours |
| | PITR (binlog/WAL) | seconds–minutes | restore = clone time |
| | HA (regional) | 0 (zonal) | ~60 s |
| | Cross-region read replica → promote | seconds | 5–30 min |
| AlloyDB | continuous backup + PITR; secondary cluster | seconds | minutes |
| Spanner | multi-region config | 0 (region loss) | 0 |
| | backups / PITR (version_retention ≤7d) | per backup / seconds | hours for large DBs |
| Firestore | PITR (7d) + scheduled backups | 1 min / per schedule | restore to new DB, hours |
| Bigtable | replication across regions; backups | seconds / per backup | minutes / hours |
| GCS | multi/dual-region (turbo replication RPO 15 min) | ≤15 min–hrs | 0 |
| | versioning + soft delete + bucket lock | protects deletion/ransomware | |
| BigQuery | time travel (2–7d), fail-safe 7d, cross-region dataset replication / managed DR | per config | minutes–hours |
| GKE | Backup for GKE (config + PVs) + IaC/GitOps | per schedule | 30 min–hours |
| Filestore | backups, snapshots | per schedule | hours |
| Memorystore | Standard tier HA, RDB/AOF persistence | 0 zonal / per snapshot | minutes |

## Failure-domain rules
A backup does NOT count for a scenario if it shares that failure domain:
- **Region outage**: backup/replica in same region.
- **Project compromise / deletion**: backups in same project with same admins (snapshots are deleted with the project after 30-day window; Backup vaults in separate project with enforced retention survive).
- **Ransomware / malicious admin**: backups deletable by the same principals (no enforced retention, no bucket lock).
- **Crypto-shredding**: backups encrypted with the same CMEK key/keyring that could be destroyed or disabled.
- **Org/IAM lockout**: no break-glass account, no documented org-admin recovery.
