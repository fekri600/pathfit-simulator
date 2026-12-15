# SmartNICs

A SmartNIC splits the traffic of a virtual link over its paths at the source
server and joins it again at the destination server. Its **offload limit** is
the number of paths it handles in hardware. Paths beyond the limit are handled
in software, which the cost formulas can charge for. A server with the limit
`0` has no SmartNIC.

The `smartnic` section of a scenario file gives every server its limit.
Without the section the simulator does not model SmartNICs.

## Set the limit of each server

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
| `enforce` | `none` | `none` or `cap`; see below. |

A listed server overrides the sample, and the sample overrides the default.

## Choose what the limit affects

1. **Option 1 — `enforce: none`.** The limit affects only the cost. Methods
   choose paths as if every server could offload any number of them.
2. **Option 2 — `enforce: cap`.** A virtual link uses at most as many paths as
   **both** its servers offload. A link whose smaller limit is below two is
   rejected with the reason `smartnic_limit`, because protection needs two
   paths.

> [!note]
> `fbs` and `sbs` always use two paths, so with `enforce: cap` the limit only
> decides whether they may embed a link. `pathfit` and `simple_op` also lower
> their number of paths to the cap.

## Use the limits in the cost formulas

With a `smartnic` section the cost formulas receive three more names for each
admitted virtual link:

| Name | Value |
| --- | --- |
| `kappa_source` | Offload limit of the source server. |
| `kappa_destination` | Offload limit of the destination server. |
| `kappa` | `kappa_source` in the split formula, `kappa_destination` in the join formula. |

The default split formula, `lambda_s * min(k, kappa) + lambda_soft * max(0, k -
kappa)**2`, therefore charges each link by the SmartNIC of its own source
server.

> [!important]
> Do not define `kappa` under `cost.parameters` together with a `smartnic`
> section. The scenario is refused, because the limit of each server is used.

## Try the example

`examples/scenarios/smartnic.yml` gives half of the servers a limit of four,
two servers no SmartNIC and the others a limit of two, with `enforce: cap`.

```bash
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/smartnic.yml --method pathfit
```

> **Expected result**
>
> The 16 links that touch a server without a SmartNIC are rejected, and no
> admitted link needs software paths:
>
> ```text
>       "rejections": {
>         "smartnic_limit": 16
>       },
> ```
>
> ```text
>       "smartnic": {
>         "servers": 54,
>         "servers_with_smartnic": 52,
>         "servers_by_offload_limit": {
>           "0": 2,
>           "2": 26,
>           "4": 26
>         },
>         "enforce": "cap",
>         "links_over_source_limit": 0,
>         "links_over_destination_limit": 0,
>         "software_paths_at_source": 0,
>         "software_paths_at_destination": 0
>       },
> ```

`--dry-run` prints the same server counts without running.

[Back to the README](../README.md)
