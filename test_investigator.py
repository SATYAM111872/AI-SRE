"""Offline regression checks. No downloaded cases or API credentials required."""
from pathlib import Path
import json
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd

import compare_systems
import gemini_agent
from investigator import evidence_vote, choose, execute_plan, needs_model, parse_vote, rerank, validate
import sre_flow
from telemetry import (dependencies, errors, extract, graph, incident_profile, profile_evidence,
                       profile_order, propagation, rank_relative, timeline)
from verify_evidence import check_records
from compare_systems import calibrate, measure, paired, paired_changes
from evaluate_all_baseline import ranking_sections, update_results


class IncidentTest(unittest.TestCase):
    def test_transient_survives_flat_medians_and_replays_from_source(self):
        pd.DataFrame(dict(time=range(420), api_mem=[10]*120+[25]*30+[10]*270,
                          caller_cpu=[1]*120+[1.2]*300)).to_parquet(self.folder/"metrics.parquet")
        case = extract(self.folder, 120)
        profile = incident_profile(self.folder, case)
        self.assertEqual(profile_order(case, profile), (["api", "caller"], "onset"))
        record = profile_evidence(case, profile)["evidence"][-1]
        self.assertTrue(check_records(self.folder, 120, [record])[record["id"]])
        record["values"][1] += 5
        self.assertFalse(check_records(self.folder, 120, [record])[record["id"]])

    def test_missing_cpu_is_different_from_idle(self):
        pd.DataFrame(dict(time=range(20), down_cpu=[1]*10+[None]*10,
                          idle_cpu=[1]*10+[0]*10)).to_parquet(self.folder/"metrics.parquet")
        case = extract(self.folder, 10)
        profile = incident_profile(self.folder, case)
        self.assertNotIn("cpu_coverage", profile["idle"])
        self.assertEqual(profile_order(case, profile)[0], ["down"])
        r = profile_evidence(case, profile)["evidence"][-1]
        self.assertTrue(check_records(self.folder, 10, [r])[r["id"]])

    def test_relative_latency_breaks_capped_ties(self):
        records = [dict(source="metrics", service=s, indicator="latency-90",
                        before=1, after=value, weight=10)
                   for s, value in (("caller", 5), ("callee", 100))]
        records.append(dict(source="logs", service="other", weight=100))
        self.assertEqual(rank_relative(records), ["callee", "caller"])
        records.append(dict(source="metrics", service="caller", indicator="cpu", weight=10))
        self.assertEqual(rank_relative(records), ["caller", "callee"])

    def test_relative_without_valid_latency(self):
        self.assertEqual(rank_relative([]), [])
        records = [dict(source="metrics", service=s, indicator="latency-50",
                        before=0, after=10, weight=w) for s, w in (("a", 2), ("b", 5))]
        self.assertEqual(rank_relative(records), ["b", "a"])

    def test_challenger_requires_corroboration_and_a_query(self):
        signals = {s: dict(callers=0, dependencies=0, bursts={}) for s in "ab"}
        ctx = dict(relative=["b"], signals=signals)
        vote = ["a", "b"]
        queries = [dict(service="b")]
        self.assertEqual(evidence_vote(ctx, vote, queries)[0], vote)
        signals["b"]["callers"] = 2
        self.assertEqual(evidence_vote(ctx, vote, [])[0], vote)
        self.assertEqual(evidence_vote(ctx, vote, queries)[0], ["b", "a"])
        signals["a"]["bursts"] = {"exception": .5}
        self.assertEqual(evidence_vote(ctx, vote, queries)[0], vote)

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name) / "re3ob_do_not_send_f1_1"
        self.folder.mkdir()
        pd.DataFrame({"time": list(range(12)), "web_cpu": [1]*6 + [1.1]*6,
                      "cart_cpu": [1]*12}).to_parquet(self.folder/"metrics.parquet")

    def test_single_call_and_agent_share_transport_without_raw_messages(self):
        report = dict(incident_id="blind", incident_time_utc="time", coverage={},
                      ranking=[dict(service="cart", score=5, evidence=[dict(reference="r1")])],
                      log_summary=[dict(service="cart", matching_messages=1, reference="r2", example="private")],
                      trace_summary=[])
        result = dict(status="200", usage={"promptTokenCount": 10},
                      answer=dict(top_service="cart", evidence_references=["r1"]))
        with patch.object(sre_flow, "keys", return_value=["fake"]), patch.object(
                sre_flow, "generate", return_value=result) as send:
            review = sre_flow.ask_gemini(report)
        self.assertEqual(review["usage"]["promptTokenCount"], 10)
        self.assertNotIn("private", str(send.call_args))
        self.assertEqual(send.call_count, 1)

    def test_fresh_local_route_reads_raw_telemetry_without_prior_reports(self):
        from argparse import Namespace
        args = Namespace(v3=True, gemini=True, slot=1, calls=1, delay=0, limit=1)
        catalog = pd.DataFrame([dict(case=self.folder.name, suite="synthetic",
                                     dataset="fixture", fault="test", inject_time=6,
                                     root_cause_service="cart")])
        rows = []
        with patch.object(gemini_agent, "DATA", self.folder.parent), patch.object(
                gemini_agent, "OUT", self.folder.parent/"reports"), patch.object(
                gemini_agent, "keys", return_value=["fake"]), patch.object(
                gemini_agent, "read", side_effect=AssertionError("Read old state")), patch.object(
                gemini_agent, "transport") as transport:
            gemini_agent.run_adaptive(args, catalog, rows)
        transport.assert_not_called()
        self.assertEqual(rows[0]["route"], "local")
        self.assertEqual(rows[0]["top"], "web")
        self.assertEqual(rows[0]["hit"], 0)

    def test_only_observed_sources(self):
        case = extract(self.folder, 6)
        self.assertEqual(case["multi"], case["baseline"])
        self.assertFalse(needs_model(case))
        with self.assertRaises(ValueError):
            execute_plan(self.folder, case, {"queries": [{"tool": "errors", "id": "E1"}]})

    def test_agent_verifies_the_saved_report_and_counts_retries(self):
        from argparse import Namespace
        root = self.folder.parent
        output = root/"v6"
        pd.DataFrame({"time": range(12), "web_cpu": [1]*6+[1.2]*6,
                      "cart_cpu": [1]*6+[1.1]*6}).to_parquet(self.folder/"metrics.parquet")
        pd.DataFrame({"timestamp": [5, 6], "container_name": ["web"]*2,
                      "message": ["private message"]*2}).to_parquet(self.folder/"logs.parquet")
        catalog = pd.DataFrame([dict(case=self.folder.name, suite="sample", dataset="fixture",
                                     fault="cpu", inject_time=6, root_cause_service="cart")])
        args = Namespace(v3=True, profile="v6", gemini=True, slot=1, calls=4, seconds=60, delay=0, limit=1)
        replies = [dict(status="503"), dict(status="200", tokens=12, answer=dict(
            primary="T1", rival="T3", hypothesis="resource pressure", alternative="network delay")),
            dict(status="200", tokens=18, answer=dict(first="Q1", second="Q2", cause="resource pressure",
                 probability=75, explanation="Higher CPU usage on web.", next_step="human_review"))]
        for module in (gemini_agent, compare_systems):
            self.enterContext(patch.object(module, "DATA", root))
            self.enterContext(patch.object(module, "OUT", root))
        self.enterContext(patch.object(compare_systems, "AGENT", output))
        self.enterContext(patch.object(compare_systems, "cases", return_value=catalog))
        self.enterContext(patch("gemini_agent.keys", return_value=["dummy"]))
        self.enterContext(patch("gemini_agent.time.sleep"))
        send = self.enterContext(patch("gemini_agent.transport", side_effect=replies))
        rows = []
        with patch("builtins.print"):
            gemini_agent.run_adaptive(args, catalog, rows)
            compare_systems.evaluate_agent()
        self.assertEqual(send.call_count, 3)
        metrics = json.loads((output/"metrics.json").read_text())
        self.assertEqual(rows[0]["system"], "V6")
        self.assertEqual(metrics["system"], "V6")
        for timing in (metrics["overall"], *metrics["api"].values(), *metrics["tools"].values()):
            self.assertLessEqual(timing["p50_seconds"], timing["p95_seconds"])
        self.assertEqual(metrics["overall"]["p50_seconds"], metrics["overall"]["median_seconds"])
        self.assertEqual(metrics["api"]["all"]["retries"], 1)
        self.assertEqual(metrics["overall"]["known_tokens"], 30)
        self.assertEqual(metrics["overall"]["mrr_at_5"], .5)
        self.assertEqual(metrics["overall"]["investigation"]["error_stage"]["ranked_second"], 1)
        self.assertEqual(metrics["overall"]["investigation"]["errors_sent_for_review"], 1)
        self.assertIsNone(metrics["human_review"]["explanation"]["unsupported_rate"])
        path = next((output/"agent").glob("*.json"))
        report = json.loads(path.read_text())
        report["recommended_action"] = "Incorrect action"
        path.write_text(json.dumps(report))
        with self.assertRaisesRegex(ValueError, "recommended_action"):
            compare_systems.evaluate_agent()

    def test_link_never_crosses_trace_boundary(self):
        spans = [
            ("a", "1", "", "web"), ("a", "2", "1", "cart"),
            ("b", "1", "", "other"), ("b", "3", "1", "email")]
        frame = pd.DataFrame(spans, columns=["traceID", "spanID", "parentSpanID", "serviceName"])
        frame["duration"] = 300
        frame["startTimeMillis"] = 6100
        frame.to_parquet(self.folder / "traces.parquet")
        edges = dependencies(self.folder, 6, "web")
        self.assertEqual([(e["caller"], e["callee"]) for e in edges], [("web", "cart")])

    def test_discovery_validation_and_privacy(self):
        pd.DataFrame({"timestamp": list(range(12)), "container_name": ["cart"]*12,
                      "message": ["routine"]*6 + ["ValueException private-123"]*6}).to_parquet(
                          self.folder/"logs.parquet")
        case = extract(self.folder, 6)
        self.assertTrue(needs_model(case))
        self.assertEqual(case["baseline"], ["web"])
        self.assertEqual(case["multi"][0], "cart")
        options = gemini_agent.context_for(case)
        ref = next(r["id"] for r in options["observations"] if r["service"] == "cart")
        plan = {"queries": [{"tool": "errors", "id": ref}]}
        decision = {"ranking": [ref, "E1"], "query": "Q1", "confidence": "medium"}
        with patch.object(gemini_agent, "ROOT", self.folder), patch.object(
                gemini_agent, "request", side_effect=[plan, decision]) as api:
            result = gemini_agent.run_case(self.folder, case, "abc", 1, 0, True)
            self.assertEqual(result["root_cause_service"], "cart")
            requests = str(api.call_args_list)
            for secret in ("private-123", self.folder.name, "root_cause_service"):
                self.assertNotIn(secret, requests)
            self.assertIn("error_lines", requests)
            api.reset_mock(side_effect=True)
            api.return_value = decision
            gemini_agent.run_case(self.folder, case, "abc", 1, 0, True)
            self.assertEqual(api.call_count, 1)
            self.assertEqual(api.call_args.args[1], "decide")
        with self.assertRaises(ValueError):
            validate(case, result["queries"], dict(decision, ranking=["E999"]))
        with self.assertRaises(ValueError):
            validate(case, result["queries"], dict(decision, query="Q2"))
        with self.assertRaises(ValueError):
            execute_plan(self.folder, case, {"queries": [{"id": ref, "tool": "../read"}]})
        fake = dict(result["evidence"][0], after_hits=50)
        self.assertFalse(check_records(self.folder, 6, [fake])[ref])

    def test_timeout_records_attempt_and_keeps_secret_out_of_arguments(self):
        case = extract(self.folder, 6)
        context = gemini_agent.context_for(case)
        path = self.folder / "requests.jsonl"
        with patch.object(gemini_agent, "LEDGER", path), patch.object(
                gemini_agent, "keys", return_value=["fake-secret"]), patch.object(
                subprocess, "run", side_effect=subprocess.TimeoutExpired("transport", 28)) as run:
            with self.assertRaisesRegex(RuntimeError, "connection error"):
                gemini_agent.request("abc", "plan", context, 1, 0)
        self.assertNotIn("fake-secret", str(run.call_args.args))
        self.assertNotIn("fake-secret", path.read_text())
        self.assertEqual([json.loads(line)["event"] for line in path.read_text().splitlines()], ["start", "end"])
        self.assertEqual(json.loads(path.read_text().splitlines()[-1])["status"], "deadline")

    def test_missing_rank_is_scored_as_miss_and_unfinished_cases_are_not_paired(self):
        frame = pd.DataFrame([
            dict(incident="a", method="baseline", truth="web", prediction="web", rank=1),
            dict(incident="b", method="baseline", truth="cart", prediction="web", rank=None),
            dict(incident="b", method="agent", truth="cart", prediction="cart", rank=1),
        ])
        comparison = paired(frame)
        self.assertEqual(comparison["agent"], dict(paired=1, changed=1, fixed=1, regressed=0))
        group = frame[frame.method == "baseline"].assign(correct=[True, False], seconds=1,
            fault="mem", indicator="mem", tied=False, facts=1, verified=1, calls=0,
            tool_calls=0, api_seconds=0, tokens=0, mode="baseline")
        stats = measure(group)
        self.assertEqual(stats["mrr_at_5"], .5)
        self.assertEqual(stats["accuracy_at_3"], .5)


class AdaptiveTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.enterContext(patch.object(gemini_agent, "OUT", self.path))
        self.enterContext(patch("gemini_agent.time.sleep"))
        self.transport = self.enterContext(patch.object(gemini_agent, "transport"))
        self.budget = gemini_agent.Budget("dummy", 1, 5, 0)
        self.budget.begin("abc", 420)

    def test_investigator_selects_tools_and_replays_the_optional_followup(self):
        case = dict(start=10, sources=["metrics", "logs"], baseline=["web", "db"],
                    multi=["web", "db"], expanded=True,
                    evidence=[dict(service=s, indicator="cpu", weight=1, id="E"+s,
                                   source="metrics", before=1, after=2) for s in ("web", "db")])
        plan = dict(primary="T1", rival="T4", hypothesis="network delay", alternative="local exception")
        inspect = dict(first="Q1", second="Q2", cause="network delay", probability=60,
                       next_step="T3", explanation="Check a second window.")
        final = dict(inspect, first="Q3", second="Q1", probability=55, next_step="human_review")
        self.transport.side_effect = [dict(status="200", answer=a) for a in
                                      (plan, inspect, dict(final, second="Q2"), final)]
        run = gemini_agent.investigate_tools
        args = (self.path, case, {}, case["baseline"], "relative", "abc")
        with patch("investigator.metric_window", return_value={"values": {"cpu": [1,2,2]}}), patch(
                "gemini_agent.errors", return_value={}) as logs, patch("gemini_agent.graph") as traces:
            report = run(*args, self.budget, self.path)
            self.assertEqual(logs.call_count, 1)
            traces.assert_not_called()
            replay = run(*args, None, self.path)
            with self.assertRaisesRegex(ValueError, "stale"):
                run(self.path, case, {"web": {"cpu_ratio": 2}}, *args[3:], None, self.path)
        self.assertEqual(report["queries"], replay["queries"])
        self.assertEqual([q["tool_id"] for q in report["queries"]], ["T1", "T4", "T3"])
        self.assertEqual(report["ranking"], ["db", "web"])
        self.assertEqual(report["stop"], "human_review")
        self.assertEqual(report["rounds"], 3)
        self.assertEqual(self.transport.call_count, 4)
        prompts = [json.loads(c.args[1]["contents"][0]["parts"][0]["text"])
                   for c in self.transport.call_args_list]
        self.assertFalse(prompts[0]["results"])
        self.assertEqual(list(prompts[1]["results"]), ["Q1","Q2"])
        self.assertFalse(prompts[2]["menu"])
        self.assertNotIn("root_cause_service", str(prompts))

    def test_agent_paired_changes_skip_unavailable_history(self):
        frame = pd.DataFrame(dict(truth=["a"]*5, previous=["a", "b", "b", "a", None],
                                  prediction=["b", "a", "c", "a", "a"],
                                  correct=[False, True, False, True, True]))
        changes = paired_changes(frame, "previous")
        self.assertEqual(changes, dict(n=4, previous_correct=2, changed=3, fixed=1, regressed=1,
                                       net=0, correction_rate=.5, regression_rate=.5))

    def test_ranking_tables_separate_suites_and_pending_cases(self):
        original = pd.DataFrame({"method": ["baseline"]*3 + ["agent"]*3,
                                 "incident": ["a", "b", "c"]*2, "suite": ["RE1", "RE2", "RE3"]*2,
                                 "rank": [1, 2, None, 1, 1, 4]})
        adaptive = pd.DataFrame({"system": ["V2 local", "V2 gemini", "Replay"],
                                 "suite": ["RE1", "RE3", "RE2"], "key": ["a", "c", "b"],
                                 "rank": [1, 2, 1]})
        results = ranking_sections(original, adaptive)
        sections = results.split("## ")[1:]
        self.assertEqual([s.splitlines()[0] for s in sections], ["All", "RE1", "RE2", "RE3"])
        for section in sections:
            rows = [line.split("|")[1].strip() for line in section.splitlines() if line.startswith("|")]
            self.assertEqual(rows, ["System", "---", "Baseline", "V1", "V2", "V3"])
        self.assertIn("| Baseline | 1/3 | 33.33%", sections[0])
        self.assertIn("| V2 | Pending |", sections[0])
        self.assertIn("| V2 | 1/1 | 100.00%", sections[1])
        self.assertIn("| V2 | Pending |", sections[2])
        self.assertIn("| V2 | 0/1 | 0.00%", sections[3])
        adaptive.loc[2, "system"] = "V2 local"
        self.assertIn("| V2 | 2/3 | 66.67%", ranking_sections(original, adaptive))
        live = adaptive.assign(system="V3", rank=[1, 1, 1])
        combined = ranking_sections(original, pd.concat([adaptive, live]))
        self.assertIn("| V3 | 3/3 | 100.00%", combined)
        self.assertIn("| V6 | 3/3 | 100.00%", ranking_sections(original, live.assign(system="V6")))
        self.assertIn("| V2 | 2/3 | 66.67%", combined)
        adaptive.loc[2, "key"] = "unknown"
        with self.assertRaises(ValueError):
            ranking_sections(original, adaptive)

    def test_report_refresh_preserves_other_results_and_notes(self):
        path = self.path/"AGENT_RESULTS.md"
        path.write_text("# Results\n\nPilot notes\n", encoding="utf8")
        update_results("benchmark", "Original benchmark", path)
        update_results("adaptive", "First run", path)
        update_results("adaptive", "Second run", path)
        update_results("benchmark", "Original benchmark", path)
        report = path.read_text(encoding="utf8")
        self.assertNotIn("First run", report)
        for text in ("Original benchmark", "Second run", "Pilot notes"):
            self.assertEqual(report.count(text), 1)

    def test_graph_distinguishes_traces_and_missing_status(self):
        spans = []
        for i in range(10):
            for name in ("web", "app"):
                trace = f"{name}{i}"
                t = 99000 if i < 5 else 101000
                spans.append((trace, "a", None, name, t, 100, None))
                spans.append((trace, "b", "a", name+"-db", t, 10 if i < 5 else 40, None))
        path = self.path/"t.parquet"
        pd.DataFrame(spans, columns=["traceID", "spanID", "parentSpanID", "serviceName",
                                     "startTimeMillis", "duration", "statusCode"]).to_parquet(path)
        edges = graph(path, 100)
        self.assertEqual(len(edges), 2)
        for edge in edges:
            self.assertEqual(edge["callee"], edge["caller"]+"-db")
            self.assertEqual(edge["known"], [0, 0])
            self.assertEqual(edge["change"], 2)

    def test_detailed_graph_keeps_links_that_disappear(self):
        path = self.path/"before.parquet"
        pd.DataFrame([
            ("t", "parent", None, "caller", 99000, 20, 200, "private-parent"),
            ("t", "child", "parent", "callee", 99000, 10, 200, "private-child"),
        ], columns=["traceID", "spanID", "parentSpanID", "serviceName", "startTimeMillis",
                    "duration", "statusCode", "operationName"]).to_parquet(path)
        self.assertEqual(graph(path, 100), [])
        edge, = graph(path, 100, detailed=True)
        self.assertEqual(edge["spans"], [1, 0])
        self.assertEqual(edge["operations"][0]["known"], [1, 0])
        self.assertNotIn("private", json.dumps(edge))

    def test_log_novelty_privacy_and_window(self):
        path = self.path/"l.parquet"
        pd.DataFrame(dict(timestamp=[1, 190, 201, 202, 203, 204, 400],
                          container_name=["web"]*7,
                          message=["invalid argument", "error user 1", "error user 2", "error user 3",
                                   "PrivateException cart 15", "PrivateException cart 22", "error"])).to_parquet(path)
        log = errors(path, 200, {"web", "cart"})["web"]
        self.assertEqual(log["repeated_new_lines"], 2)
        self.assertEqual(log["mentions"], {"cart": 2})
        self.assertEqual(log["rows"], [1, 4])
        self.assertNotIn("Private", json.dumps(log))
        detailed = errors(path, 200, {"web", "cart"}, detailed=True)["web"]
        pattern = next(p for p in detailed["patterns"] if p["peers"] == ["cart"])
        self.assertEqual(pattern["counts"], [0, 2])
        self.assertEqual(pattern["first_seconds"], 3)
        self.assertNotIn("Private", json.dumps(detailed))

    def test_coverage_and_validation(self):
        menu = {str(i): {"service": s, "tool": t} for i, (s, t) in enumerate(
            [("a", "calls"), ("a", "errors"), ("a", "window"), ("b", "calls"), ("c", "window")])}
        self.assertIn("3", choose(menu, ["a", "b", "c"], ["0", "1", "2"]))
        with self.assertRaises(ValueError):
            choose(menu, ["a"], ["unknown"])
        decision = dict(ranking=["E1", "E1"], query="Q1", confidence="high")
        self.assertEqual(parse_vote(decision, [dict(id="E1", service="a")], [dict(id="Q1")]), ["a"])
        with self.assertRaises(ValueError):
            parse_vote(decision, [], [dict(id="Q1")])
        self.assertEqual(rerank({"a": {"metric": 9}, "b": {"metric": 1}}, ["b"])[0], ["a", "b"])

    def test_temporal_signal_requires_consecutive_readings(self):
        pd.DataFrame(dict(time=range(10), a_cpu=[1]*5+[5, 1, 4, 4, 1],
                          b_cpu=[1]*5+[1, 9, 1, 1, 1])).to_parquet(self.path/"metrics.parquet")
        case = dict(start=5, evidence=[dict(source="metrics", indicator="cpu", service=s) for s in "ab"])
        self.assertEqual(timeline(self.path, case), {"a": dict(indicator="cpu", onset=2, fraction=.6)})

    def test_direction_and_volume_adjusted_log_bursts(self):
        data = dict(timeline={}, logs={"db": dict(rows=[10, 100],
                    categories={"error": [2, 10], "overflow": [0, 8]})},
                    edges=[dict(caller="api", callee="db", change=2),
                           dict(caller="db", callee="store", change=.2)])
        self.assertEqual(propagation(data, "db"), dict(callers=1, dependencies=0, bursts={"overflow": .08}))
        self.assertEqual(propagation(data, "api")["dependencies"], 1)

    def test_v4_verifies_independently_and_replays(self):
        case = dict(start=10, baseline=["a", "b"], multi=["a", "b"], sources=["metrics", "logs"],
                    evidence=[dict(service=s, indicator="cpu", weight=1, id=f"E{s}", source="metrics",
                                   before=1, after=2) for s in "ab"])
        data = dict(logs={}, edges=[])
        first = dict(ranking=["Ea", "Eb"], query="Q1", confidence="high")
        second = dict(ranking=["Eb", "Ea"], query="Q2", confidence="high")
        self.transport.side_effect = [dict(status="200", answer=a) for a in (first, second, second)]
        with patch("gemini_agent.timeline", return_value={}):
            result = gemini_agent.investigate_v4(self.path, case, data, "abc", self.budget)
            replay = gemini_agent.investigate_v4(self.path, case, data, "abc", None)
        self.assertEqual(result, replay)
        self.assertEqual(result["initial"][0], "a")
        self.assertEqual(result["ranking"][0], "b")
        self.assertEqual(self.transport.call_count, 3)
        requests = [json.loads(c.args[1]["contents"][0]["parts"][0]["text"])
                    for c in self.transport.call_args_list]
        self.assertNotIn("hypotheses", requests[1])
        self.assertEqual(len(requests[2]["hypotheses"]), 2)

    def test_v3_disagreement_uses_adjudicator_and_replays_without_transport(self):
        case = dict(start=10, baseline=["a", "b"], multi=["a", "b"], sources=["metrics", "logs"],
                    evidence=[dict(service=s, indicator="cpu", weight=1, id="E"+s, source="metrics")
                              for s in "ab"])
        data = dict(logs={}, edges=[])
        vote = dict(ranking=["Ea", "Eb"], query="Q1", alternative_explains="unknown", confidence="low")
        critic = dict(vote, ranking=["Eb", "Ea"])
        self.transport.side_effect = [dict(status="200", answer=a)
                                      for a in [dict(queries=["T1"]), vote, critic, vote]]
        with patch("investigator.metric_window", return_value={"values": {}}), patch(
                "gemini_agent.timeline", return_value={}):
            result = gemini_agent.investigate(self.path, case, data, "abc", self.budget, v3=True)
            replay = gemini_agent.investigate(self.path, case, data, "abc", None, v3=True)
        self.assertEqual(result, replay)
        self.assertEqual(result["rounds"], 4)
        self.assertEqual(self.transport.call_count, 4)
        self.assertEqual(result["votes"], [vote, critic, vote])

    def test_calibration_excludes_all_repetitions(self):
        bucket = gemini_agent.confidence_bin("gemini", 2)
        examples = [("a", bucket, True), ("b", bucket, True), ("c", bucket, False)]
        estimate = calibrate(examples, {"a": 1, "b": 1, "c": 2})["a"][bucket]
        self.assertEqual(estimate["n"], 1)
        self.assertLess(estimate["probability"], .5)

    def test_budget_quota_deadline_and_recovery(self):
        ctx = {"menu": {"T1": {}}}
        self.transport.side_effect = [{"status": "deadline"}, {"status": "503"},
                                      {"status": "200", "answer": {"queries": ["T1"]}},
                                      {"status": "429", "retry_after": "900s"}]
        self.budget.ask("plan", ctx, lambda a: None)
        with self.assertRaisesRegex(gemini_agent.Pending, "429"):
            self.budget.ask("plan", ctx, lambda a: None)
        with self.assertRaisesRegex(gemini_agent.Pending, "cooldown"):
            self.budget.ask("plan", ctx, lambda a: None)
        self.assertEqual(self.transport.call_count, 4)
        self.assertEqual(self.transport.call_args.args[2], 115)
        self.budget.left = 0
        with self.assertRaisesRegex(gemini_agent.Pending, "budget"):
            self.budget.ask("plan", ctx, lambda a: None)

    def test_interrupted_followup_resumes_without_fallback(self):
        names = list("abcdef")
        case = dict(start=100, baseline=names, multi=names, sources=["metrics", "logs"],
                    evidence=[dict(service=s, indicator="cpu", weight=1, id=f"E{i}", source="metrics")
                              for i, s in enumerate(names)])
        data = {"logs": {s: {"rows": [0, 1]} for s in names},
                "edges": [dict(caller="a", callee="b", change=0)]}
        answer = dict(ranking=["E1", "E1", "E0"], query="Q1", confidence="low")
        self.transport.side_effect = [{"status": "200", "answer": {"queries": ["T1"]}},
                                      {"status": "200", "answer": answer}, {"status": "429"},
                                      {"status": "200", "answer": answer}]
        with patch("investigator.metric_window", return_value={"values": {}}):
            with self.assertRaises(gemini_agent.Pending):
                gemini_agent.investigate(self.path, case, data, "abc", self.budget)
            self.assertFalse((self.path/"agent"/"abc.json").exists())
            self.budget.begin("abc", 420)
            result = gemini_agent.investigate(self.path, case, data, "abc", self.budget)
        self.assertEqual(self.transport.call_count, 4)
        self.assertEqual(result["rounds"], 3)
        self.assertEqual(result["mode"], "gemini")
        self.assertGreater(len(result["queries"]), 5)
        self.assertNotIn("root_cause_service", str(self.transport.call_args_list))


if __name__ == "__main__":
    unittest.main()
