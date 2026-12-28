# RCAEval investigation results

Baseline uses metric changes. Multi adds log and trace scores. Agent routes ambiguous incidents with additional telemetry to Gemini and retains local decisions elsewhere.

| System | Cases | Correct | Acc@1 | Acc@3 | Acc@5 | MRR@5 | Mean (s) | P95 (s) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| baseline | 735 | 592 | 80.54% | 92.93% | 97.28% | 0.8697 | 0.087 | 0.221 |
| multi | 735 | 572 | 77.82% | 93.88% | 98.64% | 0.8604 | 0.242 | 1.083 |
| agent | 735 | 599 | 81.50% | 94.01% | 98.50% | 0.8812 | 2.331 | 9.922 |

Accuracy@k counts a hit in the first k services. MRR@5 averages reciprocal rank with zero for a miss. Each case has equal weight. [Method and limits](flow.md)

Agent coverage is 735/735. Recorded modes are 572 local, 119 gemini, 44 fallback.

On 735 matched incidents, agent corrected 19 baseline errors and changed 12 correct answers to wrong ones.

On 735 matched incidents, multi corrected 5 baseline errors and changed 25 correct answers to wrong ones.

On the 90 matched RE3 code faults the agent corrected 14 baseline errors and introduced 5 errors.

| Suite | Service and fault groups | Agent minus baseline @1 | 95% bootstrap interval |
| --- | --- | --- | --- |
| overall | 192 | +0.95 pp | -0.95 to +2.85 pp |
| RE1 | 75 | +0.00 pp | +0.00 to +0.00 pp |
| RE2 | 90 | -0.74 pp | -3.70 to +2.22 pp |
| RE3 | 27 | +10.00 pp | -2.22 to +22.73 pp |

Changes are in percentage points. The paired bootstrap resamples groups of repeated service and fault combinations within each dataset 5,000 times with seed 42. These exploratory intervals reflect case mix and exclude model variation across runs.

## Cases with a completed Gemini investigation

On the same 119 cases, first-choice accuracy was 49.58% for baseline, 42.02% for multi, 55.46% for agent. This subset is selected by the routing rule and successful completion.

## By suite

| Suite | Cases | baseline @1 / @3 / MRR@5 | multi @1 / @3 / MRR@5 | agent @1 / @3 / MRR@5 |
| --- | --- | --- | --- | --- |
| RE1 | 375 | 84.8% / 96.0% / 0.906 | 84.8% / 96.0% / 0.906 | 84.8% / 96.0% / 0.906 |
| RE2 | 270 | 87.0% / 96.7% / 0.919 | 80.7% / 96.7% / 0.886 | 86.3% / 97.0% / 0.916 |
| RE3 | 90 | 43.3% / 68.9% / 0.573 | 40.0% / 76.7% / 0.594 | 53.3% / 76.7% / 0.676 |

## By dataset

| Dataset | Cases | baseline @1 / @3 / MRR@5 | multi @1 / @3 / MRR@5 | agent @1 / @3 / MRR@5 |
| --- | --- | --- | --- | --- |
| RE1-OB | 125 | 80.0% / 96.0% / 0.880 | 80.0% / 96.0% / 0.880 | 80.0% / 96.0% / 0.880 |
| RE1-SS | 125 | 92.0% / 100.0% / 0.957 | 92.0% / 100.0% / 0.957 | 92.0% / 100.0% / 0.957 |
| RE1-TT | 125 | 82.4% / 92.0% / 0.879 | 82.4% / 92.0% / 0.879 | 82.4% / 92.0% / 0.879 |
| RE2-OB | 90 | 86.7% / 98.9% / 0.927 | 73.3% / 96.7% / 0.845 | 87.8% / 98.9% / 0.932 |
| RE2-SS | 90 | 87.8% / 97.8% / 0.925 | 85.6% / 98.9% / 0.918 | 85.6% / 98.9% / 0.916 |
| RE2-TT | 90 | 86.7% / 93.3% / 0.904 | 83.3% / 94.4% / 0.896 | 85.6% / 93.3% / 0.899 |
| RE3-OB | 30 | 50.0% / 66.7% / 0.583 | 40.0% / 76.7% / 0.603 | 60.0% / 80.0% / 0.737 |
| RE3-SS | 30 | 36.7% / 70.0% / 0.556 | 43.3% / 96.7% / 0.686 | 50.0% / 76.7% / 0.647 |
| RE3-TT | 30 | 43.3% / 70.0% / 0.582 | 36.7% / 56.7% / 0.492 | 50.0% / 73.3% / 0.643 |

## By fault

| Fault | Cases | baseline @1 / @3 / MRR@5 | multi @1 / @3 / MRR@5 | agent @1 / @3 / MRR@5 |
| --- | --- | --- | --- | --- |
| cpu | 120 | 100.0% / 100.0% / 1.000 | 98.3% / 100.0% / 0.992 | 100.0% / 100.0% / 1.000 |
| delay | 120 | 64.2% / 91.7% / 0.780 | 61.7% / 90.0% / 0.760 | 61.7% / 90.8% / 0.761 |
| disk | 120 | 98.3% / 99.2% / 0.986 | 99.2% / 100.0% / 0.994 | 99.2% / 99.2% / 0.994 |
| f1 | 26 | 57.7% / 76.9% / 0.679 | 57.7% / 84.6% / 0.727 | 73.1% / 88.5% / 0.835 |
| f2 | 13 | 76.9% / 76.9% / 0.804 | 76.9% / 92.3% / 0.840 | 84.6% / 100.0% / 0.923 |
| f3 | 26 | 11.5% / 61.5% / 0.370 | 7.7% / 61.5% / 0.355 | 23.1% / 57.7% / 0.453 |
| f4 | 19 | 26.3% / 52.6% / 0.414 | 15.8% / 68.4% / 0.442 | 36.8% / 63.2% / 0.518 |
| f5 | 6 | 100.0% / 100.0% / 1.000 | 100.0% / 100.0% / 1.000 | 83.3% / 100.0% / 0.917 |
| loss | 120 | 61.7% / 89.2% / 0.760 | 55.8% / 90.0% / 0.733 | 60.8% / 90.8% / 0.761 |
| mem | 120 | 100.0% / 100.0% / 1.000 | 95.0% / 100.0% / 0.975 | 100.0% / 100.0% / 1.000 |
| socket | 45 | 97.8% / 100.0% / 0.989 | 97.8% / 100.0% / 0.989 | 100.0% / 100.0% / 1.000 |

## Classification and latency

| System | Macro precision | Macro recall | Macro F1 | Acc@2 | Median (s) | Max (s) |
| --- | --- | --- | --- | --- | --- | --- |
| baseline | 0.911 | 0.813 | 0.844 | 88.44% | 0.053 | 0.253 |
| multi | 0.914 | 0.782 | 0.825 | 88.57% | 0.147 | 1.543 |
| agent | 0.910 | 0.817 | 0.848 | 90.07% | 0.155 | 96.881 |

Macro averages give equal weight to each service present as a ground truth label. Predictions outside that set count as misses.

## Agent routing

- fallback processed 44 incidents at 70.45% Accuracy@1 with 73 API attempts and 86 executed queries.
- gemini processed 119 incidents at 55.46% Accuracy@1 with 239 API attempts and 339 executed queries.
- local processed 572 incidents at 87.76% Accuracy@1 with 0 API attempts and 0 executed queries.

Queries by tool — errors (181), calls (87), window (157)

Replaying all 339 tool results in accepted agent reports reproduced their values. The query counts also include saved plans for rejected decisions.

Fallback reasons — Duplicate service (14), connection error (8), HTTP 503 (21), HTTP 429 (1)

| Gemini confidence | Cases | Correct | Accuracy@1 |
| --- | --- | --- | --- |
| high | 76 | 48 | 63.2% |
| low | 2 | 0 | 0.0% |
| medium | 41 | 18 | 43.9% |

Confidence is an ordinal model judgment. Review the observed accuracy before trusting it.

## Evidence and usage

- baseline had 2121/2121 primary observations match the source files. 80.58% of those observations concerned the labeled service.
- multi had 2138/2138 primary observations match the source files. 77.50% of those observations concerned the labeled service.
- agent had 2128/2128 primary observations match the source files. 81.44% of those observations concerned the labeled service.

For CPU, memory, disk and socket faults the primary indicator can be compared directly with the injection. Both the top service and the indicator had to match.

- baseline matched both in 144/405 resource cases. The primary signal tied with another in 288 cases.
- multi matched both in 142/405 resource cases. The primary signal tied with another in 290 cases.
- agent matched both in 144/405 resource cases. The primary signal tied with another in 288 cases.

### Independent review of fault hypotheses

- agent had 0 resolved reviews out of 735. The unsupported hypothesis rate is unmeasured.
- baseline had 0 resolved reviews out of 735. The unsupported hypothesis rate is unmeasured.
- multi had 0 resolved reviews out of 735. The unsupported hypothesis rate is unmeasured.

A matching value can still support a wrong diagnosis. These checks cover numeric evidence in the top service's evidence list. A semantic hallucination rate requires independent review of the hypotheses and suggested actions.

Gemini used 312 request attempts and 281,954 reported tokens (266,719 input and 15,235 candidate output). Usage was unavailable for 30 requests. Offline model cost is $0. Actual Gemini charges are unavailable. With fully free requests the marginal API cost is $0 per incident.

Timings include local feature extraction. Completed Gemini decisions include tool time and pacing waits. Fallback timing uses recorded API durations plus local extraction, excluding backoff, pacing and tool time. Offline verification and earlier failed attempts on successful retries are excluded. This is an exploratory benchmark with known incident start times.

Across 735 investigations, the hybrid policy averaged 0.424 API attempts and 383.6 reported tokens per incident.

API outcomes — 200 (282), connection_error (2), 503 (21), 429 (1), deadline (6)

Reproduce the measurements with the [local run instructions](flow.md#run-and-resume-locally). The detailed breakdown and predictions are saved in `reports/investigation_v1/metrics.json` and `reports/investigation_v1/comparisons.csv`.
