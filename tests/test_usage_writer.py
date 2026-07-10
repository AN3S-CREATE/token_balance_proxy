import pytest

from tokenbalancer.db import init_db
from tokenbalancer.key_store import KeyStore
from tokenbalancer.usage_writer import UsageEvent, UsageWriter


@pytest.mark.asyncio
async def test_usage_writer_records_success_and_failure(tmp_path, fernet):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = KeyStore(db_path, fernet)
    await store.create_key(key_id="k1", provider="openai", label="k1", api_key="sk", base_url="http://x")

    writer = UsageWriter(db_path)
    writer.start()
    writer.record(UsageEvent(backend_key_id="k1", success=True, tokens_in=10, tokens_out=5))
    writer.record(UsageEvent(backend_key_id="k1", success=False))
    await writer.stop()

    usage = await store.usage_snapshot()
    row = usage[0]
    assert row["requests"] == 2
    assert row["tokens_in"] == 10
    assert row["tokens_out"] == 5
    assert row["errors"] == 1
