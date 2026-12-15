import copy
import json
import random
import unittest

from pathfit.ledger import Ledger
from pathfit.methods.fbs import FullBackup
from pathfit.methods.sbs import SharedBackup
from pathfit.model import Placement, Rejection, VirtualLink, VirtualRequest
from pathfit.routing import Search, are_disjoint, route_links
from pathfit.topology import build_fat_tree, link_key


def server(pod, index):
    return ("server", pod, index)


def edge(pod, index):
    return ("edge", pod, index)


def aggregation(pod, index):
    return ("aggregation", pod, index)


def core(group, index):
    return ("core", group, index)


def across(source, first, group, member, last, destination):
    """The six-link route between two pods through one core switch."""
    return (source, edge(source[1], first), aggregation(source[1], group), core(group, member),
            aggregation(destination[1], group), edge(destination[1], last), destination)


def started(method, degree=4):
    """Bind a method to an unused Fat-Tree.

    With degree 4 the default route choice leaves nothing to share: all
    backups through a link belong to primaries with a common link. The tests
    of sharing under load therefore use degree 6.
    """
    graph = build_fat_tree(degree)
    ledger = Ledger(graph)
    method.start(graph, ledger)
    return method, graph, ledger


def admit(method, ledger, links, tie_break=0):
    """Do what the engine does for one arriving request."""
    request = VirtualRequest("request", 0.0, 1.0, tuple(links))
    ledger.begin()
    result = method.place_request(request, tie_break)
    if isinstance(result, Rejection):
        ledger.rollback()
    else:
        ledger.commit()
    return result


def admit_one(method, ledger, link, tie_break=0):
    result = admit(method, ledger, [link], tie_break)
    return result if isinstance(result, Rejection) else result[0]


def all_servers(degree):
    return [server(pod, host) for pod in range(degree) for host in range((degree // 2) ** 2)]


def dedicated_backup(placements):
    """Backup bandwidth per physical link if no backup were shared."""
    total = {}
    for placement in placements:
        for e in placement.paths[1]:
            total[e] = total.get(e, 0.0) + placement.link.demand_mbps
    return total


def ledger_view(graph, ledger):
    return {link_key(*pair): (ledger.reserved(pair), ledger.traffic(pair), ledger.residual(pair))
            for pair in graph.edges}


class Forced(SharedBackup):
    """Shared backup with the routes of each virtual link given by the test."""

    def __init__(self, routes, **options):
        super().__init__(**options)
        self.routes = routes

    def _search(self, link, tie_break):
        return Search(tuple(self.routes[link.link_id]), 0, False)


# Two virtual links between pods 0 and 1 whose backup routes use the same switches.
SOURCE_A, TARGET_A = server(0, 0), server(1, 0)
SOURCE_B, TARGET_B = server(0, 1), server(1, 1)
PRIMARY_A = across(SOURCE_A, 0, 0, 0, 0, TARGET_A)
BACKUP_A = across(SOURCE_A, 1, 1, 0, 1, TARGET_A)
BACKUP_B = across(SOURCE_B, 1, 1, 0, 1, TARGET_B)
PRIMARY_B_APART = across(SOURCE_B, 0, 1, 1, 0, TARGET_B)     # no link of PRIMARY_A
PRIMARY_B_TOGETHER = across(SOURCE_B, 0, 0, 1, 0, TARGET_B)  # two links of PRIMARY_A
SHARED = link_key(edge(0, 1), aggregation(0, 1))             # on both backup routes


def forced_pair(primary_b, demand_a=10.0, demand_b=10.0):
    method, graph, ledger = started(Forced({"a": (PRIMARY_A, BACKUP_A),
                                            "b": (primary_b, BACKUP_B)}))
    first = admit_one(method, ledger, VirtualLink("a", SOURCE_A, TARGET_A, demand_a))
    second = admit_one(method, ledger, VirtualLink("b", SOURCE_B, TARGET_B, demand_b))
    return method, graph, ledger, [first, second]


class FullBackupTests(unittest.TestCase):
    def setUp(self):
        self.method, self.graph, self.ledger = started(FullBackup())
        self.link = VirtualLink("v", server(0, 0), server(2, 1), 120.0)

    def test_holds_the_demand_on_two_disjoint_routes(self):
        placement = admit_one(self.method, self.ledger, self.link)
        self.assertIsInstance(placement, Placement)
        self.assertEqual(len(placement.routes), 2)
        self.assertTrue(are_disjoint(placement.routes, "link"))
        self.assertEqual(placement.paths, tuple(map(route_links, placement.routes)))
        self.assertEqual(placement.traffic_mbps, (120.0, 0.0))
        self.assertEqual(placement.reserved_mbps, (120.0, 120.0))
        self.assertEqual(placement.detail, {"roles": ["primary", "backup"]})
        primary, backup = placement.paths
        for physical in primary:
            self.assertEqual((self.ledger.reserved(physical), self.ledger.traffic(physical)),
                             (120.0, 120.0))
        for physical in backup:
            self.assertEqual((self.ledger.reserved(physical), self.ledger.traffic(physical)),
                             (120.0, 0.0))
        self.assertEqual(self.ledger.holds(), ("v",))

    def test_delivery_after_failures(self):
        placement = admit_one(self.method, self.ledger, self.link)
        primary, backup = placement.paths
        cases = {(): 120.0, (primary[2],): 120.0, (backup[0],): 120.0,
                 (primary[0], backup[-1]): 0.0}
        for failed, expected in cases.items():
            with self.subTest(failed=failed):
                self.assertEqual(self.method.delivered([placement], frozenset(failed)), [expected])

    def test_backup_capacity_is_consumed_until_the_access_links_are_full(self):
        for degree, demand in ((4, 250.0), (6, 400.0), (6, 500.0)):
            with self.subTest(degree=degree, demand=demand):
                method, graph, ledger = started(FullBackup(), degree)
                source, destination = server(0, 0), server(1, 0)
                access = [graph[source][neighbor]["capacity_mbps"] for neighbor in graph[source]]
                # Each admitted link takes the demand on two access links of the server.
                expected = int(sum(access) // (2 * demand))
                placements = []
                while True:
                    result = admit_one(method, ledger, VirtualLink(f"v{len(placements)}", source,
                                                                   destination, demand),
                                       tie_break=len(placements))
                    if isinstance(result, Rejection):
                        break
                    placements.append(result)
                self.assertEqual(len(placements), expected)
                self.assertEqual(result, Rejection("insufficient_capacity", f"v{expected}"))
                for neighbor in graph[source]:
                    self.assertLess(ledger.residual((source, neighbor)), demand * 2)
                traffic = sum(ledger.traffic((source, neighbor)) for neighbor in graph[source])
                self.assertEqual(traffic, expected * demand)
                for placement in placements:
                    method.remove(placement)
                ledger.assert_idle()

    def test_removal_returns_the_ledger_to_idle(self):
        placement = admit_one(self.method, self.ledger, self.link)
        self.method.remove(placement)
        self.ledger.assert_idle()

    def test_same_inputs_give_the_same_placements(self):
        links = [VirtualLink(f"v{index}", server(index % 4, index % 3), server((index + 1) % 4, 2),
                             75.0 + index) for index in range(12)]
        runs = []
        for _ in range(2):
            method, _, ledger = started(FullBackup())
            runs.append([admit_one(method, ledger, link, tie_break=index)
                         for index, link in enumerate(links)])
        self.assertEqual(runs[0], runs[1])
        self.assertTrue(all(isinstance(result, Placement) for result in runs[0]))

    def test_tie_break_rotates_the_routes(self):
        first = admit_one(self.method, self.ledger, self.link, tie_break=0)
        method, _, ledger = started(FullBackup())
        second = admit_one(method, ledger, self.link, tie_break=1)
        self.assertNotEqual(first.routes, second.routes)

    def test_rejection_reasons(self):
        self.ledger.adjust((server(0, 0), edge(0, 0)), 900.0)
        self.assertEqual(admit_one(self.method, self.ledger, self.link),
                         Rejection("insufficient_capacity", "v"))
        method, _, ledger = started(FullBackup(search_budget=1))
        self.assertEqual(admit_one(method, ledger, self.link),
                         Rejection("search_budget_exhausted", "v"))
        ledger.assert_idle()

    def test_rejected_request_leaves_no_trace(self):
        before = ledger_view(self.graph, self.ledger)
        links = [VirtualLink("first", server(0, 0), server(1, 0), 300.0),
                 VirtualLink("second", server(0, 0), server(1, 0), 900.0)]
        self.assertEqual(admit(self.method, self.ledger, links),
                         Rejection("insufficient_capacity", "second"))
        self.assertEqual(ledger_view(self.graph, self.ledger), before)
        self.ledger.assert_idle()
        self.assertIsInstance(admit(self.method, self.ledger, links[:1]), list)


class SharedBackupCase(unittest.TestCase):
    def check_consistent(self, method, graph, ledger, placements):
        """Compare tables and ledger with values recomputed from the placements."""
        table, working = {}, {}
        for placement in placements:
            primary, backup = placement.paths
            demand = placement.link.demand_mbps
            for physical in primary:
                working[physical] = working.get(physical, 0.0) + demand
            for e in backup:
                row = table.setdefault(e, {})
                for f in primary:
                    row[f] = row.get(f, 0.0) + demand
        self.assertEqual(method._table, table)
        self.assertEqual(method._backup, {e: max(row.values()) for e, row in table.items()})
        for pair in graph.edges:
            physical = link_key(*pair)
            load = working.get(physical, 0.0)
            self.assertEqual(ledger.traffic(physical), load, physical)
            self.assertEqual(ledger.reserved(physical), load + method.backup_mbps(physical),
                             physical)
        self.assertEqual(set(ledger.holds()), {p.link.link_id for p in placements})


class SharedBackupSharingTests(SharedBackupCase):
    def test_placement_fields(self):
        method, graph, ledger = started(SharedBackup())
        placement = admit_one(method, ledger, VirtualLink("v", server(0, 0), server(2, 1), 40.0))
        self.assertTrue(are_disjoint(placement.routes, "link"))
        self.assertEqual(placement.paths, tuple(map(route_links, placement.routes)))
        self.assertEqual(placement.traffic_mbps, (40.0, 0.0))
        self.assertEqual(placement.reserved_mbps, (40.0, 0.0))
        self.assertEqual(placement.detail, {"roles": ["primary", "backup"],
                                            "shared_backup": True})
        primary, backup = placement.paths
        for physical in primary:
            self.assertEqual((ledger.reserved(physical), ledger.traffic(physical)), (40.0, 40.0))
        for physical in backup:
            self.assertEqual((ledger.reserved(physical), ledger.traffic(physical)), (40.0, 0.0))
        self.check_consistent(method, graph, ledger, [placement])

    def test_primaries_without_a_common_link_share_the_backup(self):
        method, graph, ledger, placements = forced_pair(PRIMARY_B_APART)
        self.assertIn(SHARED, placements[0].paths[1])
        self.assertIn(SHARED, placements[1].paths[1])
        self.assertTrue(set(placements[0].paths[0]).isdisjoint(placements[1].paths[0]))
        self.assertEqual(ledger.reserved(SHARED), 10.0)
        self.assertEqual(ledger.traffic(SHARED), 0.0)
        self.assertEqual(method.backup_mbps(SHARED), 10.0)
        self.check_consistent(method, graph, ledger, placements)

    def test_primaries_with_a_common_link_add_up(self):
        method, graph, ledger, placements = forced_pair(PRIMARY_B_TOGETHER)
        self.assertFalse(set(placements[0].paths[0]).isdisjoint(placements[1].paths[0]))
        self.assertEqual(ledger.reserved(SHARED), 20.0)
        self.assertEqual(ledger.traffic(SHARED), 0.0)
        self.check_consistent(method, graph, ledger, placements)

    def test_removal_shrinks_the_backup_and_ends_idle(self):
        method, graph, ledger, placements = forced_pair(PRIMARY_B_TOGETHER, 10.0, 30.0)
        self.assertEqual(ledger.reserved(SHARED), 40.0)
        method.remove(placements[1])
        self.assertEqual(ledger.reserved(SHARED), 10.0)
        self.check_consistent(method, graph, ledger, placements[:1])
        method.remove(placements[0])
        self.assertEqual((method._table, method._backup), ({}, {}))
        ledger.assert_idle()

    def test_sharing_admits_a_backup_that_a_dedicated_one_could_not(self):
        method, graph, ledger, _ = forced_pair(PRIMARY_B_APART, 600.0, 600.0)
        self.assertEqual(ledger.reserved((edge(0, 1), SOURCE_A)), 600.0)
        self.assertEqual(ledger.reserved(SHARED), 600.0)
        method.routes["c"] = (across(SOURCE_A, 0, 0, 0, 0, TARGET_A), BACKUP_A)
        # A third link whose primary shares links with the first needs 300 more.
        third = admit_one(method, ledger, VirtualLink("c", SOURCE_A, TARGET_A, 300.0))
        self.assertIsInstance(third, Placement)
        self.assertEqual(ledger.reserved(SHARED), 900.0)

    def test_insufficient_capacity_and_retry(self):
        routes = {"a": (PRIMARY_A, BACKUP_A), "b": (PRIMARY_A, BACKUP_A)}
        method, graph, ledger = started(Forced(routes))
        admit_one(method, ledger, VirtualLink("a", SOURCE_A, TARGET_A, 600.0))
        before = ledger_view(graph, ledger), copy.deepcopy(method._table)
        self.assertEqual(admit_one(method, ledger, VirtualLink("b", SOURCE_A, TARGET_A, 500.0)),
                         Rejection("insufficient_capacity", "b"))
        self.assertEqual((ledger_view(graph, ledger), method._table), before)

    def test_another_attempt_can_fit(self):
        class Rotating(SharedBackup):
            def _search(self, link, tie_break):
                return Search((PRIMARY_A if tie_break % 2 == 0 else other, BACKUP_A), 0, False)

        other = across(SOURCE_A, 0, 1, 1, 0, TARGET_A)
        link = VirtualLink("late", SOURCE_A, TARGET_A, 600.0)
        results = []
        for attempts in (1, 2):
            method, graph, ledger = started(Rotating(attempts=attempts))
            ledger.adjust(route_links(PRIMARY_A)[1], 1800.0)   # the first primary cannot fit
            results.append(admit_one(method, ledger, link))
        self.assertEqual(results[0], Rejection("insufficient_capacity", "late"))
        self.assertIsInstance(results[1], Placement)
        self.assertEqual(results[1].routes[0], other)
        with self.assertRaises(ValueError):
            SharedBackup(attempts=0)

    def test_rejection_reasons(self):
        link = VirtualLink("v", server(0, 0), server(2, 1), 50.0)
        method, _, ledger = started(SharedBackup())
        ledger.adjust((server(0, 0), edge(0, 0)), 1000.0)
        self.assertEqual(admit_one(method, ledger, link), Rejection("fewer_than_two_paths", "v"))
        method, _, ledger = started(SharedBackup(search_budget=1))
        self.assertEqual(admit_one(method, ledger, link),
                         Rejection("search_budget_exhausted", "v"))
        ledger.assert_idle()

    def test_same_inputs_give_the_same_placements(self):
        links = [VirtualLink(f"v{index}", server(index % 4, index % 3), server((index + 1) % 4, 2),
                             75.0 + index) for index in range(12)]
        runs = []
        for _ in range(2):
            method, _, ledger = started(SharedBackup())
            results = [admit_one(method, ledger, link, tie_break=index)
                       for index, link in enumerate(links)]
            runs.append((results, method.state()))
        self.assertEqual(runs[0], runs[1])
        self.assertTrue(all(isinstance(result, Placement) for result in runs[0][0]))


class SharedBackupSequenceTests(SharedBackupCase):
    def random_links(self, generator, name, count, low, high, degree=4):
        links = []
        for index in range(count):
            source, destination = generator.sample(all_servers(degree), 2)
            links.append(VirtualLink(f"{name}.{index}", source, destination,
                                     float(generator.randint(low, high))))
        return links

    def test_random_admissions_and_removals_stay_consistent(self):
        generator = random.Random(20240611)
        method, graph, ledger = started(SharedBackup(attempts=2), 6)
        active, admitted, rejected, shared = [], 0, 0, False
        for step in range(400):
            if active and generator.random() < 0.42:
                for placement in active.pop(generator.randrange(len(active))):
                    method.remove(placement)
            else:
                links = self.random_links(generator, f"r{step}", generator.randint(1, 3),
                                          100, 900, degree=6)
                result = admit(method, ledger, links, tie_break=step)
                if isinstance(result, Rejection):
                    rejected += 1
                else:
                    admitted += 1
                    active.append(result)
            placements = [placement for group in active for placement in group]
            self.check_consistent(method, graph, ledger, placements)
            shared = shared or any(method.backup_mbps(e) < amount
                                   for e, amount in dedicated_backup(placements).items())
        self.assertGreater(admitted, 50)
        self.assertGreater(rejected, 10)
        self.assertTrue(shared)
        for group in active:
            for placement in group:
                method.remove(placement)
        self.assertEqual((method._table, method._backup), ({}, {}))
        ledger.assert_idle()

    def test_undo_and_rollback_restore_the_earlier_state(self):
        generator = random.Random(7)
        method, graph, ledger = started(SharedBackup())
        kept = [admit_one(method, ledger, link, tie_break=index)
                for index, link in enumerate(self.random_links(generator, "kept", 8, 20, 90))]
        before = (ledger_view(graph, ledger), ledger.state(), copy.deepcopy(method._table),
                  dict(method._backup))
        pair = self.random_links(generator, "pair", 2, 20, 90)
        ledger.begin()
        placements = [method.place(link, 3 + offset) for offset, link in enumerate(pair)]
        self.assertTrue(all(isinstance(placement, Placement) for placement in placements))
        self.assertNotEqual(method._table, before[2])
        method.undo(placements)
        ledger.rollback()
        self.assertEqual((ledger_view(graph, ledger), ledger.state(), method._table,
                          method._backup), before)
        self.check_consistent(method, graph, ledger, kept)

        # The next admission is the one a method that never saw the request makes.
        fresh, _, fresh_ledger = started(SharedBackup())
        for index, placement in enumerate(kept):
            admit_one(fresh, fresh_ledger, placement.link, tie_break=index)
        following = VirtualLink("next", server(0, 0), server(3, 1), 60.0)
        self.assertEqual(admit_one(method, ledger, following, 5),
                         admit_one(fresh, fresh_ledger, following, 5))
        self.assertEqual(method.state(), fresh.state())

    def test_rejected_request_leaves_no_trace(self):
        method, graph, ledger = started(SharedBackup())
        before = ledger_view(graph, ledger)
        links = [VirtualLink("first", server(0, 0), server(1, 0), 300.0),
                 VirtualLink("second", server(0, 0), server(1, 0), 800.0)]
        self.assertEqual(admit(method, ledger, links), Rejection("insufficient_capacity", "second"))
        self.assertEqual(ledger_view(graph, ledger), before)
        self.assertEqual((method._table, method._backup), ({}, {}))
        ledger.assert_idle()
        self.assertIsInstance(admit(method, ledger, links[:1]), list)

    def test_state_round_trip(self):
        generator = random.Random(11)
        method, graph, ledger = started(SharedBackup())
        placements = [admit_one(method, ledger, link, tie_break=index)
                      for index, link in enumerate(self.random_links(generator, "v", 25, 20, 90))]
        self.assertTrue(all(isinstance(placement, Placement) for placement in placements))
        saved = json.loads(json.dumps({"method": method.state(), "ledger": ledger.state()}))
        restored, other_graph, other_ledger = started(SharedBackup())
        other_ledger.load_state(saved["ledger"])
        restored.load_state(saved["method"])
        self.assertEqual((restored._table, restored._backup), (method._table, method._backup))
        self.check_consistent(restored, other_graph, other_ledger, placements)
        generator.shuffle(placements)
        while placements:
            restored.remove(placements.pop())
            self.check_consistent(restored, other_graph, other_ledger, placements)
        self.assertEqual((restored._table, restored._backup), ({}, {}))
        other_ledger.assert_idle()
        with self.assertRaises(ValueError):
            restored.load_state({"version": 2, "rows": []})


class SharedBackupDeliveryTests(SharedBackupCase):
    def test_no_failure_and_lost_backup(self):
        method, _, _, placements = forced_pair(PRIMARY_B_APART)
        self.assertEqual(method.delivered(placements, frozenset()), [10.0, 10.0])
        backup_only = frozenset({SHARED})
        self.assertEqual(method.delivered(placements, backup_only), [10.0, 10.0])
        both = frozenset({placements[0].paths[0][0], SHARED})
        self.assertEqual(method.delivered(placements, both), [0.0, 10.0])

    def test_every_single_failure_is_fully_protected(self):
        generator = random.Random(3)
        method, graph, ledger = started(SharedBackup(attempts=2), 6)
        servers = all_servers(6)
        cohort = []
        for index in range(500):
            source, destination = generator.sample(servers, 2)
            result = admit_one(method, ledger, VirtualLink(f"v{index}", source, destination,
                                                           float(generator.randint(40, 300))),
                               tie_break=index)
            if isinstance(result, Placement):
                cohort.append(result)
        self.assertGreater(len(cohort), 100)
        self.assertLess(len(cohort), 500)
        self.check_consistent(method, graph, ledger, cohort)
        dedicated = dedicated_backup(cohort)
        self.assertLess(sum(map(method.backup_mbps, dedicated)), 0.8 * sum(dedicated.values()))
        demands = [placement.link.demand_mbps for placement in cohort]
        switched = 0
        for pair in graph.edges:
            failed = frozenset({link_key(*pair)})
            rates = method.delivered(cohort, failed)
            switched += sum(not failed.isdisjoint(placement.paths[0]) for placement in cohort)
            for rate, demand in zip(rates, demands):
                self.assertAlmostEqual(rate, demand, places=7, msg=str(pair))
        self.assertGreater(switched, len(cohort))

    def test_two_failures_share_one_pool_by_max_min(self):
        for demands, expected in (((10.0, 10.0), [5.0, 5.0]), ((10.0, 4.0), [6.0, 4.0]),
                                  ((3.0, 12.0), [3.0, 9.0])):
            with self.subTest(demands=demands):
                method, _, _, placements = forced_pair(PRIMARY_B_APART, *demands)
                pool = method.backup_mbps(SHARED)
                self.assertEqual(pool, max(demands))
                failed = frozenset({placements[0].paths[0][2], placements[1].paths[0][2]})
                rates = method.delivered(placements, failed)
                self.assertEqual(rates, expected)
                self.assertLessEqual(sum(rates), pool)
                for rate, placement in zip(rates, placements):
                    self.assertTrue(failed.isdisjoint(placement.paths[1]))  # still connected
                    self.assertLessEqual(rate, placement.link.demand_mbps)
                self.assertLess(sum(rates), sum(demands))
                # Either failure alone is fully protected.
                for physical in failed:
                    self.assertEqual(method.delivered(placements, frozenset({physical})),
                                     list(demands))

    def test_no_pool_is_exceeded_under_many_failures(self):
        generator = random.Random(5)
        method, graph, ledger = started(SharedBackup(), 6)
        servers = all_servers(6)
        cohort = []
        for index in range(300):
            source, destination = generator.sample(servers, 2)
            result = admit_one(method, ledger, VirtualLink(f"v{index}", source, destination,
                                                           float(generator.randint(40, 300))),
                               tie_break=index)
            if isinstance(result, Placement):
                cohort.append(result)
        links = sorted(link_key(*pair) for pair in graph.edges)
        short = 0
        for _ in range(60):
            failed = frozenset(generator.sample(links, generator.randint(2, 12)))
            rates = method.delivered(cohort, failed)
            used = {}
            for rate, placement in zip(rates, cohort):
                primary, backup = placement.paths
                demand = placement.link.demand_mbps
                self.assertGreaterEqual(rate, 0.0)
                self.assertLessEqual(rate, demand)
                if failed.isdisjoint(primary):
                    self.assertEqual(rate, demand)
                elif not failed.isdisjoint(backup):
                    self.assertEqual(rate, 0.0)
                else:
                    short += rate < demand - 1e-6
                    for e in backup:
                        used[e] = used.get(e, 0.0) + rate
            for e, amount in used.items():
                self.assertLessEqual(amount, method.backup_mbps(e) + 1e-6)
        self.assertGreater(short, 0)


if __name__ == "__main__":
    unittest.main()
