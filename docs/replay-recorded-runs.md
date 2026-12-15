# Replay runs recorded elsewhere

The `replay` command recomputes the results of a run whose decisions were
recorded elsewhere: its requests, candidate paths, path failure probabilities
and reservations. It uses a **study file** and a **run file**;
`examples/config/` holds one of each.

## Select the rules of the replay

A study file can select the rules. Every option has a default.

```yaml
model:
  disjointness: link          # link or switch; default switch
  survivability: connectivity # connectivity or full_recovery; default full_recovery
outputs: [acceptance_ratio, survivability, split_join_cost]
```

- `disjointness` — `link` accepts candidate paths that share a switch but no
  physical link. `switch` also forbids a shared switch.
- `survivability` — which curve is reported as `survivability`: `connectivity`
  or `full_recovery`. All three curves are always computed.
- `outputs` — the result fields to print, in that order. Without it, every
  field is printed.

`replay --model link` applies `link` and `connectivity` to one run, and
`replay --model switch` applies `switch` and `full_recovery`, whatever the study
file says.

A study file may give the cost as `split_factor` and `join_factor` instead of
formulas. It then uses the default equations with those two factors, and each
run file supplies `offload_limit` (kappa) and `software_penalty`
(lambda_soft). A run file may also give these two values to replace the
study's `kappa` and `lambda_soft` for that run.

```bash
../pathfit-venv/bin/python -m pathfit --config examples/config/study.example.yml \
  replay examples/config/replay.example.yml
```

The example prints `"split_join_cost": 26.0` and the survivability curve
`[1.0, 1.0, 0.0]`. `check` validates a study file and its run files, and
`topology <name>` builds one of its topologies.

## Replay your own recorded runs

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

`check` shows the runs each scenario still lacks as `missing_runs`. `replay`
stops with an error that names the request when a recorded decision is
inconsistent: for example, when the candidate paths break the selected
disjointness rule, when the reservations do not carry the full demand after one path fails, or when a
recorded admission does not fit the remaining link capacity.

> [!important]
> Git ignores `config/` and `runs/`. Files placed there stay on your machine.

[Back to the README](../README.md)
