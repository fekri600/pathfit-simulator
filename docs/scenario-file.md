# Scenario file

`simulate` and `compare` read one YAML document with a `.yml` extension.
Use the tables below to distinguish required inputs from defaults. The
[example scenarios](../examples/scenarios/) show different combinations of
settings. The simulator rejects unknown sections and method options.

## Minimal scenario

This example generates requests for one method. Change the name, degree,
seed, link budget and method to suit your network. Keep `schema: 1` for this
file format.

```yaml
schema: 1
name: small-network
topology: {degree: 4}
workload: {seed: 7, link_budget: 100}
methods:
  fbs: {}
```

Save the example as `small.yml` in the repository root. After
[installing the dependencies](../README.md#step-1--install-the-dependencies),
run `../pathfit-venv/bin/python -m pathfit simulate small.yml`. With these
settings, `results` contains one entry for `fbs` with all output fields.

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
| `smartnic` | no | The SmartNIC of each server. |
| `cost` | no | Split and join cost formulas. |
| `methods` | yes | Methods to run, with their options. |
| `repeats` | no | Runs per method. Defaults to `1`. |
| `outputs` | no | Result fields to print. Defaults to all fields. |

## `topology`

| Key | Default | Meaning |
| --- | --- | --- |
| `degree` | required | Even integer of at least 2. Each server connects to all `degree / 2` edge switches in its pod. |
| `access_link_mbps` | `1000` | Capacity of each server-to-edge link in Mbps, a positive integer. Each switch-to-switch link has `degree / 2` times this capacity. |

## `model`

| Key | Values | Default | Meaning |
| --- | --- | --- | --- |
| `disjointness` | `link`, `switch` | `link` | `link` forbids shared physical links between paths of one virtual link. `switch` also forbids shared switches. |
| `admission` | `request`, `link` | `request` | Admit all links in a request together or decide each link separately. |
| `survivability` | `connectivity`, `full_recovery` | `connectivity` | Which failure curve is reported as `survivability`. Both are always computed. |

> [!note]
> **Path disjointness** is configurable for `pathfit`, `fbs` and `sbs`.
> The included `simple_op` implementation always uses link-disjoint paths
> and allows shared switches.

## `workload`

| Key | Default | Meaning |
| --- | --- | --- |
| `seed` | required | Seed of the random streams. |
| `link_budget` | required | Positive integer giving the total virtual links to offer, including rejected links. The last request is shortened if needed. |
| `links_per_request` | `2` | A positive integer or a range such as `{min: 1, max: 3}` for a uniform draw per request. |
| `virtual_nodes` | links + 1 | Number of virtual nodes of a request. |
| `endpoints` | `distinct_servers` | `distinct_servers` maps the virtual nodes of a request to different servers. `any_servers` allows a repeated server, never on both ends of one link. |
| `demand_mbps` | uniform integer 1 to 10 | Bandwidth per virtual link. Choose `uniform_integer`, `uniform` or `constant`. |
| `interarrival` | exponential, mean 1 | Time between requests. Choose `exponential` or `constant`. |
| `holding` | exponential, mean 10 | Time a request stays active. Choose `exponential`, `constant` or `uniform`. |
| `time_unit` | `time units` | Label of the time unit, copied into the dry-run summary. |

For example, add the following settings under `workload` to vary demand and
arrival times while keeping the holding time fixed. Both uniform distributions
use `min` and `max`.

```yaml
demand_mbps: {distribution: uniform_integer, min: 5, max: 20}
interarrival: {distribution: exponential, mean: 2}
holding: {distribution: constant, value: 15}
```

Request sizes, endpoints, demands, arrival times and holding times each use
their own random stream, derived from the seed. Changing the demand range
therefore leaves the arrival times and endpoints of the same seed unchanged.

The dry-run preview also shows `capacity_link_budget`, a size estimate based
on access capacity and mean demand. Changing either leaves your `link_budget`
unchanged. Use `--limit` to process just the first few **requests**.

## `trace`

To reuse recorded requests, replace `workload` with `trace` and the path to a
[request trace](check-a-run.md#save-and-reuse-the-request-stream). Relative
paths start at the directory containing the scenario file.

## `routing`

| Key | Default | Meaning |
| --- | --- | --- |
| `path_cap` | `degree / 2` | Maximum paths per virtual link for `pathfit`. Set an integer of at least 2. The topology limits the count to `degree / 2`. |
| `search_budget` | none | Maximum candidate routes examined per search. Set a positive integer. A method may run several searches per link. |

## `reliability`

For `pathfit`, choose how to assign the path failure probabilities used to
split traffic. Set `failures` separately to control which physical links fail.

| Form | Meaning |
| --- | --- |
| `{kind: constant, probability: p}` | Every path has probability `p`. Omitting the section gives probability `0` and equal traffic shares. |
| `{kind: seeded, seed: s, low: a, high: b}` | A reproducible value per path. The bounds default to `0` and `1`. |

## `failures`

| Form | Meaning |
| --- | --- |
| `{kind: none}` | No failures. The default. |
| `{kind: sampled, count: n, seed: s, tiers: [...]}` | Draw `n` distinct links uniformly. Select any combination of `access`, `edge_aggregation` and `aggregation_core`. All tiers are eligible by default. |
| `{kind: listed, links: [...]}` | The given links in the given order. A link is two nodes, and a node is `[tier, pod or group, index]`, for example `[[server, 0, 0], [edge, 0, 0]]`. |

Every method receives the same failure sequence. Failed links stay failed.

## `snapshot`

`last_arrival` (the default) freezes the admitted, still active virtual links
right after the last request arrives. `{time: t}` freezes those active at time
`t`. The failures are applied to this frozen set only.

## `smartnic`

Set [per-server offload limits](smartnics.md) and choose whether to enforce
them during placement. Omit this section to run without the SmartNIC model.

## `cost`

Choose [split and join formulas](cost-equations.md), their parameters and
which paths to count. Omit this section to skip cost calculations.

## `methods`

List at least one [embedding method](methods.md). Use `{}` for its defaults.
For example, replace the `methods` section in the minimal scenario with the
following to compare two methods.

```yaml
methods:
  pathfit: {}
  sbs: {attempts: 3}
```

`pathfit` and `fbs` have no options under their names. For `sbs`, `attempts`
limits the number of primary and backup route pairs tried per virtual link.
It defaults to `1`.

### Options for `simple_op`

Set these options under `methods.simple_op` when you select this method.

| Key | Default | Meaning |
| --- | --- | --- |
| `backend` | `highs` | Solver to use, either `highs` or `gurobi`. The command-line `--backend` overrides this choice for `simulate` and `compare`. |
| `time_limit_seconds` | `30` | Time allowed per solve. Use a positive number or `null` for no time limit. |
| `mip_gap` | `0` | Relative optimality gap the solver may accept. |
| `path_pool` | `4` | Maximum candidate routes per virtual link. |
| `pool_rounds` | `2` | Searches used to build each pool. |
| `max_paths` | Pool size | Maximum paths selected from a pool. |
| `weights` | `{bandwidth: 1, split: 0, hops: 0}` | Weights for bandwidth times path length, path count and hop count. |
| `seed` | `0` | Solver seed for Gurobi. The HiGHS backend ignores this setting. |

> [!note]
> The `gurobi` solver needs the `gurobipy` package and a Gurobi licence. The
> `highs` solver needs neither.

## `repeats`

Repeat `r`, starting at 0, adds `r` to the generated workload seed and the
sampled failure seed. A trace or listed failure sequence stays the same.
With multiple repeats, `summary` gives the mean, sample standard deviation
and run count for each selected scalar metric that is numeric in every
repeat of a method.

## `outputs`

Choose a nonempty list of distinct [result fields](results.md), for example
`outputs: [acceptance_ratio, method_statistics]`. Each result starts with
`method` and `repeat`, followed by the other selected fields in list order.
Omit `outputs` to print all fields.

[Back to the README](../README.md)
