"""Score frozen outputs for three systems. No model requests or key access."""
import argparse
from collections import Counter, defaultdict
import hashlib
from pathlib import Path

import numpy as np
import pandas as pd

from gemini_agent import MODEL, ledger
from investigator import add_uncertainty, diagnose, markdown, needs_model
from prepare_cases import ROOT, DATA, cases, case_id, read, save
from verify_evidence import audit, replay_queries

METHODS = ("baseline", "multi", "agent")


def classification(group):
    """Macro averages use services appearing as labels in this group."""
    truth, predicted = Counter(group.truth), Counter(group.prediction)
    correct = Counter(group.loc[group.correct, "truth"])
    n = len(truth)
    return dict(macro_precision=sum(correct[s]/max(predicted[s], 1) for s in truth)/n,
                macro_recall=sum(correct[s]/truth[s] for s in truth)/n,
                macro_f1=sum(2*correct[s]/(predicted[s]+truth[s]) for s in truth)/n)


def measure(group):
    rank = group["rank"]
    hits = group["correct"]
    seconds = group["seconds"]
    comparable = group[group.fault.isin(["cpu", "disk", "mem", "socket"])]
    indicator_hits = (comparable.indicator == comparable.fault.replace({"disk": "diskio"})) & comparable.correct
    return dict(cases=len(group), correct=int(hits.sum()), errors=int((~hits).sum()), **classification(group),
                resource_cases=len(comparable), resource_service_and_indicator_hits=int(indicator_hits.sum()),
                tied_resource_indicators=int(comparable.tied.sum()),
                **{f"accuracy_at_{k}": float((rank <= k).mean()) for k in (1, 2, 3, 5)},
                mrr_at_5=float((1 / rank).where(rank <= 5, 0).mean()),
                evidence_facts=int(group.facts.sum()), verified_facts=int(group.verified.sum()),
                fact_accuracy=float(group.verified.sum()/group.facts.sum()) if group.facts.sum() else None,
                unsupported_fact_rate=float(1-group.verified.sum()/group.facts.sum()) if group.facts.sum() else None,
                evidence_on_true_service=float(group.loc[hits, "facts"].sum()/group.facts.sum()) if group.facts.sum() else None,
                mean_seconds=float(seconds.mean()), median_seconds=float(seconds.median()),
                p95_seconds=float(seconds.quantile(.95)), maximum_seconds=float(seconds.max()),
                calls=int(group.calls.sum()), tool_calls=int(group.tool_calls.sum()),
                calls_per_incident=float(group.calls.mean()),
                api_time_total_seconds=float(group.api_seconds.sum()),
                with_tools=int((group.tool_calls > 0).sum()),
                known_tokens=int(group.tokens.sum()), per_case_tokens=float(group.tokens.mean()),
                modes=group["mode"].value_counts().to_dict())


def observations():
    history = defaultdict(list)
    for event in ledger():
        history[event["key"]].append(event)
    for row in cases().itertuples(index=False):
        key = case_id(row.case)
        case = read(ROOT / "features" / (key+".json"))
        checks = read(ROOT / "audit" / (key+".json"))
        path = ROOT / "agent" / (key+".json")
        for method in METHODS:
            if method == "agent" and not path.exists():
                continue
            result = add_uncertainty(case, read(path)) if method == "agent" else diagnose(case, method=method)
            if not audit(case, result):
                raise ValueError(f"Evidence mismatch {key} {method}")
            events = history[key] if method == "agent" else []
            attempts = sum(e["event"] == "start" for e in events)
            seconds = result.get("seconds", case.get(method+"_seconds"))
            if result.get("mode") == "fallback":
                seconds += sum(e.get("seconds", 0) for e in events)
            truth = row.root_cause_service
            names = result["ranking"]
            queries = result.get("queries", [])
            verified_queries = []
            if queries:
                verified_queries = replay_queries(DATA / row.case, case, result)
                if len(verified_queries) != len(queries):
                    raise ValueError(f"Query replay mismatch for {key}")
            checkpoint = ROOT / "plans" / (key+".json")
            if method == "agent" and not queries and checkpoint.exists():
                queries = read(checkpoint)["queries"]
            yield dict(incident=key, dataset=row.dataset, suite=row.suite, fault=row.fault,
                       method=method, mode=result.get("mode", method), routed=needs_model(case),
                       truth=truth, prediction=names[0], correct=names[0] == truth,
                       hypothesis=result["fault_hypothesis"],
                       tied=bool(result["tied_indicators"]),
                       rank=names.index(truth)+1 if truth in names else None,
                       ranking="|".join(names), seconds=seconds, calls=attempts,
                       tool_calls=len(queries), tools="|".join(q["tool"] for q in queries),
                       verified_queries=len(verified_queries),
                       api_seconds=sum(e.get("seconds", 0) for e in events),
                       failure=result.get("error", ""),
                       tokens=sum(e.get("tokens") or 0 for e in events),
                       confidence=result["confidence"], indicator=result["root_cause_indicator"],
                       facts=len(result["evidence"]), verified=sum(bool(checks.get(e["id"])) for e in result["evidence"]))


def paired(data):
    both = data.pivot(index="incident", columns="method", values="prediction")
    truth = data[data.method == "baseline"].set_index("incident").truth.loc[both.index]
    base = both.baseline == truth
    return {method: {"paired": int(both[method].count()),
                     "changed": int(((both[method] != both.baseline) & both[method].notna()).sum()),
                     "fixed": int(((both[method] == truth) & ~base).sum()),
                     "regressed": int(((both[method] != truth) & base & both[method].notna()).sum())}
            for method in both if method != "baseline"}


def paired_interval(data):
    """Resample service/fault combinations together, within each dataset."""
    rows = data.pivot(index=["dataset", "truth", "fault", "incident"],
                      columns="method", values="correct")
    if "agent" not in rows or rows.agent.isna().any():
        return None
    diff = rows.agent.astype(int) - rows.baseline.astype(int)
    clusters = diff.groupby(level=["dataset", "truth", "fault"]).agg(["sum", "size"])
    rng = np.random.default_rng(42)
    totals = np.zeros((5000, 2))
    for _, block in clusters.groupby(level="dataset"):
        draws = rng.integers(0, len(block), (5000, len(block)))
        totals += block.to_numpy()[draws].sum(axis=1)
    lo, hi = np.quantile(totals[:, 0] / totals[:, 1], [.025, .975])
    return dict(groups=len(clusters), change=float(diff.mean()), low=float(lo), high=float(hi))


def human_review(data):
    """Preserve reviewer judgments across reruns. An edited prediction requires a new review."""
    path = ROOT / "human_review.csv"
    labels = ["supported", "unsupported", "unclear"]
    rows = data[["incident", "method", "prediction", "hypothesis", "indicator"]].copy()
    rows["review_id"] = [hashlib.sha256("|".join(r).encode()).hexdigest()[:20]
                         for r in rows.itertuples(index=False, name=None)]
    rows["judgment"] = ""
    rows["notes"] = ""
    if not path.exists():
        rows.to_csv(path, index=False)
    else:
        existing = pd.read_csv(path, keep_default_na=False, dtype=str)
        if existing.review_id.duplicated().any() or not existing.judgment.isin(labels + [""]).all():
            raise ValueError("Check review IDs and judgments in human_review.csv")
        missing = rows[~rows.review_id.isin(existing.review_id)]
        if len(missing):
            missing.to_csv(path, mode="a", index=False, header=False)
        rows["judgment"] = rows.review_id.map(existing.set_index("review_id").judgment).fillna("")
    result = {}
    for method, g in rows.groupby("method"):
        counts = Counter(g.judgment)
        resolved = counts["supported"] + counts["unsupported"]
        result[method] = dict(total=len(g), reviewed=len(g)-counts[""], unclear=counts["unclear"],
                              unsupported=counts["unsupported"], resolved=resolved,
                              unsupported_rate=counts["unsupported"]/resolved if resolved else None)
    return result


def summary(data, prices):
    result = {}
    for method, group in data.groupby("method", sort=False):
        result[method] = dict(overall=measure(group))
        for field in ("suite", "dataset", "fault", "truth", "confidence", "mode"):
            result[method]["by_"+field] = {name: measure(g) for name, g in group.groupby(field)}
    result["paired"] = paired(data)
    result["paired_by_suite"] = {suite: paired(group) for suite, group in data.groupby("suite")}
    result["accuracy_change"] = {"overall": paired_interval(data), **{
        suite: paired_interval(group) for suite, group in data.groupby("suite")}}
    result["tools"] = dict(Counter(t for names in data.tools for t in names.split("|") if t))
    result["replayed_queries"] = int(data.verified_queries.sum())
    result["fallback_reasons"] = dict(Counter(reason for reason in data.failure if reason))
    ai = data[data["mode"] == "gemini"]
    if len(ai):
        subset = data[data.incident.isin(ai.incident)]
        result["gemini_subset"] = {m: measure(g) for m, g in subset.groupby("method")}
        result["gemini_subset"]["changes"] = paired(subset)
    hist = ledger()
    ends = [e for e in hist if e["event"] == "end"]
    prompts = sum(e.get("input_tokens") or 0 for e in ends)
    tokens = sum(e.get("tokens") or 0 for e in ends)
    starts = len(hist)-len(ends)
    by_slot = Counter(e["slot"] for e in hist if e["event"] == "start")
    result["usage"] = dict(model=MODEL, requests=starts, response_status=dict(Counter(e["status"] for e in ends)),
                           attempts_by_slot=dict(by_slot),
                           missing_usage=starts-sum(e.get("tokens") is not None for e in ends),
                           input_tokens=prompts, output_tokens=sum(e.get("output_tokens") or 0 for e in ends),
                           total_tokens=tokens, actual_billing_usd=None,
                           estimated_usd_per_incident=(prompts*prices[0]+(tokens-prompts)*prices[1])/1e6/len(
                               data[data.method == "agent"]) if prices and "agent" in result else None,
                           rates_usd_per_million=prices)
    result["hypothesis_review"] = human_review(data)
    return result


def table(frame):
    return "\n".join("| " + " | ".join(map(str, row)) + " |" for row in
                     [frame[0], ["---"]*len(frame[0]), *frame[1:]])


def write_report(data, result, path):
    methods = [m for m in METHODS if m in result]
    overall = [["System", "Cases", "Correct", "Acc@1", "Acc@3", "Acc@5", "MRR@5", "Mean (s)", "P95 (s)"]]
    for m in methods:
        a = result[m]["overall"]
        overall.append([m, a["cases"], a["correct"], *[f"{a[f'accuracy_at_{k}']:.2%}" for k in [1, 3, 5]],
                        f"{a['mrr_at_5']:.4f}", f"{a['mean_seconds']:.3f}", f"{a['p95_seconds']:.3f}"])
    lines = ["# RCAEval investigation results", "",
             "Baseline uses metric changes. Multi adds log and trace scores. Agent routes ambiguous incidents "
             "with additional telemetry to Gemini and retains local decisions elsewhere.", "",
             table(overall), "", "Accuracy@k counts a hit in the first k services. MRR@5 averages reciprocal rank "
             "with zero for a miss. Each case has equal weight. [Method and limits](flow.md)", ""]
    if "agent" in result:
        m = result["agent"]["overall"]
        lines += [f"Agent coverage is {m['cases']}/735. Recorded modes are " +
                  ", ".join(f"{v} {k}" for k,v in m["modes"].items()) + ".", ""]
    for name, change in result["paired"].items():
        lines += [f"On {change['paired']} matched incidents, {name} corrected {change['fixed']} baseline errors "
                  f"and changed {change['regressed']} correct answers to wrong ones.", ""]
    if "agent" in result:
        paired_re3 = result["paired_by_suite"]["RE3"]["agent"]
        lines += [f"On the {paired_re3['paired']} matched RE3 code faults the agent corrected "
                  f"{paired_re3['fixed']} baseline errors and introduced {paired_re3['regressed']} errors.", ""]
        intervals = [["Suite", "Service and fault groups", "Agent minus baseline @1", "95% bootstrap interval"]]
        for suite, bounds in result["accuracy_change"].items():
            if bounds:
                intervals.append([suite, bounds["groups"], f"{100*bounds['change']:+.2f} pp",
                                  f"{100*bounds['low']:+.2f} to {100*bounds['high']:+.2f} pp"])
        if len(intervals) > 1:
            lines += [table(intervals), "",
                      "Changes are in percentage points. The paired bootstrap resamples groups of repeated "
                      "service and fault combinations within each dataset 5,000 times with seed 42. "
                      "These exploratory intervals reflect case mix and exclude model variation across runs.", ""]
    if "gemini_subset" in result:
        sub = result["gemini_subset"]
        lines += ["## Cases with a completed Gemini investigation", "",
                  f"On the same {sub['agent']['cases']} cases, first-choice accuracy was " +
                  ", ".join(f"{sub[m]['accuracy_at_1']:.2%} for {m}" for m in methods) +
                  ". This subset is selected by the routing rule and successful completion.", ""]
    for field in ["suite", "dataset", "fault"]:
        rows = [[field.capitalize(), "Cases"] + [m+" @1 / @3 / MRR@5" for m in methods]]
        for label, group in data[data.method == "baseline"].groupby(field):
            cells = [label, len(group)]
            for m in methods:
                s = result[m]["by_"+field].get(label)
                cells.append(f"{s['accuracy_at_1']:.1%} / {s['accuracy_at_3']:.1%} / {s['mrr_at_5']:.3f}"
                             if s and s["cases"] == len(group) else "incomplete")
            rows.append(cells)
        lines += ["## By "+field, "", table(rows), ""]
    detail = [["System", "Macro precision", "Macro recall", "Macro F1", "Acc@2", "Median (s)", "Max (s)"]]
    for m in methods:
        a = result[m]["overall"]
        detail.append([m, *[f"{a[v]:.3f}" for v in ["macro_precision","macro_recall","macro_f1"]],
                       f"{a['accuracy_at_2']:.2%}", f"{a['median_seconds']:.3f}", f"{a['maximum_seconds']:.3f}"])
    lines += ["## Classification and latency", "", table(detail), "",
              "Macro averages give equal weight to each service present as a ground truth label. "
              "Predictions outside that set count as misses.", ""]
    if "agent" in result:
        lines += ["## Agent routing", ""]
        for mode, m in result["agent"]["by_mode"].items():
            lines += [f"- {mode} processed {m['cases']} incidents at {m['accuracy_at_1']:.2%} Accuracy@1 "
                      f"with {m['calls']} API attempts and {m['tool_calls']} executed queries."]
        lines += ["", "Queries by tool — " + ", ".join(f"{k} ({n})" for k,n in result["tools"].items()), ""]
        lines += [f"Replaying all {result['replayed_queries']} tool results in accepted agent reports "
                  "reproduced their values. The query counts also include saved plans for rejected decisions.", ""]
        if result["fallback_reasons"]:
            lines += ["Fallback reasons — " + ", ".join(f"{k} ({n})" for k,n in result["fallback_reasons"].items()), ""]
        confidence = [["Gemini confidence", "Cases", "Correct", "Accuracy@1"]]
        for level, rows in data[data["mode"] == "gemini"].groupby("confidence"):
            confidence.append([level, len(rows), int(rows.correct.sum()), f"{rows.correct.mean():.1%}"])
        if len(confidence) > 1:
            lines += [table(confidence), "", "Confidence is an ordinal model judgment. Review the observed accuracy before trusting it.", ""]
    lines += ["## Evidence and usage", ""]
    for m in methods:
        s = result[m]["overall"]
        lines.append(f"- {m} had {s['verified_facts']}/{s['evidence_facts']} primary observations match the "
                     f"source files. {s['evidence_on_true_service']:.2%} of those observations concerned the labeled service.")
    lines += ["", "For CPU, memory, disk and socket faults the primary indicator can be compared directly "
              "with the injection. Both the top service and the indicator had to match.", ""]
    for m in methods:
        s = result[m]["overall"]
        lines.append(f"- {m} matched both in {s['resource_service_and_indicator_hits']}/{s['resource_cases']} resource cases. "
                     f"The primary signal tied with another in {s['tied_resource_indicators']} cases.")
    lines += ["", "### Independent review of fault hypotheses", ""]
    for m, review in result["hypothesis_review"].items():
        rate = review["unsupported_rate"]
        rate_text = f"{rate:.2%}" if rate is not None else "unmeasured"
        lines.append(f"- {m} had {review['resolved']} resolved reviews out of {review['total']}. "
                     f"The unsupported hypothesis rate is {rate_text}.")
    u = result["usage"]
    lines += ["", "A matching value can still support a wrong diagnosis. These checks cover numeric evidence "
              "in the top service's evidence list. A semantic hallucination rate requires independent review of "
              "the hypotheses and suggested actions.", "",
              f"Gemini used {u['requests']} request attempts and {u['total_tokens']:,} reported tokens "
              f"({u['input_tokens']:,} input and {u['output_tokens']:,} candidate output). "
              f"Usage was unavailable for {u['missing_usage']} requests. Offline model cost is $0. "
              "Actual Gemini charges are unavailable. With fully free requests the marginal API cost is $0 per incident.",
              "", "Timings include local feature extraction. Completed Gemini decisions include tool time and pacing "
              "waits. Fallback timing uses recorded API durations plus local extraction, excluding backoff, pacing and "
              "tool time. Offline verification and earlier failed attempts on successful retries are excluded. "
              "This is an exploratory benchmark with known incident start times.", ""]
    if u["estimated_usd_per_incident"] is not None:
        lines += [f"Estimated cost per agent incident at the supplied rates is USD {u['estimated_usd_per_incident']:.6f} "
                  "for reported tokens.", ""]
    if "agent" in result:
        overall = result["agent"]["overall"]
        lines += [f"Across {overall['cases']} investigations, the hybrid policy averaged "
                  f"{overall['calls_per_incident']:.3f} API attempts and "
                  f"{overall['per_case_tokens']:.1f} reported tokens per incident.", "",
                  "API outcomes — " + ", ".join(f"{k} ({v})" for k,v in u["response_status"].items()), "",
                  "Reproduce the measurements with the [local run instructions](flow.md#run-and-resume-locally). "
                  "The detailed breakdown and predictions are saved in `reports/investigation_v1/metrics.json` "
                  "and `reports/investigation_v1/comparisons.csv`.", ""]
    path.write_text("\n".join(lines), encoding="utf8")


def render_incidents():
    """Rebuild local reports from checkpoints, even when a previous run stopped between writes."""
    for path in (ROOT / "agent").glob("*.json"):
        report = read(path)
        case = read(ROOT / "features" / path.name)
        if "uncertainty" not in report:
            save(path, add_uncertainty(case, report))
        path.with_suffix(".md").write_text(markdown(path.stem, case, report), encoding="utf8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rates", nargs=2, type=float, metavar=("INPUT", "OUTPUT"), help="USD per million tokens")
    args = parser.parse_args()
    frame = pd.DataFrame(observations())
    result = summary(frame, args.rates)
    render_incidents()
    save(ROOT/"metrics.json", result)
    frame.to_csv(ROOT/"comparisons.csv", index=False)
    write_report(frame, result, Path(__file__).with_name("AGENT_RESULTS.md"))
    for m in METHODS:
        if m in result:
            print(m, result[m]["overall"])
    print(result["usage"])


if __name__ == "__main__":
    main()
