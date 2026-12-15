"""SiMPLE-OP: multi-path link embedding solved as a 0-1 linear program.

Benchmark source: "Multi-Path Link Embedding for Survivability in Virtual
Networks", IEEE Transactions on Network and Service Management, 2016,
DOI 10.1109/TNSM.2016.2558598. A virtual link with demand D is split over
k >= 2 link-disjoint substrate paths that each reserve D / (k - 1), so the
k - 1 paths left after any one path fails still carry D. The reserved total,
k * D / (k - 1), falls as k grows.

One program is solved per arriving request, for all its links jointly,
against the residual capacities at that moment and without knowledge of
later arrivals.

Adaptations from the original formulation
-----------------------------------------
* Node mapping is fixed. The workload gives each virtual link its two
  servers, so the node-mapping variables, the one-node-per-virtual-node
  constraint and the node capacity constraint of the original are constants
  and are left out.
* The program is restricted to a path pool. The original chooses among all
  substrate paths. Here each virtual link chooses among a pool of canonical
  Fat-Tree routes: `candidate_search` is called ``pool_rounds`` times with
  tie-break values ``tie_break + link position + round`` and the distinct
  routes are kept in order of first appearance, up to ``path_pool``. The
  search skips routes whose bottleneck residual is below the smallest share
  the link could reserve, D / (K - 1) with K = min(max_paths, path_pool,
  degree / 2), because a server has degree / 2 access links and no solution
  can use such a route. A link left with fewer than two routes is rejected
  with "insufficient_capacity" when the thin routes would have made two, and
  with "fewer_than_two_paths" otherwise. A
  solution is optimal over the pools only, never over all paths; every
  placement says so with ``detail["restricted_to_path_pool"]``. Routes of
  one round are pairwise link-disjoint, routes of different rounds may
  overlap, so the program carries explicit disjointness rows.
* The objective is simplified. The original sums a split-and-join cost, a
  switching cost and a link cost that multiplies the reserved bandwidth by
  the load-balancing factor capacity / residual and adds a weighted delay.
  Here the link cost is the reserved bandwidth times the number of physical
  links of the route, without the load-balancing factor; the ``split``
  weight charges each used path and the ``hops`` weight each physical link
  of a used route. This objective only steers the program. The split and
  join cost the simulator reports is computed by the engine from the
  placements and is separate.

Program
-------
For virtual link i with demand D_i and pool P_i, and K_i = min(max_paths,
|P_i|):

* y[i,k] in {0,1}, k = 2..K_i: link i uses k paths;
* x[i,p,k] in {0,1}, p in P_i, k = 2..K_i: route p carries link i, which
  uses k paths.

minimize    sum over i,p,k of
            (bandwidth * D_i / (k - 1) * links(p) + split + hops * links(p)) * x[i,p,k]

subject to  sum over k of y[i,k] = 1                           for each i
            sum over p of x[i,p,k] = k * y[i,k]                for each i, k
            sum over k and p containing e of x[i,p,k] <= 1     for each i, physical link e
            sum over i, k and p containing e of
                D_i / (k - 1) * x[i,p,k] <= residual(e)        for each physical link e

Result
------
The chosen routes of a link are ordered by length, then by pool position.
All k reserve D / (k - 1). The first k - 1 are the working paths and carry
D / (k - 1) each; the last one, the longest, is the standby path and carries
no traffic until a working path fails.

Every solution is checked by `validate`, which recomputes the constraints in
plain Python from the chosen routes, before the ledger is touched. When the
time limit ends the search with a feasible point, that point is placed with
``detail["status"] = "time_limit_feasible"``. A backend error raises; no
heuristic is ever substituted.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from math import fsum, inf

from .. import solvers
from ..model import Placement, Rejection, Route, VirtualLink, VirtualRequest
from ..routing import are_disjoint, candidate_search, is_canonical, route_links
from ..solvers.problem import Problem, Result, Row, finite
from ..topology import Link
from .base import Method

WEIGHTS = {"bandwidth": 1.0, "split": 0.0, "hops": 0.0}
TOLERANCE = 1e-9
_INTEGRALITY = 1e-6


@dataclass(frozen=True)
class Formulation:
    """The program of one request and the meaning of its columns."""

    problem: Problem
    y: dict[tuple[int, int], int]          # (link position, k) -> column
    x: dict[tuple[int, int, int], int]     # (link position, pool position, k) -> column


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def path_limit(pool_size: int, max_paths: int | None) -> int:
    """K_i: the largest number of paths a link with this pool may use."""
    return pool_size if max_paths is None else min(max_paths, pool_size)


def formulate(links: Sequence[VirtualLink], pools: Sequence[Sequence[Route]],
              residual: Callable[[Link], float], *, max_paths: int | None = None,
              weights: Mapping[str, float] = WEIGHTS) -> Formulation:
    """Build the program of the module docstring."""
    objective: list[float] = []
    rows: list[Row] = []
    y: dict[tuple[int, int], int] = {}
    x: dict[tuple[int, int, int], int] = {}
    load: dict[Link, tuple[list[int], list[float]]] = {}
    for position, (link, pool) in enumerate(zip(links, pools)):
        paths = [route_links(route) for route in pool]
        sizes = range(2, path_limit(len(pool), max_paths) + 1)
        for k in sizes:
            y[position, k] = len(objective)
            objective.append(0.0)
        users: dict[Link, list[int]] = {}
        for index, path in enumerate(paths):
            for k in sizes:
                column = x[position, index, k] = len(objective)
                share = link.demand_mbps / (k - 1)
                objective.append(weights["bandwidth"] * share * len(path) + weights["split"]
                                 + weights["hops"] * len(path))
                for physical in path:
                    users.setdefault(physical, []).append(column)
                    columns, shares = load.setdefault(physical, ([], []))
                    columns.append(column)
                    shares.append(share)
        rows.append(Row(tuple(y[position, k] for k in sizes), (1.0,) * len(sizes), 1.0, 1.0))
        for k in sizes:
            chosen = tuple(x[position, index, k] for index in range(len(pool)))
            rows.append(Row(chosen + (y[position, k],), (1.0,) * len(chosen) + (-float(k),),
                            0.0, 0.0))
        for physical, columns in users.items():
            if len(columns) > len(sizes):          # more than one route crosses the link
                rows.append(Row(tuple(columns), (1.0,) * len(columns), -inf, 1.0))
    for physical, (columns, shares) in load.items():
        rows.append(Row(tuple(columns), tuple(shares), -inf, float(residual(physical))))
    return Formulation(Problem(tuple(objective), tuple(rows)), y, x)


def decode(formulation: Formulation, values: Sequence[float],
           pools: Sequence[Sequence[Route]]) -> list[tuple[Route, ...]]:
    """The routes each link uses in a solver point, ordered working paths first.

    Raises RuntimeError when the point is not a 0-1 point of the program's
    shape: a fractional value, no or several path counts for a link, or a
    number of routes that differs from the path count.
    """
    if values is None or len(values) != formulation.problem.variables:
        raise RuntimeError("the solver returned a point of the wrong size")
    bits = []
    for column, value in enumerate(values):
        nearest = round(value)
        if nearest not in (0, 1) or abs(value - nearest) > _INTEGRALITY:
            raise RuntimeError(f"the solver returned the non-binary value {value!r} "
                               f"for column {column}")
        bits.append(nearest)
    selections = []
    for position, pool in enumerate(pools):
        counts = [k for (owner, k), column in formulation.y.items()
                  if owner == position and bits[column]]
        used = [(index, k) for (owner, index, k), column in formulation.x.items()
                if owner == position and bits[column]]
        if len(counts) != 1:
            raise RuntimeError(f"link {position}: the solver point selects {len(counts)} "
                               f"path counts instead of one")
        if len(used) != counts[0] or any(k != counts[0] for _, k in used):
            raise RuntimeError(f"link {position}: the solver point selects {len(used)} routes "
                               f"for the path count {counts[0]}")
        order = sorted((len(pool[index]), index) for index, _ in used)
        selections.append(tuple(pool[index] for _, index in order))
    return selections


def reserved_share(link: VirtualLink, paths: int) -> float:
    """Bandwidth each of the link's paths reserves."""
    return link.demand_mbps / (paths - 1)


def cost(links: Sequence[VirtualLink], selections: Sequence[Sequence[Route]],
         weights: Mapping[str, float] = WEIGHTS) -> float:
    """Objective value of the chosen routes, recomputed without the program."""
    terms = []
    for link, routes in zip(links, selections):
        share = reserved_share(link, len(routes))
        for route in routes:
            hops = len(route) - 1
            terms.append(weights["bandwidth"] * share * hops + weights["split"]
                         + weights["hops"] * hops)
    return fsum(terms)


def validate(graph, links: Sequence[VirtualLink], pools: Sequence[Sequence[Route]],
             selections: Sequence[Sequence[Route]], residual: Callable[[Link], float], *,
             max_paths: int | None = None, tolerance: float = TOLERANCE) -> None:
    """Check chosen routes against every constraint; raise RuntimeError on a violation.

    Works from the routes alone and shares nothing with `formulate`.
    """
    if not len(links) == len(pools) == len(selections):
        raise RuntimeError("the solution does not cover every link of the request")
    load: dict[Link, list[float]] = {}
    for link, pool, routes in zip(links, pools, selections):
        name = f"link {link.link_id!r}"
        count = len(routes)
        if count < 2:
            raise RuntimeError(f"{name}: {count} paths selected, at least two are needed")
        if count > path_limit(len(pool), max_paths):
            raise RuntimeError(f"{name}: {count} paths selected, above the limit")
        if len(set(routes)) != count:
            raise RuntimeError(f"{name}: a route is selected twice")
        for route in routes:
            if route not in pool:
                raise RuntimeError(f"{name}: a selected route is not in the path pool")
            if ({route[0], route[-1]} != {link.source, link.destination}
                    or not is_canonical(graph, route)):
                raise RuntimeError(f"{name}: a selected route does not join the link's servers")
        if not are_disjoint(routes, "link"):
            raise RuntimeError(f"{name}: the selected routes share a physical link")
        share = reserved_share(link, count)
        for lost in range(count):
            left = fsum(share for index in range(count) if index != lost)
            if left < link.demand_mbps - tolerance:
                raise RuntimeError(f"{name}: {left} Mbps remain after a path failure, "
                                   f"below the demand of {link.demand_mbps} Mbps")
        for route in routes:
            for physical in route_links(route):
                load.setdefault(physical, []).append(share)
    for physical, shares in load.items():
        if fsum(shares) > residual(physical) + tolerance:
            raise RuntimeError(f"physical link {physical}: the solution reserves "
                               f"{fsum(shares)} Mbps, available {residual(physical)} Mbps")


class SimpleOp(Method):
    """The path-pool restricted SiMPLE-OP program, one solve per request.

    ``backend`` is "highs", "gurobi" or a solve function with the signature of
    `pathfit.solvers`. ``max_paths`` of None leaves the pool size as the only
    limit on the paths of a link. ``statistics`` counts the outcome of every
    request and adds up the solver time.
    """

    name = "simple_op"

    def __init__(self, *, backend: str | Callable[..., Result] = "highs",
                 time_limit_seconds: float | None = 30, mip_gap: float = 0.0,
                 max_paths: int | None = None, path_pool: int = 4, pool_rounds: int = 2,
                 weights: Mapping[str, float] | None = None,
                 search_budget: int | None = None, seed: int = 0):
        if not _is_int(path_pool) or path_pool < 2:
            raise ValueError(f"path_pool must be an integer >= 2, got {path_pool!r}")
        if not _is_int(pool_rounds) or pool_rounds < 1:
            raise ValueError(f"pool_rounds must be an integer >= 1, got {pool_rounds!r}")
        if max_paths is not None and (not _is_int(max_paths) or max_paths < 2):
            raise ValueError(f"max_paths must be an integer >= 2 or None, got {max_paths!r}")
        if time_limit_seconds is not None and not time_limit_seconds > 0:
            raise ValueError(f"time_limit_seconds must be positive or None, "
                             f"got {time_limit_seconds!r}")
        if not mip_gap >= 0:
            raise ValueError(f"mip_gap must be >= 0, got {mip_gap!r}")
        if not _is_int(seed):
            raise ValueError(f"seed must be an integer, got {seed!r}")
        merged = dict(WEIGHTS)
        for key, value in (weights or {}).items():
            if key not in WEIGHTS:
                raise ValueError(f"unknown weight {key!r}; choose from {sorted(WEIGHTS)}")
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not 0 <= value < inf:
                raise ValueError(f"weight {key!r} must be a finite number >= 0, got {value!r}")
            merged[key] = float(value)
        if callable(backend):
            self._solve = backend
            self.backend = getattr(backend, "__name__", "custom")
        else:
            self._solve = solvers.get(backend)
            self.backend = backend
        self.time_limit_seconds = time_limit_seconds
        self.mip_gap = mip_gap
        self.max_paths = max_paths
        self.path_pool = path_pool
        self.pool_rounds = pool_rounds
        self.weights = merged
        self.search_budget = search_budget
        self.seed = seed
        self.statistics = {"counts": {}, "solves": 0, "solve_seconds": 0.0}

    # ---- pools

    def build_pool(self, link: VirtualLink, tie_break: int, *,
                   wide_enough: bool = True) -> tuple[tuple[Route, ...], bool]:
        """The candidate routes of one link, and whether a search ran out of budget.

        With ``wide_enough`` false, routes too thin for the link's smallest
        share are kept; this only tells a lack of routes from a lack of capacity.
        """
        pool: list[Route] = []
        exhausted = False
        most = path_limit(min(self.path_pool, self.graph.graph["degree"] // 2), self.max_paths)
        floor = max(0.0, link.demand_mbps / max(1, most - 1) - TOLERANCE) if wide_enough else 0.0
        for round_number in range(self.pool_rounds):
            search = candidate_search(self.graph, link.source, link.destination,
                                      cap=self.path_pool, disjointness="link",
                                      min_residual_mbps=floor,
                                      tie_break=tie_break + round_number,
                                      search_budget=self.search_budget)
            exhausted = exhausted or search.exhausted_budget
            for route in search.routes:
                if route not in pool and len(pool) < self.path_pool:
                    pool.append(route)
        return tuple(pool), exhausted

    # ---- placement

    def place(self, link: VirtualLink, tie_break: int) -> Placement | Rejection:
        """Embed one link as a request of its own."""
        result = self.place_request(VirtualRequest(link.link_id, 0.0, inf, (link,)), tie_break)
        return result if isinstance(result, Rejection) else result[0]

    def place_request(self, request: VirtualRequest,
                      tie_break: int) -> list[Placement] | Rejection:
        links = request.links
        if not links:
            return []
        pools = []
        for offset, link in enumerate(links):
            pool, exhausted = self.build_pool(link, tie_break + offset)
            if len(pool) < 2:
                if exhausted:
                    reason = "search_budget_exhausted"
                elif len(self.build_pool(link, tie_break + offset, wide_enough=False)[0]) >= 2:
                    reason = "insufficient_capacity"
                else:
                    reason = "fewer_than_two_paths"
                self._count(reason)
                return Rejection(reason, link.link_id)
            pools.append(pool)
        residual = self.ledger.residual
        formulation = formulate(links, pools, residual, max_paths=self.max_paths,
                                weights=self.weights)
        result = self._solve(formulation.problem, time_limit_seconds=self.time_limit_seconds,
                             mip_gap=self.mip_gap, seed=self.seed)
        self.statistics["solves"] += 1
        self.statistics["solve_seconds"] += float(result.seconds)
        if result.status == "infeasible":
            self._count("infeasible")
            return Rejection("insufficient_capacity")
        if result.status == "time_limit":
            self._count("solver_time_limit")
            return Rejection("solver_time_limit")
        if result.status not in ("optimal", "feasible"):
            self._count("error")
            raise RuntimeError(f"the {self.backend} backend failed with status "
                               f"{result.status!r}: {result.message}")
        try:
            selections = decode(formulation, result.values, pools)
            validate(self.graph, links, pools, selections, residual, max_paths=self.max_paths)
        except RuntimeError as error:
            self._count("invalid_solution")
            raise RuntimeError(f"the {self.backend} backend returned a point that fails "
                               f"validation: {error}") from error
        status = "optimal" if result.status == "optimal" else "time_limit_feasible"
        self._count(status)
        facts = {
            "backend": self.backend,
            "status": status,
            "objective": cost(links, selections, self.weights),
            "solver_objective": finite(result.objective),
            "best_bound": finite(result.bound),
            "gap": finite(result.gap),
            "solve_seconds": float(result.seconds),
            "time_limit_hit": result.status == "feasible",
            "time_limit_seconds": self.time_limit_seconds,
            "mip_gap": self.mip_gap,
            "variables": formulation.problem.variables,
            "constraints": len(formulation.problem.rows),
            "pool_sizes": [len(pool) for pool in pools],
            "weights": dict(self.weights),
            "restricted_to_path_pool": True,
        }
        placements = []
        for link, pool, routes in zip(links, pools, selections):
            count = len(routes)
            share = reserved_share(link, count)
            paths = tuple(route_links(route) for route in routes)
            traffic = (share,) * (count - 1) + (0.0,)
            self.ledger.hold(link.link_id, [
                (physical, share, carried)
                for path, carried in zip(paths, traffic) for physical in path])
            placements.append(Placement(link, routes, paths, traffic, (share,) * count, {
                **facts, "paths_used": count, "standby_path": count - 1,
                "pool_size": len(pool)}))
        return placements

    # ---- checkpoint

    def state(self) -> dict:
        return {"statistics": {**self.statistics, "counts": dict(self.statistics["counts"])}}

    def load_state(self, state: dict) -> None:
        saved = state.get("statistics")
        if saved:
            self.statistics = {**saved, "counts": dict(saved["counts"])}

    def _count(self, status: str) -> None:
        counts = self.statistics["counts"]
        counts[status] = counts.get(status, 0) + 1
