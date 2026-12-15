from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import yaml

from pathfit.cost import CostModel
from pathfit.engine import Simulation
from pathfit.methods.pathfit import PathFit
from pathfit.model import VirtualLink, VirtualRequest
from pathfit.runner import describe, sensitivity, simulate
from pathfit.scenario import load_scenario
from pathfit.smartnic import Fleet, SmartNicSettings, load_settings
from pathfit.topology import build_fat_tree

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "scenarios"


def server(pod, index):
    return ("server", pod, index)


def scenario(directory, source="demo.yml", **changes):
    document = yaml.safe_load((EXAMPLES / source).read_text(encoding="utf-8"))
    for key, value in changes.items():
        if value is None:
            document.pop(key, None)
        else:
            document[key] = value
    path = Path(directory) / "scenario.yml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_scenario(path)


class SettingsTests(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(load_settings({}), SmartNicSettings(0, (), None, "none"))

    def test_invalid_sections_are_refused(self):
        for section in ({"limit": 2}, {"default_limit": -1}, {"default_limit": 1.5},
                        {"default_limit": True}, {"enforce": "reject"}, {"servers": {}},
                        {"servers": [{"server": [0], "limit": 2}]},
                        {"servers": [{"server": [0, 0]}]},
                        {"servers": [{"server": [0, 0], "limit": 2, "x": 1}]},
                        {"servers": [{"server": [0, 0], "limit": 2},
                                     {"server": [0, 0], "limit": 3}]},
                        {"sampled": {"seed": 1, "fraction": 2, "limit": 4}},
                        {"sampled": {"seed": 1, "fraction": 0.5}},
                        {"sampled": {"fraction": 0.5, "limit": 4}}):
            with self.subTest(section), self.assertRaises(ValueError):
                load_settings(section)


class FleetTests(unittest.TestCase):
    def test_default_limit_applies_to_every_server(self):
        fleet = Fleet(4, load_settings({"default_limit": 3}))
        self.assertEqual(set(fleet.limits.values()), {3})
        self.assertEqual(len(fleet.limits), 16)

    def test_listed_server_overrides_sample_and_default(self):
        settings = load_settings({"default_limit": 2,
                                  "sampled": {"seed": 1, "fraction": 1, "limit": 4},
                                  "servers": [{"server": [0, 1], "limit": 0}]})
        fleet = Fleet(4, settings)
        self.assertEqual(fleet.limit(server(0, 1)), 0)
        self.assertEqual(fleet.limit(server(0, 0)), 4)

    def test_sample_is_seeded_and_sized(self):
        section = {"default_limit": 0, "sampled": {"seed": 5, "fraction": 0.25, "limit": 4}}
        first, second = Fleet(4, load_settings(section)), Fleet(4, load_settings(section))
        self.assertEqual(first.limits, second.limits)
        self.assertEqual(first.summary()["servers_with_smartnic"], 4)
        other = Fleet(4, load_settings({**section, "sampled": {**section["sampled"], "seed": 6}}))
        self.assertNotEqual(first.limits, other.limits)

    def test_unknown_server_is_refused(self):
        with self.assertRaises(ValueError):
            Fleet(4, load_settings({"servers": [{"server": [9, 0], "limit": 2}]}))
        with self.assertRaises(ValueError):
            Fleet(4, load_settings({})).limit(("edge", 0, 0))

    def test_path_cap_is_the_smaller_endpoint_limit(self):
        fleet = Fleet(4, load_settings({"default_limit": 4, "enforce": "cap", "servers": [
            {"server": [0, 0], "limit": 3}, {"server": [1, 0], "limit": 1}]}))
        self.assertEqual(fleet.path_cap(VirtualLink("a", server(0, 0), server(2, 0), 1)), 3)
        narrow = VirtualLink("b", server(0, 0), server(1, 0), 1)
        self.assertEqual(fleet.path_cap(narrow), 1)
        self.assertFalse(fleet.allows(narrow))
        self.assertTrue(Fleet(4, load_settings({"default_limit": 0})).allows(narrow))

    def test_summary(self):
        fleet = Fleet(4, load_settings({"default_limit": 2, "servers": [
            {"server": [0, 0], "limit": 0}]}))
        self.assertEqual(fleet.summary(), {"servers": 16, "servers_with_smartnic": 15,
                                           "servers_by_offload_limit": {"0": 1, "2": 15},
                                           "enforce": "none"})


class EngineTests(unittest.TestCase):
    COST = CostModel("10 * min(k, kappa) + 100 * max(0, k - kappa)**2",
                     "max(0, k - kappa) + 1000 * kappa_source + kappa_destination")

    def run_one(self, fleet_section, path_cap=3):
        graph = build_fat_tree(6, access_mbps=1000)
        fleet = Fleet(6, load_settings(fleet_section))
        simulation = Simulation(graph, PathFit(path_cap=path_cap), cost=self.COST,
                                smartnic=fleet)
        link = VirtualLink("a", server(0, 0), server(1, 0), 90)
        simulation.offer(VirtualRequest("r", 0.0, 5.0, (link,)))
        return simulation.finish()

    def test_split_uses_the_source_limit_and_join_the_destination_limit(self):
        result = self.run_one({"default_limit": 3, "servers": [
            {"server": [0, 0], "limit": 1}, {"server": [1, 0], "limit": 2}]})
        self.assertEqual(result["path_count_histogram"], {"3": 1})
        self.assertEqual(result["split_cost"], 10 * 1 + 100 * 2**2)
        self.assertEqual(result["join_cost"], 1 + 1000 * 1 + 2)
        self.assertEqual({key: result["smartnic"][key] for key in (
            "links_over_source_limit", "links_over_destination_limit",
            "software_paths_at_source", "software_paths_at_destination")},
            {"links_over_source_limit": 1, "links_over_destination_limit": 1,
             "software_paths_at_source": 2, "software_paths_at_destination": 1})

    def test_without_enforcement_the_limit_does_not_change_the_embedding(self):
        result = self.run_one({"default_limit": 0})
        self.assertEqual(result["admitted_links"], 1)
        self.assertEqual(result["path_count_histogram"], {"3": 1})

    def test_cap_limits_the_number_of_paths(self):
        result = self.run_one({"default_limit": 3, "enforce": "cap", "servers": [
            {"server": [1, 0], "limit": 2}]})
        self.assertEqual(result["path_count_histogram"], {"2": 1})
        self.assertEqual(result["smartnic"]["software_paths_at_destination"], 0)

    def test_cap_rejects_a_link_whose_server_offloads_fewer_than_two_paths(self):
        result = self.run_one({"default_limit": 3, "enforce": "cap", "servers": [
            {"server": [0, 0], "limit": 1}]})
        self.assertEqual(result["admitted_links"], 0)
        self.assertEqual(result["rejections"], {"smartnic_limit": 1})

    def test_kappa_parameter_conflicts_with_a_fleet(self):
        graph = build_fat_tree(4, access_mbps=1000)
        with self.assertRaises(ValueError):
            Simulation(graph, PathFit(), cost=CostModel(parameters={
                "lambda_s": 1, "lambda_d": 1, "lambda_soft": 1, "kappa": 2}),
                smartnic=Fleet(4, load_settings({})))

    def test_no_fleet_reports_none(self):
        graph = build_fat_tree(4, access_mbps=1000)
        self.assertIsNone(Simulation(graph, PathFit()).finish()["smartnic"])


class ScenarioTests(unittest.TestCase):
    def test_uniform_fleet_costs_the_same_as_a_kappa_parameter(self):
        with TemporaryDirectory() as directory:
            fleet = simulate(scenario(directory))
            cost = {"parameters": {"lambda_s": 10, "lambda_d": 10, "lambda_soft": 100,
                                   "kappa": 2}}
            plain = simulate(scenario(directory, smartnic=None, cost=cost))
        for with_fleet, without in zip(fleet["results"], plain["results"]):
            self.assertEqual(with_fleet["split_join_cost"], without["split_join_cost"])
            self.assertEqual(with_fleet["admitted_links"], without["admitted_links"])
            self.assertIsNone(without["smartnic"])

    def test_every_method_respects_the_cap(self):
        report = simulate(load_scenario(EXAMPLES / "smartnic.yml"))
        self.assertEqual(len(report["results"]), 4)
        for result in report["results"]:
            with self.subTest(result["method"]):
                self.assertGreater(result["rejections"].get("smartnic_limit", 0), 0)
                self.assertGreater(result["admitted_links"], 0)
                self.assertEqual(result["smartnic"]["software_paths_at_source"], 0)
                self.assertEqual(result["smartnic"]["software_paths_at_destination"], 0)
                self.assertEqual(result["invariant_violations"], [])
                self.assertEqual(result["survivability"][1], 1.0)

    def test_dry_run_describes_the_fleet(self):
        facts = describe(load_scenario(EXAMPLES / "smartnic.yml"))
        self.assertEqual(facts["smartnic"]["servers"], 54)
        self.assertEqual(facts["smartnic"]["enforce"], "cap")
        self.assertEqual(facts["smartnic"]["servers_by_offload_limit"]["0"], 2)

    def test_invalid_scenarios_are_refused(self):
        with TemporaryDirectory() as directory:
            for changes in ({"smartnic": {"servers": [{"server": [99, 0], "limit": 2}]}},
                            {"cost": {"parameters": {"lambda_s": 1, "lambda_d": 1,
                                                     "lambda_soft": 1, "kappa": 2}}}):
                with self.subTest(changes), self.assertRaises(ValueError):
                    scenario(directory, **changes)

    def test_sensitivity_can_still_override_kappa(self):
        report = sensitivity(load_scenario(EXAMPLES / "demo.yml"), "pathfit",
                             {"kappa": [2.0, 3.0]})
        costs = [row["split_join_cost"] for row in report["grid"]]
        self.assertGreater(costs[0], costs[1])


if __name__ == "__main__":
    unittest.main()
