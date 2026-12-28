"""Two Gemini decisions per escalated incident with read-only tools and a durable call ledger."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from investigator import TOOLS, diagnose, execute_plan, markdown, needs_model, validate, view
from verify_evidence import audit
from prepare_cases import ROOT, case_id, cases, read, save
from sre_flow import DATA

MODEL = "gemini-3.5-flash-lite"
LEDGER = ROOT / "requests.jsonl"
MAX_CALLS = 350
PLAN = """Investigate a service incident. You see observed increases, not proof of origin.
Choose 1-3 read-only queries for the most informative services using their E IDs.
window = metric medians across onset, errors = error categories and service mentions,
calls = caller/callee links in the first 90s. Use only tools listed as available.
Inspect competing causes, prefer errors and calls when available.
Return a JSON queries array. Each entry must have a tool and an observed evidence id."""
DECIDE = """Locate the likely origin. Distinguish client symptoms from failures at dependencies.
Use query results, error categories, mentions and onset. Empty query results are inconclusive.
Return the ranking, query and confidence as JSON. Evidence IDs have no ranking significance.
Choose up to five DISTINCT services in descending likelihood using one supplied E ID per
service as its primary evidence. Supply at least three if available. Cite the most useful
Q ID. Confidence is low, medium or high. Use low when ambiguous."""


def keys():
    raw = os.getenv("GEMINI_API_KEY", "")
    path = Path(__file__).with_name(".env")
    if not raw and path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            m = re.match(r"^\s*GEMINI_API_KEY\s*=\s*(.*)$", line)
            if m:
                raw = m[1]
                break
    values = [k.strip().strip("'\"") for k in raw.strip("[] ").split(",")]
    return list(dict.fromkeys(k for k in values if k))


def event(**data):
    ROOT.mkdir(parents=True, exist_ok=True)
    with LEDGER.open("a", encoding="utf8") as out:
        out.write(json.dumps(dict(time=time.time(), **data)) + "\n")


def ledger():
    return [json.loads(line) for line in LEDGER.read_text().splitlines()] if LEDGER.exists() else []


def schema(stage, context):
    def enum(values):
        return {"type": "STRING", "enum": values}

    def obj(**fields):
        return {"type": "OBJECT", "properties": fields, "required": list(fields)}

    ids = enum([r["id"] for r in context["observations"]])
    if stage == "plan":
        return obj(queries={"type": "ARRAY", "minItems": 1, "maxItems": 3,
                            "items": obj(tool=enum(context["tools"]), id=ids)})
    return obj(ranking={"type": "ARRAY", "minItems": 1, "maxItems": 5, "items": ids},
               query=enum([r["id"] for r in context["results"]]),
               confidence=enum(["low", "medium", "high"]))


def request(key, stage, context, slot, delay):
    starts = [a for a in ledger() if a["event"] == "start"]
    if len(starts) >= MAX_CALLS:
        raise RuntimeError("call budget exhausted")
    if starts:
        time.sleep(max(0, starts[-1]["time"] + delay - time.time()))
    prompt = PLAN if stage == "plan" else DECIDE
    text = json.dumps(context, separators=(",", ":"), allow_nan=False)
    if len(text) > 12000:
        raise ValueError("context too large")
    payload = {"system_instruction": {"parts": [{"text": prompt}]},
               "contents": [{"parts": [{"text": text}]}],
               "generationConfig": {"responseMimeType": "application/json",
                                    "responseSchema": schema(stage, context),
                                    "maxOutputTokens": 400, "temperature": 0}}
    api_keys = keys()
    if not 1 <= slot <= len(api_keys):
        raise RuntimeError("requested key slot is missing")
    call = len(starts) + 1
    event(event="start", call=call, key=key, stage=stage, slot=slot)
    start = time.perf_counter()
    transport = Path(__file__).with_name("gemini_transport.py")
    try:
        reply = subprocess.run(
            [sys.executable, "-I", str(transport)], timeout=28, capture_output=True,
            input=json.dumps(dict(model=MODEL, payload=payload, api_key=api_keys[slot-1])).encode(),
            check=True)
        result = json.loads(reply.stdout)
    except subprocess.TimeoutExpired:
        result = {"status": "deadline"}
    except (subprocess.CalledProcessError, ValueError):
        result = {"status": "connection_error"}
    answer = result.pop("answer", None)
    event(event="end", call=call, key=key, stage=stage, seconds=time.perf_counter()-start, **result)
    status = result["status"]
    if status in {"connection_error", "deadline"}:
        raise RuntimeError("connection error")
    if status == "invalid_json":
        raise ValueError(status)
    if status != "200":
        raise RuntimeError("HTTP " + status)
    return answer


def context_for(case):
    return {"tools": [TOOLS[s] for s in case["sources"]],
            "shortlist": case["baseline"][:5],
            "observations": list(view(case).values())}


def run_case(folder, case, key, slot, delay, live):
    started = time.perf_counter()
    checkpoint = ROOT / "plans" / (key + ".json")
    context = context_for(case)
    signature = hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()
    if not live:
        result = diagnose(case, method="baseline")
        result["mode"] = "local"
    else:
        previous = read(checkpoint) if checkpoint.exists() else {}
        if previous.get("signature") == signature:
            queries = previous["queries"]
        else:
            plan = request(key, "plan", context, slot, delay)
            queries = execute_plan(folder, case, plan)
            save(checkpoint, dict(signature=signature, queries=queries,
                                  tool_seconds=time.perf_counter()-started))
        answer = request(key, "decide", dict(context, results=queries), slot, delay)
        decision = validate(case, queries, answer)
        result = diagnose(case, decision, queries)
        result.update(mode="gemini", model=MODEL)
    result["incident_id"] = key
    result["incident_start_unix"] = case["start"]
    result["seconds"] = case["multi_seconds"] + time.perf_counter()-started
    if live and previous.get("signature") == signature:
        result["seconds"] += previous["tool_seconds"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gemini", action="store_true", help="Enable live requests on routed cases")
    parser.add_argument("--limit", type=int, help="Maximum new live incidents")
    parser.add_argument("--shuffle", action="store_true",
                        help="Process in deterministic opaque-ID order for budget-limited runs")
    parser.add_argument("--slot", type=int, default=1)
    parser.add_argument("--delay", type=float, default=6, help="Minimum interval between API request starts")
    parser.add_argument("--case", help="Restrict to this case ID from RCAEval")
    parser.add_argument("--suite", choices=["RE1", "RE2", "RE3"], help="Restrict to one benchmark suite")
    parser.add_argument("--retry", action="store_true", help="Revisit previously failed cases")
    parser.add_argument("--close-budget", action="store_true",
                        help="Record pending routed cases as budget fallbacks without sending requests")
    args = parser.parse_args()
    if args.close_budget and (args.gemini or args.retry):
        parser.error("--close-budget is offline and incompatible with --gemini and --retry")
    if args.gemini and not 1 <= args.slot <= len(keys()):
        parser.error("set GEMINI_API_KEY and choose a valid --slot")
    catalog = cases()
    if args.suite:
        catalog = catalog[catalog.suite == args.suite]
    if args.shuffle:
        catalog = catalog.sort_values("case", key=lambda names: names.map(case_id))
    if args.case:
        catalog = catalog[catalog.case == args.case]
        if catalog.empty:
            parser.error("unknown case")
    live_cases = failures = outages = 0
    for row in catalog.itertuples(index=False):
        key = case_id(row.case)
        case = read(ROOT / "features" / (key + ".json"))
        dest = ROOT / "agent" / (key + ".json")
        if dest.exists():
            old = read(dest)
            if old["mode"] != "fallback" or not (args.retry and args.gemini):
                continue
        live = needs_model(case)
        if live and not args.close_budget and (not args.gemini or (args.limit is not None and live_cases >= args.limit)):
            continue
        live_cases += int(live)
        try:
            result = run_case(DATA / row.case, case, key, args.slot, args.delay, live and not args.close_budget)
            if live and args.close_budget:
                result.update(mode="fallback", error="budget reserved")
        except (RuntimeError, ValueError) as exc:
            result = diagnose(case, method="baseline")
            result.update(mode="fallback", error=str(exc), incident_id=key,
                          incident_start_unix=case["start"], seconds=case["multi_seconds"])
        if live and not args.close_budget:
            failures = failures + 1 if result["mode"] == "fallback" else 0
            outages = outages + 1 if result.get("error") in ("HTTP 503", "HTTP 500", "connection error") else 0
        checks = read(ROOT / "audit" / (key + ".json"))
        if not audit(case, result) or not all(checks.get(r["id"]) for r in result["evidence"]):
            raise ValueError(f"Unverified evidence for {key}")
        save(dest, result)
        dest.with_suffix(".md").write_text(markdown(key, case, result), encoding="utf8")
        if live:
            print(key, result["mode"], result.get("error", ""), flush=True)
        if failures >= 5 or outages >= 3:
            raise SystemExit("Paused after consecutive failures. Review the request ledger.")
        if result["mode"] == "fallback" and result["error"] not in (
                "budget reserved",
                "HTTP 503", "HTTP 500", "invalid_json", "Invalid citation", "Unknown evidence ID",
                "Unknown query", "Duplicate service", "Unavailable tool or service", "connection error"):
            raise SystemExit(result["error"])
        if outages:
            time.sleep(10 * outages)
    print(Counter(read(p)["mode"] for p in (ROOT/"agent").glob("*.json")))


if __name__ == "__main__":
    main()
