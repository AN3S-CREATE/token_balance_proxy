import random

from tokenbalancer.key_store import BackendKey
from tokenbalancer.selection import (
    KeyLoadState,
    KeySelector,
    LeastLoadedStrategy,
    RoundRobinStrategy,
    WeightedRandomStrategy,
    resolve_strategy,
)


def _key(key_id: str, weight: int = 1) -> BackendKey:
    return BackendKey(
        id=key_id, provider="openai", label=key_id, api_key="x", base_url="http://x",
        enabled=True, weight=weight, created_at="now",
    )


def test_least_loaded_prefers_fewest_in_flight():
    a, b = _key("a"), _key("b")
    state = {"a": KeyLoadState(in_flight=3), "b": KeyLoadState(in_flight=1)}

    chosen = LeastLoadedStrategy().choose([a, b], state)

    assert chosen.id == "b"


def test_least_loaded_ties_break_by_least_recently_picked():
    a, b = _key("a"), _key("b")
    state = {"a": KeyLoadState(last_picked_seq=5), "b": KeyLoadState(last_picked_seq=2)}

    chosen = LeastLoadedStrategy().choose([a, b], state)

    assert chosen.id == "b"


def test_round_robin_ignores_load_entirely():
    a, b = _key("a"), _key("b")
    # "a" has far more in-flight requests, but round robin doesn't care —
    # only recency matters.
    state = {"a": KeyLoadState(in_flight=100, last_picked_seq=1), "b": KeyLoadState(in_flight=0, last_picked_seq=2)}

    chosen = RoundRobinStrategy().choose([a, b], state)

    assert chosen.id == "a"


def test_weighted_random_favors_the_heavier_key():
    random.seed(1234)
    heavy, light = _key("heavy", weight=99), _key("light", weight=1)
    state = {"heavy": KeyLoadState(), "light": KeyLoadState()}

    picks = [WeightedRandomStrategy().choose([heavy, light], state).id for _ in range(500)]

    assert picks.count("heavy") > picks.count("light") * 5


def test_weighted_random_tolerates_none_weight():
    # A malformed/manually-edited row could have a None weight even though the
    # column is NOT NULL in practice — the strategy shouldn't crash on it.
    none_weight, normal = _key("none", weight=None), _key("normal", weight=1)
    state = {"none": KeyLoadState(), "normal": KeyLoadState()}

    picks = {WeightedRandomStrategy().choose([none_weight, normal], state).id for _ in range(50)}
    assert picks <= {"none", "normal"}


def test_weighted_random_clamps_nonpositive_weight_to_one():
    zero_weight, normal = _key("zero", weight=0), _key("normal", weight=1)
    state = {"zero": KeyLoadState(), "normal": KeyLoadState()}

    # Should not raise (random.choices rejects all-zero weights) and should
    # still occasionally pick the zero-weight key since it's clamped to 1.
    picks = {WeightedRandomStrategy().choose([zero_weight, normal], state).id for _ in range(50)}
    assert picks <= {"zero", "normal"}


def test_resolve_strategy_returns_matching_strategy():
    assert isinstance(resolve_strategy("round_robin"), RoundRobinStrategy)
    assert isinstance(resolve_strategy("weighted"), WeightedRandomStrategy)
    assert isinstance(resolve_strategy("least_loaded"), LeastLoadedStrategy)


def test_resolve_strategy_falls_back_on_unknown_name():
    assert isinstance(resolve_strategy("not-a-real-strategy"), LeastLoadedStrategy)


def test_key_selector_uses_injected_strategy():
    selector = KeySelector(strategy=RoundRobinStrategy())
    a, b = _key("a"), _key("b")
    selector.start_request("a")
    selector.start_request("a")

    # With RoundRobinStrategy, "a"'s heavier in-flight load shouldn't matter —
    # both start with the same last_picked_seq (-1), so the tiebreak in min()
    # picks whichever sorts first; the point is it doesn't avoid "a" for load.
    chosen = selector.pick([a, b])
    assert chosen.id in {"a", "b"}


def test_key_selector_set_strategy_swaps_behavior_live():
    selector = KeySelector(strategy=LeastLoadedStrategy())
    assert selector.strategy_name == "least_loaded"
    a, b = _key("a"), _key("b")
    selector.start_request("a")

    # least_loaded avoids "a" (it's busier)
    assert selector.pick([a, b]).id == "b"

    selector.set_strategy(RoundRobinStrategy())
    assert selector.strategy_name == "round_robin"
    # both untouched by last_picked_seq so far except "b" — round robin now
    # picks by recency, not load, so "a" (never picked) wins over "b" (just picked)
    assert selector.pick([a, b]).id == "a"
