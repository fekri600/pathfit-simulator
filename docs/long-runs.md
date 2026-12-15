# Large scenarios and long runs

## Example workloads

Set `workload.link_budget` to the number of virtual links you want to offer.
The [example scenarios](../examples/scenarios/) below use one possible
budget, the total access bandwidth divided by mean demand and rounded to
the nearest integer. You can change the budget, network size and demand
range independently.

| Example file | `degree` | Demand range (Mbps) | `link_budget` |
| --- | --- | --- | --- |
| `degree-24-mice.yml` | 24 | 1–10 | 7,540,364 |
| `degree-24-elephant.yml` | 24 | 10–100 | 754,036 |
| `degree-48-mice.yml` | 48 | 1–10 | 120,645,818 |
| `degree-48-elephant.yml` | 48 | 10–100 | 12,064,582 |

> [!note]
> These examples select **`gurobi`** for `simple_op`. That backend needs
> `gurobipy` and a Gurobi licence. Use `--backend highs` to run this method
> with the solver included with SciPy, or select a method that needs no solver.

## Step 1 — Run a prefix

`--limit N` processes the first `N` **requests**, each of which can contain
several virtual links. This example previews one of the files above with a
short run. Adjust the limit to suit your workload.

```bash
../pathfit-venv/bin/python -m pathfit compare examples/scenarios/degree-24-mice.yml \
  --limit 40 --backend highs
```

For a rough estimate of decision time per method, multiply
`decision_seconds_per_link` by `link_budget`. Include the timing field in
`outputs` if you select fields explicitly. The time per link can change as
the network fills.

## Step 2 — Start the full run with a checkpoint

For a generated workload with `link_budget` above 1,000,000, `simulate` and
`compare` require either `--limit` or `--full`. To save progress, use
`simulate` with one method and one repeat. Create `runs/` first. This example
selects `pathfit` and saves a checkpoint every 100,000 requests.

```bash
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/degree-24-mice.yml \
  --method pathfit --full --checkpoint runs/degree-24-mice-pathfit.json \
  --checkpoint-every 100000 > runs/degree-24-mice-pathfit.result.json
```

Set `--checkpoint-every N` to change the interval. The default is 10,000
requests.

## Step 3 — Resume an interrupted run

```bash
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/degree-24-mice.yml \
  --method pathfit --full --resume runs/degree-24-mice-pathfit.json \
  --checkpoint runs/degree-24-mice-pathfit.json --checkpoint-every 100000 \
  > runs/degree-24-mice-pathfit.result.json
```

The simulator restores the saved state and skips the requests already
processed. Use the same input trace and solver settings if applicable.

> [!important]
> Resume with the **same scenario file, method and request limit**. The
> simulator rejects a mismatch, including changes to comments in the scenario
> file, because the checkpoint stores a digest of the file's bytes.

[Back to the README](../README.md)
