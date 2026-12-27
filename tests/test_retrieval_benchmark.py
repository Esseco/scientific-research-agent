import json
from pathlib import Path
import unittest

from benchmarks import retrieval as bench
from scripts import project_context as context, terminology


class RetrievalBenchmarkTests(unittest.TestCase):
    def test_unique_recall_position_and_negative_denominators(self):
        values = bench.score(["a", "b"], ["x", "a", "a", "z", "u", "b"])
        self.assertEqual(values, {"hit1": 0, "hit3": 1, "recall5": .5, "mrr5": .5})
        self.assertEqual(bench.score([], []), {"false_positive": 0})
        self.assertEqual(bench.score([], ["trigger"]), {"false_positive": 1})
        result = bench.report([values, bench.score([], [])], [2, 5], [], 0)
        self.assertEqual(result["hit3"], 1)
        self.assertEqual(result["p95_ms"], 5)
        self.assertEqual(result["negative"], 1)

    def test_reject_stale_or_out_of_scope_labels_and_duplicate_ids(self):
        with bench.corpus(None, {"notes": {"A/Overview.md": "# Heading\nArc",
                                          "B/Overview.md": "# Other\nArc"}}) as index:
            targets, _ = context.project_targets(index, index.read_text(encoding="utf-8"))
            case = {"id": "one", "query": "Arc", "scope": ["A"], "expected": ["A/Overview.md#Heading"]}
            bench.validate([case], targets)
            for bad in ({"scope": ["B"]}, {"scope": ["unknown"]}, {"expected": ["A/Overview.md#Missing"]}):
                with self.assertRaises(ValueError):
                    bench.validate([case | bad], targets)
            with self.assertRaises(ValueError):
                bench.validate([case, case], targets)
        self.assertFalse(index.parent.exists())

    def test_fixture_never_writes_to_private_vault_or_outside_temp(self):
        for config, name in ((Path("ignored"), "A/Home.md"), (None, "../Outside.md")):
            with self.assertRaises(ValueError):
                with bench.corpus(config, {"notes": {name: "data"}}):
                    self.fail("unexpected corpus")

    def test_cli_checks_actual_displayed_locations_and_reports_ties(self):
        notes = {"A/Overview.md": "# FPS\nOne\n", "A/topics/Other.md": "# FPS\nTwo\n",
                 "B/Overview.md": "# FPS\nThree\n"}
        positive = {"id": "one", "query": "最远点采样", "scope": ["A"],
                    "expected": ["A/Overview.md#FPS", "A/topics/Other.md#FPS"]}
        cases = [positive, positive | {"id": "two", "scope": [], "expected": ["B/Overview.md#FPS"]},
                 {"id": "three", "query": "missing", "scope": [], "expected": []}]
        with bench.corpus(None, {"notes": notes}) as index:
            result = bench.evaluate_cli(index, cases, None)
        self.assertEqual(result["incomplete"], [])
        self.assertEqual(result["false_positives"], [])
        self.assertEqual(result["ties"], ["one"])
        self.assertFalse(index.parent.exists())

    def test_regression_on_fictional_sources(self):
        dataset = json.loads((bench.HERE / "retrieval_cases.json").read_text(encoding="utf-8"))
        glossary = terminology.load(bench.HERE / "retrieval_terms.toml")
        cases = dataset["cases"]
        self.assertEqual(len(cases), 50)
        self.assertEqual(sum(c["split"] == "holdout" for c in cases), 10)
        with bench.corpus(None, dataset) as index:
            old = bench.evaluate(index, cases, "baseline")
            new = bench.evaluate(index, cases, "discover", glossary)
        self.assertFalse(index.parent.exists())
        self.assertGreater(new["recall5"], old["recall5"])
        self.assertGreaterEqual(new["hit1"], .8)
        self.assertGreaterEqual(new["hit3"], .9)
        self.assertGreaterEqual(new["recall5"], .85)
        self.assertGreaterEqual(new["mrr5"], .85)
        self.assertEqual(new["false_positive"], 0)
        self.assertEqual(new["out_of_scope"], 0)
