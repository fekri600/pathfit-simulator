import json
import time
import unittest

from pathfit.failures import (FailureSettings, TIERS, check_invariants, evaluate,
                              failure_sequence, load_settings)
from pathfit.methods.base import Method
from pathfit.model import Placement, VirtualLink
from pathfit.topology import build_fat_tree, link_key


def server(pod, index):
    return ("server", pod, index)


def edge(pod, index):
    return ("edge", pod, index)


def aggregation(pod, index):
    return ("aggregation", pod, index)


def path(*nodes):
    return tuple(link_key(left, right) for left, right in zip(nodes, nodes[1:]))


def placement(name, source, destination, demand, routes, reserved, traffic=None):
    """An admitted link whose routes are given as node sequences."""
    return Placement(VirtualLink(name, source, destination, demand), tuple(routes),
                     tuple(path(*route) for route in routes),
                     tuple(traffic or reserved), tuple(reserved))


def same_pod(name, demand, reserved, *, pod=0, source=0, destination=1):
    """A link inside one pod with one two-hop path per reservation, all disjoint."""
    left, right = server(pod, source), server(pod, destination)
    routes = [(left, edge(pod, index), right) for index in range(len(reserved))]
    return placement(name, left, right, demand, routes, reserved)


def access(pod, index, switch):
    return link_key(server(pod, index), edge(pod, switch))


class Fixed(Method):
    """A method whose delivered bandwidth is scripted, one list per step."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def delivered(self, cohort, failed):
        self.calls.append(failed)
        return self.answers[len(self.calls) - 1]


class CurveTests(unittest.TestCase):
    def test_three_paths_of_fifty_for_a_demand_of_one_hundred(self):
        cohort = [same_pod("a", 100, [50, 50, 50])]
        result = evaluate(Method(), cohort, [access(0, 0, 0), access(0, 0, 1), access(0, 0, 2)])
        self.assertEqual(result["connectivity_fraction"], [1, 1, 1, 0])
        self.assertEqual(result["full_recovery_fraction"], [1, 1, 0, 0])
        self.assertEqual(result["bandwidth_restored_fraction"], [1, 1, 0.5, 0])
        self.assertEqual(check_invariants(result), [])

    def test_demand_six_with_three_reservations_of_three(self):
        cohort = [same_pod("a", 6, [3, 3, 3])]
        result = evaluate(Method(), cohort, [access(0, 0, 0), access(0, 0, 1), access(0, 0, 2)])
        self.assertEqual(result["connectivity_fraction"], [1, 1, 1, 0])
        self.assertEqual(result["full_recovery_fraction"], [1, 1, 0, 0])
        self.assertEqual(result["bandwidth_restored_fraction"], [1, 1, 0.5, 0])

    def test_two_path_link_survives_one_failure_fully(self):
        result = evaluate(Method(), [same_pod("a", 10, [10, 10])], [access(0, 0, 1)])
        self.assertEqual(result["connectivity_fraction"], [1, 1])
        self.assertEqual(result["full_recovery_fraction"], [1, 1])
        self.assertEqual(result["bandwidth_restored_fraction"], [1, 1])

    def test_link_counts_once_when_one_failure_removes_two_of_its_paths(self):
        left, right = server(0, 0), server(1, 0)
        shared = (left, edge(0, 0))
        routes = [shared + (aggregation(0, 0), right), shared + (aggregation(0, 1), right),
                  (left, edge(0, 1), right)]
        cohort = [placement("a", left, right, 10, routes, [10, 10, 10])]
        result = evaluate(Method(), cohort, [access(0, 0, 0)])
        self.assertEqual(result["affected_links"], [0, 1])
        self.assertEqual(result["lost_paths"], [0, 2])
        self.assertEqual(result["connectivity_fraction"], [1, 1])

    def test_standby_path_keeps_connectivity_but_not_recovery(self):
        result = evaluate(Method(), [same_pod("a", 10, [10, 0])], [access(0, 0, 0)])
        self.assertEqual(result["connectivity_fraction"], [1, 1])
        self.assertEqual(result["full_recovery_fraction"], [1, 0])
        self.assertEqual(result["bandwidth_restored_fraction"], [1, 0])

    def test_failure_on_an_unused_link_changes_nothing(self):
        result = evaluate(Method(), [same_pod("a", 10, [10, 10])], [access(3, 0, 0)])
        for name in ("connectivity_fraction", "full_recovery_fraction",
                     "bandwidth_restored_fraction"):
            self.assertEqual(result[name], [1, 1])
        self.assertEqual(result["affected_links"], [0, 0])
        self.assertEqual(result["lost_paths"], [0, 0])

    def test_failure_given_in_either_direction_is_normalized(self):
        reverse = (edge(0, 0), server(0, 0))
        result = evaluate(Method(), [same_pod("a", 10, [10])], [reverse])
        self.assertEqual(result["connectivity_fraction"], [1, 0])
        self.assertEqual(result["failed_links"], [[list(node) for node in access(0, 0, 0)]])

    def test_mixed_cohort(self):
        cohort = [same_pod("one", 10, [10]),
                  same_pod("two", 30, [15, 15], source=2, destination=3),
                  same_pod("three", 60, [30, 30, 30], source=4, destination=5),
                  same_pod("far", 100, [100], pod=1)]
        failures = [access(0, 0, 0), access(0, 2, 0), access(0, 4, 0), access(0, 4, 1)]
        result = evaluate(Method(), cohort, failures)
        self.assertEqual(result["connectivity_fraction"], [1, 0.75, 0.75, 0.75, 0.75])
        self.assertEqual(result["full_recovery_fraction"], [1, 0.75, 0.5, 0.5, 0.25])
        for got, expected in zip(result["bandwidth_restored_fraction"],
                                 [1, 190 / 200, 175 / 200, 175 / 200, 145 / 200]):
            self.assertAlmostEqual(got, expected)
        self.assertEqual(result["affected_links"], [0, 1, 2, 3, 3])
        self.assertEqual(result["lost_paths"], [0, 1, 2, 3, 4])
        self.assertEqual(result["cohort_links"], 4)
        self.assertEqual(result["cohort_demand_mbps"], 200)
        self.assertEqual(result["path_count_histogram"], {"1": 2, "2": 1, "3": 1})
        self.assertEqual(check_invariants(result), [])

    def test_disconnected_links_stay_in_the_denominator(self):
        cohort = [same_pod("a", 10, [10]), same_pod("b", 10, [10], pod=1)]
        result = evaluate(Method(), cohort, [access(0, 0, 0), access(1, 0, 0), access(2, 0, 0)])
        self.assertEqual(result["connectivity_fraction"], [1, 0.5, 0, 0])
        self.assertEqual(result["cohort_links"], 2)

    def test_empty_cohort(self):
        result = evaluate(Method(), [], [access(0, 0, 0), access(0, 0, 1)])
        for name in ("connectivity_fraction", "full_recovery_fraction",
                     "bandwidth_restored_fraction"):
            self.assertEqual(result[name], [None, None, None])
        self.assertEqual(result["note"], "empty cohort")
        self.assertEqual(result["cohort_links"], 0)
        self.assertEqual(result["path_count_histogram"], {})
        self.assertEqual(len(result["failed_links"]), 2)
        self.assertEqual(check_invariants(result), [])

    def test_no_failures_gives_one_step(self):
        result = evaluate(Method(), [same_pod("a", 10, [10])], [])
        self.assertEqual(result["connectivity_fraction"], [1])
        self.assertEqual(result["failed_links"], [])
        self.assertNotIn("note", result)

    def test_result_is_json_serializable(self):
        result = evaluate(Method(), [same_pod("a", 10, [10, 10])], [access(0, 0, 0)])
        self.assertEqual(json.loads(json.dumps(result)), result)
        self.assertEqual(set(result), {
            "cohort_links", "cohort_demand_mbps", "failed_links", "path_count_histogram",
            "connectivity_fraction", "full_recovery_fraction", "bandwidth_restored_fraction",
            "affected_links", "lost_paths"})


class DeliveredTests(unittest.TestCase):
    def setUp(self):
        self.cohort = [same_pod("a", 10, [10, 10]), same_pod("b", 20, [20], pod=1)]
        self.failures = [access(0, 0, 0)]

    def test_custom_method_is_honoured(self):
        method = Fixed([10, 20], [4, 25])
        result = evaluate(method, self.cohort, self.failures)
        self.assertEqual(result["full_recovery_fraction"], [1, 0.5])
        self.assertEqual(result["bandwidth_restored_fraction"], [1, 24 / 30])
        self.assertEqual(result["connectivity_fraction"], [1, 1])
        self.assertEqual(method.calls, [frozenset(), frozenset(self.failures)])

    def test_tolerance_on_full_recovery(self):
        result = evaluate(Fixed([10 - 1e-10, 20 - 1e-6]), self.cohort, [])
        self.assertEqual(result["full_recovery_fraction"], [0.5])

    def test_wrong_length_raises(self):
        with self.assertRaisesRegex(ValueError, "1 values for a cohort of 2"):
            evaluate(Fixed([10]), self.cohort, [])

    def test_negative_raises(self):
        with self.assertRaisesRegex(ValueError, "not negative"):
            evaluate(Fixed([10, 20], [10, -1]), self.cohort, self.failures)

    def test_non_finite_raises(self):
        for value in (float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "finite"):
                evaluate(Fixed([value, 20]), self.cohort, [])

    def test_repeated_failure_raises(self):
        for repeat in (access(0, 0, 0), (edge(0, 0), server(0, 0))):
            with self.subTest(repeat=repeat), self.assertRaisesRegex(ValueError, "distinct"):
                evaluate(Method(), self.cohort, [access(0, 0, 0), repeat])


class SampledTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = build_fat_tree(4)

    def sample(self, **fields):
        return failure_sequence(self.graph, load_settings({"kind": "sampled", **fields}))

    def test_deterministic_and_distinct(self):
        first = self.sample(count=12, seed=7)
        self.assertEqual(first, self.sample(count=12, seed=7))
        self.assertEqual(first, failure_sequence(build_fat_tree(4), load_settings(
            {"kind": "sampled", "count": 12, "seed": 7})))
        self.assertEqual(len(set(first)), 12)
        for left, right in first:
            self.assertEqual((left, right), link_key(left, right))
            self.assertTrue(self.graph.has_edge(left, right))

    def test_seeds_differ(self):
        self.assertNotEqual(self.sample(count=12, seed=7), self.sample(count=12, seed=8))

    def test_does_not_depend_on_edge_order(self):
        shuffled = type(self.graph)()
        for left, right, data in reversed(list(self.graph.edges(data=True))):
            shuffled.add_edge(right, left, **data)
        settings = load_settings({"kind": "sampled", "count": 12, "seed": 7})
        self.assertEqual(failure_sequence(shuffled, settings),
                         failure_sequence(self.graph, settings))

    def test_restricted_to_requested_tiers(self):
        for tiers in (["access"], ["aggregation_core"], ["access", "edge_aggregation"]):
            with self.subTest(tiers=tiers):
                links = self.sample(count=10, seed=3, tiers=tiers)
                self.assertTrue({self.graph.edges[link]["tier"] for link in links} <= set(tiers))

    def test_count_may_take_every_eligible_link(self):
        links = self.sample(count=16, seed=1, tiers=["aggregation_core"])
        self.assertEqual(len(set(links)), 16)
        self.assertEqual(self.sample(count=0, seed=1), ())

    def test_count_above_eligible_links_raises(self):
        with self.assertRaisesRegex(ValueError, r"failures\.count"):
            self.sample(count=17, seed=1, tiers=["aggregation_core"])
        with self.assertRaisesRegex(ValueError, r"failures\.count"):
            self.sample(count=self.graph.number_of_edges() + 1, seed=1)


class ListedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = build_fat_tree(4)

    def test_listed_links_are_normalized_in_order(self):
        settings = load_settings({"kind": "listed", "links": [
            [["edge", 0, 0], ["server", 0, 0]], [["edge", 0, 0], ["aggregation", 0, 1]]]})
        self.assertEqual(failure_sequence(self.graph, settings),
                         (access(0, 0, 0), link_key(edge(0, 0), aggregation(0, 1))))

    def test_unknown_link_raises(self):
        settings = load_settings({"kind": "listed", "links": [
            [["server", 0, 0], ["edge", 0, 0]], [["server", 0, 0], ["edge", 1, 0]]]})
        with self.assertRaisesRegex(ValueError, r"failures\.links\[1\]"):
            failure_sequence(self.graph, settings)

    def test_duplicate_in_either_direction_raises(self):
        one, two = ["server", 0, 0], ["edge", 0, 0]
        for repeat in ([one, two], [two, one]):
            with self.subTest(repeat=repeat), \
                    self.assertRaisesRegex(ValueError, r"failures\.links\[1\]"):
                load_settings({"kind": "listed", "links": [[one, two], repeat]})

    def test_none_gives_an_empty_sequence(self):
        self.assertEqual(failure_sequence(self.graph, load_settings({"kind": "none"})), ())


class SettingsTests(unittest.TestCase):
    def test_defaults(self):
        settings = load_settings({"kind": "sampled", "count": 6, "seed": 7})
        self.assertEqual(settings, FailureSettings("sampled", 6, 7, TIERS))
        self.assertEqual(load_settings({"kind": "none"}), FailureSettings())

    def test_invalid_settings_name_the_field(self):
        sampled = {"kind": "sampled", "count": 6, "seed": 7}
        node = ["server", 0, 0]
        cases = [
            ("failures", None),
            ("failures", ["kind", "none"]),
            ("failures.kind", {}),
            ("failures.kind", {"kind": "random"}),
            ("failures.kind", {"kind": ["sampled"]}),
            ("failures.colour", {"kind": "none", "colour": 1}),
            ("failures.count", {"kind": "none", "count": 0}),
            ("failures.links", {**sampled, "links": []}),
            ("failures.seed", {"kind": "listed", "links": [], "seed": 1}),
            ("failures.count", {"kind": "sampled", "seed": 7}),
            ("failures.seed", {"kind": "sampled", "count": 6}),
            ("failures.count", {**sampled, "count": -1}),
            ("failures.count", {**sampled, "count": 2.0}),
            ("failures.count", {**sampled, "count": True}),
            ("failures.count", {**sampled, "count": "6"}),
            ("failures.seed", {**sampled, "seed": 1.5}),
            ("failures.seed", {**sampled, "seed": None}),
            ("failures.seed", {**sampled, "seed": False}),
            ("failures.tiers", {**sampled, "tiers": "access"}),
            ("failures.tiers", {**sampled, "tiers": []}),
            ("failures.tiers", {**sampled, "tiers": ["core"]}),
            ("failures.tiers", {**sampled, "tiers": ["access", "access"]}),
            ("failures.tiers", {**sampled, "tiers": [["access"]]}),
            ("failures.links", {"kind": "listed"}),
            ("failures.links", {"kind": "listed", "links": "all"}),
            (r"failures.links\[0\]", {"kind": "listed", "links": [[node]]}),
            (r"failures.links\[0\]", {"kind": "listed", "links": [node]}),
            (r"failures.links\[0\]", {"kind": "listed", "links": [[node, ["edge", 0]]]}),
            (r"failures.links\[0\]", {"kind": "listed", "links": [[node, ["edge", 0, "0"]]]}),
            (r"failures.links\[0\]", {"kind": "listed", "links": [[node, [0, 0, 0]]]}),
            (r"failures.links\[1\]", {"kind": "listed", "links": [
                [node, ["edge", 0, 0]], [node, "edge"]]}),
        ]
        for field, mapping in cases:
            with self.subTest(field=field, mapping=mapping), \
                    self.assertRaisesRegex(ValueError, rf"^{field}(?!\w)"):
                load_settings(mapping)


class InvariantTests(unittest.TestCase):
    def result(self, **changes):
        base = evaluate(Method(), [same_pod("a", 10, [10, 10]), same_pod("b", 10, [10], pod=1)],
                        [access(0, 0, 0), access(1, 0, 0)])
        self.assertEqual(check_invariants(base), [])
        return {**base, **changes}

    def test_real_results_have_no_violation(self):
        graph = build_fat_tree(6)
        cohort = [same_pod(f"{pod}-{index}", 10, [5] * (1 + index % 3), pod=pod,
                           source=index, destination=index + 1)
                  for pod in range(6) for index in range(8)]
        for seed in range(5):
            sequence = failure_sequence(graph, load_settings(
                {"kind": "sampled", "count": 40, "seed": seed, "tiers": ["access"]}))
            self.assertEqual(check_invariants(evaluate(Method(), cohort, sequence)), [])

    def test_connectivity_must_not_rise(self):
        problems = check_invariants(self.result(
            connectivity_fraction=[1, 0.5, 1], full_recovery_fraction=[1, 0.5, 0.5]))
        self.assertEqual(len(problems), 1)
        self.assertIn("rises", problems[0])

    def test_connectivity_must_cover_links_with_more_paths_than_failures(self):
        problems = check_invariants(self.result(
            connectivity_fraction=[1, 0, 0], full_recovery_fraction=[1, 0, 0]))
        self.assertEqual(len(problems), 1)
        self.assertIn("more than 1 paths", problems[0])

    def test_full_recovery_must_not_exceed_connectivity(self):
        problems = check_invariants(self.result(full_recovery_fraction=[1, 1, 1]))
        self.assertEqual(len(problems), 1)
        self.assertIn("exceeds", problems[0])

    def test_fractions_must_stay_in_range(self):
        problems = check_invariants(self.result(bandwidth_restored_fraction=[1.5, 1, -0.1]))
        self.assertEqual(len(problems), 2)
        self.assertTrue(all("outside [0, 1]" in problem for problem in problems))

    def test_every_list_must_have_one_value_per_step(self):
        problems = check_invariants(self.result(lost_paths=[0, 1]))
        self.assertEqual(problems, ["lost_paths has 2 values for 3 steps"])


class EfficiencyTests(unittest.TestCase):
    def test_large_cohort_finishes_quickly(self):
        graph = build_fat_tree(6)
        cohort = [same_pod(str(number), 10, [5, 5, 5], pod=number % 6,
                           source=number % 8, destination=number % 8 + 1)
                  for number in range(20_000)]
        sequence = failure_sequence(graph, load_settings(
            {"kind": "sampled", "count": 50, "seed": 11}))
        started = time.perf_counter()
        result = evaluate(Method(), cohort, sequence)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 5)
        self.assertEqual(len(result["connectivity_fraction"]), 51)
        self.assertEqual(check_invariants(result), [])


if __name__ == "__main__":
    unittest.main()
