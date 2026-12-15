from fractions import Fraction
from math import fsum, inf, isfinite, nan
from random import Random
import unittest

from pathfit.reservations import feasible, protects, solve

TOLERANCE = 1e-8

# demand, proportional weights, residual capacity of each path, minimum total (None = reject)
HAND_CASES = (
    (100, [1, 1, 1], [50, 50, 50], 150),
    (100, [1, 1, 1], [49, 50, 50], None),
    (100, [1, 0], [100, 100], 200),
    (100, [1, 1], [99, 100], None),
    (100, [9, 1, 0], [80, 100, 100], None),
    (100, [8, 1, 1], [100, 100, 100], 180),
    (10, [1, 1, 1, 1], [10] * 4, Fraction(40, 3)),
    (100, [2, 2, 1], [70, 70, 30], 170),
    (4, [1, 1], [20, 20], 8),
)


def bounds(demand, weights, capacities):
    """Exact lower and upper bounds: proportional traffic, capacity cut at the demand."""
    lower = tuple(Fraction(demand * weight, sum(weights)) for weight in weights)
    upper = tuple(Fraction(min(demand, capacity)) for capacity in capacities)
    return lower, upper


def minimum_total(demand, lower, upper):
    """Exact minimum total reservation, or None; written independently of the solver.

    With total = demand + t, losing the largest path must leave the demand, so
    no path may reserve more than t. The largest total the bounds allow is then
    sum(min(upper_i, t)), and g(t) = sum(min(upper_i, t)) - t must reach the
    demand. g is piecewise linear and never decreases up to the largest bound,
    so the answer is the first t >= max(lower) where g(t) >= demand.
    """
    demand = Fraction(demand)
    if len(lower) < 2 or len(lower) != len(upper):
        return None
    if any(least > most for least, most in zip(lower, upper)):
        return None

    def gain(slack):
        return sum(min(most, slack) for most in upper) - slack

    points = sorted({max(lower), *(most for most in upper if most > max(lower))})
    if gain(points[-1]) < demand:
        return None
    if gain(points[0]) >= demand:
        return demand + points[0]
    for left, right in zip(points, points[1:]):
        if gain(right) >= demand:
            share = (demand - gain(left)) / (gain(right) - gain(left))
            return demand + left + share * (right - left)
    raise AssertionError("unreachable")


def brute_force_total(demand, lower, upper, step):
    """Smallest total over every reservation on a grid; for tiny instances only."""
    best = None

    def extend(chosen, index):
        nonlocal best
        if index == len(lower):
            if all(sum(chosen) - value >= demand for value in chosen):
                best = sum(chosen) if best is None else min(best, sum(chosen))
            return
        value = lower[index]
        while value <= upper[index]:
            extend(chosen + [value], index + 1)
            value += step

    extend([], 0)
    return best


class ReservationTests(unittest.TestCase):
    def assertValid(self, demand, lower, upper, reserved):
        """Within the bounds, and the demand survives the loss of each single path."""
        self.assertEqual(len(reserved), len(lower))
        for value, least, most in zip(reserved, lower, upper):
            self.assertTrue(isfinite(value))
            self.assertGreaterEqual(value, least - TOLERANCE)
            self.assertLessEqual(value, most + TOLERANCE)
        for lost in range(len(reserved)):
            self.assertGreaterEqual(fsum(reserved[:lost] + reserved[lost + 1:]), demand - TOLERANCE)
        self.assertTrue(protects(demand, reserved))

    def check(self, demand, weights, capacities, expected):
        exact_lower, exact_upper = bounds(demand, weights, capacities)
        lower, upper = tuple(map(float, exact_lower)), tuple(map(float, exact_upper))
        reserved = solve(float(demand), lower, upper)
        self.assertEqual(feasible(float(demand), lower, upper), expected is not None)
        if expected is None:
            self.assertIsNone(reserved)
            return
        self.assertIsInstance(reserved, tuple)
        self.assertValid(demand, lower, upper, reserved)
        self.assertAlmostEqual(fsum(reserved), float(expected), delta=TOLERANCE)

    def test_hand_cases(self):
        for demand, weights, capacities, expected in HAND_CASES:
            with self.subTest(demand=demand, weights=weights, capacities=capacities):
                self.check(demand, weights, capacities, expected)

    def test_oracle_agrees_with_the_hand_cases(self):
        for demand, weights, capacities, expected in HAND_CASES:
            with self.subTest(demand=demand, weights=weights, capacities=capacities):
                self.assertEqual(minimum_total(demand, *bounds(demand, weights, capacities)), expected)

    def test_oracle_agrees_with_a_grid_search(self):
        random = Random(7)
        feasible_count = 0
        for _ in range(150):
            count = random.randint(2, 4)
            demand = random.randint(1, 6 if count < 4 else 3)
            parts = [0] * count
            for _ in range(demand):
                parts[random.randrange(count)] += 1
            lower = tuple(map(Fraction, parts))
            upper = tuple(Fraction(min(demand, random.randint(0, 2 * demand))) for _ in range(count))
            expected = minimum_total(demand, lower, upper)
            # the optimum of these integer instances lies on a grid of 1/2 (1/6 for four paths)
            found = brute_force_total(demand, lower, upper, Fraction(1, 6 if count == 4 else 2))
            with self.subTest(demand=demand, lower=parts, upper=upper):
                self.assertEqual(found, expected)
            feasible_count += expected is not None
        self.assertGreater(feasible_count, 30)

    def test_random_instances_match_the_oracle(self):
        random = Random(20261202)
        feasible_count = 0
        for case in range(600):
            count = random.randint(2, 24)
            demand = random.randint(1, 100)
            weights = [random.randint(0, 10) for _ in range(count)]
            if not any(weights):
                weights[0] = 1
            capacities = [random.randint(0, 2 * demand) for _ in range(count)]
            expected = minimum_total(demand, *bounds(demand, weights, capacities))
            with self.subTest(case=case, demand=demand, weights=weights, capacities=capacities):
                self.check(demand, weights, capacities, expected)
            feasible_count += expected is not None
        self.assertGreater(feasible_count, 150)

    def test_random_fractional_instances_match_the_oracle(self):
        random = Random(4)
        feasible_count = 0
        for case in range(400):
            count = random.randint(2, 24)
            demand = Fraction(random.randint(1, 10**6), 1000)
            weights = [random.choice((0, 1, random.randint(1, 1000))) for _ in range(count)]
            if not any(weights):
                weights[-1] = 1
            lower = tuple(demand * weight / sum(weights) for weight in weights)
            upper = tuple(min(demand, least + demand * Fraction(random.randint(0, 1500), 1000))
                          for least in lower)
            expected = minimum_total(demand, lower, upper)
            float_lower, float_upper = tuple(map(float, lower)), tuple(map(float, upper))
            reserved = solve(float(demand), float_lower, float_upper)
            with self.subTest(case=case):
                if expected is None:
                    self.assertIsNone(reserved)
                else:
                    self.assertValid(float(demand), float_lower, float_upper, reserved)
                    self.assertAlmostEqual(fsum(reserved), float(expected), delta=TOLERANCE)
            feasible_count += expected is not None
        self.assertGreater(feasible_count, 100)

    def test_order_of_the_paths_does_not_change_the_total(self):
        random = Random(11)
        for _ in range(100):
            count = random.randint(2, 8)
            demand = float(random.randint(1, 100))
            weights = [random.randint(1, 10) for _ in range(count)]
            lower = [demand * weight / sum(weights) for weight in weights]
            upper = [min(demand, least + random.uniform(0, demand)) for least in lower]
            order = list(range(count))
            random.shuffle(order)
            first = solve(demand, tuple(lower), tuple(upper))
            second = solve(demand, tuple(lower[i] for i in order), tuple(upper[i] for i in order))
            self.assertEqual(first is None, second is None)
            if first is not None:
                self.assertAlmostEqual(fsum(first), fsum(second), delta=TOLERANCE)

    def test_rounding_never_passes_a_bound(self):
        random = Random(1)
        solved = 0
        for _ in range(3000):
            count = random.randint(2, 24)
            demand = random.uniform(1, 1e5)
            weights = [random.random() for _ in range(count)]
            lower = tuple(demand * weight / sum(weights) for weight in weights)
            upper = tuple(min(demand, least + random.uniform(0, demand)) for least in lower)
            reserved = solve(demand, lower, upper)
            if reserved is not None:
                solved += 1
                for value, least, most in zip(reserved, lower, upper):
                    self.assertTrue(least <= value <= most, (value, least, most))
                self.assertTrue(protects(demand, reserved))
        self.assertGreater(solved, 1000)

    def test_capacity_above_the_demand_is_never_used(self):
        for upper in ((500.0, 500.0), (inf, inf), (100.0, inf)):
            with self.subTest(upper=upper):
                self.assertTrue(feasible(100.0, (50.0, 50.0), upper))
                self.assertEqual(solve(100.0, (50.0, 50.0), upper), (100.0, 100.0))
        self.assertEqual(solve(100.0, (40.0, 30.0, 30.0), (1000.0, 1000.0, 1000.0)),
                         solve(100.0, (40.0, 30.0, 30.0), (100.0, 100.0, 100.0)))

    def test_lists_are_accepted(self):
        self.assertEqual(solve(4, [2, 2], [20, 20]), (4, 4))
        self.assertTrue(feasible(4, [2, 2], [20, 20]))
        self.assertTrue(protects(4, [4, 4]))

    def test_malformed_input_is_infeasible(self):
        for demand, lower, upper in (
            (100.0, (), ()),
            (100.0, (100.0,), (100.0,)),
            (100.0, (50.0, 50.0), (100.0,)),
            (100.0, (50.0, 50.0), (100.0, 100.0, 100.0)),
            (100.0, (100.0,), (100.0, 100.0)),
            (100.0, (60.0, 40.0), (50.0, 100.0)),
            (100.0, (60.0, 40.0), (100.0, 39.0)),
            (100.0, (50.0, 50.0), (0.0, 0.0)),
            (100.0, (50.0, 50.0), (-1.0, 100.0)),
            (100.0, (50.0, 50.0), (nan, 100.0)),
            (100.0, (nan, 50.0), (100.0, 100.0)),
            (nan, (50.0, 50.0), (100.0, 100.0)),
            (inf, (50.0, 50.0), (100.0, 100.0)),
            (-5.0, (-2.5, -2.5), (10.0, 10.0)),
        ):
            with self.subTest(demand=demand, lower=lower, upper=upper):
                self.assertIs(feasible(demand, lower, upper), False)
                self.assertIsNone(solve(demand, lower, upper))

    def test_zero_demand(self):
        self.assertEqual(solve(0.0, (0.0, 0.0), (10.0, 10.0)), (0.0, 0.0))
        self.assertEqual(solve(0.0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)), (0.0, 0.0, 0.0))

    def test_protects(self):
        for demand, reserved, expected in (
            (100, (100, 100), True), (100, (50, 50, 50), True), (100, (100, 99.9), False),
            (100, (200, 50, 49), False), (100, (200,), False), (100, (), False),
            (0, (0, 0), True), (100, (60, 60, 40), True), (100, (61, 60, 39), False),
            (100, (nan, 100), False), (nan, (100, 100), False),
        ):
            with self.subTest(demand=demand, reserved=reserved):
                self.assertIs(protects(demand, reserved), expected)

    def test_feasible_needs_no_solution(self):
        self.assertTrue(feasible(100, (50, 50), (100, 100)))
        self.assertFalse(feasible(100, (50, 50), (100, 99)))
        self.assertTrue(feasible(100, (50, 50, 0), (50, 50, 50)))
        self.assertFalse(feasible(100, (50, 50, 0), (50, 50, 49)))


if __name__ == "__main__":
    unittest.main()
