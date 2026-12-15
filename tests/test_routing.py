import time
import unittest

import networkx as nx

from pathfit.routing import (DISJOINTNESS, Search, are_disjoint, candidate_routes,
                             candidate_search, is_canonical, route_links)
from pathfit.topology import build_fat_tree, link_key


def server(pod, index):
    return ("server", pod, index)


def edge(pod, index):
    return ("edge", pod, index)


def aggregation(pod, index):
    return ("aggregation", pod, index)


def core(group, index):
    return ("core", group, index)


def block(graph, left, right):
    graph[left][right]["residual_mbps"] = 0


def canonical_region(graph, source, destination):
    """The part of the graph that canonical routes between the two servers may use."""
    pods = {source[1], destination[1]}
    keep = [node for node in graph
            if node in (source, destination)
            or (node[0] in ("edge", "aggregation") and node[1] in pods)
            or (node[0] == "core" and len(pods) == 2)]
    region = graph.subgraph(keep).copy()
    region.remove_edges_from([(left, right) for left, right, data in region.edges(data=True)
                              if data["residual_mbps"] <= 0])
    return region


def disjoint_path_count(graph, source, destination):
    region = canonical_region(graph, source, destination)
    if not nx.has_path(region, source, destination):
        return 0
    return len(list(nx.edge_disjoint_paths(region, source, destination)))


PAIRS = {
    "same pod": (server(0, 0), server(0, 1)),
    "same pod, far servers": (server(1, 0), server(1, 3)),
    "different pods": (server(0, 0), server(2, 1)),
    "different pods, reversed": (server(3, 2), server(1, 0)),
}


class ShapeTests(unittest.TestCase):
    def setUp(self):
        self.graph = build_fat_tree(4)

    def test_valid_shapes(self):
        for route in (
            (server(0, 0), edge(0, 1), server(0, 3)),
            (server(0, 0), edge(0, 0), aggregation(0, 1), edge(0, 1), server(0, 2)),
            (server(0, 0), edge(0, 1), aggregation(0, 1), core(1, 0), aggregation(3, 1),
             edge(3, 0), server(3, 2)),
        ):
            with self.subTest(links=len(route) - 1):
                self.assertTrue(is_canonical(self.graph, route))
                self.assertEqual(len(route_links(route)), len(route) - 1)

    def test_route_links_are_normalized(self):
        route = (server(0, 0), edge(0, 1), server(0, 3))
        self.assertEqual(route_links(route), (link_key(edge(0, 1), server(0, 0)),
                                              link_key(server(0, 3), edge(0, 1))))
        self.assertEqual(set(route_links(route)), set(route_links(route[::-1])))

    def test_non_canonical_routes_are_rejected(self):
        self.graph.add_edge(core(0, 0), aggregation(2, 1), residual_mbps=1000)
        rejected = {
            "via another server": (server(0, 0), edge(0, 0), server(0, 1), edge(0, 1),
                                   server(0, 2)),
            "aggregation index changes": (server(0, 0), edge(0, 0), aggregation(0, 0),
                                          core(0, 0), aggregation(2, 1), edge(2, 0),
                                          server(2, 0)),
            "missing hop": (server(0, 0), edge(1, 0), server(0, 1)),
            "core of another group": (server(0, 0), edge(0, 0), aggregation(0, 0), core(1, 0),
                                      aggregation(2, 0), edge(2, 0), server(2, 0)),
            "same edge twice": (server(0, 0), edge(0, 0), aggregation(0, 0), edge(0, 0),
                                server(0, 1)),
            "core inside one pod": (server(0, 0), edge(0, 0), aggregation(0, 0), core(0, 0),
                                    aggregation(0, 0), edge(0, 1), server(0, 1)),
            "same endpoint": (server(0, 0), edge(0, 0), server(0, 0)),
            "stops at a switch": (server(0, 0), edge(0, 0), aggregation(0, 0)),
            "empty": (),
        }
        for name, route in rejected.items():
            with self.subTest(name):
                self.assertFalse(is_canonical(self.graph, route))

    def test_removed_link_is_a_missing_hop(self):
        route = (server(0, 0), edge(0, 0), server(0, 1))
        self.graph.remove_edge(edge(0, 0), server(0, 1))
        self.assertFalse(is_canonical(self.graph, route))


class DisjointnessTests(unittest.TestCase):
    def test_shared_switch_without_shared_link(self):
        first = (server(0, 0), edge(0, 0), aggregation(0, 0), core(0, 0), aggregation(1, 0),
                 edge(1, 0), server(1, 0))
        second = (server(0, 0), edge(0, 1), aggregation(0, 0), core(0, 1), aggregation(1, 0),
                  edge(1, 1), server(1, 0))
        self.assertTrue(are_disjoint([first, second]))
        self.assertTrue(are_disjoint([first, second], "link"))
        self.assertFalse(are_disjoint([first, second], "switch"))

    def test_link_shared_in_either_direction(self):
        first = (server(0, 0), edge(0, 0), aggregation(0, 0), edge(0, 1), server(0, 1))
        same_way = (server(0, 2), edge(0, 0), aggregation(0, 0), edge(0, 1), server(0, 3))
        opposite = (server(0, 3), edge(0, 1), aggregation(0, 0), edge(0, 0), server(0, 2))
        for other in (same_way, opposite):
            for mode in DISJOINTNESS:
                with self.subTest(other=other[0], mode=mode):
                    self.assertFalse(are_disjoint([first, other], mode))

    def test_trivial_and_invalid_input(self):
        route = (server(0, 0), edge(0, 0), server(0, 1))
        self.assertTrue(are_disjoint([]))
        self.assertTrue(are_disjoint([route], "switch"))
        self.assertFalse(are_disjoint([route, route]))
        with self.assertRaisesRegex(ValueError, "disjointness"):
            are_disjoint([route], "node")


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.graph = build_fat_tree(4)

    def check(self, graph, routes, source, destination, mode="link", floor=0.0):
        self.assertTrue(are_disjoint(routes, mode))
        self.assertEqual(len(set(routes)), len(routes))
        for route in routes:
            self.assertEqual((route[0], route[-1]), (source, destination))
            self.assertTrue(is_canonical(graph, route))
            self.assertGreater(min(graph[left][right]["residual_mbps"]
                                   for left, right in route_links(route)), floor)

    def test_default_returns_one_route_per_access_link(self):
        for degree in (4, 6):
            graph = build_fat_tree(degree)
            half = degree // 2
            pairs = {
                "same pod": (server(0, 0), server(0, 1), 2),
                "same pod, last server": (server(2, 1), server(2, half**2 - 1), 2),
                "different pods": (server(0, 0), server(degree - 1, half), 6),
            }
            for name, (source, destination, links) in pairs.items():
                for mode in DISJOINTNESS:
                    with self.subTest(degree=degree, pair=name, mode=mode):
                        routes = candidate_routes(graph, source, destination, disjointness=mode)
                        self.assertEqual(len(routes), half)
                        self.assertEqual({len(route) - 1 for route in routes}, {links})
                        self.check(graph, routes, source, destination, mode)

    def test_cap(self):
        graph = build_fat_tree(6)
        for name, (source, destination) in PAIRS.items():
            for cap, expected in ((1, 1), (2, 2), (3, 3), (50, 3)):
                with self.subTest(pair=name, cap=cap):
                    routes = candidate_routes(graph, source, destination, cap=cap)
                    self.assertEqual(len(routes), expected)
                    self.check(graph, routes, source, destination)

    def test_count_matches_disjoint_path_oracle(self):
        for name, (source, destination) in PAIRS.items():
            with self.subTest(pair=name):
                routes = candidate_routes(self.graph, source, destination)
                self.assertEqual(len(routes), 2)
                self.assertEqual(len(routes),
                                 disjoint_path_count(self.graph, source, destination))

    def test_count_matches_oracle_with_blocked_links(self):
        cases = {
            "source access": (server(0, 0), server(2, 1), [(server(0, 0), edge(0, 1))]),
            "destination access": (server(0, 0), server(2, 1), [(edge(2, 0), server(2, 1))]),
            "one core link": (server(0, 0), server(2, 1), [(aggregation(0, 0), core(0, 0))]),
            "one aggregation cut off": (server(0, 0), server(2, 1),
                                        [(aggregation(0, 0), core(0, 0)),
                                         (aggregation(0, 0), core(0, 1))]),
            "both source access": (server(0, 0), server(2, 1),
                                   [(server(0, 0), edge(0, 0)), (server(0, 0), edge(0, 1))]),
            "same pod crossed": (server(0, 0), server(0, 1),
                                 [(server(0, 0), edge(0, 1)), (edge(0, 0), server(0, 1))]),
        }
        for name, (source, destination, blocked) in cases.items():
            with self.subTest(name):
                graph = build_fat_tree(4)
                for left, right in blocked:
                    block(graph, left, right)
                routes = candidate_routes(graph, source, destination)
                self.assertEqual(len(routes), disjoint_path_count(graph, source, destination))
                self.check(graph, routes, source, destination)
                used = {link for route in routes for link in route_links(route)}
                self.assertTrue(used.isdisjoint(link_key(*link) for link in blocked))

    def test_blocked_links_reduce_the_count(self):
        source, destination = server(0, 0), server(3, 1)
        block(self.graph, source, edge(0, 0))
        routes = candidate_routes(self.graph, source, destination)
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0][1], edge(0, 1))
        block(self.graph, source, edge(0, 1))
        self.assertEqual(candidate_routes(self.graph, source, destination), ())

    def test_blocked_direct_route_is_replaced_by_a_longer_one(self):
        graph = build_fat_tree(6)
        source, destination = server(0, 0), server(0, 1)
        block(graph, edge(0, 0), destination)
        block(graph, source, edge(0, 1))
        routes = candidate_routes(graph, source, destination)
        self.assertEqual([len(route) - 1 for route in routes], [2, 4])
        self.assertEqual(routes[0], (source, edge(0, 2), destination))
        self.assertEqual((routes[1][1], routes[1][3]), (edge(0, 0), edge(0, 1)))
        for mode in DISJOINTNESS:
            self.check(graph, candidate_routes(graph, source, destination, disjointness=mode),
                       source, destination, mode)

    def test_direct_routes_are_preferred_over_longer_ones(self):
        source, destination = server(0, 0), server(0, 1)
        block(self.graph, edge(0, 0), destination)
        routes = candidate_routes(self.graph, source, destination)
        self.assertEqual(routes, ((source, edge(0, 1), destination),))

    def test_larger_bottleneck_is_preferred(self):
        graph = build_fat_tree(6)
        source, destination = server(0, 0), server(0, 1)
        graph[source][edge(0, 0)]["residual_mbps"] = 100
        graph[edge(0, 1)][destination]["residual_mbps"] = 400
        routes = candidate_routes(graph, source, destination)
        self.assertEqual([route[1] for route in routes], [edge(0, 2), edge(0, 1), edge(0, 0)])
        self.assertEqual(candidate_routes(graph, source, destination, cap=1),
                         ((source, edge(0, 2), destination),))

        graph = build_fat_tree(4)
        source, destination = server(0, 0), server(1, 0)
        graph[aggregation(0, 0)][core(0, 0)]["residual_mbps"] = 300
        graph[edge(0, 0)][aggregation(0, 0)]["residual_mbps"] = 200
        first = candidate_routes(graph, source, destination, cap=1)[0]
        self.assertEqual(first[2], aggregation(0, 1))
        routes = candidate_routes(graph, source, destination, disjointness="switch")
        self.assertEqual(routes[1][2:4], (aggregation(0, 0), core(0, 1)))

    def test_minimum_residual(self):
        source, destination = server(0, 0), server(2, 0)
        self.graph[source][edge(0, 0)]["residual_mbps"] = 250
        self.assertEqual(len(candidate_routes(self.graph, source, destination)), 2)
        routes = candidate_routes(self.graph, source, destination, min_residual_mbps=250)
        self.assertEqual(len(routes), 1)
        self.check(self.graph, routes, source, destination, floor=250)
        self.assertEqual(candidate_routes(self.graph, source, destination,
                                          min_residual_mbps=1000), ())

    def test_removed_link_is_avoided(self):
        source, destination = server(0, 0), server(0, 1)
        self.graph.remove_edge(source, edge(0, 0))
        self.assertEqual(candidate_routes(self.graph, source, destination),
                         ((source, edge(0, 1), destination),))

    def test_deterministic(self):
        for name, (source, destination) in PAIRS.items():
            for mode in DISJOINTNESS:
                with self.subTest(pair=name, mode=mode):
                    first = candidate_search(self.graph, source, destination,
                                             disjointness=mode, tie_break=3)
                    again = candidate_search(build_fat_tree(4), source, destination,
                                             disjointness=mode, tie_break=3)
                    self.assertEqual(first, again)

    def test_tie_break_rotates_equal_alternatives(self):
        graph = build_fat_tree(6)
        source, destination = server(0, 0), server(0, 1)
        for tie_break, index in ((0, 0), (1, 1), (2, 2), (3, 0), (-1, 2)):
            with self.subTest(tie_break=tie_break):
                self.assertEqual(candidate_routes(graph, source, destination, cap=1,
                                                  tie_break=tie_break),
                                 ((source, edge(0, index), destination),))

        source, destination = server(0, 0), server(4, 2)
        found = set()
        for tie_break in range(3):
            for mode in DISJOINTNESS:
                routes = candidate_routes(graph, source, destination, disjointness=mode,
                                          tie_break=tie_break)
                self.assertEqual(len(routes), 3)
                self.check(graph, routes, source, destination, mode)
                self.assertEqual(routes[0][1:4], (edge(0, tie_break),
                                                  aggregation(0, tie_break),
                                                  core(tie_break, tie_break)))
            found.add(frozenset(routes))
        self.assertEqual(len(found), 3)

    def test_routes_of_one_call_spread_over_aggregations(self):
        graph = build_fat_tree(6)
        routes = candidate_routes(graph, server(0, 0), server(1, 0))
        self.assertEqual({route[2][2] for route in routes}, {0, 1, 2})

    def test_search_budget(self):
        source, destination = server(0, 0), server(2, 1)
        full = candidate_search(self.graph, source, destination)
        self.assertIsInstance(full, Search)
        self.assertEqual((len(full.routes), full.examined, full.exhausted_budget),
                         (2, 4, False))
        self.assertEqual(full.routes, candidate_routes(self.graph, source, destination))

        tiny = candidate_search(self.graph, source, destination, search_budget=1)
        self.assertEqual((len(tiny.routes), tiny.examined, tiny.exhausted_budget),
                         (1, 1, True))
        self.assertEqual(tiny.routes, full.routes[:1])

        enough = candidate_search(self.graph, source, destination, search_budget=4)
        self.assertEqual(enough, full)

        same_pod = candidate_search(self.graph, server(0, 0), server(0, 1), search_budget=1)
        self.assertEqual((len(same_pod.routes), same_pod.exhausted_budget), (1, True))
        capped = candidate_search(self.graph, server(0, 0), server(0, 1), cap=1)
        self.assertEqual((len(capped.routes), capped.exhausted_budget), (1, False))

    def test_budget_stops_a_fruitless_search(self):
        source, destination = server(0, 0), server(2, 1)
        for index in range(2):
            for peer in range(2):
                block(self.graph, edge(0, index), aggregation(0, peer))
        unlimited = candidate_search(self.graph, source, destination)
        self.assertEqual((unlimited.routes, unlimited.examined, unlimited.exhausted_budget),
                         ((), 8, False))
        limited = candidate_search(self.graph, source, destination, search_budget=3)
        self.assertEqual((limited.routes, limited.examined, limited.exhausted_budget),
                         ((), 3, True))

    def test_invalid_arguments(self):
        source, destination = server(0, 0), server(1, 0)
        cases = {
            "same endpoints": ((source, source), {}, "distinct"),
            "switch endpoint": ((edge(0, 0), destination), {}, "source"),
            "unknown server": ((source, server(9, 0)), {}, "destination"),
            "not a node": ((source, "server"), {}, "destination"),
            "disjointness": ((source, destination), {"disjointness": "node"}, "disjointness"),
            "zero cap": ((source, destination), {"cap": 0}, "cap"),
            "fractional cap": ((source, destination), {"cap": 1.5}, "cap"),
            "boolean cap": ((source, destination), {"cap": True}, "cap"),
            "zero budget": ((source, destination), {"search_budget": 0}, "search_budget"),
            "text budget": ((source, destination), {"search_budget": "3"}, "search_budget"),
            "tie break": ((source, destination), {"tie_break": 0.5}, "tie_break"),
            "negative residual": ((source, destination), {"min_residual_mbps": -1},
                                  "min_residual_mbps"),
        }
        for name, (endpoints, options, message) in cases.items():
            with self.subTest(name):
                with self.assertRaisesRegex(ValueError, message):
                    candidate_routes(self.graph, *endpoints, **options)
        with self.assertRaisesRegex(ValueError, "degree"):
            candidate_routes(nx.Graph(), source, destination)

    def test_graph_is_not_modified(self):
        before = {link_key(left, right): dict(data)
                  for left, right, data in self.graph.edges(data=True)}
        candidate_routes(self.graph, server(0, 0), server(1, 0))
        candidate_routes(self.graph, server(0, 0), server(0, 1), disjointness="switch")
        after = {link_key(left, right): dict(data)
                 for left, right, data in self.graph.edges(data=True)}
        self.assertEqual(before, after)


class LargeTopologyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = build_fat_tree(24)

    def test_degree_24_is_fast(self):
        pairs = {"different pods": (server(0, 0), server(17, 100), 6),
                 "same pod": (server(5, 3), server(5, 140), 2)}
        for name, (source, destination, links) in pairs.items():
            for mode in DISJOINTNESS:
                with self.subTest(pair=name, mode=mode):
                    started = time.perf_counter()
                    found = candidate_search(self.graph, source, destination,
                                             disjointness=mode, tie_break=7)
                    elapsed = time.perf_counter() - started
                    self.assertLess(elapsed, 1.0)
                    self.assertEqual(len(found.routes), 12)
                    self.assertFalse(found.exhausted_budget)
                    self.assertLessEqual(found.examined, 12 * 12)
                    self.assertEqual({len(route) - 1 for route in found.routes}, {links})
                    self.assertTrue(are_disjoint(found.routes, mode))
                    self.assertTrue(all(is_canonical(self.graph, route)
                                        for route in found.routes))

    def test_blocked_fabric_stays_fast(self):
        graph = build_fat_tree(24)
        source, destination = server(0, 0), server(1, 0)
        for index in range(12):
            for peer in range(12):
                block(graph, edge(0, index), aggregation(0, peer))
        started = time.perf_counter()
        found = candidate_search(graph, source, destination)
        elapsed = time.perf_counter() - started
        self.assertEqual((found.routes, found.examined), ((), 12**3))
        self.assertLess(elapsed, 1.0)


if __name__ == "__main__":
    unittest.main()
