"""Replay reported measurements against the raw telemetry without Gemini."""
import argparse
import math

import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq

from prepare_cases import ROOT, DATA, case_id, cases, read, save
from investigator import diagnose, query, view
from telemetry import PATTERNS


def check_records(folder, start, records):
    """Recalculate only the measurements cited in a report, independently of ranking."""
    checks = {}
    for source in {r["source"] for r in records}:
        subset = [r for r in records if r["source"] == source]
        path = folder / (source + ".parquet")
        if source == "metrics":
            frame = pd.read_parquet(path)
        elif source == "logs":
            logs = pq.read_table(path, columns=["timestamp", "container_name", "message"])
        elif source == "traces":
            frame = pd.read_parquet(path, columns=["startTimeMillis", "serviceName", "statusCode", "duration"])
            frame["serviceName"] = frame.serviceName.replace({"frontendservice": "frontend"})
        else:
            raise ValueError("Unexpected source")
        for r in subset:
            s, kind = r["service"], r["indicator"]
            if source == "metrics":
                if kind in ("cpu_coverage", "memory_pulse"):
                    t = frame.time - start
                    if kind == "cpu_coverage":
                        column = frame[s+"_cpu"].replace([math.inf, -math.inf], math.nan)
                        values = [round(column[mask].notna().mean(), 4) for mask in (t < 0, t >= 0)]
                    else:
                        column = frame[s+"_mem"].replace([math.inf, -math.inf], math.nan)
                        values = [round(float(v), 5) for v in (
                            column[(t >= -120) & (t < 0)].median(),
                            column[(t >= 0) & (t < 120)].quantile(.95), column[t >= 0].median())]
                    checks[r["id"]] = values == r["values"]
                    continue
                col = s + "_" + kind
                values = [frame.loc[mask, col].median() for mask in [frame.time < start, frame.time >= start]]
                valid = all(math.isclose(float(v), r[label], abs_tol=0.0000051)
                            for v, label in zip(values, ["before", "after"]))
            elif source == "logs":
                part = logs.filter(pc.equal(logs["container_name"], s))
                hits = part.filter(pc.match_substring_regex(part["message"], PATTERNS[kind]))
                before = len(part.filter(pc.less(part["timestamp"], start)))
                earlier = len(hits.filter(pc.less(hits["timestamp"], start)))
                first = pc.min(hits.filter(pc.greater_equal(hits["timestamp"], start))["timestamp"]).as_py()
                valid = (before, len(part)-before, earlier, len(hits)-earlier, first) == (
                    r["before_rows"], r["after_rows"], r["before_hits"], r["after_hits"], r["first_unix"])
            else:
                part = frame[frame.serviceName == s]
                after = part.startTimeMillis >= 1000*start
                valid = True
                for label, window in [("before", part[~after]), ("after", part[after])]:
                    valid &= len(window) == r[label+"_rows"]
                    if kind == "span_p95":
                        valid &= math.isclose(float(window.duration.quantile(.95)), r[label], abs_tol=.0051)
                    else:
                        known = window.statusCode.dropna()
                        valid &= (len(known) == r["known_"+label] and
                                  int((~known.isin([0, 200])).sum()) == r[label+"_hits"])
            checks[r["id"]] = bool(valid)
    return checks


def audit(case, report):
    if not report["evidence"]:
        return False
    records = {r["id"]: r for r in case["evidence"]}
    if not all(r == records.get(r["id"]) and r["service"] == report["root_cause_service"]
               for r in report["evidence"]):
        return False
    if report.get("decision"):
        decision = report["decision"]
        if decision["citations"][0] != report["evidence"][0]["id"]:
            return False
        shown = view(case)
        if not all(i in shown for i in decision["citations"]):
            return False
        if [shown[i]["service"] for i in decision["citations"]] != report["ranking"][:len(decision["citations"])]:
            return False
        if decision["query"] not in {q["id"] for q in report["queries"]}:
            return False
    if report["root_cause_indicator"] != report["evidence"][0]["indicator"]:
        return False
    if report["ranking"][0] != report["root_cause_service"]:
        return False
    return True


def replay_queries(folder, case, report):
    """Re-run the exact cached tool requests locally. Never call the model."""
    return [q["id"] for q in report.get("queries", [])
            if query(folder, case, q["tool"], q["service"]) == q["result"]]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", help="Verify a single incident")
    parser.add_argument("--refresh", action="store_true", help="Recheck existing measurement audits")
    args = parser.parse_args()
    catalog = cases()
    if args.case:
        catalog = catalog[catalog.case == args.case]
        if catalog.empty:
            parser.error("unknown case")
    for row in catalog.itertuples(index=False):
        key = case_id(row.case)
        case = read(ROOT / "features" / (key + ".json"))
        dest = ROOT / "audit" / (key + ".json")
        if dest.exists() and not args.refresh:
            continue
        # Verify the union of facts that can appear as supporting evidence.
        potential = {r["id"]: r for method in ("baseline", "multi")
                     for r in diagnose(case, method=method)["evidence"]}
        services = {r["service"] for r in view(case).values()}
        for r in case["evidence"]:
            if r["service"] in services:
                potential[r["id"]] = r
        save(dest, check_records(DATA / row.case, case["start"], list(potential.values())))
    print(f"Evidence audits ready for {len(catalog)} cases.")


if __name__ == "__main__":
    main()
