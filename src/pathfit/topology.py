"""The multi-homed Fat-Tree described in the manuscript's Experiment section."""

import argparse
from collections import Counter
from itertools import product
import json

import networkx as nx


Node = tuple[str, int, int]
Link = tuple[Node, Node]


def link_key(left: Node, right: Node) -> Link:
    return (left, right) if left < right else (right, left)


def build_fat_tree(degree: int, *, access_mbps: int = 1000) -> nx.Graph:
    if degree < 2 or degree % 2:
        raise ValueError("Fat-Tree degree must be a positive even integer")

    graph = nx.Graph(degree=degree)
    half = degree // 2
    if access_mbps <= 0:
        raise ValueError("access capacity must be positive")
    fabric_mbps = half * access_mbps

    for pod, server in product(range(degree), range(half**2)):
        host = ("server", pod, server)
        for edge in range(half):
            graph.add_edge(host, ("edge", pod, edge), tier="access",
                           capacity_mbps=access_mbps, residual_mbps=access_mbps)

    for pod, index, peer in product(range(degree), range(half), range(half)):
        graph.add_edge(("edge", pod, index), ("aggregation", pod, peer),
                       tier="edge_aggregation", capacity_mbps=fabric_mbps,
                       residual_mbps=fabric_mbps)
        graph.add_edge(("aggregation", pod, index), ("core", index, peer),
                       tier="aggregation_core", capacity_mbps=fabric_mbps,
                       residual_mbps=fabric_mbps)
    return graph


def summarize(graph: nx.Graph) -> dict:
    nodes = Counter(tier for tier, _, _ in graph)
    links = Counter(data["tier"] for _, _, data in graph.edges(data=True))
    capacities = {}
    for _, _, data in graph.edges(data=True):
        capacities.setdefault(data["tier"], set()).add(data["capacity_mbps"])
    return {
        "degree": graph.graph["degree"],
        "servers": nodes["server"],
        "switches": graph.number_of_nodes() - nodes["server"],
        "links": graph.number_of_edges(),
        "links_by_tier": dict(links),
        "link_capacities_mbps": {tier: sorted(values) for tier, values in capacities.items()},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("degree", type=int, choices=(24, 48))
    degree = parser.parse_args().degree
    print(json.dumps(summarize(build_fat_tree(degree)), indent=2))


if __name__ == "__main__":
    main()
