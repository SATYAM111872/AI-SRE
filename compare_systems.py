"""Score saved investigations offline and refresh the shared agent report."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json

import numpy as np
import pandas as pd

from evaluate_all_baseline import REPORT, ranking_metrics, refresh_rankings, update_results
from gemini_agent import MODEL, confidence_bin, investigate_tools, ledger, local_result, tool_candidates
from investigator import (add_uncertainty, diagnose, markdown, needs_model, observe, options,
                          rerank, support)
from prepare_cases import AGENT_PROFILE, AGENT_VERSION, DATA, OUT, ROOT, case_id, cases, read, save, signals
from sre_flow import REPORTS
from telemetry import errors, extract, graph, incident_profile, profile_evidence, profile_order
from verify_evidence import audit, check_records, replay_queries

METHODS = ("baseline", "multi", "agent")


def classification(group):
    """Macro averages use services appearing as labels in this group."""
    truth, predicted = Counter(group.truth), Counter(group.prediction)
    correct = Counter(group.loc[group.correct, "truth"])
    n = len(truth)
    scores = {s: (correct[s]/max(predicted[s], 1), correct[s]/truth[s],
                  2*correct[s]/(predicted[s]+truth[s])) for s in truth}
    result = {}
    for i, name in enumerate(("precision", "recall", "f1")):
        result["macro_"+name] = sum(v[i] for v in scores.values())/n
        result["weighted_"+name] = sum(truth[s]*v[i] for s, v in scores.items())/len(group)
        result["micro_"+name] = sum(correct.values())/len(group)
    result["balanced_accuracy"] = result["macro_recall"]
    return result


def measure(group):
    rank = group["rank"]
    hits = group["correct"]
    seconds = group["seconds"]
    comparable = group[group.fault.isin(["cpu", "disk", "mem", "socket"])]
    indicator_hits = (comparable.indicator == comparable.fault.replace({"disk": "diskio"})) & comparable.correct
    return dict(cases=len(group), correct=int(hits.sum()), errors=int((~hits).sum()), **classification(group),
                resource_cases=len(comparable), resource_service_and_indicator_hits=int(indicator_hits.sum()),
                tied_resource_indicators=int(comparable.tied.sum()),
                **ranking_metrics(rank),
                evidence_facts=int(group.facts.sum()), verified_facts=int(group.verified.sum()),
                fact_accuracy=float(group.verified.sum()/group.facts.sum()) if group.facts.sum() else None,
                unsupported_fact_rate=float(1-group.verified.sum()/group.facts.sum()) if group.facts.sum() else None,
                evidence_on_true_service=float(group.loc[hits, "facts"].sum()/group.facts.sum()) if group.facts.sum() else None,
                mean_seconds=float(seconds.mean()), median_seconds=float(seconds.median()),
                p50_seconds=float(seconds.median()),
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
    return cluster_interval(rows.agent.astype(int) - rows.baseline.astype(int), "change")


def cluster_interval(diff, metric):
    """Bootstrap within each application and suite, keeping repeated injections together."""
    clusters = diff.groupby(level=["dataset", "truth", "fault"]).agg(["sum", "size"])
    rng = np.random.default_rng(42)
    totals = np.zeros((5000, 2))
    for _, block in clusters.groupby(level="dataset"):
        draws = rng.integers(0, len(block), (5000, len(block)))
        totals += block.to_numpy()[draws].sum(axis=1)
    lo, hi = np.quantile(totals[:, 0] / totals[:, 1], [.025, .975])
    return dict(groups=len(clusters), low=float(lo), high=float(hi), **{metric: float(diff.mean())})


def human_review(data, output=ROOT):
    """Preserve reviewer judgments across reruns. An edited prediction requires a new review."""
    path = output / "human_review.csv"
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


def write_report(data, result, path):
    refresh_rankings(path, original=data)
    lines = ["## Original benchmark (V1)", ""]
    if "agent" in result:
        change = result["paired"]["agent"]
        lines += [f"Across {change['paired']} matched incidents, V1 corrected {change['fixed']} "
                  f"baseline errors and introduced {change['regressed']}.", ""]
        bounds = result["accuracy_change"]["overall"]
        if bounds:
            lines += [f"The change in first-choice accuracy was {100*bounds['change']:+.2f} percentage "
                      f"points. The paired 95% bootstrap interval was {100*bounds['low']:+.2f} to "
                      f"{100*bounds['high']:+.2f} points.", ""]
        usage = result["usage"]
        lines += [f"V1 used {usage['requests']} API attempts and {usage['total_tokens']:,} reported tokens. "
                  f"Usage was unavailable for {usage['missing_usage']} requests.", ""]
        if usage["estimated_usd_per_incident"] is not None:
            lines += [f"Estimated cost per incident at the supplied rates was "
                      f"USD {usage['estimated_usd_per_incident']:.6f}.", ""]
    lines += ["Run `python compare_systems.py --original` to refresh V1. Detailed metrics, usage, "
              "evidence checks and review results remain in `reports/investigation_v1/metrics.json`."]
    update_results("benchmark", "\n".join(lines), path)


def render_incidents():
    """Rebuild local reports from checkpoints, even when a previous run stopped between writes."""
    for path in (ROOT / "agent").glob("*.json"):
        report = read(path)
        case = read(ROOT / "features" / path.name)
        if "uncertainty" not in report:
            save(path, add_uncertainty(case, report))
        path.with_suffix(".md").write_text(markdown(path.stem, case, report), encoding="utf8")


def verify_report(folder, case, report, path):
    checks = read(ROOT/"audit"/path)
    if not audit(case, report) or not all(checks.get(r["id"]) for r in report["evidence"]):
        raise ValueError(f"Failed evidence check for {path}")
    if report["mode"] == "local":
        return 0
    if report["mode"] != "gemini":
        raise ValueError(f"Unexpected route for {path}")
    start = case["start"]
    data = dict(logs=errors(folder/"logs.parquet", start, set(case["multi"]))
                if "logs" in case["sources"] else {},
                edges=graph(folder/"traces.parquet", start) if "traces" in case["sources"] else [])
    scores = support(case, data)
    _, menu = options(case, data, rerank(scores)[0])
    ids = [q["tool_id"] for q in report["queries"]]
    if (scores != report["scores"] or observe(folder, case, data, menu, ids) != report["queries"]
            or rerank(scores, report["proposal"])[0][:5] != report["ranking"]):
        raise ValueError(f"Failed replay for {path}")
    return len(ids)


def predictions(row):
    path = case_id(row.case) + ".json"
    case = read(ROOT/"features"/path)
    ranks = {"Metrics": case["baseline"][:5]}
    old = ROOT/"agent"/path
    old = read(old) if old.exists() else {}
    if old:
        ranks["V1"] = old["ranking"]
    bins = {}
    if needs_model(case):
        data = signals(DATA/row.case, case, case_id(row.case))
        scores = support(case, data)
        order, gap, _ = rerank(scores)
        ranks["Evidence"] = order[:5]
        bins["Evidence"] = confidence_bin("evidence", gap)
        if old.get("mode") == "gemini":
            proposal = old["ranking"][:len(old["decision"]["citations"])]
            ranks["Saved vote"] = old["ranking"]
            voted, gap, _ = rerank(scores, proposal)
            ranks["Replay"] = voted[:5]
            bins["Replay"] = confidence_bin("gemini", gap, proposal[0] == voted[0])
    else:
        local = local_result(case)
        ranks["Evidence"] = local["ranking"]
        bins["Evidence"] = local["confidence_bin"]
    dest = OUT/"agent"/path
    verified = 0
    if dest.exists():
        report = read(dest)
        verified = verify_report(DATA/row.case, case, report, path)
        ranks["V2 " + report["mode"]] = report["ranking"]
    return ranks, bins, verified


def calibrate(examples, groups, targets=None):
    """Exclude every repetition of the target scenario. Shrink sparse bins to the route rate."""
    counts, excluded = defaultdict(Counter), defaultdict(Counter)
    for key, bucket, hit in examples:
        for name in (bucket, bucket.split("-")[0]):
            counts[name].update(total=1, correct=int(hit))
            excluded[groups[key], name].update(total=1, correct=int(hit))
    tables = {}
    for key, group in (groups if targets is None else targets).items():
        table = {}
        for name in counts:
            if "-" in name:
                continue
            parent = counts[name] - excluded[group, name]
            if not parent["total"]:
                continue
            prior = (parent["correct"] + 1) / (parent["total"] + 2)
            for agrees in (True, False):
                for gap in (0, 1, 3):
                    bucket = confidence_bin(name, gap, agrees)
                    sample = counts.get(bucket, Counter()) - excluded[group, bucket]
                    n = sample["total"]
                    table[bucket] = dict(n=n, route_n=parent["total"],
                                         probability=round((sample["correct"] + 10*prior)/(n+10), 6))
        tables[key] = table
    return tables


def calibration_metrics(frame):
    brier = ((frame.hit-frame.p)**2).mean()
    ece = sum(len(g)*abs(g.hit.mean()-g.p.mean()) for _, g in frame.groupby((frame.p*10).astype(int).clip(upper=9)))
    return brier, ece/len(frame)


def evaluate_adaptive():
    rows, examples, groups = [], [], {}
    verified = 0
    for row in cases().itertuples(index=False):
        ranks, bins, checked = predictions(row)
        verified += checked
        key = case_id(row.case)
        truth = row.root_cause_service
        groups[key] = row.dataset, truth, row.fault
        for system, ranking in ranks.items():
            rank = ranking.index(truth)+1 if truth in ranking else 0
            bucket = bins.get(system)
            if bucket:
                examples.append((key, bucket, rank == 1))
            rows.append(dict(key=key, suite=row.suite, dataset=row.dataset, fault=row.fault,
                             system=system, top=ranking[0], rank=rank, hit=int(rank == 1),
                             rr=1/rank if rank else 0, bucket=bucket))
    calibration = calibrate(examples, groups)
    save(OUT/"calibration.json", calibration)
    for record in rows:
        record["p"] = calibration[record["key"]].get(record["bucket"], {}).get("probability")
    frame = pd.DataFrame(rows)
    # Preserve live decisions when refreshing older runs.
    if (OUT/"comparisons.csv").exists():
        saved = pd.read_csv(OUT/"comparisons.csv", dtype={"key": str})
        frame = pd.concat([frame, saved[saved.system.isin(["V3", "V4", "V5", AGENT_VERSION])]], ignore_index=True)
    frame.to_csv(OUT/"comparisons.csv", index=False)
    lines = ["## Adaptive investigation (V2)", ""]
    breakdown = []
    for system, group in frame.groupby("system", sort=False):
        for category in ("all", "suite", "dataset", "fault"):
            for label, part in ([("All", group)] if category == "all" else group.groupby(category)):
                stats = ranking_metrics(part["rank"])
                acc = [stats[f"accuracy_at_{k}"] for k in (1, 2, 3, 5)]
                breakdown.append([system, category, label, len(part), *acc, part.rr.mean()])
    pd.DataFrame(breakdown, columns=["system", "by", "group", "n", "acc1", "acc2", "acc3", "acc5",
                                    "mrr5"]).to_csv(OUT/"breakdown.csv", index=False)
    # Keep calibration diagnostics available without mixing them into the system comparison.
    for system, group in frame.dropna(subset=["p"]).groupby("system"):
        brier, ece = calibration_metrics(group)
        print(f"{system} calibration over {len(group)} cases, Brier {brier:.4f}, ECE {ece:.2%}")
    ledger = OUT/"requests.jsonl"
    events = [json.loads(line) for line in ledger.read_text().splitlines()] if ledger.exists() else []
    starts = sum(e["event"] == "start" for e in events)
    responses = [e for e in events if e["event"] == "end"]
    n = frame.system.str.startswith("V2 ").sum()
    lines += [f"{n} of {len(groups)} V2 reports complete. {len(groups)-n} outstanding. "
              f"{starts} API attempts, {sum(e['status']=='200' for e in responses)} valid responses "
              f"and {sum(e.get('tokens') or 0 for e in responses)} reported tokens. "
              "No monetary cost is inferred from token counts.", "",
              f"All {n} completed V2 reports passed citation and measurement checks. "
              f"All {verified} live tool results matched a local replay from the source files. "
              "This checks reproducibility, not whether an inferred cause is correct.", "",
              "Run `python compare_systems.py` to regenerate these tables. Per-case results and "
              "dataset and fault breakdowns are in reports/investigation_v2/.", ""]
    refresh_rankings(REPORT, adaptive=frame)
    update_results("adaptive", "\n".join(lines))
    print("\n".join(lines))


AGENT = OUT/AGENT_PROFILE


def agent_case(row, requests):
    """Reconstruct the decision from raw files and frozen replies. No live budget is supplied."""
    key = case_id(row.case)
    path = AGENT/"agent"/(key+".json")
    report = read(path)
    folder = DATA/row.case
    case = extract(folder, int(row.inject_time))
    routed = needs_model(case)
    profile = incident_profile(folder, case)
    order, method = profile_order(case, profile)
    case = profile_evidence(case, profile)
    checks = check_records(folder, case["start"], report["evidence"])
    if (report["incident_id"] != key or report["incident_start_unix"] != case["start"]
            or not audit(case, report) or not all(checks.values()) or report["statistical_order"] != order[:5]
            or report["statistical_method"] != method or report["mode"] != ("gemini" if routed else "local")):
        raise ValueError(f"Invalid report or route {key}")
    queries = report.get("queries", [])
    decisions = report.get("history", {})
    if routed:
        replay = investigate_tools(folder, case, profile, order, method, key, None, AGENT)
        replay["decision"]["confidence"] = replay["confidence"]
    else:
        replay = diagnose(dict(case, baseline=order), method="baseline")
    for field, value in replay.items():
        if field not in ("tool_seconds", "confidence_bin") and report[field] != value:
            raise ValueError(f"Investigation replay failed for {key} at {field}")
    if len(report.get("tool_seconds", [])) != len(queries) or (not routed and decisions):
        raise ValueError(f"Unexpected tool history for {key}")
    truth = row.root_cause_service
    rank = report["ranking"]
    v5 = OUT/"v5"/"agent"/path.name
    previous = read(v5) if v5.exists() else None
    if previous and (previous["mode"] != report["mode"] or previous["statistical_order"] != order[:5]):
        raise ValueError(f"V5 comparison mismatch for {key}")
    names = {q["id"]: q["service"] for q in queries}
    first = decisions.get("inspect", {})
    last = decisions.get("resolve", first)
    answers = [e for e in requests if e["event"] == "end"]
    measured = [q["result"].get("values", {}) if q["tool"] == "window" else q["result"] for q in queries]
    result = dict(system=AGENT_VERSION, incident=key, suite=row.suite, dataset=row.dataset, fault=row.fault, truth=truth,
                  prediction=rank[0], rank=rank.index(truth)+1 if truth in rank else 0, correct=rank[0]==truth,
                  mode=report["mode"], confidence=report["confidence"], prior_method=method, prior=order[0],
                  prior_rank=order.index(truth)+1 if truth in order[:5] else 0,
                  previous=previous["ranking"][0] if previous else None,
                  initial=names[first["first"]] if first else order[0], stop=report.get("stop", "local"),
                  initial_p=first["probability"]/100 if first else None,
                  empty_followup="resolve" in decisions and not measured[-1],
                  p=last["probability"]/100 if last else None, hypothesis=report["fault_hypothesis"],
                  indicator=report["root_cause_indicator"], tied=bool(report["tied_indicators"]),
                  facts=len(report["evidence"]), verified=sum(checks.values()), sources="+".join(case["sources"]),
                  offered=truth in tool_candidates(case, order) if routed else False,
                  fact_sources="|".join(r["source"] for r in report["evidence"]),
                  tool_calls=len(queries), services=len(set(names.values())), tools="|".join(q["tool"] for q in queries),
                  checks=" / ".join(f"{q['tool']} for {q['service']}" for q in queries),
                  useful_results=sum(map(bool, measured)), investigated=truth in names.values(),
                  cited=truth in [names[last[k]] for k in ("first","second")] if last else False,
                  first_pair_hit=truth in list(names.values())[:2],
                  citation_matches=sum(names[last[k]]==rank[i] for i,k in enumerate(("first","second"))) if last else 0,
                  empty_lead=bool(last and not measured[list(names).index(last["first"])]),
                  model_hypothesis=last.get("cause"), explanation=last.get("explanation"),
                  action=report["recommended_action"],
                  followup="resolve" in decisions, rounds=len(decisions), seconds=report["run_seconds"],
                  tool_seconds=sum(report.get("tool_seconds", [])), calls=sum(e["event"]=="start" for e in requests),
                  failures=sum(e["status"]!="200" for e in answers),
                  request_span_seconds=max(e["time"] for e in requests)-min(e["time"] for e in requests)
                                       if requests else None,
                  api_seconds=sum(e["seconds"] for e in answers),
                  tokens=sum(e.get("tokens") or 0 for e in answers))
    tools = [dict(system=AGENT_VERSION, incident=key, position=i+1, tool=q["tool"], service=q["service"],
                  target_hit=q["service"]==truth, nonempty=bool(measured[i]),
                  cited=q["id"] in (last["first"], last["second"]), seconds=report["tool_seconds"][i])
             for i, q in enumerate(queries)]
    return result, tools


def paired_changes(frame, column):
    old = frame[column]
    matched = frame[old.notna()]
    old = matched[column]
    good = old == matched.truth
    fixed = int((~good & matched.correct).sum())
    lost = int((good & ~matched.correct).sum())
    return dict(n=len(matched), previous_correct=int(good.sum()), changed=int((old != matched.prediction).sum()),
                fixed=fixed, regressed=lost, net=fixed-lost,
                correction_rate=fixed/int((~good).sum()) if not good.all() else None,
                regression_rate=lost/int(good.sum()) if good.any() else None)


def agent_metrics(frame):
    result = measure(frame)
    ranks = frame["rank"]
    facts = Counter(s for record in frame.fact_sources for s in record.split("|"))
    result["accuracy_at_4"] = float(ranks.between(1, 4).mean())
    result.update(avg_at_5=sum(result[f"accuracy_at_{k}"] for k in range(1, 6))/5,
                  rank_histogram=ranks.value_counts().to_dict(),
                  mean_rank_when_found=float(ranks[ranks>0].mean()) if (ranks>0).any() else None,
                  misses_at_5=int(ranks.eq(0).sum()),
                  ndcg_at_5=float((1/np.log2(1+ranks.where(ranks>0))).fillna(0).mean()),
                  facts_by_source=dict(facts),
                  resource_joint_accuracy=(result["resource_service_and_indicator_hits"]/result["resource_cases"]
                                           if result["resource_cases"] else None),
                  reports_with_action=int(frame.action.fillna("").ne("").sum()),
                  reports_with_failures=int((frame.failures>0).sum()),
                  failed_attempts=int(frame.failures.sum()),
                  fallback_count=int(frame["mode"].eq("fallback").sum()),
                  prior_ranking=ranking_metrics(frame.prior_rank),
                  versus_statistics=paired_changes(frame, "prior"), versus_v5=paired_changes(frame, "previous"),
                  p90_seconds=float(frame.seconds.quantile(.9)), p99_seconds=float(frame.seconds.quantile(.99)))
    agent = frame[frame["mode"]=="gemini"].copy()
    if len(agent):
        brier, ece = calibration_metrics(agent.assign(hit=agent.correct.astype(int)))
        p = agent.p.clip(1e-12, 1-1e-12)
        bins = agent.groupby((agent.p*10).astype(int).clip(upper=9))
        accepted = agent[agent.stop=="conclude"]
        escalated = agent[agent.stop=="human_review"]
        errors = agent[~agent.correct]
        # Probability that a correct diagnosis outranks an error in confidence, with half credit for ties.
        hits = len(agent)-len(errors)
        auc = ((agent.p.rank()[agent.correct].sum()-hits*(hits+1)/2)/(hits*len(errors))
               if hits and len(errors) else None)
        failures = dict(outside_menu=int((~errors.offered).sum()),
                        never_queried=int((errors.offered & ~errors.investigated).sum()),
                        queried_but_not_cited=int((errors.investigated & ~errors.cited).sum()),
                        ranked_second=int(errors.cited.sum()))
        spans = agent.request_span_seconds.dropna()
        result["investigation"] = dict(
            n=len(agent), initial_correct=int((agent.initial==agent.truth).sum()),
            error_stage=failures, override_rate=float((agent.prior!=agent.prediction).mean()),
            median_request_span_seconds=float(spans.median()) if len(spans) else None,
            p50_request_span_seconds=float(spans.median()) if len(spans) else None,
            p95_request_span_seconds=float(spans.quantile(.95)) if len(spans) else None,
            explanation_coverage=float(agent.explanation.fillna("").ne("").mean()),
            followups=int(agent.followup.sum()), followup_changes=paired_changes(agent[agent.followup], "initial"),
            empty_followups=int(agent.empty_followup.sum()),
            increased_confidence_after_empty_followup=int((agent.empty_followup & (agent.p>agent.initial_p)).sum()),
            stop_reasons=agent.stop.value_counts().to_dict(), candidate_recall=float(agent.offered.mean()),
            true_service_queried=float(agent.investigated.mean()), true_service_cited=float(agent.cited.mean()),
            first_pair_recall=float(agent.first_pair_hit.mean()), empty_lead_citations=int(agent.empty_lead.sum()),
            citation_service_match_rate=float(agent.citation_matches.sum()/(2*len(agent))),
            queries_on_new_true_service=int((agent.investigated & ~agent.first_pair_hit).sum()),
            followup_rate=float(agent.followup.mean()), mean_services=float(agent.services.mean()),
            human_review_rate=float(len(escalated)/len(agent)),
            error_detection_rate=float((errors.stop=="human_review").mean()) if len(errors) else None,
            review_precision=float((~escalated.correct).mean()) if len(escalated) else None,
            conclusive_accuracy=float(accepted.correct.mean()) if len(accepted) else None,
            incorrect_conclusions=int((~accepted.correct).sum()),
            errors_sent_for_review=int((~escalated.correct).sum()),
            high_confidence_errors=int(((agent.p>=.8) & ~agent.correct).sum()),
            hypotheses=agent.model_hypothesis.value_counts().to_dict(),
            two_services_checked=float((agent.services>=2).mean()), tools_per_case=float(agent.tool_calls.mean()),
            successful_rounds=int(agent.rounds.sum()), mean_rounds=float(agent.rounds.mean()),
            verified_queries=int(agent.tool_calls.sum()), nonempty_results=int(agent.useful_results.sum()),
            nonempty_rate=float(agent.useful_results.sum()/agent.tool_calls.sum()),
            mean_model_confidence=float(agent.p.mean()), brier=float(brier), ece_10=float(ece),
            confidence_auroc=auc,
            binary_log_loss=float(-np.where(agent.correct, np.log(p), np.log1p(-p)).mean()),
            reliability_bins={int(k):dict(n=len(g), accuracy=float(g.correct.mean()), confidence=float(g.p.mean()))
                              for k,g in bins},
            mean_tool_seconds=float(agent.tool_seconds.mean()), tool_sequences=agent.tools.value_counts().to_dict())
    return result


def agent_progress():
    """Read completed reports atomically while the workers are running."""
    rows = []
    for row in cases().itertuples(index=False):
        path = AGENT/"agent"/(case_id(row.case)+".json")
        if path.exists():
            r = read(path)
            rows.append(dict(route=r["mode"], correct=r["ranking"][0]==row.root_cause_service,
                             prior=r["statistical_order"][0]==row.root_cause_service, stop=r.get("stop","local"),
                             followup="resolve" in r.get("history", {})))
    print(f"{AGENT_VERSION} · {len(rows)}/735 reports complete")
    if rows:
        d = pd.DataFrame(rows)
        print(d.groupby("route").agg({"correct":["size","sum","mean"],"prior":"sum","followup":"sum"}))
        print(f"Completed accuracy {d.correct.sum()}/{len(d)} ({d.correct.mean():.2%})", Counter(d.stop))
    path = AGENT/"requests.jsonl"
    if path.exists():
        events = [json.loads(s) for s in path.read_text().splitlines() if s.endswith("}")]
        print("API", Counter(e.get("status","attempts") for e in events))
    print("Unresolved", Counter(read(p)["reason"] for p in (AGENT/"pending").glob("*.json")
                                if not (AGENT/"agent"/p.name).exists()))


def evaluate_agent(rates=None):
    from concurrent.futures import ThreadPoolExecutor
    events = defaultdict(list)
    ledger_path = AGENT/"requests.jsonl"
    for line in ledger_path.read_text().splitlines() if ledger_path.exists() else []:
        event = json.loads(line)
        events[event["key"]].append(event)
    catalog = list(cases().itertuples(index=False))
    ready = [r for r in catalog if (AGENT/"agent"/(case_id(r.case)+".json")).exists()]
    if not ready:
        raise ValueError("No completed agent reports")
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda row: agent_case(row, events[case_id(row.case)]), ready))
    frame = pd.DataFrame([row for row, _ in results])
    tools = pd.DataFrame([q for _, group in results for q in group])
    result = dict(system=AGENT_VERSION, expected=len(catalog), completed=len(ready), pending=len(catalog)-len(ready),
                  completion_rate=len(ready)/len(catalog), correct_over_catalog=int(frame.correct.sum())/len(catalog),
                  model=MODEL, overall=agent_metrics(frame), tools={}, api={}, intervals={})
    for field in ("suite", "dataset", "fault", "truth", "confidence", "mode", "sources", "prior_method", "stop"):
        result["by_"+field] = {name: agent_metrics(g) for name, g in frame.groupby(field)}
    reviews = frame[frame["mode"]=="gemini"]
    result["reviews_by_suite"] = {name: agent_metrics(g) for name, g in reviews.groupby("suite")}
    result["reviews_by_fault"] = {name: agent_metrics(g) for name, g in reviews.groupby("fault")}
    for name, group in tools.groupby("tool") if len(tools) else []:
        result["tools"][name] = dict(calls=len(group), incidents=group.incident.nunique(),
            nonempty=int(group.nonempty.sum()), share=float(len(group)/len(tools)),
            on_true_service=int(group.target_hit.sum()), cited=int(group.cited.sum()),
            mean_seconds=float(group.seconds.mean()), p50_seconds=float(group.seconds.median()),
            p95_seconds=float(group.seconds.quantile(.95)))
    for name, group in [("all", frame), ("gemini", reviews), *frame.groupby("suite")]:
        if group.empty:
            continue
        indexed = group.set_index(["dataset", "truth", "fault", "incident"], drop=False)
        correct = indexed.correct.astype(int)
        intervals = {"accuracy": cluster_interval(correct, "accuracy")}
        for col in ("prior", "previous"):
            valid = indexed[col].notna()
            if valid.any():
                delta = correct - (indexed[col]==indexed.truth).astype(int)
                intervals[col] = cluster_interval(delta[valid], "change")
        result["intervals"][name] = intervals
    log = [e for entries in events.values() for e in entries]
    for stage in ["all", *sorted({e["stage"] for e in log})]:
        batch = [e for e in log if stage=="all" or e["stage"]==stage]
        starts = [e for e in batch if e["event"]=="start"]
        ends = [e for e in batch if e["event"]=="end"]
        counts = Counter(e["status"] for e in ends)
        tokens = sum(e.get("tokens") or 0 for e in ends)
        inputs = sum(e.get("input_tokens") or 0 for e in ends)
        seconds = pd.Series([e["seconds"] for e in ends], dtype=float)
        estimate = (inputs*rates[0]+(tokens-inputs)*rates[1])/1e6 if rates else None
        result["api"][stage] = dict(attempts=len(starts), statuses=dict(counts),
            failed_attempts=len(ends)-counts["200"],
            incidents=len({e["key"] for e in starts}),
            with_errors=len({e["key"] for e in ends if e["status"]!="200"}),
            elapsed_seconds=max(e["time"] for e in batch)-min(e["time"] for e in batch) if batch else None,
            request_seconds=float(seconds.sum()),
            quota_events=dict(Counter(e["quota"] for e in ends if e.get("quota"))),
            error_rate=1-counts["200"]/len(starts) if starts else None,
            success_rate=counts["200"]/len(starts) if starts else None,
            retries=len(starts)-len({(e["key"], e["stage"]) for e in starts}),
            by_slot=dict(Counter(e["slot"] for e in starts)), unfinished=len(starts)-len(ends),
            input_tokens=inputs, output_tokens=sum(e.get("output_tokens") or 0 for e in ends),
            tokens=tokens, missing_usage=len(starts)-sum(e.get("tokens") is not None for e in ends),
            mean_seconds=float(seconds.mean()) if len(seconds) else None,
            p99_seconds=float(seconds.quantile(.99)) if len(seconds) else None,
            median_seconds=float(seconds.median()) if len(seconds) else None,
            p50_seconds=float(seconds.median()) if len(seconds) else None,
            p95_seconds=float(seconds.quantile(.95)) if len(seconds) else None,
            estimated_usd=estimate, estimated_usd_per_incident=estimate/len(frame) if rates else None)
    result["rates_per_million"] = rates
    result["actual_billing_usd"] = None
    result["human_review"] = human_review(pd.concat([
        frame.assign(method=AGENT_VERSION), frame.assign(method="action", hypothesis=frame.action),
        reviews.assign(method="explanation", hypothesis=reviews.explanation),
        reviews.assign(method="tool_selection", hypothesis=reviews.checks),
        reviews.assign(method="stop", hypothesis=reviews.stop)
    ], ignore_index=True), AGENT)
    frame.to_csv(AGENT/"cases.csv", index=False)
    tools.to_csv(AGENT/"tools.csv", index=False)
    pd.crosstab(frame.truth, frame.prediction).to_csv(AGENT/"confusion.csv")
    save(AGENT/"metrics.json", result)
    print(f"Verified {len(ready)}/{len(catalog)} {AGENT_VERSION} reports")
    print(frame.groupby(["mode", "suite"]).correct.agg(["size","sum","mean"]))
    print(result["overall"], result["api"]["all"])


def evaluate_profile(version):
    """Compare saved decisions with the statistical prior on identical incident IDs."""
    output = OUT/version
    records = []
    for row in cases().itertuples(index=False):
        key = case_id(row.case)
        path = output/"agent"/(key+".json")
        if not path.exists():
            continue
        report = read(path)
        order = report["ranking"]
        prior = report["statistical_order"]
        first = report.get("initial", prior)
        if report["mode"] == "gemini":
            rounds = read(output/"rounds"/path.name)
            for vote in report["reviews"]:
                if vote["role"] not in rounds:
                    raise ValueError(f"Missing model decision for {key}")
            if (rounds[report["reviews"][-1]["role"]]["ranking"] != order
                    or rounds[report["reviews"][0]["role"]]["ranking"] != first):
                raise ValueError(f"Model vote mismatch for {key}")
        elif report["mode"] != "local" or order != prior:
            raise ValueError(f"Unexpected route or ranking for {key}")
        truth = row.root_cause_service
        records.append(dict(key=key, route=report["mode"], suite=row.suite, fault=row.fault,
                            method=report["statistical_method"], prior=prior[0] == truth,
                            initial=first[0] == truth, final=order[0] == truth,
                            seconds=report["run_seconds"]))
    frame = pd.DataFrame(records)
    if frame.empty:
        raise ValueError(f"No reports for {version}")
    print(f"{version.upper()} completed {len(frame)}/735")
    print(frame.groupby(["route", "suite"])[["prior", "initial", "final"]].sum())
    for name, part in [("All", frame), *frame.groupby("route")]:
        print(f"{name} {part.final.sum()}/{len(part)} ({part.final.mean():.2%}), "
              f"P50 {part.seconds.median():.2f}s, P95 {part.seconds.quantile(.95):.2f}s")
        for step in ("prior", "initial"):
            fixed = (~part[step] & part.final).sum()
            lost = (part[step] & ~part.final).sum()
            print(f"Compared with {step}, fixed {fixed}, regressed {lost}")
    print("Errors by fault", frame[~frame.final].fault.value_counts().to_dict())
    path = output/"requests.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    print("API attempts", sum(e["event"] == "start" for e in events),
          Counter(e["status"] for e in events if e["event"] == "end"),
          "reported tokens", sum(e.get("tokens") or 0 for e in events))


def evaluate_re2_ob():
    """Score the original one-call RE2-OB experiment from its saved predictions."""
    index = pd.read_parquet(DATA / "cases.parquet")
    index = index[index.dataset == "RE2-OB"].set_index("case")
    attempts = [json.loads(line) for line in (REPORTS/"re2_ob_evaluation.jsonl").read_text(encoding="utf8").splitlines()]
    saved = {row["case"]: row for row in attempts}
    records = []
    for case, label in index.iterrows():
        if case not in saved:
            continue
        opaque = case_id(case)
        report = read(REPORTS / f"{opaque}.json")
        ranking = [item["service"] for item in report["ranking"]]
        review = report.get("gemini_review")
        refs = {item["reference"] for candidate in report["ranking"] for item in candidate["evidence"]}
        refs.update(item["reference"] for item in report["trace_summary"][:5])
        refs.update(item["reference"] for item in report["log_summary"][:5])
        cited = review.get("evidence_references", []) if review else []
        records.append({"case": case, "fault": label.fault, "truth": label.root_cause_service,
                        "baseline_top": ranking[0] if ranking else None,
                        "baseline_rank": ranking.index(label.root_cause_service) + 1 if label.root_cause_service in ranking else None,
                        "gemini_top": review.get("top_service") if review else None,
                        "gemini_correct": review.get("top_service") == label.root_cause_service if review else None,
                        "citations": len(cited), "valid_citations": sum(ref in refs for ref in cited),
                        "elapsed_seconds": saved[case]["elapsed_seconds"],
                        "prompt_tokens": saved[case].get("prompt_tokens"),
                        "output_tokens": saved[case].get("output_tokens")})
    df = pd.DataFrame(records)
    if df.empty:
        raise RuntimeError("No saved cases")
    gemini = df[df.gemini_top.notna()]
    rank = df.baseline_rank

    def top_choice(group, field):
        if group.empty:
            return None
        sample = group.assign(prediction=group[field], correct=group.truth == group[field])
        return dict(correct=int(sample.correct.sum()), accuracy=float(sample.correct.mean()),
                    **classification(sample))

    def by(field):
        return {name: dict(cases=len(group), baseline_accuracy_at_1=float((group.baseline_rank == 1).mean()),
                           gemini_accuracy_at_1=float(group.gemini_correct.mean()) if group.gemini_top.notna().any() else None)
                for name, group in df.groupby(field)}

    values = {
        "cases_completed": len(df), "cases_expected": len(index), "gemini_completed": len(gemini),
        "baseline": {
            **ranking_metrics(rank),
            "mean_rank_when_found": float(rank.mean()) if rank.notna().any() else None},
        "gemini": {"accuracy_at_1": float(gemini.gemini_correct.mean()) if len(gemini) else None,
                   "citations_total": int(gemini.citations.sum()),
                   "citation_reference_validity": float(gemini.valid_citations.sum() / gemini.citations.sum()) if gemini.citations.sum() else None,
                   "prompt_tokens_total": int(gemini.prompt_tokens.fillna(0).sum()),
                   "output_tokens_total": int(gemini.output_tokens.fillna(0).sum())},
        "runtime_seconds": {"mean": float(df.elapsed_seconds.mean()), "median": float(df.elapsed_seconds.median()),
                            "p50": float(df.elapsed_seconds.median()), "p95": float(np.percentile(df.elapsed_seconds, 95)),
                            "max": float(df.elapsed_seconds.max())},
        "by_fault": by("fault"), "by_service": by("truth")}
    values["baseline"]["classification"] = top_choice(df, "baseline_top")
    values["gemini"]["classification"] = top_choice(gemini, "gemini_top")
    values["comparison"] = {
        "same_top_choice": int((gemini.baseline_top == gemini.gemini_top).sum()),
        "gemini_fixed_baseline_error": int(((gemini.baseline_top != gemini.truth) & (gemini.gemini_top == gemini.truth)).sum()),
        "gemini_changed_correct_baseline": int(((gemini.baseline_top == gemini.truth) & (gemini.gemini_top != gemini.truth)).sum())}
    values["gemini"]["request_attempts"] = sum(row["gemini_status"] != "not_requested" for row in attempts)
    values["gemini"]["failed_attempts"] = sum(row["gemini_status"].startswith("error:") for row in attempts)
    runtime_path = REPORTS / "baseline_runtime.json"
    if runtime_path.exists():
        values["baseline_runtime_seconds"] = json.loads(runtime_path.read_text(encoding="utf-8"))
    save(REPORTS/"detailed_metrics.json", values)
    df.to_csv(REPORTS / "case_metrics.csv", index=False)
    print(json.dumps(values, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--progress", action="store_true", help="Inspect the running agent without replay or API calls")
    mode.add_argument("--"+AGENT_PROFILE, "--agent", dest="agent", action="store_true",
                      help=f"Replay {AGENT_VERSION} decisions and measure agent behavior")
    mode.add_argument("--profile", choices=["v5"], help="Check the saved V5 model votes against the statistical prior")
    mode.add_argument("--re2-ob", action="store_true", help="Analyze the original 90 single-call reports")
    mode.add_argument("--original", action="store_true", help="Score the original three-system benchmark")
    parser.add_argument("--rates", nargs=2, type=float, metavar=("INPUT", "OUTPUT"),
                        help=f"USD per million tokens for --{AGENT_PROFILE} or --original")
    args = parser.parse_args()
    if args.progress:
        return agent_progress()
    if args.agent:
        return evaluate_agent(args.rates)
    if args.profile:
        evaluate_profile(args.profile)
        return
    if args.re2_ob:
        if args.rates:
            parser.error("--rates applies to the original 735-case benchmark")
        evaluate_re2_ob()
        return
    if not args.original and args.rates is None:
        evaluate_adaptive()
        return
    frame = pd.DataFrame(observations())
    result = summary(frame, args.rates)
    render_incidents()
    save(ROOT/"metrics.json", result)
    frame.to_csv(ROOT/"comparisons.csv", index=False)
    write_report(frame, result, REPORT)
    for m in METHODS:
        if m in result:
            print(m, result[m]["overall"])
    print(result["usage"])


if __name__ == "__main__":
    main()
