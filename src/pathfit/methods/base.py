"""The interface every embedding method gives to the event engine."""

from collections.abc import Sequence
from math import fsum

import networkx as nx

from ..ledger import Ledger
from ..model import Placement, Rejection, VirtualLink, VirtualRequest
from ..topology import Link


class Method:
    """Base class of an embedding method.

    The engine calls ``start`` once, then opens a ledger group and calls
    ``place_request`` for each admission decision. With link-level admission
    the method receives one link per call. A method records every
    capacity change through ``self.ledger`` while the group is open, using the
    virtual link's ``link_id`` as the hold key. The engine commits the group
    when every link was placed and rolls it back otherwise, so a method never
    undoes ledger changes itself.

    A method can expose JSON-serializable ``statistics`` for the
    ``method_statistics`` result. The field defaults to null when absent.
    """

    name = "method"
    link_path_cap = None  # set by the engine: virtual link -> most paths it may use

    def path_cap_for(self, link: VirtualLink, configured: int | None) -> int | None:
        """The smaller of the configured cap and the cap of this link's endpoints."""
        if self.link_path_cap is None:
            return configured
        cap = self.link_path_cap(link)
        return cap if configured is None else min(configured, cap)

    def start(self, graph: nx.Graph, ledger: Ledger) -> None:
        """Bind the method to the substrate and the ledger of one run."""
        self.graph = graph
        self.ledger = ledger

    def place(self, link: VirtualLink, tie_break: int) -> Placement | Rejection:
        """Try to embed one virtual link, holding its capacity on the ledger."""
        raise NotImplementedError

    def place_request(self, request: VirtualRequest,
                      tie_break: int) -> list[Placement] | Rejection:
        """Embed every link of a request, or reject the request.

        The default places the links one after another; each sees the capacity
        the earlier ones hold. A method that decides the links jointly
        overrides this.
        """
        placements = []
        for offset, link in enumerate(request.links):
            result = self.place(link, tie_break + offset)
            if isinstance(result, Rejection):
                self.undo(placements)
                return result
            placements.append(result)
        return placements

    def undo(self, placements: Sequence[Placement]) -> None:
        """Reverse method-private state of placements whose request was rejected.

        Ledger changes are rolled back by the engine; only a method with state
        of its own, such as a backup-sharing table, overrides this.
        """

    def remove(self, placement: Placement) -> None:
        """Release an admitted link when its request departs."""
        self.ledger.release(placement.link.link_id)

    def delivered(self, cohort: Sequence[Placement], failed: frozenset[Link]) -> list[float]:
        """Bandwidth each link of the cohort still receives after the failures.

        The default suits dedicated reservations: the reservations on the
        paths that lost no link, at most the demand.
        """
        return [min(placement.link.demand_mbps,
                    fsum(rate for path, rate in zip(placement.paths, placement.reserved_mbps)
                         if failed.isdisjoint(path)))
                for placement in cohort]

    def state(self) -> dict:
        """Method-private state for a checkpoint, as JSON-serializable data."""
        return {}

    def load_state(self, state: dict) -> None:
        """Restore what ``state`` returned."""
