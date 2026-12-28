"""Bounded tool selection, evidence validation and incident reporting."""
from collections import Counter
import re

import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq

from telemetry import PATTERNS, RESOURCE, dependencies, normalize

TOOLS = {"metrics": "window", "logs": "errors", "traces": "calls"}
ACTIONS = {
    "cpu": "Compare CPU limits and throttling with workload and profile hot processes.",
    "mem": "Check container memory limits, heap growth and recent restarts.",
    "diskio": "Inspect disk queue depth, free space and I/O wait.",
    "socket": "Check connection pool saturation, open sockets and connection churn.",
    "exception": "Inspect the first exception stack and compare the failing operation with the last deployment.",
    "error": "Group error messages by operation and trace one failing request into its dependencies.",
    "timeout": "Compare client deadlines with downstream duration and retry counts.",
    "nonzero_status": "Inspect failing span status codes and compare client and server spans for the same request.",
    "workload": "Check traffic changes, retry amplification and available capacity.",
    "latency": "Compare caller and callee spans and check queueing and network latency.",
}


def view(case):
    # Include the strongest observations per source even outside the metric shortlist.
    selected = []
    for source, count in (("metrics", 7), ("logs", 5), ("traces", 5)):
        items = sorted((r for r in case["evidence"] if r["source"] == source),
                       key=lambda r: -r["weight"])
        seen = set()
        for r in items:
            if r["service"] not in seen:
                selected.append(r)
                seen.add(r["service"])
            if len(seen) >= count:
                break
    return {r["id"]: r for r in selected}


def needs_model(case):
    if len(case["sources"]) == 1:
        return False
    first = next((r for r in case["evidence"] if r["source"] == "metrics"), None)
    return not (first and first["indicator"] in RESOURCE and first["weight"] >= 6
                and first["service"] == case["baseline"][0])


def error_details(folder, start, service):
    # Return a vocabulary of diagnostic categories and service mentions, never raw messages.
    columns = pq.read_schema(folder / "metrics.parquet").names
    services = {c.rsplit("_", 1)[0] for c in columns if "_" in c}
    logs = pq.read_table(folder / "logs.parquet", filters=[("timestamp", ">=", start)],
                         columns=["container_name", "message"])
    errors = logs.filter(pc.match_substring_regex(logs["message"], "|".join(PATTERNS.values())))
    frame = errors.to_pandas()
    messages = frame.loc[frame.container_name.map(normalize) == service, "message"].dropna()
    mentions = Counter()
    for other in sorted(services - {service}):
        hits = int(messages.str.contains(re.escape(other), case=False, regex=True).sum())
        if hits:
            mentions[other] = hits
    patterns = {"overflow": "overflow", "invalid input": r"invalid|argument|validation",
                "null reference": "nullpointer|nullreference|noneType",
                "refused": "refused", "missing": "not found|notfound",
                "unimplemented": "unimplemented", "unavailable": "unavailable",
                "serialization": "marshal|serializ|parse", "database": "mongo|redis|sql"}
    counts = {kind: int(messages.str.contains(pat, case=False).sum()) for kind, pat in patterns.items()}
    return dict(error_lines=len(messages), categories={k: v for k, v in counts.items() if v},
                mentions=dict(mentions.most_common(4)))


def metric_window(folder, start, service):
    path = folder / "metrics.parquet"
    cols = [c for c in pq.read_schema(path).names if c.startswith(service + "_")]
    frame = pd.read_parquet(path, columns=["time", *cols])
    t = frame.time - start
    output = {}
    for col in cols:
        values = [frame.loc[(t >= offset) & (t < offset+60), col].dropna() for offset in (-60, 0, 60)]
        if all(len(v) for v in values):
            output[col[len(service)+1:]] = [round(float(v.median()), 6) for v in values]
    return {"median_windows_seconds": [[-60, 0], [0, 60], [60, 120]], "values": output}


def query(folder, case, tool, service):
    if tool not in [TOOLS[s] for s in case["sources"]] or service not in case["multi"]:
        raise ValueError("Unavailable tool or service")
    if tool == "errors":
        return error_details(folder, case["start"], service)
    if tool == "calls":
        return dependencies(folder, case["start"], service)
    return metric_window(folder, case["start"], service)


def execute_plan(folder, case, plan):
    visible = view(case)
    queries = plan.get("queries") if isinstance(plan, dict) else None
    if not isinstance(queries, list) or not 1 <= len(queries) <= 3:
        raise ValueError("Expected one to three queries")
    results = []
    for item in queries:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or item["id"] not in visible:
            raise ValueError("Unknown evidence ID")
        service = visible[item["id"]]["service"]
        tool = item.get("tool")
        if any(r["tool"] == tool and r["service"] == service for r in results):
            continue
        results.append(dict(id=f"Q{len(results)+1}", service=service, tool=tool,
                            result=query(folder, case, tool, service)))
    return results


def validate(case, queries, answer):
    """Only accept an ordered list of distinct observed candidates and a matching primary citation."""
    if not isinstance(answer, dict):
        raise ValueError("Invalid decision")
    ids = answer.get("ranking")
    refs = view(case)
    if not isinstance(ids, list) or not ids or len(ids) > 5 or any(
            not isinstance(i, str) or i not in refs for i in ids):
        raise ValueError("Invalid citation")
    names = [refs[i]["service"] for i in ids]
    if len(set(names)) != len(names):
        raise ValueError("Duplicate service")
    q = next((row for row in queries if row["id"] == answer.get("query")), None)
    if not q:
        raise ValueError("Unknown query")
    confidence = answer.get("confidence")
    if confidence not in ("low", "medium", "high"):
        raise ValueError("Invalid confidence")
    return dict(ranking=names + [s for s in case["multi"] if s not in names],
                citations=ids, query=q["id"], confidence=confidence)


def add_uncertainty(case, result):
    """Preserve the original ranking and disclose any ambiguous primary indicator."""
    if not result.get("evidence"):
        return result
    primary = result["evidence"][0]
    ties = [r["indicator"] for r in case["evidence"] if r["service"] == primary["service"]
            and r["source"] == primary["source"] and r["weight"] == primary["weight"]]
    result["tied_indicators"] = ties if len(ties) > 1 else []
    if result["tied_indicators"]:
        result["uncertainty"] = ("Multiple indicators share the same score. Check " +
                                 ", ".join(ties) + " before attributing the fault to one mechanism.")
    else:
        result["uncertainty"] = "Check for a failing dependency before attributing the symptom to this service."
    return result


def diagnose(case, decision=None, queries=(), method="multi"):
    ranking = decision["ranking"] if decision else case[method]
    if not ranking:
        return dict(ranking=[], root_cause_service=None, confidence="insufficient", evidence=[],
                    recommended_action="Check telemetry coverage and the incident window.")
    top = ranking[0]
    pool = [r for r in case["evidence"] if r["service"] == top
            and (method != "baseline" or r["source"] == "metrics")]
    pool.sort(key=lambda r: -r["weight"])
    if decision:
        primary = view(case)[decision["citations"][0]]
        pool = [primary] + [r for r in pool if r != primary]
    indicator = pool[0]["indicator"]
    if indicator.startswith("latency") or indicator == "span_p95":
        indicator = "latency"
    evidence = pool[:3]
    confidence = "medium" if pool[0]["weight"] >= 6 else "low"
    if decision:
        confidence = decision["confidence"]
    # Generate observed facts from stored measurements. Keep interpretation explicitly hypothetical.
    return add_uncertainty(case, dict(ranking=ranking[:5], root_cause_service=top,
                root_cause_indicator=pool[0]["indicator"], confidence=confidence,
                fault_hypothesis={"cpu": "CPU pressure", "mem": "memory pressure", "diskio": "disk activity",
                                  "socket": "socket pressure", "latency": "request slowdown",
                                  "workload": "traffic change", "nonzero_status": "request failures"}.get(
                                      indicator, f"{indicator} in service logs"),
                evidence=evidence, queries=list(queries), decision=decision,
                recommended_action=f"Inspect {top}. " + ACTIONS[indicator]))


def markdown(key, case, result):
    lines = [f"# Incident {key}", "", f"Incident start (UTC) {pd.to_datetime(case['start'], unit='s', utc=True)}",
             "", f"Investigation mode **{result['mode']}**", ""]
    if result.get("mode") == "fallback":
        note = ("The batch reserved its remaining model budget." if result["error"] == "budget reserved"
                else f"The review failed ({result['error']}).")
        lines.extend([note + " This report uses the metric ranking.", ""])
    if result["ranking"]:
        lines += [f"## Suspected service — {result['root_cause_service']}", "",
                  f"Hypothesis — {result['fault_hypothesis']} ({result['confidence']} confidence)",
                  "", "Candidates in order — " + ", ".join(result["ranking"]), "", "## Evidence", ""]
        for r in result["evidence"]:
            if "before" in r:
                change = f"{r['before']} to {r['after']}"
            else:
                change = f"{r['before_hits']}/{r['before_rows']} to {r['after_hits']}/{r['after_rows']} rows"
            stat = " median" if r["source"] == "metrics" else ""
            lines.append(f"- [{r['id']}] {r['service']} {r['indicator']}{stat} changed from {change} in " +
                         f"\u0060{r['source']}.parquet\u0060 across the incident boundary.")
            if "first_unix" in r:
                stamp = pd.to_datetime(r["first_unix"], unit="s", utc=True)
                lines.append(f"  First matching incident log at {stamp}.")
        if result.get("queries"):
            lines += ["", "## Follow-up observations", ""]
            for q in result["queries"]:
                selected = " (cited in decision)" if q["id"] == result["decision"]["query"] else ""
                lines += [f"**{q['id']}** {q['tool']} for {q['service']}{selected}", ""]
                obs = q["result"]
                if q["tool"] == "calls":
                    lines += [f"- {link['caller']} → {link['callee']} with {link['spans']} linked spans "
                              f"and median duration {link['median_duration']} in source units." for link in obs]
                    if not obs:
                        lines.append("No matching cross-service pairs in the first 90 seconds.")
                elif q["tool"] == "window":
                    lines += ["| Metric | Minute before | First minute | Second minute |", "|---|---:|---:|---:|"]
                    lines.extend(f"| {name} | " + " | ".join(map(str, values)) + " |"
                                 for name, values in obs["values"].items())
                else:
                    lines.append(f"Found {obs['error_lines']} incident log lines matching the error filters.")
                    for field in ("categories", "mentions"):
                        if obs[field]:
                            details = ", ".join(f"{k} ({v})" for k, v in obs[field].items())
                            lines.append(f"- {field.capitalize()} — {details}")
                lines.append("")
        others = [r for r in case["evidence"] if r["service"] in result["ranking"][1:3]
                  and (result["mode"] == "gemini" or r["source"] == "metrics")]
        if others:
            lines += ["## Other services to check", ""]
            for name in result["ranking"][1:3]:
                matches = [r for r in others if r["service"] == name]
                if matches:
                    alt = max(matches, key=lambda x: x["weight"])
                    lines.append(f"- {name} also showed an increase in {alt['indicator']} [{alt['id']}].")
    lines += ["", "## Next human check", "", result.get("uncertainty", ""), "",
              result["recommended_action"], "",
              "Confidence is qualitative. A dependency can cause the same symptoms.", ""]
    return "\n".join(lines)
