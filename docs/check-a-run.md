# Record and check a run

Use `simulate --decisions` to record placements and `verify` to check them.
Use `generate` when you want to reuse just the requests. The examples below
use `demo.yml` and the [README setup](../README.md#before-you-start).
Create the `runs/` directory before writing either file.

## Record the decisions of a run

`--decisions` writes the paths, traffic and reservations of every admitted
virtual link to a JSON Lines file, one link per line. Select one method and
set `repeats` to `1` or omit it. This example selects `pathfit`.

> [!note]
> **Verification** requires per-link reservations. The included `pathfit`,
> `fbs` and `simple_op` methods record them. The command refuses `sbs`
> because it cannot rebuild shared backup capacity from per-link records.

```bash
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/demo.yml --method pathfit \
  --decisions runs/decisions.jsonl > runs/result.json
```

## Recompute the run from its decisions

`verify` applies the recorded decisions on a fresh network. Use the same
scenario, method and `--limit` as the original run. Pass the saved JSON to
`--expect` to compare the fields you selected for output.

```bash
../pathfit-venv/bin/python -m pathfit verify examples/scenarios/demo.yml --method pathfit \
  --decisions runs/decisions.jsonl --expect runs/result.json
```

The command prints `"verified": true` and an empty `differences` list when
all comparable fields match. `compared_results` counts those fields. The
comparison skips decision times, `method_statistics` and `rejections` because
the verifier reuses placements without repeating the method's search.

`differences` names the results that do not match. `verify` stops with an error
when a recorded placement is invalid, for example when its routes are not
disjoint or do not fit the free capacity. Without `--expect` it prints the
recomputed results.

> [!note]
> The verifier checks **`model.disjointness`** on every recorded route set.
> If you select `switch`, it rejects routes that share a switch, even when
> the original method allowed them.

## Save and reuse the request stream

`generate` writes the requests of a scenario to a trace file, one request per
line, and prints the SHA-256 digest of the file.

```bash
../pathfit-venv/bin/python -m pathfit generate examples/scenarios/demo.yml \
  --output runs/demo-requests.jsonl
```

For example, in a copy of `demo.yml` under `examples/scenarios/`, replace
the entire `workload` section with the following line. Relative paths start
at the scenario file's directory.

```yaml
trace: ../../runs/demo-requests.jsonl
```

You can now change the methods or failure sequence while keeping the same
requests. You can also supply a trace from another source in this format.

[Back to the README](../README.md)
