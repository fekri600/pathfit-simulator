"""Online virtual network requests: a seeded generator and trace files.

The generator is lazy and keeps only the current request in memory, so a study
may offer hundreds of millions of virtual links.

Choices a reader of the results should know:

* Random streams. Request sizes, endpoints, demands, arrivals and holding
  times each use their own generator, seeded with SHA-256 of
  ``pathfit.workload:<seed>:<stream name>``. Changing one setting, such as the
  demand range, leaves the other streams of the same seed unchanged.
* Arrivals. The first request arrives at the first interarrival draw, not at
  time zero; every later arrival adds one more draw.
* Holding times. A draw that does not give ``departure > arrival`` in floating
  point (zero, or too small next to a large arrival time) is drawn again.
* Virtual links. The links of a request are distinct unordered pairs of its
  virtual nodes, chosen uniformly without replacement and listed in
  lexicographic order of the pair. Each pair runs from its lower-numbered
  virtual node to its higher-numbered one. Virtual nodes are numbered in the
  order their servers are drawn, so the direction is not biased by server.
* Servers. ``distinct_servers`` gives every virtual node of a request a
  different server. ``any_servers`` lets nodes share a server, but a node is
  drawn again while it would share one with a node it has a link to.
"""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import random

from .model import VirtualLink, VirtualRequest
from .topology import Node

STREAMS = ("sizes", "endpoints", "demands", "arrivals", "holding")
ENDPOINTS = ("distinct_servers", "any_servers")
_SHAPES = {"constant": ("value",), "uniform": ("min", "max"),
           "uniform_integer": ("min", "max"), "exponential": ("mean",)}
_KEYS = {"seed", "link_budget", "links_per_request", "virtual_nodes", "endpoints",
         "demand_mbps", "interarrival", "holding", "time_unit"}
_HOLDING_ATTEMPTS = 1000


@dataclass(frozen=True)
class Distribution:
    """A validated distribution; ``low`` and ``high`` are unused by exponential."""

    kind: str
    mean: float
    low: float | None = None
    high: float | None = None

    def draw(self, stream: random.Random) -> float:
        if self.kind == "constant":
            return self.mean
        if self.kind == "exponential":
            return -self.mean * math.log(1.0 - stream.random())
        if self.kind == "uniform_integer":
            return float(int(self.low) + stream.randrange(int(self.high - self.low) + 1))
        return self.low + (self.high - self.low) * stream.random()


@dataclass(frozen=True)
class WorkloadSettings:
    """The validated ``workload`` section of a scenario file."""

    seed: int
    link_budget: int
    links_min: int
    links_max: int
    virtual_nodes: int | None
    endpoints: str
    demand: Distribution
    interarrival: Distribution
    holding: Distribution
    time_unit: str


# ---------------------------------------------------------------- settings

def load_settings(mapping: Mapping) -> WorkloadSettings:
    """Validate the ``workload`` section; every error names ``workload.<field>``."""
    if not isinstance(mapping, Mapping):
        raise ValueError("workload must be a mapping")
    unknown = sorted(str(key) for key in set(mapping) - _KEYS)
    if unknown:
        raise ValueError(f"workload has unknown keys: {', '.join('workload.' + key for key in unknown)}")
    for required in ("seed", "link_budget"):
        if required not in mapping:
            _fail(required, "is required")
    if type(mapping["seed"]) is not int:
        _fail("seed", "must be an integer")

    links_min, links_max = _sizes(mapping.get("links_per_request", 2))
    nodes = mapping.get("virtual_nodes")
    if nodes is not None:
        _integer(nodes, "virtual_nodes", 2)
        if links_max > nodes * (nodes - 1) // 2:
            _fail("virtual_nodes", f"allows only {nodes * (nodes - 1) // 2} distinct links, "
                  f"fewer than the {links_max} links of a request")
    endpoints = mapping.get("endpoints", "distinct_servers")
    if endpoints not in ENDPOINTS:
        _fail("endpoints", f"must be one of {', '.join(ENDPOINTS)}")
    unit = mapping.get("time_unit", "time units")
    if not isinstance(unit, str) or not unit.strip():
        _fail("time_unit", "must be a non-empty text label")

    return WorkloadSettings(
        seed=mapping["seed"],
        link_budget=_integer(mapping["link_budget"], "link_budget", 1),
        links_min=links_min, links_max=links_max, virtual_nodes=nodes, endpoints=endpoints,
        demand=_distribution(
            mapping.get("demand_mbps", {"distribution": "uniform_integer", "min": 1, "max": 10}),
            "demand_mbps", ("uniform_integer", "uniform", "constant"), positive_low=True),
        interarrival=_distribution(
            mapping.get("interarrival", {"distribution": "exponential", "mean": 1}),
            "interarrival", ("exponential", "constant")),
        holding=_distribution(
            mapping.get("holding", {"distribution": "exponential", "mean": 10}),
            "holding", ("exponential", "constant", "uniform")),
        time_unit=unit)


def _fail(field: str, message: str):
    raise ValueError(f"workload.{field} {message}")


def _integer(value, field: str, minimum: int) -> int:
    if type(value) is not int or value < minimum:
        _fail(field, f"must be an integer of at least {minimum}")
    return value


def _number(value, field: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        _fail(field, "must be a finite number")
    return float(value)


def _exact_keys(value, field: str, keys) -> None:
    if not isinstance(value, Mapping):
        _fail(field, "must be a mapping")
    for key in sorted(str(key) for key in set(value) - set(keys)):
        _fail(f"{field}.{key}", "is not a known key")
    for key in keys:
        if key not in value:
            _fail(f"{field}.{key}", "is required")


def _sizes(value) -> tuple[int, int]:
    """Links per request: one integer, or a ``{min, max}`` range."""
    field = "links_per_request"
    if not isinstance(value, Mapping):
        if type(value) is not int or value < 1:
            _fail(field, "must be an integer of at least 1 or a mapping with min and max")
        return value, value
    _exact_keys(value, field, ("min", "max"))
    low = _integer(value["min"], f"{field}.min", 1)
    high = _integer(value["max"], f"{field}.max", 1)
    if low > high:
        _fail(f"{field}.max", "must not be smaller than min")
    return low, high


def _distribution(value, field: str, kinds, positive_low: bool = False) -> Distribution:
    """Parse one distribution; ``positive_low`` forbids a zero lower bound."""
    if not isinstance(value, Mapping):
        _fail(field, "must be a mapping")
    kind = value.get("distribution")
    if not isinstance(kind, str) or kind not in kinds:
        _fail(f"{field}.distribution", f"must be one of {', '.join(kinds)}")
    _exact_keys(value, field, ("distribution", *_SHAPES[kind]))
    if kind in ("constant", "exponential"):
        name = _SHAPES[kind][0]
        size = _number(value[name], f"{field}.{name}")
        if size <= 0:
            _fail(f"{field}.{name}", "must be greater than zero")
        return Distribution(kind, size, size, size) if kind == "constant" else Distribution(kind, size)
    if kind == "uniform_integer":
        low = float(_integer(value["min"], f"{field}.min", 1))
        high = float(_integer(value["max"], f"{field}.max", 1))
    else:
        low, high = _number(value["min"], f"{field}.min"), _number(value["max"], f"{field}.max")
        if low < 0 or (positive_low and low == 0):
            _fail(f"{field}.min", "must be greater than zero" if positive_low else "must not be negative")
        if high <= 0:
            _fail(f"{field}.max", "must be greater than zero")
    if low > high:
        _fail(f"{field}.max", "must not be smaller than min")
    return Distribution(kind, (low + high) / 2, low, high)


# --------------------------------------------------------------- generator

def server_count(degree: int) -> int:
    """Servers of the Fat-Tree of this degree: ``degree`` pods of ``(degree/2)**2``."""
    if type(degree) is not int or degree < 2 or degree % 2:
        raise ValueError("Fat-Tree degree must be a positive even integer")
    return degree * (degree // 2) ** 2


def stream(seed: int, name: str) -> random.Random:
    """The random generator of one named stream; the same on every machine."""
    digest = sha256(f"pathfit.workload:{seed}:{name}".encode()).digest()
    return random.Random(int.from_bytes(digest, "big"))


def generate(degree: int, settings: WorkloadSettings) -> Iterator[VirtualRequest]:
    """Yield the requests in arrival order until exactly ``link_budget`` links are offered."""
    servers = server_count(degree)
    most_nodes = settings.virtual_nodes or settings.links_max + 1
    if most_nodes > servers:
        field = "virtual_nodes" if settings.virtual_nodes else "links_per_request"
        _fail(field, f"needs {most_nodes} virtual nodes but degree {degree} has only {servers} servers")
    return _requests(servers, (degree // 2) ** 2, settings)


def _requests(servers: int, per_pod: int, settings: WorkloadSettings) -> Iterator[VirtualRequest]:
    sizes, endpoints, demands, arrivals, holding = (stream(settings.seed, name) for name in STREAMS)
    span = settings.links_max - settings.links_min + 1
    distinct = settings.endpoints == "distinct_servers"
    remaining, arrival, index = settings.link_budget, 0.0, 0
    while remaining:
        count = settings.links_min + (sizes.randrange(span) if span > 1 else 0)
        count = min(count, remaining)  # the last request is shortened to meet the budget
        nodes = settings.virtual_nodes or count + 1
        pairs = _pairs(endpoints, nodes, count)
        placed = _servers(endpoints, servers, nodes, pairs, distinct)
        links = tuple(
            VirtualLink(f"r{index}.l{position}",
                        ("server", *divmod(placed[low], per_pod)),
                        ("server", *divmod(placed[high], per_pod)),
                        settings.demand.draw(demands))
            for position, (low, high) in enumerate(pairs))
        arrival += settings.interarrival.draw(arrivals)
        for _ in range(_HOLDING_ATTEMPTS):
            departure = arrival + settings.holding.draw(holding)
            if departure > arrival:
                break
        else:
            _fail("holding", f"is too short to separate a departure from the arrival time {arrival}")
        yield VirtualRequest(f"r{index}", arrival, departure, links)
        remaining -= count
        index += 1


def _pairs(source: random.Random, nodes: int, count: int) -> list[tuple[int, int]]:
    """``count`` distinct pairs (low, high) of virtual nodes, uniform, in sorted order."""
    total = nodes * (nodes - 1) // 2
    chosen: set[int] = set()
    for top in range(total - count, total):  # Floyd's sampling: a uniform subset in ``count`` draws
        pick = source.randrange(top + 1)
        chosen.add(top if pick in chosen else pick)
    pairs = []
    for rank in sorted(chosen):
        low, row = 0, nodes - 1
        while rank >= row:
            rank, low, row = rank - row, low + 1, row - 1
        pairs.append((low, low + 1 + rank))
    return pairs


def _servers(source: random.Random, servers: int, nodes: int, pairs, distinct: bool) -> list[int]:
    """A server number for each virtual node, drawn again while it is not allowed."""
    linked: dict[int, list[int]] = {}
    for low, high in pairs:
        linked.setdefault(high, []).append(low)
    placed: list[int] = []
    for node in range(nodes):
        taken = set(placed) if distinct else {placed[other] for other in linked.get(node, ())}
        choice = source.randrange(servers)
        while choice in taken:
            choice = source.randrange(servers)
        placed.append(choice)
    return placed


# ----------------------------------------------------------------- summary

def capacity_link_budget(degree: int, access_link_mbps: float, mean_demand_mbps: float) -> int:
    """Links of mean demand that fill all access bandwidth: servers x degree/2 x link rate."""
    if not access_link_mbps > 0 or not mean_demand_mbps > 0:
        raise ValueError("access link rate and mean demand must be greater than zero")
    return round(server_count(degree) * (degree // 2) * access_link_mbps / mean_demand_mbps)


def summary(settings: WorkloadSettings, degree: int, access_link_mbps: float | None = None) -> dict:
    """JSON-serializable facts about the workload, for a dry run.

    The offered load is the mean bandwidth requested at one time:
    mean demand x mean links per request x mean holding / mean interarrival.
    The number of requests is exact for a fixed request size and an estimate
    (budget / mean size) for a range.
    """
    mean_links = (settings.links_min + settings.links_max) / 2
    if settings.links_min == settings.links_max:
        requests = -(-settings.link_budget // settings.links_min)
    else:
        requests = settings.link_budget / mean_links
    facts = {
        "seed": settings.seed,
        "time_unit": settings.time_unit,
        "degree": degree,
        "servers": server_count(degree),
        "link_budget": settings.link_budget,
        "mean_links_per_request": mean_links,
        "expected_requests": requests,
        "mean_demand_mbps": settings.demand.mean,
        "mean_interarrival": settings.interarrival.mean,
        "mean_holding": settings.holding.mean,
        "expected_duration": requests * settings.interarrival.mean,
        "offered_load_mbps": (settings.demand.mean * mean_links
                              * settings.holding.mean / settings.interarrival.mean),
    }
    if access_link_mbps is not None:
        facts["capacity_link_budget"] = capacity_link_budget(
            degree, access_link_mbps, settings.demand.mean)
    return facts


# ------------------------------------------------------------------ traces

def _line(request: VirtualRequest) -> bytes:
    """One request as a JSON line with a fixed key order, so digests are stable."""
    record = {
        "request_id": request.request_id,
        "arrival": request.arrival,
        "departure": request.departure,
        "links": [{"link_id": link.link_id, "source": list(link.source),
                   "destination": list(link.destination), "demand_mbps": link.demand_mbps}
                  for link in request.links],
    }
    return (json.dumps(record, separators=(",", ":"), allow_nan=False) + "\n").encode()


def trace_digest(requests: Iterable[VirtualRequest]) -> str:
    """The SHA-256 that ``write_trace`` would return, without writing a file."""
    digest = sha256()
    for request in requests:
        digest.update(_line(request))
    return digest.hexdigest()


def write_trace(path, requests: Iterable[VirtualRequest]) -> str:
    """Write one request per line (JSON Lines) and return the file's SHA-256."""
    digest = sha256()
    with open(path, "wb") as handle:
        for request in requests:
            line = _line(request)
            handle.write(line)
            digest.update(line)
    return digest.hexdigest()


def read_trace(path) -> Iterator[VirtualRequest]:
    """Stream a trace back, checking each line as it is reached.

    An error is a ValueError naming the line number. To find repeated request
    IDs without remembering every ID, IDs of the generated form ``r<number>``
    must increase through the file; any other ID is remembered and compared.
    """
    newest, others, previous = -1, set(), -math.inf
    with open(path, encoding="utf-8") as handle:
        for number, text in enumerate(handle, start=1):
            try:
                request = _parse(text)
                name = request.request_id
                if name[1:].isascii() and name[1:].isdigit() and name == f"r{int(name[1:])}":
                    if int(name[1:]) <= newest:
                        raise ValueError(f"request ID {name} is repeated or out of order")
                    newest = int(name[1:])
                elif name in others:
                    raise ValueError(f"request ID {name} is repeated")
                else:
                    others.add(name)
                if request.arrival < previous:
                    raise ValueError("arrival is earlier than the previous arrival")
            except ValueError as error:
                raise ValueError(f"trace line {number}: {error}") from error
            previous = request.arrival
            yield request


def _parse(text: str) -> VirtualRequest:
    try:
        record = json.loads(text)
    except ValueError as error:
        raise ValueError(f"not valid JSON ({error})") from error
    _fields(record, "the request", ("request_id", "arrival", "departure", "links"))
    arrival, departure = _finite(record["arrival"], "arrival"), _finite(record["departure"], "departure")
    if departure <= arrival:
        raise ValueError("departure must be later than arrival")
    if not isinstance(record["links"], list) or not record["links"]:
        raise ValueError("links must be a non-empty list")
    links = []
    for item in record["links"]:
        _fields(item, "a link", ("link_id", "source", "destination", "demand_mbps"))
        link = VirtualLink(_text(item["link_id"], "link_id"), _node(item["source"], "source"),
                           _node(item["destination"], "destination"),
                           _finite(item["demand_mbps"], "demand_mbps"))
        if link.source == link.destination:
            raise ValueError(f"link {link.link_id} has identical endpoints")
        if link.demand_mbps <= 0:
            raise ValueError(f"link {link.link_id} must have a demand greater than zero")
        links.append(link)
    if len({link.link_id for link in links}) != len(links):
        raise ValueError("a link ID is repeated within the request")
    return VirtualRequest(_text(record["request_id"], "request_id"), arrival, departure, tuple(links))


def _fields(value, what: str, names) -> None:
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be a JSON object")
    missing = [name for name in names if name not in value]
    if missing:
        raise ValueError(f"{what} is missing {', '.join(missing)}")
    extra = sorted(set(value) - set(names))
    if extra:
        raise ValueError(f"{what} has unknown fields {', '.join(extra)}")


def _text(value, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _finite(value, name: str) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{name} must be a number")
    try:
        value = float(value)
    except OverflowError:
        value = math.inf
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    return value


def _node(value, name: str) -> Node:
    if (not isinstance(value, list) or len(value) != 3 or not isinstance(value[0], str)
            or type(value[1]) is not int or type(value[2]) is not int):
        raise ValueError(f"{name} must be a list of a tier name and two integers")
    return (value[0], value[1], value[2])
