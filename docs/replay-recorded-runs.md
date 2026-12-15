# Replay runs recorded elsewhere

Use `replay` to recompute a recorded PathFit run. The YAML **study file**
describes the network, workloads and cost model. The YAML **run file** supplies
requests, candidate paths, failure probabilities, reservations and the failure
sequence. [examples/config](../examples/config/) contains a sample pair.

> [!note]
> **Replay** uses a separate file format. To run a selection of embedding
> methods, use a [scenario file](scenario-file.md). For JSON Lines decisions
> saved by `simulate`, use [`verify`](check-a-run.md).

## Select the rules of the replay

In the study file, use `model` to select the path and survivability rules
and `outputs` to choose the fields to print. This example overrides both
replay defaults.

```yaml
model:
  disjointness: link          # defaults to switch
  survivability: connectivity # defaults to full_recovery
outputs: [acceptance_ratio, survivability, split_join_cost]
```

- `disjointness` — `link` accepts candidate paths that share a switch but no
  physical link. `switch` also forbids a shared switch.
- `survivability` — select `connectivity` or `full_recovery` as the reported
  curve. The simulator computes both curves and the restored bandwidth fraction.
- `outputs` — the result fields to print, in that order. Without it, every
  field is printed.

`replay --model link` applies `link` and `connectivity` to one run, and
`replay --model switch` applies `switch` and `full_recovery`, whatever the study
file says.

The study file may give the cost as `split_factor` and `join_factor` instead of
formulas. It then uses the default equations with those two factors, and each
run file supplies `offload_limit` (`kappa`) and `software_penalty`
(`lambda_soft`). A run file may also give these two values to replace the
study's `kappa` and `lambda_soft` for that run.

## Try the example files

```bash
../pathfit-venv/bin/python -m pathfit --config examples/config/study.example.yml \
  replay examples/config/replay.example.yml
```

The example study omits `outputs`, so the JSON includes all replay fields.
Look for `split_join_cost` to see the cost under the configured formulas and
`survivability_metric` to identify the curve in `survivability`.

## Replay your own recorded runs

The study format requires a `reference` for each of `pathfit`, `fbs`, `sbs`
and `simple_op`. The `simple_op` entry also requires `solver: gurobi` and a
positive integer `time_limit_seconds`. These entries describe the recorded
setup. Replay reads the reservations directly and does not invoke a solver.

1. Copy `examples/config/study.example.yml` to `config/study.yml` and replace
   its values with those of your study. `config/study.yml` is the
   default study file, so `--config` is not needed for it.
2. Copy `examples/config/replay.example.yml` to a file under `config/` for each
   recorded run, and fill it from that run. Give every run of a scenario its
   own `run_id`.
3. List each run file under its scenario's `replay_files`, as a path relative
   to the study file.
4. Check the study, then replay a run. `<run-file>` is the path of one run file.

```text
../pathfit-venv/bin/python -m pathfit check
../pathfit-venv/bin/python -m pathfit replay <run-file>
```

`check` validates the study and its listed run files. It reports
`missing_runs` relative to `independent_runs`. Use `topology <name>` to build
one of the configured topologies. If a recorded decision violates the
disjointness rule, leaves too little bandwidth after a path failure or
exceeds the remaining capacity, `replay` reports the request that failed.

> [!important]
> Git ignores `config/` and `runs/`. Files placed there stay on your machine.

[Back to the README](../README.md)
