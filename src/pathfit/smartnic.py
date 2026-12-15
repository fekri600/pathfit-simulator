"""SmartNICs: which servers have one and how many paths each can offload.

A SmartNIC splits the traffic of a virtual link over its paths at the source
server and joins it at the destination server. Its offload limit is the number
of paths it handles in hardware; paths beyond the limit are handled in
software. A server with the limit 0 has no SmartNIC.

The fleet gives the limit of every server. Limits come from a default, from
listed servers and from a seeded sample, in that order of precedence from
lowest to highest: a listed server overrides the sample, and the sample
overrides the default.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from random import Random

from .model import VirtualLink
from .topology import Node

ENFORCE = ("none", "cap")
REJECTION = "smartnic_limit"


@dataclass(frozen=True)
class SmartNicSettings:
    default_limit: int = 0
    servers: tuple[tuple[Node, int], ...] = ()
    sample: tuple[int, float, int] | None = None   # seed, fraction, limit
    enforce: str = "none"


def _integer(value, field: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field} must be an integer >= {minimum}")
    return value


def _only(section: Mapping, allowed: set, field: str) -> Mapping:
    if not isinstance(section, Mapping):
        raise ValueError(f"{field} must be a mapping")
    unknown = set(section) - allowed
    if unknown:
        raise ValueError(f"{field} has unknown keys: {', '.join(sorted(map(str, unknown)))}")
    return section


def load_settings(mapping: Mapping) -> SmartNicSettings:
    """Validate the ``smartnic`` section of a scenario file."""
    _only(mapping, {"default_limit", "servers", "sampled", "enforce"}, "smartnic")
    default = _integer(mapping.get("default_limit", 0), "smartnic.default_limit")
    enforce = mapping.get("enforce", "none")
    if enforce not in ENFORCE:
        raise ValueError(f"smartnic.enforce must be one of: {', '.join(ENFORCE)}")

    listed = mapping.get("servers", [])
    if not isinstance(listed, list):
        raise ValueError("smartnic.servers must be a list")
    servers = []
    for position, entry in enumerate(listed):
        field = f"smartnic.servers[{position}]"
        _only(entry, {"server", "limit"}, field)
        place = entry.get("server")
        if not isinstance(place, list) or len(place) != 2:
            raise ValueError(f"{field}.server must be [pod, index]")
        node = ("server", _integer(place[0], f"{field}.server pod"),
                _integer(place[1], f"{field}.server index"))
        servers.append((node, _integer(entry.get("limit"), f"{field}.limit")))
    if len({node for node, _ in servers}) != len(servers):
        raise ValueError("smartnic.servers lists a server twice")

    sample = None
    if "sampled" in mapping:
        section = _only(mapping["sampled"], {"seed", "fraction", "limit"}, "smartnic.sampled")
        fraction = section.get("fraction")
        if type(fraction) not in (int, float) or not 0 <= fraction <= 1:
            raise ValueError("smartnic.sampled.fraction must be a number from 0 to 1")
        sample = (_integer(section.get("seed"), "smartnic.sampled.seed"), float(fraction),
                  _integer(section.get("limit"), "smartnic.sampled.limit"))
    return SmartNicSettings(default, tuple(servers), sample, enforce)


class Fleet:
    """The SmartNIC of every server of one Fat-Tree."""

    def __init__(self, degree: int, settings: SmartNicSettings):
        half = degree // 2
        nodes = [("server", pod, index) for pod in range(degree) for index in range(half**2)]
        self.enforce = settings.enforce
        self.limits: dict[Node, int] = dict.fromkeys(nodes, settings.default_limit)
        if settings.sample is not None:
            seed, fraction, limit = settings.sample
            for node in Random(seed).sample(nodes, round(fraction * len(nodes))):
                self.limits[node] = limit
        for node, limit in settings.servers:
            if node not in self.limits:
                raise ValueError(f"smartnic.servers names the unknown server {list(node[1:])}")
            self.limits[node] = limit

    def limit(self, server: Node) -> int:
        """Paths the SmartNIC of this server offloads; 0 without a SmartNIC."""
        try:
            return self.limits[server]
        except KeyError:
            raise ValueError(f"{server!r} is not a server of this topology") from None

    def path_cap(self, link: VirtualLink) -> int:
        """Most paths both endpoints of a virtual link can offload."""
        return min(self.limit(link.source), self.limit(link.destination))

    def allows(self, link: VirtualLink) -> bool:
        """Whether the link may be embedded at all under the enforcement rule."""
        return self.enforce == "none" or self.path_cap(link) >= 2

    def cost_values(self, link: VirtualLink) -> dict[str, int]:
        """The variables a cost formula may use for this link."""
        return {"kappa_source": self.limit(link.source),
                "kappa_destination": self.limit(link.destination)}

    def summary(self) -> dict:
        """The fleet as JSON-serializable data."""
        histogram: dict[int, int] = {}
        for limit in self.limits.values():
            histogram[limit] = histogram.get(limit, 0) + 1
        return {"servers": len(self.limits),
                "servers_with_smartnic": sum(limit > 0 for limit in self.limits.values()),
                "servers_by_offload_limit": {str(limit): count
                                             for limit, count in sorted(histogram.items())},
                "enforce": self.enforce}


COST_NAMES = ("kappa", "kappa_source", "kappa_destination")
