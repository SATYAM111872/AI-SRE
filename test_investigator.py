"""Offline regression checks. No downloaded cases or API credentials required."""
from pathlib import Path
import json
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd

import gemini_agent
from investigator import execute_plan, needs_model, validate
from telemetry import dependencies, extract
from verify_evidence import check_records
from compare_systems import measure, paired


class IncidentTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name) / "re3ob_do_not_send_f1_1"
        self.folder.mkdir()
        pd.DataFrame({"time": list(range(12)), "web_cpu": [1]*6 + [1.1]*6,
                      "cart_cpu": [1]*12}).to_parquet(self.folder/"metrics.parquet")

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


if __name__ == "__main__":
    unittest.main()
