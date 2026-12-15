# Record and check a run

## Record the decisions of a run

`--decisions` writes the paths, traffic and reservations of every admitted
virtual link to a file, one link per line. It needs one method and one repeat.
Create `runs/` first.

```bash
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/demo.yml --method pathfit \
  --decisions runs/decisions.jsonl > runs/result.json
```

## Recompute the run from its decisions

`verify` applies the recorded decisions on a fresh network without making any
choice of its own, with strict accounting of link capacity, and compares its
results with the original run.

```bash
../pathfit-venv/bin/python -m pathfit verify examples/scenarios/demo.yml --method pathfit \
  --decisions runs/decisions.jsonl --expect runs/result.json
```

> **Expected result**
>
> ```text
> {
>   "method": "pathfit",
>   "verified": true,
>   "differences": [],
>   "compared_results": 36
> }
> ```

`differences` names the results that do not match. `verify` stops with an error
when a recorded placement is invalid, for example when its routes are not
disjoint or do not fit the free capacity. Without `--expect` it prints the
recomputed results.

> [!note]
> `verify` works for `pathfit`, `fbs` and `simple_op`. It refuses `sbs`, whose
> shared backup bandwidth cannot be rebuilt from per-link records.

## Save and reuse the request stream

`generate` writes the requests of a scenario to a trace file, one request per
line, and prints the SHA-256 digest of the file.

```bash
../pathfit-venv/bin/python -m pathfit generate examples/scenarios/demo.yml \
  --output runs/demo-requests.jsonl
```

A scenario file with `trace: <file>` in place of its `workload` section reads
the requests from that file. The path is relative to the scenario file. Use a
trace to run the same requests with different settings, or to supply requests
from another source in the same format.

[Back to the README](../README.md)
