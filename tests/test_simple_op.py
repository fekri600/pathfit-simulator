import dataclasses
import json
import sys
import time
import unittest
from itertools import combinations, product
from math import fsum, inf
from types import SimpleNamespace
from unittest import mock

from pathfit import solvers
from pathfit.ledger import Ledger
from pathfit.methods.simple_op import SimpleOp, cost, formulate, validate
from pathfit.model import Placement, Rejection, VirtualLink, VirtualRequest
from pathfit.routing import are_disjoint, is_canonical, route_links
from pathfit.solvers import gurobi, highs
from pathfit.solvers.problem import Problem, Result, Row
from pathfit.topology import build_fat_tree, link_key


def server(pod, index):
    return ("server", pod, index)


def edge(pod, index):
    return ("edge", pod, index)


def virtual(name, source, destination, demand):
    return VirtualLink(name, source, destination, demand)


def request(*links):
    return VirtualRequest("request", 0.0, 1.0, tuple(links))


def started(degree=4, **options):
    graph = build_fat_tree(degree)
    ledger = Ledger(graph)
    method = SimpleOp(**options)
    method.start(graph, ledger)
    return graph, ledger, method


def offer(method, ledger, wanted, tie_break=0):
    """Place a request the way the engine does."""
    ledger.begin()
    result = method.place_request(wanted, tie_break)
    if isinstance(result, Rejection):
        ledger.rollback()
    else:
        ledger.commit()
    return result


def snapshot(ledger, graph):
    return {link_key(left, right): (ledger.reserved((left, right)), ledger.traffic((left, right)))
            for left, right in graph.edges}


def enumerate_minimum(method, ledger, wanted, tie_break=0):
    """Cheapest feasible choice of route subsets over the pools, by exhaustion.

    Returns the minimum and the set of costs of all feasible choices; the
    minimum is None when no choice satisfies disjointness and capacity.
    """
    options = []
    for offset, link in enumerate(wanted.links):
        pool, _ = method.build_pool(link, tie_break + offset)
        largest = len(pool) if method.max_paths is None else min(method.max_paths, len(pool))
        subsets = []
        for size in range(2, largest + 1):
            for subset in combinations(pool, size):
                links = [physical for route in subset for physical in route_links(route)]
                if len(links) == len(set(links)):
                    subsets.append(subset)
        options.append(subsets)
    costs = set()
    for choice in product(*options):
        load = {}
        value = 0.0
        for link, subset in zip(wanted.links, choice):
            share = link.demand_mbps / (len(subset) - 1)
            for route in subset:
                hops = len(route) - 1
                value += (method.weights["bandwidth"] * share * hops + method.weights["split"]
                          + method.weights["hops"] * hops)
                for physical in route_links(route):
                    load[physical] = load.get(physical, 0.0) + share
        if all(amount <= ledger.residual(physical) + 1e-9 for physical, amount in load.items()):
            costs.add(round(value, 6))
    return (min(costs) if costs else None), costs


class PlacementTests(unittest.TestCase):
    def check(self, degree, source, destination, demand):
        graph, ledger, method = started(degree)
        link = virtual("a", source, destination, demand)
        result = offer(method, ledger, request(link))
        self.assertIsInstance(result, list)
        (placement,) = result
        self.assertIsInstance(placement, Placement)
        count = len(placement.routes)
        self.assertGreaterEqual(count, 2)
        share = demand / (count - 1)
        self.assertEqual(placement.reserved_mbps, (share,) * count)
        self.assertEqual(placement.traffic_mbps, (share,) * (count - 1) + (0.0,))
        self.assertTrue(are_disjoint(placement.routes, "link"))
        for route, path in zip(placement.routes, placement.paths):
            self.assertTrue(is_canonical(graph, route))
            self.assertEqual({route[0], route[-1]}, {source, destination})
            self.assertEqual(path, route_links(route))
        for lost in range(count):
            left = fsum(rate for index, rate in enumerate(placement.reserved_mbps)
                        if index != lost)
            self.assertGreaterEqual(left, demand - 1e-9)
            failed = frozenset(placement.paths[lost][:1])
            self.assertAlmostEqual(method.delivered([placement], failed)[0], demand)
        lengths = [len(route) for route in placement.routes]
        self.assertEqual(lengths, sorted(lengths))
        self.assertEqual(placement.detail["standby_path"], count - 1)
        expected = {}
        for path, traffic in zip(placement.paths, placement.traffic_mbps):
            for physical in path:
                expected[physical] = (share, traffic)
        for physical, amounts in snapshot(ledger, graph).items():
            self.assertEqual(amounts, expected.get(physical, (0.0, 0.0)))
        self.assertEqual(ledger.holds(), ("a",))
        method.remove(placement)
        ledger.assert_idle()
        return placement

    def test_same_pod_degree_4(self):
        placement = self.check(4, server(0, 0), server(0, 1), 300.0)
        self.assertEqual(len(placement.routes), 2)

    def test_different_pods_degree_4(self):
        placement = self.check(4, server(0, 0), server(2, 1), 250.0)
        self.assertEqual(len(placement.routes), 2)

    def test_same_pod_degree_6(self):
        self.check(6, server(1, 0), server(1, 5), 300.0)

    def test_different_pods_degree_6(self):
        self.check(6, server(0, 0), server(3, 4), 100.0)

    def test_detail_is_json_and_names_the_restriction(self):
        _, ledger, method = started(4)
        (placement,) = offer(method, ledger, request(virtual("a", server(0, 0), server(1, 0), 80)))
        detail = json.loads(json.dumps(placement.detail, allow_nan=False))
        self.assertEqual(detail["backend"], "highs")
        self.assertEqual(detail["status"], "optimal")
        self.assertIs(detail["restricted_to_path_pool"], True)
        self.assertIs(detail["time_limit_hit"], False)
        self.assertEqual(detail["pool_sizes"], [4])
        self.assertAlmostEqual(detail["objective"], 2 * 80 * 6)
        self.assertAlmostEqual(detail["solver_objective"], detail["objective"])
        self.assertAlmostEqual(detail["best_bound"], detail["objective"])
        self.assertAlmostEqual(detail["gap"], 0.0)
        self.assertGreaterEqual(detail["solve_seconds"], 0.0)

    def test_place_embeds_one_link(self):
        _, ledger, method = started(4)
        ledger.begin()
        placement = method.place(virtual("a", server(0, 0), server(0, 1), 100), 0)
        ledger.commit()
        self.assertIsInstance(placement, Placement)
        self.assertEqual(ledger.holds(), ("a",))

    def test_empty_request(self):
        _, ledger, method = started(4)
        self.assertEqual(offer(method, ledger, request()), [])
        ledger.assert_idle()


class OptimalityTests(unittest.TestCase):
    """The program's objective equals the minimum found by exhaustion over the pools."""

    def compare(self, degree, background, links, **options):
        graph, ledger, method = started(degree, **options)
        if background:
            ledger.hold("background", [(physical, amount, 0.0)
                                       for physical, amount in background])
        wanted = request(*links)
        expected, self.costs = enumerate_minimum(method, ledger, wanted)
        before = snapshot(ledger, graph)
        result = offer(method, ledger, wanted)
        if expected is None:
            self.assertIsInstance(result, Rejection)
            self.assertEqual(result.reason, "insufficient_capacity")
            self.assertEqual(snapshot(ledger, graph), before)
            return None
        self.assertIsInstance(result, list)
        self.assertAlmostEqual(result[0].detail["objective"], expected, places=6)
        self.assertAlmostEqual(result[0].detail["solver_objective"], expected, places=6)
        self.assertEqual(result[0].detail["status"], "optimal")
        self.assertAlmostEqual(
            cost([placement.link for placement in result],
                 [placement.routes for placement in result], method.weights), expected, places=6)
        return result

    def test_single_link_unloaded(self):
        for source, destination in ((server(0, 0), server(0, 1)), (server(0, 0), server(2, 1)),
                                    (server(3, 2), server(1, 0))):
            with self.subTest(source=source, destination=destination):
                self.assertIsNotNone(self.compare(4, [], [virtual("a", source, destination, 200)]))

    def test_single_link_with_reduced_residuals(self):
        # Only one direct route is wide enough, so a longer route joins it.
        background = [((server(0, 0), edge(0, 0)), 950.0), ((server(0, 1), edge(0, 1)), 950.0)]
        result = self.compare(6, background, [virtual("a", server(0, 0), server(0, 1), 200)])
        self.assertEqual([len(path) for path in result[0].paths], [2, 4])
        self.assertAlmostEqual(result[0].detail["objective"], 200 * 2 + 200 * 4)

    def test_single_link_prefers_three_thin_paths_to_two(self):
        background = [((server(0, 0), edge(0, 0)), 900.0)]
        result = self.compare(6, background, [virtual("a", server(0, 0), server(0, 1), 200)])
        self.assertEqual([len(path) for path in result[0].paths], [2, 2, 2])
        self.assertEqual(self.costs, {600.0, 800.0})

    def test_single_link_across_pods_with_reduced_residuals(self):
        background = [((edge(0, 0), ("aggregation", 0, 0)), 1950.0),
                      ((("aggregation", 2, 1), ("core", 1, 0)), 1900.0),
                      ((server(2, 1), edge(2, 1)), 700.0)]
        self.assertIsNotNone(self.compare(4, background,
                                          [virtual("a", server(0, 0), server(2, 1), 250)]))

    def test_single_link_infeasible(self):
        background = [((server(0, 0), edge(0, 1)), 900.0)]
        self.assertIsNone(self.compare(4, background,
                                       [virtual("a", server(0, 0), server(0, 1), 200)]))

    def test_two_links_with_reduced_residuals(self):
        cases = {
            "shared source": ([((server(0, 0), edge(0, 0)), 300.0),
                               ((server(0, 2), edge(0, 1)), 750.0)],
                              [virtual("a", server(0, 0), server(0, 1), 300),
                               virtual("b", server(0, 0), server(0, 2), 200)]),
            "across pods": ([((edge(0, 0), ("aggregation", 0, 0)), 1800.0),
                             ((edge(0, 1), ("aggregation", 0, 1)), 1700.0)],
                            [virtual("a", server(0, 0), server(1, 0), 250),
                             virtual("b", server(0, 1), server(2, 3), 250)]),
            "mixed": ([((server(1, 0), edge(1, 0)), 700.0)],
                      [virtual("a", server(1, 0), server(1, 1), 150),
                       virtual("b", server(1, 0), server(3, 0), 100)]),
        }
        for name, (background, links) in cases.items():
            with self.subTest(case=name):
                self.assertIsNotNone(self.compare(4, background, links))

    def test_two_links_infeasible(self):
        links = [virtual("a", server(0, 0), server(0, 1), 600),
                 virtual("b", server(0, 0), server(0, 2), 600)]
        self.assertIsNone(self.compare(4, [], links))

    def test_degree_6_with_weights(self):
        background = [((server(0, 0), edge(0, 2)), 950.0)]
        links = [virtual("a", server(0, 0), server(0, 1), 120),
                 virtual("b", server(0, 2), server(4, 0), 90)]
        for weights in ({}, {"split": 500.0}, {"bandwidth": 0.5, "hops": 7.0, "split": 3.0}):
            with self.subTest(weights=weights):
                self.assertIsNotNone(self.compare(6, background, links, weights=weights,
                                                  path_pool=5, pool_rounds=3))
                self.assertGreater(len(self.costs), 1)


class PathCountTests(unittest.TestCase):
    def test_more_paths_when_that_lowers_bandwidth_times_hops(self):
        _, ledger, method = started(6)
        (placement,) = offer(method, ledger, request(virtual("a", server(0, 0), server(3, 0), 100)))
        self.assertEqual(len(placement.routes), 3)
        self.assertEqual(placement.reserved_mbps, (50.0, 50.0, 50.0))
        self.assertAlmostEqual(placement.detail["objective"], 3 * 50 * 6)   # two paths: 1200

    def test_fewer_paths_when_the_split_weight_is_raised(self):
        _, ledger, method = started(6, weights={"split": 1000.0})
        (placement,) = offer(method, ledger, request(virtual("a", server(0, 0), server(3, 0), 100)))
        self.assertEqual(len(placement.routes), 2)
        self.assertEqual(placement.reserved_mbps, (100.0, 100.0))
        self.assertAlmostEqual(placement.detail["objective"], 2 * 100 * 6 + 2 * 1000)

    def test_hops_weight_alone_prefers_fewer_paths(self):
        _, ledger, method = started(6, weights={"bandwidth": 0.0, "hops": 1.0})
        (placement,) = offer(method, ledger, request(virtual("a", server(0, 0), server(0, 1), 100)))
        self.assertEqual([len(path) for path in placement.paths], [2, 2])

    def test_max_paths_is_respected(self):
        _, ledger, method = started(6, max_paths=2)
        (placement,) = offer(method, ledger, request(virtual("a", server(0, 0), server(3, 0), 100)))
        self.assertEqual(len(placement.routes), 2)


class JointCapacityTests(unittest.TestCase):
    def setUp(self):
        self.links = (virtual("a", server(0, 0), server(0, 1), 400),
                      virtual("b", server(0, 0), server(0, 2), 400))
        self.thin = link_key(server(0, 0), edge(0, 0))

    def loaded(self):
        graph, ledger, method = started(6)
        ledger.hold("background", [(self.thin, 700.0, 0.0)])    # 300 Mbps left
        return graph, ledger, method

    def test_links_that_cannot_both_take_their_best_routes(self):
        for link in self.links:
            _, ledger, method = self.loaded()
            (alone,) = offer(method, ledger, request(link))
            self.assertEqual(len(alone.routes), 3)
            self.assertIn(self.thin, [path[0] for path in alone.paths])
            self.assertAlmostEqual(alone.detail["objective"], 3 * 200 * 2)
        graph, ledger, method = self.loaded()
        wanted = request(*self.links)
        expected, costs = enumerate_minimum(method, ledger, wanted)
        self.assertGreater(len(costs), 1)
        result = offer(method, ledger, wanted)
        self.assertIsInstance(result, list)
        self.assertEqual(sorted(len(placement.routes) for placement in result), [2, 3])
        self.assertAlmostEqual(result[0].detail["objective"], 3 * 200 * 2 + 2 * 400 * 2)
        self.assertAlmostEqual(result[0].detail["objective"], expected)
        self.assertEqual([placement.link for placement in result], list(self.links))
        self.assertAlmostEqual(ledger.reserved(self.thin), 900.0)
        for left, right in graph.edges:
            self.assertGreaterEqual(ledger.residual((left, right)), 0.0)

    def test_request_that_cannot_fit_leaves_the_ledger_unchanged(self):
        graph, ledger, method = self.loaded()
        before = snapshot(ledger, graph)
        links = (virtual("a", server(0, 0), server(0, 1), 900),
                 virtual("b", server(0, 0), server(0, 2), 900))
        result = offer(method, ledger, request(*links))
        self.assertEqual(result, Rejection("insufficient_capacity"))
        self.assertEqual(snapshot(ledger, graph), before)
        self.assertEqual(ledger.holds(), ("background",))
        self.assertEqual(method.statistics["counts"], {"infeasible": 1})

    def test_second_request_sees_the_first(self):
        _, ledger, method = started(4)
        first = virtual("a", server(0, 0), server(0, 1), 600)
        second = virtual("b", server(0, 0), server(0, 2), 600)
        self.assertIsInstance(offer(method, ledger, request(first)), list)
        self.assertEqual(offer(method, ledger, request(second)),
                         Rejection("insufficient_capacity", "b"))
        self.assertEqual(ledger.holds(), ("a",))


class PoolTests(unittest.TestCase):
    def test_overlapping_routes_never_appear_together(self):
        for degree, pair in ((4, (server(0, 0), server(2, 1))), (4, (server(3, 1), server(1, 2))),
                             (6, (server(0, 0), server(3, 0)))):
            with self.subTest(degree=degree, pair=pair):
                _, ledger, method = started(degree, path_pool=6, pool_rounds=3)
                link = virtual("a", *pair, 100)
                pool, _ = method.build_pool(link, 0)
                self.assertEqual(len(set(pool)), len(pool))
                self.assertFalse(are_disjoint(pool, "link"), "the pool needs overlapping routes")
                (placement,) = offer(method, ledger, request(link))
                self.assertTrue(are_disjoint(placement.routes, "link"))
                self.assertLessEqual(set(placement.routes), set(pool))

    def test_overlap_only_pool_is_infeasible(self):
        # Two routes that share the only usable access link of the source.
        _, ledger, method = started(4)
        ledger.hold("background", [((server(0, 0), edge(0, 1)), 1000.0, 0.0)])
        link = virtual("a", server(0, 0), server(2, 0), 100)
        pool, _ = method.build_pool(link, 0)
        self.assertGreaterEqual(len(pool), 2)
        self.assertEqual(offer(method, ledger, request(link)), Rejection("insufficient_capacity"))

    def test_path_pool_limits_the_pool(self):
        for size in (2, 3, 4):
            _, ledger, method = started(6, path_pool=size, pool_rounds=3)
            link = virtual("a", server(0, 0), server(3, 0), 100)
            pool, _ = method.build_pool(link, 0)
            self.assertEqual(len(pool), size)
            (placement,) = offer(method, ledger, request(link))
            self.assertEqual(placement.detail["pool_sizes"], [size])
            self.assertLessEqual(len(placement.routes), size)
            self.assertLessEqual(set(placement.routes), set(pool))

    def test_one_round_gives_a_disjoint_pool(self):
        _, _, method = started(6, pool_rounds=1)
        pool, _ = method.build_pool(virtual("a", server(0, 0), server(3, 0), 100), 0)
        self.assertEqual(len(pool), 3)
        self.assertTrue(are_disjoint(pool, "link"))

    def test_thin_routes_are_a_capacity_rejection(self):
        _, ledger, method = started(4)
        ledger.hold("background", [((server(0, 0), edge(0, 1)), 900.0, 0.0)])
        link = virtual("a", server(0, 0), server(0, 1), 200)
        self.assertEqual(len(method.build_pool(link, 0)[0]), 1)
        self.assertEqual(len(method.build_pool(link, 0, wide_enough=False)[0]), 2)
        self.assertEqual(offer(method, ledger, request(link)),
                         Rejection("insufficient_capacity", "a"))

    def test_pool_of_one_route(self):
        graph, ledger, method = started(4, pool_rounds=1)
        ledger.hold("background", [((server(0, 0), edge(0, 1)), 1000.0, 0.0)])
        link = virtual("a", server(0, 0), server(0, 1), 100)
        self.assertEqual(len(method.build_pool(link, 0)[0]), 1)
        before = snapshot(ledger, graph)
        self.assertEqual(offer(method, ledger, request(link)),
                         Rejection("fewer_than_two_paths", "a"))
        self.assertEqual(snapshot(ledger, graph), before)
        self.assertEqual(method.statistics["counts"], {"fewer_than_two_paths": 1})
        self.assertEqual(method.statistics["solves"], 0)

    def test_budget_exhaustion_is_named(self):
        _, ledger, method = started(4, search_budget=1, pool_rounds=1)
        result = offer(method, ledger, request(virtual("a", server(0, 0), server(2, 0), 100)))
        self.assertEqual(result, Rejection("search_budget_exhausted", "a"))

    def test_options_are_validated(self):
        for options in ({"path_pool": 1}, {"pool_rounds": 0}, {"max_paths": 1},
                        {"weights": {"split": -1}}, {"weights": {"delay": 1}},
                        {"time_limit_seconds": 0}, {"mip_gap": -0.1}, {"backend": "simplex"}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                SimpleOp(**options)


class StatusTests(unittest.TestCase):
    """Outcomes of the backend, with a stand-in backend injected."""

    def setUp(self):
        self.link = virtual("a", server(0, 0), server(2, 1), 100)
        self.links = [self.link]
        self.calls = []

    def run_with(self, backend, **options):
        graph, ledger, method = started(4, backend=backend, **options)
        self.before = snapshot(ledger, graph)
        self.graph, self.ledger, self.method = graph, ledger, method
        ledger.begin()
        return method.place_request(request(self.link), 0)

    def assert_untouched(self):
        self.ledger.rollback()
        self.assertEqual(snapshot(self.ledger, self.graph), self.before)
        self.ledger.assert_idle()

    def interrupted(self, problem, **options):
        """The real solution, reported as found when the time limit ended the search."""
        self.calls.append(options)
        found = highs.solve(problem, **options)
        return dataclasses.replace(found, status="feasible", bound=found.objective - 50.0,
                                   gap=0.25, message="time limit")

    def test_options_reach_the_backend(self):
        self.run_with(self.interrupted, time_limit_seconds=7, mip_gap=0.01, seed=5)
        self.assertEqual(self.calls, [{"time_limit_seconds": 7, "mip_gap": 0.01, "seed": 5}])

    def test_time_limit_with_incumbent_is_validated_and_placed(self):
        with mock.patch("pathfit.methods.simple_op.validate", wraps=validate) as checked:
            result = self.run_with(self.interrupted)
        self.assertEqual(checked.call_count, 1)
        self.ledger.commit()
        (placement,) = result
        detail = placement.detail
        self.assertEqual(detail["status"], "time_limit_feasible")
        self.assertIs(detail["time_limit_hit"], True)
        self.assertEqual(detail["backend"], "interrupted")
        self.assertAlmostEqual(detail["best_bound"], detail["objective"] - 50.0)
        self.assertEqual(detail["gap"], 0.25)
        self.assertEqual(self.ledger.holds(), ("a",))
        self.assertEqual(self.method.statistics["counts"], {"time_limit_feasible": 1})

    def test_optimal_solution_is_validated_too(self):
        with mock.patch("pathfit.methods.simple_op.validate", wraps=validate) as checked:
            self.run_with("highs")
        self.assertEqual(checked.call_count, 1)

    def crafted(self, choose):
        """A backend whose incumbent selects the pool positions `choose` returns."""
        def backend(problem, **options):
            graph, ledger, method = self.graph, self.ledger, self.method
            pools = [method.build_pool(link, offset)[0]
                     for offset, link in enumerate(self.links)]
            shape = formulate(self.links, pools, ledger.residual)
            self.assertEqual(shape.problem, problem)
            values = [0.0] * problem.variables
            for number, pool in enumerate(pools):
                positions = choose(pool)
                values[shape.y[number, len(positions)]] = 1.0
                for position in positions:
                    values[shape.x[number, position, len(positions)]] = 1.0
            return Result("feasible", tuple(values), objective=0.0, seconds=0.01)
        return backend

    def start_with_crafted(self, choose, background=()):
        graph = build_fat_tree(4)
        ledger = Ledger(graph)
        if background:
            ledger.hold("background", list(background))
        self.graph, self.ledger = graph, ledger
        self.method = SimpleOp(backend=self.crafted(choose))
        self.method.start(graph, ledger)
        self.before = snapshot(ledger, graph)
        ledger.begin()

    def overlapping(self, pool):
        for left, right in combinations(range(len(pool)), 2):
            if not are_disjoint((pool[left], pool[right]), "link"):
                return (left, right)
        self.fail("the pool has no overlapping routes")

    def disjoint(self, pool):
        for left, right in combinations(range(len(pool)), 2):
            if are_disjoint((pool[left], pool[right]), "link"):
                return (left, right)
        self.fail("the pool has no disjoint routes")

    def test_crafted_valid_incumbent_is_placed(self):
        self.start_with_crafted(self.disjoint)
        (placement,) = self.method.place_request(request(self.link), 0)
        self.assertEqual(placement.detail["status"], "time_limit_feasible")

    def test_incumbent_with_overlapping_routes_raises(self):
        self.start_with_crafted(self.overlapping)
        with self.assertRaisesRegex(RuntimeError, "share a physical link"):
            self.method.place_request(request(self.link), 0)
        self.ledger.rollback()
        self.assertEqual(snapshot(self.ledger, self.graph), self.before)
        self.assertEqual(self.method.statistics["counts"], {"invalid_solution": 1})

    def test_incumbent_above_capacity_raises(self):
        # 150 Mbps are left on one access link of the source; the two links need 200.
        self.links = [self.link, virtual("b", server(0, 0), server(2, 1), 100)]
        self.start_with_crafted(self.disjoint,
                                [((server(0, 0), edge(0, 0)), 850.0, 0.0)])
        with self.assertRaisesRegex(RuntimeError, "reserves 200.0 Mbps, available 150.0 Mbps"):
            self.method.place_request(request(*self.links), 0)
        self.ledger.rollback()
        self.assertEqual(self.ledger.holds(), ("background",))

    def test_malformed_incumbents_raise(self):
        def fractional(problem, **options):
            return Result("feasible", (0.5,) * problem.variables, objective=0.0)

        def empty(problem, **options):
            return Result("optimal", (0.0,) * problem.variables, objective=0.0)

        def short(problem, **options):
            return Result("optimal", (1.0,), objective=0.0)

        def missing(problem, **options):
            return Result("optimal", None)

        for backend in (fractional, empty, short, missing):
            with self.subTest(backend=backend.__name__):
                with self.assertRaisesRegex(RuntimeError, "fails validation"):
                    self.run_with(backend)
                self.assert_untouched()

    def test_time_limit_without_incumbent_rejects(self):
        result = self.run_with(lambda problem, **options: Result("time_limit", seconds=30.0))
        self.assertEqual(result, Rejection("solver_time_limit"))
        self.assert_untouched()
        self.assertEqual(self.method.statistics["counts"], {"solver_time_limit": 1})
        self.assertEqual(self.method.statistics["solve_seconds"], 30.0)

    def test_infeasible_rejects(self):
        result = self.run_with(lambda problem, **options: Result("infeasible"))
        self.assertEqual(result, Rejection("insufficient_capacity"))
        self.assert_untouched()

    def test_error_status_raises_with_the_backend_message(self):
        def broken(problem, **options):
            return Result("error", message="numerical trouble in the presolve")

        with self.assertRaisesRegex(RuntimeError, "numerical trouble in the presolve"):
            self.run_with(broken)
        self.assert_untouched()
        self.assertEqual(self.method.statistics["counts"], {"error": 1})

    def test_unknown_status_raises(self):
        with self.assertRaisesRegex(RuntimeError, "'interrupted'"):
            self.run_with(lambda problem, **options: Result("interrupted"))
        self.assert_untouched()

    def test_backend_exception_is_not_swallowed(self):
        def failing(problem, **options):
            raise RuntimeError("licence server unreachable")

        with self.assertRaisesRegex(RuntimeError, "licence server unreachable"):
            self.run_with(failing)
        self.assert_untouched()

    def test_no_heuristic_runs_when_the_solver_gives_nothing(self):
        # Capacity is ample, so any fallback would place the link; none may.
        for status in ("time_limit", "error"):
            with self.subTest(status=status):
                try:
                    result = self.run_with(lambda problem, **options: Result(status))
                except RuntimeError:
                    result = None
                self.assertNotIsInstance(result, list)
                self.assertEqual(self.ledger.holds(), ())
                self.assert_untouched()

    def test_named_backend_comes_from_the_registry(self):
        fake = mock.Mock(return_value=Result("time_limit"))
        with mock.patch.dict(solvers.BACKENDS, {"highs": fake}):
            result = self.run_with("highs")
        self.assertEqual(result, Rejection("solver_time_limit"))
        self.assertEqual(fake.call_count, 1)


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        self.graph, self.ledger, self.method = started(4)
        self.link = virtual("a", server(0, 0), server(0, 1), 100)
        self.pool, _ = self.method.build_pool(self.link, 0)
        self.direct = tuple(route for route in self.pool if len(route) == 3)

    def check(self, routes, **options):
        validate(self.graph, [self.link], [self.pool], [routes], self.ledger.residual, **options)

    def test_accepts_a_valid_choice(self):
        self.assertEqual(len(self.direct), 2)
        self.check(self.direct)

    def test_rejects_violations(self):
        outside = (server(0, 0), edge(0, 0), server(0, 2))
        cases = {
            "at least two": self.direct[:1],
            "selected twice": (self.direct[0], self.direct[0]),
            "not in the path pool": (self.direct[0], outside),
        }
        for message, routes in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(RuntimeError, message):
                self.check(routes)
        with self.assertRaisesRegex(RuntimeError, "above the limit"):
            validate(self.graph, [self.link], [self.pool + (outside,)],
                     [self.direct + (outside,)], self.ledger.residual, max_paths=2)
        with self.assertRaisesRegex(RuntimeError, "does not join"):
            validate(self.graph, [self.link], [self.pool + (outside,)],
                     [(self.direct[0], outside)], self.ledger.residual)
        with self.assertRaisesRegex(RuntimeError, "does not cover"):
            validate(self.graph, [self.link], [self.pool], [], self.ledger.residual)

    def test_rejects_joint_overload(self):
        other = virtual("b", server(0, 0), server(0, 1), 950)
        with self.assertRaisesRegex(RuntimeError, "reserves 1050.0 Mbps, available 1000"):
            validate(self.graph, [self.link, other], [self.pool, self.pool],
                     [self.direct, self.direct], self.ledger.residual)


class BackendTests(unittest.TestCase):
    def test_get(self):
        self.assertIs(solvers.get("highs"), highs.solve)
        self.assertIs(solvers.get("gurobi"), gurobi.solve)
        for name in ("cplex", "", None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                solvers.get(name)

    def test_highs_optimal(self):
        # Choose exactly two of three items at the least cost.
        problem = Problem((3.0, 1.0, 2.0), (Row((0, 1, 2), (1.0, 1.0, 1.0), 2.0, 2.0),))
        result = highs.solve(problem, time_limit_seconds=5)
        self.assertEqual(result.status, "optimal")
        self.assertEqual([round(value) for value in result.values], [0, 1, 1])
        self.assertAlmostEqual(result.objective, 3.0)
        self.assertAlmostEqual(result.bound, 3.0)
        self.assertAlmostEqual(result.gap, 0.0)

    def test_highs_one_sided_rows(self):
        problem = Problem((-1.0, -1.0, -1.0), (Row((0, 1, 2), (2.0, 2.0, 3.0), -inf, 4.0),
                                               Row((2,), (1.0,), 1.0, inf)))
        result = highs.solve(problem)
        self.assertEqual(result.status, "optimal")
        self.assertAlmostEqual(result.objective, -1.0)

    def test_highs_infeasible(self):
        problem = Problem((1.0, 1.0), (Row((0, 1), (1.0, 1.0), 3.0, inf),))
        result = highs.solve(problem)
        self.assertEqual(result.status, "infeasible")
        self.assertIsNone(result.values)

    def test_highs_status_mapping(self):
        problem = Problem((1.0, 1.0), (Row((0, 1), (1.0, 1.0), 1.0, 1.0),))
        point = [1.0, 0.0]
        cases = (
            (dict(status=0, x=point, fun=1.0, mip_dual_bound=1.0, mip_gap=0.0), "optimal"),
            (dict(status=1, x=point, fun=1.0, mip_dual_bound=0.5, mip_gap=0.5), "feasible"),
            (dict(status=1, x=None, fun=None, mip_dual_bound=0.5, mip_gap=inf), "time_limit"),
            (dict(status=2, x=None, fun=None), "infeasible"),
            (dict(status=3, x=None, fun=None), "error"),
            (dict(status=4, x=None, fun=None), "error"),
            (dict(status=0, x=None, fun=None), "error"),
        )
        for facts, expected in cases:
            with self.subTest(facts=facts):
                outcome = SimpleNamespace(message="from the stand-in", **facts)
                with mock.patch.object(highs, "milp", return_value=outcome) as called:
                    result = highs.solve(problem, time_limit_seconds=3, mip_gap=0.02)
                self.assertEqual(called.call_args.kwargs["options"],
                                 {"disp": False, "mip_rel_gap": 0.02, "time_limit": 3.0})
                self.assertEqual(result.status, expected)
                self.assertEqual(result.values is not None, expected in ("optimal", "feasible"))
                self.assertIn("from the stand-in", result.message)
        with mock.patch.object(highs, "milp", return_value=SimpleNamespace(
                status=1, x=None, fun=None, mip_dual_bound=0.5, mip_gap=inf, message="")):
            self.assertIsNone(highs.solve(problem).gap)

    def test_highs_exception_becomes_an_error_result(self):
        problem = Problem((1.0,), (Row((0,), (1.0,), 0.0, 1.0),))
        with mock.patch.object(highs, "milp", side_effect=MemoryError("out of memory")):
            result = highs.solve(problem)
        self.assertEqual(result.status, "error")
        self.assertIn("out of memory", result.message)

    def test_malformed_problems_are_refused(self):
        for problem in (Problem((1.0,), (Row((1,), (1.0,)),)),
                        Problem((1.0,), (Row((0, 0), (1.0, 1.0)),)),
                        Problem((1.0,), (Row((0,), (1.0, 2.0)),)),
                        Problem((inf,), ()),
                        Problem((1.0,), (Row((0,), (1.0,), 2.0, 1.0),))):
            with self.subTest(problem=problem), self.assertRaises(ValueError):
                highs.solve(problem)

    def test_gurobi_needs_the_package(self):
        problem = Problem((1.0,), (Row((0,), (1.0,), 0.0, 1.0),))
        with mock.patch.dict(sys.modules, {"gurobipy": None}):     # makes the import fail
            with self.assertRaises(RuntimeError) as caught:
                gurobi.solve(problem)
            self.assertEqual(str(caught.exception),
                             "the gurobi backend needs the gurobipy package and a licence")
            _, ledger, method = started(4, backend="gurobi")
            ledger.begin()
            with self.assertRaisesRegex(RuntimeError, "needs the gurobipy package"):
                method.place_request(request(virtual("a", server(0, 0), server(0, 1), 10)), 0)
            ledger.rollback()
            ledger.assert_idle()

    def test_gurobi_is_absent_here(self):
        try:
            import gurobipy  # noqa: F401
        except ImportError:
            pass
        else:
            self.skipTest("gurobipy is installed; the missing-package path is covered above")
        with self.assertRaisesRegex(RuntimeError, "needs the gurobipy package and a licence"):
            gurobi.solve(Problem((1.0,), ()))


class RepeatabilityTests(unittest.TestCase):
    def run_once(self):
        _, ledger, method = started(6)
        results = []
        for number, (source, destination, demand) in enumerate((
                (server(0, 0), server(3, 0), 100), (server(0, 0), server(0, 4), 350),
                (server(2, 1), server(5, 8), 420), (server(0, 0), server(3, 0), 700))):
            wanted = request(virtual(f"a{number}", source, destination, demand),
                             virtual(f"b{number}", destination, source, demand / 2))
            result = offer(method, ledger, wanted, tie_break=number)
            results.append(result if isinstance(result, Rejection) else
                           [(placement.routes, placement.reserved_mbps, placement.traffic_mbps,
                             placement.detail["objective"]) for placement in result])
        return results, ledger.state(), method.statistics["counts"]

    def test_same_inputs_same_result(self):
        self.assertEqual(self.run_once(), self.run_once())

    def test_statistics(self):
        _, ledger, method = started(4)
        self.assertEqual(method.statistics, {"counts": {}, "solves": 0, "solve_seconds": 0.0})
        offer(method, ledger, request(virtual("a", server(0, 0), server(0, 1), 600)))
        offer(method, ledger, request(virtual("b", server(1, 0), server(2, 1), 100)))
        offer(method, ledger, request(virtual("c", server(0, 0), server(0, 2), 600)))
        offer(method, ledger, request(virtual("d", server(3, 0), server(3, 1), 600),
                                      virtual("e", server(3, 0), server(3, 2), 600)))
        self.assertEqual(method.statistics["counts"],
                         {"optimal": 2, "insufficient_capacity": 1, "infeasible": 1})
        self.assertEqual(method.statistics["solves"], 3)
        self.assertGreater(method.statistics["solve_seconds"], 0.0)
        saved = json.loads(json.dumps(method.state()))
        fresh = SimpleOp()
        fresh.load_state(saved)
        self.assertEqual(fresh.statistics, method.statistics)


class PerformanceTests(unittest.TestCase):
    def test_two_links_on_degree_6_solve_quickly(self):
        _, ledger, method = started(6)
        wanted = request(virtual("a", server(0, 0), server(3, 0), 100),
                         virtual("b", server(1, 2), server(1, 7), 250))
        offer(method, ledger, request(virtual("warm-up", server(2, 0), server(2, 1), 1)))
        began = time.perf_counter()
        result = offer(method, ledger, wanted)
        elapsed = time.perf_counter() - began
        self.assertIsInstance(result, list)
        self.assertLess(elapsed, 1.0)
        self.assertLess(result[0].detail["solve_seconds"], 1.0)


if __name__ == "__main__":
    unittest.main()
