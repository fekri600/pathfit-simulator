"""A backend-neutral 0-1 linear program and the result every backend returns."""

from dataclasses import dataclass
from math import inf, isfinite

STATUSES = ("optimal", "feasible", "infeasible", "time_limit", "error")


@dataclass(frozen=True)
class Row:
    """One constraint: lower <= sum(coefficients[j] * x[columns[j]]) <= upper.

    An equality has equal bounds; a one-sided row has an infinite bound.
    """

    columns: tuple[int, ...]
    coefficients: tuple[float, ...]
    lower: float = -inf
    upper: float = inf


@dataclass(frozen=True)
class Problem:
    """Minimize ``objective . x`` over binary x subject to the rows."""

    objective: tuple[float, ...]
    rows: tuple[Row, ...]

    @property
    def variables(self) -> int:
        return len(self.objective)

    def check(self) -> None:
        """Raise ValueError when the description is malformed."""
        count = self.variables
        if not all(isfinite(value) for value in self.objective):
            raise ValueError("the objective holds a value that is not finite")
        for number, row in enumerate(self.rows):
            if len(row.columns) != len(row.coefficients):
                raise ValueError(f"row {number}: columns and coefficients differ in length")
            if any(not 0 <= column < count for column in row.columns):
                raise ValueError(f"row {number}: column outside 0..{count - 1}")
            if len(set(row.columns)) != len(row.columns):
                raise ValueError(f"row {number}: a column appears twice")
            if not all(isfinite(value) for value in row.coefficients):
                raise ValueError(f"row {number}: a coefficient is not finite")
            if row.lower > row.upper or row.lower == inf or row.upper == -inf:
                raise ValueError(f"row {number}: bounds {row.lower}..{row.upper} are empty")


@dataclass(frozen=True)
class Result:
    """What a backend found.

    ``optimal``: ``values`` is optimal within the requested gap.
    ``feasible``: the time limit ended the search and ``values`` is the best
    point found, not proven optimal.
    ``time_limit``: the time limit ended the search before any point was found.
    ``infeasible``: no point satisfies the rows.
    ``error``: anything else; ``message`` holds the backend's explanation.

    ``values`` is None unless the status is ``optimal`` or ``feasible``.
    ``bound`` is the best proven lower bound on the objective and ``gap`` the
    relative distance between it and ``objective``, when the backend gives them.
    """

    status: str
    values: tuple[float, ...] | None = None
    objective: float | None = None
    bound: float | None = None
    gap: float | None = None
    seconds: float = 0.0
    message: str = ""


def finite(value) -> float | None:
    """The value as a float, or None when it is missing or not finite."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None
