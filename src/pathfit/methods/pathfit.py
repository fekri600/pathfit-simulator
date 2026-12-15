"""PathFit: reliability-weighted traffic over disjoint paths with one-failure protection."""

from ..experiment import Request, plan_pathfit
from ..model import Placement, Rejection, VirtualLink
from ..reliability import Provider, constant
from ..reservations import solve
from ..routing import candidate_search
from .base import Method


class PathFit(Method):
    name = "pathfit"

    def __init__(self, *, disjointness: str = "link", path_cap: int | None = None,
                 search_budget: int | None = None, failure_probability: Provider | None = None):
        self.disjointness = disjointness
        self.path_cap = path_cap
        self.search_budget = search_budget
        self.failure_probability = failure_probability or constant(0.0)

    def place(self, link: VirtualLink, tie_break: int) -> Placement | Rejection:
        search = candidate_search(self.graph, link.source, link.destination, cap=self.path_cap_for(link, self.path_cap),
                                  disjointness=self.disjointness, tie_break=tie_break,
                                  search_budget=self.search_budget)
        if len(search.routes) < 2:
            reason = "search_budget_exhausted" if search.exhausted_budget else "fewer_than_two_paths"
            return Rejection(reason, link.link_id)
        probabilities = tuple(self.failure_probability(route) for route in search.routes)
        if all(probability >= 1 for probability in probabilities):
            return Rejection("no_reliable_path", link.link_id)
        request = Request(link.source, link.destination, link.demand_mbps, 0.0, 1.0, link.link_id)
        lookup = dict(zip(search.routes, probabilities))
        embedding = plan_pathfit(self.graph, request, search.routes, lookup.__getitem__,
                                 lambda demand, lower, upper: solve(demand, lower, upper),
                                 disjointness=self.disjointness)
        if embedding is None:
            return Rejection("insufficient_capacity", link.link_id)
        self.ledger.hold(link.link_id, [
            (physical, reserved, traffic)
            for path, reserved, traffic in zip(embedding.links, embedding.reserved_mbps,
                                               embedding.traffic_mbps)
            for physical in path])
        return Placement(link, search.routes, embedding.links, embedding.traffic_mbps,
                         embedding.reserved_mbps, {"failure_probabilities": list(probabilities)})
