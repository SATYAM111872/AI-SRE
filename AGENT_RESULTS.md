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

## V6 investigation agent

The [V6 agent](flow.md#v6-investigation-agent) uses the same local decisions, candidate ranking and routing rule as V5. The model can choose two checks, request another measurement and flag a provisional prediction. We count every completed case, including flagged predictions. The supplied fault time is available to both systems. The evaluation measures service localization on these development cases. It cannot establish generalization to new services.

### What changed

**702 of 735 first choices were correct (95.51%).** The local route got 548/572 right. Gemini got 154/163 right, including 72/81 in RE2 and 82/82 in RE3. The one-case pilot identified `adservice` correctly in incident `9f3df0dd7d1b`. It counted once. Every incident finished without fallback.

Compared with V5, the agent fixed four misses and lost one correct prediction. All five changes occurred in RE2. Compared with the statistical ranking alone, it kept 161 of 163 first choices, fixed zero errors, lost one correct choice and changed one incorrect choice to another incorrect service. The prior alone scored 703/735, including 155/163 on the same review cases.

All nine Gemini errors came from RE2, five on delay and four on packet loss. The true service was available in every menu. Seven errors ranked it second and two never queried it. All nine received 85% confidence and a conclusive decision. No incident was flagged for human review.

**Tool use.** The model selected 310 metric windows, 14 log queries and three trace queries. Four log queries returned empty results. Only `d20372a3bed7` used an optional third check. Confidence in `ts-auth-service` increased from 72% to 85% after an empty log result. The prediction remained correct, but the new measurement provided no support for increasing confidence.

**Run reliability.** Gemini returned 327 valid responses in 425 attempts. There were 51 HTTP 503 errors and 47 per-minute rate limits. Two incidents resumed after temporary outages. Known usage was 498,278 tokens. Diagnosis latency across all 735 incidents was 0.172 s at P50 and 36.002 s at P95. Local decisions took 0.140 s at P50 and 1.148 s at P95. Gemini reviews took 15.734 s at P50 and 48.714 s at P95. Individual API attempts took 2.313 s at P50 and 8.405 s at P95.

### Evidence and accuracy

The evaluator replayed all 735 reports, including 2,125 measurements (2,026 metric, 56 log and 43 trace observations) and 327 tool results. Every measurement matched its source. All reports include a suggested action. Explanation accuracy, semantic hallucination rate and action suitability remain unscored because the review worksheet has no independent judgments. The API ledger reports 474,672 input and 23,606 output tokens. The 98 failed attempts have no usage figures. Actual cost was unavailable.

**The service and the fault indicator are separate targets.** The system located the right service in 404 of 405 resource cases. It also matched the primary resource indicator in only 142/405 (35.06%). The reports flagged 290 ties. For example, the primary indicator was CPU on 97 of 120 disk incidents. A matching observation confirms what changed, but cannot by itself identify the fault mechanism.

Across the 735 cases, 25 of the 33 service misses were packet loss, seven delay and one disk. Acc@4 was 98.78%, Avg@5 was 98.01%, nDCG@5 was 0.9770 and macro F1 was 0.9561. The grouped 95% interval for Acc@1 was 92.91% to 97.81%. The observed improvement over V5 was 0.41 percentage points, with a paired interval of −0.14 to +0.96 points. These data are consistent with no improvement.

Mean Gemini confidence was 89.23% against 94.48% observed accuracy. Brier score was 0.0521, log loss 0.2109, ten-bin calibration error 5.25 percentage points and confidence AUROC 0.7857. All nine errors were in the 85% confidence group, which had 64 correct predictions out of 73.

### Reading the evaluation

Run `python compare_systems.py --v6` to verify saved reports and refresh the evaluation files. Launch the [Streamlit dashboard](README.md#streamlit-dashboard) with `python -m streamlit run dashboard.py --server.address 127.0.0.1`. The full metrics and per-incident exports are also available under `reports/investigation_v2/v6/`.

- **Ranking** includes Acc@1 through Acc@5, their mean Avg@5, MRR@5, nDCG@5, rank counts and misses. Each incident has one labeled service. A missing service receives zero credit. The classification scores include macro, micro and support-weighted precision, recall and F1. Macro scores average services present as labels within each group. Balanced accuracy equals macro recall.
- **Comparisons** count corrections and regressions on paired cases. Intervals use 5,000 bootstrap draws of service and fault groups within each dataset. They describe sensitivity to the sampled incidents. They exclude randomness from repeating model calls.
- **Investigation** covers candidate availability, tool choices, evidence coverage, follow-ups and stopping behavior. Each wrong model decision is assigned to the earliest missed opportunity. The correct service could be absent from the menu, available but never checked, checked but omitted from the two citations, or ranked second.
- **Confidence** uses the model's stated probability that its first service is correct. The evaluator computes Brier score, log loss, expected calibration error with ten bins and confidence AUROC. AUROC is undefined for groups with only correct or only incorrect predictions. The local route has qualitative confidence only.
- **Reliability** covers successful rounds, request attempts, statuses, quota events, retry counts, latency percentiles and known token usage. Diagnosis time covers the invocation that produced the report. The request span includes waits between the first attempt and last response across resumes. The ledger retains failures. Supply optional USD rates per million tokens with `--rates INPUT OUTPUT` for an estimate. Missing usage and actual billing remain unknown.
- **Validation** compares the cited measurements and tool outputs with raw telemetry. Joint indicator accuracy requires the right service and a matching primary indicator for CPU, memory, disk or socket faults. Other labels do not map directly to the reported symptoms. The [review worksheet](flow.md#observability-and-replay) separates explanation support, tool relevance, stopping decisions and proposed actions. Those rates require independent review.

## V5 fresh evaluation

[V5](flow.md#v5-investigation) corrected 61 V4 mistakes and introduced three. The same 572 local cases improved from 529 to 548 correct with no regressions. On the same 163 Gemini cases, V5 fixed 42 mistakes and introduced three, moving from 112 to 151 correct (92.64%). Each routed decision came from one fresh Gemini response.

The largest gain came from short changes near onset. All 90 RE3 incidents were correct, up from 57. In 78 of those cases the primary measurement was a temporary memory spike. In the other 12 it was missing CPU readings. For example, V4 chose checkoutservice in incident `4ab015b27175`. V5 identified emailservice after its CPU sample coverage dropped from 100% to 5.27%. That is a reason to check the process and its exporter. It cannot prove why the process failed.

Delay improved from 98 to 111 correct, packet loss from 84 to 94 and disk faults from 117 to 119, each out of 120. CPU, memory and socket results stayed perfect. Of the remaining 36 misses, 26 were packet loss, nine delay and one disk.

**Contribution of Gemini.** V5's statistical prior alone scored 703/735 (95.65%), including 155/163 on the Gemini route. Gemini corrected one statistical miss and overturned five correct first choices. The improved model-route score over V4 measures the combined effect of the new evidence, prior and prompt. It does not establish that calling Gemini improved ranking accuracy.

V5 used 181 API attempts, with 163 successful responses, 17 HTTP 503 responses and one rate-limit response. All cases finished without fallback. Reported tokens fell from 1,077,919 in V4 to 228,182 in V5. P50 wall time per Gemini incident was 4.91 seconds and P95 was 17.25 seconds, including waits within the successful invocation. Billing was not measured.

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
