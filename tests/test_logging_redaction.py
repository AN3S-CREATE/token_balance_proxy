from tokenbalancer.logging import _redact


def test_redacts_actual_secret_fields():
    result = _redact({"api_key": "sk-real-secret", "token": "tb-abc"})
    assert result["api_key"] == "***redacted***"
    assert result["token"] == "***redacted***"


def test_does_not_redact_key_identifiers():
    # Regression: these matched the "key" substring and were silently redacted
    # in every failover/startup log for two phases before this was caught.
    result = _redact({"backend_key_id": "account-a-healthy", "backend_key_ids": ["a", "b"]})
    assert result["backend_key_id"] == "account-a-healthy"
    assert result["backend_key_ids"] == ["a", "b"]


def test_does_not_redact_boolean_or_count_metadata():
    result = _redact({"backend_key_configured": True, "virtual_keys_configured": 3})
    assert result["backend_key_configured"] is True
    assert result["virtual_keys_configured"] == 3


def test_redacts_nested_and_listed_secrets():
    result = _redact({"headers": {"Authorization": "Bearer sk-real"}, "api_keys": ["sk-1", "sk-2"]})
    assert result["headers"]["Authorization"] == "***redacted***"
    assert result["api_keys"] == ["***redacted***", "***redacted***"]
