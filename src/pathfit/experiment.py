"""Online PathFit embedding from supplied requests, routes, and solver settings."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import pairwise
from math import fsum, isfinite

import networkx as nx

from .topology import Link, Node, link_key


Route = tuple[Node, ...]
DISJOINTNESS = ("link", "switch")
SURVIVABILITY = ("connectivity", "full_recovery")
ReservationSolver = Callable[
    [float, tuple[float, ...], tuple[float, ...]], Sequence[float] | None
]
EPSILON = 1e-9


@dataclass(frozen=True)
class Request:
    source: Node
    destination: Node
    demand_mbps: float
    arrival: float
    departure: float
    trace_id: str | None = None


@dataclass(frozen=True)
class Embedding:
    demand_mbps: float
    links: tuple[tuple[Link, ...], ...]
    traffic_mbps: tuple[float, ...]
    reserved_mbps: tuple[float, ...]


def plan_pathfit(
    graph: nx.Graph,
    request: Request,
    candidates: Sequence[Route],
    failure_probability: Callable[[Route], float],
    solve_reservations: ReservationSolver,
    *,
    disjointness: str = "switch",
) -> Embedding | None:
    """Evaluate Algorithm 1 before committing any capacity.

    ``disjointness`` is ``link`` when candidate routes may share a switch but
    no physical link, as in the paper, or ``switch`` for the stricter rule.
    """
    if disjointness not in DISJOINTNESS:
        raise ValueError("disjointness must be link or switch")
    if len(candidates) < 2:
        return None

    used_switches = set()
    used_links = set()
    path_links = []
    for route in candidates:
        if (len(route) < 3 or route[0] != request.source or route[-1] != request.destination
                or not nx.is_simple_path(graph, route)):
            raise ValueError("candidate route must connect the request endpoints")
        switches = set(route[1:-1])
        links = tuple(link_key(*edge) for edge in pairwise(route))
        if any(node[0] == "server" for node in switches):
            raise ValueError("candidate routes must be internally switch-disjoint")
        if disjointness == "switch" and used_switches.intersection(switches):
            raise ValueError("candidate routes must be internally switch-disjoint")
        if used_links.intersection(links):
            raise ValueError("candidate routes must be link-disjoint")
        used_switches.update(switches)
        used_links.update(links)
        path_links.append(links)

    probabilities = tuple(failure_probability(route) for route in candidates)
    if any(not 0 <= probability <= 1 for probability in probabilities):
        raise ValueError("path failure probabilities must be between zero and one")
    weights = tuple(1 - probability for probability in probabilities)
    total = fsum(weights)
    if total == 0:
        return None

    demand = request.demand_mbps
    lower = tuple(demand * (weight / total) for weight in weights)
    upper = tuple(min(demand, *(graph.edges[link]["residual_mbps"] for link in path))
                  for path in path_links)
    if (any(least > most + EPSILON for least, most in zip(lower, upper))
            or fsum(upper) - max(upper) + EPSILON < demand):
        return None

    solution = solve_reservations(demand, lower, upper)
    if solution is None:
        raise ValueError("reservation solver returned no solution within feasible bounds")
    reserved = tuple(solution)
    if len(reserved) != len(path_links) or any(
        not isfinite(value) or value < 0 or value < least - EPSILON or value > most + EPSILON
        for value, least, most in zip(reserved, lower, upper)
    ):
        raise ValueError("reservation solver returned invalid per-path bandwidth")
    if fsum(reserved) - max(reserved) + EPSILON < demand:
        raise ValueError("reservation solver did not protect full demand against one failure")
    return Embedding(demand, tuple(path_links), lower, reserved)


def split_join_cost(
    embedding: Embedding, *, offload_limit: int, software_penalty: float,
    split_factor: float = 10, join_factor: float = 10,
) -> float:
    """Evaluate the manuscript cost equations using the supplied offload settings."""
    if offload_limit < 0 or not isfinite(software_penalty) or software_penalty < 0:
        raise ValueError("offload limit and software penalty must be finite and nonnegative")
    paths = len(embedding.links)
    hardware = min(paths, offload_limit)
    split = split_factor * hardware + software_penalty * (paths - hardware)**2
    join = join_factor * fsum(traffic**2 for traffic in embedding.traffic_mbps)
    return split + join


@dataclass(frozen=True)
class Recovery:
    full_recovery_fraction: float | None
    bandwidth_restored_fraction: float | None
    connectivity_fraction: float | None = None


def recovery_metrics(flows: Iterable[tuple[float, float]]) -> Recovery:
    """Report full-flow survival and demand-weighted restoration separately."""
    count = full = 0
    requested = delivered = 0.0
    for demand, served in flows:
        if not isfinite(demand) or demand <= 0 or not isfinite(served) or served < 0:
            raise ValueError("recovery observations need positive demand and nonnegative delivery")
        count += 1
        full += served + EPSILON >= demand
        requested += demand
        delivered += min(served, demand)
    return Recovery(full / count, delivered / requested) if count else Recovery(None, None)


def recovery_curve(cohort: Sequence[Embedding], failures: Sequence[Link]) -> tuple[Recovery, ...]:
    failed = set()

    def measure() -> Recovery:
        served = recovery_metrics(
            (embedding.demand_mbps,
             fsum(rate for path, rate in zip(embedding.links, embedding.reserved_mbps)
                  if failed.isdisjoint(path)))
            for embedding in cohort
        )
        connected = sum(any(failed.isdisjoint(path) for path in embedding.links)
                        for embedding in cohort)
        return Recovery(served.full_recovery_fraction, served.bandwidth_restored_fraction,
                        connected / len(cohort) if cohort else None)

    points = [measure()]
    for pair in failures:
        link = link_key(*pair)
        if link in failed:
            raise ValueError("a failure sequence must add a distinct link at each step")
        failed.add(link)
        points.append(measure())
    return tuple(points)


def survivability(cohort: Sequence[Embedding], failures: Sequence[Link]) -> tuple[float | None, ...]:
    return tuple(point.full_recovery_fraction for point in recovery_curve(cohort, failures))


@dataclass(frozen=True)
class Result:
    evaluated: int
    admitted: int
    snapshot_admitted: int
    survivability: tuple[float | None, ...]
    split_join_cost: float
    bandwidth_restored_fraction: tuple[float | None, ...] = ()
    connectivity_fraction: tuple[float | None, ...] = ()
    full_recovery_fraction: tuple[float | None, ...] = ()
    survivability_metric: str = "full_recovery"

    @property
    def acceptance_ratio(self) -> float | None:
        return self.admitted / self.evaluated if self.evaluated else None


def simulate_pathfit(
    graph: nx.Graph,
    requests: Iterable[Request],
    *,
    routes_for: Callable[[Request], Sequence[Route]],
    failure_probability: Callable[[Route], float],
    solve_reservations: ReservationSolver,
    failure_sequence: Sequence[Link],
    snapshot_time: float,
    cost_for: Callable[[Request, Embedding], float],
    disjointness: str = "switch",
    survivability_metric: str = "full_recovery",
) -> Result:
    """Evaluate an arrival-ordered trace and a supplied failure snapshot."""
    def plan(request: Request) -> Embedding | None:
        return plan_pathfit(graph, request, routes_for(request), failure_probability,
                            solve_reservations, disjointness=disjointness)

    return evaluate_trace(graph, requests, plan=plan, failure_sequence=failure_sequence,
                          snapshot_time=snapshot_time, cost_for=cost_for,
                          survivability_metric=survivability_metric)


def evaluate_trace(
    graph: nx.Graph,
    requests: Iterable[Request],
    *,
    plan: Callable[[Request], Embedding | None],
    failure_sequence: Sequence[Link],
    snapshot_time: float,
    cost_for: Callable[[Request, Embedding], float],
    survivability_metric: str = "full_recovery",
) -> Result:
    """Run the trace, then fail the listed links one by one on the snapshot cohort.

    ``survivability_metric`` selects the curve reported as ``survivability``:
    ``connectivity`` counts a link that keeps at least one embedded path, as in
    the paper; ``full_recovery`` counts a link only while its surviving
    reservations still cover the full demand. Both curves are always returned.
    """
    if survivability_metric not in SURVIVABILITY:
        raise ValueError("survivability metric must be connectivity or full_recovery")
    if not isfinite(snapshot_time):
        raise ValueError("snapshot time must be finite")
    if any(not graph.has_edge(*link) for link in failure_sequence):
        raise ValueError("failure sequence contains an unknown physical link")
    if len({link_key(*link) for link in failure_sequence}) != len(failure_sequence):
        raise ValueError("failure sequence contains a duplicate link")

    departures = []
    active = {}
    cohort = []
    evaluated = admitted = 0
    total_cost = 0.0
    previous_arrival = -float("inf")

    def update_capacity(embedding: Embedding, direction: int) -> None:
        for path, reserved in zip(embedding.links, embedding.reserved_mbps):
            for link in path:
                edge = graph.edges[link]
                residual = edge["residual_mbps"] + direction * reserved
                edge["residual_mbps"] = min(edge["capacity_mbps"], max(0.0, residual))

    try:
        for request in requests:
            if (not all(map(isfinite, (request.demand_mbps, request.arrival, request.departure)))
                    or request.demand_mbps <= 0 or request.departure <= request.arrival
                    or request.arrival < previous_arrival):
                raise ValueError("requests must have valid demands, lifetimes, and arrival order")
            endpoints = (request.source, request.destination)
            if request.source == request.destination or any(
                node not in graph or node[0] != "server" for node in endpoints
            ):
                raise ValueError("request endpoints must be distinct substrate servers")
            previous_arrival = request.arrival
            while departures and departures[0][0] <= request.arrival:
                _, request_id = heappop(departures)
                update_capacity(active.pop(request_id), 1)

            evaluated += 1
            embedding = plan(request)
            if embedding is None:
                continue
            cost = cost_for(request, embedding)
            if not isfinite(cost) or cost < 0:
                raise ValueError("split/join cost must be finite and nonnegative")
            update_capacity(embedding, -1)
            active[evaluated] = embedding
            heappush(departures, (request.departure, evaluated))
            admitted += 1
            total_cost += cost
            if request.arrival <= snapshot_time < request.departure:
                cohort.append(embedding)
    finally:
        for embedding in active.values():
            update_capacity(embedding, 1)

    recovery = recovery_curve(cohort, failure_sequence)
    connectivity = tuple(point.connectivity_fraction for point in recovery)
    full = tuple(point.full_recovery_fraction for point in recovery)
    return Result(evaluated, admitted, len(cohort),
                  connectivity if survivability_metric == "connectivity" else full, total_cost,
                  tuple(point.bandwidth_restored_fraction for point in recovery),
                  connectivity, full, survivability_metric)
