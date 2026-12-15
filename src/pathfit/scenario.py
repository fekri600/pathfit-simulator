"""A scenario file: everything one simulation needs, validated."""

from dataclasses import dataclass
from pathlib import Path

from . import failures, reliability, smartnic, workload
from .configuration import choice, integer, label, mapping, number, read_yaml
from .cost import DEFAULT_JOIN, DEFAULT_SPLIT, CostModel
from .engine import ADMISSION, COST_PATHS, SURVIVABILITY
from .routing import DISJOINTNESS

METHODS = ("pathfit", "fbs", "sbs", "simple_op")
SECTIONS = {"schema", "name", "topology", "model", "workload", "trace", "routing", "reliability",
            "failures", "snapshot", "smartnic", "cost", "methods", "repeats", "outputs"}
SIMPLE_OP_OPTIONS = {"backend", "time_limit_seconds", "mip_gap", "max_paths", "path_pool",
                     "pool_rounds", "weights", "seed"}
METHOD_OPTIONS = {"pathfit": set(), "fbs": set(), "sbs": {"attempts"},
                  "simple_op": SIMPLE_OP_OPTIONS}


@dataclass(frozen=True)
class Scenario:
    name: str
    degree: int
    access_mbps: int
    disjointness: str
    survivability: str
    admission: str
    workload: object | None
    trace: Path | None
    path_cap: int | None
    search_budget: int | None
    reliability: dict
    failures: object
    snapshot_time: float | None
    smartnic: object | None
    cost: CostModel | None
    cost_paths: str
    methods: dict
    repeats: int
    outputs: tuple[str, ...] | None
    digest: str


def _only(section: dict, allowed: set, field: str) -> dict:
    unknown = set(section) - allowed
    if unknown:
        raise ValueError(f"{field} has unknown keys: {', '.join(sorted(map(str, unknown)))}")
    return section


def _optional_integer(value, field: str, minimum: int):
    return None if value is None else integer(value, field, minimum)


def load_scenario(path: Path) -> Scenario:
    data, digest = read_yaml(path)
    _only(data, SECTIONS, "scenario")
    if data.get("schema") != 1:
        raise ValueError("schema must be 1")

    topology = _only(mapping(data.get("topology"), "topology"),
                     {"degree", "access_link_mbps"}, "topology")
    degree = integer(topology.get("degree"), "topology.degree", 2)
    if degree % 2:
        raise ValueError("topology.degree must be even")
    access = integer(topology.get("access_link_mbps", 1000), "topology.access_link_mbps", 1)

    model = _only(mapping(data.get("model", {}), "model"),
                  {"disjointness", "survivability", "admission"}, "model")
    disjointness = choice(model.get("disjointness", "link"), "model.disjointness", DISJOINTNESS)
    survivability = choice(model.get("survivability", "connectivity"), "model.survivability",
                           SURVIVABILITY)
    admission = choice(model.get("admission", "request"), "model.admission", ADMISSION)

    if ("workload" in data) == ("trace" in data):
        raise ValueError("a scenario needs either a workload section or a trace file")
    settings = trace = None
    if "workload" in data:
        settings = workload.load_settings(mapping(data["workload"], "workload"))
    else:
        trace = (path.resolve().parent / label(data["trace"], "trace")).resolve()

    routing = _only(mapping(data.get("routing", {}), "routing"),
                    {"path_cap", "search_budget"}, "routing")
    path_cap = _optional_integer(routing.get("path_cap"), "routing.path_cap", 2)
    search_budget = _optional_integer(routing.get("search_budget"), "routing.search_budget", 1)

    reliable = dict(mapping(data.get("reliability", {"kind": "constant", "probability": 0}),
                            "reliability"))
    reliability.from_config(reliable)
    failure_settings = failures.load_settings(mapping(data.get("failures", {"kind": "none"}),
                                                      "failures"))

    snapshot = data.get("snapshot", "last_arrival")
    if snapshot == "last_arrival":
        snapshot_time = None
    else:
        snapshot_time = number(_only(mapping(snapshot, "snapshot"), {"time"}, "snapshot")
                               .get("time"), "snapshot.time")

    nics = None
    if "smartnic" in data:
        nics = smartnic.load_settings(mapping(data["smartnic"], "smartnic"))
        smartnic.Fleet(degree, nics)  # reject servers that are not in the topology

    cost = None
    cost_paths = "selected"
    if "cost" in data:
        section = _only(mapping(data["cost"], "cost"), {"parameters", "split", "join", "paths"},
                        "cost")
        cost_paths = choice(section.get("paths", "selected"), "cost.paths", COST_PATHS)
        cost = CostModel(section.get("split", DEFAULT_SPLIT), section.get("join", DEFAULT_JOIN),
                         dict(mapping(section.get("parameters", {}), "cost.parameters")))
        if nics is not None and "kappa" in cost.parameters:
            raise ValueError("cost.parameters must not define kappa when a smartnic section "
                             "is present; each server's offload limit is used")

    methods = {}
    for name, options in mapping(data.get("methods"), "methods").items():
        choice(name, "methods entry", METHODS)
        options = mapping({} if options is None else options, f"methods.{name}")
        methods[name] = dict(_only(options, METHOD_OPTIONS[name], f"methods.{name}"))
    if not methods:
        raise ValueError("methods must name at least one method")

    outputs = data.get("outputs")
    if outputs is not None:
        if not isinstance(outputs, list) or not outputs or len(set(outputs)) != len(outputs) \
                or not all(isinstance(name, str) for name in outputs):
            raise ValueError("outputs must list each wanted result once")
        outputs = tuple(outputs)
    return Scenario(label(data.get("name"), "name"), degree, access, disjointness, survivability,
                    admission, settings, trace, path_cap, search_budget, reliable,
                    failure_settings, snapshot_time, nics, cost, cost_paths, methods,
                    integer(data.get("repeats", 1), "repeats", 1), outputs, digest)


def build_method(name: str, scenario: Scenario):
    """Create one configured method. Solver packages are imported only when used."""
    options = scenario.methods[name]
    if name == "pathfit":
        from .methods.pathfit import PathFit
        return PathFit(disjointness=scenario.disjointness, path_cap=scenario.path_cap,
                       search_budget=scenario.search_budget,
                       failure_probability=reliability.from_config(scenario.reliability))
    if name == "fbs":
        from .methods.fbs import FullBackup
        return FullBackup(disjointness=scenario.disjointness,
                          search_budget=scenario.search_budget)
    if name == "sbs":
        from .methods.sbs import SharedBackup
        return SharedBackup(disjointness=scenario.disjointness,
                            search_budget=scenario.search_budget, **options)
    from .methods.simple_op import SimpleOp
    return SimpleOp(search_budget=scenario.search_budget, **options)
