# Cost equations

The `cost` section of a scenario file defines the split cost and the join cost
of one admitted virtual link as formulas. The costs are computed after a link
is admitted and never influence which links are admitted.

```yaml
cost:
  parameters: {lambda_s: 10, lambda_d: 10, lambda_soft: 100, kappa: 2}
  split: "lambda_s * min(k, kappa) + lambda_soft * max(0, k - kappa)**2"
  join: "lambda_d * sum(beta**2)"
  paths: selected
```

These two formulas are the defaults, used when `split` or `join` is left out.
The parameter values are examples.

## What a formula may use

- The names under `parameters`.
- `k`, the number of selected paths, and `active`, the number that carry
  normal traffic.
- `demand`, the requested bandwidth in Mbps.
- With a `smartnic` section: `kappa`, `kappa_source` and `kappa_destination`,
  the offload limits of the link's servers. [SmartNICs](smartnics.md) explains
  them.
- `beta` and `reserved`, the normal traffic and the reservation on each path in
  Mbps. These are lists: arithmetic applies to each element, and `sum(...)`
  adds them up.
- Numbers, `+ - * / **`, parentheses and the functions `min`, `max`, `sum`,
  `len`, `abs` and `sqrt`.

Anything else in a formula is an error. A formula has at most 500 characters and
must give one finite, nonnegative number.

`paths: selected` (the default) counts every selected path in `k`, including a
standby path without traffic. `paths: active` counts only the paths that carry
traffic.

> [!note]
> Without a `cost` section, or when a formula uses a name that is not defined,
> the cost results are reported as unavailable. All other results are still
> produced.

## Compare cost parameter values

`sensitivity` simulates one method once and computes the cost of its admitted
links for each combination of the given values. The admissions and the failure
results are those of the single run.

```bash
../pathfit-venv/bin/python -m pathfit sensitivity examples/scenarios/demo.yml \
  --method pathfit --set kappa=2,3 --set lambda_soft=50,100
```

> **Expected result**
>
> One entry per combination, four here. The first:
>
> ```text
>     {
>       "kappa": 2.0,
>       "lambda_soft": 50.0,
>       "split_cost": 14000.0,
>       "join_cost": 24656.666666666617,
>       "split_join_cost": 38656.66666666661
>     },
> ```

[Back to the README](../README.md)
