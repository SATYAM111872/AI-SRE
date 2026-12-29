# RCAEval baseline and agent comparison

[All](#all) / [RE1](#re1) / [RE2](#re2) / [RE3](#re3) / [Agent comparison](AGENT_RESULTS.md)

The same metric ranker runs on all nine datasets without API calls. It ranks each service by its three largest standardized metric increases after the known incident start. Each application contributes 125 RE1, 90 RE2 and 30 RE3 incidents.

V1 and V2 share the baseline's metric observations. Each row covers the entire group of incidents. Unfinished systems stay pending until they cover every incident in that group.

## Relative latency experiment

Run `python evaluate_all_baseline.py --relative` to compare both methods from raw metrics by suite and fault without changing saved reports or calling Gemini.

The baseline caps each metric at 10. That can give a caller and a failing dependency identical latency scores even when the dependency slowed down much more. The experimental score adds the strongest resource weight, the error weight and the log2 growth ratios for p50 and p90 latency. Each doubling contributes one point per percentile. Only increases from positive medians qualify. The original order resolves ties and stays unchanged if no latency ratio qualifies or the leading service has a resource weight of 10.

Across 735 incidents, Acc@1 rose from 592 to 637 correct (86.67%). The method fixed 57 misses and introduced 12, including two disk faults. RE1 reached 345/375, RE2 reached 251/270 and RE3 reached 41/90. Overall Acc@2 was 91.29%, Acc@3 was 94.01% and MRR@5 was 0.9058. Acc@5 fell from 97.28% to 97.01%. These are development results because the scoring rule was selected after comparing alternatives on these cases.

<!-- rankings:start -->

## All

| System | Correct / cases | Acc@1 | Acc@2 | Acc@3 | Acc@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 592/735 | 80.54% | 88.44% | 92.93% | 97.28% | 0.8697 |
| V1 | 599/735 | 81.50% | 90.07% | 94.01% | 98.50% | 0.8812 |
| V2 | 602/735 | 81.90% | 90.34% | 94.15% | 97.96% | 0.8826 |
| V3 | 638/735 | 86.80% | 91.56% | 94.15% | 97.96% | 0.9093 |
| V4 | 641/735 | 87.21% | 91.02% | 94.01% | 98.64% | 0.9120 |
| V5 | 699/735 | 95.10% | 97.41% | 98.10% | 99.46% | 0.9678 |
| V6 | 702/735 | 95.51% | 97.96% | 98.37% | 99.46% | 0.9711 |

## RE1

| System | Correct / cases | Acc@1 | Acc@2 | Acc@3 | Acc@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 318/375 | 84.80% | 92.00% | 96.00% | 99.73% | 0.9056 |
| V1 | 318/375 | 84.80% | 92.00% | 96.00% | 99.73% | 0.9056 |
| V2 | 318/375 | 84.80% | 92.00% | 96.00% | 99.73% | 0.9056 |
| V3 | 345/375 | 92.00% | 94.67% | 96.00% | 98.67% | 0.9439 |
| V4 | 345/375 | 92.00% | 94.67% | 96.00% | 98.67% | 0.9439 |
| V5 | 354/375 | 94.40% | 96.53% | 97.07% | 98.93% | 0.9604 |
| V6 | 354/375 | 94.40% | 96.53% | 97.07% | 98.93% | 0.9604 |

## RE2

| System | Correct / cases | Acc@1 | Acc@2 | Acc@3 | Acc@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 235/270 | 87.04% | 93.33% | 96.67% | 99.26% | 0.9187 |
| V1 | 233/270 | 86.30% | 92.96% | 97.04% | 99.63% | 0.9158 |
| V2 | 240/270 | 88.89% | 95.93% | 98.52% | 99.63% | 0.9355 |
| V3 | 246/270 | 91.11% | 96.30% | 98.52% | 100.00% | 0.9480 |
| V4 | 239/270 | 88.52% | 93.70% | 97.04% | 100.00% | 0.9294 |
| V5 | 255/270 | 94.44% | 97.78% | 98.89% | 100.00% | 0.9674 |
| V6 | 258/270 | 95.56% | 99.26% | 99.63% | 100.00% | 0.9762 |

## RE3

| System | Correct / cases | Acc@1 | Acc@2 | Acc@3 | Acc@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 39/90 | 43.33% | 58.89% | 68.89% | 81.11% | 0.5733 |
| V1 | 48/90 | 53.33% | 73.33% | 76.67% | 90.00% | 0.6756 |
| V2 | 44/90 | 48.89% | 66.67% | 73.33% | 85.56% | 0.6283 |
| V3 | 47/90 | 52.22% | 64.44% | 73.33% | 88.89% | 0.6491 |
| V4 | 57/90 | 63.33% | 67.78% | 76.67% | 94.44% | 0.7269 |
| V5 | 90/90 | 100.00% | 100.00% | 100.00% | 100.00% | 1.0000 |
| V6 | 90/90 | 100.00% | 100.00% | 100.00% | 100.00% | 1.0000 |

<!-- rankings:end -->

## How to interpret the scores

- The [V6 agent](flow.md#v6-investigation-agent) uses the same metric prior and routing as V5. Its top two choices on reviewed cases come from model-selected queries. The remaining positions use the statistical order. Review flags still receive a score. [V6 metrics](AGENT_RESULTS.md#v6-investigation-agent) separate the effect of model review from the statistical prior.

- [V5](AGENT_RESULTS.md#v5-fresh-evaluation) uses onset measurements and gives Gemini a statistical ranking to review. Its metric-only prior got 703/735 correct. After Gemini's decisions on the fixed 163 incidents the full system scored 699/735. A brief resource spike near injection may reveal a rollout in this benchmark. Accuracy on other deployments remains unknown.

- V4 compares fresh Gemini decisions against V3 on the same routed incidents. Its 572 local rankings matched V3. On the Gemini route it corrected 23 V3 mistakes and lost 20 V3 hits. The benchmark is used for development, so a gain still needs validation on independent incidents.

- [V3](flow.md#v3-investigation) uses fixed rules and fresh Gemini calls. Ground truth enters only after a prediction is finalized.

- All cases receive equal weight. The combined table pools each application's incidents across suites.
- RE1 has only metrics. This baseline also uses only metrics on RE2 and RE3, where some incidents have logs and traces. RE3 contains code-level faults.
- The standalone baseline took 71 ms on average, with P50 of 42 ms and P95 of 170 ms for metric reading and ranking. The agent runs also include other work, as described in the [investigation flow](flow.md).
- The baseline ranker receives neither folder names nor catalog labels. These scores measure service identification given a known start time. They do not evaluate alert detection or remediation.

Run `python evaluate_all_baseline.py` to evaluate missing cases, or `python evaluate_all_baseline.py --summary-only` to refresh the tables from saved predictions. The per-case rankings and summary are in `reports/all_baseline_cases.jsonl` and `reports/all_baseline_summary.json`.
