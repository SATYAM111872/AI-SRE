# AI SRE | Microservice incident investigation

When checkout slows down, several services can show higher latency at once. Which one should an engineer inspect first? This project ranks likely causes, lets a Gemini agent choose read-only telemetry queries on ambiguous incidents, and writes a report with measurements and a suggested diagnostic check.

The hybrid agent identified the faulty service first in **599 of 735 incidents (81.50%)**. The strongest improvement was on RE3 code faults, where it identified **48 of 90** services compared with **39 of 90** for the statistical baseline.

| System | Accuracy@1 | Accuracy@3 | MRR@5 | P95 time |
| --- | ---: | ---: | ---: | ---: |
| Metric baseline | 80.54% | 92.93% | 0.8697 | 0.22 s |
| Fixed multi-source ranker | 77.82% | 93.88% | 0.8604 | 1.08 s |
| Hybrid agent | 81.50% | 94.01% | 0.8812 | 9.92 s |

The hybrid policy kept 572 local decisions, accepted 119 Gemini investigations and fell back to the baseline on 44 incidents. It corrected 19 errors and introduced 12. The paired 95% bootstrap interval for the overall change spans −0.95 to +2.85 percentage points. The observed gain is small and may vary on new incidents.

The scores measure service identification. On 405 resource incidents, the agent matched both the service and primary fault indicator on only 144. The indicator is a hypothesis for an engineer to check. The [results](AGENT_RESULTS.md) include the evidence replay, confidence breakdown and timing limits.

## Investigation agent

The experiment compares the metric baseline, a fixed ranker that also scores logs and traces, and a hybrid agent. The agent keeps local decisions for clear resource signals and metrics-only cases. On other cases Gemini chooses queries, receives their results and ranks services. A failed review falls back to the baseline. All actions are recommendations for human review.

[Investigation flow and budgets](flow.md) · [Three-system evaluation](AGENT_RESULTS.md) · [Setup and download](#reproduce-the-benchmark)

After downloading the data, prepare the offline comparisons and local incident reports.

```bash
python prepare_cases.py
python verify_evidence.py
python gemini_agent.py
python compare_systems.py
```

To try one live investigation, set `GEMINI_API_KEY` in a local `.env` file or your environment. This sends aggregated observations to Gemini and normally uses two requests. The second command updates the comparison from saved reports.

```bash
python gemini_agent.py --gemini --case re3ob_adservice_f4_1
python compare_systems.py
```

Open `reports/investigation_v1/agent/149c53d5ed27.md` for the example. See [flow.md](flow.md#run-and-resume-locally) for the full batch and checkpoint instructions. Run `python -m unittest test_investigator` to check the tool loop offline.

## Metric baseline results

The evaluation covers all nine [RCAEval](https://github.com/phamquiluan/RCAEval) datasets across Online Boutique, Sock Shop, and Train Ticket. All 735 cases completed without processing errors. The same ranking algorithm used metrics alone for every case.

| Suite | Cases | Accuracy@1 | Accuracy@2 | Accuracy@3 | Accuracy@5 | MRR@5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| RE1 | 375 | 84.80% | 92.00% | 96.00% | 99.73% | 0.9056 |
| RE2 | 270 | 87.04% | 93.33% | 96.67% | 99.26% | 0.9187 |
| RE3 | 90 | 43.33% | 58.89% | 68.89% | 81.11% | 0.5733 |
| **Overall** | **735** | **80.54%** | **88.44%** | **92.93%** | **97.28%** | **0.8697** |

**Accuracy@k** measures how often the service with the injected fault appears among the first *k* candidates. **MRR@5** averages the reciprocal of its rank, assigning zero when it falls outside the top five. Overall scores give each incident equal weight.

In the original standalone run, reading metrics and ranking services took **71 ms on average** and **170 ms at the 95th percentile**. The comparison above times a separate run of the same ranker during shared feature preparation. Both baseline timings exclude downloads, log and trace scans, and Gemini requests.

### Where the baseline struggles

The baseline identified all 120 CPU faults and all 120 memory faults on the first guess. It was less reliable for network delay (77/120) and packet loss (74/120). Together, those two fault types account for **89 of the 143 first-choice errors**.

RE3 contains code faults. The correct service ranked first in just 39 of 90 cases and fell outside the top five in 17. A reviewer restricted to the top five would miss those 17 cases even if it always chose correctly from the list.

See the [full evaluation](ALL_DATASET_EVALUATION.md) for results by application and fault type.

## How the ranking works

1. Split each metric into two windows using RCAEval's known fault injection time. Require at least five valid readings in each window.
2. Compare the incident median with the earlier median. Keep increases in CPU, memory, disk I/O, sockets, workload, errors, and median or p90 latency.
3. Divide each increase by the largest of the earlier standard deviation, 10% of the absolute earlier median, and `1e-9`. Cap each metric's score at 10.
4. Sum each service's three highest scores and sort services from highest to lowest. The evaluator then compares the ranking with the labeled service.

The scores measure unusual changes. A service waiting on a slow dependency can also score highly. The benchmark supplies the start time, so these results measure service identification given a known incident window. They do not measure incident detection or the correctness of proposed fixes.

## Reproduce the benchmark

From the repository root, create a Python environment. The recorded run used Python 3.11. The following commands use Git Bash on Windows.

```bash
python -m venv site
source site/Scripts/activate
python -m pip install -r requirements.txt
```

On macOS or Linux, activate with `source site/bin/activate`. In Windows PowerShell, use `.\site\Scripts\Activate.ps1`.

Download the [RCAEval Parquet files](https://huggingface.co/datasets/phamquiluan/RCAEval) into `data/rcaeval/` (about 3.44 GB), then run the evaluation and summary offline.

```bash
python download_all_rcaeval.py
python evaluate_all_baseline.py
python summarize_all_baseline.py
```

| Output | Contents |
| --- | --- |
| `reports/all_baseline_cases.jsonl` | One record per case with up to ten ranked services, the true service and its rank, elapsed time, and any processing error |
| `reports/all_baseline_summary.json` | Overall scores, breakdowns by suite, dataset, and fault type, and a list of errors |

The evaluator resumes from the JSONL file and skips every recorded case, including errors. For a fresh run after changing the ranking code, rename the existing JSONL file first. The summary requires 735 distinct cases.

## Original single-case experiment

The [single-case CLI](sre_flow.py) supports RE2-OB cases. It adds log and trace summaries to the metric ranking and saves a Markdown report and a JSON report under `reports/`. Use `--score` to print the benchmark answer after the report is written.

```bash
python sre_flow.py re2ob_checkoutservice_cpu_1 --score
```

In this example, the median `checkoutservice_cpu` reading rose from 0.418 to 19.993. Checkout ranked first. Open [data_checker.ipynb](data_checker.ipynb) to inspect the measurements, log messages, and trace spans behind the report.

### Optional Gemini review

Set `GEMINI_API_KEY` in your environment or a local `.env` file, then run the same case with `--gemini`.

```bash
python sre_flow.py re2ob_checkoutservice_cpu_1 --gemini --score
```

This sends one request to Gemini with the ranked candidates, selected metric changes, and summaries of logs and traces. Gemini chooses one candidate and cites the supplied evidence. The script checks that the references exist. It does not verify every claim in the explanation.

In a separate **90-case RE2-OB experiment**, Gemini 3.5 Flash Lite chose the correct service in **79/90 cases (87.78%)**. The local baseline got **78/90 (86.67%)**. The two agreed on 89 cases. Gemini corrected one error, and the experiment did not establish a broader accuracy gain.
