"""Run the same metric-only anomaly ranker over every RCAEval case."""

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from prepare_cases import AGENT_VERSION, ROOT as ORIGINAL, OUT as ADAPTIVE, case_id, cases
from sre_flow import DATA, REPORTS
from telemetry import metric_records, rank, rank_relative


OUT = REPORTS / "all_baseline_cases.jsonl"


def rank_case(case_dir, inject_time):
    return rank(metric_records(case_dir, inject_time))


def evaluate():
    catalog = pd.read_parquet(DATA / "cases.parquet")
    if len(catalog) != 735:
        raise RuntimeError(f"Expected 735 indexed cases, found {len(catalog)}")
    REPORTS.mkdir(exist_ok=True)
    completed = {}
    if OUT.exists():
        for line in OUT.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            completed[row["case"]] = row
    with OUT.open("a", encoding="utf-8") as output:
        for number, row in enumerate(catalog.itertuples(index=False), 1):
            if row.case in completed:
                continue
            case_dir = DATA / row.case
            started = time.perf_counter()
            try:
                ranking = rank_case(case_dir, int(row.inject_time))
                truth_rank = ranking.index(row.root_cause_service) + 1 if row.root_cause_service in ranking else None
                result = {"case": row.case, "dataset": row.dataset, "suite": row.suite,
                          "fault": row.fault, "truth": row.root_cause_service,
                          "ranking": ranking[:10], "truth_rank": truth_rank, "error": None}
            except (OSError, ValueError, KeyError) as exc:
                result = {"case": row.case, "dataset": row.dataset, "suite": row.suite,
                          "fault": row.fault, "truth": row.root_cause_service,
                          "ranking": [], "truth_rank": None, "error": str(exc)[:200]}
            result["seconds"] = round(time.perf_counter() - started, 3)
            output.write(json.dumps(result) + "\n")
            output.flush()
            completed[row.case] = result
            if number % 25 == 0 or result["error"]:
                print(f"{number}/735 {row.dataset}: error={result['error']}", flush=True)
    print(f"Saved {len(completed)} baseline results to {OUT}")


def ranking_metrics(ranks):
    """Count missing predictions as misses, including a zero reciprocal rank."""
    ranks = pd.to_numeric(ranks, errors="raise")
    return {**{f"accuracy_at_{k}": float(ranks.between(1, k).fillna(False).mean()) for k in (1, 2, 3, 5)},
            "mrr_at_5": float((1 / ranks.where(ranks.between(1, 5))).fillna(0).mean())}


def metrics(group):
    return {"cases": len(group), "processed": int(group.error.isna().sum()),
            **ranking_metrics(group.truth_rank),
            "p50_seconds": float(group.seconds.median()), "p95_seconds": float(np.percentile(group.seconds, 95)),
            "mean_seconds": float(group.seconds.mean())}


SUITES = ("All", "RE1", "RE2", "RE3")
REPORT = Path(__file__).with_name("AGENT_RESULTS.md")


def ranking_sections(original, adaptive):
    """Publish one score per system only when the same incident IDs are covered."""
    baseline = original[original.method == "baseline"].rename(columns={"incident": "key"})
    if baseline.empty:
        baseline = adaptive[adaptive.system == "Metrics"]
    v1 = original[original.method == "agent"].rename(columns={"incident": "key"})
    if v1.empty:
        v1 = adaptive[adaptive.system == "V1"]
    v2 = adaptive[adaptive.system.isin(["V2 local", "V2 gemini"])]
    v3 = adaptive[adaptive.system == "V3"]
    systems = [("Baseline", baseline), ("V1", v1), ("V2", v2), ("V3", v3)]
    for version in ("V4", "V5", AGENT_VERSION):
        finished = adaptive[adaptive.system == version]
        if len(finished):
            systems.append((version, finished))
    reference = baseline
    if reference.empty and not adaptive.empty:
        catalog = cases()
        reference = catalog.assign(key=catalog.case.map(case_id))
    lines = []
    for suite in SUITES:
        scope = reference if suite == "All" else reference[reference.suite == suite]
        expected = scope.set_index(["suite", "key"]).index
        lines += [f"## {suite}", "",
                  "| System | Correct / cases | Acc@1 | Acc@2 | Acc@3 | Acc@5 | MRR@5 |",
                  "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
        progress = []
        for name, frame in systems:
            part = frame if suite == "All" else frame[frame.suite == suite]
            ranks = part.set_index(["suite", "key"])["rank"]
            if not ranks.index.is_unique:
                raise ValueError(f"Duplicate {name} predictions in {suite}")
            if not ranks.index.isin(expected).all():
                raise ValueError(f"{name} has incidents outside the baseline for {suite}")
            if not len(expected) or len(ranks) != len(expected):
                lines.append(f"| {name} | Pending | - | - | - | - | - |")
                progress.append(f"{name} has completed {len(ranks)}/{len(expected)} cases. "
                                f"{len(expected)-len(ranks)} remain.")
                continue
            stats = ranking_metrics(ranks)
            scores = " | ".join(f"{stats[f'accuracy_at_{k}']:.2%}" for k in (1, 2, 3, 5))
            lines.append(f"| {name} | {ranks.eq(1).sum()}/{len(ranks)} | {scores} | {stats['mrr_at_5']:.4f} |")
        lines += [""] + ([" ".join(progress), ""] if progress else [])
    return "\n".join(lines)


def record_live(rows):
    """Publish only newly finished live decisions. Never reconstruct old predictions."""
    if not rows:
        return
    path = ADAPTIVE/"comparisons.csv"
    live = pd.DataFrame(rows)
    frame = live
    if path.exists():
        previous = pd.read_csv(path, dtype={"key": str})
        keys = pd.MultiIndex.from_frame(previous[["system", "key"]])
        replace = keys.isin(pd.MultiIndex.from_frame(live[["system", "key"]]))
        frame = pd.concat([previous[~replace], live], ignore_index=True)
    if frame[frame.system.isin(live.system)].duplicated(["system", "key"]).any():
        raise ValueError("Duplicate incident in live results")
    temp = path.with_suffix(".tmp")
    frame.to_csv(temp, index=False)
    temp.replace(path)
    refresh_rankings(adaptive=frame)
    print("New results", live.groupby(["system", "route"]).hit.agg(["size", "sum"]))


def refresh_rankings(path=REPORT, *, original=None, adaptive=None):
    if original is None:
        source = ORIGINAL/"comparisons.csv"
        original = (pd.read_csv(source) if source.exists() else
                    pd.DataFrame(columns=["method", "incident", "rank", "suite"]))
    if adaptive is None:
        source = ADAPTIVE/"comparisons.csv"
        adaptive = (pd.read_csv(source) if source.exists() else
                    pd.DataFrame(columns=["system", "key", "rank", "suite"]))
    content = ranking_sections(original, adaptive)
    update_results("rankings", content, path)
    if path == REPORT:
        for name in ("README.md", "flow.md", "ALL_DATASET_EVALUATION.md"):
            target = path.with_name(name)
            if target.exists() and "<!-- rankings:start -->" in target.read_text(encoding="utf8"):
                update_results("rankings", content, target)


def update_results(section, content, path=REPORT):
    """Refresh one generated block without overwriting other runs or hand-written notes."""
    start, end = (f"<!-- {section}:{tag} -->" for tag in ("start", "end"))
    document = path.read_text(encoding="utf8") if path.exists() else "# RCAEval investigation results\n"
    if start not in document and end not in document:
        document = f"{document.rstrip()}\n\n{start}\n{end}\n"
    if document.count(start) != 1 or document.count(end) != 1 or document.index(start) > document.index(end):
        raise ValueError(f"Check section markers for {section} in {path.name}")
    before, _, rest = document.partition(start)
    _, _, after = rest.partition(end)
    updated = f"{before}{start}\n\n{content.strip()}\n\n{end}{after}"
    if updated != document:
        path.write_text(updated, encoding="utf8")


def summarize():
    rows = [json.loads(line) for line in OUT.read_text(encoding="utf-8").splitlines()]
    frame = pd.DataFrame(rows)
    if len(frame) != 735 or frame.case.nunique() != 735:
        raise RuntimeError(f"Expected 735 distinct cases, got {len(frame)} rows and {frame.case.nunique()} IDs")
    output = {"overall": metrics(frame),
              "by_suite": {name: metrics(group) for name, group in frame.groupby("suite")},
              "by_dataset": {name: metrics(group) for name, group in frame.groupby("dataset")},
              "by_fault": {name: metrics(group) for name, group in frame.groupby("fault")},
              "errors": frame.loc[frame.error.notna(), ["case", "error"]].to_dict("records")}
    (REPORTS / "all_baseline_summary.json").write_text(json.dumps(output, indent=2), encoding="utf-8")
    baseline = pd.DataFrame(dict(method="baseline", incident=frame.case.map(case_id),
                                 rank=frame.truth_rank, suite=frame.suite))
    previous = ORIGINAL/"comparisons.csv"
    if previous.exists():
        saved = pd.read_csv(previous)
        baseline = pd.concat([baseline, saved[saved.method == "agent"]], ignore_index=True)
    refresh_rankings(original=baseline)
    print(json.dumps(output, indent=2))


def compare_relative():
    """Recompute both statistical methods without touching historical reports."""
    rows = []
    catalog = pd.read_parquet(DATA / "cases.parquet")
    if len(catalog) != 735 or catalog.case.nunique() != 735:
        raise ValueError("Expected 735 distinct incidents")
    for case in catalog.itertuples(index=False):
        records = metric_records(DATA / case.case, int(case.inject_time))
        row = dict(suite=case.suite, fault=case.fault)
        for name, method in (("baseline", rank), ("relative", rank_relative)):
            order = method(records)
            truth = case.root_cause_service
            row[name] = order.index(truth) + 1 if truth in order else 0
        rows.append(row)
    frame = pd.DataFrame(rows)
    for name, group in [("All", frame), *frame.groupby("suite"), *frame.groupby("fault")]:
        old, new = group.baseline.eq(1), group.relative.eq(1)
        print(name, len(group), "cases, fixed", (~old & new).sum(), "lost", (old & ~new).sum())
        for method in ("baseline", "relative"):
            print(method, group[method].eq(1).sum(), {k: round(v, 6) for k, v in ranking_metrics(group[method]).items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--summary-only", action="store_true", help="Reuse all 735 saved rankings")
    mode.add_argument("--relative", action="store_true", help="Compare relative latency scoring on raw metrics")
    args = parser.parse_args()
    if args.relative:
        return compare_relative()
    if not args.summary_only:
        evaluate()
    summarize()


if __name__ == "__main__":
    main()
