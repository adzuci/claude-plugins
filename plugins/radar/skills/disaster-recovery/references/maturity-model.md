# BCP/DR Process Maturity Model (0–5)

Levels: 0 None · 1 Ad hoc · 2 Documented · 3 Implemented & owned · 4 Tested & measured · 5 Continuously improved/automated.
Aligned to ISO 22301, NIST SP 800-34, DRI Professional Practices.

| # | Domain | Level 3 looks like | Level 5 looks like | Evidence to request |
|---|---|---|---|---|
| 1 | Governance & ownership | Exec sponsor, BC policy, named BC/DR owner | Board-reported KPIs, annual policy review | Policy, RACI, steering minutes |
| 2 | Business Impact Analysis | BIA for all critical processes with MTPD, RTO, RPO | BIA refreshed annually + on major change, tied to CMDB | BIA doc, tier list |
| 3 | Risk assessment | Threat scenarios (region loss, ransomware, vendor, people) rated | Integrated with ERM, reviewed quarterly | Risk register |
| 4 | Strategy & architecture | DR pattern per tier (backup/restore, pilot light, warm, active-active) | Architecture reviews enforce tier patterns | DR architecture docs, IaC |
| 5 | Backup & data protection | All tiered data backed up per policy; immutable copies | Coverage monitored automatically, alerts on drift | Backup policy, this inventory |
| 6 | DR plans & runbooks | Per-service runbooks with roles, steps, comms | Runbooks automated / code-driven | Runbooks |
| 7 | Testing & exercises | Annual DR test for Tier 0/1, restore tests quarterly | Game days / chaos; achieved RTO/RPO tracked vs target | Test reports, restore logs |
| 8 | Crisis management & comms | Crisis team, call tree, out-of-band comms | Exercised with execs, customer comms templates | Crisis plan, contact lists |
| 9 | Third parties & dependencies | Critical vendors' BCP reviewed; SaaS export plans | Contractual RTO/RPO, exit plans tested | Vendor assessments |
| 10 | Training & awareness | Responders trained annually | Role-based drills, onboarding | Training records |
| 11 | Maintenance & improvement | Post-test/incident lessons tracked | Metrics-driven program improvement | Action logs |

Rule: a domain without test evidence cannot score above 2.
