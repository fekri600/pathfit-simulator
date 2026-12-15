"""Replays recorded placements so a finished run can be checked independently."""

from ..model import Placement, Rejection, VirtualLink
from ..reservations import EPSILON
from ..routing import are_disjoint, is_canonical, route_links
from .base import Method


class Recorded(Method):
    """Applies the decisions of an earlier run instead of making its own.

    A link without a record is rejected, as it was in the earlier run. A
    recorded placement is checked before it is applied: its routes must be
    canonical routes between the link's servers and pairwise disjoint, and its
    traffic must not exceed its reservations. The ledger then refuses any
    placement that does not fit the remaining capacity. Only methods that
    reserve bandwidth for each link alone can be replayed this way.
    """

    def __init__(self, name: str, decisions: dict[str, dict], *, disjointness: str = "link"):
        self.name = name
        self.decisions = decisions
        self.disjointness = disjointness

    def place(self, link: VirtualLink, tie_break: int) -> Placement | Rejection:
        record = self.decisions.get(link.link_id)
        if record is None:
            return Rejection("recorded_rejection", link.link_id)
        routes = tuple(tuple(tuple(node) for node in route) for route in record["routes"])
        traffic = tuple(record["traffic_mbps"])
        reserved = tuple(record["reserved_mbps"])
        if not (len(routes) == len(traffic) == len(reserved)) or not routes:
            raise ValueError(f"{link.link_id}: recorded paths and rates do not match")
        for route in routes:
            if (route[0], route[-1]) != (link.source, link.destination) \
                    or not is_canonical(self.graph, route):
                raise ValueError(f"{link.link_id}: a recorded route is not valid for this link")
        if not are_disjoint(routes, self.disjointness):
            raise ValueError(f"{link.link_id}: recorded routes are not {self.disjointness}-disjoint")
        if any(rate < 0 or rate > hold + EPSILON for rate, hold in zip(traffic, reserved)):
            raise ValueError(f"{link.link_id}: recorded traffic exceeds its reservation")
        paths = tuple(route_links(route) for route in routes)
        self.ledger.hold(link.link_id, [(physical, hold, min(rate, hold))
                                        for path, hold, rate in zip(paths, reserved, traffic)
                                        for physical in path])
        return Placement(link, routes, paths, traffic, reserved, dict(record.get("detail", {})))
