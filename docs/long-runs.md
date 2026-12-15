# Large scenarios and long runs

## Large scenario files

Four files in `examples/scenarios/` describe degree-24 and degree-48 Fat-Trees
with two traffic classes. The number of virtual links offered is the total
access bandwidth divided by the mean demand. Every other value in these files
is an example.

| File | Degree | Demand (Mbps) | Virtual links offered |
| --- | --- | --- | --- |
| `degree-24-mice.yml` | 24 | 1–10 | 7,540,364 |
| `degree-24-elephant.yml` | 24 | 10–100 | 754,036 |
| `degree-48-mice.yml` | 48 | 1–10 | 120,645,818 |
| `degree-48-elephant.yml` | 48 | 10–100 | 12,064,582 |

> [!note]
> These files select the `gurobi` solver for SiMPLE-OP, which needs the
> `gurobipy` package and a Gurobi licence. Add `--backend highs` to use the
> open-source solver instead.

## Step 1 — Run a prefix

`--limit N` processes only the first N requests. Use it to see the results and
the time per link before a full run.

```bash
../pathfit-venv/bin/python -m pathfit compare examples/scenarios/degree-48-mice.yml \
  --limit 400 --backend highs
```

Read `decision_seconds_per_link` of each method in the result and multiply it
by the number of virtual links offered to estimate the decision time of a full
run. Each method runs in one process, one request at a time.

## Step 2 — Start the full run with a checkpoint

A run of more than 1,000,000 virtual links starts only with `--full`. A
checkpoint saves the progress of one method and one repeat. Create `runs/`
first.

```bash
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/degree-24-mice.yml \
  --method pathfit --full --checkpoint runs/degree-24-mice-pathfit.json \
  --checkpoint-every 100000 > runs/degree-24-mice-pathfit.result.json
```

`--checkpoint-every N` saves after every N requests; the default is 10,000.

## Step 3 — Resume an interrupted run

```bash
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/degree-24-mice.yml \
  --method pathfit --full --resume runs/degree-24-mice-pathfit.json \
  --checkpoint runs/degree-24-mice-pathfit.json --checkpoint-every 100000 \
  > runs/degree-24-mice-pathfit.result.json
```

A resumed run gives the same results as an uninterrupted one, except for the
measured times.

> [!important]
> A checkpoint is refused when the scenario file or `--limit` differs from the
> run that wrote it.

[Back to the README](../README.md)
