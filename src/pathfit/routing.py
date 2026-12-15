"""Canonical candidate routes between two servers of the multi-homed Fat-Tree.

Only three route shapes exist, so routes are built directly from the node
naming of `pathfit.topology` instead of being searched for in the graph:

* same pod, 2 links: server - edge - server;
* same pod, 4 links: server - edge - aggregation - other edge - server;
* different pods, 6 links: server - edge - aggregation - core - aggregation -
  edge - server, both aggregation switches having the index of the core group.

Selection is greedy and deterministic. Shorter routes come first, a larger
bottleneck `residual_mbps` wins among routes of one length, and every route
whose bottleneck is not above `min_residual_mbps` is skipped. A missing link
counts as residual 0.

Tie-break. With h = degree / 2, every edge, aggregation and core index x has
the rank `(x - tie_break) % h`; among equal residuals the lower rank is tried
first, so `tie_break` rotates the starting index. Aggregation indices are
rotated by one more position per route already selected, which spreads the
routes of one call over the aggregation switches.

Budget. One alternative is one complete candidate route whose bottleneck is
evaluated. `search_budget` is the largest number of alternatives examined.
When another alternative would be needed after the budget is used up, the
search stops, keeps the best alternative already examined for the route in
progress and reports `exhausted_budget=True`. Ranking the access links of the
two servers (2h lookups) and the cores of one group (h cores, once per group)
is not charged to the budget.
"""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from numbers import Real

import networkx as nx

from pathfit.topology import Link, Node, link_key


Route = tuple[Node, ...]
DISJOINTNESS = ("link", "switch")
_SHAPES = {
    ("server", "edge", "server"),
    ("server", "edge", "aggregation", "edge", "server"),
    ("server", "edge", "aggregation", "core", "aggregation", "edge", "server"),
}


@dataclass(frozen=True)
class Search:
    """Result of `candidate_search`: the routes and how the search ended."""

    routes: tuple[Route, ...]
    examined: int
    exhausted_budget: bool


def route_links(route: Iterable[Node]) -> tuple[Link, ...]:
    """Normalized undirected links of a route, in travel order."""
    nodes = tuple(route)
    return tuple(link_key(left, right) for left, right in zip(nodes, nodes[1:]))


def is_canonical(graph: nx.Graph, route: Iterable[Node]) -> bool:
    """True when the route has one of the three shapes and every hop is a link of the graph."""
    nodes = tuple(route)
    if tuple(node[0] for node in nodes) not in _SHAPES or nodes[0] == nodes[-1]:
        return False
    if not all(graph.has_edge(left, right) for left, right in zip(nodes, nodes[1:])):
        return False
    same_pod = len({node[1] for node in nodes if node[0] != "core"}) == 1
    if len(nodes) == 5:
        return same_pod and nodes[1] != nodes[3]
    if len(nodes) == 7:
        core, climb, descent = nodes[3], nodes[2], nodes[4]
        return (nodes[0][1] != nodes[-1][1] and nodes[1][1] == climb[1] == nodes[0][1]
                and nodes[5][1] == descent[1] == nodes[-1][1]
                and climb[2] == descent[2] == core[1])
    return same_pod


def _keys(route: Route, disjointness: str) -> tuple:
    """What a route occupies: its links, or its intermediate switches."""
    return route_links(route) if disjointness == "link" else route[1:-1]


def are_disjoint(routes: Iterable[Iterable[Node]], disjointness: str = "link") -> bool:
    """True when no two routes share a link ("link") or an intermediate switch ("switch").

    Links are undirected, so a link used in opposite directions is shared.
    Link mode allows shared switches.
    """
    if disjointness not in DISJOINTNESS:
        raise ValueError(f"disjointness must be one of {DISJOINTNESS}, got {disjointness!r}")
    seen: set = set()
    for route in routes:
        keys = set(_keys(tuple(route), disjointness))
        if not seen.isdisjoint(keys):
            return False
        seen |= keys
    return True


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate(graph, source, destination, cap, disjointness, min_residual_mbps,
              tie_break, search_budget) -> int:
    """Check the arguments and return h, the number of access links of a server."""
    degree = graph.graph.get("degree")
    if not _is_int(degree) or degree < 2 or degree % 2:
        raise ValueError("graph must carry the even Fat-Tree degree in graph.graph['degree']")
    for name, node in (("source", source), ("destination", destination)):
        if not (isinstance(node, tuple) and len(node) == 3 and node[0] == "server"
                and node in graph):
            raise ValueError(f"{name} must be a server node of the graph, got {node!r}")
    if source == destination:
        raise ValueError("source and destination must be distinct servers")
    if disjointness not in DISJOINTNESS:
        raise ValueError(f"disjointness must be one of {DISJOINTNESS}, got {disjointness!r}")
    if cap is not None and (not _is_int(cap) or cap < 1):
        raise ValueError(f"cap must be an integer >= 1 or None, got {cap!r}")
    if search_budget is not None and (not _is_int(search_budget) or search_budget < 1):
        raise ValueError(f"search_budget must be an integer >= 1 or None, got {search_budget!r}")
    if not _is_int(tie_break):
        raise ValueError(f"tie_break must be an integer, got {tie_break!r}")
    if (isinstance(min_residual_mbps, bool) or not isinstance(min_residual_mbps, Real)
            or min_residual_mbps < 0):
        raise ValueError(f"min_residual_mbps must be a number >= 0, got {min_residual_mbps!r}")
    return degree // 2


def candidate_search(graph: nx.Graph, source: Node, destination: Node, *,
                     cap: int | None = None, disjointness: str = "link",
                     min_residual_mbps: float = 0.0, tie_break: int = 0,
                     search_budget: int | None = None) -> Search:
    """Select up to `cap` pairwise-disjoint canonical routes; see the module docstring.

    `cap` defaults to h and is clamped to h. The result also tells how many
    alternatives were examined and whether the budget ended the search.
    """
    half = _validate(graph, source, destination, cap, disjointness, min_residual_mbps,
                     tie_break, search_budget)
    limit = half if cap is None else min(cap, half)
    pod, other = source[1], destination[1]
    routes: list[Route] = []
    used: set = set()                             # links or switches of selected routes
    starts: set[Node] = set()                     # edge switches whose source access link is taken
    ends: set[Node] = set()                       # same for the destination access link
    cores: dict[int, list[Node]] = {}             # free usable cores per group, best first
    examined, spent = 0, False

    def residual(left: Node, right: Node) -> float:
        data = graph.get_edge_data(left, right)
        return data.get("residual_mbps", 0.0) if data else 0.0

    def ranked(scored: Iterable[tuple[float, int, Node]]) -> list[Node]:
        """Usable nodes by decreasing residual, then by tie-break rank of their index."""
        order = sorted((-value, (index - tie_break) % half, node) for value, index, node in scored)
        return [node for value, _, node in order if -value > min_residual_mbps]

    def access(server: Node) -> list[Node]:
        edges = [("edge", server[1], index) for index in range(half)]
        return ranked((residual(server, edge), edge[2], edge) for edge in edges)

    def free_cores(group: int) -> list[Node]:
        if group not in cores:
            climb, descent = ("aggregation", pod, group), ("aggregation", other, group)
            members = [("core", group, index) for index in range(half)]
            cores[group] = ranked((min(residual(climb, core), residual(core, descent)),
                                   core[2], core) for core in members)
        return cores[group]

    def examine(route: Route) -> float | None:
        """Bottleneck of a route; None when it is unusable or the budget is used up."""
        nonlocal examined, spent
        if search_budget is not None and examined >= search_budget:
            spent = True
            return None
        examined += 1
        if not used.isdisjoint(_keys(route, disjointness)):
            return None
        worst = min(residual(left, right) for left, right in zip(route, route[1:]))
        return worst if worst > min_residual_mbps else None

    def take(route: Route) -> None:
        routes.append(route)
        used.update(_keys(route, disjointness))
        starts.add(route[1])
        ends.add(route[-2])
        if len(route) == 7:
            cores[route[3][1]].remove(route[3])

    def best(options: Iterable[Route]) -> Route | None:
        """The examined option with the largest bottleneck; the earliest wins a tie."""
        choice, top = None, 0.0
        for route in options:
            worst = examine(route)
            if spent:
                break
            if worst is not None and (choice is None or worst > top):
                choice, top = route, worst
        return choice

    def aggregations() -> Iterator[int]:
        first = tie_break + len(routes)
        return ((first + step) % half for step in range(half))

    def within_pod(first: Node, last: Node) -> Iterator[Route]:
        for index in aggregations():
            yield (source, first, ("aggregation", pod, index), last, destination)

    def across_pods(first: Node, last: Node) -> Iterator[Route]:
        for index in aggregations():
            for core in free_cores(index)[:1]:
                yield (source, first, ("aggregation", pod, index), core,
                       ("aggregation", other, index), last, destination)

    def match(build: Callable[[Node, Node], Iterator[Route]]) -> None:
        """Give each free source edge the first free destination edge that yields a route."""
        for first in ups:
            if first in starts or first in used:
                continue
            for last in downs:
                if spent or len(routes) >= limit:
                    return
                if last == first or last in ends or last in used:
                    continue
                choice = best(build(first, last))
                if choice is not None:
                    take(choice)
                    break

    ups, downs = access(source), access(destination)
    if pod != other:
        match(across_pods)
    else:
        direct = []
        for edge in ups:
            worst = examine((source, edge, destination))
            if spent:
                break
            if worst is not None:
                direct.append((worst, (source, edge, destination)))
        for _, route in sorted(direct, key=lambda item: -item[0])[:limit]:
            take(route)
        match(within_pod)
    return Search(tuple(routes), examined, spent)


def candidate_routes(graph: nx.Graph, source: Node, destination: Node, *,
                     cap: int | None = None, disjointness: str = "link",
                     min_residual_mbps: float = 0.0, tie_break: int = 0,
                     search_budget: int | None = None) -> tuple[Route, ...]:
    """Routes of `candidate_search` for the same arguments."""
    return candidate_search(graph, source, destination, cap=cap, disjointness=disjointness,
                            min_residual_mbps=min_residual_mbps, tie_break=tie_break,
                            search_budget=search_budget).routes
