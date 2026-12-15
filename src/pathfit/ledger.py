"""Strict accounting of link capacity: the single place where it changes.

Each embedding method owns one `Ledger` over its own copy of the substrate.
The ledger tracks, per undirected link, the bandwidth set aside (`reserved`,
which includes protection headroom) and the normal traffic carried
(`traffic`), with ``0 <= traffic <= reserved <= capacity``.  A change that
would break this raises `LedgerError`; nothing is ever clipped.

Snapping.  After each change, a reserved value within `tolerance` of zero
becomes exactly ``0.0`` and one within `tolerance` of the capacity becomes
exactly the capacity; traffic within `tolerance` of zero becomes ``0.0`` and
traffic above reserved by at most `tolerance` becomes equal to reserved.  A
link that is emptied or filled therefore returns to the exact bound, so
rounding error does not build up over millions of holds and releases.  Values
strictly between the bounds are not corrected.

Hold keys.  Any hashable key works in memory.  `state()` supports `str`,
`int` (not `bool`) and tuples of these, nested to any depth; it rejects other
keys.  Nodes must be of the same kinds, as the Fat-Tree nodes are.
"""

from math import isfinite

from pathfit.topology import link_key


class LedgerError(ValueError):
    """A capacity change or ledger call that the accounting rules forbid."""


def _encode(value):
    """Turn a key or node into JSON data; tuples become lists."""
    if isinstance(value, tuple):
        return [_encode(item) for item in value]
    if isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool)):
        return value
    raise LedgerError(f"{value!r} cannot be saved: use str, int or tuples of them")


def _decode(value):
    return tuple(map(_decode, value)) if isinstance(value, list) else value


class Ledger:
    """Reserved bandwidth and traffic of every link of one substrate graph."""

    def __init__(self, graph, *, tolerance=1e-9):
        if not isfinite(tolerance) or tolerance < 0:
            raise LedgerError(f"tolerance must be finite and nonnegative, got {tolerance!r}")
        self._tolerance = tolerance
        self._edges = {}       # link -> the graph's attribute dict of that edge
        self._reserved = {}    # link -> reserved Mbps; links at zero are absent
        self._traffic = {}     # link -> traffic Mbps; links at zero are absent
        self._holds = {}       # key -> (sequence number, ((link, reserved, traffic), ...))
        self._sequence = 0
        self._journal = None   # undo records of the open group, or None
        for left, right, data in graph.edges(data=True):
            link = link_key(left, right)
            capacity, residual = data["capacity_mbps"], data["residual_mbps"]
            if not isfinite(capacity) or capacity < 0:
                raise LedgerError(f"link {link}: invalid capacity {capacity!r}")
            if not abs(residual - capacity) <= tolerance:
                raise LedgerError(f"link {link}: residual {residual!r} differs from "
                                  f"capacity {capacity!r}; the ledger needs an unused graph")
            self._edges[link] = data

    # ---- read

    def capacity(self, link) -> float:
        return self._edges[self._link(link)]["capacity_mbps"]

    def reserved(self, link) -> float:
        """Bandwidth set aside on the link, protection headroom included."""
        return self._reserved.get(self._link(link), 0.0)

    def traffic(self, link) -> float:
        """Normal (pre-failure) traffic on the link; never above `reserved`."""
        return self._traffic.get(self._link(link), 0.0)

    def residual(self, link) -> float:
        return self._edges[self._link(link)]["residual_mbps"]

    def bottleneck(self, links) -> float:
        """Smallest residual over `links`; infinite for an empty iterable."""
        return min((self.residual(link) for link in links), default=float("inf"))

    def holds(self) -> tuple:
        """Keys currently held, in insertion order."""
        return tuple(self._holds)

    # ---- write

    def adjust(self, link, reserved_delta, traffic_delta=0.0) -> None:
        """Change one link by signed amounts; raises and changes nothing if invalid."""
        link = self._link(link)
        change = self._number(reserved_delta, link), self._number(traffic_delta, link)
        self._write(link, *self._checked(link, *change))

    def hold(self, key, entries) -> None:
        """Reserve all `(link, reserved_mbps, traffic_mbps)` entries under `key`, or none.

        Entries on the same link are summed, whichever way the link is
        traversed.  Amounts must be nonnegative and, per link, the traffic of
        one hold may not exceed its reserved bandwidth, so holds can be
        released in any order.
        """
        if self._held(key):
            raise LedgerError(f"key {key!r} is already held")
        totals = {}
        for link, reserved, traffic in entries:
            link = self._link(link)
            reserved, traffic = self._number(reserved, link), self._number(traffic, link)
            if reserved < 0 or traffic < 0:
                raise LedgerError(f"link {link}: a hold needs nonnegative amounts, got "
                                  f"reserved {reserved} and traffic {traffic} Mbps")
            previous = totals.get(link, (0.0, 0.0))
            totals[link] = previous[0] + reserved, previous[1] + traffic
        for link, (reserved, traffic) in totals.items():
            if traffic > reserved + self._tolerance:
                raise LedgerError(f"link {link}: requested traffic of {traffic} Mbps "
                                  f"exceeds the {reserved} Mbps reserved by the same hold")
        planned = [(link, *self._checked(link, *amounts)) for link, amounts in totals.items()]
        for change in planned:
            self._write(*change)
        self._set_hold(key, (self._sequence, tuple((link, *a) for link, a in totals.items())))
        self._sequence += 1

    def release(self, key) -> None:
        """Give back exactly what the hold with `key` reserved."""
        if not self._held(key):
            raise LedgerError(f"key {key!r} is not held (unknown or already released)")
        entries = self._holds[key][1]
        planned = [(link, *self._checked(link, -reserved, -traffic))
                   for link, reserved, traffic in entries]
        for change in planned:
            self._write(*change)
        self._set_hold(key, None)

    # ---- all-or-nothing groups

    def begin(self) -> None:
        """Open a group; groups do not nest."""
        if self._journal is not None:
            raise LedgerError("begin() while a group is already open")
        self._journal = []

    def commit(self) -> None:
        """Keep every change made since `begin()`."""
        if self._journal is None:
            raise LedgerError("commit() without an open group")
        self._journal = None

    def rollback(self) -> None:
        """Undo every adjust, hold and release since `begin()`, exactly."""
        if self._journal is None:
            raise LedgerError("rollback() without an open group")
        journal, self._journal = self._journal, None
        reorder = False
        for record in reversed(journal):
            if len(record) == 3:
                self._write(*record)
            else:
                key, previous = record
                self._set_hold(key, previous)
                reorder = reorder or previous is not None
        if reorder:  # a restored hold goes back to its original position
            self._holds = dict(sorted(self._holds.items(), key=lambda item: item[1][0]))

    # ---- checks and persistence

    def assert_idle(self) -> None:
        """Raise unless nothing is held and every link is unused."""
        if self._holds:
            raise LedgerError(f"{len(self._holds)} holds remain, first key "
                              f"{next(iter(self._holds))!r}")
        for values, name in ((self._reserved, "reserved"), (self._traffic, "traffic")):
            for link, value in values.items():
                raise LedgerError(f"link {link}: {value} Mbps still {name}")
        for link, data in self._edges.items():
            if data["residual_mbps"] != data["capacity_mbps"]:
                raise LedgerError(f"link {link}: residual {data['residual_mbps']} differs "
                                  f"from capacity {data['capacity_mbps']}")

    def state(self) -> dict:
        """JSON-serializable snapshot of the used links and the holds."""
        if self._journal is not None:
            raise LedgerError("state() while a group is open")

        def rows(entries):
            return [[_encode(link), reserved, traffic] for link, reserved, traffic in entries]

        used = ((link, reserved, self._traffic.get(link, 0.0))
                for link, reserved in self._reserved.items())
        return {"version": 1, "links": rows(used),
                "holds": [[_encode(key), rows(entries)]
                          for key, (_, entries) in self._holds.items()]}

    def load_state(self, state) -> None:
        """Restore a `state()` snapshot onto an unused ledger of the same graph."""
        if self._journal is not None:
            raise LedgerError("load_state() while a group is open")
        self.assert_idle()

        def rows(entries):
            result = []
            for link, reserved, traffic in entries:
                link = self._link(_decode(link))
                result.append((link, self._number(reserved, link), self._number(traffic, link)))
            return tuple(result)

        try:
            if state["version"] != 1:
                raise LedgerError(f"unsupported ledger state version {state['version']!r}")
            links = rows(state["links"])
            holds = {}
            for sequence, (key, entries) in enumerate(state["holds"]):
                key = _decode(key)
                if key in holds:
                    raise LedgerError(f"key {key!r} appears twice in the ledger state")
                holds[key] = sequence, rows(entries)
        except (KeyError, TypeError, ValueError) as error:
            if isinstance(error, LedgerError):
                raise
            raise LedgerError(f"malformed ledger state: {error!r}") from error
        amounts = [amount for _, entries in holds.values() for _, *pair in entries
                   for amount in pair]
        if len({link for link, _, _ in links}) != len(links) or any(a < 0 for a in amounts):
            raise LedgerError("ledger state repeats a link or holds a negative amount")
        for link, reserved, traffic in links:
            capacity = self._edges[link]["capacity_mbps"]
            if not 0 <= traffic <= reserved <= capacity:
                raise LedgerError(f"link {link}: state has traffic {traffic} and reserved "
                                  f"{reserved} Mbps, outside the capacity of {capacity} Mbps")
        for change in links:
            self._write(*change)
        self._holds, self._sequence = holds, len(holds)

    # ---- internals

    def _link(self, link):
        try:
            left, right = link
            link = link_key(left, right)
            if link in self._edges:
                return link
        except (TypeError, ValueError):
            pass
        raise LedgerError(f"unknown link {link!r}")

    @staticmethod
    def _number(value, link):
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = float("nan")
        if not isfinite(number):
            raise LedgerError(f"link {link}: requested amount {value!r} is not a finite number")
        return number

    def _held(self, key):
        try:
            return key in self._holds
        except TypeError:
            raise LedgerError(f"key {key!r} is not hashable") from None

    def _checked(self, link, reserved_delta, traffic_delta):
        """Return the snapped (reserved, traffic) after the deltas, or raise."""
        tolerance = self._tolerance
        capacity = float(self._edges[link]["capacity_mbps"])
        old_reserved = self._reserved.get(link, 0.0)
        old_traffic = self._traffic.get(link, 0.0)
        reserved, traffic = old_reserved + reserved_delta, old_traffic + traffic_delta
        if reserved > capacity + tolerance:
            raise LedgerError(f"link {link}: requested {reserved_delta} Mbps, available "
                              f"{capacity - old_reserved} Mbps of {capacity} Mbps")
        if reserved < -tolerance:
            raise LedgerError(f"link {link}: requested release of {-reserved_delta} Mbps, "
                              f"available {old_reserved} Mbps reserved")
        reserved = 0.0 if reserved <= tolerance else capacity if reserved >= capacity - tolerance \
            else reserved
        if traffic < -tolerance:
            raise LedgerError(f"link {link}: requested traffic release of {-traffic_delta} Mbps, "
                              f"available {old_traffic} Mbps of traffic")
        if traffic > reserved + tolerance:
            raise LedgerError(f"link {link}: requested traffic change of {traffic_delta} Mbps, "
                              f"available {reserved - old_traffic} Mbps below the "
                              f"{reserved} Mbps reserved")
        return reserved, 0.0 if traffic <= tolerance else min(traffic, reserved)

    def _write(self, link, reserved, traffic):
        """Store validated values for one link and sync the graph attribute."""
        if self._journal is not None:
            self._journal.append((link, self._reserved.get(link, 0.0),
                                  self._traffic.get(link, 0.0)))
        for values, value in ((self._reserved, reserved), (self._traffic, traffic)):
            if value:
                values[link] = value
            else:
                values.pop(link, None)
        data = self._edges[link]
        data["residual_mbps"] = data["capacity_mbps"] - reserved if reserved \
            else data["capacity_mbps"]

    def _set_hold(self, key, value):
        """Store or (with None) remove a hold, remembering the old one in a group."""
        if self._journal is not None:
            self._journal.append((key, self._holds.get(key)))
        if value is None:
            del self._holds[key]
        else:
            self._holds[key] = value
