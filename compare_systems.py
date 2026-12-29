"""Score saved investigations offline and refresh the shared agent report."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json

import numpy as np
import pandas as pd

from evaluate_all_baseline import REPORT, ranking_metrics, refresh_rankings, update_results
from gemini_agent import MODEL, confidence_bin, ledger, local_result
from investigator import (add_uncertainty, diagnose, markdown, needs_model, observe, options,
                          rerank, support)
from prepare_cases import DATA, OUT, ROOT, case_id, cases, read, save, signals
from sre_flow import REPORTS
from telemetry import errors, graph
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
                **ranking_metrics(rank),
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
    ece = sum(len(g)*abs(g.hit.mean()-g.p.mean()) for _, g in frame.groupby((frame.p*10).astype(int)))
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
    # Preserve fresh V3 rows when refreshing older runs.
    if (OUT/"comparisons.csv").exists():
        saved = pd.read_csv(OUT/"comparisons.csv", dtype={"key": str})
        frame = pd.concat([frame, saved[saved.system.isin(["V3", "V4", "V5"])]], ignore_index=True)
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
              f"median {part.seconds.median():.2f}s, p95 {part.seconds.quantile(.95):.2f}s")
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
                            "p95": float(np.percentile(df.elapsed_seconds, 95)), "max": float(df.elapsed_seconds.max())},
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
    mode.add_argument("--profile", choices=["v5"], help="Check the saved V5 model votes against the statistical prior")
    mode.add_argument("--re2-ob", action="store_true", help="Analyze the original 90 single-call reports")
    mode.add_argument("--original", action="store_true", help="Score the original three-system benchmark")
    parser.add_argument("--rates", nargs=2, type=float, metavar=("INPUT", "OUTPUT"),
                        help="Original benchmark USD per million tokens")
    args = parser.parse_args()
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
