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
| V3 | 638/735 | 86.80% | 91.56% | 94.15% | 97.96% | 0.9093 |
| V4 | 641/735 | 87.21% | 91.02% | 94.01% | 98.64% | 0.9120 |
| V5 | 699/735 | 95.10% | 97.41% | 98.10% | 99.46% | 0.9678 |

## RE1

| System | Correct / cases | Acc@1 | Acc@2 | Acc@3 | Acc@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 318/375 | 84.80% | 92.00% | 96.00% | 99.73% | 0.9056 |
| V1 | 318/375 | 84.80% | 92.00% | 96.00% | 99.73% | 0.9056 |
| V2 | 318/375 | 84.80% | 92.00% | 96.00% | 99.73% | 0.9056 |
| V3 | 345/375 | 92.00% | 94.67% | 96.00% | 98.67% | 0.9439 |
| V4 | 345/375 | 92.00% | 94.67% | 96.00% | 98.67% | 0.9439 |
| V5 | 354/375 | 94.40% | 96.53% | 97.07% | 98.93% | 0.9604 |

## RE2

| System | Correct / cases | Acc@1 | Acc@2 | Acc@3 | Acc@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 235/270 | 87.04% | 93.33% | 96.67% | 99.26% | 0.9187 |
| V1 | 233/270 | 86.30% | 92.96% | 97.04% | 99.63% | 0.9158 |
| V2 | 240/270 | 88.89% | 95.93% | 98.52% | 99.63% | 0.9355 |
| V3 | 246/270 | 91.11% | 96.30% | 98.52% | 100.00% | 0.9480 |
| V4 | 239/270 | 88.52% | 93.70% | 97.04% | 100.00% | 0.9294 |
| V5 | 255/270 | 94.44% | 97.78% | 98.89% | 100.00% | 0.9674 |

## RE3

| System | Correct / cases | Acc@1 | Acc@2 | Acc@3 | Acc@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 39/90 | 43.33% | 58.89% | 68.89% | 81.11% | 0.5733 |
| V1 | 48/90 | 53.33% | 73.33% | 76.67% | 90.00% | 0.6756 |
| V2 | 44/90 | 48.89% | 66.67% | 73.33% | 85.56% | 0.6283 |
| V3 | 47/90 | 52.22% | 64.44% | 73.33% | 88.89% | 0.6491 |
| V4 | 57/90 | 63.33% | 67.78% | 76.67% | 94.44% | 0.7269 |
| V5 | 90/90 | 100.00% | 100.00% | 100.00% | 100.00% | 1.0000 |

<!-- rankings:end -->

## V5 fresh evaluation

[V5](flow.md#v5-investigation) corrected 61 V4 mistakes and introduced three. The same 572 local cases improved from 529 to 548 correct with no regressions. On the same 163 Gemini cases, V5 fixed 42 mistakes and introduced three, moving from 112 to 151 correct (92.64%). Each routed decision came from one fresh Gemini response.

The largest gain came from short changes near onset. All 90 RE3 incidents were correct, up from 57. In 78 of those cases the primary measurement was a temporary memory spike. In the other 12 it was missing CPU readings. For example, V4 chose checkoutservice in incident `4ab015b27175`. V5 identified emailservice after its CPU sample coverage dropped from 100% to 5.27%. That is a reason to check the process and its exporter. It cannot prove why the process failed.

Delay improved from 98 to 111 correct, packet loss from 84 to 94 and disk faults from 117 to 119, each out of 120. CPU, memory and socket results stayed perfect. Of the remaining 36 misses, 26 were packet loss, nine delay and one disk.

**Contribution of Gemini.** V5's statistical prior alone scored 703/735 (95.65%), including 155/163 on the Gemini route. Gemini corrected one statistical miss and overturned five correct first choices. The improved model-route score over V4 measures the combined effect of the new evidence, prior and prompt. It does not establish that calling Gemini improved ranking accuracy.

V5 used 181 API attempts, with 163 successful responses, 17 HTTP 503 responses and one rate-limit response. All cases finished without fallback. Reported tokens fell from 1,077,919 in V4 to 228,182 in V5. Median wall time per Gemini incident was 4.91 seconds and p95 was 17.25 seconds, including waits within the successful invocation. Billing was not measured.

## V4 fresh evaluation

All 735 incidents completed. V4 got 641 correct first choices (87.21%) and used the same routing as V3. All 572 local rankings matched V3. On the 163 Gemini cases, the first vote got 107 correct, the independent verification vote got 109, and the final decision got 112 (68.71%). V3's final result was 109/163 (66.87%). V4 corrected 23 V3 misses and lost 20 prior hits. The 80% Gemini target was missed by 19 correct cases.

On the Gemini route, RE2 decreased from 65/81 to 58/81, and RE3 increased from 44/82 to 54/82. Train Ticket gained 11 correct first choices, while Online Boutique lost five and Sock Shop lost three. The improvement was concentrated in one application, and the same benchmark was used to motivate the design.

Eighty-six Gemini investigations used two successful calls and 77 used three. The request ledger recorded 483 attempts and 403 successful stages, with 56 HTTP 503 responses and 24 invalid responses. All cases eventually completed with zero fallbacks.

## V3 evaluation

[V3](flow.md#v3-investigation) starts from raw telemetry and uses fresh Gemini investigations on the model route. All 735 decisions completed without fallback. V3 corrected 50 V2 misses and lost 14 previously correct predictions. The local route improved from 502 to 529 correct out of 572. The Gemini route improved from 100 to 109 out of 163.

Gemini's final vote was correct in 106 cases. Evidence voting changed four first choices, correcting three and leaving one incorrect. Of 163 investigations, 25 used two successful calls, 120 used three and 18 used four.

The ledger records 515 attempts. Saved checkpoints confirm 482 completed stages. The other 33 attempts include 27 HTTP 503 responses, five invalid responses and one per-minute quota error. The critic response for incident `ab1bef79b41a` is saved but its completion event is missing from the ledger. Reported usage of 1,062,694 tokens is a lower bound.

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
