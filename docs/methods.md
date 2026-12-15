# Included methods

The simulator runs an embedding method through one interface, so any method
can be compared on the same requests and the same failed links. Four methods
are included as examples. Each protects a virtual link against the failure of
any one physical link, and each keeps its own copy of the network state.

| Name in a scenario file | Method | Paths per virtual link |
| --- | --- | --- |
| `pathfit` | PathFit | 2 to `routing.path_cap` |
| `fbs` | Full backup | 2 |
| `sbs` | Shared backup | 2 |
| `simple_op` | SiMPLE-OP | 2 to `max_paths` |

## PathFit (`pathfit`)

1. Find up to `routing.path_cap` disjoint candidate routes between the two
   servers. Shorter routes come first; among equal routes, the one with more
   free capacity. A link with fewer than two routes is rejected.
2. Give each path the weight `1 - failure probability` and split the demand in
   proportion to the weights. This is the normal traffic of the path.
3. Reserve bandwidth on each path, at least its normal traffic, so that the
   reservations left after the loss of any one path still cover the demand.
   Of the reservations that do, the one with the smallest total is taken.
4. Reject the link when no such reservation fits the free capacity.

## Full backup (`fbs`)

Two disjoint routes with enough free capacity. The first carries the demand.
The second holds the same bandwidth as a backup for this virtual link alone.

## Shared backup (`sbs`)

A primary and a disjoint backup route, as in `fbs`. Backup bandwidth on a
physical link is shared between virtual links whose primaries have no physical
link in common, because such primaries cannot fail together under one link
failure.

After several failures, the virtual links whose primary failed and whose backup
is intact share the backup bandwidth by max-min fairness. A virtual link can
then be connected and still receive less than its demand.

> [!note]
> On a **degree-4** Fat-Tree no backup bandwidth can be shared, and `sbs`
> gives the same results as `fbs`. Sharing appears from degree 6.

## SiMPLE-OP (`simple_op`)

A virtual link with demand D uses k disjoint paths, each reserving
D / (k - 1). An integer linear program chooses k and the paths for all links of
a request together, minimizing the reserved bandwidth times the path length.

- **Path pool.** The program chooses among `path_pool` candidate routes per
  virtual link. A result is optimal for the pool. A larger pool takes longer to
  solve.
- **Traffic.** k - 1 paths carry D / (k - 1) each; the longest path is the
  standby and carries none.
- **Time limit.** A solution found before `time_limit_seconds` is used.
  Without one the request is rejected with the reason `solver_time_limit`.
- **Solver.** `highs` uses the open-source HiGHS solver that comes with SciPy.
  `gurobi` uses Gurobi.

> [!note]
> The `gurobi` solver needs the `gurobipy` package and a Gurobi licence. The
> `highs` solver needs neither.

## Add your own method

A method is a class in `src/pathfit/methods/` that extends `Method` from
`methods/base.py`.

1. Implement `place(link, tie_break)`. Return a `Placement` after holding the
   capacity on `self.ledger` under the key `link.link_id`, or a `Rejection`
   with a reason. `methods/fbs.py` is a short example.
2. Override `place_request` when the method decides all links of a request
   together, as `methods/simple_op.py` does.
3. Override `delivered` when the method does not reserve bandwidth for each
   link alone, as `methods/sbs.py` does.
4. Add the name to `METHODS` and `METHOD_OPTIONS`, and create the class in
   `build_method`, all in `src/pathfit/scenario.py`.

The engine rolls back the capacity a rejected request held, so a method never
undoes its own ledger changes.

[Back to the README](../README.md)
