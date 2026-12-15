import json
import random
import unittest

from pathfit.ledger import Ledger, LedgerError
from pathfit.topology import build_fat_tree, link_key


SERVER, EDGE, AGGREGATION, CORE = (("server", 0, 0), ("edge", 0, 0),
                                   ("aggregation", 0, 0), ("core", 0, 0))
ACCESS = (SERVER, EDGE)            # 1000 Mbps
FABRIC = (EDGE, AGGREGATION)       # 2000 Mbps
UPLINK = (AGGREGATION, CORE)       # 2000 Mbps
PATH = (ACCESS, FABRIC, UPLINK)


def residuals(graph):
    return {link_key(u, v): data["residual_mbps"] for u, v, data in graph.edges(data=True)}


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.graph = build_fat_tree(4)
        self.initial = residuals(self.graph)
        self.ledger = Ledger(self.graph)

    def snapshot(self):
        return (residuals(self.graph), self.ledger.holds(),
                {link: (self.ledger.reserved(link), self.ledger.traffic(link))
                 for link in self.initial})

    def assert_untouched(self, before, call, *arguments):
        with self.assertRaises(LedgerError) as raised:
            call(*arguments)
        self.assertEqual(self.snapshot(), before)
        return str(raised.exception)

    def test_hold_and_release_round_trip(self):
        self.ledger.hold("a", [(link, 600, 450) for link in PATH])
        self.assertEqual(self.ledger.holds(), ("a",))
        self.assertEqual(self.ledger.reserved(ACCESS), 600)
        self.assertEqual(self.ledger.traffic(ACCESS), 450)
        self.assertEqual(self.ledger.residual(ACCESS), 400)
        self.assertEqual(self.ledger.capacity(FABRIC), 2000)
        self.assertEqual(self.graph.edges[FABRIC]["residual_mbps"], 1400)
        self.ledger.release("a")
        self.assertEqual(residuals(self.graph), self.initial)
        self.assertEqual(self.ledger.holds(), ())
        self.ledger.assert_idle()

    def test_reverse_direction_is_the_same_link(self):
        self.ledger.hold("a", [((EDGE, SERVER), 300, 100)])
        self.assertEqual(self.ledger.reserved(ACCESS), 300)
        self.assertEqual(self.ledger.residual((EDGE, SERVER)), 700)
        self.ledger.adjust((EDGE, SERVER), 100, 50)
        self.assertEqual((self.ledger.reserved(ACCESS), self.ledger.traffic(ACCESS)), (400, 150))

    def test_entries_on_one_link_are_summed(self):
        self.ledger.hold("a", [(ACCESS, 300, 200), ((EDGE, SERVER), 300, 100)])
        self.assertEqual((self.ledger.reserved(ACCESS), self.ledger.traffic(ACCESS)), (600, 300))
        self.ledger.release("a")
        self.ledger.assert_idle()
        before = self.snapshot()
        self.assert_untouched(before, self.ledger.hold, "b",
                              [(ACCESS, 600, 0), ((EDGE, SERVER), 600, 0)])

    def test_unknown_link_is_named(self):
        missing = (SERVER, CORE)
        for call in (self.ledger.capacity, self.ledger.reserved, self.ledger.traffic,
                     self.ledger.residual, lambda link: self.ledger.adjust(link, 1),
                     lambda link: self.ledger.hold("a", [(link, 1, 0)]),
                     lambda link: self.ledger.bottleneck([link])):
            with self.assertRaises(LedgerError) as raised:
                call(missing)
            self.assertIn("core", str(raised.exception))
        self.ledger.assert_idle()

    def test_overcommit_raises_and_changes_nothing(self):
        self.ledger.hold("a", [(ACCESS, 700, 0)])
        before = self.snapshot()
        message = self.assert_untouched(before, self.ledger.adjust, ACCESS, 400)
        for part in ("server", "400", "300"):
            self.assertIn(part, message)
        self.assert_untouched(before, self.ledger.hold, "b", [(ACCESS, 301, 0)])

    def test_hold_failing_on_last_entry_changes_nothing(self):
        self.ledger.hold("a", [(UPLINK, 1500, 0)])
        before = self.snapshot()
        self.assert_untouched(before, self.ledger.hold, "b",
                              [(ACCESS, 600, 600), (FABRIC, 600, 600), (UPLINK, 600, 600)])
        self.ledger.begin()
        self.assert_untouched(before, self.ledger.hold, "b",
                              [(ACCESS, 600, 600), (FABRIC, 600, 600), (UPLINK, 600, 600)])
        self.ledger.rollback()
        self.assertEqual(self.snapshot(), before)

    def test_release_errors(self):
        self.ledger.hold("a", [(ACCESS, 100, 0)])
        before = self.snapshot()
        self.assert_untouched(before, self.ledger.release, "missing")
        self.ledger.release("a")
        self.assert_untouched(self.snapshot(), self.ledger.release, "a")

    def test_duplicate_key_raises(self):
        self.ledger.hold("a", [(ACCESS, 100, 0)])
        self.assert_untouched(self.snapshot(), self.ledger.hold, "a", [(FABRIC, 100, 0)])

    def test_traffic_above_reserved_raises(self):
        before = self.snapshot()
        self.assert_untouched(before, self.ledger.hold, "a", [(ACCESS, 100, 101)])
        self.assert_untouched(before, self.ledger.adjust, ACCESS, 100, 101)
        self.ledger.adjust(ACCESS, 100, 100)
        before = self.snapshot()
        self.assert_untouched(before, self.ledger.adjust, ACCESS, -1, 0)

    def test_values_below_zero_raise(self):
        before = self.snapshot()
        self.assert_untouched(before, self.ledger.adjust, ACCESS, -1)
        self.assert_untouched(before, self.ledger.adjust, ACCESS, 0, -1)
        self.assert_untouched(before, self.ledger.hold, "a", [(ACCESS, -1, 0)])

    def test_non_finite_input_raises(self):
        before = self.snapshot()
        for value in (float("nan"), float("inf"), float("-inf"), None, "many"):
            with self.subTest(value=value):
                self.assert_untouched(before, self.ledger.adjust, ACCESS, value)
                self.assert_untouched(before, self.ledger.adjust, ACCESS, 1, value)
                self.assert_untouched(before, self.ledger.hold, "a", [(ACCESS, value, 0)])
                self.assert_untouched(before, self.ledger.hold, "a",
                                      [(FABRIC, 1, 0), (ACCESS, 1, value)])

    def test_commit_keeps_changes(self):
        self.ledger.begin()
        self.ledger.hold("a", [(ACCESS, 250, 250)])
        self.ledger.adjust(FABRIC, 10)
        self.ledger.commit()
        self.assertEqual(self.ledger.holds(), ("a",))
        self.assertEqual(self.ledger.residual(ACCESS), 750)
        self.assertEqual(self.ledger.residual(FABRIC), 1990)
        with self.assertRaises(LedgerError):
            self.ledger.rollback()

    def test_rollback_undoes_hold_release_and_adjust(self):
        self.ledger.hold("first", [(ACCESS, 0.1, 0.05), (FABRIC, 300, 300)])
        self.ledger.hold("second", [(ACCESS, 0.2, 0.1)])
        self.ledger.hold("third", [(UPLINK, 5, 0)])
        self.ledger.adjust(UPLINK, 7.5, 2.5)
        before = self.snapshot()
        self.ledger.begin()
        self.ledger.release("first")
        self.ledger.hold("fourth", [(link, 123.4, 100) for link in PATH])
        self.ledger.adjust(UPLINK, -7.5, -2.5)
        self.ledger.adjust(ACCESS, 0.3)
        self.ledger.release("third")
        self.ledger.hold("first", [(ACCESS, 9, 9)])
        self.assertNotEqual(self.snapshot(), before)
        self.ledger.rollback()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.ledger.holds(), ("first", "second", "third"))
        for key in ("third", "first", "second"):
            self.ledger.release(key)
        self.ledger.adjust(UPLINK, -7.5, -2.5)
        self.ledger.assert_idle()

    def test_group_misuse_raises(self):
        for call in (self.ledger.commit, self.ledger.rollback):
            with self.assertRaises(LedgerError):
                call()
        self.ledger.begin()
        with self.assertRaises(LedgerError):
            self.ledger.begin()
        self.ledger.commit()
        with self.assertRaises(LedgerError):
            self.ledger.commit()

    def test_fill_exactly_to_capacity(self):
        for key in range(3):
            self.ledger.hold(key, [(ACCESS, 1000 / 3, 1000 / 3)])
        self.assertEqual(self.ledger.reserved(ACCESS), 1000)
        self.assertEqual(self.ledger.residual(ACCESS), 0)
        self.assertEqual(self.graph.edges[ACCESS]["residual_mbps"], 0)
        before = self.snapshot()
        self.assert_untouched(before, self.ledger.adjust, ACCESS, 1)
        self.assert_untouched(before, self.ledger.hold, "more", [(ACCESS, 1, 0)])
        for key in range(3):
            self.ledger.release(key)
        self.ledger.assert_idle()

    def test_many_small_float_holds_end_idle(self):
        generator = random.Random(7)
        keys = list(range(5000))
        for key in keys:
            amount = generator.uniform(0.001, 0.19)
            self.ledger.hold(key, [(ACCESS, amount, amount * generator.random()),
                                   (FABRIC, amount / 3, 0), ((AGGREGATION, EDGE), 0.1, 0.1)])
        self.assertGreater(self.ledger.reserved(ACCESS), 0)
        generator.shuffle(keys)
        for key in keys:
            self.ledger.release(key)
        self.ledger.assert_idle()
        self.assertEqual(residuals(self.graph), self.initial)
        self.assertEqual(self.ledger.reserved(FABRIC), 0)
        self.assertEqual(self.ledger.traffic(ACCESS), 0)

    def test_assert_idle_fails_while_in_use(self):
        self.ledger.hold("a", [(ACCESS, 1, 0)])
        with self.assertRaises(LedgerError):
            self.ledger.assert_idle()
        self.ledger.release("a")
        self.ledger.assert_idle()
        self.ledger.adjust(FABRIC, 1)
        with self.assertRaises(LedgerError):
            self.ledger.assert_idle()
        self.ledger.adjust(FABRIC, -1)
        self.ledger.hold("empty", [])
        with self.assertRaises(LedgerError):
            self.ledger.assert_idle()

    def test_state_round_trip_through_json(self):
        keys = ("text", 7, ("request", 3, ("backup", 1)))
        self.ledger.hold(keys[0], [(link, 0.1 + 0.2, 0.1) for link in PATH])
        self.ledger.hold(keys[1], [(ACCESS, 1000 / 7, 12.5), ((EDGE, SERVER), 1, 1)])
        self.ledger.hold(keys[2], [(UPLINK, 2000 - 0.3, 0)])
        self.ledger.adjust(FABRIC, 4.25, 4.25)
        before = self.snapshot()

        restored_graph = build_fat_tree(4)
        restored = Ledger(restored_graph)
        restored.load_state(json.loads(json.dumps(self.ledger.state())))
        self.assertEqual(restored.holds(), keys)
        self.assertEqual(residuals(restored_graph), before[0])
        for link in self.initial:
            self.assertEqual((restored.reserved(link), restored.traffic(link)), before[2][link])
        self.assertEqual(restored.state(), self.ledger.state())

        for ledger in (self.ledger, restored):
            with self.assertRaises(LedgerError):
                ledger.hold(("request", 3, ("backup", 1)), [(ACCESS, 1, 0)])
            for key in (keys[1], keys[2], keys[0]):
                ledger.release(key)
            ledger.adjust(FABRIC, -4.25, -4.25)
            ledger.assert_idle()
        self.assertEqual(residuals(restored_graph), self.initial)

    def test_state_rejects_unsupported_keys_and_bad_input(self):
        for key in (1.5, True, frozenset({1}), ("a", 2.5)):
            with self.subTest(key=key):
                ledger = Ledger(build_fat_tree(4))
                ledger.hold(key, [(ACCESS, 1, 0)])
                with self.assertRaises(LedgerError):
                    ledger.state()
        self.ledger.hold("a", [(ACCESS, 400, 0)])
        state = self.ledger.state()
        with self.assertRaises(LedgerError):
            self.ledger.load_state(state)      # not a fresh ledger
        fresh = Ledger(build_fat_tree(4))
        bad_amount = json.loads(json.dumps(state))
        bad_amount["links"][0][1] = 1001
        bad_link = json.loads(json.dumps(state))
        bad_link["links"][0][0] = [["server", 0, 0], ["core", 0, 0]]
        for bad in (bad_amount, bad_link, {}, {"version": 2, "links": [], "holds": []}):
            with self.assertRaises(LedgerError):
                fresh.load_state(bad)
            fresh.assert_idle()
        self.ledger.begin()
        with self.assertRaises(LedgerError):
            self.ledger.state()

    def test_bottleneck_over_a_path(self):
        self.assertEqual(self.ledger.bottleneck(PATH), 1000)
        self.ledger.hold("a", [(FABRIC, 1500, 0), (UPLINK, 1900, 0)])
        self.assertEqual(self.ledger.bottleneck(PATH), 100)
        self.assertEqual(self.ledger.bottleneck([ACCESS, (AGGREGATION, EDGE)]), 500)
        self.assertEqual(self.ledger.bottleneck([]), float("inf"))

    def test_used_graph_is_rejected(self):
        graph = build_fat_tree(4)
        graph.edges[ACCESS]["residual_mbps"] = 900
        with self.assertRaises(LedgerError):
            Ledger(graph)


if __name__ == "__main__":
    unittest.main()
