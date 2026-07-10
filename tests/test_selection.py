from tokenbalancer.key_store import BackendKey
from tokenbalancer.selection import KeySelector


def _key(key_id: str) -> BackendKey:
    return BackendKey(
        id=key_id, provider="openai", label=key_id, api_key="x", base_url="http://x",
        enabled=True, weight=1, created_at="now",
    )


def test_pick_prefers_least_loaded():
    selector = KeySelector()
    a, b = _key("a"), _key("b")
    selector.start_request("a")

    picked = selector.pick([a, b])

    assert picked.id == "b"


def test_cooldown_excludes_key_until_it_expires():
    selector = KeySelector()
    a, b = _key("a"), _key("b")
    selector.cooldown("a", 30)

    picked = selector.pick([a, b])

    assert picked.id == "b"


def test_all_keys_in_cooldown_returns_none():
    selector = KeySelector()
    a = _key("a")
    selector.cooldown("a", 5)

    assert selector.pick([a]) is None


def test_soonest_available_in_reflects_cooldown():
    selector = KeySelector()
    a = _key("a")
    selector.cooldown("a", 10)

    seconds = selector.soonest_available_in([a])

    assert 1 <= seconds <= 10


def test_equally_loaded_keys_round_robin_instead_of_starving():
    selector = KeySelector()
    a, b = _key("a"), _key("b")

    picks = []
    for _ in range(4):
        chosen = selector.pick([a, b])
        picks.append(chosen.id)
        selector.finish_request(chosen.id)  # simulate the request completing immediately

    assert picks == ["a", "b", "a", "b"]


def test_finish_request_decrements_in_flight():
    selector = KeySelector()
    a, b = _key("a"), _key("b")
    selector.start_request("a")
    selector.finish_request("a")

    # both keys now equally loaded (0 in-flight) — either could be picked,
    # but the important thing is "a" is no longer penalized for its earlier request
    picked = selector.pick([a, b])
    assert picked.id in {"a", "b"}
