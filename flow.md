# Incident investigation flow

The system takes an incident start time and service telemetry, ranks likely causes, and produces a report an engineer can check. It runs on the 735 downloaded RCAEval incidents. The evaluator knows the label. The statistical rankers and Gemini receive only observations.

[Results by suite](AGENT_RESULTS.md) · [Original baseline](ALL_DATASET_EVALUATION.md) · [Setup](README.md)

## System comparison

[All](#all) / [RE1](#re1) / [RE2](#re2) / [RE3](#re3) / [Evaluation notes](AGENT_RESULTS.md)

Each version includes all decisions it makes for the same incidents. A pending row shows that some investigations still need to finish.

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

V6 uses V5's routing and metric ranking as a fixed starting point. The application controls the available tools and the call budget. Gemini chooses which measurements to inspect, which alternative to test, and whether the investigation should continue.

```mermaid
flowchart TD
    A[Read telemetry and supplied incident time] --> B[Freeze route and compute V5 ranking]
    B --> C{Review needed?}
    C -->|No| D[Return local top five]
    C -->|Yes| E[Gemini proposes two hypotheses and selects two tools]
    E --> F[Execute the selected read-only queries]
    F --> G[Gemini cites two services and selects a next step]
    G -->|One more test| H[Execute an unused tool and obtain final decision]
    H --> I{Stopping decision}
    G -->|Stop| I
    I -->|Conclude| J[Record diagnosis]
    I -->|Human review| K[Flag provisional diagnosis]
    D --> L[Verify observations and save report]
    J --> L
    K --> L
    L --> M[Compare frozen predictions with labels]
```

1. **Select.** The prompt contains service names, metric profiles, the statistical top five and a finite menu of service and tool pairs. The model selects a check for the statistical leader and another for a different service. It proposes a possible mechanism for each. It receives no raw log messages, operation names, file paths or labels.
2. **Inspect.** Read only the requested tool outputs into the conversation. `window` returns medians from the minute before onset and the following two minutes. `errors` compares 180 seconds per side, including category counts, peer mentions and normalized pattern identifiers. `calls` uses 90 seconds per side and up to four directed links, including counts, p95 duration, known statuses and operation summaries. An empty observation is inconclusive. The initial extraction still computes broad summaries across available sources.
3. **Decide.** Gemini ranks two different inspected services by citing their query IDs. It estimates the probability of its first choice and explains its interpretation. It may conclude, request human review, or choose an unused query. In the last case it receives the extra result and makes one final decision. A flag for human review retains a scored provisional prediction. No remediation runs.
4. **Publish.** The model determines the first two positions, and the prior fills remaining positions through five without duplicates. Reports distinguish the model's proposed mechanism from the application's measurement-based action. The published confidence label is qualitative. Only the model's numeric estimate is used for calibration metrics.
5. **Recover.** Each stage is saved under a digest of the model and complete request. A failed stage stays pending. Resume with the same command to reuse matching stages. Each attempt is recorded even if it fails. A completed report is skipped. Use a separate archived run directory before a fresh experiment that changes the policy.

### Observability and replay

The V6 run directory is `reports/investigation_v2/v6/`. The single-case pilot and the batch use the same checkpoints.

- `agent/` contains the incident JSON and Markdown. `rounds/` stores validated replies and request digests. `pending/` records failures and their resolution.
- `requests.jsonl` records timestamps, key slot numbers, incident IDs, stage, status, duration, cooldown and available token usage. Credentials stay local.
- `python compare_systems.py --progress` reads completed reports and the request ledger without calling Gemini. A running score covers only completed cases.
- `python compare_systems.py --v6` reconstructs the route, candidate order and tool results from raw files. It reuses the saved responses with network calls disabled and fails on a digest, evidence or ranking discrepancy. It writes `metrics.json`, `cases.csv`, `tools.csv`, `confusion.csv` and a persistent `human_review.csv`.
- Start the [Streamlit dashboard](README.md#streamlit-dashboard) with `python -m streamlit run dashboard.py --server.address 127.0.0.1`. The sidebar filters the scores, incident list and tool usage. P50 is the median and P95 is the 95th percentile. Both use the individual measurements in each group. Diagnosis and API times are in seconds, and tool times are in milliseconds. The API reliability table covers the entire request ledger. Outcomes include statistical corrections and regressions, first-choice errors, human review flags, extra checks and API errors. Search matches incident IDs, the statistical leader, the prediction or the label.
- The human review worksheet keeps the service label hidden. For `V6`, assess the measurement-based hypothesis. For `explanation`, check the model's claims against the observations. For `tool_selection` and `stop`, ask whether the checks distinguish the alternatives and whether uncertainty warrants escalation. For `action`, assess the suggested check. Mark each judgment `supported`, `unsupported` or `unclear` and rerun the evaluator. Unreviewed and unclear rows stay outside the unsupported rate.
- Each worker uses a fixed slot. `--slots 4 5 6` partitions the remaining incidents and divides the invocation budget across those configured slots. Resume after a rate limit or service outage. A successful model round can require multiple HTTP attempts.

## V5 investigation

V5 starts from raw telemetry and retains V4's 572 local cases and 163 Gemini cases. It selects the route before building new evidence. A routed case requires a valid model response. The application checks that the final ordering matches Gemini's answer. No classifier or reranker is trained.

```mermaid
flowchart TD
    A[Telemetry and incident time] --> B[Freeze the V4 route]
    B --> C[Measure short transitions and sustained changes]
    C --> D[Rank services using metric evidence]
    D --> E{Gemini route?}
    E -->|No| F[Local decision]
    E -->|Yes| G[Compare metrics with logs and trace links]
    G --> H[Fresh Gemini ranking]
    H --> K[Keep the model ranking]
    F --> L[Verify cited measurements and write report]
    K --> L
    L --> M[Score against the hidden label]
```

### V5 measurements

1. Compare the first 120 seconds with the previous 120 seconds. Flag a memory pulse when the new p95 is at least 1.5 times the prior median and 1.25 times the full incident median. Require five samples per window and 80% coverage. A concurrent CPU peak strengthens this signal. Also flag CPU coverage that drops from at least 90% to at most 20%. Missing CPU and zero CPU have different meanings.
2. Keep a saturated CPU or disk signal on the relative leader. Otherwise prioritize local transitions. The pulse score multiplies memory growth by the square root of CPU growth clipped to 1–10. A CPU coverage drop scores two when there is no pulse. These are ranking rules, not probabilities.
3. Without a dominant transition, multiply the p90 latency ratio by the square root of the p50 ratio. Each ratio uses whole-window medians and has a floor of one. This gives the tail more weight when the middle of the distribution hardly moves. Use the resulting order at a score of two or more, raising the threshold to 16 when a resource weight reaches six. Otherwise retain V3's relative order.
4. For Gemini, combine the leading five statistical candidates, the five strongest multi-source candidates and the per-source shortlist. Compare one card per service. Include log counts and categories, trace failures, incoming links and metric ratios. Gemini returns a ranked list of observed services. The program maps each service to its card and a measurement for reporting. These references are assigned by the application.

The incident timestamp is supplied. A memory pulse may reveal a benchmark deployment event. A missing series may reflect instrumentation. Verify against rollout history, process health and telemetry coverage before acting. The benchmark has no independent production validation.

### Run and check

```bash
python gemini_agent.py --v5 --gemini --shuffle --limit 735 --calls 300
python compare_systems.py --profile v5
```

Each version stores reports, model checkpoints and its request ledger under `reports/investigation_v2/<version>/`. Rerun the same command to finish pending incidents. The call budget covers attempts, including retries, in that invocation. The offline comparison checks saved model votes and counts both corrections and regressions. For independent configured slots, `--slots 1 2 3` partitions unfinished cases and the total budgets across workers. Each worker uses one fixed slot. A per-minute limit triggers a bounded retry after cooldown. A daily limit pauses that worker's requests.

## V4 investigation

The router and statistical ranking follow V3. Each Gemini-routed incident gets a side-by-side comparison of the candidate services. The comparison includes directional call counts, errors and latency, metric changes and onset, and the counts and service mentions of recurring log patterns.

1. Gemini proposes a ranking and cites the evidence for its first choice.
2. A second call independently reviews the same measurements for failure propagation. It receives no earlier vote.
3. If the two disagree on the first choice or either expresses uncertainty, compute a deeper comparison for the leading hypotheses and the relative statistical leader. Gemini resolves the discrepancy using the expanded edge and operation evidence.
4. Publish the final Gemini decision with its cited service and observations. Evidence voting from V3 is omitted on the V4 route, so the benchmark measures Gemini's decision directly.

Log patterns and operations use opaque identifiers. A mentioned peer is a clue. Missing spans can reflect collection gaps. Completed stages are checkpointed by model and request inputs. The workflow uses no labels and trains no model.

Run the fresh benchmark with `python gemini_agent.py --v4 --gemini --shuffle --limit 735 --calls 500`. Results and checkpoints are stored under `reports/investigation_v2/v4/`. The fresh run finished at 112/163 correct on the Gemini route. [The paired evaluation](AGENT_RESULTS.md#v4-fresh-evaluation) details where it gained and lost cases.

## V3 investigation

```mermaid
flowchart TD
    A[Metric evidence and known onset] --> B{V2 route}
    B -->|Metrics only or strong resource signal| C[Relative metric ranking]
    B -->|Ambiguous with logs or traces| D[Compare rankings, timing, log rates and affected links]
    D --> E[Gemini planner selects tools]
    E --> F[Investigator tests two hypotheses]
    F --> G{Conflict or low confidence?}
    G -->|No| H[Check independent evidence votes]
    G -->|Yes| I[Unused tools and Gemini critic]
    I --> J{Different first choice?}
    J -->|Yes| K[Adjudicator evaluates both votes]
    J -->|No| H
    K --> H
    H --> L[Qualitative confidence and checked report]
    C --> L
```

V3 reads raw telemetry on each new incident. It retains the V2 routing policy. Metric-only incidents and strong resource anomalies use relative ranking. Ambiguous incidents with logs or traces go to Gemini.

### Measurements and ranking

- **Timing.** For each increasing metric, look for two consecutive readings above the pre-incident median plus three scale units in the first 180 seconds. Scale is the largest of the pre-incident standard deviation, 10% of the absolute median and 1e-9. Keep the most persistent indicator per service, breaking ties by earlier onset. Persistence is the fraction of finite readings above threshold.
- **Propagation.** Count distinct callers and callees with a link change score of at least one. Affected callers can point to a shared dependency. The direction alone cannot establish causation.
- **Log bursts.** Compare each error category as a fraction of all service log lines across equal 180-second windows. Require five lines on each side and two incident matches. The model sees positive rate changes. The ranker uses the strongest specific increase and the timeout increase.
- **Statistical evidence.** Gemini sees the original and relative top five. The planner reserves tool coverage for a competing relative leader when available.

### Evidence voting and review

Each signal awards one vote to its unique positive leader. Tied or absent signals abstain.

1. First place in the relative metric ranking.
2. Highest persistence multiplied by the fraction of the 180-second window remaining at onset.
3. Largest positive difference between affected callers and affected dependencies.
4. Largest specific log-rate increase, excluding generic errors, timeouts and connection failures.

Gemini's first choice stays in place unless a queried challenger leads the entire field outright and beats that choice by two or more votes. The report lists the supporting signals. These rules are heuristics. No benchmark labels, fitted weights or probability calibration determine a ranking.

A critic checks ambiguous or conflicting votes. If the investigator and critic disagree on first place, an adjudicator reviews both. Each role uses the same Gemini model. Completed investigations take two to four successful requests. Missing decisions remain pending.

### Run V3

```bash
python gemini_agent.py --v3 --gemini --shuffle --limit 735 --calls 500
```

The attempt budget includes retries. Matching checkpoints from the current run allow interrupted investigations to resume. V3 writes reports, rounds and request history under `reports/investigation_v2/v3/`. It records fresh decisions in the shared comparisons file and updates the four Markdown tables.

## Adaptive investigation (V2)

V2 uses the V1 telemetry and measurement audits. Both evaluators refresh the same four comparison tables across the project documentation. [AGENT_RESULTS.md](AGENT_RESULTS.md) also records evaluation coverage and API usage.

```mermaid
flowchart TD
  A[Verified telemetry] --> B{Needs model review?}
  B -->|No| C[Metric ranking]
  B -->|Yes| D[Score logs, metrics and directed span pairs]
  D --> E[Gemini selects tools from a service menu]
  E --> F[Check top competitors and return measurements]
  F --> G[Gemini ranks services]
  G --> H{Uncertain and more tools available?}
  H -->|Yes| I[Check unused tools and get one revised vote]
  H -->|No| J[Combine evidence and service votes]
  I --> J
  C --> K[Check citations and attach confidence]
  J --> K
  K --> L[Write JSON and Markdown reports]
  E -.-> P[Pause on unresolved API failure]
  G -.-> P
  I -.-> P
  P -.-> R[Resume first unfinished round on rerun]
```

### Run V2

From the project root, after downloading the nine datasets and installing requirements, run the following. Existing caches are reused.

```bash
python prepare_cases.py
python verify_evidence.py
python compare_systems.py
python gemini_agent.py
python -m unittest test_investigator
```

To investigate one new incident, set `GEMINI_API_KEY` in the environment or ignored `.env` file. The transport uses the selected key slot and the existing `gemini-3.5-flash-lite` model. Only bounded observations, tool identifiers, service names, measurements and prior votes enter the prompt. The model cannot read files, run shell commands or change any service.

```bash
python gemini_agent.py --gemini --case re3ob_adservice_f4_1 --calls 5 --seconds 420
python compare_systems.py
```

Repeat the same command to resume. Completed reports are skipped. For example, a small batch can use `python gemini_agent.py --gemini --limit 3 --calls 10 --slot 1`. Run one worker per output directory to keep the ledger and checkpoints consistent. To precompute the log and dependency summaries without scoring, use `python prepare_cases.py --signals`. The first pilot reports are `agent/72213210a9ab.md` and `agent/596eb4871284.md` under the V2 output directory.

### Evidence and tool selection

1. Keep the existing routing rule. Metrics-only incidents and strong resource signals stay local. The benchmark routes 163 of 735 incidents for review. Local decisions are intentional.
2. For each routed incident, compare 180 seconds of logs on each side of onset. Count error categories, repeated new patterns after masking volatile tokens, first occurrence and mentions of other services. A sudden cluster of local exceptions carries more weight than a generic error. Ignore rate changes when either side has fewer than five rows. No message text is stored in the summaries.
3. Match parent and child spans within the same trace over 90 seconds on either side. Discard ambiguous IDs and self-links. Compare the child duration p95 and nonzero status rate where there are enough observations. Missing status remains unknown. A slower incoming edge adds support for the callee and a slow outgoing edge discounts the caller. The graph includes only observed links with incident spans. It can miss boundary spans and uninstrumented dependencies.
4. Keep one primary evidence ID per visible service. Gemini chooses up to three tool IDs. The policy adds checks for competing leaders and other available sources, up to five queries. A query returns log statistics, four incident edges or three one-minute metric medians.
5. Gemini ranks distinct services and cites a tool result. Repeated valid IDs are collapsed. Unknown IDs invalidate the response. If the evidence leader disagrees, either leading score gap is below two points, or Gemini lacks high confidence, inspect up to three unused tools for competing services. Ask for one revised vote only when there is additional evidence.
6. Sum the component scores in `investigator.py`. The metric prior contributes four divided by the original rank. The Gemini vote contributes three divided by the proposed rank. Log and trace contributions are bounded. Promote the highest total and preserve Gemini's remaining alternatives before filling vacant positions. Reports keep both the original model proposal and the final ranking.

### Deadlines, recovery and calibration

Normal investigations use two or three successful requests. Defaults allow 90 seconds per socket operation, 115 seconds for the request process and 420 seconds per live incident. The worker also respects the remaining incident budget. Each invocation defaults to one new live incident and five total attempts. Each incident gets at most five attempts per invocation and each stage gets at most three. Requests start at least eight seconds apart. Temporary errors and malformed replies back off, respecting numeric retry delays. Quota errors stop the batch. The agent never switches keys automatically.

Each valid round is saved in `rounds/` with a digest of its inputs. An exhausted budget, persistent outage or invalid decision leaves the incident unfinished. Failed attempts appear in `requests.jsonl`, and interrupted cases have a reason in `pending/`. Running again grants a fresh invocation budget. No baseline substitution occurs on this path.

The offline evaluator excludes every repetition of the target dataset, service and fault from its confidence training group. It uses the evidence margin, route and agreement for model decisions and the strongest selected metric weight for local decisions. A bin receives ten prior observations at the smoothed route rate. Estimates below 50% are low, 50% to below 80% medium, and 80% or above high. The percentage describes historical service accuracy. It does not measure certainty about the fault mechanism.

Gemini calibration and historical replay depend on saved V1 decisions in the ignored reports folder. On a fresh checkout with no model history, Gemini confidence stays unrated. Scores and votes are computed before calibration. Labels never enter ranking or prompts. The evaluator updates the shared report and writes `comparisons.csv`, `breakdown.csv` and `calibration.json` under `reports/investigation_v2/`. It checks reported measurements and reruns saved V2 tool queries offline. Run it again after a batch to refresh the tables.

### From the original prototype to the current flow

The original 90-case RE2-OB experiment sent a single bounded summary to Gemini after local ranking. The current agent can choose its own read-only queries. For example, when checkout and a dependency slow down together, it can compare the timing of their errors and the duration of calls between them. The report records competing hypotheses and recommends a human check. A live deployment would need an alert timestamp, telemetry access and a separate approval process for remediation.

## Original investigation (V1)

The commands and fallback policy below reproduce the original benchmark with `python gemini_agent.py --original`.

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

The benchmark supplies the incident start. Each system receives the same metric observations. The experiment evaluates diagnosis after an alert. It does not evaluate alert detection or live remediation.

### 1. Prepare evidence

The offline [relative latency experiment](ALL_DATASET_EVALUATION.md#relative-latency-experiment) reuses these metric observations. It leaves the agent's original rankings and routing unchanged.

[prepare_cases.py](prepare_cases.py) checks the catalog, available files and injection time. It saves derived data under an opaque ID. [telemetry.py](telemetry.py) creates evidence records with IDs local to each incident.

- **Metrics** use the original [statistical method](sre_flow.py). For at least five readings on each side, divide the median increase by the largest of the earlier standard deviation, 10% of the absolute earlier median, and 1e-9. Positive scores are capped at 10. The ranker sums up to three per service.
- **Logs** compare the share of lines matching exception, timeout and error patterns before and after onset. A match is a clue. Routine messages can contain these words. For a positive rate change d, the weight is `min(10, log2(1 + 1000*d) * min(1, incident_hits/4))`. A missing baseline gives zero weight.
- **Traces** compare p95 duration in source units and the proportion of spans with a recorded status other than 0 or 200. Duration weight is `min(6, 2*log2(after_p95/before_p95))` for increases from a positive value. Status uses the log weighting rule. Unknown status is included in the row denominator and never counted as a failure. Status conventions vary between services.
- **Missing sources** contribute no score. All 375 RE1 cases have metrics only. Sock Shop has no traces. One RE2 Train Ticket case has no logs. Both additional sources are available for RE3 Online Boutique and Train Ticket.

The evaluator uses the catalog label only for scoring. The model sees service identifiers, metric values, counts and limited query results. The model receives no folder name, catalog row, raw message text, user identifier, or root cause file.

### 2. Decide when to investigate

[investigator.py](investigator.py) retains the metric ranking when only metrics exist. It also stays local if the largest individual change is a CPU, memory, disk I/O or socket signal scoring at least 6 for the first-ranked service. This heuristic uses observed telemetry. It does not look up the suite or fault type.

On this snapshot 572 incidents take the local route. The remaining 163 qualify for Gemini, including 82 of the 90 RE3 incidents. The comparison combines all routes into one score per version. The RE1 numbers reflect local decisions.

### 3. Select and execute tools

[gemini_agent.py](gemini_agent.py) sends the top five metric candidates and an evidence menu containing up to seven metric services, five log services and five trace services. Each source includes the strongest observed increase per selected service. Log or trace evidence can introduce a candidate outside the original five.

Gemini requests one to three read-only queries by tool name and evidence ID. The application resolves IDs to services and executes the queries on local Parquet files. The model has no shell or general filesystem access.

- `window` returns service metric medians for the minute before onset and the next two minutes.
- `errors` counts diagnostic patterns and service mentions in the selected service's incident logs.
- `calls` joins spans using trace and parent IDs. It reports up to four common cross-service edges from the first 90 seconds with counts and median duration.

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
python gemini_agent.py --original
python compare_systems.py --original
```

This offline sequence calculates both rankers and writes the agent's local decisions. Scores stay pending until all investigations in the corresponding table finish. For a single incident, pass the same `--case re3ob_adservice_f4_1` to the first three commands. The comparison expects all 735 prepared cases.

For live investigations set `GEMINI_API_KEY` in the environment or ignored `.env`. A comma-separated list supports explicit selection with `--slot 1`, `--slot 2` or `--slot 3`. A run uses one slot. Start with a single new investigation, then continue the remaining cases.

```bash
python gemini_agent.py --original --gemini --limit 1
python gemini_agent.py --original --gemini
python compare_systems.py --original
```

- Run one worker at a time. Repeating the commands reuses saved evidence, audits, plans and completed reports. A saved plan lets the agent resume at the decision step. An interrupted request without a saved response can be repeated and counts against the budget.
- Use `--retry` with `--gemini` only to revisit fallbacks. A run pauses on authentication or rate-limit errors, repeated service outages, or exhaustion of the 350-attempt ledger budget. Each live case normally needs two requests. Each request has a 25-second socket timeout, a 12,000-character context limit and a 400-token output cap. Default spacing between request starts is six seconds. The isolated transport worker adds a 28-second wall-clock deadline. The first RE3 run used only the socket timeout.
- Use `--suite RE2 --shuffle --limit 10` with `--gemini` to investigate up to ten new routed RE2 cases in deterministic opaque-ID order. Use `python gemini_agent.py --original --close-budget` to record any remaining cases as explicit budget fallbacks without API calls.
- Preserve `reports/investigation_v1/` to resume. Archive the whole directory before changing the data, routing thresholds or scoring algorithm for a fresh experiment. The files belong to one experiment and include its request ledger.

## Metrics and interpretation

[compare_systems.py](compare_systems.py) joins the frozen rankings to the hidden service labels. It writes [AGENT_RESULTS.md](AGENT_RESULTS.md) and local files under `reports/investigation_v1/`.

- `agent/<id>.md` and `.json` / Human and machine-readable reports.
- `features/`, `plans/`, `audit/` / Observations, query results and replay checks.
- `requests.jsonl` / Attempt IDs, status, timing and reported token counts.
- `comparisons.csv` / Per-case predictions, labels, evidence checks, routing and usage.
- `human_review.csv` / Review worksheet with one row per system and case, excluding ground truth.
- `metrics.json` / Overall, suite, dataset, fault, service, confidence and mode breakdowns.

Accuracy@k scores the labeled service in the first k positions. MRR@5 gives reciprocal rank within the first five and zero otherwise. Missing candidates count as misses. Fault breakdowns group service identification by injected fault type. They do not measure exact fault-type prediction.

Fact accuracy counts replayed primary observations that match raw values. The unsupported observation rate is its complement. Evidence on the labeled service measures relevance to the benchmark answer. Neither verifies a causal explanation. A semantic hallucination rate would require independent judgments about the hypotheses and actions.

For a manual review, inspect the hypothesis in each worksheet row against the source observations before looking at the labels. Record `supported` when evidence substantiates the proposed mechanism, `unsupported` for a contradiction or a claim without support, and `unclear` for competing explanations that the available telemetry cannot resolve. Put the supporting record IDs in `notes`. Rerun `python compare_systems.py --original`. The unsupported hypothesis rate uses only supported and unsupported rows as the denominator. Unreviewed and unclear rows are reported separately.

The joint service and indicator check covers resource faults. It compares CPU, memory, disk I/O, and socket indicators with the matching fault labels. A capped metric score can create ties, resolved in original column order for the statistical method. Reports list these ties because an arbitrary column order provides weak evidence for the mechanism.

Latency includes the shared offline extraction time for each method plus live investigation time where applicable. The comparison replays each accepted tool result locally and excludes this replay from diagnosis time. The ledger includes failed attempts. Missing usage is reported explicitly. For an estimate using your own USD prices per million tokens, pass `--rates INPUT OUTPUT` to the comparison. The estimate treats non-input tokens as output. Billing records are the source of actual cost.

The results are exploratory. The thresholds and queries were designed after examining this benchmark, and the same services appear in repeated incidents. A stronger generalization test needs a held-out application or a new set of incidents.

## Run notes

### Original benchmark history

The recorded experiment started with RE3. The first pilot decision returned an unknown citation. The runner reused its saved queries and retried the decision with a schema constrained to the IDs presented. After the two pilot cases the instructions omitted example IDs to avoid suggesting particular candidates. The other runs retained the same scoring and routing rules.

Requests were spaced by 3.5 to 6 seconds. The first key reached a rate limit. The remaining work used the other configured slots in separate batches, with no automatic rotation. The RE2 run processed routed cases in opaque-ID order. Repeated services, missing references and service failures produced explicit fallback reports. The resource tie warning was added after scoring without changing the predictions.

The paired uncertainty check samples repeated incidents as a group whenever dataset, service and fault match. The 95% interval describes sensitivity to resampling these groups within applications. It cannot account for a different model version, a fresh set of production incidents or overfitting to this benchmark.
