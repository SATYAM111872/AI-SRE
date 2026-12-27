# AI SRE prototype

The current flow is a read-only incident investigator for downloaded RCAEval RE2-OB cases. It ranks likely root-cause services from before/after metric changes, adds bounded log and trace context, and writes an evidence-linked report. The Gemini review is optional.

## Run one case

Install the data-reading dependencies in the project environment:

```powershell
.\site\Scripts\python.exe -m pip install pandas pyarrow
```

Run a case:

```powershell
.\site\Scripts\python.exe sre_flow.py re2ob_checkoutservice_cpu_1
```

Add `--score` to reveal the benchmark answer **after** the report is written:

```powershell
.\site\Scripts\python.exe sre_flow.py re2ob_checkoutservice_cpu_1 --score
```

Reports are saved as Markdown and JSON under `reports/`. The incident ID in the report is opaque. The original case folder name and `cases.parquet` contain the answer and must not be sent to a future model.

To add one Gemini review request after the offline investigation:

```powershell
.\site\Scripts\python.exe sre_flow.py re2ob_checkoutservice_cpu_1 --gemini --score
```

The `.env` file may contain `GEMINI_API_KEY=first_key,second_key`; this prototype uses only the first key and does not automatically retry or rotate keys. It sends a short, blind evidence summary, limits the model output, and rejects references that were not supplied. You may select another accessible model with `--model MODEL_ID`.

## Current scope

This is the first metric-anomaly baseline described in [the flow design](extra/flow.md). Trace and log summaries provide context but do not yet influence ranking. The scan limits incident-period rows to keep memory and runtime bounded. Evidence checks currently ensure the report cites values computed from local files; full claim-by-claim verification and dependency-aware reasoning are later stages.

The Gemini step currently reviews the baseline result once. A future model-backed investigator can make iterative read-only queries and compare itself against this baseline. Keep keys in an environment variable or local secret store, never in source code or reports.

## Evaluate the 90-case set

`python evaluate_re2_ob.py` runs the local baseline. Add `--gemini` to request one Gemini review for each case. Results are checkpointed in `reports/`, so rerunning skips successful reviews. `python analyze_evaluation.py` recalculates detailed metrics from the saved results without making API calls. See [EVALUATION.md](EVALUATION.md) for the completed 90-case comparison and its limits.

## Full RCAEval benchmark

`python download_all_rcaeval.py` downloads all 735 cases. Once downloaded, `python evaluate_all_baseline.py` runs the metric-only baseline without an API key, and `python summarize_all_baseline.py` produces the suite, dataset, and fault-type breakdown. See [ALL_DATASET_EVALUATION.md](ALL_DATASET_EVALUATION.md) for the completed results. This metric-only run does not scan logs or traces, so its runtime differs from the full RE2-OB investigation flow above.
