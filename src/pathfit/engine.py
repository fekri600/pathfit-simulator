"""The event engine: online arrivals and departures for one embedding method."""

from collections import Counter
from collections.abc import Iterable, Sequence
from heapq import heappop, heappush
from math import isfinite
from time import perf_counter

import networkx as nx

from . import failures as failure_analysis
from .cost import CostModel
from .ledger import Ledger
from .methods.base import Method
from .model import Placement, Rejection, VirtualLink, VirtualRequest
from .routing import route_links
from .smartnic import COST_NAMES, REJECTION, Fleet
from .topology import Link

ADMISSION = ("request", "link")
SURVIVABILITY = ("connectivity", "full_recovery")
COST_PATHS = ("selected", "active")
STATE_VERSION = 1


class Simulation:
    """One method on one substrate, fed requests in arrival order.

    Departures due at or before an arrival are released first. A request is
    admitted only when every one of its links is placed (``admission`` =
    ``request``) or link by link (``link``). At the snapshot
    time the admitted links that are still active are frozen as the cohort and
    the failure sequence is applied to them; arrivals and departures then
    continue. Without a snapshot time the cohort is frozen after the last
    arrival, before anything else departs.
    """

    def __init__(self, graph: nx.Graph, method: Method, *, cost: CostModel | None = None,
                 cost_overrides: dict | None = None, cost_paths: str = "selected",
                 admission: str = "request", survivability: str = "connectivity",
                 snapshot_time: float | None = None, failures: Sequence[Link] = (),
                 tie_break_seed: int = 0, smartnic: Fleet | None = None, clock=perf_counter):
        if admission not in ADMISSION:
            raise ValueError("admission must be request or link")
        if survivability not in SURVIVABILITY:
            raise ValueError("survivability must be connectivity or full_recovery")
        if cost_paths not in COST_PATHS:
            raise ValueError("cost paths must be selected or active")
        if snapshot_time is not None and not isfinite(snapshot_time):
            raise ValueError("snapshot time must be finite")
        self.graph, self.method = graph, method
        self.ledger = Ledger(graph)
        method.start(graph, self.ledger)
        self.smartnic = smartnic
        if smartnic is not None and smartnic.enforce == "cap":
            method.link_path_cap = smartnic.path_cap
        self.cost, self.cost_overrides = cost, dict(cost_overrides or {})
        self.cost_paths, self.admission, self.survivability = cost_paths, admission, survivability
        self.snapshot_time, self.failures = snapshot_time, tuple(failures)
        self.tie_break_seed, self.clock = tie_break_seed, clock
        self.cost_problem = None
        if cost is not None:
            if smartnic is not None and "kappa" in cost.parameters:
                raise ValueError("cost.parameters must not define kappa when a smartnic "
                                 "section is present; each server's offload limit is used")
            known = COST_NAMES if smartnic is not None else ()
            missing = cost.missing((*self.cost_overrides, *known))
            if missing:
                self.cost_problem = f"cost formulas use undefined names: {', '.join(missing)}"
        self.active: dict[str, list[Placement]] = {}
        self.departures: list[tuple[float, int, str]] = []
        self.counts = Counter()
        self.sums = Counter()
        self.rejections = Counter()
        self.path_counts = Counter()
        self.consumed = 0
        self.last_arrival = None
        self.peak_active_links = 0
        self.active_links = 0
        self.frozen = None
        self.observer = None  # called with each placement of an admitted request

    # -- events ---------------------------------------------------------------

    def offer(self, request: VirtualRequest) -> bool:
        """Process one arriving request and report whether it was admitted."""
        self._check(request)
        if self.frozen is None and self.snapshot_time is not None \
                and request.arrival > self.snapshot_time:
            self._freeze(self.snapshot_time)
        self._release_until(request.arrival)
        self.last_arrival = request.arrival
        tie_break = self.tie_break_seed + 7919 * self.consumed
        self.consumed += 1
        self.counts["submitted_requests"] += 1
        self.counts["submitted_links"] += len(request.links)
        self.sums["offered_demand_mbps"] += sum(link.demand_mbps for link in request.links)

        parts = [request] if self.admission == "request" else [
            VirtualRequest(link.link_id, request.arrival, request.departure, (link,))
            for link in request.links]
        placements = []
        for offset, part in enumerate(parts):
            if self.smartnic is not None and not all(map(self.smartnic.allows, part.links)):
                self.rejections[REJECTION] += len(part.links)
                continue
            started = self.clock()
            self.ledger.begin()
            try:
                result = self.method.place_request(part, tie_break + offset)
            except BaseException:
                self.ledger.rollback()
                raise
            if isinstance(result, Rejection):
                self.ledger.rollback()
                self.rejections[result.reason] += len(part.links)
            else:
                self.ledger.commit()
                placements.extend(result)
            self.sums["decision_seconds"] += self.clock() - started
        if not placements:
            return False

        for placement in placements:
            split, join = self._cost(placement)
            self.sums["split_cost"] += split
            self.sums["join_cost"] += join
            self.sums["accepted_demand_mbps"] += placement.link.demand_mbps
            self.path_counts[len(placement.paths)] += 1
            self._offload(placement)
            if self.observer:
                self.observer(placement)
        self.counts["admitted_links"] += len(placements)
        self.counts["admitted_requests"] += len(placements) == len(request.links)
        self.active[request.request_id] = placements
        self.active_links += len(placements)
        self.peak_active_links = max(self.peak_active_links, self.active_links)
        heappush(self.departures, (request.departure, self.consumed, request.request_id))
        return True

    def run(self, requests: Iterable[VirtualRequest]) -> dict:
        """Offer every request, then finish and return the results."""
        for request in requests:
            self.offer(request)
        return self.finish()

    def finish(self) -> dict:
        """Freeze the cohort if that is still due, drain the network and report."""
        if self.frozen is None:
            moment = self.snapshot_time if self.snapshot_time is not None else self.last_arrival
            self._freeze(moment if moment is not None else 0.0)
        self._release_until(float("inf"))
        self.ledger.assert_idle()
        return self.results()

    # -- internals ------------------------------------------------------------

    def _check(self, request: VirtualRequest) -> None:
        if not request.links:
            raise ValueError(f"{request.request_id} has no virtual links")
        if not (isfinite(request.arrival) and isfinite(request.departure)
                and request.departure > request.arrival):
            raise ValueError(f"{request.request_id} must depart after it arrives")
        if self.last_arrival is not None and request.arrival < self.last_arrival:
            raise ValueError(f"{request.request_id} arrives before the previous request")
        if request.request_id in self.active:
            raise ValueError(f"duplicate request ID {request.request_id}")
        for link in request.links:
            if not isfinite(link.demand_mbps) or link.demand_mbps <= 0:
                raise ValueError(f"{link.link_id} must have a positive finite demand")
            for node in (link.source, link.destination):
                if node not in self.graph or node[0] != "server":
                    raise ValueError(f"{link.link_id} must connect servers of the substrate")
            if link.source == link.destination:
                raise ValueError(f"{link.link_id} must connect two different servers")

    def _release_until(self, moment: float) -> None:
        while self.departures and self.departures[0][0] <= moment:
            _, _, request_id = heappop(self.departures)
            placements = self.active.pop(request_id)
            for placement in placements:
                self.method.remove(placement)
            self.active_links -= len(placements)

    def _cost(self, placement: Placement) -> tuple[float, float]:
        if self.cost is None or self.cost_problem:
            return 0.0, 0.0
        traffic, reserved = placement.traffic_mbps, placement.reserved_mbps
        if self.cost_paths == "active":
            kept = [index for index, rate in enumerate(traffic) if rate > 0]
            traffic = tuple(traffic[index] for index in kept)
            reserved = tuple(reserved[index] for index in kept)
        demand = placement.link.demand_mbps
        if self.smartnic is None:
            return self.cost.evaluate(demand, traffic, reserved, **self.cost_overrides)
        # The source SmartNIC splits and the destination SmartNIC joins.
        ends = self.smartnic.cost_values(placement.link)
        split, _ = self.cost.evaluate(demand, traffic, reserved, **{
            **ends, "kappa": ends["kappa_source"], **self.cost_overrides})
        _, join = self.cost.evaluate(demand, traffic, reserved, **{
            **ends, "kappa": ends["kappa_destination"], **self.cost_overrides})
        return split, join

    def _offload(self, placement: Placement) -> None:
        """Count the paths of an admitted link that its SmartNICs cannot offload."""
        if self.smartnic is None:
            return
        paths = len(placement.paths)
        if self.cost_paths == "active":
            paths = sum(rate > 0 for rate in placement.traffic_mbps)
        for end, node in (("source", placement.link.source),
                          ("destination", placement.link.destination)):
            excess = max(0, paths - self.smartnic.limit(node))
            self.counts[f"links_over_{end}_limit"] += excess > 0
            self.counts[f"software_paths_at_{end}"] += excess

    def _freeze(self, moment: float) -> None:
        self._release_until(moment)
        cohort = [placement for request_id in sorted(self.active)
                  for placement in self.active[request_id]]
        result = failure_analysis.evaluate(self.method, cohort, self.failures)
        result["snapshot_time"] = moment
        result["snapshot_split_join_cost"] = sum(sum(self._cost(placement))
                                                 for placement in cohort)
        result["invariant_violations"] = failure_analysis.check_invariants(result)
        self.frozen = result

    def results(self) -> dict:
        """Every result of the run as JSON-serializable data."""
        counts, sums, frozen = self.counts, self.sums, self.frozen or {}
        links, admitted = counts["submitted_links"], counts["admitted_links"]
        costed = self.cost is not None and not self.cost_problem
        total = sums["split_cost"] + sums["join_cost"]
        curve = ("connectivity_fraction" if self.survivability == "connectivity"
                 else "full_recovery_fraction")
        return {
            "method": self.method.name,
            "admission": self.admission,
            "submitted_requests": counts["submitted_requests"],
            "admitted_requests": counts["admitted_requests"],
            "request_acceptance_ratio": _ratio(counts["admitted_requests"],
                                               counts["submitted_requests"]),
            "submitted_links": links,
            "admitted_links": admitted,
            "acceptance_ratio": _ratio(admitted, links),
            "rejections": dict(sorted(self.rejections.items())),
            "offered_demand_mbps": sums["offered_demand_mbps"],
            "accepted_demand_mbps": sums["accepted_demand_mbps"],
            "path_count_histogram": {str(key): value
                                     for key, value in sorted(self.path_counts.items())},
            "peak_active_links": self.peak_active_links,
            "last_arrival": self.last_arrival,
            "snapshot_time": frozen.get("snapshot_time"),
            "snapshot_links": frozen.get("cohort_links"),
            "snapshot_demand_mbps": frozen.get("cohort_demand_mbps"),
            "survivability_metric": self.survivability,
            "survivability": frozen.get(curve),
            "connectivity_fraction": frozen.get("connectivity_fraction"),
            "full_recovery_fraction": frozen.get("full_recovery_fraction"),
            "bandwidth_restored_fraction": frozen.get("bandwidth_restored_fraction"),
            "failed_links": frozen.get("failed_links"),
            "affected_links": frozen.get("affected_links"),
            "lost_paths": frozen.get("lost_paths"),
            "snapshot_path_count_histogram": frozen.get("path_count_histogram"),
            "invariant_violations": frozen.get("invariant_violations"),
            "cost_available": costed,
            "cost_note": None if costed else (self.cost_problem or "no cost model configured"),
            "cost_paths": self.cost_paths,
            "split_cost": sums["split_cost"] if costed else None,
            "join_cost": sums["join_cost"] if costed else None,
            "split_join_cost": total if costed else None,
            "snapshot_split_join_cost": frozen.get("snapshot_split_join_cost") if costed else None,
            "cost_per_admitted_link": _ratio(total, admitted) if costed else None,
            "cost_per_accepted_mbps": _ratio(total, sums["accepted_demand_mbps"]) if costed else None,
            "decision_seconds": sums["decision_seconds"],
            "decision_seconds_per_link": _ratio(sums["decision_seconds"], links),
            "decision_seconds_per_request": _ratio(sums["decision_seconds"],
                                                   counts["submitted_requests"]),
            "smartnic": None if self.smartnic is None else {
                **self.smartnic.summary(),
                **{name: counts[name] for name in (
                    "links_over_source_limit", "links_over_destination_limit",
                    "software_paths_at_source", "software_paths_at_destination")}},
            "method_statistics": getattr(self.method, "statistics", None),
        }

    # -- checkpoints ----------------------------------------------------------

    def state(self) -> dict:
        """Everything needed to continue this run later, as JSON-serializable data.

        The caller continues by loading the state into a new simulation built
        with the same settings and skipping the first ``consumed`` requests.
        """
        return {
            "version": STATE_VERSION, "method": self.method.name, "consumed": self.consumed,
            "last_arrival": self.last_arrival, "peak_active_links": self.peak_active_links,
            "counts": dict(self.counts), "sums": dict(self.sums),
            "rejections": dict(self.rejections),
            "path_counts": {str(key): value for key, value in self.path_counts.items()},
            "departures": [list(entry) for entry in self.departures],
            "active": {request_id: [_pack(placement) for placement in placements]
                       for request_id, placements in self.active.items()},
            "frozen": self.frozen, "ledger": self.ledger.state(),
            "method_state": self.method.state(),
        }

    def load_state(self, state: dict) -> None:
        """Restore ``state()`` onto a simulation that has processed nothing yet."""
        if self.consumed or self.active:
            raise ValueError("a checkpoint can only be loaded into a new simulation")
        if state.get("version") != STATE_VERSION or state.get("method") != self.method.name:
            raise ValueError("the checkpoint belongs to another version or method")
        self.ledger.load_state(state["ledger"])
        self.method.load_state(state["method_state"])
        self.consumed, self.last_arrival = state["consumed"], state["last_arrival"]
        self.peak_active_links = state["peak_active_links"]
        self.counts, self.sums = Counter(state["counts"]), Counter(state["sums"])
        self.rejections = Counter(state["rejections"])
        self.path_counts = Counter({int(key): value
                                    for key, value in state["path_counts"].items()})
        self.departures = [(departure, order, request_id)
                           for departure, order, request_id in state["departures"]]
        self.active = {request_id: [_unpack(item) for item in placements]
                       for request_id, placements in state["active"].items()}
        self.active_links = sum(len(placements) for placements in self.active.values())
        self.frozen = state["frozen"]


def _ratio(part: float, whole: float) -> float | None:
    return part / whole if whole else None


def _node(value) -> tuple:
    return (value[0], value[1], value[2])


def _pack(placement: Placement) -> dict:
    link = placement.link
    return {"id": link.link_id, "source": list(link.source),
            "destination": list(link.destination), "demand_mbps": link.demand_mbps,
            "routes": [[list(node) for node in route] for route in placement.routes],
            "traffic_mbps": list(placement.traffic_mbps),
            "reserved_mbps": list(placement.reserved_mbps), "detail": placement.detail}


def _unpack(item: dict) -> Placement:
    routes = tuple(tuple(_node(node) for node in route) for route in item["routes"])
    link = VirtualLink(item["id"], _node(item["source"]), _node(item["destination"]),
                       item["demand_mbps"])
    return Placement(link, routes, tuple(route_links(route) for route in routes),
                     tuple(item["traffic_mbps"]), tuple(item["reserved_mbps"]), item["detail"])
