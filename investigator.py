"""Bounded tool selection, evidence validation and incident reporting."""
from collections import Counter, defaultdict
import json
import math
import re

import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq

from telemetry import PATTERNS, RESOURCE, dependencies, normalize, propagation, rank_relative

TOOLS = {"metrics": "window", "logs": "errors", "traces": "calls"}
ACTIONS = {
    "memory_pulse": "Compare rollout and restart times with the memory peak and check process health.",
    "cpu_coverage": "Check pod health and exporter availability before inferring a service outage.",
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
    if case.get("expanded"):
        return {r["id"]: r for r in case["evidence"]}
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


def support(case, data):
    """Keep metrics as a prior. Limit the influence of correlated log and trace events."""
    by_service = defaultdict(list)
    for r in view(case).values():
        by_service[r["service"]].append(r)
    scores = {}
    for name, records in by_service.items():
        prior = 0
        if name in case["baseline"]:
            prior = 4 / (1 + case["baseline"].index(name))
        weights = {r["source"]: r["weight"] for r in records}
        resource = max((r["weight"] for r in records if r["indicator"] in RESOURCE), default=0)
        metric = prior + weights.get("metrics", 0)*.15 + resource*.35
        log = data["logs"].get(name)
        logs = .12 * weights.get("logs", 0)
        if log and min(log["rows"]) >= 5:
            before, after = log["rows"]
            delta = log["hits"][1]/after - log["hits"][0]/before
            if delta > 0:
                specific = any(a == 0 and b >= 2 for k, (a, b) in log["categories"].items()
                               if k in {"exception", "null_reference", "serialization",
                                        "invalid_input", "overflow", "unimplemented"})
                logs += min(1, math.log2(1 + 100*delta)/4)
                logs += 2.5 * specific + min(1, log["repeated_new_lines"]/5)
                if log["mentions"]:
                    logs *= .75
        incoming = max((e["change"] for e in data["edges"] if e["callee"] == name), default=0)
        outgoing = max((e["change"] for e in data["edges"] if e["caller"] == name), default=0)
        trace = .12 * weights.get("traces", 0) + .5*incoming - .25*outgoing
        scores[name] = dict(metric=round(metric, 3), logs=round(logs, 3), traces=round(trace, 3))
    return scores


def investigation_context(case, data, names):
    relative = rank_relative(case["evidence"]) or case["baseline"]
    return dict(original=case["baseline"][:5], relative=relative[:5],
                signals={s: propagation(data, s) for s in names})


def evidence_vote(context, proposal, queries):
    """Only a queried challenger with corroboration can displace Gemini."""
    signals = context["signals"]
    support = {name: [] for name in signals}
    for kind, strength in (
        ("relative rank", lambda name, r: int(context["relative"][:1] == [name])),
        ("persistent onset", lambda name, r: r.get("fraction", 0)*(1-r.get("onset", 180)/180)),
        ("affected callers", lambda name, r: r["callers"] - r["dependencies"]),
        ("specific log burst", lambda name, r: max((v for k, v in r["bursts"].items()
                                                   if k not in {"connection", "timeout", "error"}), default=0)),
    ):
        values = {name: strength(name, r) for name, r in signals.items()}
        best = max(values.values())
        leaders = [name for name, value in values.items() if value == best]
        if best > 0 and len(leaders) == 1:
            support[leaders[0]].append(kind)
    order = list(dict.fromkeys([*proposal, *signals]))
    counts = {name: len(reasons) for name, reasons in support.items()}
    winner = max(order, key=counts.get)
    queried = {q["service"] for q in queries}
    if (winner in queried and counts[winner] >= counts[order[0]] + 2
            and list(counts.values()).count(counts[winner]) == 1):
        order.remove(winner)
        order.insert(0, winner)
    return order, support


def rerank(scores, proposal=()):
    """A model vote can resolve a close contest, but can't override a large evidence gap."""
    totals = {s: round(sum(parts.values()) + (3 / (1+proposal.index(s)) if s in proposal else 0), 3)
              for s, parts in scores.items()}
    order = sorted(totals, key=totals.get, reverse=True)
    gap = totals[order[0]] - (totals[order[1]] if len(order) > 1 else 0)
    # Only promote the winner. Preserve Gemini's alternatives before filling unseen slots.
    if proposal:
        order = list(dict.fromkeys([order[0], *(s for s in proposal if s in totals), *order]))
    return order, round(gap, 3), totals


def options(case, data, order):
    """One verified observation per service and a finite menu of applicable tool requests."""
    records = list(view(case).values())
    observations, menu = [], {}
    for name in order:
        candidates = [r for r in records if r["service"] == name]
        strongest = max(candidates, key=lambda r: r["weight"])
        observations.append(strongest)
        available = []
        if name in data["logs"]:
            available.append("errors")
        if any(name in (e["caller"], e["callee"]) for e in data["edges"]):
            available.append("calls")
        if name in case["baseline"]:
            available.append("window")
        for tool in available:
            menu[f"T{len(menu)+1}"] = dict(service=name, tool=tool)
    return observations, menu


def choose(menu, order, requested, previous=(), limit=5):
    """Reserve space for competing services, then diversify the measurements."""
    if (not isinstance(requested, list) or len(requested) > 3 or
            any(not isinstance(i, str) or i not in menu for i in requested)):
        raise ValueError("invalid tool ID")
    seen = {q["tool_id"] for q in previous}
    chosen = list(dict.fromkeys(i for i in requested if i not in seen))
    for name in order[:2]:
        if len(chosen) >= limit:
            break
        if any(menu[i]["service"] == name for i in seen | set(chosen)):
            continue
        candidate = next((i for i, spec in menu.items() if spec["service"] == name), None)
        if candidate:
            chosen.append(candidate)
    for tool in ("calls", "errors", "window"):
        if len(chosen) >= limit or any(menu[i]["tool"] == tool for i in chosen):
            continue
        candidate = next((i for i, spec in menu.items() if spec["tool"] == tool and i not in seen), None)
        if candidate:
            chosen.append(candidate)
    for name in order:
        for i, spec in menu.items():
            if len(chosen) >= limit:
                return chosen
            if spec["service"] == name and i not in seen and i not in chosen:
                chosen.append(i)
    return chosen


def observe(folder, case, data, menu, ids, offset=0):
    output = []
    for n, i in enumerate(ids, offset+1):
        spec = menu[i]
        name = spec["service"]
        if spec["tool"] == "calls":
            result = [e for e in data["edges"] if name in (e["caller"], e["callee"])][:4]
        elif spec["tool"] == "errors":
            result = data["logs"].get(name, {})
        else:
            result = metric_window(folder, case["start"], name)
        output.append(dict(id=f"Q{n}", tool_id=i, **spec, result=result))
    return output


def parse_vote(answer, observations, queries):
    if not isinstance(answer, dict):
        raise ValueError("invalid vote")
    refs = {r["id"]: r["service"] for r in observations}
    ids = answer.get("ranking")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 5 or any(
            not isinstance(i, str) or i not in refs for i in ids):
        raise ValueError("invalid evidence")
    if answer.get("query") not in [q["id"] for q in queries]:
        raise ValueError("invalid query")
    if answer.get("confidence") not in ("low", "medium", "high"):
        raise ValueError("invalid confidence")
    return list(dict.fromkeys(refs[i] for i in ids))


def followup(menu, queries, order, proposal, gap, confidence):
    if proposal[0] == order[0] and gap >= 2 and confidence == "high":
        return []
    targets = list(dict.fromkeys([proposal[0], *order[:2], *proposal[1:3]]))
    used = {q["tool_id"] for q in queries}
    return [i for name in targets for i, spec in menu.items()
            if name == spec["service"] and i not in used][:3]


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
    pool.sort(key=lambda r: ("values" not in r, -r["weight"]))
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
                fault_hypothesis={"memory_pulse": "transient memory spike or process replacement",
                                  "cpu_coverage": "loss of process or monitoring coverage",
                                  "cpu": "CPU pressure", "mem": "memory pressure", "diskio": "disk activity",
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
            if "values" in r:
                measure = ("memory (previous 120s median, first 120s p95, incident median)"
                           if r["indicator"] == "memory_pulse" else "CPU sample coverage (before, after)")
                lines.append(f"- [{r['id']}] {r['service']} {measure} measured {r['values']} in `metrics.parquet`.")
                continue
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
        if "history" in result:
            history = result["history"]
            answer = history.get("resolve", history["inspect"])
            lines += ["", "## Agent investigation", ""]
            for role, q in zip(("hypothesis", "alternative"), result["queries"]):
                lines.append(f"- {q['service']} / {history['select'][role]} tested with {q['id']}")
            lines += ["", f"Leading hypothesis — {answer['cause']} [{answer['first']}]. "
                      f"Alternative — {result['ranking'][1]} [{answer['second']}].",
                      "", "Model interpretation (requires review)", "", answer["explanation"],
                      "", f"Stop decision — {result['stop']}. Model estimate {answer['probability']}%."]
        if "reviews" in result:
            lines += ["", "## Investigation stages", ""]
            for vote in result["reviews"]:
                name = view(case)[vote["ranking"][0]]["service"]
                lines.append(f"- {vote['role'].capitalize()} selected {name} and cited {vote['query']}.")
        if "votes" in result:
            lines += ["", "## Competing hypotheses", ""]
            for role, vote in zip(("Investigator", "Critic", "Adjudicator"), result["votes"]):
                candidates = [view(case)[i]["service"] for i in vote["ranking"][:2]]
                lines.append(f"- {role} ranked {' then '.join(candidates)} and cited {vote['query']}. "
                             f"Could the alternative explain the incident alone? {vote['alternative_explains']}.")
            lines += ["", f"The evidence rule selected {result['ranking'][0]}."]
            for name, reasons in result["support"].items():
                if reasons:
                    lines.append(f"- {name} led on {', '.join(reasons)}.")
            for name in result["ranking"][:2]:
                info = result["signals"][name]
                lines.append(f"- {name} had {info['callers']} affected callers and "
                             f"{info['dependencies']} affected dependencies.")
                if "onset" in info:
                    lines.append(f"  {info['indicator']} rose at +{info['onset']}s and was high "
                                 f"for {info['fraction']:.1%} of samples.")
        elif "model_vote" in result:
            lines += ["", "## Evidence-based ranking", "",
                      f"Gemini proposed {result['proposal'][0]} and cited {result['model_vote']['query']}. "
                      f"The combined ranking selected {result['ranking'][0]} after {result['rounds']} calls "
                      "(excluding retries).", "",
                      "| Service | Metrics | Logs | Traces | Total including model vote |",
                      "| --- | ---: | ---: | ---: | ---: |"]
            for name in result["ranking"]:
                parts = result["scores"][name]
                lines.append(f"| {name} | {parts['metric']} | {parts['logs']} | {parts['traces']} | "
                             f"{result['totals'][name]} |")
        if result.get("queries"):
            lines += ["", "## Follow-up observations", ""]
            for q in result["queries"]:
                selected = " (cited in decision)" if q["id"] == result["decision"]["query"] else ""
                if "model_vote" in result:
                    selected = " (cited by Gemini)" if q["id"] == result["model_vote"]["query"] else ""
                lines += [f"**{q['id']}** {q['tool']} for {q['service']}{selected}", ""]
                obs = q["result"]
                if q["tool"] == "comparison" or "history" in result:
                    lines.append("```json")
                    lines.append(json.dumps(obs, indent=2))
                    lines.append("```")
                elif "tool_id" in q and q["tool"] == "calls":
                    lines += ["Before and after onset, 90 seconds per side. Durations use source units.", ""]
                    for edge in obs:
                        lines.append(f"- {edge['caller']} to {edge['callee']} had {edge['spans']} spans, "
                                     f"p95 {edge['p95']} and {edge['errors']} nonzero statuses "
                                     f"among {edge['known']} known statuses.")
                elif "tool_id" in q and q["tool"] == "errors":
                    lines += [f"Matched {obs['hits']} of {obs['rows']} lines before and after onset "
                              f"(180 seconds each). Previously unseen repeating templates numbered "
                              f"{obs['new_templates']} across {obs['repeated_new_lines']} lines. First match at "
                              f"+{obs['first_seconds']} seconds.", ""]
                    for kind, counts in obs["categories"].items():
                        lines.append(f"- {kind} changed from {counts[0]} to {counts[1]}.")
                    for name, count in obs["mentions"].items():
                        lines.append(f"- {count} incident error lines mention {name}.")
                elif q["tool"] == "calls":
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
    if "calibration" in result:
        estimate = result["calibration"]
        lines[-2] = (f"Estimated top-choice accuracy {estimate['probability']:.1%} from "
                     f"{estimate['n']} similar cases, smoothed toward the average of "
                     f"{estimate['route_n']} historical decisions on this route."
                     if estimate else "No comparable calibration data available.")
    return "\n".join(lines)
