"""Per-path reservations that keep the full demand after any one path is lost."""

from math import fsum

EPSILON = 1e-9


def feasible(demand: float, lower: tuple[float, ...], upper: tuple[float, ...]) -> bool:
    """True when some reservation within the bounds protects the demand."""
    if len(lower) < 2 or len(lower) != len(upper):
        return False
    # No path needs more than the demand; a capacity that is not a number stays invalid.
    caps = [demand if most >= demand else most for most in upper]
    return (all(least <= cap + EPSILON for least, cap in zip(lower, caps))
            and fsum(caps) - max(caps) + EPSILON >= demand)


def protects(demand: float, reserved: tuple[float, ...]) -> bool:
    """True when the reservations left after losing any one path cover the demand."""
    return len(reserved) >= 2 and fsum(reserved) - max(reserved) + EPSILON >= demand


def solve(demand: float, lower: tuple[float, ...], upper: tuple[float, ...]):
    """Return the reservation with the smallest total, or None when none exists.

    ``lower`` is the normal traffic on each path and sums to the demand; ``upper``
    is the bandwidth each path can still give. The total reserved is the demand
    plus a slack ``t``, and no path reserves more than ``t``. The slack is given
    to the paths in their listed order.
    """
    if not feasible(demand, lower, upper):
        return None
    count = len(lower)
    caps = sorted(min(demand, most) for most in upper)
    slack = max(lower)
    for used in range(count - 1):
        slack = max(slack, (demand - fsum(caps[:used])) / (count - used - 1))
    reserved = []
    remaining = slack
    for least, most in zip(lower, upper):
        extra = max(0.0, min(remaining, min(slack, most, demand) - least))
        reserved.append(min(least + extra, max(least, most)))  # rounding must not pass the bound
        remaining -= extra
    if remaining > EPSILON or not protects(demand, tuple(reserved)):
        return None
    return tuple(reserved)
