# SmartNICs

Use the optional `smartnic` section to model how many paths each server can
handle in hardware. This **offload limit** applies to splitting traffic at
the source and joining it at the destination. You can charge for software
processing beyond that limit or restrict placement to paths the hardware
can handle.

Omit the section to run without the SmartNIC model. Within the model,
a limit of `0` represents a server without a SmartNIC.

## Set the limit of each server

For example, set a default for the network, sample a fraction of servers
for a different limit and override two servers by address. Use any of these
settings on its own or combine them.

```yaml
smartnic:
  default_limit: 2
  sampled: {seed: 11, fraction: 0.5, limit: 4}
  servers:
    - {server: [0, 0], limit: 0}
    - {server: [1, 3], limit: 0}
  enforce: cap
```

| Key | Default | Meaning |
| --- | --- | --- |
| `default_limit` | `0` | Limit of every server not set otherwise. |
| `sampled` | none | A `fraction` of the servers, drawn from `seed`, get `limit`. |
| `servers` | none | Single servers with their limit. A server is `[pod, index]`. |
| `enforce` | `none` | Whether to cap the number of paths during placement. |

A listed server overrides the sample, and the sample overrides the default.

## Choose what the limit affects

1. **Option 1 — `enforce: none`.** Limits are available to cost formulas
   and offload counters. Methods choose paths independently of those limits.
2. **Option 2 — `enforce: cap`.** A virtual link uses at most as many paths as
   **both** its servers offload. A link whose smaller limit is below two is
   rejected with the reason `smartnic_limit`, because protection needs two
   paths.

> [!note]
> With **`enforce: cap`**, a method that uses exactly two paths, such as
> `fbs` or `sbs`, needs both servers to support at least two paths. Methods
> with a variable path count, such as `pathfit` and `simple_op`, also use the
> smaller endpoint limit as an upper bound.

## Use the limits in the cost formulas

With a `smartnic` section, [cost formulas](cost-equations.md) can use three
additional names for each admitted virtual link.

| Name | Value |
| --- | --- |
| `kappa_source` | Offload limit of the source server. |
| `kappa_destination` | Offload limit of the destination server. |
| `kappa` | `kappa_source` in the split formula, `kappa_destination` in the join formula. |

For example, the default split formula uses the source limit to count
hardware and software paths. The default join formula uses only traffic
and a cost factor. To charge for software paths at the destination, include
`kappa` in your join formula as in [smartnic.yml](../examples/scenarios/smartnic.yml).

> [!important]
> Do not define `kappa` under `cost.parameters` together with a `smartnic`
> section. The scenario is refused, because the limit of each server is used.

## Try the example

The example in `smartnic.yml` uses the settings above. The sample covers
half the servers **before** the two explicit overrides. Add `--dry-run` to
inspect the final server counts without placing requests.

```bash
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/smartnic.yml --method pathfit
```

Look for `smartnic_limit` in `rejections` when an endpoint cannot offload two
paths. With request-level admission, this reason counts all links in the
rejected request. The [`smartnic` output](results.md#smartnics) gives the
number of servers per limit and the number of paths handled in software.

[Back to the README](../README.md)
