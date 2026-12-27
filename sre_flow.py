"""Offline, read-only RCAEval incident investigation prototype."""

import argparse
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq


DATA = Path(__file__).resolve().parent / "data" / "rcaeval"
REPORTS = Path(__file__).resolve().parent / "reports"
SUFFIXES = ("latency-90", "latency-50", "error", "cpu", "mem", "diskio", "socket", "workload")
ERROR = re.compile(r"\b(error|exception|failed|failure|timeout|unavailable)\b", re.I)


def service_metric(name):
    for suffix in SUFFIXES:
        tail = "_" + suffix
        if name.endswith(tail):
            return name[: -len(tail)], suffix
    return None, None


def metric_evidence(case_dir, incident_time):
    frame = pd.read_parquet(case_dir / "metrics.parquet")
    before = frame.loc[frame.time < incident_time]
    after = frame.loc[frame.time >= incident_time]
    if before.empty or after.empty:
        raise ValueError("The selected incident has no before or after metric window")
    evidence = []
    for column in frame.columns:
        service, kind = service_metric(column)
        if not service:
            continue
        normal = pd.to_numeric(before[column], errors="coerce").dropna()
        faulty = pd.to_numeric(after[column], errors="coerce").dropna()
        if len(normal) < 5 or len(faulty) < 5:
            continue
        baseline, current = float(normal.median()), float(faulty.median())
        scale = max(float(normal.std()), abs(baseline) * 0.1, 1e-9)
        change = (current - baseline) / scale
        if change <= 0 or current <= baseline:
            continue
        # Cap extreme values; resource metrics are a useful first baseline, not a calibrated probability.
        score = min(change, 10.0)
        evidence.append({"source": "metrics", "service": service, "metric": column,
                         "baseline_median": round(baseline, 5), "incident_median": round(current, 5),
                         "change_score": round(score, 3),
                         "reference": f"metrics.parquet:{column}:time<{incident_time} vs time>={incident_time}"})
    return sorted(evidence, key=lambda item: item["change_score"], reverse=True)


def trace_evidence(case_dir, incident_time, max_rows=100000):
    path = case_dir / "traces.parquet"
    if not path.exists():
        return [], "No trace file"
    file = pq.ParquetFile(path)
    counts = defaultdict(lambda: [0, 0, 0.0])
    seen = 0
    incident_rows = 0
    for batch in file.iter_batches(batch_size=10000, columns=["startTimeMillis", "serviceName", "duration", "statusCode"]):
        for row in batch.to_pylist():
            if row["startTimeMillis"] is None or row["startTimeMillis"] < incident_time * 1000:
                continue
            incident_rows += 1
            service = str(row["serviceName"] or "unknown")
            item = counts[service]
            item[0] += 1
            status = str(row["statusCode"] or "").lower()
            if status not in ("", "0", "ok", "unset", "200"):
                item[1] += 1
            item[2] += float(row["duration"] or 0)
        seen += batch.num_rows
        if incident_rows >= max_rows:
            break
    result = [{"source": "traces", "service": service, "spans": n,
               "non_ok_spans": errors, "mean_duration": round(duration / n, 3),
               "reference": f"traces.parquet:serviceName={service}:first_{seen}_rows"}
              for service, (n, errors, duration) in counts.items() if n]
    return sorted(result, key=lambda x: x["non_ok_spans"], reverse=True), f"Scanned {seen:,} of {file.metadata.num_rows:,} spans; summarized {incident_rows:,} incident-period spans"


def log_evidence(case_dir, incident_time, max_rows=50000):
    path = case_dir / "logs.parquet"
    if not path.exists():
        return [], "No log file"
    file = pq.ParquetFile(path)
    counts = Counter()
    examples = {}
    seen = 0
    incident_rows = 0
    for batch in file.iter_batches(batch_size=10000, columns=["timestamp", "container_name", "message"]):
        for row in batch.to_pylist():
            if row["timestamp"] is None or row["timestamp"] < incident_time:
                continue
            incident_rows += 1
            message = str(row["message"] or "")
            if ERROR.search(message):
                service = str(row["container_name"] or "unknown")
                counts[service] += 1
                examples.setdefault(service, {"timestamp": row["timestamp"], "message": message[:200]})
        seen += batch.num_rows
        if incident_rows >= max_rows:
            break
    result = [{"source": "logs", "service": service, "matching_messages": count,
               "example": examples[service],
               "reference": f"logs.parquet:container_name={service}:first_{seen}_rows"}
              for service, count in counts.most_common()]
    return result, f"Scanned {seen:,} of {file.metadata.num_rows:,} log rows; summarized {incident_rows:,} incident-period rows"


def investigate(case_dir, incident_time, opaque_id):
    """Use telemetry only. Do not pass cases.parquet or the answer-bearing folder name to this function's outputs."""
    metrics = metric_evidence(case_dir, incident_time)
    traces, trace_note = trace_evidence(case_dir, incident_time)
    logs, log_note = log_evidence(case_dir, incident_time)
    by_service = defaultdict(list)
    for item in metrics:
        by_service[item["service"]].append(item)
    ranking = []
    for service, items in by_service.items():
        strongest = sorted(items, key=lambda x: x["change_score"], reverse=True)[:3]
        ranking.append({"service": service,
                        "score": round(sum(x["change_score"] for x in strongest), 3),
                        "evidence": strongest})
    ranking.sort(key=lambda x: x["score"], reverse=True)
    return {"incident_id": opaque_id, "incident_time_utc": pd.to_datetime(incident_time, unit="s", utc=True).isoformat(),
            "method": "offline metric anomaly baseline", "ranking": ranking[:5],
            "trace_summary": traces[:10], "log_summary": logs[:10],
            "coverage": {"traces": trace_note, "logs": log_note},
            "limitations": ["Ranking uses metric changes only; trace and log summaries are supporting context.",
                            "Trace and log scans are bounded and may miss later records.",
                            "A high anomaly score is not a calibrated probability or proof of cause."],
            "recommended_human_action": "Inspect the top service and its dependencies using the cited telemetry before changing production."}


def render_markdown(report):
    lines = [f"# Incident {report['incident_id']}", "", f"Time: {report['incident_time_utc']}",
             f"Method: {report['method']}", "", "## Ranked services", ""]
    for rank, candidate in enumerate(report["ranking"], 1):
        lines.append(f"{rank}. **{candidate['service']}** — anomaly score {candidate['score']}")
        for item in candidate["evidence"]:
            lines.append(f"   - `{item['metric']}`: median {item['baseline_median']} before, {item['incident_median']} after. Source: `{item['reference']}`")
    if not report["ranking"]:
        lines.append("No service had a measurable positive change in the available metrics.")
    lines += ["", "## Trace context", "", report["coverage"]["traces"], ""]
    for item in report["trace_summary"][:5]:
        lines.append(f"- {item['service']}: {item['spans']} spans, {item['non_ok_spans']} non-OK; `{item['reference']}`")
    lines += ["", "## Log context", "", report["coverage"]["logs"], ""]
    for item in report["log_summary"][:5]:
        lines.append(f"- {item['service']}: {item['matching_messages']} matching messages; `{item['reference']}`")
    if "gemini_review" in report:
        review = report["gemini_review"]
        lines += ["", "## Gemini review", "", f"Top service: **{review['top_service']}**",
                  "", review["explanation"], "", "Cited metric evidence:"]
        lines += [f"- `{ref}`" for ref in review["evidence_references"]]
        lines += ["", f"Uncertainty: {review['uncertainty']}",
                  "", f"Suggested human next step: {review['human_next_step']}"]
    lines += ["", "## Human review", "", report["recommended_human_action"], "", "## Limits", ""]
    lines += [f"- {limit}" for limit in report["limitations"]]
    return "\n".join(lines) + "\n"


def gemini_key():
    """Read only the first configured key; never copy it into a report or error."""
    import os
    value = os.environ.get("GEMINI_API_KEY", "")
    if not value and Path(".env").exists():
        for line in Path(".env").read_text(encoding="utf-8").splitlines():
            match = re.match(r"^\s*GEMINI_API_KEY\s*=\s*(.*)$", line)
            if match:
                value = match.group(1).strip()
                break
    key = value.split(",")[0].strip().strip('"\'')
    if not key:
        raise RuntimeError("GEMINI_API_KEY is missing")
    return key


def ask_gemini(report, model="gemini-3.5-flash-lite"):
    """One bounded model call using only the blind telemetry report."""
    evidence = []
    for candidate in report["ranking"]:
        evidence.extend(candidate["evidence"])
    evidence = evidence[:12]
    references = {item["reference"] for item in evidence}
    references.update(item["reference"] for item in report["trace_summary"][:5])
    references.update(item["reference"] for item in report["log_summary"][:5])
    payload = {
        "system_instruction": {"parts": [{"text": "You are a read-only incident analyst. Use only the supplied telemetry. Do not invent facts. Reply as JSON with keys top_service, explanation, evidence_references, uncertainty, human_next_step. Use exact evidence reference strings from input. If evidence is insufficient, say so."}]},
        "contents": [{"parts": [{"text": json.dumps({
            "incident_id": report["incident_id"],
            "incident_time_utc": report["incident_time_utc"],
            "ranked_metric_candidates": [{"service": x["service"], "score": x["score"]} for x in report["ranking"]],
            "metric_evidence": evidence,
            "trace_summary": report["trace_summary"][:5],
            "log_summary": [{"service": x["service"], "matching_messages": x["matching_messages"], "reference": x["reference"]} for x in report["log_summary"][:5]],
            "coverage": report["coverage"]}, default=str)}]}],
        "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 800, "temperature": 0}
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    request = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json", "x-goog-api-key": gemini_key()}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Gemini request failed with HTTP {exc.code}; check model access and quota") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Gemini connection failed: {exc.reason}") from None
    except TimeoutError:
        raise RuntimeError("Gemini request timed out") from None
    try:
        answer = json.loads(body["candidates"][0]["content"]["parts"][0]["text"])
    except (KeyError, IndexError, ValueError, TypeError) as exc:
        raise RuntimeError("Gemini returned no usable JSON answer") from exc
    if answer.get("top_service") not in {x["service"] for x in report["ranking"]}:
        raise RuntimeError("Gemini selected a service outside the supplied candidates")
    cited = answer.get("evidence_references", [])
    if not isinstance(cited, list) or not cited or any(ref not in references for ref in cited):
        raise RuntimeError("Gemini returned missing or unverified evidence references")
    return {"model": model, "top_service": answer["top_service"],
            "explanation": str(answer.get("explanation", ""))[:1500],
            "evidence_references": cited,
            "uncertainty": str(answer.get("uncertainty", ""))[:500],
            "human_next_step": str(answer.get("human_next_step", ""))[:500],
            "usage": body.get("usageMetadata", {})}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", help="RE2-OB case folder name")
    parser.add_argument("--score", action="store_true", help="Score completed ranking against hidden ground truth")
    parser.add_argument("--gemini", action="store_true", help="Ask Gemini to review the bounded, blind evidence once")
    parser.add_argument("--model", default="gemini-3.5-flash-lite", help="Gemini model ID for --gemini")
    args = parser.parse_args()
    if not re.fullmatch(r"re2ob_[A-Za-z0-9_-]+", args.case):
        parser.error("case must be an RE2-OB folder name")
    case_dir = DATA / args.case
    if not case_dir.is_dir():
        parser.error(f"case not found under {DATA}")
    incident_time = int((case_dir / "inject_time.txt").read_text().strip())
    opaque_id = hashlib.sha256(args.case.encode()).hexdigest()[:12]
    started = time.perf_counter()
    report = investigate(case_dir, incident_time, opaque_id)
    if args.gemini:
        report["gemini_review"] = ask_gemini(report, args.model)
    report["elapsed_seconds"] = round(time.perf_counter() - started, 3)
    REPORTS.mkdir(exist_ok=True)
    json_path = REPORTS / f"{opaque_id}.json"
    md_path = REPORTS / f"{opaque_id}.md"
    json_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    print(f"Report: {md_path}\nMachine-readable report: {json_path}")
    if args.score:
        index = pd.read_parquet(DATA / "cases.parquet")
        truth = index.loc[index.case == args.case, "root_cause_service"]
        if truth.empty:
            raise ValueError("Case missing from cases.parquet")
        names = [item["service"] for item in report["ranking"]]
        rank = names.index(truth.iloc[0]) + 1 if truth.iloc[0] in names else None
        print(f"Evaluation only: ground truth={truth.iloc[0]}, rank={rank}, Accuracy@1={rank == 1}, Accuracy@3={rank is not None and rank <= 3}")
        if args.gemini:
            print(f"Gemini Accuracy@1={report['gemini_review']['top_service'] == truth.iloc[0]}")


if __name__ == "__main__":
    main()
