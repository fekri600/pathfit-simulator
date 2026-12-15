# Included methods

Choose one or more embedding methods in the
[`methods` section](scenario-file.md#methods) of your scenario. For each
repeat, the simulator gives them the same requests and failure sequence.
Each method has its own copy of the network state.

The included methods illustrate different ways to reserve enough bandwidth
for a virtual link to survive one physical link failure.

| Name in a scenario file | Method | Paths per virtual link |
| --- | --- | --- |
| `pathfit` | PathFit | 2 up to `routing.path_cap` (default `degree / 2`) |
| `fbs` | Full backup | 2 |
| `sbs` | Shared backup | 2 |
| `simple_op` | SiMPLE-OP | 2 up to `max_paths` (default pool size) |

The topology and optional [SmartNIC cap](smartnics.md#choose-what-the-limit-affects)
can further limit the number of paths. The first three methods use
`model.disjointness`. SiMPLE-OP always requires link-disjoint paths.

## PathFit (`pathfit`)

1. Find up to `routing.path_cap` disjoint candidate routes between the two
   servers. Prefer shorter routes, then routes with more free capacity.
   Reject the link if fewer than two routes are available.
2. Use [`reliability`](scenario-file.md#reliability) to give each path the
   weight `1 - failure probability`. Split the normal traffic in proportion
   to these weights. Reject the link if all weights are zero.
3. Minimize the total bandwidth reserved across the paths. Each reservation
   must cover its normal traffic and the remaining reservations must cover
   the full demand after any one path fails.
4. Reject the link when no such reservation fits the free capacity.

## Full backup (`fbs`)

Full backup reserves the full demand on two disjoint routes. The primary
carries the traffic. The backup holds its bandwidth for this virtual link alone.

## Shared backup (`sbs`)

Shared backup also uses a primary and a disjoint backup route. Set `attempts`
to try more than one route pair if the first does not fit. Virtual links can
share backup bandwidth when their primaries have no physical link in common.
A single physical link failure cannot interrupt both primaries.

After several failures, the virtual links whose primary failed and whose backup
is intact share the backup bandwidth by max-min fairness. A virtual link can
then be connected and still receive less than its demand.

## SiMPLE-OP (`simple_op`)

An integer linear program selects the paths for each admission decision.
With `model.admission: request` it considers the request's links together.
With `link` it considers one virtual link at a time.

- **Path pool.** Each link has up to `path_pool` candidate routes collected
  over `pool_rounds` searches. The solver can select only routes in this pool.
- **Traffic.** For demand `D` and `k` selected paths, each path reserves
  `D / (k - 1)`. A longest path serves as standby. Each of the other `k - 1`
  paths carries its reserved share.
- **Objective.** By default, the solver minimizes the sum of reserved bandwidth
  times route length. Adjust `weights` to include path and hop counts. The
  [cost formulas](cost-equations.md) apply after placement.
- **Stopping conditions.** The solver can stop within the relative gap
  `mip_gap`. At `time_limit_seconds`, the method uses a feasible solution
  if available. Otherwise it rejects the request or link with `solver_time_limit`.
- **Solver.** Choose `highs` (included with SciPy) or `gurobi` in the
  [method options](scenario-file.md#options-for-simple_op).

> [!note]
> The `gurobi` solver needs the `gurobipy` package and a Gurobi licence. The
> `highs` solver needs neither.

## Add your own method

Create a class in `src/pathfit/methods/` that extends `Method` from
`methods/base.py`. Set its `name` to the key you want to use in scenarios.

1. Implement `place(link, tie_break)`. Return a `Placement` after holding the
   capacity on `self.ledger` under the key `link.link_id`, or a `Rejection`
   with a reason. `methods/fbs.py` is a short example. When the method chooses
   the number of paths, limit it with `self.path_cap_for(link, configured)` so
   that SmartNIC limits apply.
2. Override `place_request` when the method decides all links of a request
   together, as `methods/simple_op.py` does.
3. Override `delivered` when the method does not reserve bandwidth for each
   link alone, as `methods/sbs.py` does.
4. To report [method statistics](results.md#method-statistics), expose a
   JSON-serializable `statistics` attribute. Save and restore any counters in
   `state()` and `load_state()` if they need to survive a checkpoint.
5. Register the name in `METHODS` and its accepted options in `METHOD_OPTIONS`
   in `src/pathfit/scenario.py`. Add a branch in `build_method` that passes
   the configured options to your class before the final fallback.
6. Add the method under `methods` in a scenario. Run `simulate` with
   `--method` and the new name to check the placement and output fields.

The engine rolls back the capacity a rejected request held, so a method never
undoes its own ledger changes.

[Back to the README](../README.md)
