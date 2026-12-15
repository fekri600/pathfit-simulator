"""Data shared by the workload, the embedding methods and the event engine."""

from dataclasses import dataclass, field

from .topology import Link, Node

Route = tuple[Node, ...]


@dataclass(frozen=True)
class VirtualLink:
    """One virtual link: a bandwidth demand between two servers."""

    link_id: str
    source: Node
    destination: Node
    demand_mbps: float


@dataclass(frozen=True)
class VirtualRequest:
    """A virtual network request: links that arrive, and leave, together.

    The request is active during [arrival, departure).
    """

    request_id: str
    arrival: float
    departure: float
    links: tuple[VirtualLink, ...]


@dataclass(frozen=True)
class Placement:
    """How one admitted virtual link is embedded.

    ``paths`` holds the physical links of each selected route. ``traffic_mbps``
    is the normal traffic on each path and ``reserved_mbps`` the bandwidth the
    method set aside on it for this link alone. A method that shares backup
    bandwidth between links reports the shared part in ``detail`` instead.
    """

    link: VirtualLink
    routes: tuple[Route, ...]
    paths: tuple[tuple[Link, ...], ...]
    traffic_mbps: tuple[float, ...]
    reserved_mbps: tuple[float, ...]
    detail: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Rejection:
    """Reason for rejecting one link or an entire request under the admission rule."""

    reason: str
    link_id: str | None = None
