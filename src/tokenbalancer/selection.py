import random
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

from tokenbalancer.key_store import BackendKey
from tokenbalancer.logging import get_logger

logger = get_logger(__name__)

DEFAULT_COOLDOWN_SECONDS = 30.0


@dataclass
class KeyLoadState:
    """Per-key state a SelectionStrategy needs to make its choice. Owned and
    mutated by KeySelector; strategies only ever read it."""

    in_flight: int = 0
    cooldown_until: float = 0.0
    last_picked_seq: int = -1


class SelectionStrategy(ABC):
    """Decides which of the already-available candidates to use next.

    Cooldown filtering and in-flight bookkeeping live in KeySelector, not
    here — a strategy only ever sees keys it's actually allowed to pick from,
    and `candidates` is guaranteed non-empty.
    """

    name: str = ""

    @abstractmethod
    def choose(self, candidates: list[BackendKey], state: dict[str, KeyLoadState]) -> BackendKey: ...


class LeastLoadedStrategy(SelectionStrategy):
    """Fewest in-flight requests first; ties broken by least-recently-picked.

    A plain `min()` by in-flight count alone would deterministically favor
    whichever key sorts first on every tie (e.g. always the first key in
    config, starving the others) — the tiebreak is what actually produces
    round-robin behavior across equally-loaded keys. This is the default,
    unchanged from the original hardcoded behavior.
    """

    name = "least_loaded"

    def choose(self, candidates: list[BackendKey], state: dict[str, KeyLoadState]) -> BackendKey:
        return min(candidates, key=lambda c: (state[c.id].in_flight, state[c.id].last_picked_seq))


class RoundRobinStrategy(SelectionStrategy):
    """Strict rotation by recency, ignoring in-flight load entirely."""

    name = "round_robin"

    def choose(self, candidates: list[BackendKey], state: dict[str, KeyLoadState]) -> BackendKey:
        return min(candidates, key=lambda c: state[c.id].last_picked_seq)


class WeightedRandomStrategy(SelectionStrategy):
    """Random choice weighted by each key's configured `weight` (default 1) —
    for when one account has a materially larger quota than another and
    should get a proportionally larger share of traffic. Ignores in-flight
    load; combining load-awareness with weighting is future scope, not
    needed until someone actually hits that case.
    """

    name = "weighted"

    def choose(self, candidates: list[BackendKey], state: dict[str, KeyLoadState]) -> BackendKey:
        weights = [max(c.weight or 1, 1) for c in candidates]
        return random.choices(candidates, weights=weights, k=1)[0]


STRATEGIES: dict[str, type[SelectionStrategy]] = {
    cls.name: cls for cls in (LeastLoadedStrategy, RoundRobinStrategy, WeightedRandomStrategy)
}


def resolve_strategy(name: str) -> SelectionStrategy:
    strategy_cls = STRATEGIES.get(name)
    if strategy_cls is None:
        logger.warning(
            "unknown_selection_strategy", requested=name, falling_back_to="least_loaded"
        )
        strategy_cls = LeastLoadedStrategy
    return strategy_cls()


class KeySelector:
    """In-memory key selection, delegating the actual choice to a pluggable
    SelectionStrategy. Lives in process memory by design (see
    docs/ARCHITECTURE.md) — this is why the proxy runs as a single Uvicorn
    worker. Cooldown keeps a key that just errored out of rotation without
    needing a separate retry loop.
    """

    def __init__(self, strategy: SelectionStrategy | None = None) -> None:
        self._state: dict[str, KeyLoadState] = {}
        self._seq = 0
        self._strategy = strategy or LeastLoadedStrategy()

    @property
    def strategy_name(self) -> str:
        return self._strategy.name

    def set_strategy(self, strategy: SelectionStrategy) -> None:
        """Swap the active strategy at runtime — this is the live half of
        TOKENBALANCER_SELECTION_STRATEGY hot-reload (see routers/admin.py's
        PUT /admin/selection-strategy). The change is process-local only: a
        restart reverts to whatever the env var says, since there's no
        persistence layer for a single config string and adding one would be
        disproportionate — see docs/ARCHITECTURE.md's config table."""
        self._strategy = strategy

    def _state_for(self, key_id: str) -> KeyLoadState:
        return self._state.setdefault(key_id, KeyLoadState())

    def _available(self, candidates: list[BackendKey], now: float) -> list[BackendKey]:
        return [c for c in candidates if self._state_for(c.id).cooldown_until <= now]

    def pick(self, candidates: list[BackendKey]) -> BackendKey | None:
        available = self._available(candidates, time.monotonic())
        if not available:
            return None
        # Ensure every available candidate has a state entry before handing the
        # dict to the strategy, so choose() never has to guard against KeyError.
        for c in available:
            self._state_for(c.id)
        chosen = self._strategy.choose(available, self._state)
        self._seq += 1
        self._state_for(chosen.id).last_picked_seq = self._seq
        return chosen

    def start_request(self, key_id: str) -> None:
        self._state_for(key_id).in_flight += 1

    def finish_request(self, key_id: str) -> None:
        state = self._state_for(key_id)
        state.in_flight = max(0, state.in_flight - 1)

    def cooldown(self, key_id: str, seconds: float) -> None:
        self._state_for(key_id).cooldown_until = time.monotonic() + max(seconds, 0.0)

    def soonest_available_in(self, candidates: list[BackendKey]) -> int:
        """Seconds until the first of these candidates comes out of cooldown.
        Used to populate retry_after when every key is temporarily unavailable."""
        now = time.monotonic()
        remaining = [self._state_for(c.id).cooldown_until - now for c in candidates]
        return max(1, round(max(remaining))) if remaining else 1
