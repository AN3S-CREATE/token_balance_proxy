import time
from dataclasses import dataclass

from tokenbalancer.key_store import BackendKey

DEFAULT_COOLDOWN_SECONDS = 30.0


@dataclass
class _KeyState:
    in_flight: int = 0
    cooldown_until: float = 0.0
    last_picked_seq: int = -1


class KeySelector:
    """In-memory key selection: least-loaded first, round-robin as the tiebreak.

    Lives in process memory by design (see docs/ARCHITECTURE.md) — this is why
    the proxy runs as a single Uvicorn worker. Plain `min()` by in-flight count
    would deterministically favor whichever key sorts first on every tie
    (e.g. always the first key in config, starving the others), so ties are
    broken by least-recently-picked instead — that's what actually produces
    round-robin behavior across equally-loaded keys. Cooldown keeps a key that
    just errored out of rotation without needing a separate retry loop.
    """

    def __init__(self) -> None:
        self._state: dict[str, _KeyState] = {}
        self._seq = 0

    def _state_for(self, key_id: str) -> _KeyState:
        return self._state.setdefault(key_id, _KeyState())

    def _available(self, candidates: list[BackendKey], now: float) -> list[BackendKey]:
        return [c for c in candidates if self._state_for(c.id).cooldown_until <= now]

    def pick(self, candidates: list[BackendKey]) -> BackendKey | None:
        available = self._available(candidates, time.monotonic())
        if not available:
            return None
        chosen = min(available, key=lambda c: (self._state_for(c.id).in_flight, self._state_for(c.id).last_picked_seq))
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
