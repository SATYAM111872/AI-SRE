"""Investigate RCAEval cases with read-only tools. The adaptive policy is the default."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from threading import Lock

from evaluate_all_baseline import record_live
from gemini_transport import keys
from investigator import (TOOLS, choose, diagnose, evidence_vote, execute_plan,
                          followup, investigation_context, markdown, needs_model, observe, options,
                          parse_vote, rerank, support, validate, view)
from telemetry import errors, extract, graph, incident_profile, profile_evidence, profile_order, rank_relative, timeline
from verify_evidence import audit, check_records
from prepare_cases import AGENT_PROFILE, OUT, ROOT, case_id, cases, read, save, signals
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
REVIEW = {
    "plan": "Choose tools that distinguish the relative ranking from plausible failing dependencies.",
    "decide": "Compare the first two hypotheses. Test the leader against the strongest competing cause.",
    "critic": "Challenge the prior diagnosis. Check contrary evidence before returning your own ranking.",
    "adjudicate": "Resolve the competing votes using measurements. Prefer specific evidence over vote count.",
}
SIGNALS = """ Relative ranks use log2 latency growth. Onset is seconds from incident start,
fraction is the share of high readings in 180s. Callers and dependencies count abnormal links.
Bursts are increases in log category rates. Missing measurements are inconclusive."""
COUNTERFACTUAL = """ Rank at least two services when available. Cite a query for a leading
hypothesis. If the first service were healthy, could the second explain the observations?
Set alternative_explains to yes, no or unknown. Treat this as a hypothesis."""
V4_INSTRUCTIONS = {
    "hypothesis": "Find the likely origin. Compare support and contradictions for the strongest candidates.",
    "verification": "Independently reconstruct the failure path. Look for evidence a dependency failed before its callers reacted.",
    "resolution": "Resolve the competing rankings by checking their cited measurements. Treat prior rankings as hypotheses.",
}
V4_EVIDENCE = """Investigate the first cause of this service incident. Each observation ID maps
to a candidate and each query ID maps to measured evidence on that service. In traces, arrows
run from caller to callee. Incoming call failures may be caused by a failing dependency of
the callee. Compare incoming and outgoing links, operation counts and before/after error rates.
Zero observed spans can mean missing coverage. A log peer is a mention in the same error pattern,
and does not by itself prove a dependency. Identify earlier sustained symptoms and local errors
that can explain later symptoms elsewhere. Compare candidates using the same evidence fields.
Percentiles are latency measurements, metric weights are capped and missing measurements are
inconclusive. Prioritize corroboration across telemetry sources. Rank services by likelihood of
origin. Cite a query for the leading candidate. Use low confidence if the evidence is sparse or
competing diagnoses remain plausible. Return only JSON."""
PROFILE_PROMPT = """Identify the service where the incident originated. Rank up to five distinct
service names from the supplied cards, best first. Diagnose from the measurements.
The statistical order is a prior. Test it against the alternatives.
1. Look for a localized process transition near onset. memory_pulse is [previous two-minute
median, first two-minute p95, incident median]. A large temporary rise with simultaneous
CPU spike suggests a rollout or restart, even when resource levels then return to normal.
cpu_coverage is the fraction observed [before,after]. Isolated loss of CPU measurements
plus failing callers can indicate a crash. Distinguish this from a monitoring gap.
These signals can identify the origin even if a caller reports most of the errors.
2. For persistent resource pressure favor local saturation. Otherwise compare proportional
latency increases. High p90 growth is useful even if p50 is stable. Multiple callers
slowing together suggest a shared dependency. A downstream network delay can leave
server-side spans fast. A socket increase or a generic client timeout may be secondary.
3. Ratios are after/before medians except early_p95_ratio which compares the first 120s
p95 with the preceding 120s median. Only increasing full-window metrics are listed.
Log hits and trace failures are [before,after], links are caller to callee.
Missing measurements are inconclusive. Return JSON with ranking and confidence."""
TRANSIENT = {"408", "500", "502", "503", "504", "connection_error", "deadline", "invalid_json"}
MAX_ATTEMPTS = 5


class Pending(Exception):
    """No valid decision is available. Preserve any completed rounds."""


MECHANISMS = ["process transition", "resource pressure", "network delay", "local exception",
              "dependency failure", "traffic change", "monitoring gap", "uncertain"]
STOP = ["conclude", "human_review"]
TOOL_PROMPT = """Investigate the origin of a service incident. The metric ranking is a prior.
memory_pulse gives prior 120s median, first 120s p95 and full incident median. A transient
memory peak plus a CPU burst or isolated loss of CPU sample coverage can signal a process
transition, even if only callers report errors. Consider instrumentation loss too.
Ratios compare incident and prior medians, except early p95 versus prior 120s median.
High proportional tail latency can locate a dependency even when callers have more errors.
window reads minute medians, errors checks log rates and novel patterns over 180s each side,
calls compares caller to callee span statistics over 90s each side. Pairs are [before,after].
Missing results or statuses are inconclusive. Use only supplied identifiers. Return JSON. """


def tool_schema(stage, ctx):
    def enum(items):
        return {"type": "STRING", "enum": list(items)}

    if stage == "select":
        lead = ctx["statistical_order"][0]
        fields = dict(hypothesis=enum(MECHANISMS), alternative=enum(MECHANISMS),
                      primary=enum(i for i, q in ctx["menu"].items() if q["service"] == lead),
                      rival=enum(i for i, q in ctx["menu"].items() if q["service"] != lead))
        instruction = ("Choose a primary tool for the leader and a rival tool for the most plausible "
                       "alternative service. Propose one possible mechanism for each.")
    else:
        choices = STOP + (list(ctx["menu"]) if stage == "inspect" else [])
        fields = dict(first=enum(ctx["results"]), second=enum(ctx["results"]), next_step=enum(choices),
                      cause=enum(MECHANISMS), probability={"type": "INTEGER", "minimum": 0, "maximum": 100},
                      explanation={"type": "STRING"})
        instruction = ("Cite the Q ID for the most likely origin in first and a DIFFERENT service's Q ID "
                       "in second. Give the estimated probability (0-100) for the leading service. "
                       "Explain briefly which measurements distinguish the two, and any uncertainty. "
                       "Choose conclude for sufficient support, human_review if unresolved, or an unused "
                       "T ID for one further discriminating measurement if available. "
                       "The final round must stop. Treat an earlier choice as provisional.")
    return TOOL_PROMPT + instruction, {"type": "OBJECT", "properties": fields, "required": list(fields)}


def payload(stage, context):
    text = json.dumps(context, separators=(",", ":"), allow_nan=False)
    if len(text) > (48000 if stage in V4_INSTRUCTIONS or "cards" in context else 18000):
        raise Pending("oversized context")
    plan = stage == "plan"
    prompt = PLAN if plan else DECIDE
    if stage in ("select", "inspect", "resolve"):
        prompt, spec = tool_schema(stage, context)
    elif "cards" in context:
        names = list(context["cards"])
        spec = {"type": "OBJECT", "required": ["ranking", "confidence"], "properties": {
            "ranking": {"type": "ARRAY", "minItems": min(3, len(names)), "maxItems": min(5, len(names)),
                        "items": {"type": "STRING", "enum": names}},
            "confidence": {"type": "STRING", "enum": ["low", "medium", "high"]}}}
    elif plan:
        spec = {"type": "OBJECT", "required": ["queries"], "properties": {
            "queries": {"type": "ARRAY", "minItems": 1, "maxItems": 3,
                        "items": {"type": "STRING", "enum": list(context["menu"])}}}}
    else:
        spec = schema(stage, context)
    if "cards" in context:
        prompt = PROFILE_PROMPT
    if stage in V4_INSTRUCTIONS:
        prompt = V4_EVIDENCE + " " + V4_INSTRUCTIONS[stage]
        spec["properties"]["ranking"]["minItems"] = min(2, len(context["observations"]))
    if "signals" in context:
        prompt += SIGNALS + " " + REVIEW[stage]
        if not plan:
            prompt += COUNTERFACTUAL
            spec["properties"]["alternative_explains"] = {"type": "STRING", "enum": ["yes", "no", "unknown"]}
            spec["required"].append("alternative_explains")
            spec["properties"]["ranking"]["minItems"] = min(2, len(context["observations"]))
    return {"system_instruction": {"parts": [{"text": prompt}]},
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
    _ledger_lock = Lock()

    def __init__(self, api_key, slot, calls, delay, output=None, max_attempts=MAX_ATTEMPTS):
        self.api_key, self.slot, self.left, self.delay = api_key, slot, calls, delay
        self.max_attempts = max_attempts
        self.ledger = (output or OUT) / "requests.jsonl"
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        self.next_start = 0
        if self.ledger.exists():
            for line in self.ledger.read_text().splitlines():
                row = json.loads(line)
                if row["slot"] == slot:
                    self.next_start = max(self.next_start, row.get("resume_after", 0))

    def record(self, **event):
        with self._ledger_lock, self.ledger.open("a", encoding="utf8") as handle:
            handle.write(json.dumps(dict(slot=self.slot, time=time.time(), **event)) + "\n")

    def begin(self, key, seconds):
        self.key, self.attempts = key, 0
        self.deadline = time.monotonic() + seconds

    def ask(self, stage, context, validate):
        body = payload(stage, context)
        for attempt in range(3):
            if self.left <= 0 or self.attempts >= self.max_attempts:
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
            minute_limit = status == "429" and "PerMinute" in reply.get("quota", "")
            if (status not in TRANSIENT and not minute_limit) or attempt == 2:
                raise Pending(status)


def investigate(folder, case, data, key, budget, v3=False):
    scores = support(case, data)
    order, evidence_gap, _ = rerank(scores)
    extra_context = {}
    if v3:
        data = dict(data, timeline=timeline(folder, case))
        extra_context = investigation_context(case, data, order)
        # Reserve a tool slot for a competing statistical leader.
        first = extra_context["relative"][:1]
        if first and first[0] in scores and first[0] != order[0]:
            order = list(dict.fromkeys([order[0], first[0], *order]))
    observations, menu = options(case, data, order)
    context = dict(observations=observations, menu=menu, evidence_scores=scores, **extra_context)
    path = (OUT/"v3" if v3 else OUT)/"rounds"/(key+".json")
    signature = hashlib.sha256(json.dumps([MODEL, PLAN, DECIDE, context, data["logs"], data["edges"]],
                                          sort_keys=True).encode()).hexdigest()
    state = read(path) if path.exists() else {}
    if state.get("signature") != signature:
        state = dict(signature=signature)

    def ask(stage, ctx, validator):
        request_input = payload(stage, ctx) if v3 else ctx
        digest = hashlib.sha256(json.dumps(request_input, sort_keys=True).encode()).hexdigest()
        if stage not in state or state.get(stage+"_input") != digest:
            if budget is None:
                raise ValueError(f"Missing or stale {stage} checkpoint for {key}")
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
    stages = ("decide", "critic", "adjudicate") if v3 else ("decide", "review")
    votes = []
    for stage in stages:
        def validate_answer(answer):
            names = parse_vote(answer, observations, queries)
            if v3:
                if (len(names) < min(2, len(observations)) or
                        answer.get("alternative_explains") not in ("yes", "no", "unknown")):
                    raise ValueError("Missing competing hypothesis")
                cited = next(q for q in queries if q["id"] == answer["query"])
                if cited["service"] not in names[:2]:
                    raise ValueError("Query must test a leading hypothesis")
            return names
        vote = ask(stage, ctx, validate_answer)
        proposal = validate_answer(vote)
        votes.append(vote)
        if v3:
            ranking, reasons = evidence_vote(extra_context, proposal, queries)
            gap = len(reasons[ranking[0]])
            conflict = (proposal[0] != extra_context["relative"][0] or ranking[0] != proposal[0]
                        or vote["alternative_explains"] != "no" or vote["confidence"] != "high")
            if stage == "adjudicate" or (stage == "critic" and votes[0]["ranking"][0] == vote["ranking"][0]):
                break
            if stage == "decide" and not conflict and gap >= 1:
                break
        else:
            ranking, gap, totals = rerank(scores, proposal)
        extra = followup(menu, queries, order, proposal, 0 if v3 else min(gap, evidence_gap), vote["confidence"])
        if stage == "review" or (not v3 and not extra):
            break
        queries += observe(folder, case, data, menu, extra, len(queries))
        ctx = dict(context, results=queries, prior_vote=votes.copy() if v3 else vote, additional_tools=extra)

    refs = {r["service"]: r["id"] for r in observations}
    top = ranking[0]
    cited = next(q for q in queries if q["id"] == vote["query"])
    related = next((q for q in queries if q["service"] == top), cited)
    decision = dict(ranking=ranking, citations=[refs[s] for s in ranking[:5]],
                    query=related["id"], confidence="unrated")
    result = diagnose(case, decision, queries)
    result.update(mode="gemini", model=MODEL, model_vote=vote, proposal=proposal, scores=scores,
                  margin=gap, rounds=1+len(votes))
    if v3:
        result.update(votes=votes, signals=extra_context["signals"], support=reasons)
    else:
        result["totals"] = totals
    reference = extra_context["relative"] if v3 else proposal
    result["confidence_bin"] = confidence_bin("gemini", gap, top == reference[0])
    return result


def investigate_v4(folder, case, data, key, budget):
    """Compare equal telemetry summaries, independently verify, then resolve disagreements."""
    observations, _ = options(case, data, sorted(support(case, data)))
    names = [r["service"] for r in observations]
    timing = timeline(folder, case)
    cards = []
    for i, name in enumerate(names, 1):
        metrics = [r for r in case["evidence"] if r["service"] == name and r["source"] == "metrics"][:4]
        incoming, outgoing = [], []
        for edge in data["edges"]:
            if edge["callee"] == name:
                incoming.append(edge)
            if edge["caller"] == name:
                outgoing.append(edge)
        def prioritized(edges):
            return sorted(edges, key=lambda edge: (
                not (edge["spans"][0] >= 5 and edge["spans"][1] == 0),
                -edge["change"], -sum(edge["spans"]), edge["caller"], edge["callee"]))
        cards.append(dict(id=f"Q{i}", tool="comparison", service=name,
                          result=dict(metrics=[{k: r[k] for k in ("indicator", "before", "after", "weight")}
                                               for r in metrics],
                                      timing=timing.get(name), logs=data["logs"].get(name),
                                      incoming=prioritized(incoming)[:4], outgoing=prioritized(outgoing)[:4])))
    path = OUT/"v4"/"rounds"/(key+".json")
    state = read(path) if path.exists() else {}
    votes = []

    def ask(stage, queries, **extra):
        ctx = dict(observations=[{k: r[k] for k in ("id", "service")} for r in observations],
                   results=queries, **extra)
        digest = hashlib.sha256(json.dumps([MODEL, payload(stage, ctx)], sort_keys=True).encode()).hexdigest()
        def validate_vote(answer):
            ranking = parse_vote(answer, observations, queries)
            if len(ranking) < min(2, len(names)):
                raise ValueError("expected competing candidates")
            return ranking
        if state.get(stage+"_input") != digest or stage not in state:
            if budget is None:
                raise ValueError(f"Missing or stale {stage} checkpoint for {key}")
            state[stage] = budget.ask(stage, ctx, validate_vote)
            state[stage+"_input"] = digest
            save(path, state)
        vote = state[stage]
        ranking = validate_vote(vote)
        # Each service has exactly one evidence card. Keep the model's reference
        # separately if it points to a competing service.
        citation = next(q["id"] for q in queries if q["service"] == ranking[0])
        review = dict(role=stage, **vote)
        if citation != vote["query"]:
            review.update(model_query=vote["query"], query=citation)
        votes.append(review)
        return ranking

    overview = [dict(card, result=dict(card["result"],
                     incoming=[{k: v for k, v in e.items() if k != "operations"}
                               for e in card["result"]["incoming"][:2]],
                     outgoing=[{k: v for k, v in e.items() if k != "operations"}
                               for e in card["result"]["outgoing"][:2]])) for card in cards]
    initial = ask("hypothesis", overview)
    # Verify independently on the same unbiased overview. Expand evidence symmetrically
    # for both leaders and the strongest statistical alternative before adjudicating.
    ranking = ask("verification", overview)
    queries = overview
    if initial[0] != ranking[0] or any(v["confidence"] != "high" for v in votes):
        targets = {*initial[:2], *ranking[:2], *rank_relative(case["evidence"])[:1]}
        queries = [card if card["service"] in targets else brief for card, brief in zip(cards, overview)]
        ranking = ask("resolution", queries, hypotheses=votes.copy())
    refs = {r["service"]: r["id"] for r in observations}
    vote = votes[-1]
    decision = dict(ranking=ranking, citations=[refs[s] for s in ranking],
                    query=vote["query"], confidence=vote["confidence"])
    result = diagnose(case, decision, queries)
    result.update(mode="gemini", model=MODEL, proposal=ranking, reviews=votes, initial=initial,
                  rounds=len(votes), margin=0, confidence_bin=confidence_bin("gemini", 0))
    return result


def profile_context(case, profile, order, reason, data):
    """Add new candidates before pruning. Give each service a single auditable card."""
    records = {}
    for r in sorted(case["evidence"], key=lambda r: ("values" not in r, -r["weight"])):
        records.setdefault(r["service"], r)
    names = list(dict.fromkeys(order[:5] + case["multi"][:5] + [
        r["service"] for r in view(dict(case, expanded=False)).values()]))
    cards = {}
    for name in names:
        log = data["logs"].get(name, {})
        card = dict(profile.get(name, {}))
        if log:
            card["logs"] = {k: log[k] for k in ("hits", "rows", "categories", "mentions")}
        for r in case["evidence"]:
            if r["source"] == "traces" and r["service"] == name:
                if r["indicator"] == "nonzero_status":
                    card["trace_failures"] = [r["before_hits"], r["after_hits"]]
                elif r["before"] > 0:
                    card["span_p95_ratio"] = round(r["after"]/r["before"], 3)
        links = [{k: e[k] for k in ("caller", "spans", "errors", "p95") if k in e}
                 for e in data["edges"] if e["callee"] == name]
        if links:
            card["incoming"] = links[:4]
        cards[name] = card
    return dict(statistical_order=order[:5], method=reason, cards=cards), records


def investigate_profile(case, context, records, key, budget, output):
    path = output/"rounds"/(key+".json")
    state = read(path) if path.exists() else {}
    cards = context["cards"]

    def validate_answer(answer):
        names = answer.get("ranking") if isinstance(answer, dict) else None
        if (not isinstance(names, list) or not min(3, len(cards)) <= len(names) <= 5
                or any(not isinstance(s, str) or s not in cards for s in names)
                or len(set(names)) != len(names) or answer.get("confidence") not in ("high", "medium", "low")):
            raise ValueError("Invalid candidate ranking")

    def ask(stage, ctx):
        digest = hashlib.sha256(json.dumps([MODEL, payload(stage, ctx)], sort_keys=True).encode()).hexdigest()
        if state.get(stage+"_input") != digest or stage not in state:
            if budget is None:
                raise ValueError(f"Missing or stale {stage} checkpoint for {key}")
            state[stage] = budget.ask(stage, ctx, validate_answer)
            state[stage+"_input"] = digest
            save(path, state)
        answer = state[stage]
        validate_answer(answer)
        return answer

    first = "diagnosis"
    initial = ask(first, context)
    votes = {first: initial}
    queries = [dict(id=f"Q{i}", service=s, tool="comparison", result=card)
               for i, (s, card) in enumerate(cards.items(), 1)]
    refs = {q["service"]: q["id"] for q in queries}
    reviews = [dict(role=stage, ranking=[records[s]["id"] for s in answer["ranking"]],
                    confidence=answer["confidence"], query=refs[answer["ranking"][0]])
               for stage, answer in votes.items()]
    final = list(votes.values())[-1]["ranking"]
    decision = dict(ranking=final, citations=reviews[-1]["ranking"], query=refs[final[0]],
                    confidence=reviews[-1]["confidence"])
    result = diagnose(case, decision, queries)
    result.update(mode="gemini", model=MODEL, proposal=final, reviews=reviews,
                  initial=initial["ranking"], rounds=len(votes),
                  confidence_bin=confidence_bin("gemini", 0))
    return result


def tool_candidates(case, order):
    visible = view(dict(case, expanded=False))
    return list(dict.fromkeys(order[:5] + case["multi"][:5] + [r["service"] for r in visible.values()]))


def investigate_tools(folder, case, profile, order, reason, key, budget, output):
    """The model controls both the first pair of tests and the optional next action."""
    path = output/"rounds"/(key+".json")
    saved = read(path) if path.exists() else {}
    names = tool_candidates(case, order)
    menu = {}
    for name in names:
        for source in case["sources"]:
            menu[f"T{len(menu)+1}"] = dict(service=name, tool=TOOLS[source])
    ctx = dict(statistical_order=order[:5], method=reason, profiles={s: profile.get(s, {}) for s in names},
               menu=menu, results={})
    history, queries, durations, data = {}, [], [], {}

    def ask(stage):
        body = payload(stage, ctx)
        spec = body["generationConfig"]["responseSchema"]["properties"]
        digest = hashlib.sha256(json.dumps([MODEL, body], sort_keys=True).encode()).hexdigest()

        def validate_answer(answer):
            if not isinstance(answer, dict) or set(answer) != set(spec):
                raise ValueError("Invalid decision fields")
            if any(answer[k] not in v["enum"] for k, v in spec.items() if "enum" in v):
                raise ValueError("Unknown choice")
            if stage != "select":
                if ctx["results"][answer["first"]]["service"] == ctx["results"][answer["second"]]["service"]:
                    raise ValueError("Expected competing services")
                if (type(answer["probability"]) is not int or not 0 <= answer["probability"] <= 100
                        or not isinstance(answer["explanation"], str) or not answer["explanation"].strip()):
                    raise ValueError("Invalid probability or explanation")

        if saved.get(stage+"_input") != digest or stage not in saved:
            if budget is None:
                raise ValueError(f"Missing or stale {stage} checkpoint for {key}")
            saved[stage] = budget.ask(stage, ctx, validate_answer)
            saved[stage+"_input"] = digest
            save(path, saved)
        validate_answer(saved[stage])
        history[stage] = saved[stage]
        return saved[stage]

    def inspect(tool_id):
        t = time.perf_counter()
        spec = menu[tool_id]
        if spec["tool"] == "errors" and "logs" not in data:
            data["logs"] = errors(folder/"logs.parquet", case["start"], set(names), detailed=True)
        if spec["tool"] == "calls" and "edges" not in data:
            data["edges"] = graph(folder/"traces.parquet", case["start"], detailed=True)
        q, = observe(folder, case, data, menu, [tool_id], len(queries))
        durations.append(time.perf_counter()-t)
        queries.append(q)
        ctx["results"][q["id"]] = dict(**menu.pop(tool_id), result=q["result"])

    plan = ask("select")
    ctx["plan"] = plan
    inspect(plan["primary"])
    inspect(plan["rival"])
    answer = ask("inspect")
    if answer["next_step"] not in STOP:
        inspect(answer["next_step"])
        ctx["previous"] = {k: answer[k] for k in ("first", "second", "cause")}
        ctx["menu"] = {}
        answer = ask("resolve")
    pair = [ctx["results"][answer[k]]["service"] for k in ("first", "second")]
    records = {}
    for r in sorted(case["evidence"], key=lambda r: ("values" not in r, -r["weight"])):
        records.setdefault(r["service"], r["id"])
    decision = dict(ranking=list(dict.fromkeys(pair+order))[:5], citations=[records[s] for s in pair],
                    query=answer["first"], confidence="low")
    report = diagnose(case, decision, queries)
    report.update(mode="gemini", model=MODEL, history=history, rounds=len(history), tool_seconds=durations,
                  confidence_bin=confidence_bin("gemini", 0), stop=answer["next_step"],
                  confidence="medium" if answer["next_step"]=="conclude" and answer["probability"]>=80 else "low")
    return report


def confidence_bin(route, gap, agrees=True):
    return f"{route}-{int(agrees)}-{int(gap >= 1)}-{int(gap >= 3)}"


def local_result(case, relative=False):
    if relative:
        order = rank_relative(case["evidence"]) or case["baseline"]
        result = diagnose(dict(case, baseline=order), method="baseline")
        result.update(mode="local", confidence_bin=confidence_bin("local", 0, order[0] == case["baseline"][0]))
        return result
    result = diagnose(case, method="baseline")
    strength = result["evidence"][0]["weight"]
    result.update(mode="local", confidence_bin=confidence_bin("local", strength/3))
    return result


def publish(key, case, result, calibration, output, folder=None):
    checks = (check_records(DATA/folder, case["start"], result["evidence"]) if folder is not None
              else read(ROOT/"audit"/(key+".json")))
    if not audit(case, result) or not all(checks.get(r["id"]) for r in result["evidence"]):
        raise Pending("unverified observation")
    estimate = calibration.get(key, {}).get(result["confidence_bin"])
    probability = estimate["probability"] if estimate else None
    label = "unrated" if probability is None else (
        "high" if probability >= .8 else "medium" if probability >= .5 else "low")
    if folder is not None:
        label = "low" if result.get("votes") else result["confidence"]
        if "reviews" in result:
            label = ("medium" if result["reviews"][-1]["confidence"] == "high"
                     and result["initial"][0] == result["ranking"][0] else "low")
        if result.get("votes") and result["ranking"][0] == result["proposal"][0] and result["margin"] >= 2:
            label = "medium"
        result.pop("confidence_bin")
    else:
        result["calibration"] = estimate
    result.update(incident_id=key, incident_start_unix=case["start"], confidence=label)
    if result.get("decision"):
        result["decision"]["confidence"] = label
    path = output/"agent"/(key+".json")
    report = markdown(key, case, result)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.with_suffix(".md").write_text(report, encoding="utf8")
    save(path, result)
    pending = output/"pending"/path.name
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


def run_adaptive(args, catalog, rows):
    v4 = getattr(args, "v4", False)
    version = getattr(args, "profile", None)
    output = OUT/version if version else OUT/"v4" if v4 else OUT/"v3" if args.v3 else OUT
    path = OUT/"calibration.json"
    if args.gemini:
        budget = Budget(keys()[args.slot-1], args.slot, args.calls, args.delay, output,
                        max_attempts=9 if v4 or version == AGENT_PROFILE else MAX_ATTEMPTS)
    calibration = read(path) if not args.v3 and path.exists() else {}
    live = completed = pending = failures = 0
    for row in catalog.itertuples(index=False):
        key = case_id(row.case)
        name = key+".json"
        if (output/"agent"/name).exists():
            continue
        start = time.monotonic()
        folder = DATA/row.case
        case = extract(folder, int(row.inject_time)) if args.v3 else read(ROOT/"features"/name)
        routed = needs_model(case)
        if routed and (not args.gemini or live >= args.limit or budget.left <= 0):
            pending += 1
            continue
        try:
            if version:
                profile = incident_profile(folder, case)
                order, reason = profile_order(case, profile)
                case = profile_evidence(case, profile)
            if routed:
                live += 1
                budget.begin(key, args.seconds)
                if version == AGENT_PROFILE:
                    result = investigate_tools(folder, case, profile, order, reason, key, budget, output)
                else:
                    data = signals(folder, case, key, fresh=args.v3, detailed=v4)
                    if version == "v5":
                        context, records = profile_context(case, profile, order, reason, data)
                        result = investigate_profile(case, context, records, key, budget, output)
                    elif v4:
                        result = investigate_v4(folder, case, data, key, budget)
                    else:
                        result = investigate(folder, case, data, key, budget, args.v3)
            elif version:
                result = diagnose(dict(case, baseline=order), method="baseline")
                result.update(mode="local", confidence_bin=confidence_bin("local", 0))
            else:
                result = local_result(case, args.v3)
            if version:
                result.update(statistical_order=order[:5], statistical_method=reason)
            result["run_seconds"] = time.monotonic()-start
            publish(key, case, result, calibration, output, row.case if args.v3 else None)
            if args.v3:
                order = result["ranking"][:5]
                truth = row.root_cause_service
                rank = order.index(truth)+1 if truth in order else 0
                rows.append(dict(key=key, suite=row.suite, dataset=row.dataset, fault=row.fault,
                                 system=output.name.upper(),
                                 route=result["mode"], top=order[0], rank=rank,
                                 hit=int(rank == 1), rr=1/rank if rank else 0))
            completed += 1
            if routed:
                failures = 0
                print(key, result["mode"], result["rounds"], result["root_cause_service"])
        except Pending as exc:
            save(output/"pending"/name, dict(reason=str(exc), time=time.time()))
            if not args.v3 or not routed:
                raise SystemExit(f"{key} pending ({exc}). Rerun after resolving the limit or outage.")
            pending += 1
            failures += 1
            print(f"{key} pending ({exc}).")
            # A single case can exhaust its own attempts while the batch still has quota.
            if str(exc) == "request budget reached" and budget.left > 0:
                continue
            if str(exc) not in TRANSIENT or failures >= 3:
                # Finish the local route without spending more quota or substituting predictions.
                budget.left = 0
    print(f"{completed} new reports, {pending} selected cases awaiting live review.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    policy = parser.add_mutually_exclusive_group()
    policy.add_argument("--"+AGENT_PROFILE, "--agent", dest="profile", action="store_const", const=AGENT_PROFILE,
                        help="Investigate two competing services with model-selected tools and optional follow-up")
    policy.add_argument("--v5", dest="profile", action="store_const", const="v5",
                        help="Compare process transitions, coverage and proportional latency with Gemini")
    policy.add_argument("--v4", action="store_true", help="Use symmetric evidence and independent Gemini verification")
    policy.add_argument("--v3", action="store_true", help="Use fresh telemetry, evidence voting and adaptive review")
    policy.add_argument("--original", action="store_true", help="Reproduce the two-call benchmark with fallbacks")
    parser.add_argument("--calls", type=int, help="Adaptive API attempt budget per run (default 5)")
    parser.add_argument("--seconds", type=int, help="Adaptive per-case deadline (default 420 seconds)")
    parser.add_argument("--gemini", action="store_true", help="Enable live requests on routed cases")
    parser.add_argument("--limit", type=int, help="Maximum new live incidents (adaptive default 1)")
    parser.add_argument("--shuffle", action="store_true",
                        help="Process in deterministic opaque-ID order for budget-limited runs")
    slots = parser.add_mutually_exclusive_group()
    slots.add_argument("--slot", type=int, default=1)
    slots.add_argument("--slots", nargs="+", type=int,
                       help="Split fresh profile investigations and the total call budget across key slots")
    parser.add_argument("--delay", type=float, help="Minimum interval between API request starts")
    parser.add_argument("--case", help="Restrict to this case ID from RCAEval")
    parser.add_argument("--suite", choices=["RE1", "RE2", "RE3"], help="Restrict to one benchmark suite")
    parser.add_argument("--retry", action="store_true", help="Revisit previously failed cases")
    parser.add_argument("--close-budget", action="store_true",
                        help="Record pending routed cases as budget fallbacks without sending requests")
    args = parser.parse_args()
    args.v3 = args.v3 or args.v4 or bool(args.profile)
    if args.v3 and not args.gemini:
        parser.error("Fresh investigations require --gemini")
    if args.original:
        if args.calls is not None or args.seconds is not None:
            parser.error("--calls and --seconds require the adaptive policy")
    else:
        if args.close_budget or args.retry:
            parser.error("Fallback options require --original. Adaptive runs resume automatically.")
        args.limit = 1 if args.limit is None else args.limit
        args.calls = (9 if args.v4 else 5) if args.calls is None else args.calls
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
    if args.slots and (not args.profile or len(set(args.slots)) != len(args.slots)
                       or min(args.slots) < 1 or max(args.slots) > len(keys())
                       or min(args.calls, args.limit) < len(args.slots)):
        parser.error("Use distinct available slots and at least one profile investigation and call per slot")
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
        rows = []
        try:
            if args.slots:
                count = len(args.slots)
                completed = {p.stem for p in (OUT/args.profile/"agent").glob("*.json")}
                catalog = catalog[~catalog.case.map(case_id).isin(completed)]
                with ThreadPoolExecutor(count) as pool:
                    tasks = []
                    for i, slot in enumerate(args.slots):
                        worker = argparse.Namespace(**vars(args))
                        worker.slot = slot
                        worker.calls = len(range(i, args.calls, count))
                        worker.limit = len(range(i, args.limit, count))
                        tasks.append(pool.submit(run_adaptive, worker, catalog.iloc[i::count], rows))
                    for task in tasks:
                        task.result()
            else:
                run_adaptive(args, catalog, rows)
        finally:
            record_live(rows)


if __name__ == "__main__":
    main()
