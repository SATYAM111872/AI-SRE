"""Offline regression checks. No downloaded cases or API credentials required."""
from pathlib import Path
import json
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd

import gemini_agent
from investigator import choose, execute_plan, needs_model, parse_vote, rerank, validate
import sre_flow
from telemetry import dependencies, errors, extract, graph
from verify_evidence import check_records
from compare_systems import calibrate, measure, paired
from evaluate_all_baseline import ranking_sections, update_results


class IncidentTest(unittest.TestCase):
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

    def test_only_observed_sources(self):
        case = extract(self.folder, 6)
        self.assertEqual(case["multi"], case["baseline"])
        self.assertFalse(needs_model(case))
        with self.assertRaises(ValueError):
            execute_plan(self.folder, case, {"queries": [{"tool": "errors", "id": "E1"}]})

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
            self.assertEqual(rows, ["System", "---", "Baseline", "V1", "V2"])
        self.assertIn("| Baseline | 1/3 | 33.33%", sections[0])
        self.assertIn("| V2 | Pending |", sections[0])
        self.assertIn("| V2 | 1/1 | 100.00%", sections[1])
        self.assertIn("| V2 | Pending |", sections[2])
        self.assertIn("| V2 | 0/1 | 0.00%", sections[3])
        adaptive.loc[2, "system"] = "V2 local"
        self.assertIn("| V2 | 2/3 | 66.67%", ranking_sections(original, adaptive))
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
