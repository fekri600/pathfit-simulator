import unittest

from pathfit.experiment import Request, plan_pathfit, recovery_metrics, simulate_pathfit, split_join_cost
from pathfit.topology import build_fat_tree, summarize


class TopologyTests(unittest.TestCase):
    def test_experiment_table(self):
        for degree, servers, switches, access, fabric in (
            (24, 3456, 720, 41472, 3456),
            (48, 27648, 2880, 663552, 27648),
        ):
            with self.subTest(degree=degree):
                graph = build_fat_tree(degree)
                half = degree // 2
                self.assertEqual(summarize(graph), {
                    "degree": degree,
                    "servers": servers,
                    "switches": switches,
                    "links": access + 2 * fabric,
                    "links_by_tier": {"access": access, "edge_aggregation": fabric,
                                      "aggregation_core": fabric},
                    "link_capacities_mbps": {"access": [1000], "edge_aggregation": [half * 1000],
                                             "aggregation_core": [half * 1000]},
                })
                neighbors = {
                    "server": {"edge": half},
                    "edge": {"server": half**2, "aggregation": half},
                    "aggregation": {"edge": half, "core": half},
                    "core": {"aggregation": degree},
                }
                for node, connected in graph.adj.items():
                    actual = {}
                    for peer in connected:
                        actual[peer[0]] = actual.get(peer[0], 0) + 1
                    self.assertEqual(actual, neighbors[node[0]])


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        self.graph = build_fat_tree(4)
        self.source = ("server", 0, 0)
        self.destination = ("server", 0, 1)
        self.routes = tuple((self.source, ("edge", 0, i), self.destination) for i in range(2))
        self.request = Request(self.source, self.destination, 600, 0, 2)

    def failure_probability(self, route):
        return (0.25, 0.75)[route[1][2]]

    @staticmethod
    def reservations(demand, lower, upper):
        return (demand, demand)

    def test_normal_shares_and_cost(self):
        embedding = plan_pathfit(self.graph, self.request, self.routes,
                                 self.failure_probability, self.reservations)
        self.assertEqual(embedding.traffic_mbps, (450, 150))
        self.assertEqual(embedding.reserved_mbps, (600, 600))
        join = 10 * (450**2 + 150**2)
        self.assertEqual(split_join_cost(embedding, offload_limit=2, software_penalty=80), 20 + join)
        self.assertEqual(split_join_cost(embedding, offload_limit=1, software_penalty=80), 90 + join)

    def test_invalid_reservations_and_overlapping_routes(self):
        with self.assertRaisesRegex(ValueError, "protect full demand"):
            plan_pathfit(self.graph, self.request, self.routes,
                         self.failure_probability, lambda demand, lower, upper: lower)
        with self.assertRaisesRegex(ValueError, "switch-disjoint"):
            plan_pathfit(self.graph, self.request, [self.routes[0]] * 2,
                         self.failure_probability, self.reservations)

    def test_partial_recovery_contributes_bandwidth_without_counting_as_survival(self):
        result = recovery_metrics([(10, 10), (20, 10), (70, 0)])
        self.assertEqual(result.full_recovery_fraction, 1 / 3)
        self.assertEqual(result.bandwidth_restored_fraction, 1 / 5)
        self.assertIsNone(recovery_metrics([]).full_recovery_fraction)

    def test_capacity_released_at_departure_and_survivability_uses_full_demand(self):
        overlapping = Request(self.source, self.destination, 600, 1, 4)
        later = Request(self.source, self.destination, 600, 2, 4)
        result = simulate_pathfit(
            self.graph, (self.request, overlapping, later),
            routes_for=lambda request: self.routes, failure_probability=self.failure_probability,
            solve_reservations=self.reservations, snapshot_time=2,
            failure_sequence=[(route[0], route[1]) for route in self.routes],
            cost_for=lambda request, embedding: 10,
        )
        self.assertEqual((result.evaluated, result.admitted, result.snapshot_admitted), (3, 2, 1))
        self.assertEqual(result.acceptance_ratio, 2 / 3)
        self.assertEqual(result.survivability, (1, 1, 0))
        self.assertEqual(result.bandwidth_restored_fraction, (1, 1, 0))
        self.assertEqual(result.split_join_cost, 20)
        self.assertTrue(all(data["residual_mbps"] == data["capacity_mbps"]
                            for _, _, data in self.graph.edges(data=True)))


if __name__ == "__main__":
    unittest.main()
