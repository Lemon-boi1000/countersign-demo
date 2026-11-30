# Countersign audit report

Records: 1  
Chain check: intact  
Chain head: `60f0e027dda934597788fb04d33541dbf68a0d03afc6e4dc1652a7ad2d2f4f95`

Compare the chain head with the copy kept in write-once storage. If they differ, the ledger has been rewritten.

| Date (UTC) | Pull request | Commit | Verdict | Wrong / replayed | Too much sent | Signed off by | Reason |
|---|---|---|---|---:|---:|---|---|
| 2026-11-30 19:30 | 1 | `2c41520` | all clear | 0 / 4,180 | ₹0.00 | — | — |

## Evidence used by the latest decision

| Input | File | SHA-256 |
|---|---|---|
| config | `countersign.yaml` | `a06e06585e4ed3b4…` |
| rules | `countersign/rules.yaml` | `739b6aeef4206bc8…` |
| money_bug_library | `countersign/library/money_bugs.yaml` | `3545076ffaa917c9…` |
| replay_data | `data/refunds_last_week.csv` | `924d670eff35d601…` |
| gateway_log | `data/gateway_log.jsonl` | `6e67e781b473983d…` |
| pack:india | `countersign/packs/india.yaml` | `5df3fa00ec6b518d…` |

Each record also holds the full rules, results and examples; see the ledger file.
