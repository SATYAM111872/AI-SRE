# Incident investigation flow

The system takes an incident start time and service telemetry, ranks likely causes, and produces a report an engineer can check. It runs on the 735 downloaded RCAEval incidents. The evaluator knows the label. The statistical rankers and Gemini receive only observations.

[Results by suite, dataset and fault](AGENT_RESULTS.md) · [Original baseline](ALL_DATASET_EVALUATION.md) · [Setup](README.md)

## What happens to one incident

```mermaid
flowchart TD
  A[Load incident and start time] --> B[Compare metrics across onset]
  B --> C[Rank services by metric changes]
  A --> D[Count log patterns and summarize spans when available]
  C --> E[Combine metric, log and trace scores]
  D --> E
  C --> F{Additional telemetry and ambiguous signals?}
  D --> F
  F -- No --> G[Keep the metric ranking]
  F -- Yes --> H[Gemini selects up to three queries]
  H --> I[Read local telemetry for selected services]
  I --> J[Gemini ranks candidates and cites evidence]
  J --> K{Valid IDs and distinct services?}
  K -- Yes --> L[Append remaining multi-source candidates]
  K -- No --> G
  G --> M[Check observations against raw files]
  L --> M
  M --> N[Write incident report]
  C --> O[Compare frozen predictions with labels]
  E --> O
  N --> O
```

### Three systems in the comparison

| System | Decision | What the score measures |
| --- | --- | --- |
| Metric baseline | Sum each service's three largest positive metric changes | How reliably metrics identify the injected service |
| Multi-source ranker | Add the strongest log signal and strongest trace signal per service | Whether fixed weights help across applications |
| Hybrid agent | Keep clear local decisions and ask Gemini to investigate ambiguous cases with additional telemetry | Accuracy and cost of the complete routing policy, including fallbacks |

The batch prepares each case once. The three systems share the same incident boundary and metric observations. The benchmark supplies the onset timestamp. The project evaluates diagnosis after an alert, leaving alert detection and production remediation outside the experiment.

### 1. Prepare evidence

[prepare_cases.py](prepare_cases.py) checks the catalog, available files and injection time. It saves derived data under an opaque ID. [telemetry.py](telemetry.py) creates evidence records with IDs local to each incident.

- **Metrics** use the original [statistical method](sre_flow.py). For at least five readings on each side, divide the median increase by the largest of the earlier standard deviation, 10% of the absolute earlier median, and 1e-9. Positive scores are capped at 10. The ranker sums up to three per service.
- **Logs** compare the share of lines matching exception, timeout and error patterns before and after onset. A match is a clue. Routine messages can contain these words. For a positive rate change d, the weight is `min(10, log2(1 + 1000*d) * min(1, incident_hits/4))`. A missing baseline gives zero weight.
- **Traces** compare p95 duration in source units and the proportion of spans with a recorded status other than 0 or 200. Duration weight is `min(6, 2*log2(after_p95/before_p95))` for increases from a positive value. Status uses the log weighting rule. Unknown status is included in the row denominator and never counted as a failure. Status conventions vary between services.
- **Missing sources** contribute no score. All 375 RE1 cases have metrics only. Sock Shop has no traces. One RE2 Train Ticket case has no logs. Both additional sources are available for RE3 Online Boutique and Train Ticket.

The evaluator uses the catalog label only for scoring. The model sees service identifiers, metric values, counts and limited query results. The model receives no folder name, catalog row, raw message text, user identifier, or root cause file.

### 2. Decide when to investigate

[investigator.py](investigator.py) retains the metric ranking when only metrics exist. It also stays local if the largest individual change is a CPU, memory, disk I/O or socket signal scoring at least 6 for the first-ranked service. This heuristic uses observed telemetry. It does not look up the suite or fault type.

On this snapshot 572 incidents take the local route. The remaining 163 qualify for Gemini, including 82 of the 90 RE3 incidents. The comparison includes all routes and also reports a matched comparison on completed Gemini investigations. The RE1 numbers reflect local decisions.

### 3. Select and execute tools

[gemini_agent.py](gemini_agent.py) sends the top five metric candidates and an evidence menu containing up to seven metric services, five log services and five trace services. Each source includes the strongest observed increase per selected service. Log or trace evidence can introduce a candidate outside the original five.

Gemini requests one to three read-only queries by tool name and evidence ID. The application resolves IDs to services and executes the queries on local Parquet files. The model has no shell or general filesystem access.

| Tool | Local query | Returned evidence |
| --- | --- | --- |
| `window` | Compare the minute before onset with the next two minutes | Service metric medians for three consecutive windows |
| `errors` | Filter incident logs for a selected service | Counts by diagnostic pattern and explicit mentions of other service names |
| `calls` | Join spans on trace ID and parent span ID in the first 90 seconds | Up to four common cross-service edges with counts and median duration |

The second request receives the observations and query outputs. Gemini returns ordered evidence IDs, a cited query and qualitative confidence. The validator rejects unknown IDs, repeated services and missing query citations. The policy appends unused multi-source candidates to complete a list of up to five. The resulting Accuracy@3 and MRR@5 describe this hybrid list. There is one round of tool selection and one decision.

### 4. Verify and report

[verify_evidence.py](verify_evidence.py) recomputes the numerical observations from local files before publication. The application builds factual sentences from these records. The primary indicator selects a fault hypothesis and a diagnostic action for human review. Confidence is qualitative and uncalibrated. The report never executes an action.

For example, in incident `149c53d5ed27` the agent queried adservice errors, frontend calls and the adservice metric window. Exception matches rose from 0 of 2,153 log lines to 3,482 of 7,430. The error tool found 1,741 mentions matching the null reference pattern. These counts justify inspecting exception stacks in adservice. They do not establish which line of code was defective.

In incident `4ab015b27175` the agent changed a correct emailservice diagnosis to checkoutservice with high confidence. Checkout had 124 matching error lines out of 385 and 126 nonzero statuses across 1,861 spans. Those observations were accurate. They showed where a failure surfaced, while the benchmark identified emailservice as the origin. The four most common observed edges omitted the email dependency. This is one reason a human should review high-confidence diagnoses too.

Both examples can be opened locally under `reports/investigation_v1/agent/` using the incident ID and the `.md` extension.

A failed API call or rejected decision keeps the metric ranking and records a fallback. A failed local evidence check stops publication. An empty trace query can reflect incomplete instrumentation.

## Run and resume locally

After [installing dependencies and downloading RCAEval](README.md#reproduce-the-benchmark), run from the repository root with the virtual environment active.

```bash
python prepare_cases.py
python verify_evidence.py
python gemini_agent.py
python compare_systems.py
```

This offline sequence calculates both rankers and writes the agent's local decisions. The summary shows partial coverage until the live cases finish. For a single incident, pass the same `--case re3ob_adservice_f4_1` to the first three commands. The comparison expects all 735 prepared cases.

For live investigations set `GEMINI_API_KEY` in the environment or ignored `.env`. A comma-separated list supports explicit selection with `--slot 1`, `--slot 2` or `--slot 3`. A run uses one slot. Start with a single new investigation, then continue the remaining cases.

```bash
python gemini_agent.py --gemini --limit 1
python gemini_agent.py --gemini
python compare_systems.py
```

- Run one worker at a time. Repeating the commands reuses saved evidence, audits, plans and completed reports. A saved plan lets the agent resume at the decision step. An interrupted request without a saved response can be repeated and counts against the budget.
- Use `--retry` with `--gemini` only to revisit fallbacks. A run pauses on authentication or rate-limit errors, repeated service outages, or exhaustion of the 350-attempt ledger budget. Each live case normally needs two requests. Each request has a 25-second socket timeout, a 12,000-character context limit and a 400-token output cap. Default spacing between request starts is six seconds. The isolated transport worker adds a 28-second wall-clock deadline. The first RE3 run used only the socket timeout.
- Use `--suite RE2 --shuffle --limit 10` with `--gemini` to investigate up to ten new routed RE2 cases in deterministic opaque-ID order. Use `python gemini_agent.py --close-budget` to record any remaining cases as explicit budget fallbacks without API calls.
- Preserve `reports/investigation_v1/` to resume. Archive the whole directory before changing the data, routing thresholds or scoring algorithm for a fresh experiment. The files belong to one experiment and include its request ledger.

## Metrics and interpretation

[compare_systems.py](compare_systems.py) joins the frozen rankings to the hidden service labels. It writes [AGENT_RESULTS.md](AGENT_RESULTS.md) and local files under `reports/investigation_v1/`.

| File or folder | Contents |
| --- | --- |
| `agent/<id>.md` and `.json` | Human and machine-readable reports |
| `features/`, `plans/`, `audit/` | Observations, query results and replay checks |
| `requests.jsonl` | Attempt IDs, status, timing and reported token counts |
| `comparisons.csv` | Per-case predictions, labels, evidence checks, routing and usage |
| `human_review.csv` | Review worksheet with one row per system and case, excluding ground truth |
| `metrics.json` | Overall, suite, dataset, fault, service, confidence and mode breakdowns |

Accuracy@k scores the labeled service in the first k positions. MRR@5 gives reciprocal rank within the first five and zero otherwise. Missing candidates count as misses. Fault breakdowns group service identification by injected fault type. They do not measure exact fault-type prediction.

Fact accuracy counts replayed primary observations that match raw values. The unsupported observation rate is its complement. Evidence on the labeled service measures relevance to the benchmark answer. Neither verifies a causal explanation. A semantic hallucination rate would require independent judgments about the hypotheses and actions.

For a manual review, inspect the hypothesis in each worksheet row against the source observations before looking at the labels. Record `supported` when evidence substantiates the proposed mechanism, `unsupported` for a contradiction or a claim without support, and `unclear` for competing explanations that the available telemetry cannot resolve. Put the supporting record IDs in `notes`. Rerun `python compare_systems.py`. The unsupported hypothesis rate uses only supported and unsupported rows as the denominator. Unreviewed and unclear rows are reported separately.

The joint service and indicator check covers resource faults. It compares CPU, memory, disk I/O, and socket indicators with the matching fault labels. A capped metric score can create ties, resolved in original column order for the statistical method. Reports list these ties because an arbitrary column order provides weak evidence for the mechanism.

Latency includes the shared offline extraction time for each method plus live investigation time where applicable. The comparison replays each accepted tool result locally and excludes this replay from diagnosis time. The ledger includes failed attempts. Missing usage is reported explicitly. For an estimate using your own USD prices per million tokens, pass `--rates INPUT OUTPUT` to the comparison. The estimate treats non-input tokens as output. Billing records are the source of actual cost.

The results are exploratory. The thresholds and queries were designed after examining this benchmark, and the same services appear in repeated incidents. A stronger generalization test needs a held-out application or a new set of incidents.

## Run notes

The recorded experiment started with RE3. The first pilot decision returned an unknown citation. The runner reused its saved queries and retried the decision with a schema constrained to the IDs presented. After the two pilot cases the instructions omitted example IDs to avoid suggesting particular candidates. The other runs retained the same scoring and routing rules.

Requests were spaced by 3.5 to 6 seconds. The first key reached a rate limit. The remaining work used the other configured slots in separate batches, with no automatic rotation. The RE2 run processed routed cases in opaque-ID order. Repeated services, missing references and service failures produced explicit fallback reports. The resource tie warning was added after scoring without changing the predictions.

The paired uncertainty check samples repeated incidents as a group whenever dataset, service and fault match. The 95% interval describes sensitivity to resampling these groups within applications. It cannot account for a different model version, a fresh set of production incidents or overfitting to this benchmark.
