# Countersign audit report

Records: 6  
Chain check: intact  
Chain head: `3d09286f129cf2f536406680d7aafef0611c5585b1c79de9f50dd0d9b1403644`

Compare the chain head with the copy kept in write-once storage. If they differ, the ledger has been rewritten.

| Date (UTC) | Pull request | Commit | Verdict | Wrong / replayed | Too much sent | Signed off by | Reason |
|---|---|---|---|---:|---:|---|---|
| 2026-11-30 19:30 | 1 | `2c41520` | all clear | 0 / 4,180 | ₹0.00 | — | — |
| 2026-12-01 05:05 | 2 | `1fea338` | all clear | 0 / 4,180 | ₹0.00 | — | — |
| 2026-12-01 05:20 | 2 | `90b4c53` | all clear | 0 / 4,180 | ₹0.00 | — | — |
| 2026-12-01 05:21 | 2 | `d1ef20c` | all clear | 0 / 4,180 | ₹0.00 | — | — |
| 2026-12-01 05:45 | 2 | `1817a09` | all clear | 0 / 4,180 | ₹0.00 | — | — |
| 2026-12-01 05:50 | 3 | `b95b855` | all clear | 0 / 4,180 | ₹0.00 | — | — |

## Evidence used by the latest decision

| Input | File | SHA-256 |
|---|---|---|
| config | `countersign.yaml` | `a06e06585e4ed3b4…` |
| rules | `countersign/rules.yaml` | `ce1d2db5fafb14da…` |
| money_bug_library | `countersign/library/money_bugs.yaml` | `3545076ffaa917c9…` |
| replay_data | `data/refunds_last_week.csv` | `924d670eff35d601…` |
| gateway_log | `data/gateway_log.jsonl` | `6e67e781b473983d…` |
| pack:india | `countersign/packs/india.yaml` | `5df3fa00ec6b518d…` |

Each record also holds the full rules, results and examples; see the ledger file.
