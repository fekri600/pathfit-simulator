"""Runs scenarios: simulation, trace export, independent verification, cost sensitivity."""

from dataclasses import replace
from itertools import islice, product
import json
from pathlib import Path
from statistics import mean, stdev

from . import failures, workload
from .smartnic import COST_NAMES, Fleet
from .engine import Simulation
from .methods.recorded import Recorded
from .scenario import Scenario, build_method
from .topology import build_fat_tree, summarize

FULL_RUN_LINKS = 1_000_000
UNCOMPARED = ("decision_seconds", "decision_seconds_per_link", "decision_seconds_per_request",
              "method_statistics", "rejections")
SHARED_BACKUP = ("sbs",)


def requests_for(scenario: Scenario, repeat: int = 0):
    """Read the same trace each repeat or add the repeat index to the workload seed."""
    if scenario.trace is not None:
        return workload.read_trace(scenario.trace)
    settings = replace(scenario.workload, seed=scenario.workload.seed + repeat)
    return workload.generate(scenario.degree, settings)


def failures_for(scenario: Scenario, graph, repeat: int = 0):
    """The failure sequence of one repeat. Repeat r adds r to a sampling seed."""
    settings = scenario.failures
    if getattr(settings, "seed", None) is not None:
        settings = replace(settings, seed=settings.seed + repeat)
    return failures.failure_sequence(graph, settings)


def fleet_for(scenario: Scenario) -> Fleet | None:
    """The SmartNICs of the scenario's servers, or None without a smartnic section."""
    return None if scenario.smartnic is None else Fleet(scenario.degree, scenario.smartnic)


def simulation_for(scenario: Scenario, method, repeat: int = 0, **options) -> Simulation:
    graph = build_fat_tree(scenario.degree, access_mbps=scenario.access_mbps)
    return Simulation(graph, method, cost=scenario.cost, cost_paths=scenario.cost_paths,
                      admission=scenario.admission, survivability=scenario.survivability,
                      snapshot_time=scenario.snapshot_time,
                      smartnic=fleet_for(scenario),
                      failures=failures_for(scenario, graph, repeat), **options)


def describe(scenario: Scenario) -> dict:
    """What a run would do, without running it."""
    graph_facts = {"degree": scenario.degree, "access_link_mbps": scenario.access_mbps}
    half = scenario.degree // 2
    graph_facts.update(servers=scenario.degree * half**2,
                       switches=2 * scenario.degree * half + half**2,
                       links=scenario.degree * half**2 * (half + 2))
    facts = {"scenario": scenario.name, "config_sha256": scenario.digest,
             "topology": graph_facts,
             "model": {"disjointness": scenario.disjointness,
                       "survivability": scenario.survivability, "admission": scenario.admission},
             "methods": scenario.methods, "repeats": scenario.repeats,
             "runs": scenario.repeats * len(scenario.methods)}
    fleet = fleet_for(scenario)
    if fleet is not None:
        facts["smartnic"] = fleet.summary()
    if scenario.workload is not None:
        facts["workload"] = workload.summary(scenario.workload, scenario.degree,
                                             scenario.access_mbps)
        facts["needs_full_flag"] = scenario.workload.link_budget > FULL_RUN_LINKS
    else:
        facts["trace"] = str(scenario.trace)
    return facts


def select(result: dict, scenario: Scenario) -> dict:
    """Keep the results the scenario asks for; the identifying fields always stay."""
    if scenario.outputs is None:
        return result
    unknown = [name for name in scenario.outputs if name not in result]
    if unknown:
        raise ValueError(f"outputs names unknown results: {', '.join(unknown)}")
    keep = ("method", "repeat", *scenario.outputs)
    return {name: result[name] for name in dict.fromkeys(keep)}


def simulate(scenario: Scenario, methods=None, *, full: bool = False, limit: int | None = None,
             checkpoint: Path | None = None, checkpoint_every: int | None = None,
             resume: Path | None = None, decisions: Path | None = None) -> dict:
    """Give all selected methods the same requests and failures within each repeat."""
    names = list(methods or scenario.methods)
    for name in names:
        if name not in scenario.methods:
            raise ValueError(f"the scenario does not configure the method {name}")
    budget = scenario.workload.link_budget if scenario.workload is not None else 0
    if budget > FULL_RUN_LINKS and not full and limit is None:
        raise ValueError(f"the workload offers {budget} links; pass --full to run it all "
                         "or --limit to run a prefix")
    single = len(names) == 1 and scenario.repeats == 1
    if (checkpoint or resume or decisions) and not single:
        raise ValueError("checkpoints and decision files need one method and one repeat")

    results = []
    for repeat in range(scenario.repeats):
        for name in names:
            simulation = simulation_for(scenario, build_method(name, scenario), repeat)
            stream = requests_for(scenario, repeat)
            if limit is not None:
                stream = islice(stream, limit)
            if resume is not None:
                saved = json.loads(resume.read_text(encoding="utf-8"))
                if saved.get("config_sha256") != scenario.digest or saved.get("limit") != limit:
                    raise ValueError("the checkpoint was written for another scenario or limit")
                simulation.load_state(saved["state"])
                stream = islice(stream, simulation.consumed, None)
            log = decisions.open("a" if resume else "w", encoding="utf-8") if decisions else None
            if log:
                simulation.observer = lambda placement, log=log: log.write(
                    json.dumps(_record(placement), separators=(",", ":")) + "\n")
            try:
                for request in stream:
                    simulation.offer(request)
                    if checkpoint and checkpoint_every \
                            and simulation.consumed % checkpoint_every == 0:
                        if log:
                            log.flush()
                        _save(checkpoint, {"config_sha256": scenario.digest, "limit": limit,
                                           "state": simulation.state()})
            finally:
                if log:
                    log.close()
            result = simulation.finish()
            result["repeat"] = repeat
            results.append(result)
    report = {"scenario": scenario.name, "config_sha256": scenario.digest,
              "request_limit": limit, "results": [select(result, scenario) for result in results]}
    if scenario.repeats > 1:
        report["summary"] = summarize_repeats(results, scenario)
    return report


def summarize_repeats(results: list[dict], scenario: Scenario) -> dict:
    """Mean and sample standard deviation of each scalar result, per method."""
    summary = {}
    for name in dict.fromkeys(result["method"] for result in results):
        rows = [result for result in results if result["method"] == name]
        fields = {}
        for key, value in rows[0].items():
            if key == "repeat" or type(value) not in (int, float):
                continue
            if scenario.outputs is not None and key not in scenario.outputs:
                continue
            values = [row[key] for row in rows if type(row.get(key)) in (int, float)]
            if len(values) == len(rows):
                fields[key] = {"mean": mean(values), "stdev": stdev(values), "runs": len(values)}
        summary[name] = fields
    return summary


def export_trace(scenario: Scenario, target: Path, *, repeat: int = 0,
                 limit: int | None = None) -> dict:
    """Write the request stream of one repeat to a trace file."""
    stream = requests_for(scenario, repeat)
    if limit is not None:
        stream = islice(stream, limit)
    return {"scenario": scenario.name, "trace": str(target), "repeat": repeat,
            "trace_sha256": workload.write_trace(target, stream)}


def verify(scenario: Scenario, method: str, decisions: Path, *,
           limit: int | None = None) -> dict:
    """Recompute a finished run from its recorded decisions and report the results.

    The decisions are applied by a method that makes no choices of its own, on
    a fresh substrate with strict capacity accounting. The comparison excludes
    decision times, method statistics and rejection reasons.
    """
    if method in SHARED_BACKUP:
        raise ValueError(f"{method} shares backup bandwidth between links and cannot be "
                         "verified from per-link decisions")
    records = {}
    with decisions.open(encoding="utf-8") as lines:
        for number, line in enumerate(lines, 1):
            try:
                record = json.loads(line)
                records[record["id"]] = record
            except (ValueError, KeyError, TypeError) as error:
                raise ValueError(f"{decisions} line {number} is not a decision record") from error
    simulation = simulation_for(scenario, Recorded(method, records,
                                                   disjointness=scenario.disjointness))
    stream = requests_for(scenario)
    result = simulation.run(islice(stream, limit) if limit is not None else stream)
    result["repeat"] = 0
    return comparable(result)


def comparable(result: dict) -> dict:
    """Fields reproducible from placements without repeating the method's search."""
    return {key: value for key, value in result.items() if key not in UNCOMPARED}


def differences(expected: dict, actual: dict) -> list[str]:
    """Names of the comparable results that differ between two runs."""
    expected, actual = comparable(expected), comparable(actual)
    return sorted(key for key in expected.keys() | actual.keys()
                  if not _same(expected.get(key), actual.get(key)))


def _same(left, right) -> bool:
    if isinstance(left, float) or isinstance(right, float):
        return type(left) in (int, float) and type(right) in (int, float) \
            and abs(left - right) <= 1e-9 * max(1.0, abs(left), abs(right))
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(_same, left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same(left[key], right[key]) for key in left)
    return left == right


def sensitivity(scenario: Scenario, method: str, grid: dict[str, list[float]], *,
                limit: int | None = None) -> dict:
    """Cost of one run's placements under each combination of cost parameters.

    The run is simulated once and its placements are costed again for every
    combination, so admissions, routes and failure results cannot differ.
    """
    if scenario.cost is None:
        raise ValueError("the scenario has no cost section")
    simulation = simulation_for(scenario, build_method(method, scenario))
    admitted = []
    simulation.observer = admitted.append
    stream = requests_for(scenario)
    base = simulation.run(islice(stream, limit) if limit is not None else stream)
    rows = []
    for values in product(*grid.values()):
        overrides = dict(zip(grid, values))
        simulation.cost_overrides = overrides
        simulation.cost_problem = None
        known = COST_NAMES if scenario.smartnic is not None else ()
        missing = scenario.cost.missing((*overrides, *known))
        if missing:
            raise ValueError(f"cost formulas use undefined names: {', '.join(missing)}")
        costs = [simulation._cost(placement) for placement in admitted]
        split, join = sum(cost[0] for cost in costs), sum(cost[1] for cost in costs)
        rows.append({**overrides, "split_cost": split, "join_cost": join,
                     "split_join_cost": split + join})
    return {"scenario": scenario.name, "method": method, "admitted_links": base["admitted_links"],
            "acceptance_ratio": base["acceptance_ratio"],
            "survivability": base["survivability"], "grid": rows}


def _record(placement) -> dict:
    return {"id": placement.link.link_id,
            "routes": [[list(node) for node in route] for route in placement.routes],
            "traffic_mbps": list(placement.traffic_mbps),
            "reserved_mbps": list(placement.reserved_mbps), "detail": placement.detail}


def _save(path: Path, data: dict) -> None:
    """Write a checkpoint so that an interrupted write never leaves half a file."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    temporary.replace(path)
