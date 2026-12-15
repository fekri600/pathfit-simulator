# Methods

All methods run on the same Fat-Tree, see the same requests in the same order
and face the same failed links. Each has its own copy of the network state.
Each one protects a virtual link against the failure of any one physical link.

The descriptions of these methods leave several choices open. Each section lists
the choices this implementation makes, so that a result can be traced to them.

## PathFit (`pathfit`)

1. Find up to `routing.path_cap` disjoint candidate routes between the two
   servers. Shorter routes come first; among equal routes, the one with more
   free capacity. A link with fewer than two routes is rejected.
2. Give each path the weight `1 - failure probability` and split the demand in
   proportion to the weights. This is the normal traffic of the path.
3. Reserve bandwidth on each path, at least its normal traffic, so that the
   reservations left after the loss of any one path still cover the demand.
4. Reject the link when no such reservation fits the free capacity.

Choices:

- Every candidate route found is used. Routes are not dropped to lower the cost.
- Among the reservations that satisfy step 3, the one with the smallest total
  is taken.
- The split and join cost does not influence the embedding. It is computed
  afterwards from the paths and their traffic.

## Full backup (`fbs`)

Two disjoint routes with enough free capacity. The primary carries the demand.
The backup holds the same bandwidth for this virtual link alone.

Choices: the two routes are the first two the route search returns, and the
first is the primary.

## Shared backup (`sbs`)

A primary and a disjoint backup route, as in `fbs`, but backup bandwidth on a
physical link is shared between virtual links whose primaries have no physical
link in common. Such primaries cannot fail together under one link failure.

Choices:

- The backup bandwidth of a link is the largest amount that any one failing
  physical link can demand from it. This keeps every virtual link fully
  protected against one failure.
- After several failures, the virtual links whose primary failed and whose
  backup is intact compete for the shared bandwidth. It is divided by max-min
  fairness: all rates rise together until a link has its demand or a shared
  pool is used up. A virtual link can then be connected and still receive less
  than its demand.
- A physical link without free capacity is not chosen for a backup route.

On a degree-4 Fat-Tree no backup bandwidth can be shared under these rules, and
`sbs` behaves like `fbs`. Sharing appears from degree 6.

## SiMPLE-OP (`simple_op`)

The benchmark of "Multi-Path Link Embedding for Survivability in Virtual
Networks" (DOI 10.1109/TNSM.2016.2558598). A virtual link with demand D uses k
disjoint paths, each reserving D / (k - 1). An integer linear program chooses k
and the paths for all links of a request together, minimizing the reserved
bandwidth times the path length.

Choices and limits:

- **Path pool.** The program chooses among `path_pool` candidate routes per
  virtual link, not among all paths of the network. A result is optimal for
  the pool only. A larger pool takes longer to solve.
- **Fixed endpoints.** The workload fixes the two servers of every virtual
  link, so the program does not place virtual nodes.
- **Objective.** Reserved bandwidth times the number of physical links of the
  path. The weights `split` and `hops` add a charge per used path and per
  physical link. The load-balancing factor of the original objective is left
  out.
- **Traffic.** k - 1 paths carry D / (k - 1) each; the longest path is the
  standby and carries none.
- **Time limit.** A solution found before the limit is used after an
  independent check of every constraint. Without a solution the request is
  rejected with the reason `solver_time_limit`. No heuristic replaces the
  solver.
- **Solver.** `highs` uses the open-source HiGHS solver that comes with SciPy.
  `gurobi` needs the `gurobipy` package and a licence; without them the command
  stops with an error.

> [!warning]
> The `gurobi` backend has not been run in this repository's checks, because no
> licence was available. Compare its results with `highs` on a small scenario
> before relying on it.
