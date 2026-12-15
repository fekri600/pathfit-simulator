# PathFit simulator

A simulator for survivable virtual link embedding in multi-homed Fat-Tree data
center networks. You describe a study in one YAML **scenario file**; the
simulator generates online requests, embeds them, fails substrate links and
prints acceptance, survivability, cost and decision time as JSON. Each server
can have a SmartNIC with its own offload limit.

Four embedding methods are included as examples: PathFit, full backup, shared
backup and SiMPLE-OP. They run on the same requests and the same failed links,
and you can add your own.

## Repository contents

- `examples/scenarios/` — scenario files to run and copy.
- `examples/config/` — files for the `replay` command.
- `docs/` — the reference pages listed under [Documentation](#documentation).
- `src/pathfit/` — the simulator; `methods/` holds the embedding methods.
- `tests/` — the unit tests.

## Before you start

- Python 3.11. Check it with `python3.11 --version`.
- Network access to PyPI for the first installation. `requirements.txt` pins
  NetworkX 2.8, PyYAML 6.0.2 and SciPy 1.17.1.
- Run every command from the repository root. The commands use a virtual
  environment in `../pathfit-venv`, beside the checkout.

## Step 1 — Install the dependencies

```bash
python3.11 -m venv ../pathfit-venv
../pathfit-venv/bin/python -m pip install -r requirements.txt
export PYTHONPATH=src
```

`PYTHONPATH` applies to the current terminal only. Set it again in each new
terminal.

## Step 2 — Look at a scenario

`--dry-run` validates a scenario file and prints what a run would do.

```bash
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/demo.yml --dry-run
```

> **Expected result**
>
> The demo offers 200 virtual links on a degree-6 Fat-Tree to four methods.
>
> ```text
>   "topology": {
>     "degree": 6,
>     "access_link_mbps": 1000,
>     "servers": 54,
>     "switches": 45,
>     "links": 270
>   },
> ```

## Step 3 — Compare the methods

`compare` runs every method of the scenario. The congested scenario has too
little capacity, so some requests are rejected.

```bash
../pathfit-venv/bin/python -m pathfit compare examples/scenarios/congested.yml
```

> **Expected result**
>
> One object per method. The first is PathFit:
>
> ```text
>       "method": "pathfit",
>       "repeat": 0,
>       "acceptance_ratio": 0.22333333333333333,
>       "request_acceptance_ratio": 0.30344827586206896,
>       "rejections": {
>         "fewer_than_two_paths": 8,
>         "insufficient_capacity": 225
>       },
>       "survivability": [
>         1.0,
>         1.0,
>         0.8888888888888888,
>         0.8888888888888888,
>         0.8888888888888888
>       ],
>       "split_join_cost": 505740.0
> ```

`survivability` has one value before any failure and one more after each failed
link. To run one method, use `simulate` with `--method pathfit`; repeat the
option for several.

## Step 4 — Write your own scenario

Copy `examples/scenarios/demo.yml` and change its values. Each section sets one
part of the study: `topology`, `model`, `workload`, `routing`, `reliability`,
`failures`, `snapshot`, `smartnic`, `cost`, `methods`, `repeats` and `outputs`. The
`outputs` list selects the results that are printed.

> [!important]
> The values in the shipped scenario files are **examples**. Set the seeds, the
> workload, the failures and the cost parameters to those of your study.

Each command prints one JSON document. Redirect it to keep it, for example
`... compare <scenario> > runs/<name>.json` after creating `runs/`. The same
scenario file gives the same results on every run, except for the measured
times.

## Run the checks

```bash
../pathfit-venv/bin/python -m unittest discover -s tests
```

The run ends with `OK`.

## Documentation

- [Scenario file](docs/scenario-file.md) — every section and option, with its default.
- [Results](docs/results.md) — the meaning of every result field.
- [Components and how they communicate](docs/components.md) — diagrams of the modules, one run, one request and the failure analysis.
- [Included methods](docs/methods.md) — what the four methods do, and how to add your own.
- [SmartNICs](docs/smartnics.md) — give each server a SmartNIC offload limit, and choose whether it limits the paths.
- [Cost equations](docs/cost-equations.md) — write the split and join cost formulas, and compare parameter values.
- [Large scenarios and long runs](docs/long-runs.md) — run a prefix, then a full run with checkpoint and resume.
- [Record and check a run](docs/check-a-run.md) — record decisions, recompute a run from them, and reuse a request stream.
- [Replay runs recorded elsewhere](docs/replay-recorded-runs.md) — recompute results from recorded paths and reservations.
