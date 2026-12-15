"""Full backup scheme: a primary route and a dedicated backup route per virtual link.

Choices this implementation makes where the scheme leaves them open:

* Route choice. The two routes come from one `candidate_search` call with
  ``cap=2``: pairwise disjoint canonical routes, shortest first, the larger
  bottleneck first among routes of one length and ties rotated by
  `tie_break`. Only routes on which every link still has the whole demand free
  are considered. The first route is the primary, the second the backup.
* Capacity. The primary holds the demand as reserved bandwidth and as
  traffic. The backup holds the demand as reserved bandwidth without traffic,
  for this virtual link alone; it is never shared.
* Rejection. A link is rejected with "search_budget_exhausted" when the search
  budget ended before two routes were found, with "fewer_than_two_paths" on a
  topology whose servers have one access link, and with "insufficient_capacity"
  otherwise.

After failures the link receives its demand while the primary or the backup
lost no link, which is what `Method.delivered` computes from the placement.
"""

from math import nextafter

from ..model import Placement, Rejection, VirtualLink
from ..routing import candidate_search, route_links
from .base import Method


class FullBackup(Method):
    name = "fbs"

    def __init__(self, *, disjointness: str = "link", search_budget: int | None = None):
        self.disjointness = disjointness
        self.search_budget = search_budget

    def place(self, link: VirtualLink, tie_break: int) -> Placement | Rejection:
        demand = link.demand_mbps
        # The search keeps routes whose bottleneck is above the threshold, so
        # the next number below the demand admits a residual equal to it.
        search = candidate_search(self.graph, link.source, link.destination, cap=2,
                                  disjointness=self.disjointness,
                                  min_residual_mbps=max(0.0, nextafter(demand, 0.0)),
                                  tie_break=tie_break, search_budget=self.search_budget)
        if len(search.routes) < 2:
            if search.exhausted_budget:
                return Rejection("search_budget_exhausted", link.link_id)
            # Every server has degree / 2 access links, so only the smallest
            # topology lacks two routes; otherwise the routes lack free capacity.
            return Rejection("insufficient_capacity" if self.graph.graph["degree"] >= 4
                             else "fewer_than_two_paths", link.link_id)
        primary, backup = paths = tuple(route_links(route) for route in search.routes)
        self.ledger.hold(link.link_id, [(physical, demand, demand) for physical in primary]
                         + [(physical, demand, 0.0) for physical in backup])
        return Placement(link, search.routes, paths, (demand, 0.0), (demand, demand),
                         {"roles": ["primary", "backup"]})
