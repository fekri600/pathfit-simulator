"""Sources of the failure probability that the embedding assigns to a path."""

from collections.abc import Callable, Mapping
from hashlib import sha256

from .topology import Node

Route = tuple[Node, ...]
Provider = Callable[[Route], float]


def constant(probability: float) -> Provider:
    """Every path has the same failure probability."""
    _check(probability)
    return lambda route: probability


def recorded(values: Mapping[Route, float]) -> Provider:
    """Probabilities taken from a trace; an unknown path is an error."""
    known = {tuple(route): probability for route, probability in values.items()}
    for probability in known.values():
        _check(probability)

    def provider(route: Route) -> float:
        if tuple(route) not in known:
            raise ValueError("no failure probability is recorded for a candidate path")
        return known[tuple(route)]
    return provider


def seeded(seed: int, low: float = 0.0, high: float = 1.0) -> Provider:
    """A reproducible value in [low, high] that depends only on the seed and the path."""
    if type(seed) is not int:
        raise ValueError("the reliability seed must be an integer")
    _check(low)
    _check(high)
    if low > high:
        raise ValueError("the probability range is empty")

    def provider(route: Route) -> float:
        digest = sha256(f"{seed}:{tuple(route)}".encode()).digest()
        share = int.from_bytes(digest[:8], "big") / (2**64 - 1)
        return min(high, low + (high - low) * share)
    return provider


_FIELDS = {"constant": {"probability"}, "seeded": {"seed", "low", "high"}}


def from_config(settings: Mapping) -> Provider:
    """Build a provider from the ``reliability`` section of a scenario file."""
    if not isinstance(settings, Mapping):
        raise ValueError("reliability must be a mapping")
    kind = settings.get("kind")
    if not isinstance(kind, str) or kind not in _FIELDS:
        raise ValueError("reliability.kind must be constant or seeded")
    unknown = sorted(str(key) for key in set(settings) - _FIELDS[kind] - {"kind"})
    if unknown:
        raise ValueError(f"reliability has unknown keys for kind {kind}: {', '.join(unknown)}")
    required = "probability" if kind == "constant" else "seed"
    if required not in settings:
        raise ValueError(f"reliability.{required} is required for kind {kind}")
    try:
        if kind == "constant":
            return constant(settings["probability"])
        return seeded(settings["seed"], settings.get("low", 0.0), settings.get("high", 1.0))
    except ValueError as error:
        raise ValueError(f"reliability is not valid: {error}") from error


def _check(probability) -> None:
    if type(probability) not in (int, float) or not 0 <= probability <= 1:
        raise ValueError("a path failure probability must be between zero and one")
