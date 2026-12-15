"""The HiGHS backend, through `scipy.optimize.milp`.

SciPy reports five outcomes: 0 optimal, 1 iteration or time limit reached,
2 infeasible, 3 unbounded and 4 other. Outcome 1 says nothing about a
solution, so the presence of a point decides between ``feasible`` and
``time_limit``. A 0-1 program cannot be unbounded, so outcomes 3 and 4 are
errors.

`scipy.optimize.milp` has no random-seed option; HiGHS runs with its fixed
default seed and ``seed`` is accepted only to keep the backends alike.
"""

from time import perf_counter

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csr_array

from .problem import Problem, Result, finite

NAME = "highs"


def solve(problem: Problem, *, time_limit_seconds: float | None = None,
          mip_gap: float = 0.0, seed: int = 0) -> Result:
    problem.check()
    count = problem.variables
    if count == 0:
        return Result("error", message="the program has no variables")
    data, columns, pointers = [], [], [0]
    for row in problem.rows:
        data.extend(row.coefficients)
        columns.extend(row.columns)
        pointers.append(len(data))
    constraints = []
    if problem.rows:
        matrix = csr_array((np.array(data, dtype=float), np.array(columns, dtype=np.int32),
                            np.array(pointers, dtype=np.int32)),
                           shape=(len(problem.rows), count))
        constraints.append(LinearConstraint(matrix,
                                            np.array([row.lower for row in problem.rows]),
                                            np.array([row.upper for row in problem.rows])))
    options = {"disp": False, "mip_rel_gap": float(mip_gap)}
    if time_limit_seconds is not None:
        options["time_limit"] = float(time_limit_seconds)
    started = perf_counter()
    try:
        outcome = milp(np.array(problem.objective, dtype=float), integrality=np.ones(count),
                       bounds=Bounds(0, 1), constraints=constraints, options=options)
    except Exception as error:  # the caller turns an error result into a RuntimeError
        return Result("error", seconds=perf_counter() - started,
                      message=f"{type(error).__name__}: {error}")
    seconds = perf_counter() - started
    message = str(getattr(outcome, "message", ""))
    point = getattr(outcome, "x", None)
    facts = dict(objective=finite(getattr(outcome, "fun", None)),
                 bound=finite(getattr(outcome, "mip_dual_bound", None)),
                 gap=finite(getattr(outcome, "mip_gap", None)),
                 seconds=seconds, message=message)
    code = getattr(outcome, "status", None)
    if code == 2:
        return Result("infeasible", seconds=seconds, message=message)
    if code == 0 and point is not None:
        return Result("optimal", tuple(float(value) for value in point), **facts)
    if code == 1 and point is not None:
        return Result("feasible", tuple(float(value) for value in point), **facts)
    if code == 1:
        return Result("time_limit", bound=facts["bound"], seconds=seconds, message=message)
    return Result("error", seconds=seconds,
                  message=f"HiGHS ended with status {code!r}: {message}")
