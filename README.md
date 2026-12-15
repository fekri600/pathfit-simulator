# PathFit experiments

This repository holds the simulation code for the PathFit manuscript's
Experiment section. It builds the multi-homed Fat-Tree substrate with NetworkX,
applies the PathFit embedding (Algorithm 1) to an online sequence of requests,
and replays recorded runs to recompute the acceptance ratio, survivability,
restored bandwidth and split/join cost.

A study is described by two kinds of YAML file. A **study file** lists the
topologies, workloads, cost factors, methods and scenarios. A **run file**
records one run of one scenario: its requests, candidate paths, path failure
probabilities, reservations and failure sequence.

> [!note]
> The commands **replay** recorded runs. The modules that generate candidate
> paths, solve the reservation problem and account for link capacity exist and
> are tested, but no command generates request arrivals with them yet. The
> **FBS**, **SBS** and **SiMPLE-OP** baselines are not implemented; the study
> file only names them with their references.

## Repository contents

- `src/pathfit/topology.py` — Fat-Tree construction and its node, link and capacity summary.
- `src/pathfit/experiment.py` — PathFit admission and the failure metrics.
- `src/pathfit/routing.py` — candidate routes between two servers, link-disjoint or switch-disjoint.
- `src/pathfit/reliability.py` — sources of the failure probability of a path.
- `src/pathfit/reservations.py` — the smallest reservation that keeps the demand after one path is lost.
- `src/pathfit/ledger.py` — strict accounting of capacity, reservations and traffic on each link.
- `src/pathfit/cost.py` — split and join cost formulas read from the study file.
- `src/pathfit/configuration.py` — loading and validation of the study and run files.
- `src/pathfit/__main__.py` — the `check`, `topology` and `replay` commands.
- `examples/config/` — a synthetic study file and run file on a degree-4 Fat-Tree.
- `tests/` — unit tests for every module, with their study and run files in `tests/fixtures/`.

## Before you start

- Python 3.11. Check it with `python3.11 --version`.
- Network access to PyPI for the first installation. `requirements.txt` pins
  NetworkX 2.8 and PyYAML 6.0.2.
- Run every command from the repository root. The commands below use a virtual
  environment in `../pathfit-venv`, beside the checkout.

## Step 1 — Install the dependencies

```bash
python3.11 -m venv ../pathfit-venv
../pathfit-venv/bin/python -m pip install -r requirements.txt
export PYTHONPATH=src
```

`PYTHONPATH` applies to the current terminal only. Set it again in each new
terminal.

## Step 2 — Check the example study

`check` validates a study file and every run file it lists, and reports how many
of the required independent runs each scenario has.

```bash
../pathfit-venv/bin/python -m pathfit --config examples/config/paper.example.yml check
```

> **Expected result**
>
> The example scenario `demo` has its one required run.
>
> ```text
>   "scenarios": {
>     "demo": {
>       "recorded_runs": 1,
>       "missing_runs": 0
>     }
>   },
> ```

`topology` builds one topology of the study file by name, here the example's
`demo`, and compares its size with the counts written in the file.

```bash
../pathfit-venv/bin/python -m pathfit --config examples/config/paper.example.yml topology demo
```

> **Expected result**
>
> ```text
>   "degree": 4,
>   "servers": 16,
>   "switches": 20,
>   "links": 64,
> ```

## Step 3 — Replay the example run

`replay` admits the requests of a run file in arrival order, releases capacity
at each departure, and then fails the listed links one at a time.

```bash
../pathfit-venv/bin/python -m pathfit --config examples/config/paper.example.yml \
  replay examples/config/replay.example.yml
```

> **Expected result**
>
> ```text
>   "evaluated": 1,
>   "admitted": 1,
>   "snapshot_admitted": 1,
>   "survivability": [
>     1.0,
>     1.0,
>     0.0
>   ],
>   "split_join_cost": 26.0,
>   "bandwidth_restored_fraction": [
>     1.0,
>     1.0,
>     0.0
>   ],
>   "acceptance_ratio": 1.0
> ```

The result fields are:

- `evaluated`, `admitted`, `acceptance_ratio` — requests processed, requests
  admitted, and their ratio.
- `snapshot_admitted` — admitted requests that are active at `snapshot_time`.
  The failure sequence is applied to these requests only.
- `survivability` — the curve selected by the study file's `model` section
  (see [Model options](#model-options)); `survivability_metric` names it. The
  first value is before any failure; each later value follows one more failed
  link.
- `connectivity_fraction` — the fraction of those requests that keep at least
  one embedded path.
- `full_recovery_fraction` — the fraction that still receive their full demand.
- `bandwidth_restored_fraction` — the fraction of their total demand that is
  still delivered.
- `split_cost`, `join_cost`, `split_join_cost` — the summed costs of the
  admitted requests and their total.
- `config_sha256`, `replay_sha256` — SHA-256 digests of the study file and the
  run file that produced the result.

## Model options

A study file selects how the simulator behaves. Every option has a default, so
a study file without these sections behaves as before.

```yaml
model:
  disjointness: link          # link or switch; default switch
  survivability: connectivity # connectivity or full_recovery; default full_recovery
outputs: [acceptance_ratio, survivability, split_join_cost]
```

- `disjointness` — `link` accepts candidate paths that share a switch but no
  physical link, as the paper specifies. `switch` also forbids a shared switch.
- `survivability` — which curve is reported as `survivability`. `connectivity`
  is the paper's definition. All three curves are always computed.
- `outputs` — the result fields to print, in that order. Without it, every
  field is printed.

`replay --model paper` applies `link` and `connectivity` to one run, and
`replay --model legacy` applies `switch` and `full_recovery`, whatever the study
file says.

### Cost equations

The `cost` section defines the split cost and the join cost of one accepted
virtual link as formulas. The paper's equations are the default:

```yaml
cost:
  parameters: {lambda_s: 10, lambda_d: 10, lambda_soft: 100, kappa: 2}
  split: "lambda_s * min(k, kappa) + lambda_soft * max(0, k - kappa)**2"
  join: "lambda_d * sum(beta**2)"
```

The values of `lambda_soft` and `kappa` above are examples; choose the values
of your study. A formula may use:

- the names under `parameters`;
- `k`, the number of selected paths, and `active`, the number that carry
  normal traffic;
- `demand`, the requested bandwidth in Mbps;
- `beta` and `reserved`, the normal traffic and the reservation on each path in
  Mbps. These are lists: arithmetic applies to each element, and `sum(...)`
  adds them up;
- numbers, `+ - * / **`, parentheses and the functions `min`, `max`, `sum`,
  `len`, `abs` and `sqrt`.

Anything else in a formula is an error. A formula has at most 500 characters and
must give one finite, nonnegative number.

The earlier form, `split_factor` and `join_factor`, still works: it uses the
paper's equations with those two factors, and each run file then supplies
`offload_limit` (kappa) and `software_penalty` (lambda_soft). A run file may
also give these two values to replace the study's `kappa` and `lambda_soft` for
that run.

## Replay a recorded run of the paper

1. Copy `examples/config/paper.example.yml` to `config/paper.yml` and replace
   its values with the manuscript's parameters. `config/paper.yml` is the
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
disjointness rule, when the
reservations do not carry the full demand after one path fails, or when a
recorded admission does not fit the remaining link capacity.

> [!important]
> Git ignores `config/` and `runs/` in this repository. Study files, run files
> and saved results placed there stay on your machine.

## Environment, seeds and result files

- **Environment**: Python 3.11 with the pinned packages of `requirements.txt`.
  The commands need no solver; Gurobi appears only as the solver name of the
  SiMPLE-OP entry in the study file.
- **Seeds**: none. The code draws no random numbers. Replaying the same study
  file and run file returns the same result, and the two digests in the result
  identify those files.
- **Result files**: none are written. Each command prints one JSON document to
  standard output. To keep a result, redirect it, for example
  `... replay <run-file> > runs/<run-id>.json` after creating `runs/`.

## Run the checks

```bash
../pathfit-venv/bin/python -m unittest discover -s tests -v
```

The run ends with `OK` after 138 tests. They cover the Fat-Tree counts and
connection pattern, admission and recovery, the model options, candidate
routing, reservations, the capacity ledger, the cost formulas, the path failure
probabilities and the validation of the study and run files.
