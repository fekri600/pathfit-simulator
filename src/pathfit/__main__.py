"""Inspect the paper settings or replay a recorded PathFit run."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path

from .configuration import Replay, Study, load_replay, load_study
from .experiment import Request, evaluate_trace, plan_pathfit


def check_study(study: Study) -> dict:
    scenarios = {}
    for name, scenario in study.scenarios.items():
        run_ids = set()
        for file in scenario.replay_files:
            replay = load_replay(file, study)
            if replay.scenario != name or replay.run_id in run_ids:
                raise ValueError(f"{file} has the wrong scenario or a duplicate run ID")
            run_ids.add(replay.run_id)
        scenarios[name] = {"recorded_runs": len(run_ids),
                           "missing_runs": study.independent_runs - len(run_ids)}
    return {"config_sha256": study.digest, "scenarios": scenarios, "methods": study.methods}


MODELS = {"legacy": ("switch", "full_recovery"), "paper": ("link", "connectivity")}


def replay_pathfit(study: Study, replay: Replay, *, disjointness: str | None = None,
                   survivability: str | None = None) -> dict:
    """Recompute a recorded run. The study's model options apply unless overridden."""
    graph, _ = study.scenarios[replay.scenario].topology.build()
    disjointness = disjointness or study.disjointness
    survivability = survivability or study.survivability
    overrides = {name: value for name, value in (("kappa", replay.offload_limit),
                                                 ("lambda_soft", replay.software_penalty))
                 if value is not None}
    missing = study.cost.missing(tuple(overrides))
    if missing:
        raise ValueError(f"cost formulas use undefined names: {', '.join(missing)}")
    parts = {"split": 0.0, "join": 0.0}

    def cost_for(request: Request, embedding) -> float:
        split, join = study.cost.evaluate(embedding.demand_mbps, embedding.traffic_mbps,
                                          embedding.reserved_mbps, **overrides)
        parts["split"] += split
        parts["join"] += join
        return split + join

    def plan(request: Request):
        record = replay.requests[request.trace_id]
        probabilities = dict(zip(record.routes, record.probabilities, strict=True))
        try:
            result = plan_pathfit(graph, request, record.routes, probabilities.__getitem__,
                                  lambda demand, lower, upper: record.reservations,
                                  disjointness=disjointness)
        except ValueError as error:
            raise ValueError(f"{request.trace_id}: {error}") from error
        if result is None and record.reservations is not None:
            raise ValueError(f"{request.trace_id}: recorded admission is infeasible")
        return result

    result = evaluate_trace(
        graph, (record.request for record in replay.requests.values()), plan=plan,
        failure_sequence=replay.failures, snapshot_time=replay.snapshot_time,
        cost_for=cost_for, survivability_metric=survivability,
    )
    return {"scenario": replay.scenario, "run_id": replay.run_id, "source": replay.source,
            "method": "pathfit", "config_sha256": study.digest, "replay_sha256": replay.digest,
            **asdict(result), "acceptance_ratio": result.acceptance_ratio,
            "split_cost": parts["split"], "join_cost": parts["join"]}


def select_outputs(result: dict, study: Study) -> dict:
    """Keep only the results the study file asks for; all of them by default."""
    return result if study.outputs is None else {name: result[name] for name in study.outputs}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config/paper.yml"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="validate the YAML and list missing recorded runs")
    topology = commands.add_parser("topology", help="build one configured topology")
    topology.add_argument("name")
    replay = commands.add_parser("replay", help="verify a recorded PathFit run")
    replay.add_argument("file", type=Path)
    replay.add_argument("--model", choices=sorted(MODELS),
                        help="override the study's model options: paper uses link-disjoint "
                             "paths and connectivity survivability, legacy uses "
                             "switch-disjoint paths and full-recovery survivability")
    args = parser.parse_args()

    try:
        study = load_study(args.config)
        if args.command == "check":
            output = check_study(study)
        elif args.command == "topology":
            if args.name not in study.topologies:
                raise ValueError(f"unknown topology {args.name}")
            _, output = study.topologies[args.name].build()
        else:
            disjointness, survivability = MODELS.get(args.model, (None, None))
            output = select_outputs(
                replay_pathfit(study, load_replay(args.file, study), disjointness=disjointness,
                               survivability=survivability), study)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(output, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
