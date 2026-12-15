# Scenario file

A scenario file is one YAML document that holds everything a simulation needs.
`examples/scenarios/demo.yml` is a complete example. The file name must end in
`.yml`. An unknown key anywhere in the file is an error, so a misspelled option
is never ignored.

## Sections

| Section | Required | Purpose |
| --- | --- | --- |
| `schema` | yes | Format version. Must be `1`. |
| `name` | yes | Name of the scenario, copied into the results. |
| `topology` | yes | The Fat-Tree. |
| `model` | no | Rules for paths, admission and survivability. |
| `workload` or `trace` | one of them | Generated requests, or a trace file to read. |
| `routing` | no | Limits of the candidate route search. |
| `reliability` | no | Failure probability the embedding assigns to a path. |
| `failures` | no | Links that fail, in order. |
| `snapshot` | no | When the failures are applied. |
| `cost` | no | Split and join cost formulas. |
| `methods` | yes | Methods to run, with their options. |
| `repeats` | no | Number of independent repeats. Default `1`. |
| `outputs` | no | Result fields to print. Default: all. |

## `topology`

| Key | Default | Meaning |
| --- | --- | --- |
| `degree` | required | Fat-Tree degree, an even number. Every server connects to all `degree / 2` edge switches of its pod. |
| `access_link_mbps` | `1000` | Capacity of each server-to-edge link. Each switch-to-switch link has `degree / 2` times this capacity. |

## `model`

| Key | Values | Default | Meaning |
| --- | --- | --- | --- |
| `disjointness` | `link`, `switch` | `link` | `link`: the paths of one virtual link share no physical link and may share a switch. `switch`: they share no switch either. |
| `admission` | `request`, `link` | `request` | `request`: a request is admitted only when all its virtual links are embedded. `link`: each virtual link is decided alone. |
| `survivability` | `connectivity`, `full_recovery` | `connectivity` | Which failure curve is reported as `survivability`. Both are always computed. |

## `workload`

| Key | Default | Meaning |
| --- | --- | --- |
| `seed` | required | Seed of the random streams. |
| `link_budget` | required | Total number of virtual links offered, counting rejected ones. The last request is shortened to reach it exactly. |
| `links_per_request` | `2` | A number, or `{min: a, max: b}` for a uniform choice per request. |
| `virtual_nodes` | links + 1 | Number of virtual nodes of a request. |
| `endpoints` | `distinct_servers` | `distinct_servers` maps the virtual nodes of a request to different servers. `any_servers` allows a repeated server, never on both ends of one link. |
| `demand_mbps` | uniform integer 1 to 10 | `{distribution: uniform_integer, min, max}`, `{distribution: uniform, min, max}` or `{distribution: constant, value}`. |
| `interarrival` | exponential, mean 1 | `{distribution: exponential, mean}` or `{distribution: constant, value}`. |
| `holding` | exponential, mean 10 | As `interarrival`, or `{distribution: uniform, min, max}`. |
| `time_unit` | `time units` | Label of the time unit, copied into the dry-run summary. |

Request sizes, endpoints, demands, arrival times and holding times each use
their own random stream, derived from the seed. Changing the demand range
therefore leaves the arrival times and endpoints of the same seed unchanged.

Instead of `workload`, `trace: <file>` reads requests from a trace file written
by the `generate` command. The path is relative to the scenario file.

## `routing`

| Key | Default | Meaning |
| --- | --- | --- |
| `path_cap` | `degree / 2` | Most paths PathFit may select for one virtual link. |
| `search_budget` | none | Most candidate routes examined for one virtual link. A search that runs out is reported as the rejection reason `search_budget_exhausted`. |

## `reliability`

The failure probability PathFit uses to weight the traffic on each path. It is
independent of the links that actually fail.

| Form | Meaning |
| --- | --- |
| `{kind: constant, probability: p}` | Every path has probability `p`. The default is `0`, which gives equal traffic shares. |
| `{kind: seeded, seed: s, low: a, high: b}` | A reproducible value between `a` and `b` for each path. |

## `failures`

| Form | Meaning |
| --- | --- |
| `{kind: none}` | No failures. The default. |
| `{kind: sampled, count: n, seed: s, tiers: [...]}` | `n` different links drawn uniformly. `tiers` limits the draw to `access`, `edge_aggregation` or `aggregation_core` links; the default is all. |
| `{kind: listed, links: [...]}` | The given links in the given order. A link is two nodes, and a node is `[tier, pod or group, index]`, for example `[[server, 0, 0], [edge, 0, 0]]`. |

Every method receives the same failure sequence. Failed links stay failed.

## `snapshot`

`last_arrival` (the default) freezes the admitted, still active virtual links
right after the last request arrives. `{time: t}` freezes those active at time
`t`. The failures are applied to this frozen set only.

## `cost`

See [Cost equations](../README.md#cost-equations) in the README. One more key
is available here: `paths: selected` (the default) counts every selected path
in `k`, including a standby path without traffic; `paths: active` counts only
the paths that carry traffic. Without a `cost` section the cost results are
reported as unavailable and all other results are still produced.

## `methods`

Name each method to run. Options are given per method; `{}` uses the defaults.

| Method | Options |
| --- | --- |
| `pathfit` | none; it uses `model`, `routing` and `reliability`. |
| `fbs` | none. |
| `sbs` | `attempts` (default `1`): how many route choices are tried for one virtual link. |
| `simple_op` | `backend` (`highs` or `gurobi`, default `highs`), `time_limit_seconds` (default `30`), `mip_gap` (default `0`), `path_pool` (default `4`), `pool_rounds` (default `2`), `max_paths` (default: the pool size), `weights` (`{bandwidth, split, hops}`), `seed`. |

> [!note]
> The `gurobi` solver needs the `gurobipy` package and a Gurobi licence. The
> `highs` solver needs neither.

[Methods](methods.md) describes what each method does.

## `repeats`

Repeat `r` (counted from 0) adds `r` to the workload seed and to the failure
sampling seed. With more than one repeat the report gains a `summary` with the
mean and the sample standard deviation of every numeric result per method.

## `outputs`

A list of result names from [Results](results.md). Only these are printed,
after `method` and `repeat`, in the listed order.
