import pytest

from tokenbalancer.db import init_db
from tokenbalancer.key_store import KeyStore


@pytest.mark.asyncio
async def test_create_and_list_keys(tmp_path, fernet):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = KeyStore(db_path, fernet)

    await store.create_key(key_id="k1", provider="openai", label="Key 1", api_key="sk-1", base_url="http://x", weight=3)

    keys = await store.list_keys()
    assert len(keys) == 1
    assert keys[0].id == "k1"
    assert keys[0].api_key == "sk-1"
    assert keys[0].weight == 3

    usage = await store.usage_snapshot()
    assert usage[0]["id"] == "k1"
    assert usage[0]["requests"] == 0
    assert usage[0]["weight"] == 3


@pytest.mark.asyncio
async def test_create_key_coerces_invalid_weight(tmp_path, fernet):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = KeyStore(db_path, fernet)

    none_weight = await store.create_key(
        key_id="k1", provider="openai", label="k1", api_key="sk", base_url="http://x", weight=None
    )
    bad_string_weight = await store.create_key(
        key_id="k2", provider="openai", label="k2", api_key="sk", base_url="http://x", weight="not-a-number"
    )
    negative_weight = await store.create_key(
        key_id="k3", provider="openai", label="k3", api_key="sk", base_url="http://x", weight=-5
    )

    assert none_weight.weight == 1
    assert bad_string_weight.weight == 1
    assert negative_weight.weight == 1


@pytest.mark.asyncio
async def test_api_key_is_encrypted_at_rest(tmp_path, fernet):
    import aiosqlite

    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = KeyStore(db_path, fernet)
    await store.create_key(key_id="k1", provider="openai", label="Key 1", api_key="sk-super-secret", base_url="http://x")

    async with aiosqlite.connect(db_path) as conn:
        cursor = await conn.execute("SELECT api_key FROM backend_keys WHERE id = 'k1'")
        row = await cursor.fetchone()

    assert "sk-super-secret" not in row[0]
    assert fernet.decrypt(row[0].encode()).decode() == "sk-super-secret"


@pytest.mark.asyncio
async def test_delete_key(tmp_path, fernet):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = KeyStore(db_path, fernet)
    await store.create_key(key_id="k1", provider="openai", label="Key 1", api_key="sk-1", base_url="http://x")

    await store.delete_key("k1")

    assert await store.list_keys() == []


@pytest.mark.asyncio
async def test_seed_from_settings_only_seeds_once(tmp_path, fernet):
    from tokenbalancer.config import Settings

    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = KeyStore(db_path, fernet)
    # _env_file=None: don't let a developer's real .env (which may itself define
    # backend keys) leak into this test — it must be hermetic regardless of cwd state.
    settings = Settings(
        _env_file=None, backend_api_key="sk-legacy", backend_base_url="http://legacy",
        ollama_enabled=False, db_path=db_path,
    )

    await store.seed_from_settings(settings)
    await store.seed_from_settings(settings)  # second call must be a no-op

    keys = await store.list_keys()
    assert len(keys) == 1
    assert keys[0].id == "default"
    assert keys[0].api_key == "sk-legacy"


@pytest.mark.asyncio
async def test_seed_from_settings_adds_ollama_by_default(tmp_path, fernet):
    from tokenbalancer.config import Settings

    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = KeyStore(db_path, fernet)
    settings = Settings(_env_file=None, backend_api_key="sk-legacy", db_path=db_path)

    await store.seed_from_settings(settings)

    keys = {k.id: k for k in await store.list_keys()}
    assert set(keys) == {"default", "ollama-local"}
    assert keys["ollama-local"].provider == "ollama"
