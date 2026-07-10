from tokenbalancer.key_store import BackendKey
from tokenbalancer.routers.openai_compat import _filter_by_pool, _split_model


def _key(key_id: str, provider: str) -> BackendKey:
    return BackendKey(
        id=key_id, provider=provider, label=key_id, api_key="x", base_url="http://x",
        enabled=True, weight=1, created_at="now",
    )


def test_split_model_strips_ollama_prefix():
    is_ollama, model = _split_model("ollama/llama3")
    assert is_ollama is True
    assert model == "llama3"


def test_split_model_leaves_other_models_untouched():
    is_ollama, model = _split_model("gpt-4o-mini")
    assert is_ollama is False
    assert model == "gpt-4o-mini"


def test_filter_by_pool_separates_ollama_from_cost_bearing_keys():
    ollama_key = _key("ollama-local", "ollama")
    openai_key = _key("openai-1", "openai")
    groq_key = _key("groq-1", "groq")
    all_keys = [ollama_key, openai_key, groq_key]

    assert _filter_by_pool(all_keys, want_ollama=True) == [ollama_key]
    assert _filter_by_pool(all_keys, want_ollama=False) == [openai_key, groq_key]
