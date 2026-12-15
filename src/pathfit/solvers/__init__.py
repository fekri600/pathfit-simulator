"""Solver backends for 0-1 linear programs.

Every backend is a function
``solve(problem, *, time_limit_seconds=None, mip_gap=0.0, seed=0) -> Result``
over the description in `pathfit.solvers.problem`.
"""

from collections.abc import Callable

from . import gurobi, highs
from .problem import Problem, Result, Row

BACKENDS = {"highs": highs.solve, "gurobi": gurobi.solve}

__all__ = ["BACKENDS", "Problem", "Result", "Row", "get"]


def get(name: str) -> Callable[..., Result]:
    """The solve function of the named backend."""
    try:
        return BACKENDS[name]
    except (KeyError, TypeError):
        raise ValueError(f"unknown solver backend {name!r}; "
                         f"choose one of {sorted(BACKENDS)}") from None
