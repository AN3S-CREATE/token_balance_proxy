from tokenbalancer.rate_limiter import RateLimiter


def test_allows_up_to_the_limit():
    limiter = RateLimiter()
    for _ in range(3):
        allowed, _ = limiter.check("k1", limit_per_minute=3)
        assert allowed is True


def test_denies_once_limit_exceeded():
    limiter = RateLimiter()
    for _ in range(2):
        limiter.check("k1", limit_per_minute=2)

    allowed, retry_after = limiter.check("k1", limit_per_minute=2)

    assert allowed is False
    assert retry_after >= 1


def test_keys_are_independent():
    limiter = RateLimiter()
    limiter.check("k1", limit_per_minute=1)

    allowed, _ = limiter.check("k2", limit_per_minute=1)

    assert allowed is True


def test_zero_or_negative_limit_is_unlimited():
    limiter = RateLimiter()
    for _ in range(100):
        allowed, _ = limiter.check("unlimited", limit_per_minute=0)
        assert allowed is True
