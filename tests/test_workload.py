from hashlib import sha256
from itertools import islice
import json
import math
from pathlib import Path
import tempfile
import time
import unittest

from pathfit.model import VirtualLink, VirtualRequest
from pathfit.workload import (WorkloadSettings, capacity_link_budget, generate, load_settings,
                              read_trace, server_count, summary, trace_digest, write_trace)

DEGREE = 4  # 16 servers


def settings(**changes):
    base = {"seed": 20261202, "link_budget": 200, "links_per_request": 2}
    base.update(changes)
    return load_settings(base)


def requests(degree=DEGREE, **changes):
    return list(generate(degree, settings(**changes)))


def unordered(link):
    return frozenset((link.source, link.destination))


class LinkBudgetTests(unittest.TestCase):
    def test_fixed_size_meets_the_budget_exactly(self):
        made = requests(link_budget=200, links_per_request=2)
        self.assertEqual([len(request.links) for request in made], [2] * 100)

    def test_fixed_size_shortens_the_last_request(self):
        made = requests(link_budget=10, links_per_request=3)
        self.assertEqual([len(request.links) for request in made], [3, 3, 3, 1])

    def test_ranged_size_meets_the_budget_exactly(self):
        for budget in (1, 2, 199, 200, 201):
            made = requests(link_budget=budget, links_per_request={"min": 1, "max": 3})
            sizes = [len(request.links) for request in made]
            self.assertEqual(sum(sizes), budget)
            self.assertTrue(all(1 <= size <= 3 for size in sizes))

    def test_ranged_size_uses_every_size(self):
        made = requests(link_budget=600, links_per_request={"min": 1, "max": 3})
        self.assertEqual({len(request.links) for request in made[:-1]}, {1, 2, 3})

    def test_budget_smaller_than_one_request(self):
        made = requests(link_budget=1, links_per_request=4)
        self.assertEqual([len(request.links) for request in made], [1])


class RequestShapeTests(unittest.TestCase):
    def test_ids_are_unique_and_stable(self):
        made = requests(links_per_request={"min": 1, "max": 3})
        self.assertEqual([request.request_id for request in made],
                         [f"r{index}" for index in range(len(made))])
        for index, request in enumerate(made):
            self.assertEqual([link.link_id for link in request.links],
                             [f"r{index}.l{position}" for position in range(len(request.links))])
        links = [link.link_id for request in made for link in request.links]
        self.assertEqual(len(set(links)), len(links))

    def test_types_match_the_model(self):
        request = requests()[0]
        self.assertIsInstance(request, VirtualRequest)
        self.assertIsInstance(request.links, tuple)
        self.assertIsInstance(request.links[0], VirtualLink)
        self.assertIsInstance(request.links[0].demand_mbps, float)

    def test_endpoints_are_different_servers_of_the_degree(self):
        for mode in ("distinct_servers", "any_servers"):
            for request in requests(endpoints=mode, links_per_request={"min": 1, "max": 4}):
                for link in request.links:
                    self.assertNotEqual(link.source, link.destination)
                    for tier, pod, index in (link.source, link.destination):
                        self.assertEqual(tier, "server")
                        self.assertIn(pod, range(DEGREE))
                        self.assertIn(index, range((DEGREE // 2) ** 2))

    def test_every_server_is_used(self):
        used = {node for request in requests(link_budget=2000) for link in request.links
                for node in (link.source, link.destination)}
        self.assertEqual(len(used), server_count(DEGREE))

    def test_pairs_within_a_request_are_distinct(self):
        made = requests(links_per_request=6, virtual_nodes=4, link_budget=600)
        for request in made:
            self.assertEqual(len({unordered(link) for link in request.links}), 6)
            self.assertEqual(len({node for link in request.links for node in unordered(link)}), 4)

    def test_distinct_servers_never_repeats_a_server(self):
        # Degree 2 has two servers, so one link must join exactly those two.
        made = requests(degree=2, links_per_request=1, virtual_nodes=2, link_budget=50)
        for request in made:
            self.assertEqual(unordered(request.links[0]), {("server", 0, 0), ("server", 1, 0)})
        for request in requests(links_per_request=3, virtual_nodes=3, link_budget=300):
            nodes = [node for link in request.links for node in (link.source, link.destination)]
            self.assertEqual(len(set(nodes)), 3)

    def test_any_servers_may_share_a_server_between_unlinked_nodes(self):
        # Two links among three virtual nodes: the two unlinked nodes may share a server.
        made = requests(degree=2, endpoints="any_servers", links_per_request=1,
                        virtual_nodes=2, link_budget=20)
        self.assertEqual(len(made), 20)
        shared = 0
        for request in requests(endpoints="any_servers", links_per_request=2, link_budget=4000):
            nodes = {node for link in request.links for node in (link.source, link.destination)}
            shared += len(nodes) < 3
        self.assertGreater(shared, 0)

    def test_default_node_count_is_links_plus_one(self):
        # Three links among four virtual nodes touch three of them (a triangle) or all four.
        sizes = {len({node for link in request.links for node in unordered(link)})
                 for request in requests(links_per_request=3, link_budget=3000)}
        self.assertEqual(sizes, {3, 4})

    def test_demands_are_integers_in_range(self):
        made = requests(demand_mbps={"distribution": "uniform_integer", "min": 3, "max": 6},
                        link_budget=2000)
        demands = {link.demand_mbps for request in made for link in request.links}
        self.assertEqual(demands, {3.0, 4.0, 5.0, 6.0})

    def test_real_and_constant_demands(self):
        made = requests(demand_mbps={"distribution": "uniform", "min": 0.5, "max": 2.5})
        demands = [link.demand_mbps for request in made for link in request.links]
        self.assertTrue(all(0.5 <= demand <= 2.5 for demand in demands))
        self.assertTrue(any(not demand.is_integer() for demand in demands))
        made = requests(demand_mbps={"distribution": "constant", "value": 7})
        self.assertEqual({link.demand_mbps for request in made for link in request.links}, {7.0})

    def test_arrivals_do_not_go_back_and_departures_follow(self):
        made = requests(links_per_request=1, link_budget=3000)
        arrivals = [request.arrival for request in made]
        self.assertEqual(arrivals, sorted(arrivals))
        self.assertGreater(arrivals[0], 0)
        self.assertTrue(all(request.departure > request.arrival for request in made))

    def test_constant_times(self):
        made = requests(interarrival={"distribution": "constant", "value": 2},
                        holding={"distribution": "constant", "value": 5}, link_budget=6)
        self.assertEqual([(request.arrival, request.departure) for request in made],
                         [(2.0, 7.0), (4.0, 9.0), (6.0, 11.0)])

    def test_uniform_holding_stays_in_range(self):
        made = requests(holding={"distribution": "uniform", "min": 0, "max": 4})
        self.assertTrue(all(0 < request.departure - request.arrival <= 4.000001 for request in made))

    def test_holding_that_cannot_be_resolved_is_an_error(self):
        chosen = settings(interarrival={"distribution": "constant", "value": 1e300},
                          holding={"distribution": "constant", "value": 1})
        with self.assertRaisesRegex(ValueError, r"workload\.holding"):
            list(generate(DEGREE, chosen))


class DeterminismTests(unittest.TestCase):
    def test_two_runs_are_equal(self):
        self.assertEqual(requests(links_per_request={"min": 1, "max": 3}),
                         requests(links_per_request={"min": 1, "max": 3}))

    def test_known_digest(self):
        # Pins the stream derivation and the draw order: a change here changes every trace.
        self.assertEqual(
            trace_digest(requests()),
            "e141b21d3a43696544b21501bf48f746caf4954ec40be60a71fb074b56113f07")

    def test_prefix_does_not_depend_on_what_is_consumed(self):
        whole = requests(link_budget=200)
        lazy = list(islice(generate(DEGREE, settings(link_budget=10**6)), 50))
        self.assertEqual(whole[:50], lazy)

    def test_generation_is_lazy(self):
        started = time.perf_counter()
        taken = list(islice(generate(48, settings(link_budget=10**9)), 10))
        self.assertLess(time.perf_counter() - started, 1.0)
        self.assertEqual(len(taken), 10)

    def test_demand_range_leaves_other_streams_unchanged(self):
        base = requests(links_per_request={"min": 1, "max": 3})
        other = requests(links_per_request={"min": 1, "max": 3},
                         demand_mbps={"distribution": "uniform", "min": 50, "max": 60})
        self.assertEqual(len(base), len(other))
        for left, right in zip(base, other):
            self.assertEqual((left.arrival, left.departure), (right.arrival, right.departure))
            self.assertEqual([(link.source, link.destination) for link in left.links],
                             [(link.source, link.destination) for link in right.links])
        self.assertNotEqual([link.demand_mbps for request in base for link in request.links],
                            [link.demand_mbps for request in other for link in request.links])

    def test_holding_leaves_arrivals_and_endpoints_unchanged(self):
        base = requests()
        other = requests(holding={"distribution": "uniform", "min": 1, "max": 2})
        for left, right in zip(base, other):
            self.assertEqual(left.arrival, right.arrival)
            self.assertEqual(left.links, right.links)
        self.assertNotEqual([request.departure for request in base],
                            [request.departure for request in other])

    def test_seed_changes_every_stream(self):
        base, other = requests(), requests(seed=7)
        self.assertNotEqual([request.arrival for request in base],
                            [request.arrival for request in other])
        self.assertNotEqual([request.departure - request.arrival for request in base],
                            [request.departure - request.arrival for request in other])
        self.assertNotEqual([unordered(link) for request in base for link in request.links],
                            [unordered(link) for request in other for link in request.links])
        self.assertNotEqual([link.demand_mbps for request in base for link in request.links],
                            [link.demand_mbps for request in other for link in request.links])

    def test_empirical_means_match_the_settings(self):
        made = requests(link_budget=8000, links_per_request={"min": 1, "max": 3},
                        interarrival={"distribution": "exponential", "mean": 2},
                        holding={"distribution": "exponential", "mean": 10})
        count = len(made)
        self.assertGreater(count, 3500)
        self.assertAlmostEqual(made[-1].arrival / count, 2, delta=0.2)
        self.assertAlmostEqual(sum(r.departure - r.arrival for r in made) / count, 10, delta=1.0)
        self.assertAlmostEqual(8000 / count, 2, delta=0.1)
        demands = [link.demand_mbps for request in made for link in request.links]
        self.assertAlmostEqual(sum(demands) / len(demands), 5.5, delta=0.2)


class SettingsTests(unittest.TestCase):
    def test_defaults(self):
        chosen = load_settings({"seed": 1, "link_budget": 5})
        self.assertIsInstance(chosen, WorkloadSettings)
        self.assertEqual((chosen.links_min, chosen.links_max), (2, 2))
        self.assertEqual((chosen.endpoints, chosen.time_unit, chosen.virtual_nodes),
                         ("distinct_servers", "time units", None))
        self.assertEqual((chosen.demand.mean, chosen.interarrival.mean, chosen.holding.mean),
                         (5.5, 1.0, 10.0))
        with self.assertRaises(Exception):
            chosen.seed = 2

    def test_invalid_settings_name_the_field(self):
        uniform = {"distribution": "uniform", "min": 1, "max": 2}
        cases = [
            ("seed", {"seed": "x"}), ("seed", {"seed": 1.5}), ("seed", {"seed": True}),
            ("link_budget", {"link_budget": 0}), ("link_budget", {"link_budget": 2.0}),
            ("link_budget", {"link_budget": True}),
            ("links_per_request", {"links_per_request": 0}),
            ("links_per_request", {"links_per_request": 1.5}),
            ("links_per_request", {"links_per_request": [1, 2]}),
            ("links_per_request.min", {"links_per_request": {"min": 0, "max": 2}}),
            ("links_per_request.max", {"links_per_request": {"min": 3, "max": 1}}),
            ("links_per_request.max", {"links_per_request": {"min": 1}}),
            ("links_per_request.mean", {"links_per_request": {"min": 1, "max": 2, "mean": 1}}),
            ("virtual_nodes", {"virtual_nodes": 1}), ("virtual_nodes", {"virtual_nodes": "3"}),
            ("virtual_nodes", {"virtual_nodes": 3, "links_per_request": 4}),
            ("virtual_nodes", {"virtual_nodes": 3, "links_per_request": {"min": 1, "max": 4}}),
            ("endpoints", {"endpoints": "anywhere"}), ("endpoints", {"endpoints": 3}),
            ("demand_mbps", {"demand_mbps": 5}),
            ("demand_mbps.distribution", {"demand_mbps": {"min": 1, "max": 2}}),
            ("demand_mbps.distribution", {"demand_mbps": {"distribution": "exponential", "mean": 1}}),
            ("demand_mbps.min", {"demand_mbps": {"distribution": "uniform_integer", "min": 0, "max": 2}}),
            ("demand_mbps.min", {"demand_mbps": {"distribution": "uniform_integer", "min": 1.5, "max": 2}}),
            ("demand_mbps.max", {"demand_mbps": {"distribution": "uniform_integer", "min": 5, "max": 2}}),
            ("demand_mbps.max", {"demand_mbps": {"distribution": "uniform_integer", "min": 5}}),
            ("demand_mbps.min", {"demand_mbps": {"distribution": "uniform", "min": 0, "max": 2}}),
            ("demand_mbps.max", {"demand_mbps": {"distribution": "uniform", "min": 3, "max": 2}}),
            ("demand_mbps.max", {"demand_mbps": {"distribution": "uniform", "min": 1, "max": math.inf}}),
            ("demand_mbps.min", {"demand_mbps": {"distribution": "uniform", "min": math.nan, "max": 2}}),
            ("demand_mbps.value", {"demand_mbps": {"distribution": "constant", "value": 0}}),
            ("demand_mbps.value", {"demand_mbps": {"distribution": "constant", "value": "5"}}),
            ("demand_mbps.mean", {"demand_mbps": {"distribution": "constant", "value": 1, "mean": 1}}),
            ("interarrival", {"interarrival": 1}),
            ("interarrival.distribution", {"interarrival": uniform}),
            ("interarrival.mean", {"interarrival": {"distribution": "exponential", "mean": 0}}),
            ("interarrival.mean", {"interarrival": {"distribution": "exponential"}}),
            ("interarrival.mean", {"interarrival": {"distribution": "exponential", "mean": True}}),
            ("interarrival.value", {"interarrival": {"distribution": "constant", "value": -1}}),
            ("holding.distribution", {"holding": {"distribution": "uniform_integer", "min": 1, "max": 2}}),
            ("holding.mean", {"holding": {"distribution": "exponential", "mean": -2}}),
            ("holding.value", {"holding": {"distribution": "constant", "value": 0}}),
            ("holding.min", {"holding": {"distribution": "uniform", "min": -1, "max": 2}}),
            ("holding.max", {"holding": {"distribution": "uniform", "min": 0, "max": 0}}),
            ("holding.max", {"holding": {"distribution": "uniform", "min": 3, "max": 2}}),
            ("holding.rate", {"holding": {"distribution": "exponential", "mean": 1, "rate": 1}}),
            ("time_unit", {"time_unit": 5}), ("time_unit", {"time_unit": " "}),
            ("burst", {"burst": 1}),
        ]
        for field, change in cases:
            with self.subTest(field=field, change=change):
                with self.assertRaises(ValueError) as caught:
                    settings(**change)
                self.assertRegex(str(caught.exception), rf"workload\.{field}\b")

    def test_required_settings(self):
        for field in ("seed", "link_budget"):
            mapping = {"seed": 1, "link_budget": 5}
            del mapping[field]
            with self.assertRaisesRegex(ValueError, rf"workload\.{field} is required"):
                load_settings(mapping)
        with self.assertRaisesRegex(ValueError, "workload must be a mapping"):
            load_settings(["seed"])

    def test_degree_must_hold_the_virtual_nodes(self):
        with self.assertRaisesRegex(ValueError, r"workload\.virtual_nodes"):
            generate(2, settings(virtual_nodes=3))
        with self.assertRaisesRegex(ValueError, r"workload\.links_per_request"):
            generate(2, settings(links_per_request=2))
        for degree in (0, 3, 4.0, "4"):
            with self.assertRaisesRegex(ValueError, "degree"):
                generate(degree, settings())


class SummaryTests(unittest.TestCase):
    def test_capacity_budgets_of_degree_24_and_48(self):
        self.assertEqual(capacity_link_budget(24, 1000, 5.5), 7_540_364)
        self.assertEqual(capacity_link_budget(24, 1000, 55), 754_036)
        self.assertEqual(capacity_link_budget(48, 1000, 5.5), 120_645_818)
        self.assertEqual(capacity_link_budget(48, 1000, 55), 12_064_582)
        with self.assertRaises(ValueError):
            capacity_link_budget(24, 1000, 0)

    def test_summary_of_a_fixed_size(self):
        facts = summary(settings(link_budget=201, time_unit="seconds"), 24)
        self.assertEqual(facts["link_budget"], 201)
        self.assertEqual(facts["expected_requests"], 101)
        self.assertEqual(facts["expected_requests"], len(requests(link_budget=201)))
        self.assertEqual(facts["mean_demand_mbps"], 5.5)
        self.assertEqual(facts["offered_load_mbps"], 5.5 * 2 * 10 / 1)
        self.assertEqual((facts["time_unit"], facts["seed"], facts["servers"]),
                         ("seconds", 20261202, 3456))
        self.assertNotIn("capacity_link_budget", facts)
        self.assertEqual(json.loads(json.dumps(facts)), facts)

    def test_summary_of_a_range_with_capacity(self):
        chosen = settings(links_per_request={"min": 1, "max": 3},
                          interarrival={"distribution": "constant", "value": 4},
                          holding={"distribution": "uniform", "min": 2, "max": 6})
        facts = summary(chosen, 24, access_link_mbps=1000)
        self.assertEqual(facts["expected_requests"], 100.0)
        self.assertEqual(facts["offered_load_mbps"], 5.5 * 2 * 4 / 4)
        self.assertEqual(facts["capacity_link_budget"], 7_540_364)


class TraceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "trace.jsonl"

    def good(self, **changes):
        record = {"request_id": "r0", "arrival": 1.0, "departure": 2.0,
                  "links": [{"link_id": "r0.l0", "source": ["server", 0, 0],
                             "destination": ["server", 1, 0], "demand_mbps": 5}]}
        record.update(changes)
        return record

    def link(self, **changes):
        link = dict(self.good()["links"][0])
        link.update(changes)
        return link

    def read(self, *lines):
        text = "".join((line if isinstance(line, str) else json.dumps(line)) + "\n" for line in lines)
        self.path.write_text(text, encoding="utf-8")
        return list(read_trace(self.path))

    def test_round_trip(self):
        made = requests(links_per_request={"min": 1, "max": 3},
                        demand_mbps={"distribution": "uniform", "min": 0.1, "max": 9.7})
        digest = write_trace(self.path, iter(made))
        self.assertEqual(list(read_trace(self.path)), made)
        self.assertEqual(digest, trace_digest(iter(made)))
        self.assertEqual(len(self.path.read_bytes().splitlines()), len(made))
        self.assertEqual(digest, sha256(self.path.read_bytes()).hexdigest())

    def test_line_format(self):
        request = VirtualRequest("r0", 0.5, 2.0, (
            VirtualLink("r0.l0", ("server", 0, 1), ("server", 3, 2), 4.0),))
        write_trace(self.path, [request])
        self.assertEqual(
            self.path.read_text(encoding="utf-8"),
            '{"request_id":"r0","arrival":0.5,"departure":2.0,"links":[{"link_id":"r0.l0",'
            '"source":["server",0,1],"destination":["server",3,2],"demand_mbps":4.0}]}\n')

    def test_reading_is_lazy(self):
        self.path.write_text(json.dumps(self.good()) + "\nnot json\n", encoding="utf-8")
        stream = read_trace(self.path)
        self.assertEqual(next(stream).request_id, "r0")
        with self.assertRaisesRegex(ValueError, "trace line 2"):
            next(stream)

    def test_other_request_ids_are_accepted(self):
        read = self.read(self.good(request_id="a"), self.good(request_id="b"), self.good())
        self.assertEqual([request.request_id for request in read], ["a", "b", "r0"])
        self.assertEqual(read[0].links[0].source, ("server", 0, 0))
        self.assertIsInstance(read[0].links[0].demand_mbps, float)

    def test_writing_refuses_a_number_that_is_not_finite(self):
        request = VirtualRequest("r0", 0.5, math.inf, (
            VirtualLink("r0.l0", ("server", 0, 1), ("server", 3, 2), 4.0),))
        with self.assertRaises(ValueError):
            write_trace(self.path, [request])

    def test_validation_errors_name_the_line(self):
        good = self.good()
        missing = self.good()
        del missing["departure"]
        no_demand = self.link()
        del no_demand["demand_mbps"]
        cases = {
            "bad JSON": "{not json",
            "blank line": "",
            "not an object": [1, 2],
            "missing request field": missing,
            "missing link field": self.good(links=[no_demand]),
            "unknown field": self.good(colour="red"),
            "request_id type": self.good(request_id=5),
            "arrival type": self.good(arrival="1"),
            "arrival boolean": self.good(arrival=True),
            "arrival not finite": '{"request_id":"r1","arrival":NaN,"departure":2,"links":[]}',
            "departure not finite": json.dumps(good).replace("2.0", "Infinity"),
            "departure too large": json.dumps(good).replace("2.0", "1e999"),
            "departure equals arrival": self.good(departure=1.0),
            "departure before arrival": self.good(departure=0.5),
            "arrival goes back": self.good(request_id="r1", arrival=0.5),
            "duplicate request ID": self.good(),
            "duplicate other request ID": self.good(request_id="first"),
            "links type": self.good(links={}),
            "no links": self.good(links=[]),
            "link type": self.good(links=["r0.l0"]),
            "link_id type": self.good(links=[self.link(link_id=None)]),
            "duplicate link ID": self.good(links=[self.link(), self.link()]),
            "identical endpoints": self.good(links=[self.link(destination=["server", 0, 0])]),
            "node length": self.good(links=[self.link(source=["server", 0])]),
            "node type": self.good(links=[self.link(source=["server", 0, 1.5])]),
            "node not a list": self.good(links=[self.link(source="server")]),
            "demand type": self.good(links=[self.link(demand_mbps="5")]),
            "demand zero": self.good(links=[self.link(demand_mbps=0)]),
            "demand not finite": json.dumps(good).replace('"demand_mbps": 5', '"demand_mbps": NaN'),
        }
        first = self.good(request_id="first")
        for name, bad in cases.items():
            with self.subTest(name):
                with self.assertRaisesRegex(ValueError, r"^trace line 3: "):
                    self.read(first, good, bad)

    def test_out_of_order_generated_id_is_named(self):
        with self.assertRaisesRegex(ValueError, "trace line 2: request ID r0 is repeated"):
            self.read(self.good(request_id="r3"), self.good())


if __name__ == "__main__":
    unittest.main()
