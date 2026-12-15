"""Load the manuscript parameters and recorded inputs from YAML."""

from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
from pathlib import Path

import yaml

from .experiment import Request, Route
from .topology import Link, Node, build_fat_tree, summarize


class UniqueKeyLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        self.flatten_mapping(node)
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ValueError("YAML mapping keys must be strings")
            if key in result:
                raise ValueError(f"duplicate YAML key {key}")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def read_yaml(path: Path) -> tuple[dict, str]:
    if path.suffix != ".yml":
        raise ValueError(f"{path} must have a .yml extension")
    content = path.read_bytes()
    try:
        data = yaml.load(content, Loader=UniqueKeyLoader)
    except (ValueError, yaml.YAMLError) as error:
        raise ValueError(f"invalid YAML in {path}: {error}") from error
    return mapping(data, str(path)), sha256(content).hexdigest()


def mapping(value, field: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be a mapping")
    return value


def items(value, field: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list")
    return value


def label(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonempty string")
    return value


def number(value, field: str) -> float:
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError(f"{field} must be a finite number")
    return value


def integer(value, field: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field} must be an integer of at least {minimum}")
    return value


def node(value, field: str) -> Node:
    parts = items(value, field)
    if len(parts) != 3:
        raise ValueError(f"{field} must contain a tier, pod or group, and index")
    tier, pod, index = parts
    if tier not in ("server", "edge", "aggregation", "core"):
        raise ValueError(f"{field} has an unknown node tier")
    return tier, integer(pod, field), integer(index, field)


def failure_link(value) -> Link:
    parts = items(value, "failure link")
    if len(parts) != 2:
        raise ValueError("failure link must contain two nodes")
    return node(parts[0], "failure link endpoint"), node(parts[1], "failure link endpoint")


@dataclass(frozen=True)
class Topology:
    degree: int
    access_mbps: int
    counts: tuple[int, int, int]

    def build(self):
        graph = build_fat_tree(self.degree, access_mbps=self.access_mbps)
        summary = summarize(graph)
        if tuple(summary[field] for field in ("servers", "switches", "links")) != self.counts:
            raise ValueError("computed topology counts differ from the configured counts")
        return graph, summary


@dataclass(frozen=True)
class Scenario:
    topology: Topology
    demand_bounds: tuple[float, float]
    replay_files: tuple[Path, ...]


@dataclass(frozen=True)
class Study:
    topologies: dict[str, Topology]
    scenarios: dict[str, Scenario]
    methods: dict
    independent_runs: int
    split_factor: float
    join_factor: float
    digest: str


def load_study(path: Path) -> Study:
    data, digest = read_yaml(path)
    topologies = {}
    for name, raw in mapping(data.get("topologies"), "topologies").items():
        row = mapping(raw, name)
        degree = integer(row.get("degree"), f"{name}.degree", 2)
        access = integer(row.get("access_link_mbps"), f"{name}.access_link_mbps", 1)
        fabric = integer(row.get("fabric_link_mbps"), f"{name}.fabric_link_mbps", 1)
        if degree % 2 or fabric != degree // 2 * access:
            raise ValueError(f"{name} must use an even degree and balanced fabric capacity")
        counts = tuple(integer(row.get(key), f"{name}.{key}", 1)
                       for key in ("servers", "switches", "links"))
        half = degree // 2
        expected = (degree * half**2, 2 * degree * half + half**2,
                    degree * half**2 * (half + 2))
        if counts != expected:
            raise ValueError(f"{name} counts disagree with the Fat-Tree formulas")
        topologies[label(name, "topology name")] = Topology(degree, access, counts)

    workloads = {}
    for name, raw in mapping(data.get("workloads"), "workloads").items():
        row = mapping(raw, name)
        minimum, mean, maximum = [number(row.get(f"{key}_demand_mbps"), f"{name}.{key}_demand_mbps")
                                  for key in ("min", "mean", "max")]
        if not 0 < minimum <= mean <= maximum or row.get("endpoint_pairing") != "uniform":
            raise ValueError(f"{name} must have a valid demand range and uniform endpoint pairing")
        workloads[label(name, "workload name")] = minimum, maximum

    methods = mapping(data.get("methods"), "methods")
    for method in ("pathfit", "fbs", "sbs", "simple_op"):
        row = mapping(methods.get(method), method)
        label(row.get("reference"), f"{method}.reference")
    if methods["simple_op"].get("solver") != "gurobi":
        raise ValueError("simple_op.solver must be gurobi")
    integer(methods["simple_op"].get("time_limit_seconds"), "simple_op.time_limit_seconds", 1)

    repeats = integer(data.get("independent_runs"), "independent_runs", 1)
    scenarios = {}
    root = path.resolve().parent
    for name, raw in mapping(data.get("scenarios"), "scenarios").items():
        row = mapping(raw, name)
        topology, workload = row.get("topology"), row.get("workload")
        if not isinstance(topology, str) or topology not in topologies:
            raise ValueError(f"{name} references an unknown topology")
        if not isinstance(workload, str) or workload not in workloads:
            raise ValueError(f"{name} references an unknown workload")
        files = tuple((root / label(entry, f"{name}.replay_files")).resolve()
                      for entry in items(row.get("replay_files"), f"{name}.replay_files"))
        if any(file.suffix != ".yml" or not file.is_relative_to(root) for file in files):
            raise ValueError(f"{name}.replay_files must be .yml files under the config directory")
        if len(set(files)) != len(files) or len(files) > repeats:
            raise ValueError(f"{name} has duplicate or excess replay files")
        scenarios[label(name, "scenario name")] = Scenario(topologies[topology], workloads[workload], files)

    cost = mapping(data.get("cost"), "cost")
    split = number(cost.get("split_factor"), "cost.split_factor")
    join = number(cost.get("join_factor"), "cost.join_factor")
    if split < 0 or join < 0:
        raise ValueError("cost factors must be nonnegative")
    return Study(topologies, scenarios, methods, repeats, split, join, digest)


@dataclass(frozen=True)
class RecordedRequest:
    request: Request
    routes: tuple[Route, ...]
    probabilities: tuple[float, ...]
    reservations: tuple[float, ...] | None


@dataclass(frozen=True)
class Replay:
    scenario: str
    run_id: str
    source: str
    requests: dict[str, RecordedRequest]
    failures: tuple[Link, ...]
    snapshot_time: float
    offload_limit: int
    software_penalty: float
    digest: str


def load_replay(path: Path, study: Study) -> Replay:
    data, digest = read_yaml(path)
    scenario = label(data.get("scenario"), "scenario")
    if scenario not in study.scenarios:
        raise ValueError(f"unknown replay scenario {scenario}")
    run_id = label(data.get("run_id"), "run_id")
    source = label(data.get("source"), "source")
    time = number(data.get("snapshot_time"), "snapshot_time")
    offload = integer(data.get("offload_limit"), "offload_limit")
    penalty = number(data.get("software_penalty"), "software_penalty")
    if penalty < 0:
        raise ValueError("software_penalty must be nonnegative")
    failures = tuple(failure_link(value) for value in items(data.get("failure_sequence"), "failure_sequence"))

    records = {}
    lower, upper = study.scenarios[scenario].demand_bounds
    for raw in items(data.get("requests"), "requests"):
        row = mapping(raw, "request")
        request_id = label(row.get("id"), "request.id")
        if request_id in records:
            raise ValueError(f"duplicate request ID {request_id}")
        demand = number(row.get("demand_mbps"), f"{request_id}.demand_mbps")
        if not lower <= demand <= upper:
            raise ValueError(f"{request_id} demand is outside the {scenario} workload range")
        request = Request(node(row.get("source"), f"{request_id}.source"),
                          node(row.get("destination"), f"{request_id}.destination"), demand,
                          number(row.get("arrival"), f"{request_id}.arrival"),
                          number(row.get("departure"), f"{request_id}.departure"), request_id)
        routes, probabilities = [], []
        for raw_route in items(row.get("paths"), f"{request_id}.paths"):
            route = mapping(raw_route, f"{request_id}.path")
            routes.append(tuple(node(value, f"{request_id}.path node")
                                for value in items(route.get("nodes"), f"{request_id}.path nodes")))
            probability = number(route.get("failure_probability"), f"{request_id}.failure_probability")
            if not 0 <= probability <= 1:
                raise ValueError(f"{request_id} has a probability outside [0, 1]")
            probabilities.append(probability)
        if "reservations_mbps" not in row:
            raise ValueError(f"{request_id}.reservations_mbps is required")
        reservations = row["reservations_mbps"]
        if reservations is not None:
            reservations = tuple(number(value, f"{request_id}.reservations_mbps")
                                 for value in items(reservations, f"{request_id}.reservations_mbps"))
        records[request_id] = RecordedRequest(request, tuple(routes), tuple(probabilities), reservations)
    if not records:
        raise ValueError("a replay needs at least one recorded request")
    return Replay(scenario, run_id, source, records, failures, time, offload, penalty, digest)
