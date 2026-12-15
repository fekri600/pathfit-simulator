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
> The code **replays** recorded runs. It does not generate request arrivals or
> candidate paths, and it does not solve the reservation problem. It also does
> not implement the **FBS**, **SBS** or **SiMPLE-OP** baselines; the study file
> only names them with their references.

## Repository contents

- `src/pathfit/topology.py` — Fat-Tree construction and its node, link and capacity summary.
- `src/pathfit/experiment.py` — PathFit admission, the split/join cost and the recovery metrics.
- `src/pathfit/configuration.py` — loading and validation of the study and run files.
- `src/pathfit/__main__.py` — the `check`, `topology` and `replay` commands.
- `examples/config/` — a synthetic study file and run file on a degree-4 Fat-Tree.
- `tests/` — unit tests for the topology, the embedding and the YAML loading.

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
- `survivability` — the fraction of those requests that still receive their
  full demand. The first value is before any failure; each later value follows
  one more failed link.
- `bandwidth_restored_fraction` — the fraction of their total demand that is
  still delivered, at the same points.
- `split_join_cost` — the summed split/join cost of the admitted requests.
- `config_sha256`, `replay_sha256` — SHA-256 digests of the study file and the
  run file that produced the result.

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
inconsistent: for example, when the candidate paths share a switch, when the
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

The run ends with `OK` after nine tests. They cover the server, switch and link
counts and the connection pattern of the degree-24 and degree-48 Fat-Trees,
admission, cost and recovery on a degree-4 Fat-Tree, and the validation of the
example study and run files.
