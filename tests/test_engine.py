import json
import unittest

from pathfit.cost import CostModel
from pathfit.engine import Simulation
from pathfit.methods.pathfit import PathFit
from pathfit.model import VirtualLink, VirtualRequest
from pathfit.topology import build_fat_tree


def server(pod, index):
    return ("server", pod, index)


def request(name, arrival, departure, *links):
    return VirtualRequest(name, arrival, departure, tuple(
        VirtualLink(f"{name}.l{number}", source, destination, demand)
        for number, (source, destination, demand) in enumerate(links)))


def simulation(**options):
    return Simulation(build_fat_tree(4), PathFit(), **options)


class AdmissionTests(unittest.TestCase):
    def test_a_request_is_admitted_whole_or_not_at_all(self):
        run = simulation()
        # This degree-4 network uses the default access capacity of 1000 Mbps.
        # With two paths, each reserves the full demand.
        accepted = run.offer(request("r0", 0, 10, (server(0, 0), server(0, 1), 300),
                                     (server(1, 0), server(1, 1), 300)))
        rejected = run.offer(request("r1", 1, 10, (server(2, 0), server(2, 1), 600),
                                     (server(2, 2), server(2, 3), 600),
                                     (server(2, 0), server(3, 0), 600)))
        self.assertEqual((accepted, rejected), (True, False))
        self.assertEqual(run.ledger.holds(), ("r0.l0", "r0.l1"))
        result = run.finish()
        self.assertEqual(result["acceptance_ratio"], 2 / 5)
        self.assertEqual(result["request_acceptance_ratio"], 1 / 2)
        self.assertEqual(result["rejections"], {"insufficient_capacity": 3})
        self.assertEqual((result["offered_demand_mbps"], result["accepted_demand_mbps"]),
                         (2400, 600))

    def test_link_admission_keeps_the_links_that_fit(self):
        run = simulation(admission="link")
        run.offer(request("r1", 0, 10, (server(2, 0), server(2, 1), 600),
                          (server(2, 2), server(2, 3), 600), (server(2, 0), server(3, 0), 600)))
        result = run.finish()
        self.assertEqual((result["admitted_links"], result["admitted_requests"]), (2, 0))
        self.assertEqual(result["rejections"], {"insufficient_capacity": 1})

    def test_a_departure_frees_capacity_for_an_arrival_at_the_same_time(self):
        run = simulation()
        self.assertTrue(run.offer(request("r0", 0, 5, (server(0, 0), server(0, 1), 1000))))
        self.assertFalse(run.offer(request("r1", 4, 9, (server(0, 0), server(0, 2), 1000))))
        self.assertTrue(run.offer(request("r2", 5, 9, (server(0, 0), server(0, 2), 1000))))
        self.assertEqual(run.finish()["admitted_links"], 2)

    def test_invalid_requests_are_refused(self):
        cases = {
            "no virtual links": request("r", 0, 1),
            "depart after": request("r", 2, 2, (server(0, 0), server(0, 1), 1)),
            "positive finite demand": request("r", 0, 1, (server(0, 0), server(0, 1), 0)),
            "connect servers": request("r", 0, 1, (("edge", 0, 0), server(0, 1), 1)),
            "different servers": request("r", 0, 1, (server(0, 0), server(0, 0), 1)),
        }
        for message, bad in cases.items():
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                simulation().offer(bad)
        run = simulation()
        run.offer(request("r0", 3, 4, (server(0, 0), server(0, 1), 1)))
        with self.assertRaisesRegex(ValueError, "before the previous"):
            run.offer(request("r1", 2, 4, (server(0, 0), server(0, 1), 1)))
        for option in ({"admission": "node"}, {"survivability": "any"}, {"cost_paths": "all"},
                       {"snapshot_time": float("nan")}):
            with self.subTest(option), self.assertRaises(ValueError):
                simulation(**option)


class SnapshotTests(unittest.TestCase):
    def links(self):
        source = server(0, 0)
        return [(("edge", 0, 0), source), (("edge", 0, 1), source)]

    def stream(self):
        return [request("r0", 0, 3, (server(0, 0), server(0, 1), 100)),
                request("r1", 1, 9, (server(1, 0), server(1, 1), 100)),
                request("r2", 4, 9, (server(2, 0), server(2, 1), 100))]

    def test_default_snapshot_is_taken_after_the_last_arrival(self):
        result = simulation(failures=self.links()).run(self.stream())
        # r0 has left by the last arrival, so no cohort link uses the failed links.
        self.assertEqual((result["snapshot_time"], result["snapshot_links"]), (4, 2))
        self.assertEqual(result["survivability"], [1, 1, 1])

    def test_snapshot_time_selects_the_links_active_then(self):
        result = simulation(failures=self.links(), snapshot_time=2).run(self.stream())
        self.assertEqual((result["snapshot_time"], result["snapshot_links"]), (2, 2))
        self.assertEqual(result["connectivity_fraction"], [1, 1, 0.5])
        self.assertEqual(result["full_recovery_fraction"], [1, 1, 0.5])
        self.assertEqual(result["invariant_violations"], [])
        self.assertEqual(result["admitted_links"], 3)

    def test_chosen_curve_is_reported_as_survivability(self):
        for metric in ("connectivity", "full_recovery"):
            result = simulation(failures=self.links(), snapshot_time=2,
                                survivability=metric).run(self.stream())
            self.assertEqual(result["survivability"], result[f"{metric}_fraction"])
            self.assertEqual(result["survivability_metric"], metric)

    def test_an_empty_run_reports_no_ratios(self):
        result = simulation().finish()
        self.assertIsNone(result["acceptance_ratio"])
        self.assertEqual(result["snapshot_links"], 0)


class CostAndStateTests(unittest.TestCase):
    def stream(self):
        return [request(f"r{number}", number, number + 4,
                        (server(number % 4, 0), server(number % 4, 1), 100 + number),
                        (server(number % 4, 2), server((number + 1) % 4, 3), 50))
                for number in range(12)]

    def test_cost_is_reported_per_part_and_does_not_affect_decisions(self):
        results = []
        for kappa in (0, 2):
            cost = CostModel(parameters={"lambda_s": 10, "lambda_d": 10, "lambda_soft": 100,
                                         "kappa": kappa})
            results.append(simulation(cost=cost).run(self.stream()))
        low, high = results
        self.assertEqual(high["split_cost"], 20 * high["admitted_links"])
        self.assertEqual(low["split_cost"], 400 * low["admitted_links"])
        self.assertEqual(low["join_cost"], high["join_cost"])
        self.assertEqual(high["split_join_cost"], high["split_cost"] + high["join_cost"])
        for name in ("admitted_links", "survivability", "path_count_histogram"):
            self.assertEqual(low[name], high[name])

    def test_missing_cost_inputs_leave_other_results_available(self):
        result = simulation(cost=CostModel(parameters={"lambda_s": 10})).run(self.stream())
        self.assertFalse(result["cost_available"])
        self.assertIn("kappa", result["cost_note"])
        self.assertIsNone(result["split_join_cost"])
        self.assertEqual(result["admitted_links"], 24)
        self.assertFalse(simulation().run(self.stream())["cost_available"])

    def test_active_paths_option_ignores_paths_without_traffic(self):
        cost = CostModel("k", "0")
        selected = simulation(cost=cost).run(self.stream())
        active = simulation(cost=cost, cost_paths="active").run(self.stream())
        # The default equal weights give every selected path positive traffic here.
        self.assertEqual(selected["split_cost"], active["split_cost"])

    def test_a_resumed_run_matches_an_uninterrupted_one(self):
        whole = simulation(snapshot_time=6, failures=[(("edge", 1, 0), server(1, 0))]).run(
            self.stream())
        for cut in (1, 5, 8, 11):
            first = simulation(snapshot_time=6, failures=[(("edge", 1, 0), server(1, 0))])
            for item in self.stream()[:cut]:
                first.offer(item)
            saved = json.loads(json.dumps(first.state()))
            second = simulation(snapshot_time=6, failures=[(("edge", 1, 0), server(1, 0))])
            second.load_state(saved)
            resumed = second.run(self.stream()[cut:])
            for name, value in whole.items():
                if not name.startswith("decision_seconds"):
                    self.assertEqual(resumed[name], value, (cut, name))

    def test_a_checkpoint_needs_a_new_simulation_of_the_same_method(self):
        run = simulation()
        run.offer(self.stream()[0])
        state = run.state()
        with self.assertRaisesRegex(ValueError, "new simulation"):
            run.load_state(state)
        state["method"] = "other"
        with self.assertRaisesRegex(ValueError, "another version or method"):
            simulation().load_state(state)

    def test_the_network_is_empty_after_the_run(self):
        run = simulation()
        run.run(self.stream())
        run.ledger.assert_idle()
        self.assertEqual(run.active, {})


if __name__ == "__main__":
    unittest.main()
