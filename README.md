# AI SRE | Microservice incident investigation

When checkout slows down, several services can show higher latency at once. Which one should an engineer inspect first? This project ranks services from telemetry, asks Gemini to review ambiguous incidents and writes a report with measurements and a suggested diagnostic check.

## V6 investigation agent

The [V6 agent](flow.md#v6-investigation-agent) keeps V5's statistical ranking and fixed routing. On the 163 review cases, Gemini chooses read-only checks for the leader and a competing service. It sees their results, can request one more check, and can flag unresolved cases for a human. The diagnosis records the selected services, tool responses, competing hypotheses, recommendation and stopping decision. No model is trained.

V6 identified **702/735 services (95.51%)**, including **154/163 (94.48%)** on the Gemini route. V5 identified 699 services and its statistical ranking alone identified 703. The agent provides an inspectable investigation history. The experiment found no gain in first-choice accuracy over the statistical ranking.

With the dataset installed and `GEMINI_API_KEY` configured, run one live incident, continue the benchmark, check progress in a second terminal and verify the saved results offline.

```bash
python gemini_agent.py --v6 --gemini --case re3ob_adservice_f3_2 --calls 9
python gemini_agent.py --v6 --gemini --shuffle --limit 735 --calls 600
python compare_systems.py --progress
python compare_systems.py --v6
```

### Streamlit dashboard

With your virtual environment active, install dependencies and launch the [dashboard](dashboard.py) from the project root.

```bash
python -m pip install -r requirements.txt
python -m streamlit run dashboard.py --server.address 127.0.0.1
```

Open [the local dashboard](http://127.0.0.1:8501). The app reads saved evaluation files under `reports/investigation_v2/v6/` and requires no API key. If you already have the reports, you can skip the live commands above. The reports are excluded from Git.

Filter by suite, dataset, route, fault, outcome or service. **Overview** compares V6 with V5 and the statistical ranking. **Incidents** lets you select a row to inspect the measurements, model decisions and recommended check. **Observability** shows P50 and P95 latency for diagnoses, tool calls and API attempts, plus usage and failures. See [V6 evaluation](AGENT_RESULTS.md#v6-investigation-agent) for metric definitions and limitations.

## V5 investigation

[V5](flow.md#v5-investigation) checks for temporary memory spikes and missing CPU readings around the incident start, then compares latency growth across services. Gemini receives the statistical ranking and a side-by-side comparison of metrics, logs and traces. A single fresh decision per routed case produced **699/735 correct (95.10%)** overall and **151/163 (92.64%)** on the Gemini route. The statistical prior alone got 703 right. [V5 results](AGENT_RESULTS.md#v5-fresh-evaluation) include the corrections and regressions.

## V4 investigation

V4 gives Gemini comparable telemetry for each candidate, verifies the first diagnosis independently, and expands the evidence before resolving uncertain decisions. The statistical route follows V3. The fresh run got **641/735 correct (87.21%)** and **112/163 (68.71%)** on the Gemini route, up three cases from V3. See [the investigation flow](flow.md#v4-investigation).

## V3 investigation

[V3](flow.md#v3-investigation) reads raw telemetry, uses relative metric ranking on the local route and asks Gemini to investigate ambiguous incidents. A deterministic evidence rule can promote a queried alternative. V3 requires no training, saved votes or fitted calibration. The fresh run placed the correct service first in **638/735 incidents (86.80%)**, up 36 cases from V2. [Run details](AGENT_RESULTS.md#v3-evaluation) include request counts and limitations.

## Adaptive investigator (V2)

Start with [the V2 flow and commands](flow.md#adaptive-investigation-v2). Run `python compare_systems.py` after preparing and verifying the data to build offline scores and confidence estimates. Run `python gemini_agent.py` to write local reports. Only `--gemini` enables live requests. An unfinished Gemini review stays pending and resumes from the last saved round.

The [agent results](AGENT_RESULTS.md#all) compare complete systems on the same incidents.

## System comparison

[All](#all) / [RE1](#re1) / [RE2](#re2) / [RE3](#re3) / [Evaluation notes](AGENT_RESULTS.md)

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

## Reproduce the V1 investigation agent

V1 keeps local decisions for clear resource signals and metrics-only cases. On other cases Gemini chooses queries, receives their results and ranks services. All actions are recommendations for human review.

[Investigation flow and budgets](flow.md) · [Three-system evaluation](AGENT_RESULTS.md#original-benchmark-v1) · [Setup and download](#reproduce-the-benchmark)

After downloading the data, prepare the offline comparisons and local incident reports.

```bash
python prepare_cases.py
python verify_evidence.py
python gemini_agent.py --original
python compare_systems.py --original
```

To try one live investigation, set `GEMINI_API_KEY` in a local `.env` file or your environment. This sends aggregated observations to Gemini and normally uses two requests. The second command updates the comparison from saved reports.

```bash
python gemini_agent.py --original --gemini --case re3ob_adservice_f4_1
python compare_systems.py --original
```

Open `reports/investigation_v1/agent/149c53d5ed27.md` for the example. See [flow.md](flow.md#run-and-resume-locally) for the full batch and checkpoint instructions. Run `python -m unittest test_investigator` to check the tool loop offline.

## Metric baseline results

The [baseline report](ALL_DATASET_EVALUATION.md) covers Online Boutique, Sock Shop and Train Ticket in all nine [RCAEval](https://github.com/phamquiluan/RCAEval) datasets. The baseline identified all 120 CPU and 120 memory faults on the first guess. Network delay and packet loss accounted for 89 of its 143 misses.

The standalone run took 71 ms on average, with P50 of 42 ms and P95 of 170 ms. These timings cover metric reading and ranking.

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
```

- `reports/all_baseline_cases.jsonl` holds rankings, labels, timing and errors for each case.
- `reports/all_baseline_summary.json` holds overall, suite, dataset and fault scores.

The evaluator refreshes the summary automatically. To recalculate it from saved results alone, run `python evaluate_all_baseline.py --summary-only`.

### Dataset contents

Keep the original Parquet files under `data/rcaeval/`. To check the full download offline, run `python download_all_rcaeval.py --verify-only`. For the smaller 90-case experiment, use `python download_all_rcaeval.py --re2-ob`. Add `--verify-only` to check that subset locally. The full benchmark requires all nine datasets.

- `cases.parquet` / Catalog of 735 cases with application, service, fault, onset and telemetry availability. Labels are reserved for scoring.
- `inject_time.txt` / Incident start in Unix seconds for the before and after windows.
- `metrics.parquet` / Timestamped resource, latency, error and workload measurements.
- `logs.parquet` / Timestamped container messages and stack traces where available.
- `traces.parquet` / Request spans with IDs, parent links, durations and statuses where available.

RE1 has metrics only. Sock Shop lacks traces. The catalog indicates which files to expect for each case. Open [data_checker.ipynb](data_checker.ipynb) to inspect a sample. RCAEval supplies injected fault labels. Evaluating remediation advice would also require expert review or reference runbooks.

The evaluator resumes from the JSONL file and skips every recorded case, including errors. For a fresh run after changing the ranking code, rename the existing JSONL file first. The summary requires 735 distinct cases.

## Original single-call experiment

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

Use `python sre_flow.py --batch` for the 90-case offline run. Add `--gemini` to enable one request for each case without a successful review. Run `python compare_systems.py --re2-ob` to analyze saved predictions offline. Historical results remain in `reports/detailed_metrics.json`.
