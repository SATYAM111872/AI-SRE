"""Investigate RCAEval cases with read-only tools. The adaptive policy is the default."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from gemini_transport import keys
from investigator import (TOOLS, choose, diagnose, execute_plan, followup, markdown, needs_model,
                          observe, options, parse_vote, rerank, support, validate, view)
from verify_evidence import audit
from prepare_cases import OUT, ROOT, case_id, cases, read, save, signals
from sre_flow import DATA

MODEL = "gemini-3.5-flash-lite"
LEDGER = ROOT / "requests.jsonl"
MAX_CALLS = 350
ORIGINAL_PLAN = """Investigate a service incident. You see observed increases, not proof of origin.
Choose 1-3 read-only queries for the most informative services using their E IDs.
window = metric medians across onset, errors = error categories and service mentions,
calls = caller/callee links in the first 90s. Use only tools listed as available.
Inspect competing causes, prefer errors and calls when available.
Return a JSON queries array. Each entry must have a tool and an observed evidence id."""
ORIGINAL_DECIDE = """Locate the likely origin. Distinguish client symptoms from failures at dependencies.
Use query results, error categories, mentions and onset. Empty query results are inconclusive.
Return the ranking, query and confidence as JSON. Evidence IDs have no ranking significance.
Choose up to five DISTINCT services in descending likelihood using one supplied E ID per
service as its primary evidence. Supply at least three if available. Cite the most useful
Q ID. Confidence is low, medium or high. Use low when ambiguous."""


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
    prompt = ORIGINAL_PLAN if stage == "plan" else ORIGINAL_DECIDE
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
    result = transport(api_keys[slot-1], payload, 28, socket_timeout=25)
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


PLAN = """Select up to three distinct tool IDs for a root cause investigation. Inspect a plausible
origin and a competing service. Prefer local exceptions and caller/callee comparisons over
repeating a latency observation. Use the supplied menu only. Return a JSON queries array."""
DECIDE = """Rank the likely origin of the incident. A slow caller may be waiting on a dependency.
Check for new local exceptions, callers reporting downstream failures and resource anomalies.
Log and link count pairs are [before, after], over 180 and 90 seconds per side respectively.
known counts non-null statuses. A missing link or unknown status is inconclusive.
Metric medians cover the minute before and the first two minutes after onset.
Return up to five distinct observed E IDs in order, one per service. Cite one useful Q ID.
Use low confidence for conflicting evidence. If reviewing a prior vote, reconsider it against
the new results. Return only JSON."""
TRANSIENT = {"408", "500", "502", "503", "504", "connection_error", "deadline", "invalid_json"}
MAX_ATTEMPTS = 5


class Pending(Exception):
    """No valid decision is available. Preserve any completed rounds."""


def payload(stage, context):
    text = json.dumps(context, separators=(",", ":"), allow_nan=False)
    if len(text) > 18000:
        raise Pending("oversized context")
    plan = stage == "plan"
    if plan:
        spec = {"type": "OBJECT", "required": ["queries"], "properties": {
            "queries": {"type": "ARRAY", "minItems": 1, "maxItems": 3,
                        "items": {"type": "STRING", "enum": list(context["menu"])}}}}
    else:
        spec = schema(stage, context)
    return {"system_instruction": {"parts": [{"text": PLAN if plan else DECIDE}]},
            "contents": [{"parts": [{"text": text}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": spec,
                                 "maxOutputTokens": 512, "temperature": 0}}


def transport(api_key, body, timeout, socket_timeout=90):
    worker = Path(__file__).with_name("gemini_transport.py")
    try:
        reply = subprocess.run([sys.executable, "-I", str(worker)], timeout=timeout, capture_output=True,
                               input=json.dumps(dict(model=MODEL, api_key=api_key, payload=body,
                                                     timeout=min(socket_timeout, timeout-1))).encode(), check=True)
        return json.loads(reply.stdout)
    except subprocess.TimeoutExpired:
        return {"status": "deadline"}
    except (subprocess.CalledProcessError, ValueError):
        return {"status": "connection_error"}


class Budget:
    def __init__(self, api_key, slot, calls, delay):
        self.api_key, self.slot, self.left, self.delay = api_key, slot, calls, delay
        self.ledger = OUT / "requests.jsonl"
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        self.next_start = 0
        if self.ledger.exists():
            for line in self.ledger.read_text().splitlines():
                row = json.loads(line)
                if row["slot"] == slot:
                    self.next_start = max(self.next_start, row.get("resume_after", 0))

    def record(self, **event):
        with self.ledger.open("a", encoding="utf8") as handle:
            handle.write(json.dumps(dict(slot=self.slot, time=time.time(), **event)) + "\n")

    def begin(self, key, seconds):
        self.key, self.attempts = key, 0
        self.deadline = time.monotonic() + seconds

    def ask(self, stage, context, validate):
        body = payload(stage, context)
        for attempt in range(3):
            if self.left <= 0 or self.attempts >= MAX_ATTEMPTS:
                raise Pending("request budget reached")
            wait = max(0, self.next_start-time.time())
            if time.monotonic()+wait+2 >= self.deadline:
                raise Pending("cooldown or case deadline")
            time.sleep(wait)
            timeout = min(115, self.deadline-time.monotonic())
            if timeout < 2:
                raise Pending("case deadline")
            self.left -= 1
            self.attempts += 1
            self.next_start = time.time()+self.delay
            self.record(event="start", key=self.key, stage=stage, resume_after=self.next_start)
            start = time.monotonic()
            reply = transport(self.api_key, body, timeout)
            answer = reply.pop("answer", None)
            status = reply.pop("status")
            if status == "200":
                try:
                    validate(answer)
                except ValueError:
                    status = "invalid_json"
            hint = re.fullmatch(r"(\d+(?:\.\d+)?)s?", str(reply.get("retry_after", "")))
            if status in TRANSIENT or status == "429":
                delay = max(8 * 2**attempt, float(hint[1]) if hint else 0)
                self.next_start = max(self.next_start, time.time()+delay)
            self.record(event="end", key=self.key, stage=stage, status=status,
                        seconds=time.monotonic()-start, resume_after=self.next_start, **reply)
            if status == "200":
                return answer
            if status not in TRANSIENT or attempt == 2:
                raise Pending(status)


def investigate(folder, case, data, key, budget):
    scores = support(case, data)
    order, evidence_gap, _ = rerank(scores)
    observations, menu = options(case, data, order)
    context = dict(observations=observations, menu=menu, evidence_scores=scores)
    path = OUT/"rounds"/(key+".json")
    signature = hashlib.sha256(json.dumps([MODEL, PLAN, DECIDE, context, data["logs"], data["edges"]],
                                          sort_keys=True).encode()).hexdigest()
    state = read(path) if path.exists() else {}
    if state.get("signature") != signature:
        state = dict(signature=signature)

    def ask(stage, ctx, validator):
        digest = hashlib.sha256(json.dumps(ctx, sort_keys=True).encode()).hexdigest()
        if stage not in state or state.get(stage+"_input") != digest:
            state[stage] = budget.ask(stage, ctx, validator)
            state[stage+"_input"] = digest
            save(path, state)
        return state[stage]

    def validate_plan(answer):
        ids = answer.get("queries") if isinstance(answer, dict) else None
        if not ids:
            raise ValueError("missing queries")
        return choose(menu, order, ids)

    ids = validate_plan(ask("plan", context, validate_plan))
    queries = observe(folder, case, data, menu, ids)
    ctx = dict(context, results=queries)
    for stage in ("decide", "review"):
        def validate_answer(answer):
            return parse_vote(answer, observations, queries)
        vote = ask(stage, ctx, validate_answer)
        proposal = validate_answer(vote)
        ranking, gap, totals = rerank(scores, proposal)
        extra = followup(menu, queries, order, proposal, min(gap, evidence_gap), vote["confidence"])
        if stage == "review" or not extra:
            break
        queries += observe(folder, case, data, menu, extra, len(queries))
        ctx = dict(context, results=queries, prior_vote=vote, additional_tools=extra)

    refs = {r["service"]: r["id"] for r in observations}
    top = ranking[0]
    cited = next(q for q in queries if q["id"] == vote["query"])
    related = next((q for q in queries if q["service"] == top), cited)
    decision = dict(ranking=ranking, citations=[refs[s] for s in ranking[:5]],
                    query=related["id"], confidence="unrated")
    result = diagnose(case, decision, queries)
    result.update(mode="gemini", model=MODEL, model_vote=vote, proposal=proposal, scores=scores,
                  totals=totals, margin=gap, rounds=3 if stage == "review" else 2,
                  confidence_bin=confidence_bin("gemini", gap, proposal[0] == top))
    return result


def confidence_bin(route, gap, agrees=True):
    return f"{route}-{int(agrees)}-{int(gap >= 1)}-{int(gap >= 3)}"


def local_result(case):
    result = diagnose(case, method="baseline")
    strength = result["evidence"][0]["weight"]
    result.update(mode="local", confidence_bin=confidence_bin("local", strength/3))
    return result


def publish(key, case, result, calibration):
    checks = read(ROOT/"audit"/(key+".json"))
    if not audit(case, result) or not all(checks.get(r["id"]) for r in result["evidence"]):
        raise Pending("unverified observation")
    estimate = calibration.get(key, {}).get(result["confidence_bin"])
    probability = estimate["probability"] if estimate else None
    label = "unrated" if probability is None else (
        "high" if probability >= .8 else "medium" if probability >= .5 else "low")
    result.update(incident_id=key, incident_start_unix=case["start"], confidence=label,
                  calibration=estimate)
    if result.get("decision"):
        result["decision"]["confidence"] = label
    path = OUT/"agent"/(key+".json")
    report = markdown(key, case, result)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.with_suffix(".md").write_text(report, encoding="utf8")
    save(path, result)
    pending = OUT/"pending"/path.name
    if pending.exists():
        save(pending, dict(resolved=True, time=time.time()))


def run_original(args, catalog):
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


def run_adaptive(args, catalog):
    if args.gemini:
        budget = Budget(keys()[args.slot-1], args.slot, args.calls, args.delay)
    path = OUT/"calibration.json"
    calibration = read(path) if path.exists() else {}
    live = completed = pending = 0
    for row in catalog.itertuples(index=False):
        key = case_id(row.case)
        name = key+".json"
        if (OUT/"agent"/name).exists():
            continue
        case = read(ROOT/"features"/name)
        routed = needs_model(case)
        if routed and (not args.gemini or live >= args.limit or budget.left <= 0):
            pending += 1
            continue
        start = time.monotonic()
        try:
            if routed:
                live += 1
                budget.begin(key, args.seconds)
                folder = DATA/row.case
                data = signals(folder, case, key)
                result = investigate(folder, case, data, key, budget)
            else:
                result = local_result(case)
            result["run_seconds"] = time.monotonic()-start
            publish(key, case, result, calibration)
            completed += 1
            if routed:
                print(key, result["mode"], result["rounds"], result["root_cause_service"])
        except Pending as exc:
            save(OUT/"pending"/name, dict(reason=str(exc), time=time.time()))
            raise SystemExit(f"{key} pending ({exc}). Rerun after resolving the limit or outage.")
    print(f"{completed} new reports, {pending} selected cases awaiting live review.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original", action="store_true", help="Reproduce the two-call benchmark with fallbacks")
    parser.add_argument("--calls", type=int, help="Adaptive API attempt budget per run (default 5)")
    parser.add_argument("--seconds", type=int, help="Adaptive per-case deadline (default 420 seconds)")
    parser.add_argument("--gemini", action="store_true", help="Enable live requests on routed cases")
    parser.add_argument("--limit", type=int, help="Maximum new live incidents (adaptive default 1)")
    parser.add_argument("--shuffle", action="store_true",
                        help="Process in deterministic opaque-ID order for budget-limited runs")
    parser.add_argument("--slot", type=int, default=1)
    parser.add_argument("--delay", type=float, help="Minimum interval between API request starts")
    parser.add_argument("--case", help="Restrict to this case ID from RCAEval")
    parser.add_argument("--suite", choices=["RE1", "RE2", "RE3"], help="Restrict to one benchmark suite")
    parser.add_argument("--retry", action="store_true", help="Revisit previously failed cases")
    parser.add_argument("--close-budget", action="store_true",
                        help="Record pending routed cases as budget fallbacks without sending requests")
    args = parser.parse_args()
    if args.original:
        if args.calls is not None or args.seconds is not None:
            parser.error("--calls and --seconds require the adaptive policy")
    else:
        if args.close_budget or args.retry:
            parser.error("Fallback options require --original. Adaptive runs resume automatically.")
        args.limit = 1 if args.limit is None else args.limit
        args.calls = 5 if args.calls is None else args.calls
        args.seconds = 420 if args.seconds is None else args.seconds
        if min(args.calls, args.seconds) < 1:
            parser.error("invalid time or call budget")
    if args.delay is None:
        args.delay = 6 if args.original else 8
    if args.delay < 0 or (args.limit is not None and args.limit < 1):
        parser.error("invalid delay or limit")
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
    if args.original:
        run_original(args, catalog)
    else:
        run_adaptive(args, catalog)


if __name__ == "__main__":
    main()
