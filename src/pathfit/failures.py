"""Link failures: which links fail, in which order, and what a frozen cohort keeps.

``failure_sequence`` turns the ``failures`` section of a scenario into the
ordered links that fail. ``evaluate`` fails them one at a time on a cohort of
admitted virtual links and returns the curves; ``check_invariants`` verifies
properties every such result must have.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import fsum, isfinite
import random

import networkx as nx

from .methods.base import Method
from .model import Placement
from .topology import Link, link_key

KINDS = ("sampled", "listed", "none")
TIERS = ("access", "edge_aggregation", "aggregation_core")
FIELDS = {"sampled": {"kind", "count", "seed", "tiers"},
          "listed": {"kind", "links"},
          "none": {"kind"}}
FRACTIONS = ("connectivity_fraction", "full_recovery_fraction", "bandwidth_restored_fraction")
TOLERANCE = 1e-9


@dataclass(frozen=True)
class FailureSettings:
    """The validated ``failures`` section of a scenario."""

    kind: str = "none"
    count: int = 0
    seed: int | None = None
    tiers: tuple[str, ...] = TIERS
    links: tuple[Link, ...] = ()


def _integer(value, field: str, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"failures.{field} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"failures.{field} must be at least {minimum}")
    return value


def _node(value, field: str):
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or not isinstance(value[0], str)
            or any(isinstance(part, bool) or not isinstance(part, int) for part in value[1:])):
        raise ValueError(f"{field} must be a node written as [tier, pod_or_group, index]")
    return tuple(value)


def load_settings(mapping: Mapping) -> FailureSettings:
    """Validate the ``failures`` section; every error names ``failures.<field>``."""
    if not isinstance(mapping, Mapping):
        raise ValueError("failures must be a mapping")
    kind = mapping.get("kind")
    if kind not in KINDS:
        raise ValueError(f"failures.kind must be one of {', '.join(KINDS)}")
    for key in mapping:
        if key not in FIELDS[kind]:
            known = any(key in fields for fields in FIELDS.values())
            raise ValueError(f"failures.{key} is not used with kind {kind}" if known
                             else f"failures.{key} is not a known field")
    if kind == "none":
        return FailureSettings()

    if kind == "listed":
        raw = mapping.get("links")
        if not isinstance(raw, (list, tuple)):
            raise ValueError("failures.links must be a list of links")
        links = []
        for position, pair in enumerate(raw):
            field = f"failures.links[{position}]"
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError(f"{field} must be a link written as two nodes")
            link = link_key(_node(pair[0], field), _node(pair[1], field))
            if link in links:
                raise ValueError(f"{field} repeats an earlier link")
            links.append(link)
        return FailureSettings("listed", len(links), links=tuple(links))

    for field in ("count", "seed"):
        if field not in mapping:
            raise ValueError(f"failures.{field} is required with kind sampled")
    tiers = mapping.get("tiers", list(TIERS))
    if (not isinstance(tiers, (list, tuple)) or not tiers
            or any(not isinstance(tier, str) or tier not in TIERS for tier in tiers)
            or len(set(tiers)) != len(tiers)):
        raise ValueError(f"failures.tiers must be a non-empty list of distinct tiers from "
                         f"{', '.join(TIERS)}")
    return FailureSettings("sampled", _integer(mapping["count"], "count", 0),
                           _integer(mapping["seed"], "seed"), tuple(tiers))


def failure_sequence(graph: nx.Graph, settings: FailureSettings) -> tuple[Link, ...]:
    """The links that fail, in order, normalized with ``link_key``.

    A sampled sequence depends only on the graph, the tiers, the count and the
    seed, so every method is measured against the same failures.
    """
    if settings.kind == "none":
        return ()
    if settings.kind == "listed":
        for position, link in enumerate(settings.links):
            if not graph.has_edge(*link):
                raise ValueError(f"failures.links[{position}] is not a link of the topology")
        return settings.links

    tiers = set(settings.tiers)
    eligible = sorted(link_key(left, right)
                      for left, right, tier in graph.edges(data="tier") if tier in tiers)
    if settings.count > len(eligible):
        raise ValueError(f"failures.count is {settings.count} but only {len(eligible)} "
                         f"links are eligible")
    return tuple(random.Random(settings.seed).sample(eligible, settings.count))


def evaluate(method: Method, cohort: Sequence[Placement], sequence: Sequence[Link]) -> dict:
    """Fail the links of ``sequence`` one at a time and measure the frozen cohort.

    Failures accumulate: nothing is repaired or rerouted and no request
    arrives or leaves. Every list in the result has one value per step, step 0
    being the state before any failure. The fractions are always taken over
    the whole original cohort.

    A link of the cohort is connected while at least one of its embedded paths
    lost no physical link. A path counts as present even when its traffic and
    its reservation are zero, so a standby route keeps a link connected.
    Delivered bandwidth comes from ``method.delivered``, called once per step
    with the whole failed set.
    """
    sequence = [link_key(*link) for link in sequence]
    if len(set(sequence)) != len(sequence):
        raise ValueError("a failure sequence must add a distinct link at each step")

    steps = len(sequence) + 1
    demands = [placement.link.demand_mbps for placement in cohort]
    total_demand = fsum(demands)
    result = {
        "cohort_links": len(cohort),
        "cohort_demand_mbps": total_demand,
        "failed_links": [[list(left), list(right)] for left, right in sequence],
        "path_count_histogram": {str(paths): links for paths, links in sorted(
            Counter(len(placement.paths) for placement in cohort).items())},
        **{name: [None] * steps for name in FRACTIONS},
        "affected_links": [0] * steps,
        "lost_paths": [0] * steps,
    }
    if not cohort:
        result["note"] = "empty cohort"
        return result

    # One pass over the cohort: which paths use each physical link.
    users: dict[Link, list[int]] = {}
    owner = []                                   # path number -> position in the cohort
    alive = [len(placement.paths) for placement in cohort]
    for position, placement in enumerate(cohort):
        for path in placement.paths:
            for link in set(path):
                users.setdefault(link, []).append(len(owner))
            owner.append(position)
    lost = bytearray(len(owner))
    touched = bytearray(len(cohort))
    connected = sum(1 for paths in alive if paths)
    affected = lost_paths = 0
    failed: set[Link] = set()

    for step in range(steps):
        if step:
            link = sequence[step - 1]
            failed.add(link)
            for number in users.get(link, ()):
                if lost[number]:
                    continue
                lost[number] = 1
                lost_paths += 1
                position = owner[number]
                if not touched[position]:
                    touched[position] = 1
                    affected += 1
                alive[position] -= 1
                connected -= not alive[position]

        delivered = method.delivered(cohort, frozenset(failed))
        if len(delivered) != len(cohort):
            raise ValueError(f"delivered returned {len(delivered)} values for a cohort of "
                             f"{len(cohort)} links")
        full = 0
        served = []
        for demand, rate in zip(demands, delivered):
            if not isfinite(rate) or rate < 0:
                raise ValueError(f"delivered returned {rate}; a rate must be finite and "
                                 f"not negative")
            full += rate >= demand - TOLERANCE
            served.append(min(demand, rate))

        result["connectivity_fraction"][step] = connected / len(cohort)
        result["full_recovery_fraction"][step] = full / len(cohort)
        result["bandwidth_restored_fraction"][step] = (fsum(served) / total_demand
                                                       if total_demand > 0 else None)
        result["affected_links"][step] = affected
        result["lost_paths"][step] = lost_paths
    return result


def check_invariants(result: dict) -> list[str]:
    """Violations of what every ``evaluate`` result must satisfy; empty when fine.

    The bound on connectivity assumes the embedded paths of a link share no
    physical link, so one failure removes at most one of them.
    """
    problems = []
    steps = len(result["failed_links"]) + 1
    for name in (*FRACTIONS, "affected_links", "lost_paths"):
        if len(result[name]) != steps:
            problems.append(f"{name} has {len(result[name])} values for {steps} steps")
    if problems:
        return problems

    for name in FRACTIONS:
        for step, value in enumerate(result[name]):
            if value is not None and not 0 <= value <= 1:
                problems.append(f"{name} is {value} at step {step}, outside [0, 1]")

    connectivity = result["connectivity_fraction"]
    histogram = result["path_count_histogram"]
    for step, value in enumerate(connectivity):
        if value is None:
            continue
        if step and connectivity[step - 1] is not None and value > connectivity[step - 1]:
            problems.append(f"connectivity_fraction rises from {connectivity[step - 1]} to "
                            f"{value} at step {step}")
        floor = (sum(links for paths, links in histogram.items() if int(paths) > step)
                 / result["cohort_links"])
        if value < floor - TOLERANCE:
            problems.append(f"connectivity_fraction is {value} at step {step}, below the "
                            f"{floor} of links with more than {step} paths")
        full = result["full_recovery_fraction"][step]
        if full is not None and full > value + TOLERANCE:
            problems.append(f"full_recovery_fraction {full} exceeds connectivity_fraction "
                            f"{value} at step {step}")
    return problems
