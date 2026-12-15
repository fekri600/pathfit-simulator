import ast
import builtins
from math import inf, nan
import time
import unittest
from unittest import mock

from pathfit import cost
from pathfit.cost import DEFAULT_JOIN, DEFAULT_SPLIT, CostModel, parse_formula

PARAMETERS = {"lambda_s": 10, "lambda_d": 10, "kappa": 2, "lambda_soft": 100}


def model(split="0", join="0", **parameters):
    return CostModel(split, join, parameters)


def split_of(formula, traffic=(3.0, 1.0), reserved=(4.0, 4.0), demand=4.0, **parameters):
    return model(formula, **parameters).evaluate(demand, traffic, reserved)[0]


class DefaultFormulaTests(unittest.TestCase):
    def test_default_equations(self):
        self.assertEqual((CostModel().split, CostModel().join), (DEFAULT_SPLIT, DEFAULT_JOIN))

    def test_split_below_at_and_above_the_offload_limit(self):
        model = CostModel(parameters=PARAMETERS)
        for paths, expected in ((1, 10), (2, 20), (3, 120), (4, 420), (5, 920)):
            with self.subTest(paths=paths):
                traffic = (2.0,) * paths
                split, join = model.evaluate(2.0 * paths, traffic, traffic)
                self.assertEqual(split, expected)
                self.assertEqual(join, 10 * 4 * paths)

    def test_worked_example(self):
        self.assertEqual(CostModel(parameters=PARAMETERS).evaluate(6, (2, 2, 2), (3, 3, 3)), (120, 120))

    def test_software_only(self):
        model = CostModel(parameters={**PARAMETERS, "kappa": 0})
        for paths in (1, 2, 3):
            with self.subTest(paths=paths):
                split, _ = model.evaluate(paths, (1,) * paths, (1,) * paths)
                self.assertEqual(split, 100 * paths**2)

    def test_two_path_example_with_both_offload_limits(self):
        model = CostModel(parameters={"lambda_s": 10, "lambda_d": 10})
        join = 10 * (450**2 + 150**2)
        self.assertEqual(model.evaluate(600, (450, 150), (600, 600), kappa=2, lambda_soft=80),
                         (20, join))
        self.assertEqual(model.evaluate(600, (450, 150), (600, 600), kappa=1, lambda_soft=80),
                         (90, join))

    def test_results_are_floats(self):
        for value in CostModel(parameters=PARAMETERS).evaluate(6, (2, 2, 2), (3, 3, 3)):
            self.assertIs(type(value), float)


class FormulaTests(unittest.TestCase):
    def test_overrides_take_precedence_over_parameters(self):
        priced = model("price", "price * 2", price=3)
        self.assertEqual(priced.evaluate(1, (1,), (1,)), (3, 6))
        self.assertEqual(priced.evaluate(1, (1,), (1,), price=5), (5, 10))
        self.assertEqual(priced.evaluate(1, (1,), (1,)), (3, 6))

    def test_overrides_cannot_replace_variables(self):
        with self.assertRaises(TypeError):
            model("k").evaluate(1, (1,), (1,), demand=7)
        self.assertEqual(model("k").evaluate(1, (1, 1), (1, 1), k=9)[0], 2)

    def test_invalid_overrides(self):
        for overrides in ({"price": True}, {"price": nan}, {"price": inf}, {"price": "3"},
                          {"price": None}, {"min": 3}, {"sum": 1}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                model("price", price=1).evaluate(1, (1,), (1,), **overrides)

    def test_custom_formulas(self):
        custom = model("lambda_s * active + 0.5 * demand", "sum(reserved - beta)", lambda_s=4)
        self.assertEqual(custom.evaluate(100, (60, 40, 0), (60, 50, 50)), (4 * 2 + 50, 60))

    def test_variables(self):
        for formula, expected in (("k", 3), ("active", 2), ("demand", 9), ("sum(beta)", 9),
                                  ("sum(reserved)", 18), ("len(beta)", 3), ("len(reserved)", 3)):
            with self.subTest(formula=formula):
                self.assertEqual(split_of(formula, (5, 4, 0), (6, 6, 6), 9), expected)

    def test_functions(self):
        for formula, expected in (
            ("min(3, 1, 2)", 1), ("max(3, 1, 2)", 3), ("min(beta)", 1), ("max(beta)", 3),
            ("sum(beta)", 4), ("len(beta)", 2), ("abs(0 - 3)", 3), ("sqrt(16)", 4),
            ("sum(abs(beta - reserved))", 4), ("sum(sqrt(reserved))", 4),
            ("sum(min(beta, 2))", 3), ("sum(max(beta, reserved))", 8),
            ("sum(max(0, beta - 2))", 1), ("sum(7)", 7),
        ):
            with self.subTest(formula=formula):
                self.assertEqual(split_of(formula), expected)

    def test_operators(self):
        for formula, expected in (
            ("1 + 2 * 3", 7), ("(1 + 2) * 3", 9), ("7 / 2", 3.5), ("2 ** 3 ** 2", 512),
            ("-2 ** 2 + 5", 1), ("+3", 3), ("--3", 3), ("2 ** -1", 0.5), ("4 ** 0.5", 2),
            ("1e3", 1000), ("0x10", 16), ("1_000", 1000), ("  2 + 2  ", 4), ("2 ** 0", 1),
        ):
            with self.subTest(formula=formula):
                self.assertEqual(split_of(formula), expected)

    def test_lists_combine_elementwise(self):
        for formula, expected in (
            ("sum(beta * 2)", 8), ("sum(2 * beta)", 8), ("sum(beta + reserved)", 12),
            ("sum(beta * reserved)", 16), ("sum(reserved / beta)", 4 / 3 + 4),
            ("sum(beta ** 2)", 10), ("sum(2 ** beta)", 10), ("sum(-beta) + 4", 0),
            ("sum(reserved - beta)", 4),
        ):
            with self.subTest(formula=formula):
                self.assertAlmostEqual(split_of(formula), expected, places=12)

    def test_no_selected_paths(self):
        self.assertEqual(CostModel(parameters=PARAMETERS).evaluate(0, (), ()), (0, 0))


class RejectedFormulaTests(unittest.TestCase):
    UNSAFE = {
        "attribute access": ("(1).__class__", "beta.count", "k.real", "(1).__class__.__bases__",
                             "demand.__class__.__mro__"),
        "import": ("__import__('os')", "__import__('os').system('true')", "eval('1')",
                   "exec('k')", "open('x')", "getattr(k, 'real')", "print(k)", "globals()",
                   "__builtins__.open", "__builtins__['open']", "compile('1', '', 'eval')"),
        "subscript": ("beta[0]", "beta[0:1]", "beta[::-1]", "(1, 2)[0]"),
        "lambda": ("lambda: 1", "(lambda: 1)()", "(lambda x: x)(k)"),
        "comprehension": ("[x for x in beta]", "sum(x for x in beta)", "{x for x in beta}",
                          "{x: x for x in beta}", "sum([x for x in beta])"),
        "string": ("'a'", '"a"', "b'a'", "len('abc')", "'a' * 3", "'''a'''"),
        "keyword argument": ("max(k, default=0)", "min(beta, key=abs)", "sum(beta, start=1)",
                             "max(*beta)", "max(**beta)"),
        "unknown function": ("pow(2, 3)", "round(k)", "int(k)", "float(k)", "str(k)", "type(k)",
                             "kappa(1)", "k(1)", "beta()", "max(k)(1)", "(max)(1, 2)(3)",
                             "sum.__call__(beta)", "sorted(beta)", "range(9)", "list(beta)"),
        "function as a value": ("min", "sum(min)", "max + 1", "len(len)", "sqrt * 2"),
        "boolean or None": ("True", "False", "None", "k + True", "max(True, 1)", "..."),
        "comparison": ("k > 1", "k == 1", "1 < k < 3", "k is k", "k in beta", "k != 1"),
        "boolean operator": ("k and 1", "k or 1", "not k", "1 if k else 2"),
        "formatted string": ("f'{k}'", "f'{__import__(\"os\")}'", "f''"),
        "assignment": ("(x := 1)", "(k := 2) + k", "x = 1", "k += 1"),
        "other syntax": ("[1, 2]", "(1, 2)", "{1, 2}", "{1: 2}", "1j", "k // 2", "k % 2", "~k",
                         "k | 1", "k & 1", "k ^ 1", "k << 2", "k >> 1", "k @ k", "1; 2", "1\n2",
                         "import os", "await k", "yield", "yield k", "*beta", "k,", "1 +",
                         "(", ")", "#", "`k`", "$", "k\x00", "pass", "del k",
                         "1e999", "-1e999", "x if", "\\"),
    }

    BUILTIN_NAMES = ("__import__", "__builtins__", "__name__", "open", "eval", "exec", "globals",
                     "locals", "getattr", "print", "True_", "os", "sys")

    def test_builtin_names_are_only_undefined_variables(self):
        for name in self.BUILTIN_NAMES:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "unknown name"):
                    parse_formula(name, set(cost.VARIABLES), "cost.split")
                named = CostModel(name, f"1 + {name}")
                self.assertEqual(named.missing(), [name])
                with self.assertRaisesRegex(ValueError, "unknown name"):
                    named.evaluate(1, (1,), (1,))

    def test_rejected_when_the_model_is_created(self):
        for kind, formulas in self.UNSAFE.items():
            for formula in formulas:
                for position in ("split", "join"):
                    with self.subTest(kind=kind, formula=formula, position=position), \
                            self.assertRaises(ValueError):
                        CostModel(**{position: formula})

    def test_rejected_by_the_parser(self):
        names = set(cost.VARIABLES)
        for kind, formulas in self.UNSAFE.items():
            for formula in formulas:
                with self.subTest(kind=kind, formula=formula), self.assertRaises(ValueError):
                    parse_formula(formula, names, "cost.split")

    def test_nothing_is_executed(self):
        """No formula reaches eval, exec, a compile to code, or a shell."""
        real_compile = builtins.compile

        def parse_only(source, filename, mode, flags=0, *args, **kwargs):
            if not flags & ast.PyCF_ONLY_AST:
                raise AssertionError("a formula was compiled to code")
            return real_compile(source, filename, mode, flags, *args, **kwargs)

        forbidden = AssertionError("a formula was executed")
        with mock.patch("builtins.eval", side_effect=forbidden), \
                mock.patch("builtins.exec", side_effect=forbidden), \
                mock.patch("builtins.compile", side_effect=parse_only), \
                mock.patch("os.system", side_effect=forbidden) as system:
            for formulas in self.UNSAFE.values():
                for formula in formulas:
                    with self.subTest(formula=formula), self.assertRaises(ValueError):
                        CostModel(formula, formula)
            for name in self.BUILTIN_NAMES:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    CostModel(name, name).evaluate(1, (1,), (1,))
            self.assertEqual(CostModel(parameters=PARAMETERS).evaluate(6, (2, 2, 2), (3, 3, 3)),
                             (120, 120))
        system.assert_not_called()

    def test_not_a_formula(self):
        for formula in ("", "   ", "\n", None, 3, 1.5, b"1", ["1"], ("1",)):
            with self.subTest(formula=formula), self.assertRaises(ValueError):
                CostModel(split=formula)
            with self.subTest(formula=formula), self.assertRaises(ValueError):
                CostModel(join=formula)

    def test_bad_formula_fails_before_any_evaluation(self):
        with self.assertRaisesRegex(ValueError, "cost.split"):
            CostModel(split="k +")
        with self.assertRaisesRegex(ValueError, "cost.join"):
            CostModel(join="beta[0]")

    def test_unknown_names(self):
        with self.assertRaisesRegex(ValueError, "unknown name kappa"):
            CostModel(parameters={"lambda_s": 1, "lambda_d": 1}).evaluate(1, (1,), (1,))
        with self.assertRaisesRegex(ValueError, "unknown name price"):
            parse_formula("price * k", {"k"}, "cost.split")
        with self.assertRaisesRegex(ValueError, "unknown name other"):
            model("0", "other").evaluate(1, (1,), (1,))


class ResourceLimitTests(unittest.TestCase):
    def assertRejectedQuickly(self, formula, **parameters):
        started = time.perf_counter()
        with self.assertRaises(ValueError):
            model(formula, **parameters).evaluate(4, (3, 1), (4, 4))
        self.assertLess(time.perf_counter() - started, 1.0)

    def test_power_towers(self):
        for formula in ("9**9**9", "10**10**10", "9**9**9**9", "2**(10**8)", "(-9)**9**9",
                        "k**9**9**9", "(2**1000)**1000", "9.5**9**9", "10**-10**10 - 1",
                        "sum(beta**9**9**9)", "sum(9**9**9**beta)", "2**big**big",
                        "big**big", "9**99999999", "99**99**99**99**99"):
            with self.subTest(formula=formula):
                self.assertRejectedQuickly(formula, big=10**9)

    def test_large_products_stay_cheap(self):
        self.assertRejectedQuickly(" * ".join(["99999999"] * 45))
        self.assertRejectedQuickly("big * big * big * big", big=1e300)

    def test_long_formulas(self):
        limit = cost.MAX_FORMULA_LENGTH
        self.assertEqual(split_of("1" + " " * (limit - 3) + "+1"), 2)
        for formula in ("1" + "+1" * limit, "-" * (limit + 1) + "1", "(" * limit + "1" + ")" * limit,
                        " " * limit + "1", "9" * (limit + 1), "max(" * 200 + "1" + ")" * 200,
                        "1" + "**1" * limit):
            with self.subTest(length=len(formula)), self.assertRaises(ValueError):
                CostModel(split=formula)

    def test_deep_nesting_within_the_length_limit(self):
        limit = cost.MAX_FORMULA_LENGTH
        for formula in ("-" * (limit - 1) + "1", "(" * (limit // 2 - 1) + "1" + ")" * (limit // 2 - 1),
                        "1" + "+1" * (limit // 2 - 1), "2" + "**1" * (limit // 3 - 1),
                        "abs(" * 99 + "1" + ")" * 99):
            with self.subTest(formula=formula[:12], length=len(formula)):
                started = time.perf_counter()
                try:
                    split_of(formula)
                except ValueError:
                    pass
                self.assertLess(time.perf_counter() - started, 1.0)

    def test_formulas_are_parsed_once(self):
        with mock.patch("pathfit.cost.ast.parse", wraps=ast.parse) as parse:
            model = CostModel(parameters=PARAMETERS)
            self.assertEqual(parse.call_count, 2)
            for _ in range(5):
                model.evaluate(6, (2, 2, 2), (3, 3, 3))
            model.missing()
            self.assertEqual(parse.call_count, 2)


class InvalidResultTests(unittest.TestCase):
    def test_negative_non_finite_and_list_results(self):
        for formula in ("0 - 1", "-k", "sum(beta - reserved)", "beta", "beta * 2", "reserved",
                        "abs(beta)", "big * big", "big * big - big * big", "-(big * big)",
                        "(0 - 1) ** 0.5", "sqrt(0 - 1)", "(0 - 8) ** (1 / 3)", "10.0 ** 400",
                        "min(beta) - max(beta)"):
            with self.subTest(formula=formula):
                with self.assertRaises(ValueError):
                    split_of(formula, big=1e200)
                with self.assertRaises(ValueError):
                    model("0", formula, big=1e200).evaluate(4, (3, 1), (4, 4))

    def test_division_by_zero(self):
        for formula in ("1 / 0", "k / 0", "1 / (k - 2)", "1 / 0.0", "sum(reserved / (beta - 1))",
                        "0 ** -1", "demand / (active - 2)", "0 / 0"):
            with self.subTest(formula=formula), self.assertRaises(ValueError):
                split_of(formula)

    def test_mismatched_list_lengths(self):
        for formula in ("sum(beta + reserved)", "sum(reserved - beta)", "sum(beta * reserved)",
                        "sum(max(beta, reserved))", "sum(beta ** reserved)"):
            with self.subTest(formula=formula), self.assertRaises(ValueError):
                split_of(formula, traffic=(3, 1), reserved=(4, 4, 4))

    def test_wrong_arguments(self):
        for formula in ("min()", "max()", "sum()", "len()", "abs()", "sqrt()", "len(k)", "min(k)",
                        "max(3)", "sum(beta, 1)", "len(beta, beta)", "abs(1, 2)", "sqrt(1, 2)",
                        "sum(beta) + beta", "len(beta) * reserved"):
            with self.subTest(formula=formula), self.assertRaises(ValueError):
                split_of(formula)

    def test_empty_list(self):
        for formula in ("min(beta)", "max(beta)"):
            with self.subTest(formula=formula), self.assertRaises(ValueError):
                split_of(formula, traffic=(), reserved=())

    def test_error_names_the_formula(self):
        with self.assertRaisesRegex(ValueError, "cost.split"):
            split_of("0 - 1")
        with self.assertRaisesRegex(ValueError, "cost.join"):
            model("0", "1 / 0").evaluate(1, (1,), (1,))


class ParameterTests(unittest.TestCase):
    def test_bad_names(self):
        for name in ("", "2x", "a b", "a-b", "a.b", "lambda", "if", "None", "k", "active",
                     "demand", "beta", "reserved", "min", "max", "sum", "len", "abs", "sqrt",
                     3, None, ("a",), "x[0]", " x", "x\n"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                CostModel("1", "1", {name: 1})

    def test_bad_values(self):
        for value in (inf, -inf, nan, True, False, None, "1", [1], (1,), 1j, b"1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                CostModel("1", "1", {"price": value})

    def test_parameters_must_be_a_mapping(self):
        for parameters in (None, [("price", 1)], "price", 3):
            with self.subTest(parameters=parameters), self.assertRaises(ValueError):
                CostModel("1", "1", parameters)

    def test_good_parameters(self):
        priced = CostModel("a_1 + _b + Price", "0", {"a_1": 1, "_b": 2.5, "Price": -1})
        self.assertEqual(priced.evaluate(1, (1,), (1,)), (2.5, 0))


class MissingTests(unittest.TestCase):
    def test_reports_undefined_names(self):
        model = CostModel(parameters={"lambda_s": 10, "lambda_d": 10})
        self.assertEqual(model.missing(), ["kappa", "lambda_soft"])
        self.assertEqual(model.missing(("kappa",)), ["lambda_soft"])
        self.assertEqual(model.missing(("kappa", "lambda_soft")), [])
        self.assertEqual(model.missing(["kappa", "lambda_soft", "unused"]), [])

    def test_defaults_and_complete_models(self):
        self.assertEqual(CostModel().missing(), ["kappa", "lambda_d", "lambda_s", "lambda_soft"])
        self.assertEqual(CostModel(parameters=PARAMETERS).missing(), [])

    def test_variables_and_functions_are_never_missing(self):
        formula = "k + active + demand + sum(beta) + len(reserved) + min(1, 2) + max(1, 2)"
        self.assertEqual(model(formula, "abs(1) + sqrt(4)").missing(), [])
        self.assertEqual(model("zeta + alpha", "alpha * mid").missing(), ["alpha", "mid", "zeta"])


if __name__ == "__main__":
    unittest.main()
