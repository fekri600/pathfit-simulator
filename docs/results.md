# Results

`simulate` and `compare` print one JSON document:

```text
{
  "scenario": "<name>",
  "config_sha256": "<digest of the scenario file>",
  "request_limit": <value of --limit, or null>,
  "results": [ <one object per method and repeat> ],
  "summary": { ... }          only with more than one repeat
}
```

Each object in `results` has the fields below. The `outputs` list of the
scenario file selects which of them are printed.

## Admission

| Field | Meaning |
| --- | --- |
| `method`, `repeat` | The method and the repeat number, from 0. |
| `admission` | `request` or `link`, from the scenario. |
| `submitted_requests`, `admitted_requests`, `request_acceptance_ratio` | Requests offered, requests admitted with all their links, and the ratio. |
| `submitted_links`, `admitted_links`, `acceptance_ratio` | The same for virtual links. |
| `rejections` | Number of rejected virtual links per reason. |
| `offered_demand_mbps`, `accepted_demand_mbps` | Summed demand of the offered and of the admitted links. |
| `path_count_histogram` | Number of admitted links per number of selected paths. |
| `peak_active_links` | Most admitted links active at one time. |
| `last_arrival` | Arrival time of the last request. |

Rejection reasons: `insufficient_capacity`, `fewer_than_two_paths`,
`no_reliable_path` (every candidate path has failure probability 1),
`search_budget_exhausted`, `solver_time_limit` (the solver found no solution
in time) and `smartnic_limit` (a server of the link offloads fewer than two
paths, with `smartnic.enforce: cap`). With request-level admission every link of a rejected request is
counted under the reason of the link that failed.

## Failures

The failures are applied to the snapshot: the admitted links that are active at
the snapshot time. Each curve has one value before any failure and one more
after each failed link.

| Field | Meaning |
| --- | --- |
| `snapshot_time`, `snapshot_links`, `snapshot_demand_mbps` | When the snapshot was taken, and its size. |
| `failed_links` | The links that failed, in order. |
| `connectivity_fraction` | Fraction of the snapshot links that keep at least one embedded path. A standby path without traffic counts. |
| `full_recovery_fraction` | Fraction that still receive their full demand. |
| `bandwidth_restored_fraction` | Delivered bandwidth over demanded bandwidth. |
| `survivability`, `survivability_metric` | The curve chosen by `model.survivability`, and its name. |
| `affected_links`, `lost_paths` | Snapshot links that lost at least one path, and paths lost, so far. |
| `snapshot_path_count_histogram` | As `path_count_histogram`, for the snapshot. |
| `invariant_violations` | Consistency checks that failed; empty for a sound run. They check that connectivity never rises, that a link with more paths than failures stays connected, and that full recovery never exceeds connectivity. |

## Cost

| Field | Meaning |
| --- | --- |
| `cost_available`, `cost_note` | Whether costs were computed, and why not otherwise. |
| `cost_paths` | `selected` or `active`, from the scenario. |
| `split_cost`, `join_cost`, `split_join_cost` | Summed over every admitted link of the run. |
| `snapshot_split_join_cost` | Summed over the snapshot links only. |
| `cost_per_admitted_link`, `cost_per_accepted_mbps` | `split_join_cost` per admitted link and per Mbps of accepted demand. |

## SmartNICs

`smartnic` is `null` without a `smartnic` section. Otherwise it holds:

| Field | Meaning |
| --- | --- |
| `servers`, `servers_with_smartnic` | Number of servers, and of those with an offload limit above 0. |
| `servers_by_offload_limit` | Number of servers per offload limit. |
| `enforce` | The enforcement rule of the run. |
| `links_over_source_limit`, `links_over_destination_limit` | Admitted links with more paths than the SmartNIC of that server offloads. |
| `software_paths_at_source`, `software_paths_at_destination` | Paths beyond the offload limit, summed over the admitted links. |

## Time

| Field | Meaning |
| --- | --- |
| `decision_seconds` | Measured time spent deciding requests, including route search and solver time. Generating requests, the failure analysis and printing are not included. |
| `decision_seconds_per_link`, `decision_seconds_per_request` | The same, divided by the offered links and by the offered requests. |
| `method_statistics` | Solver counts and solve time of `simple_op`; `null` for the other methods. |

Times depend on the machine. Every other field is the same on each run of the
same scenario file.

[Back to the README](../README.md)
