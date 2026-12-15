from math import inf, nan
import unittest
from unittest import mock

import pathfit.reliability as module
from pathfit.reliability import constant, from_config, recorded, seeded

ROUTES = tuple((("server", 0, 0), ("edge", 0, index), ("server", 0, 1)) for index in range(200))
INVALID = (-0.1, 1.1, -1, 2, nan, inf, -inf, True, False, "0.5", None, [0.5], (0.5,), 1j, b"1")


class ConstantTests(unittest.TestCase):
    def test_same_value_for_every_path(self):
        for probability in (0, 1, 0.0, 1.0, 0.25, 1e-12):
            provider = constant(probability)
            self.assertEqual({provider(route) for route in ROUTES[:5]}, {probability})

    def test_invalid_probabilities(self):
        for probability in INVALID:
            with self.subTest(probability=probability), self.assertRaises(ValueError):
                constant(probability)


class RecordedTests(unittest.TestCase):
    def test_returns_the_recorded_values(self):
        provider = recorded({ROUTES[0]: 0.25, ROUTES[1]: 0.75, ROUTES[2]: 0, ROUTES[3]: 1})
        self.assertEqual([provider(route) for route in ROUTES[:4]], [0.25, 0.75, 0, 1])
        self.assertEqual(provider(list(ROUTES[0])), 0.25)

    def test_unknown_path(self):
        provider = recorded({ROUTES[0]: 0.25})
        with self.assertRaisesRegex(ValueError, "no failure probability is recorded"):
            provider(ROUTES[1])
        with self.assertRaises(ValueError):
            recorded({})(ROUTES[0])
        with self.assertRaises(ValueError):
            provider(tuple(reversed(ROUTES[0]))[:2])

    def test_invalid_probabilities(self):
        for probability in INVALID:
            with self.subTest(probability=probability), self.assertRaises(ValueError):
                recorded({ROUTES[0]: 0.5, ROUTES[1]: probability})

    def test_later_changes_to_the_mapping_are_ignored(self):
        values = {ROUTES[0]: 0.5}
        provider = recorded(values)
        values[ROUTES[0]] = 7
        values[ROUTES[1]] = 0.5
        self.assertEqual(provider(ROUTES[0]), 0.5)
        with self.assertRaises(ValueError):
            provider(ROUTES[1])


class SeededTests(unittest.TestCase):
    def test_values_stay_in_the_range(self):
        for low, high in ((0.0, 1.0), (0, 1), (0.1, 0.3), (0.2, 0.2), (0.999, 1.0), (0.0, 1e-9),
                          (0.1, 0.7), (1.0, 1.0), (0.0, 0.0)):
            for seed in (0, 1, -3, 2**70):
                provider = seeded(seed, low, high)
                values = [provider(route) for route in ROUTES]
                with self.subTest(low=low, high=high, seed=seed):
                    self.assertTrue(all(type(value) is float or value == low for value in values))
                    self.assertGreaterEqual(min(values), max(low, 0))
                    self.assertLessEqual(max(values), min(high, 1))

    def test_default_range(self):
        values = [seeded(5)(route) for route in ROUTES]
        self.assertTrue(all(0 <= value <= 1 for value in values))
        self.assertLess(min(values), 0.1)
        self.assertGreater(max(values), 0.9)
        self.assertAlmostEqual(sum(values) / len(values), 0.5, delta=0.1)

    def test_upper_end_of_the_range_is_never_exceeded(self):
        """Rounding in low + (high - low) * share must not pass ``high``."""
        class Largest:
            @staticmethod
            def digest():
                return b"\xff" * 32

        with mock.patch.object(module, "sha256", return_value=Largest):
            for low, high in ((0.33, 0.87), (0.06, 0.68), (0.07, 0.86), (0.1, 0.3), (0.0, 1.0)):
                with self.subTest(low=low, high=high):
                    self.assertEqual(seeded(1, low, high)(ROUTES[0]), high)

    def test_reproducible(self):
        first, second = seeded(42, 0.1, 0.9), seeded(42, 0.1, 0.9)
        self.assertEqual([first(route) for route in ROUTES], [second(route) for route in ROUTES])
        self.assertEqual(first(ROUTES[3]), first(ROUTES[3]))
        self.assertEqual(first(list(ROUTES[3])), first(ROUTES[3]))

    def test_known_value(self):
        """The value must not change between runs, platforms or releases."""
        self.assertEqual(seeded(42)(ROUTES[0]), 0.5418363894556664)

    def test_differs_across_seeds_and_paths(self):
        self.assertEqual(len({seeded(1)(route) for route in ROUTES}), len(ROUTES))
        self.assertEqual(len({seeded(seed)(ROUTES[0]) for seed in range(200)}), 200)
        self.assertNotEqual(seeded(1)(ROUTES[0]), seeded(1)(tuple(reversed(ROUTES[0]))))
        self.assertNotEqual(seeded(1)(ROUTES[0]), seeded(11)(ROUTES[0]))

    def test_invalid_ranges(self):
        for value in INVALID:
            with self.subTest(low=value), self.assertRaises(ValueError):
                seeded(1, value, 1.0)
            with self.subTest(high=value), self.assertRaises(ValueError):
                seeded(1, 0.0, value)
        with self.assertRaisesRegex(ValueError, "range is empty"):
            seeded(1, 0.6, 0.4)

    def test_invalid_seeds(self):
        for seed in (None, 1.0, 1.5, "1", True, False, nan, (1,), [1], b"1"):
            with self.subTest(seed=seed), self.assertRaisesRegex(ValueError, "seed"):
                seeded(seed)


class FromConfigTests(unittest.TestCase):
    def test_constant(self):
        provider = from_config({"kind": "constant", "probability": 0.2})
        self.assertEqual(provider(ROUTES[0]), 0.2)
        self.assertEqual(provider(ROUTES[1]), 0.2)

    def test_seeded(self):
        settings = {"kind": "seeded", "seed": 9, "low": 0.1, "high": 0.4}
        provider = from_config(settings)
        expected = seeded(9, 0.1, 0.4)
        self.assertEqual([provider(route) for route in ROUTES], [expected(route) for route in ROUTES])
        self.assertEqual(from_config({"kind": "seeded", "seed": 9})(ROUTES[0]), seeded(9)(ROUTES[0]))
        self.assertEqual(from_config({"kind": "seeded", "seed": 9, "high": 0.5})(ROUTES[0]),
                         seeded(9, 0.0, 0.5)(ROUTES[0]))

    def test_unknown_kinds(self):
        for settings in ({}, {"kind": None}, {"kind": "recorded"}, {"kind": "Constant"},
                         {"kind": "random", "seed": 1}, {"kind": 1}, {"kind": ["constant"]},
                         {"kind": ""}, {"probability": 0.5}, {"kind": True}):
            with self.subTest(settings=settings), \
                    self.assertRaisesRegex(ValueError, "reliability.kind"):
                from_config(settings)

    def test_not_a_mapping(self):
        for settings in (None, "constant", 0.5, ["kind", "constant"], [("kind", "constant")]):
            with self.subTest(settings=settings), \
                    self.assertRaisesRegex(ValueError, "reliability must be a mapping"):
                from_config(settings)

    def test_missing_fields(self):
        with self.assertRaisesRegex(ValueError, "reliability.probability is required"):
            from_config({"kind": "constant"})
        with self.assertRaisesRegex(ValueError, "reliability.seed is required"):
            from_config({"kind": "seeded"})
        with self.assertRaisesRegex(ValueError, "reliability.seed is required"):
            from_config({"kind": "seeded", "low": 0.1, "high": 0.2})

    def test_invalid_fields(self):
        for probability in INVALID:
            with self.subTest(probability=probability), \
                    self.assertRaisesRegex(ValueError, "reliability is not valid"):
                from_config({"kind": "constant", "probability": probability})
            for name in ("low", "high"):
                with self.subTest(field=name, value=probability), \
                        self.assertRaisesRegex(ValueError, "reliability is not valid"):
                    from_config({"kind": "seeded", "seed": 1, name: probability})
        for seed in (None, 1.5, "7", True, [1]):
            with self.subTest(seed=seed), self.assertRaisesRegex(ValueError, "seed"):
                from_config({"kind": "seeded", "seed": seed})
        with self.assertRaisesRegex(ValueError, "range is empty"):
            from_config({"kind": "seeded", "seed": 1, "low": 0.9, "high": 0.1})

    def test_unknown_keys(self):
        for settings, name in (
            ({"kind": "constant", "probability": 0.5, "seed": 1}, "seed"),
            ({"kind": "constant", "probability": 0.5, "p": 0.1}, "p"),
            ({"kind": "seeded", "seed": 1, "hi": 0.5}, "hi"),
            ({"kind": "seeded", "seed": 1, "probability": 0.5}, "probability"),
            ({"kind": "seeded", "seed": 1, 3: 0.5}, "3"),
        ):
            with self.subTest(settings=settings), \
                    self.assertRaisesRegex(ValueError, f"unknown keys.*{name}"):
                from_config(settings)


if __name__ == "__main__":
    unittest.main()
