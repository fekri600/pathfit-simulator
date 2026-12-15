"""Shared backup scheme: a primary route and a backup route with shared bandwidth.

This is a single-failure-safe reconstruction of the scheme. Every virtual link
gets a primary route that carries its demand and a disjoint backup route. The
backup bandwidth of a physical link is shared between the virtual links whose
primaries cannot fail together when one physical link fails.

Sharing rule. For a backup link e and a physical link f, H[e][f] is the sum of
the demands of the virtual links whose backup route uses e and whose primary
route uses f. The backup bandwidth of e is B(e), the largest H[e][f], or 0
when no backup route uses e. On every physical link the ledger shows
reserved = working load + B(e) and traffic = working load, where the working
load is the sum of the demands of the primaries through the link.

Choices this implementation makes where the scheme leaves them open:

* Route choice. The two routes come from one `candidate_search` call with
  ``cap=2``: disjoint canonical routes, shortest first, the larger bottleneck
  first among routes of one length and ties rotated by `tie_break`. The first
  route is the primary, the second the backup. The search skips a link without
  free capacity, so a full link is not chosen for a backup route even when the
  new virtual link would not raise its B(e).
* Admission. Every primary link needs the demand free. Every backup link needs
  the increase of its B(e) free, which is 0 when the bandwidth already shared
  there covers the new link. The two routes are disjoint, so no link needs
  both. The whole update is checked before anything changes.
* Retry. When the pair does not fit, the search is repeated with the next
  `tie_break`, up to `attempts` pairs in total (1 by default, so no retry).
  The rejection reason is that of the first pair.
* Rejection reasons. "search_budget_exhausted" when the budget ended the
  search before two routes were found, "fewer_than_two_paths" when fewer than
  two routes exist and "insufficient_capacity" when the pair does not fit.
* Delivery after several failures. `delivered` shares the backup bandwidth
  provisioned at that moment by max-min filling; see its docstring. After one
  failed link every affected virtual link receives its whole demand.
* Rounding. Table entries are sums of demands. An entry at or below 1e-9 Mbps
  after a removal is deleted. Removal and `undo` subtract what admission
  added, which is exact for demands whose sums are exact in floating point,
  such as whole numbers of Mbps.

Private state. `_table` holds H as a dictionary of rows and `_backup` holds
B(e) for the links where it is positive. B(e) always equals the largest entry
of its row, so a checkpoint stores the rows only.
"""

from collections.abc import Sequence

from ..model import Placement, Rejection, VirtualLink
from ..routing import Search, candidate_search, route_links
from ..topology import Link, link_key
from .base import Method

_EPSILON = 1e-9


class SharedBackup(Method):
    name = "sbs"

    def __init__(self, *, disjointness: str = "link", search_budget: int | None = None,
                 attempts: int = 1):
        if attempts < 1:
            raise ValueError(f"attempts must be at least 1, got {attempts!r}")
        self.disjointness = disjointness
        self.search_budget = search_budget
        self.attempts = attempts
        self._table: dict[Link, dict[Link, float]] = {}
        self._backup: dict[Link, float] = {}

    def start(self, graph, ledger) -> None:
        super().start(graph, ledger)
        self._table, self._backup = {}, {}

    def backup_mbps(self, link: Link) -> float:
        """B(e): the shared backup bandwidth now provisioned on a physical link."""
        return self._backup.get(link_key(*link), 0.0)

    def _search(self, link: VirtualLink, tie_break: int) -> Search:
        """Candidate routes of a virtual link; the first two are primary and backup."""
        return candidate_search(self.graph, link.source, link.destination, cap=2,
                                disjointness=self.disjointness, tie_break=tie_break,
                                search_budget=self.search_budget)

    def place(self, link: VirtualLink, tie_break: int) -> Placement | Rejection:
        demand, reason = link.demand_mbps, None
        for attempt in range(self.attempts):
            search = self._search(link, tie_break + attempt)
            if len(search.routes) < 2:
                reason = reason or ("search_budget_exhausted" if search.exhausted_budget
                                    else "fewer_than_two_paths")
                continue
            routes = search.routes[:2]
            primary, backup = paths = tuple(route_links(route) for route in routes)
            # The new largest entry of a row is the old B(e) or an entry this link raises.
            target = {e: max(self._backup.get(e, 0.0),
                             demand + max(self._table.get(e, {}).get(f, 0.0) for f in primary))
                      for e in backup}
            growth = {e: value - self._backup.get(e, 0.0) for e, value in target.items()}
            if (self.ledger.bottleneck(primary) < demand
                    or any(self.ledger.residual(e) < growth[e] for e in backup)):
                reason = reason or "insufficient_capacity"
                continue
            self.ledger.hold(link.link_id, [(f, demand, demand) for f in primary])
            for e in backup:
                if growth[e] > 0:
                    self.ledger.adjust(e, growth[e])
                    self._backup[e] = target[e]
                row = self._table.setdefault(e, {})
                for f in primary:
                    row[f] = row.get(f, 0.0) + demand
            return Placement(link, routes, paths, (demand, 0.0), (demand, 0.0),
                             {"roles": ["primary", "backup"], "shared_backup": True})
        return Rejection(reason, link.link_id)

    def _withdraw(self, placement: Placement) -> list[tuple[Link, float]]:
        """Take a link out of the tables; return the decrease of B(e) per backup link."""
        primary, backup = placement.paths
        demand, freed = placement.link.demand_mbps, []
        for e in backup:
            row, old, at_top = self._table[e], self._backup.get(e, 0.0), False
            for f in primary:
                at_top = at_top or row[f] >= old
                if row[f] - demand > _EPSILON:
                    row[f] -= demand
                else:
                    del row[f]
            if not row:
                del self._table[e]
            if at_top:  # only then can the largest entry of the row have changed
                new = max(row.values(), default=0.0)
                if new > 0:
                    self._backup[e] = new
                else:
                    self._backup.pop(e, None)
                if old > new:
                    freed.append((e, old - new))
        return freed

    def remove(self, placement: Placement) -> None:
        """Release the working load and the backup bandwidth no longer needed."""
        self.ledger.release(placement.link.link_id)
        for e, decrease in self._withdraw(placement):
            self.ledger.adjust(e, -decrease)

    def undo(self, placements: Sequence[Placement]) -> None:
        """Take rejected placements out of the tables; the engine restores the ledger."""
        for placement in reversed(placements):
            self._withdraw(placement)

    def delivered(self, cohort: Sequence[Placement], failed: frozenset[Link]) -> list[float]:
        """Bandwidth each link of the cohort receives after all `failed` links are lost.

        A link whose primary lost no link receives its demand. A link whose
        primary and backup both lost a link receives nothing. The other links
        are claimants: they compete for the backup bandwidth B(e) provisioned
        on the links of their backup routes when this is called, which does
        not grow, while working traffic keeps its own capacity. The claimants'
        rates rise together until a claimant reaches its demand or the backup
        bandwidth of a link is used up; those claimants stop and the others go
        on. A claimant can therefore keep an intact backup route and still
        receive less than its demand. Only links of the cohort compete.
        """
        demand = [placement.link.demand_mbps for placement in cohort]
        rates = [0.0] * len(cohort)
        users: dict[Link, set[int]] = {}   # backup link -> rising claimants through it
        rising: set[int] = set()
        for index, placement in enumerate(cohort):
            primary, backup = placement.paths
            if failed.isdisjoint(primary):
                rates[index] = demand[index]
            elif failed.isdisjoint(backup):
                rising.add(index)
                for e in backup:
                    users.setdefault(e, set()).add(index)
        pool = {e: self._backup.get(e, 0.0) for e in users}
        while rising:
            step = min([demand[index] - rates[index] for index in rising]
                       + [pool[e] / len(members) for e, members in users.items() if members])
            stopped = set()
            for index in rising:
                rates[index] += step
                if demand[index] - rates[index] <= _EPSILON:
                    rates[index] = demand[index]
                    stopped.add(index)
            for e, members in users.items():
                pool[e] -= step * len(members)
                if pool[e] <= _EPSILON:
                    stopped |= members
            rising -= stopped
            for members in users.values():
                members -= stopped
        return rates

    def state(self) -> dict:
        """The table H as nested lists: [backup link, [[primary link, Mbps], ...]] rows."""
        def plain(link):
            return [list(node) for node in link]
        return {"version": 1,
                "rows": [[plain(e), [[plain(f), value] for f, value in row.items()]]
                         for e, row in self._table.items()]}

    def load_state(self, state: dict) -> None:
        if state["version"] != 1:
            raise ValueError(f"unsupported state version {state['version']!r}")

        def link(plain):
            left, right = plain
            return link_key(tuple(left), tuple(right))
        self._table = {link(e): {link(f): float(value) for f, value in row}
                       for e, row in state["rows"]}
        self._backup = {e: max(row.values()) for e, row in self._table.items()
                        if max(row.values()) > 0}
