"""Summarize the full RCAEval metric-only baseline evaluation."""

import json

import numpy as np
import pandas as pd

from sre_flow import REPORTS


def metrics(group):
    total = len(group)
    ranks = group.truth_rank
    return {"cases": total, "processed": int(group.error.isna().sum()),
            "accuracy_at_1": float((ranks == 1).mean()),
            "accuracy_at_2": float(ranks.le(2).fillna(False).mean()),
            "accuracy_at_3": float(ranks.le(3).fillna(False).mean()),
            "accuracy_at_5": float(ranks.le(5).fillna(False).mean()),
            "mrr_at_5": float(ranks.map(lambda x: 1 / x if pd.notna(x) and x <= 5 else 0).mean()),
            "p95_seconds": float(np.percentile(group.seconds, 95)),
            "mean_seconds": float(group.seconds.mean())}


def main():
    rows = [json.loads(line) for line in (REPORTS / "all_baseline_cases.jsonl").read_text(encoding="utf-8").splitlines()]
    frame = pd.DataFrame(rows)
    if len(frame) != 735 or frame.case.nunique() != 735:
        raise RuntimeError(f"Expected 735 distinct cases, got {len(frame)} rows and {frame.case.nunique()} IDs")
    output = {"overall": metrics(frame),
              "by_suite": {name: metrics(group) for name, group in frame.groupby("suite")},
              "by_dataset": {name: metrics(group) for name, group in frame.groupby("dataset")},
              "by_fault": {name: metrics(group) for name, group in frame.groupby("fault")},
              "errors": frame.loc[frame.error.notna(), ["case", "error"]].to_dict("records")}
    (REPORTS / "all_baseline_summary.json").write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
