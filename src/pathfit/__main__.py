"""Check a study, replay a recorded run, or simulate a scenario."""

import argparse
from dataclasses import asdict, replace
import json
from pathlib import Path

from .configuration import Replay, Study, load_replay, load_study
from .experiment import Request, evaluate_trace, plan_pathfit
from .runner import (FULL_RUN_LINKS, comparable, describe, differences, export_trace,
                     sensitivity, simulate, verify)
from .scenario import METHODS, load_scenario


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


def scenario_commands(commands) -> None:
    """Commands that read a scenario file and make their own decisions."""
    def add(name, help_text, method=False):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("scenario", type=Path, help="scenario file (.yml)")
        command.add_argument("--limit", type=int, metavar="N",
                             help="process only the first N requests")
        if method:
            command.add_argument("--method", required=True, choices=METHODS)
        return command

    simulate = add("simulate", "run the scenario's methods on the same generated requests")
    simulate.add_argument("--method", action="append", choices=METHODS,
                          help="run only this method; repeat the option for several")
    simulate.add_argument("--dry-run", action="store_true",
                          help="show what would run and its size, without running")
    simulate.add_argument("--full", action="store_true",
                          help=f"allow a workload above {FULL_RUN_LINKS} links")
    simulate.add_argument("--checkpoint", type=Path, help="file to save progress to")
    simulate.add_argument("--checkpoint-every", type=int, metavar="N", default=10000,
                          help="save progress every N requests (default 10000)")
    simulate.add_argument("--resume", type=Path, help="continue from this checkpoint file")
    simulate.add_argument("--decisions", type=Path,
                          help="write each admitted link's placement to this file")
    compare = add("compare", "the same as simulate with every configured method")
    compare.add_argument("--full", action="store_true")
    for command in (simulate, compare):
        command.add_argument("--backend", choices=("highs", "gurobi"),
                             help="solver for simple_op, instead of the scenario's")
    generate = add("generate", "write the scenario's request stream to a trace file")
    generate.add_argument("--output", "-o", type=Path, required=True)
    generate.add_argument("--repeat", type=int, default=0)
    verify = add("verify", "recompute a run from its recorded decisions", method=True)
    verify.add_argument("--decisions", type=Path, required=True)
    verify.add_argument("--expect", type=Path,
                        help="results of the original run, as saved from simulate")
    sweep = add("sensitivity", "cost of one run under several cost parameter values",
                method=True)
    sweep.add_argument("--set", action="append", required=True, metavar="NAME=V1,V2,...",
                       dest="grid", help="values of one cost parameter; repeat for more")


def run_simulate(args) -> dict:
    scenario = load_scenario(args.scenario)
    if args.backend and "simple_op" in scenario.methods:
        methods = {**scenario.methods,
                   "simple_op": {**scenario.methods["simple_op"], "backend": args.backend}}
        scenario = replace(scenario, methods=methods)
    if getattr(args, "dry_run", False):
        return describe(scenario)
    return simulate(scenario, getattr(args, "method", None), full=args.full, limit=args.limit,
                    checkpoint=getattr(args, "checkpoint", None),
                    checkpoint_every=getattr(args, "checkpoint_every", None),
                    resume=getattr(args, "resume", None),
                    decisions=getattr(args, "decisions", None))


def run_verify(args) -> dict:
    scenario = load_scenario(args.scenario)
    result = verify(scenario, args.method, args.decisions, limit=args.limit)
    if args.expect is None:
        return result
    saved = json.loads(args.expect.read_text(encoding="utf-8"))
    original = [row for row in saved.get("results", []) if row.get("method") == args.method
                and row.get("repeat", 0) == 0]
    if len(original) != 1:
        raise ValueError(f"{args.expect} does not hold one {args.method} result of repeat 0")
    differing = [name for name in differences(original[0], result) if name in original[0]]
    return {"method": args.method, "verified": not differing, "differences": differing,
            "compared_results": len(comparable(original[0]))}


def run_sensitivity(args) -> dict:
    grid = {}
    for entry in args.grid:
        name, _, values = entry.partition("=")
        try:
            grid[name] = [float(value) for value in values.split(",")]
        except ValueError as error:
            raise ValueError(f"--set {entry} must look like NAME=1,2,3") from error
    return sensitivity(load_scenario(args.scenario), args.method, grid, limit=args.limit)


SCENARIO_COMMANDS = {
    "simulate": run_simulate,
    "compare": run_simulate,
    "generate": lambda args: export_trace(load_scenario(args.scenario), args.output,
                                          repeat=args.repeat, limit=args.limit),
    "verify": run_verify,
    "sensitivity": run_sensitivity,
}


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
    scenario_commands(commands)
    args = parser.parse_args()

    try:
        if args.command in SCENARIO_COMMANDS:
            print(json.dumps(SCENARIO_COMMANDS[args.command](args), indent=2, allow_nan=False))
            return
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
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))
    print(json.dumps(output, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
