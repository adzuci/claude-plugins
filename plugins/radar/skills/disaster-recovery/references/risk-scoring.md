# Risk Scoring

Score = Likelihood (1–5) × Impact (1–5).

Likelihood: 1 Rare (>10y) · 2 Unlikely · 3 Possible (yearly-ish) · 4 Likely · 5 Almost certain / already happening.
Impact (use highest of): data loss beyond RPO, downtime beyond RTO, revenue, regulatory, customer trust.
1 Negligible · 2 Minor (Tier 4) · 3 Moderate (Tier 3) · 4 Major (Tier 1–2) · 5 Severe (Tier 0, regulatory breach, unrecoverable data).

| Score | Rating | Response |
|---|---|---|
| 20–25 | Critical | Remediate within 30 days; exec visibility |
| 12–19 | High | 60 days |
| 6–11 | Medium | 90 days / roadmap |
| 1–5 | Low | Accept or backlog |

Modifiers: +1 likelihood if no monitoring; +1 impact if backup is the *only* copy and untested; cap 5.
