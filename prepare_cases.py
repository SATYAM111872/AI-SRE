"""Cache telemetry separately from labels, one atomic checkpoint per incident."""
import argparse
import hashlib
import json
import time

import pandas as pd

from investigator import needs_model
from sre_flow import DATA, REPORTS
from telemetry import errors, extract, graph

ROOT = REPORTS / "investigation_v1"
OUT = REPORTS / "investigation_v2"
AGENT_VERSION = "V6"
AGENT_PROFILE = AGENT_VERSION.lower()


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


def signals(folder, case, key, *, fresh=False, detailed=False):
    path = OUT / "signals" / (key + ".json")
    if not fresh and path.exists():
        return read(path)
    start = case["start"]
    t = time.perf_counter()
    logs = errors(folder/"logs.parquet", start, set(case["multi"]), detailed=detailed) if "logs" in case["sources"] else {}
    edges = graph(folder/"traces.parquet", start, detailed=detailed) if "traces" in case["sources"] else []
    data = dict(logs=logs, edges=edges, seconds=time.perf_counter()-t)
    if not fresh:
        save(path, data)
    return data


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--signals", action="store_true", help="Precompute adaptive tools for routed cases")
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
            if args.signals and needs_model(case := read(path)):
                signals(DATA / row.case, case, key)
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
        case = extract(folder, start)
        save(path, case)
        if args.signals and needs_model(case):
            signals(folder, case, key)
        if i % 15 == 0:
            print(i, row.dataset, flush=True)


if __name__ == "__main__":
    main()
