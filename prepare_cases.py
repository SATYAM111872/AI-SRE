"""Cache telemetry separately from labels, one atomic checkpoint per incident."""
import argparse
import hashlib
import json

import pandas as pd

from sre_flow import DATA, REPORTS
from telemetry import extract

ROOT = REPORTS / "investigation_v1"


def case_id(name):
    return hashlib.sha256(name.encode()).hexdigest()[:12]


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf8")
    temp.replace(path)


def cases():
    catalog = pd.read_parquet(DATA / "cases.parquet")
    if catalog.case.nunique() != 735 or len(catalog) != 735:
        raise ValueError("Expected 735 unique cases")
    return catalog.sort_values("suite", ascending=False, kind="stable")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--case", help="Prepare one indexed incident")
    args = parser.parse_args()
    catalog = cases()
    if args.case:
        catalog = catalog[catalog.case == args.case]
        if catalog.empty:
            parser.error("unknown case")
    for i, row in enumerate(catalog.itertuples(index=False), 1):
        key = case_id(row.case)
        path = ROOT / "features" / (key + ".json")
        if path.exists() and not args.refresh:
            continue
        if args.refresh and any((ROOT / sub / path.name).exists() for sub in ["audit", "agent", "plans"]):
            parser.error("Archive the previous investigation_v1 directory before refreshing dependent results")
        folder = DATA / row.case
        for name, required in [("metrics.parquet", True), ("logs.parquet", row.has_logs), ("traces.parquet", row.has_traces)]:
            if required and not (folder / name).is_file():
                raise FileNotFoundError(folder / name)
        start = int((folder / "inject_time.txt").read_text().strip())
        if start != row.inject_time:
            raise ValueError(f"Timestamp mismatch in {key}")
        save(path, extract(folder, start))
        if i % 15 == 0:
            print(i, row.dataset, flush=True)


if __name__ == "__main__":
    main()
