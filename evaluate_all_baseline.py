"""Run the same metric-only anomaly ranker over every RCAEval case."""

import json
import time
from collections import defaultdict
from pathlib import Path

import pandas as pd

from sre_flow import DATA, REPORTS, metric_evidence


OUT = REPORTS / "all_baseline_cases.jsonl"


def rank_case(case_dir, inject_time):
    evidence = metric_evidence(case_dir, inject_time)
    by_service = defaultdict(list)
    for item in evidence:
        by_service[item["service"]].append(item["change_score"])
    ranking = [(service, sum(sorted(scores, reverse=True)[:3])) for service, scores in by_service.items()]
    ranking.sort(key=lambda item: item[1], reverse=True)
    return [service for service, _ in ranking]


def main():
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


if __name__ == "__main__":
    main()
