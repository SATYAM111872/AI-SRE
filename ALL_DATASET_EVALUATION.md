# RCAEval baseline and agent comparison

[All](#all) / [RE1](#re1) / [RE2](#re2) / [RE3](#re3) / [Agent comparison](AGENT_RESULTS.md)

The same metric ranker runs on all nine datasets without API calls. It ranks each service by its three largest standardized metric increases after the known incident start. Each application contributes 125 RE1, 90 RE2 and 30 RE3 incidents.

V1 and V2 share the baseline's metric observations. Each row covers the entire group of incidents. Unfinished systems stay pending until they cover every incident in that group.

<!-- rankings:start -->

## All

| System | Correct / cases | Acc@1 | Acc@2 | Acc@3 | Acc@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 592/735 | 80.54% | 88.44% | 92.93% | 97.28% | 0.8697 |
| V1 | 599/735 | 81.50% | 90.07% | 94.01% | 98.50% | 0.8812 |
| V2 | 602/735 | 81.90% | 90.34% | 94.15% | 97.96% | 0.8826 |

## RE1

| System | Correct / cases | Acc@1 | Acc@2 | Acc@3 | Acc@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 318/375 | 84.80% | 92.00% | 96.00% | 99.73% | 0.9056 |
| V1 | 318/375 | 84.80% | 92.00% | 96.00% | 99.73% | 0.9056 |
| V2 | 318/375 | 84.80% | 92.00% | 96.00% | 99.73% | 0.9056 |

## RE2

| System | Correct / cases | Acc@1 | Acc@2 | Acc@3 | Acc@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 235/270 | 87.04% | 93.33% | 96.67% | 99.26% | 0.9187 |
| V1 | 233/270 | 86.30% | 92.96% | 97.04% | 99.63% | 0.9158 |
| V2 | 240/270 | 88.89% | 95.93% | 98.52% | 99.63% | 0.9355 |

## RE3

| System | Correct / cases | Acc@1 | Acc@2 | Acc@3 | Acc@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 39/90 | 43.33% | 58.89% | 68.89% | 81.11% | 0.5733 |
| V1 | 48/90 | 53.33% | 73.33% | 76.67% | 90.00% | 0.6756 |
| V2 | 44/90 | 48.89% | 66.67% | 73.33% | 85.56% | 0.6283 |

<!-- rankings:end -->

## How to interpret the scores

- All cases receive equal weight. The combined table pools each application's incidents across suites.
- RE1 has only metrics. This baseline also uses only metrics on RE2 and RE3, where some incidents have logs and traces. RE3 contains code-level faults.
- The standalone baseline took 71 ms on average and 170 ms at the 95th percentile for metric reading and ranking. The agent runs also include other work, as described in the [investigation flow](flow.md).
- Folder names and catalog labels stay outside the ranker. These scores measure service identification given a known start time. They do not evaluate alert detection or remediation.

Run `python evaluate_all_baseline.py` to evaluate missing cases, or `python evaluate_all_baseline.py --summary-only` to refresh the tables from saved predictions. The per-case rankings and summary are in `reports/all_baseline_cases.jsonl` and `reports/all_baseline_summary.json`.
