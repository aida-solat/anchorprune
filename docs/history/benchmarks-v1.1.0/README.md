# Canonical benchmark as published with v1.1.0

These three files are unchanged copies of `benchmarks/` from commit `d1c7ae3`. The scenarios, baselines and scoring rules are the same today. Only the runtime changed, so the difference between these files and [`benchmarks/`](../../../benchmarks/benchmark_report.md) is the effect of the fixes.

AnchorPrune, estimated tokens:

| Scenario | Final context, v1.1.0 | Final context, now | Total input, v1.1.0 | Total input, now | Full history, final |
| --- | ---: | ---: | ---: | ---: | ---: |
| supplier | 457 | 384 | 684 | 598 | 163 |
| coding_agent | 354 | 284 | 683 | 522 | 221 |
| contract_review | 619 | 362 | 954 | 645 | 195 |
| long_run_coding_20 | 280 | 280 | 5190 | 4669 | 443 |
| long_run_contract_15 | 359 | 263 | 3928 | 3077 | 359 |
| long_run_procurement_10 | 310 | 254 | 2337 | 1956 | 342 |

## Why the numbers moved

- One fact could be stored many times, and the same sentence could appear as an anchor, a milestone and payload in one prompt. Each now appears once.
- Repeated tool results now keep only the newest copy.

## What did not improve

- Every governance rate (anchors lost, overrides quarantined, milestones retained) is the same as before. The old scenarios did not exercise the defects that were fixed. The [governance evaluation](../../evaluation/README.md) does.
- On the three short scenarios AnchorPrune still uses more tokens than full history: 1.3 to 2.4 times as many.
- On `long_run_coding_20` the average growth per step rose from 5.40 to 6.30 estimated tokens, because the early steps got smaller while the final step stayed the same. The largest context fell from 305 to 280.
- The payload eviction rate on `long_run_coding_20` rose from 0.85 to 1.0, because repeats are now evicted.
