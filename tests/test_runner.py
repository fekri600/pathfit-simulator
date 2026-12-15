import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import yaml

from pathfit.runner import (comparable, describe, differences, export_trace, sensitivity,
                            simulate, verify)
from pathfit.scenario import load_scenario


DEMO = Path(__file__).resolve().parents[1] / "examples" / "scenarios" / "demo.yml"


def scenario(directory, **changes):
    """Load a copy of the demo scenario with some sections replaced or removed."""
    document = yaml.safe_load(DEMO.read_text(encoding="utf-8"))
    for key, value in changes.items():
        if value is None:
            document.pop(key, None)
        elif isinstance(value, dict) and isinstance(document.get(key), dict) and key != "methods":
            document[key] = {**document[key], **value}
        else:
            document[key] = value
    path = Path(directory) / "scenario.yml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_scenario(path)


class SimulateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = simulate(load_scenario(DEMO))
        cls.results = {result["method"]: result for result in cls.report["results"]}

    def test_all_four_methods_run_on_the_same_requests(self):
        self.assertEqual(list(self.results), ["pathfit", "fbs", "sbs", "simple_op"])
        for name, result in self.results.items():
            with self.subTest(name):
                self.assertEqual((result["submitted_links"], result["submitted_requests"]),
                                 (200, 100))
                self.assertEqual(result["offered_demand_mbps"],
                                 self.results["pathfit"]["offered_demand_mbps"])
                self.assertEqual(result["failed_links"], self.results["pathfit"]["failed_links"])
                self.assertEqual(len(result["survivability"]), 7)
                self.assertEqual(result["invariant_violations"], [])
                self.assertGreater(result["admitted_links"], 0)
                self.assertTrue(result["cost_available"])

    def test_single_failure_protection_holds_for_every_method(self):
        for name, result in self.results.items():
            with self.subTest(name):
                self.assertEqual(result["full_recovery_fraction"][:2], [1, 1])

    def test_results_are_reproducible(self):
        again = simulate(load_scenario(DEMO))
        for first, second in zip(self.report["results"], again["results"]):
            self.assertEqual(differences(first, second), [])

    def test_method_order_does_not_change_a_method_result(self):
        alone = simulate(load_scenario(DEMO), ["sbs"])["results"][0]
        self.assertEqual(differences(self.results["sbs"], alone), [])

    def test_identical_primary_traffic_costs_the_same_for_both_backup_schemes(self):
        with TemporaryDirectory() as directory:
            report = simulate(scenario(directory, cost={"paths": "active"},
                                       methods={"fbs": {}, "sbs": {}}))
        fbs, sbs = report["results"]
        self.assertEqual(fbs["cost_per_admitted_link"] is not None, True)
        if fbs["admitted_links"] == sbs["admitted_links"]:
            self.assertAlmostEqual(fbs["split_join_cost"], sbs["split_join_cost"])

    def test_congestion_causes_rejections(self):
        with TemporaryDirectory() as directory:
            busy = scenario(directory, topology={"degree": 4, "access_link_mbps": 100},
                            workload={"demand_mbps": {"distribution": "uniform_integer",
                                                      "min": 20, "max": 60}},
                            methods={"pathfit": {}, "fbs": {}, "sbs": {}})
            for result in simulate(busy)["results"]:
                with self.subTest(result["method"]):
                    self.assertLess(result["acceptance_ratio"], 1)
                    self.assertGreater(sum(result["rejections"].values()), 0)
                    self.assertEqual(sum(result["rejections"].values()) + result["admitted_links"],
                                     result["submitted_links"])


class OptionTests(unittest.TestCase):
    def test_dry_run_describes_without_running(self):
        facts = describe(load_scenario(DEMO))
        self.assertEqual(facts["topology"]["links"], 270)
        self.assertEqual((facts["runs"], facts["needs_full_flag"]), (4, False))
        self.assertEqual(facts["workload"]["link_budget"], 200)

    def test_outputs_select_results(self):
        with TemporaryDirectory() as directory:
            chosen = scenario(directory, outputs=["acceptance_ratio", "survivability"],
                              methods={"pathfit": {}})
            result = simulate(chosen)["results"][0]
            self.assertEqual(list(result), ["method", "repeat", "acceptance_ratio",
                                            "survivability"])
            with self.assertRaisesRegex(ValueError, "unknown results: nothing"):
                simulate(scenario(directory, outputs=["nothing"], methods={"pathfit": {}}))

    def test_repeats_use_different_seeds_and_are_summarized(self):
        with TemporaryDirectory() as directory:
            report = simulate(scenario(directory, repeats=3, methods={"pathfit": {}}))
        demands = {result["offered_demand_mbps"] for result in report["results"]}
        self.assertEqual(len(demands), 3)
        entry = report["summary"]["pathfit"]["offered_demand_mbps"]
        self.assertEqual(entry["runs"], 3)
        self.assertGreater(entry["stdev"], 0)

    def test_large_workloads_need_an_explicit_flag(self):
        with TemporaryDirectory() as directory:
            large = scenario(directory, workload={"link_budget": 5_000_000},
                             methods={"pathfit": {}})
            with self.assertRaisesRegex(ValueError, "--full"):
                simulate(large)
            self.assertEqual(simulate(large, limit=5)["results"][0]["submitted_requests"], 5)
            self.assertTrue(describe(large)["needs_full_flag"])

    def test_unconfigured_method_and_invalid_sections(self):
        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "does not configure"):
                simulate(scenario(directory, methods={"pathfit": {}}), ["fbs"])
            for changes, message in (
                ({"schema": 2}, "schema"), ({"methods": {}}, "at least one method"),
                ({"methods": {"other": {}}}, "methods entry"),
                ({"methods": {"fbs": {"speed": 1}}}, "unknown keys"),
                ({"topology": {"degree": 5}}, "even"), ({"model": {"admission": "node"}}, "model"),
                ({"snapshot": {"at": 3}}, "snapshot"), ({"cost": {"paths": "all"}}, "cost.paths"),
                ({"extra": 1}, "unknown keys"), ({"trace": "t.jsonl"}, "either"),
            ):
                with self.subTest(changes), self.assertRaisesRegex(ValueError, message):
                    scenario(directory, **changes)


class TraceAndVerifyTests(unittest.TestCase):
    def test_a_trace_gives_the_same_results_as_the_generated_stream(self):
        with TemporaryDirectory() as directory:
            base = scenario(directory, methods={"pathfit": {}, "fbs": {}})
            trace = Path(directory) / "requests.jsonl"
            exported = export_trace(base, trace)
            self.assertEqual(len(exported["trace_sha256"]), 64)
            replayed = scenario(directory, workload=None, trace="requests.jsonl",
                                methods={"pathfit": {}, "fbs": {}})
            for first, second in zip(simulate(base)["results"], simulate(replayed)["results"]):
                self.assertEqual(differences(first, second), [])

    def test_recorded_decisions_reproduce_each_dedicated_method(self):
        for name in ("pathfit", "fbs", "simple_op"):
            with self.subTest(name), TemporaryDirectory() as directory:
                base = scenario(directory)
                decisions = Path(directory) / "decisions.jsonl"
                original = simulate(base, [name], decisions=decisions)["results"][0]
                checked = verify(base, name, decisions)
                self.assertEqual(differences(original, checked), [])
                self.assertGreater(len(comparable(original)), 20)

    def test_a_changed_decision_is_detected(self):
        with TemporaryDirectory() as directory:
            base = scenario(directory)
            decisions = Path(directory) / "decisions.jsonl"
            original = simulate(base, ["pathfit"], decisions=decisions)["results"][0]
            lines = decisions.read_text(encoding="utf-8").splitlines()
            decisions.write_text("\n".join(lines[1:]) + "\n", encoding="utf-8")
            self.assertIn("admitted_links", differences(original, verify(base, "pathfit", decisions)))
            record = json.loads(lines[0])
            record["routes"][1] = record["routes"][0]
            decisions.write_text(json.dumps(record) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "disjoint"):
                verify(base, "pathfit", decisions)
            with self.assertRaisesRegex(ValueError, "cannot be verified"):
                verify(base, "sbs", decisions)

    def test_checkpoint_and_resume_match_an_uninterrupted_run(self):
        for name in ("pathfit", "sbs"):
            with self.subTest(name), TemporaryDirectory() as directory:
                base = scenario(directory)
                whole = simulate(base, [name])["results"][0]
                saved = Path(directory) / "progress.json"
                simulate(base, [name], limit=60, checkpoint=saved, checkpoint_every=40)
                self.assertEqual(json.loads(saved.read_text())["state"]["consumed"], 40)
                state = json.loads(saved.read_text())
                state["limit"] = None
                saved.write_text(json.dumps(state))
                resumed = simulate(base, [name], resume=saved)["results"][0]
                self.assertEqual(differences(whole, resumed), [])

    def test_a_checkpoint_of_another_scenario_is_refused(self):
        with TemporaryDirectory() as directory:
            base = scenario(directory, methods={"pathfit": {}})
            saved = Path(directory) / "progress.json"
            simulate(base, limit=30, checkpoint=saved, checkpoint_every=10)
            other = scenario(directory, methods={"pathfit": {}}, repeats=1, name="other")
            with self.assertRaisesRegex(ValueError, "another scenario"):
                simulate(other, resume=saved)
            with self.assertRaisesRegex(ValueError, "one method and one repeat"):
                simulate(scenario(directory), checkpoint=saved)


class SensitivityTests(unittest.TestCase):
    def test_cost_parameters_change_costs_only(self):
        report = sensitivity(load_scenario(DEMO), "pathfit",
                             {"kappa": [0, 2, 3], "lambda_soft": [50, 100]})
        self.assertEqual(len(report["grid"]), 6)
        self.assertEqual(len({row["join_cost"] for row in report["grid"]}), 1)
        by_key = {(row["kappa"], row["lambda_soft"]): row["split_cost"] for row in report["grid"]}
        links = report["admitted_links"]
        self.assertEqual(by_key[(3, 50)], by_key[(3, 100)])      # three paths fit the limit
        self.assertEqual(by_key[(2, 100)], links * (20 + 100))  # one path above the limit
        self.assertEqual(by_key[(0, 50)], links * 50 * 9)
        base = simulate(load_scenario(DEMO), ["pathfit"])["results"][0]
        self.assertEqual(report["survivability"], base["survivability"])
        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "no cost section"):
                sensitivity(scenario(directory, cost=None), "pathfit", {"kappa": [1]})


if __name__ == "__main__":
    unittest.main()
