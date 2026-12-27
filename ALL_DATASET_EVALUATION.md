# RCAEval: metric-only baseline across all datasets

All 735 RCAEval cases were downloaded to `data/rcaeval/` and verified against `cases.parquet`. The downloaded Parquet files total about 3.44 GB. This evaluation uses the same metric-only ranker for every case: compare median values before and after the fault timestamp, score positive changes relative to normal variation, and rank services by their three strongest metric changes. It makes **zero model API calls** and does not use logs or traces.

## Overall

| Metric | Result |
| --- | ---: |
| Cases processed | 735/735; no processing errors |
| Accuracy@1 | 80.54% (592/735) |
| Accuracy@2 | 88.44% |
| Accuracy@3 | 92.93% |
| Accuracy@5 | 97.28% |
| MRR@5 | 0.8697 |
| Mean metric-ranking runtime | 0.071 s per case |
| P95 metric-ranking runtime | 0.170 s per case |

## By dataset

| Dataset | Cases | Accuracy@1 | Accuracy@3 | Accuracy@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: |
| RE1-OB | 125 | 80.00% | 96.00% | 100.00% | 0.8804 |
| RE1-SS | 125 | 92.00% | 100.00% | 100.00% | 0.9573 |
| RE1-TT | 125 | 82.40% | 92.00% | 99.20% | 0.8791 |
| RE2-OB | 90 | 86.67% | 98.89% | 100.00% | 0.9269 |
| RE2-SS | 90 | 87.78% | 97.78% | 98.89% | 0.9250 |
| RE2-TT | 90 | 86.67% | 93.33% | 98.89% | 0.9043 |
| RE3-OB | 30 | 50.00% | 66.67% | 76.67% | 0.5828 |
| RE3-SS | 30 | 36.67% | 70.00% | 83.33% | 0.5556 |
| RE3-TT | 30 | 43.33% | 70.00% | 83.33% | 0.5817 |

By suite, Accuracy@1 is **84.80% on RE1**, **87.04% on RE2**, and **43.33% on RE3**. RE3's code-level faults are much harder for a method that sees only aggregate metric changes. The RE2-OB Accuracy@1 here matches the prior 90-case evaluation.

## Fault types that expose the gap

| Fault | Cases | Accuracy@1 |
| --- | ---: | ---: |
| CPU | 120 | 100.00% |
| Memory | 120 | 100.00% |
| Disk | 120 | 98.33% |
| Socket | 45 | 97.78% |
| Network delay | 120 | 64.17% |
| Network loss | 120 | 61.67% |
| RE3 F1 | 26 | 57.69% |
| RE3 F2 | 13 | 76.92% |
| RE3 F3 | 26 | 11.54% |
| RE3 F4 | 19 | 26.32% |
| RE3 F5 | 6 | 100.00% |

## Interpretation and limits

- RE1 is metrics only; RE2 and RE3 may also contain logs and traces, but this baseline intentionally ignores them. RE3 F3 and F4 are strong candidates for a retrieval-based or agentic investigation that reads log and trace evidence.
- The ranker uses the benchmark's fault-injection timestamp to divide normal and faulty windows. This is appropriate for this controlled comparison, but a live system would need to estimate the incident start from an alert or telemetry.
- The timing figures measure **metric reading and ranking only** on this computer. They are not comparable to the earlier RE2-OB end-to-end timings that also scanned logs and traces and optionally called Gemini.
- RCAEval case folder names and `cases.parquet` encode the answer. The ranking function reads metric values and the timestamp; ground truth is used only to score its output. The evaluation does not establish that remediation recommendations are correct.

Machine-readable results: `reports/all_baseline_cases.jsonl` and `reports/all_baseline_summary.json`. Recalculate with `python summarize_all_baseline.py`; rerun the ranker with `python evaluate_all_baseline.py`. Both commands are offline after downloading the data.
