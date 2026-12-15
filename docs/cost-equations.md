# Cost equations

Use the optional `cost` section to define how much it costs to split traffic
at the source and join it at the destination. The simulator evaluates both
formulas after admission, so changing them leaves placement decisions unchanged.

This example uses the default formulas with sample parameter values and a
single offload limit (`kappa`) for all servers.

```yaml
cost:
  parameters: {lambda_s: 10, lambda_d: 10, lambda_soft: 100, kappa: 2}
  split: "lambda_s * min(k, kappa) + lambda_soft * max(0, k - kappa)**2"
  join: "lambda_d * sum(beta**2)"
  paths: selected
```

You can replace either formula independently. If you omit `split` or `join`,
the simulator uses the corresponding formula above. Supply the parameters
your formulas need. For example, to charge per path at the source and per
Mbps at the destination, use this alternative `cost` section.

```yaml
cost:
  parameters: {per_path: 2, per_mbps: 0.5}
  split: "per_path * k"
  join: "per_mbps * demand"
  paths: active
```

## What a formula may use

- The names under `parameters`.
- `k`, the number of paths included by `paths`, and `active`, the number that carry
  normal traffic.
- `demand`, the requested bandwidth in Mbps.
- With a [`smartnic` section](smartnics.md#use-the-limits-in-the-cost-formulas),
  the endpoint limits `kappa`, `kappa_source` and `kappa_destination`. In this
  case, leave `kappa` out of `parameters`.
- `beta` and `reserved`, the normal traffic and the reservation on each path in
  Mbps. Arithmetic applies to each element of these lists, and `sum(...)`
  adds them up.
- Numbers, `+ - * / **`, parentheses and the functions `min`, `max`, `sum`,
  `len`, `abs` and `sqrt`.

Anything else in a formula is an error. A formula has at most 500 characters and
must give one finite, nonnegative number.

`paths: selected` (the default) includes standby paths. `paths: active`
includes only paths carrying normal traffic. This choice affects `k`, the
entries of `beta` and `reserved`, and the [offload counts](results.md#smartnics).

> [!note]
> Without a `cost` section, or when a formula uses a name that is not defined,
> the cost results are reported as unavailable. All other results are still
> produced.

## Compare cost parameter values

`sensitivity` runs one configured method once. Use one `--set` per parameter
to recompute costs for every combination of values on the same placements.
This example varies two parameters from `congested.yml`.

```bash
../pathfit-venv/bin/python -m pathfit sensitivity examples/scenarios/congested.yml \
  --method pathfit --set kappa=2,3 --set lambda_soft=50,100
```

The `grid` array has one entry per combination, each with the parameter
values and the fields `split_cost`, `join_cost` and `split_join_cost`.

[Back to the README](../README.md)
