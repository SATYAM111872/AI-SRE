"""Read-only RCAEval telemetry. Only numeric aggregates and service identifiers leave this module."""
from collections import defaultdict
import math
import time

import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq

from sre_flow import metric_evidence, service_metric


PATTERNS = {
    "exception": r"(?i)(exception\b|panic:|traceback|fatal\b|segmentation fault|stack overflow)",
    "timeout": r"(?i)(timed? ?out|deadline exceeded|timeout\b)",
    "error": r"(?i)(\berror\b|\bfailed\b|\bfailure\b|unavailable|refused|status[=: ]+5\d\d)",
}
RESOURCE = {"cpu", "mem", "diskio", "socket"}


def normalize(service):
    return "frontend" if service == "frontendservice" else service


def log_stats(path, start):
    # Match the same patterns on both sides, including quiet services in the denominator.
    table = pq.read_table(path, columns=["timestamp", "container_name", "message"])
    frame = table.select(["timestamp", "container_name"]).to_pandas()
    frame = frame.rename(columns={"container_name": "service"})
    for kind, pattern in PATTERNS.items():
        frame[kind] = pc.fill_null(pc.match_substring_regex(table["message"], pattern), False).to_numpy()
    frame["incident"] = frame.timestamp >= start
    grouped = frame.groupby(["service", "incident"])
    counts = grouped.size()
    for kind in PATTERNS:
        hits = frame.loc[frame[kind]]
        summary = hits.groupby(["service", "incident"]).timestamp.agg(["size", "min"])
        for (service, during), row in summary.iterrows():
            if not during:
                continue
            n, m = int(counts.get((service, False), 0)), int(counts[service, True])
            a = int(summary.at[(service, False), "size"]) if (service, False) in summary.index else 0
            b = int(row["size"])
            delta = b / m - a / n if n else 0
            if delta > 0 or not n:
                score = min(10, math.log2(1 + delta * 1000) * min(1, b / 4))
                yield dict(source="logs", service=normalize(service), indicator=kind,
                           before_hits=a, before_rows=n, after_hits=b, after_rows=m,
                           first_unix=int(row["min"]), weight=round(score, 3))


def trace_stats(path, start):
    frame = pd.read_parquet(path, columns=["startTimeMillis", "serviceName", "duration", "statusCode"])
    frame["incident"] = frame.startTimeMillis >= start * 1000
    frame["bad"] = frame.statusCode.notna() & ~frame.statusCode.isin([0, 200])
    groups = frame.groupby(["serviceName", "incident"])
    stats = groups.agg(spans=("duration", "size"), errors=("bad", "sum"), known=("statusCode", "count"))
    stats["p95"] = groups.duration.quantile(.95)
    for (name, during), post in stats.iterrows():
        if not during or (name, False) not in stats.index:
            continue
        pre = stats.loc[(name, False)]
        if min(pre.spans, post.spans) < 5:
            continue
        base = dict(source="traces", service=normalize(name), before_rows=int(pre.spans), after_rows=int(post.spans))
        if pre.p95 > 0 and post.p95 > pre.p95:
            yield dict(**base, indicator="span_p95", before=round(pre.p95, 2), after=round(post.p95, 2),
                       weight=round(min(6, math.log2(post.p95/pre.p95) * 2), 3))
        if post.errors and post.errors/post.spans > pre.errors/pre.spans:
            delta = post.errors/post.spans - pre.errors/pre.spans
            yield dict(**base, indicator="nonzero_status", before_hits=int(pre.errors), after_hits=int(post.errors),
                       known_before=int(pre.known), known_after=int(post.known),
                       weight=round(min(10, math.log2(1+1000*delta)*min(1, post.errors/4)), 3))


def rank(records):
    scores = defaultdict(lambda: defaultdict(list))
    for r in records:
        scores[r["service"]][r["source"]].append(r["weight"])
    totals = {}
    for service, signals in scores.items():
        # Do not count correlated log patterns or trace changes multiple times.
        totals[service] = (sum(sorted(signals["metrics"], reverse=True)[:3])
                           + max(signals["logs"], default=0) + max(signals["traces"], default=0))
    return sorted(totals, key=totals.get, reverse=True)


def extract(folder, start):
    t0 = time.perf_counter()
    records = [dict(source="metrics", service=m["service"], indicator=service_metric(m["metric"])[1],
                    before=m["baseline_median"], after=m["incident_median"], weight=m["change_score"])
               for m in metric_evidence(folder, start)]
    baseline = rank(records)
    metric_time = time.perf_counter() - t0
    sources = ["metrics"]
    for source, read in [("logs", log_stats), ("traces", trace_stats)]:
        path = folder / (source + ".parquet")
        if path.exists():
            sources.append(source)
            records.extend(read(path, start))
    for i, record in enumerate(records):
        record["id"] = f"E{i+1}"
    return dict(start=start, sources=sources, evidence=records, baseline=baseline,
                multi=rank(records), baseline_seconds=metric_time, multi_seconds=time.perf_counter()-t0)


def dependencies(folder, start, service):
    """Observed cross-service span pairs in the first 90 seconds. Match IDs within each trace."""
    spans = pd.read_parquet(folder / "traces.parquet", columns=[
        "traceID", "spanID", "parentSpanID", "serviceName", "startTimeMillis", "duration"],
        filters=[("startTimeMillis", ">=", start*1000), ("startTimeMillis", "<", (start+90)*1000)])
    spans = spans.dropna(subset=["traceID", "spanID", "serviceName"]).drop_duplicates(["traceID", "spanID"])
    spans["serviceName"] = spans.serviceName.replace({"frontendservice": "frontend"})
    parents = spans[["traceID", "spanID", "serviceName"]].rename(columns={"spanID": "parentSpanID", "serviceName": "caller"})
    pairs = spans.merge(parents, on=["traceID", "parentSpanID"])
    pairs = pairs[(pairs.serviceName != pairs.caller) & ((pairs.caller == service) | (pairs.serviceName == service))]
    links = pairs.groupby(["caller", "serviceName"]).duration.agg(["size", "median"]).nlargest(4, "size")
    return [dict(caller=a, callee=b, spans=int(row["size"]), median_duration=float(row["median"]))
            for (a, b), row in links.iterrows()]
