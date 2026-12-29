"""Read-only RCAEval telemetry. Only numeric aggregates and service identifiers leave this module."""
from collections import Counter, defaultdict
from hashlib import sha256
import re
import math
import time

import numpy as np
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


def rank_relative(records):
    """Rank metric evidence only, retaining the original order for ties."""
    metrics = [r for r in records if r["source"] == "metrics"]
    original = rank(metrics)
    signals = defaultdict(lambda: defaultdict(float))
    has_latency = False
    for record in metrics:
        service, kind = record["service"], record["indicator"]
        if kind in RESOURCE:
            kind = "resource"
            value = record["weight"]
        elif kind == "error":
            value = record["weight"]
        elif kind in ("latency-50", "latency-90"):
            before, after = record["before"], record["after"]
            if not 0 < before < after or not math.isfinite(after):
                continue
            value = math.log2(after) - math.log2(before)
            has_latency = True
        else:
            continue
        signals[service][kind] = max(signals[service][kind], value)
    # Preserve a saturated resource signal on the original leader.
    if not has_latency or signals[original[0]]["resource"] >= 10:
        return original
    return sorted(original, key=lambda s: sum(signals[s].values()), reverse=True)


def incident_profile(folder, case):
    """Compare the onset with both steady states. Keep missing samples distinct from zero."""
    start = case["start"]
    frame = pd.read_parquet(folder/"metrics.parquet")
    t = frame.pop("time") - start
    kinds = {"cpu", "mem"}
    cols = [c for c in frame if service_metric(c)[1] in kinds]
    frame = frame[cols].replace([np.inf, -np.inf], np.nan)
    early, normal = frame[(t >= 0) & (t < 120)], frame[(t >= -120) & (t < 0)]
    before, after = frame[t < 0], frame[t >= 0]
    profile = defaultdict(dict)
    if min(len(before), len(after), len(early), len(normal)) >= 5:
        for col, base, peak, steady, pre, post, left, right in zip(
                cols, normal.median(), early.quantile(.95), after.median(),
                before.count()/len(before), after.count()/len(after),
                normal.count()/len(normal), early.count()/len(early)):
            name, kind = service_metric(col)
            if kind == "cpu" and pre >= .9 and post <= .2:
                profile[name]["cpu_coverage"] = [round(pre, 4), round(post, 4)]
            if min(left, right) < .8 or not base > 0:
                continue
            profile[name][kind+"_early_p95_ratio"] = round(peak/base, 4)
            if kind == "mem" and steady > 0 and peak >= 1.5*base and peak >= 1.25*steady:
                profile[name]["memory_pulse"] = [round(x, 5) for x in (base, peak, steady)]
    for r in case["evidence"]:
        if r["source"] != "metrics":
            continue
        kind, name = r["indicator"], r["service"]
        if r["before"] > 0:
            profile[name][kind+"_ratio"] = round(r["after"]/r["before"], 4)
    return dict(profile)


def profile_order(case, profile):
    """Separate short disruptions from persistent saturation and propagated slowdowns."""
    metrics = [r for r in case["evidence"] if r["source"] == "metrics"]
    original = rank_relative(metrics)
    events, latency = {}, {}
    for name, p in profile.items():
        if "memory_pulse" in p:
            events[name] = p["mem_early_p95_ratio"] * math.sqrt(min(10, max(1, p.get("cpu_early_p95_ratio", 1))))
        elif "cpu_coverage" in p:
            events[name] = 2
        if name in original:
            latency[name] = p.get("latency-90_ratio", 1) * math.sqrt(p.get("latency-50_ratio", 1))
    # A sustained CPU or I/O spike is stronger than a transient allocation elsewhere.
    saturated = any(r["indicator"] in {"cpu", "diskio"} and r["weight"] >= 10
                    and r["service"] == original[0] for r in metrics)
    if events and not saturated:
        leaders = sorted(events, key=events.get, reverse=True)
        return leaders + [s for s in original if s not in events], "onset"
    strong = any(r["indicator"] in RESOURCE and r["weight"] >= 6 for r in metrics)
    if not saturated and max(latency.values(), default=0) >= (16 if strong else 2):
        order = sorted(original, key=lambda s: latency.get(s, 0), reverse=True)
        return order, "latency"
    return original, "relative"


def profile_evidence(case, profile):
    """Make discontinuities citable even when the full-window median never increased."""
    extra = []
    for name, p in profile.items():
        for kind in ("memory_pulse", "cpu_coverage"):
            if kind in p:
                extra.append(dict(id=f"P{len(extra)+1}", service=name, source="metrics",
                                  indicator=kind, values=p[kind], weight=10))
    return dict(case, evidence=case["evidence"] + extra, expanded=True)


def timeline(folder, case):
    """First sustained excursion and fraction of elevated samples in the first 180s."""
    start = case["start"]
    frame = pd.read_parquet(folder/"metrics.parquet").sort_values("time")
    elapsed = frame.time.to_numpy() - start
    pre, post = elapsed < 0, (elapsed >= 0) & (elapsed < 180)
    result = {}
    for r in case["evidence"]:
        if r["source"] != "metrics":
            continue
        values = frame[r["service"] + "_" + r["indicator"]].to_numpy(dtype=float)
        normal = values[pre & np.isfinite(values)]
        current = values[post]
        valid = np.isfinite(current)
        if len(normal) < 5 or valid.sum() < 2:
            continue
        base = np.median(normal)
        high = valid & (current > base + 3*max(np.std(normal, ddof=1), abs(base)*.1, 1e-9))
        starts = np.flatnonzero(high[:-1] & high[1:])
        if not len(starts):
            continue
        onset = float(elapsed[post][starts[0]])
        fraction = round(float(high.sum()/valid.sum()), 3)
        prior = result.get(r["service"])
        if not prior or (fraction, -onset) > (prior["fraction"], -prior["onset"]):
            result[r["service"]] = dict(indicator=r["indicator"], onset=onset, fraction=fraction)
    return result


def propagation(data, service):
    """Compare local log bursts with evidence of a failing dependency."""
    log = data["logs"].get(service, {})
    before, after = log.get("rows", (0, 0))
    bursts = {}
    if min(before, after) >= 5:
        for kind, (old, new) in log["categories"].items():
            delta = new/after - old/before
            if delta > 0 and new >= 2:
                bursts[kind] = round(delta, 4)
    incoming, outgoing = [], []
    for edge in data["edges"]:
        if edge["change"] < 1:
            continue
        if edge["callee"] == service:
            incoming.append(edge["caller"])
        if edge["caller"] == service:
            outgoing.append(edge["callee"])
    return dict(callers=len(set(incoming)), dependencies=len(set(outgoing)),
                bursts=bursts, **data["timeline"].get(service, {}))


def metric_records(folder, start):
    return [dict(source="metrics", service=m["service"], indicator=service_metric(m["metric"])[1],
                    before=m["baseline_median"], after=m["incident_median"], weight=m["change_score"])
               for m in metric_evidence(folder, start)]


def extract(folder, start):
    t0 = time.perf_counter()
    records = metric_records(folder, start)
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


CATEGORIES = {
    **PATTERNS, "null_reference": r"(?i)nullpointer|nullreference|nonetype",
    "invalid_input": r"(?i)invalid argument|validation failed|illegalargument",
    "serialization": r"(?i)unmarshal|deserialize|parse error",
    "connection": r"(?i)connection (?:refused|reset)|unavailable",
    "unimplemented": r"(?i)unimplemented|notimplemented",
    "overflow": r"(?i)overflow|outofmemory",
}
VARIABLE = re.compile(r"https?://\S+|[0-9a-f]{8,}[-\w]*|\d+|\s+")


def errors(path, start, names, *, detailed=False):
    logs = pq.read_table(path, columns=["timestamp", "container_name", "message"],
                         filters=[("timestamp", ">=", start-180), ("timestamp", "<", start+180)])
    index = logs.select(["timestamp", "container_name"]).to_pandas()
    index["service"] = index.container_name.map(normalize)
    totals = index.groupby(["service", index.timestamp >= start]).size()
    mask = pc.match_substring_regex(logs["message"], "|".join(CATEGORIES.values()))
    hits = logs.filter(mask).to_pandas()
    hits["service"] = hits.container_name.map(normalize)
    output = {}
    for service, group in hits.groupby("service"):
        during = group.timestamp >= start
        if not during.any():
            continue
        templates = group.message.map(lambda s: VARIABLE.sub(
            lambda m: " " if m[0].isspace() else "#", s.lower()[:512]))
        prior = set(templates[~during])
        novel = Counter(templates[during])
        repeated = [v for k, v in novel.items() if k not in prior and v >= 2]
        categories = {}
        for kind, pattern in CATEGORIES.items():
            matched = group.message.str.contains(pattern.replace("(?i)(", "(?i)(?:"), regex=True)
            counts = [int(matched[~during].sum()), int(matched[during].sum())]
            if any(counts):
                categories[kind] = counts
        mentions = Counter()
        for other in sorted(names - {service}):
            count = int(group.message[during].str.contains(other, regex=False, case=False).sum())
            if count:
                mentions[other] = count
        output[service] = dict(rows=[int(totals.get((service, b), 0)) for b in (False, True)],
                               hits=[int((~during).sum()), int(during.sum())],
                               first_seconds=int(group.timestamp[during].min()-start),
                               categories=categories, mentions=dict(mentions.most_common(4)),
                               repeated_new_lines=sum(repeated), new_templates=len(repeated))
        if detailed:
            ranked = sorted(novel, key=lambda template: (template in prior, -novel[template], template))
            events = []
            for template in ranked[:5]:
                subset = group.loc[templates == template]
                post = subset[subset.timestamp >= start]
                events.append(dict(pattern=sha256(template.encode()).hexdigest()[:12],
                                   counts=[len(subset)-len(post), len(post)],
                                   first_seconds=int(post.timestamp.min()-start),
                                   kinds=[kind for kind, pattern in CATEGORIES.items()
                                          if re.search(pattern, template)],
                                   peers=[name for name in sorted(names-{service})
                                          if re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])",
                                                       template, re.I)][:4]))
            output[service]["patterns"] = events
    return output


def graph(path, start, *, detailed=False):
    """Child start assigns the window. Discard ambiguous parents and within-service links."""
    cols = ["traceID", "spanID", "parentSpanID", "serviceName", "startTimeMillis", "duration", "statusCode"]
    if detailed and "operationName" in pq.read_schema(path).names:
        cols.append("operationName")
    spans = pd.read_parquet(path, columns=cols, filters=[
        ("startTimeMillis", ">=", (start-90)*1000), ("startTimeMillis", "<", (start+90)*1000)])
    spans = spans.dropna(subset=["traceID", "spanID", "serviceName"]).drop_duplicates(
        ["traceID", "spanID"], keep=False)
    spans["callee"] = spans.serviceName.map(normalize)
    parents = spans[["traceID", "spanID", "callee"]].rename(
        columns={"spanID": "parentSpanID", "callee": "caller"})
    pairs = spans.merge(parents, on=["traceID", "parentSpanID"], validate="many_to_one")
    pairs = pairs.loc[(pairs.caller != pairs.callee) & pairs.duration.notna()].copy()
    pairs["bad"] = pairs.statusCode.notna() & ~pairs.statusCode.isin([0, 200])
    pairs["during"] = pairs.startTimeMillis >= start*1000
    edges = []
    for (caller, callee), group in pairs.groupby(["caller", "callee"]):
        periods = [group[~group.during], group[group.during]]
        if periods[1].empty and not detailed:
            continue
        sizes = list(map(len, periods))
        p95 = [round(float(p.duration.quantile(.95)), 3) if len(p) else None for p in periods]
        known = [int(p.statusCode.count()) for p in periods]
        bad = [int(p.bad.sum()) for p in periods]
        slowdown = max(0, math.log2(p95[1]/p95[0])) if min(sizes) >= 5 and min(p95) > 0 else 0
        delta = max(0, bad[1]/known[1]-bad[0]/known[0]) if min(known) >= 5 else 0
        edge = dict(caller=caller, callee=callee, spans=sizes, p95=p95,
                    known=known, errors=bad, change=round(min(4, slowdown+delta*4), 3))
        if detailed and "operationName" in group:
            operations = []
            for name, spans_for_op in group.groupby("operationName"):
                before, after = [spans_for_op[spans_for_op.during == phase] for phase in (False, True)]
                operations.append(dict(operation=sha256(str(name).encode()).hexdigest()[:12],
                                       spans=[len(before), len(after)],
                                       known=[int(before.statusCode.count()), int(after.statusCode.count())],
                                       errors=[int(before.bad.sum()), int(after.bad.sum())]))
            edge["operations"] = sorted(operations, key=lambda op: (
                -abs(op["errors"][1]-op["errors"][0]), -abs(op["spans"][1]-op["spans"][0]),
                op["operation"]))[:3]
        edges.append(edge)
    return sorted(edges, key=lambda e: (-e["change"], -e["spans"][1]))
