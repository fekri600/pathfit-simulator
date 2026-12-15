# Results

`simulate` and `compare` print one JSON document with a result for each
selected method and repeat. The document has this structure.

```text
{
  "scenario": "<name>",
  "config_sha256": "<digest of the scenario file>",
  "request_limit": <value of --limit, or null>,
  "results": [ <one object per method and repeat> ],
  "summary": { ... }          only with more than one repeat
}
```

Each object in `results` includes `method` and `repeat`. Use
[`outputs`](scenario-file.md#outputs) to choose the remaining fields. Omit
`outputs` to include them all.

For example, this selection includes the acceptance ratio and any statistics
the method provides.

```yaml
outputs: [acceptance_ratio, method_statistics]
```

If a method supplies no statistics, this selection still includes
`"method_statistics": null`. To leave the field out entirely, use
`outputs: [acceptance_ratio]`.

## Admission

| Field | Meaning |
| --- | --- |
| `method`, `repeat` | The method and the repeat number, from 0. |
| `admission` | `request` or `link`, from the scenario. |
| `submitted_requests`, `admitted_requests`, `request_acceptance_ratio` | Requests offered, requests admitted with all their links, and the ratio. |
| `submitted_links`, `admitted_links`, `acceptance_ratio` | Virtual links offered, links admitted and the ratio. |
| `rejections` | Number of rejected virtual links per reason. |
| `offered_demand_mbps`, `accepted_demand_mbps` | Summed demand of the offered and of the admitted links. |
| `path_count_histogram` | Number of admitted links per number of selected paths. |
| `peak_active_links` | Most admitted links active at one time. |
| `last_arrival` | Arrival time of the last request. |

With `model.admission: request`, every link in a rejected request counts
toward the same rejection reason. With `link`, each link has its own decision.
Only requests admitted in full count toward `admitted_requests` in either mode.
Ratios are `null` when the denominator is zero.

The reasons in `rejections` depend on the method and scenario. The included
methods and the engine use the following reasons.

| Reason | Meaning |
| --- | --- |
| `insufficient_capacity` | The required reservations did not fit. |
| `fewer_than_two_paths` | The method found fewer than two usable paths. |
| `no_reliable_path` | Every candidate path had failure probability 1. |
| `search_budget_exhausted` | The search reached its budget before finding enough routes. |
| `solver_time_limit` | The solver reached its time limit without a feasible solution. |
| `smartnic_limit` | With `smartnic.enforce: cap`, an endpoint could offload fewer than two paths. |

## Failures

The snapshot contains the admitted links active at the configured time.
Each curve starts with the value before any failure and adds one value per
failed physical link. With no failures, the curve has one entry. If the
snapshot is empty, the fractions are `null` at every step.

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
| `invariant_violations` | List of failed consistency checks, empty if all pass. |

The checks cover curve lengths, fraction ranges and the relationship between
connectivity and full recovery. Connectivity cannot rise as failures accumulate
or fall below the fraction of links with more disjoint paths than failures.
Full recovery cannot exceed connectivity.

## Cost

Without a [cost model](cost-equations.md), or if a formula refers to an
undefined parameter, `cost_available` is `false` and the cost values are `null`.

| Field | Meaning |
| --- | --- |
| `cost_available`, `cost_note` | Whether costs were computed and the reason for any missing costs. |
| `cost_paths` | `selected` or `active`, from the scenario. |
| `split_cost`, `join_cost`, `split_join_cost` | Summed over every admitted link of the run. |
| `snapshot_split_join_cost` | Summed over the snapshot links only. |
| `cost_per_admitted_link`, `cost_per_accepted_mbps` | `split_join_cost` per admitted link and per Mbps of accepted demand. |

## SmartNICs

`smartnic` is `null` when the scenario omits [SmartNICs](smartnics.md).
When configured, it includes the following fields. The offload counts use
the paths selected by `cost.paths`.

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
| `decision_seconds` | Time spent on placement decisions, including route search and any solver calls. |
| `decision_seconds_per_link`, `decision_seconds_per_request` | The same, divided by the offered links and by the offered requests. |

Decision time excludes request generation, failure analysis and printing.
Measured times vary between runs.

## Method statistics

`method_statistics` contains the selected method's own measurements, or
`null` if the method provides none.

For example, `simple_op` reports outcome counts (`counts`), the number of
solver calls (`solves`) and their total duration (`solve_seconds`). If too
few routes are available, the method counts a rejection without calling
the solver. [Adding a method](methods.md#add-your-own-method) explains how to
provide your own statistics.

[Back to the README](../README.md)
