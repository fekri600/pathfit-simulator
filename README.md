# PathFit experiments

A simulator for survivable virtual link embedding in multi-homed Fat-Tree data
center networks, built for the experiments of the PathFit paper. It generates
online requests, embeds them with PathFit and three baseline methods, fails
substrate links and reports acceptance, survivability, cost and decision time
as JSON.

Every part is selected in one YAML **scenario file**: the topology, the
workload, the path and admission rules, the failures, the cost equations, the
methods and the results to print. The repository ships scenario files with the
paper's options and small ones that run in seconds.

> [!important]
> The paper does not state every input of its experiments, for example the
> arrival process, the seeds or two cost parameters. The shipped scenario files
> mark those values as examples. Results of this simulator are its own; it is
> not tuned to reproduce the paper's figures.

## Repository contents

- `examples/scenarios/` — scenario files: `demo.yml`, `congested.yml` and four `paper-*.yml`.
- `examples/config/` — a study file and a run file for the `replay` command.
- `docs/scenario-file.md` — every section and option of a scenario file.
- `docs/results.md` — every result field.
- `docs/methods.md` — what each method does and the choices it makes.
- `src/pathfit/` — the simulator. `engine.py` processes arrivals and
  departures, `workload.py` generates requests, `routing.py` finds candidate
  routes, `ledger.py` accounts for link capacity, `failures.py` applies
  failures, `cost.py` evaluates the cost formulas, and `methods/` holds the
  four embedding methods.
- `tests/` — unit tests for every module.

## Before you start

- Python 3.11. Check it with `python3.11 --version`.
- Network access to PyPI for the first installation. `requirements.txt` pins
  NetworkX 2.8, PyYAML 6.0.2 and SciPy 1.17.1.
- Optional: the `gurobipy` package and a Gurobi licence, only for the `gurobi`
  solver of the SiMPLE-OP method. The `highs` solver needs nothing more.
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

## Step 2 — Look at a scenario before running it

`--dry-run` validates the scenario file and prints what a run would do.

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
>   ...
>   "runs": 4,
>   "workload": {
>     "seed": 20261202,
>     ...
>     "link_budget": 200,
> ```

## Step 3 — Compare the four methods

`compare` runs every method of the scenario on the same requests and the same
failed links. The congested scenario has too little capacity, so it shows
rejections, and its `outputs` list keeps the result short.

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
link. [Results](docs/results.md) explains every field.

`simulate` is the same command with a choice of methods: add `--method pathfit`
to run one, and repeat the option for several.

## Write your own scenario

Copy `examples/scenarios/demo.yml` and change it. Its sections:

| Section | What it sets |
| --- | --- |
| `topology` | Fat-Tree degree and access link capacity. |
| `model` | Link- or switch-disjoint paths, request- or link-level admission, and the survivability curve. |
| `workload` | Number of virtual links, links per request, demand range, arrival and holding times, seed. |
| `routing` | Most paths per virtual link, and a search limit. |
| `reliability` | Failure probability assigned to each path. |
| `failures` | The links that fail: sampled from a seed, or listed. |
| `snapshot` | When the failures are applied. |
| `cost` | The split and join cost formulas and their parameters. |
| `methods` | Which of `pathfit`, `fbs`, `sbs` and `simple_op` run, with their options. |
| `repeats` | Number of independent repeats. |
| `outputs` | The result fields to print. |

[Scenario file](docs/scenario-file.md) lists every option with its default, and
[Methods](docs/methods.md) describes the four methods.

## Cost equations

The `cost` section of a scenario file or a study file defines the split cost
and the join cost of one accepted virtual link as formulas. The paper's
equations are the default:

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

## Scenarios with the paper's options

Four files hold the paper's topologies and traffic classes:

| File | Degree | Demand (Mbps) | Virtual links offered |
| --- | --- | --- | --- |
| `paper-medium-mice.yml` | 24 | 1–10 | 7,540,364 |
| `paper-medium-elephant.yml` | 24 | 10–100 | 754,036 |
| `paper-large-mice.yml` | 48 | 1–10 | 120,645,818 |
| `paper-large-elephant.yml` | 48 | 10–100 | 12,064,582 |

Each file states at its top which values come from the paper and which are
examples. They name `gurobi` as the SiMPLE-OP solver with the paper's 30-second
limit; `--backend highs` uses the open-source solver instead.

These workloads are large. A run of more than 1,000,000 virtual links starts
only with `--full`. Run a prefix first and read its `decision_seconds_per_link`
to estimate the time of a full run:

```bash
../pathfit-venv/bin/python -m pathfit compare examples/scenarios/paper-large-mice.yml \
  --limit 400 --backend highs
```

`--limit 400` processes the first 400 requests. On the degree-48 topology this
takes about ten seconds and under 1 GB of memory for the four methods.

> [!warning]
> A complete run of the large scenarios has not been made. Each method runs in
> one process, one request at a time. Estimate the time from a prefix before
> starting one, and use a checkpoint.

## Long runs: checkpoint and resume

A run of one method and one repeat can save its progress and continue later.

```bash
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/demo.yml --method sbs \
  --checkpoint runs/demo-sbs.json --checkpoint-every 25
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/demo.yml --method sbs \
  --resume runs/demo-sbs.json
```

Create `runs/` first. A resumed run gives the same results as an uninterrupted
one, except for the measured times. A checkpoint is refused when the scenario
file or `--limit` differs from the run that wrote it.

## Check a finished run independently

`--decisions` records the paths, traffic and reservations of every admitted
link. `verify` applies those decisions again on a fresh network, without making
any choice of its own, and compares the results with the original run.

```bash
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/demo.yml --method pathfit \
  --decisions runs/decisions.jsonl > runs/result.json
../pathfit-venv/bin/python -m pathfit verify examples/scenarios/demo.yml --method pathfit \
  --decisions runs/decisions.jsonl --expect runs/result.json
```

> **Expected result**
>
> ```text
>   "verified": true,
>   "differences": [],
> ```

`verify` works for `pathfit`, `fbs` and `simple_op`. It refuses `sbs`, whose
shared backup bandwidth cannot be rebuilt from per-link records.

`generate <scenario> --output <file>` writes the request stream to a trace
file. A scenario with `trace: <file>` in place of `workload` reads it back and
gives the same results.

## Cost sensitivity

`sensitivity` simulates one method once and computes the cost of its admitted
links for each combination of the given cost parameter values. The admissions
and the failure results are those of the single run, so they cannot change.

```bash
../pathfit-venv/bin/python -m pathfit sensitivity examples/scenarios/demo.yml \
  --method pathfit --set kappa=2,3 --set lambda_soft=50,100
```

## Replay a recorded run

`replay` recomputes the results of a run whose decisions were recorded
elsewhere: its requests, candidate paths, path failure probabilities and
reservations. It uses a **study file** and a **run file**; `examples/config/`
holds one of each. A study file can select the rules of the replay. Every
option has a default, so a study file without these sections behaves as before.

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

A study file may give the cost as `split_factor` and `join_factor` instead of
formulas. It then uses the paper's equations with those two factors, and each
run file supplies `offload_limit` (kappa) and `software_penalty`
(lambda_soft). A run file may also give these two values to replace the
study's `kappa` and `lambda_soft` for that run.

```bash
../pathfit-venv/bin/python -m pathfit --config examples/config/paper.example.yml \
  replay examples/config/replay.example.yml
```

The example prints `"split_join_cost": 26.0` and the survivability curve
`[1.0, 1.0, 0.0]`. `check` validates a study file and its run files, and
`topology <name>` builds one of its topologies.

### Replay your own recorded runs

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
disjointness rule, when the reservations do not carry the full demand after one path fails, or when a
recorded admission does not fit the remaining link capacity.

## Environment, seeds and result files

- **Environment**: Python 3.11 with the pinned packages of `requirements.txt`.
- **Seeds**: the scenario file holds them: `workload.seed`, `failures.seed`
  and, when used, `reliability.seed`. The same scenario file gives the same
  results on every run, except for the measured times. The `config_sha256`
  field of a result identifies the scenario file that produced it.
- **Result files**: none are written unless you ask. Each command prints one
  JSON document to standard output; redirect it to keep it, for example
  `... compare <scenario> > runs/<name>.json`. `--decisions`, `--checkpoint`
  and `generate --output` write the files you name.

> [!important]
> Git ignores `config/` and `runs/` in this repository. Files placed there stay
> on your machine.

## Run the checks

```bash
../pathfit-venv/bin/python -m unittest discover -s tests
```

The run ends with `OK` after 331 tests. They cover each module on its own, the
four methods against the same requests, protection against every single link
failure, all-or-nothing admission, checkpoint and resume, the independent
check of recorded decisions, and the validation of scenario, study and run
files.
