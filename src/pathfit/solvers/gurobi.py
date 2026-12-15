"""The Gurobi backend, through `gurobipy`.

`gurobipy` is imported inside `solve`, so the package works without it. A
missing package or licence raises a RuntimeError with `UNAVAILABLE`.

``DualReductions`` is switched off so that Gurobi reports an infeasible
program as INFEASIBLE instead of the undecided INF_OR_UNBD.
"""

from time import perf_counter

from .problem import Problem, Result, finite

NAME = "gurobi"
UNAVAILABLE = "the gurobi backend needs the gurobipy package and a licence"
_LICENCE_CODES = frozenset({10009, 10010})  # no licence; model too large for the licence


def solve(problem: Problem, *, time_limit_seconds: float | None = None,
          mip_gap: float = 0.0, seed: int = 0) -> Result:
    try:
        import gurobipy
        from gurobipy import GRB
    except ImportError as error:
        raise RuntimeError(UNAVAILABLE) from error
    problem.check()
    if problem.variables == 0:
        return Result("error", message="the program has no variables")
    try:
        environment = gurobipy.Env(empty=True)
        environment.setParam("OutputFlag", 0)
        environment.start()
    except gurobipy.GurobiError as error:
        raise RuntimeError(f"{UNAVAILABLE}: {error}") from error
    model = None
    started = perf_counter()
    try:
        model = gurobipy.Model(env=environment)
        model.setParam("DualReductions", 0)
        model.setParam("MIPGap", float(mip_gap))
        model.setParam("Seed", int(seed) % 2_000_000_000)
        if time_limit_seconds is not None:
            model.setParam("TimeLimit", float(time_limit_seconds))
        variables = [model.addVar(vtype=GRB.BINARY, obj=float(cost))
                     for cost in problem.objective]
        model.ModelSense = GRB.MINIMIZE
        model.update()
        for row in problem.rows:
            expression = gurobipy.LinExpr(list(row.coefficients),
                                          [variables[column] for column in row.columns])
            if row.lower == row.upper:
                model.addConstr(expression == row.lower)
                continue
            if row.upper != float("inf"):
                model.addConstr(expression <= row.upper)
            if row.lower != float("-inf"):
                model.addConstr(expression >= row.lower)
        model.optimize()
        seconds = perf_counter() - started
        code = model.Status
        if code == GRB.INFEASIBLE:
            return Result("infeasible", seconds=seconds, message="INFEASIBLE")
        found = model.SolCount > 0
        if code in (GRB.OPTIMAL, GRB.TIME_LIMIT) and found:
            return Result("optimal" if code == GRB.OPTIMAL else "feasible",
                          tuple(float(variable.X) for variable in variables),
                          objective=finite(model.ObjVal), bound=finite(model.ObjBound),
                          gap=finite(model.MIPGap), seconds=seconds,
                          message="OPTIMAL" if code == GRB.OPTIMAL else "TIME_LIMIT")
        if code == GRB.TIME_LIMIT:
            return Result("time_limit", bound=finite(model.ObjBound), seconds=seconds,
                          message="TIME_LIMIT")
        return Result("error", seconds=seconds, message=f"Gurobi ended with status {code}")
    except gurobipy.GurobiError as error:
        if getattr(error, "errno", None) in _LICENCE_CODES:
            raise RuntimeError(f"{UNAVAILABLE}: {error}") from error
        return Result("error", seconds=perf_counter() - started,
                      message=f"GurobiError: {error}")
    finally:
        if model is not None:
            model.dispose()
        environment.dispose()
