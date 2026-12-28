# RCAEval investigation results

[All](#all) / [RE1](#re1) / [RE2](#re2) / [RE3](#re3) / [Method](flow.md)

**Baseline** ranks services using metric changes. **V1** adds a two-call Gemini investigation for ambiguous cases and uses the baseline if that review fails. **V2** adds dependency analysis, evidence-based reranking and an optional follow-up review. It saves unfinished cases for later.

Each system receives a score only after it covers every case in that table. **Correct / cases** counts first-choice hits. Acc@k measures how often the faulty service appeared in the first k positions. MRR@5 gives zero to misses.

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

<!-- adaptive:start -->

## Adaptive investigation (V2)

735 of 735 V2 reports complete. 0 outstanding. 459 API attempts, 410 valid responses and 687225 reported tokens. No monetary cost is inferred from token counts.

All 735 completed V2 reports passed citation and measurement checks. All 986 live tool results matched a local replay from the source files. This checks reproducibility, not whether an inferred cause is correct.

Run `python compare_systems.py` to regenerate these tables. Per-case results and dataset and fault breakdowns are in reports/investigation_v2/.

<!-- adaptive:end -->

<!-- benchmark:start -->

## Original benchmark (V1)

Across 735 matched incidents, V1 corrected 19 baseline errors and introduced 12.

The change in first-choice accuracy was +0.95 percentage points. The paired 95% bootstrap interval was -0.95 to +2.85 points.

V1 used 312 API attempts and 281,954 reported tokens. Usage was unavailable for 30 requests.

Run `python compare_systems.py --original` to refresh V1. Detailed metrics, usage, evidence checks and review results remain in `reports/investigation_v1/metrics.json`.

<!-- benchmark:end -->
