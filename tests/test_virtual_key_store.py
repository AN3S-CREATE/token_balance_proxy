import pytest

from tokenbalancer.db import init_db
from tokenbalancer.virtual_key_store import VirtualKeyStore


@pytest.mark.asyncio
async def test_create_key_returns_plaintext_once_and_hashes_at_rest(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = VirtualKeyStore(db_path)

    key, token = await store.create_key(label="test client", owner="george", rate_limit_per_min=60)

    assert token.startswith("tb-")
    assert key.key_hash != token
    keys = await store.list_keys()
    assert all(token not in repr(k) for k in keys)


@pytest.mark.asyncio
async def test_get_by_token_uses_in_memory_cache(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = VirtualKeyStore(db_path)
    key, token = await store.create_key(label="test client", owner=None, rate_limit_per_min=60)

    found = store.get_by_token(token)

    assert found is not None
    assert found.id == key.id


@pytest.mark.asyncio
async def test_get_by_token_rejects_wrong_token(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = VirtualKeyStore(db_path)
    await store.create_key(label="test client", owner=None, rate_limit_per_min=60)

    assert store.get_by_token("tb-not-a-real-token") is None


@pytest.mark.asyncio
async def test_load_cache_populates_from_db(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    writer_store = VirtualKeyStore(db_path)
    _, token = await writer_store.create_key(label="test client", owner=None, rate_limit_per_min=60)

    reader_store = VirtualKeyStore(db_path)
    assert reader_store.get_by_token(token) is None  # cache not loaded yet
    await reader_store.load_cache()
    assert reader_store.get_by_token(token) is not None


@pytest.mark.asyncio
async def test_update_key_changes_metadata_and_refreshes_cache(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = VirtualKeyStore(db_path)
    key, token = await store.create_key(label="old label", owner="alice", rate_limit_per_min=10)

    updated = await store.update_key(key.id, rate_limit_per_min=200)

    assert updated.rate_limit_per_min == 200
    assert updated.label == "old label"  # untouched fields preserved
    assert updated.owner == "alice"
    # cache reflects the update immediately, same token still resolves
    cached = store.get_by_token(token)
    assert cached.rate_limit_per_min == 200


@pytest.mark.asyncio
async def test_update_key_can_explicitly_clear_owner_to_none(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = VirtualKeyStore(db_path)
    key, _ = await store.create_key(label="k", owner="alice", rate_limit_per_min=60)

    # owner=None must clear the field, not be treated as "leave unchanged" —
    # that's the whole reason update_key uses an _UNSET sentinel default
    # instead of None.
    cleared = await store.update_key(key.id, owner=None)
    assert cleared.owner is None

    # omitting owner entirely (not passing it at all) must leave it as-is
    unchanged = await store.update_key(key.id, label="new label")
    assert unchanged.owner is None  # still cleared from the previous call
    assert unchanged.label == "new label"


@pytest.mark.asyncio
async def test_update_key_can_disable_without_changing_token(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = VirtualKeyStore(db_path)
    key, token = await store.create_key(label="k", owner=None, rate_limit_per_min=60)

    await store.update_key(key.id, enabled=False)
    assert store.get_by_token(token).enabled is False

    await store.update_key(key.id, enabled=True)
    assert store.get_by_token(token).enabled is True


@pytest.mark.asyncio
async def test_update_key_returns_none_for_unknown_id(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = VirtualKeyStore(db_path)

    assert await store.update_key("does-not-exist", label="x") is None


@pytest.mark.asyncio
async def test_delete_key_removes_from_cache(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = VirtualKeyStore(db_path)
    key, token = await store.create_key(label="test client", owner=None, rate_limit_per_min=60)

    await store.delete_key(key.id)

    assert store.get_by_token(token) is None


@pytest.mark.asyncio
async def test_create_key_with_project_tag(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = VirtualKeyStore(db_path)

    key, _ = await store.create_key(
        label="k", owner="alice", rate_limit_per_min=60, project_tag="veralogix-smart-mining"
    )

    assert key.project_tag == "veralogix-smart-mining"


@pytest.mark.asyncio
async def test_update_key_can_set_and_clear_project_tag(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = VirtualKeyStore(db_path)
    key, _ = await store.create_key(label="k", owner=None, rate_limit_per_min=60)

    tagged = await store.update_key(key.id, project_tag="northstar")
    assert tagged.project_tag == "northstar"

    cleared = await store.update_key(key.id, project_tag=None)
    assert cleared.project_tag is None


@pytest.mark.asyncio
async def test_usage_by_project_tag_rolls_up_across_keys_sharing_a_tag(tmp_path):
    from tokenbalancer.usage_writer import UsageWriter, VirtualKeyUsageEvent

    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = VirtualKeyStore(db_path)
    key_a, _ = await store.create_key(label="a", owner=None, rate_limit_per_min=60, project_tag="geologix")
    key_b, _ = await store.create_key(label="b", owner=None, rate_limit_per_min=60, project_tag="geologix")
    key_c, _ = await store.create_key(label="c", owner=None, rate_limit_per_min=60)  # untagged

    writer = UsageWriter(db_path)
    writer.start()
    writer.record(VirtualKeyUsageEvent(virtual_key_id=key_a.id, tokens=10))
    writer.record(VirtualKeyUsageEvent(virtual_key_id=key_b.id, tokens=20))
    writer.record(VirtualKeyUsageEvent(virtual_key_id=key_c.id, tokens=5))
    await writer.stop()

    rollup = {row["project_tag"]: row for row in await store.usage_by_project_tag()}

    assert rollup["geologix"]["virtual_keys"] == 2
    assert rollup["geologix"]["requests"] == 2
    assert rollup["geologix"]["tokens"] == 30
    assert rollup["(untagged)"]["virtual_keys"] == 1
    assert rollup["(untagged)"]["tokens"] == 5


@pytest.mark.asyncio
async def test_usage_by_project_tag_includes_keys_with_zero_usage(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = VirtualKeyStore(db_path)
    await store.create_key(label="unused", owner=None, rate_limit_per_min=60, project_tag="dormant-project")

    rollup = {row["project_tag"]: row for row in await store.usage_by_project_tag()}

    assert rollup["dormant-project"]["requests"] == 0
    assert rollup["dormant-project"]["tokens"] == 0


@pytest.mark.asyncio
async def test_usage_by_project_tag_merges_literal_untagged_string_with_actual_nulls(tmp_path):
    # Regression: GROUP BY project_tag (the bare alias) resolves in SQLite to
    # the raw vk.project_tag column, not the COALESCE expression — a key
    # explicitly tagged with the literal string "(untagged)" would then land
    # in its own group, separate from actually-untagged (NULL) keys, even
    # though both display as "(untagged)". Must GROUP BY the COALESCE
    # expression itself so both collapse into one row.
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)
    store = VirtualKeyStore(db_path)
    await store.create_key(label="actually untagged", owner=None, rate_limit_per_min=60)
    await store.create_key(label="literally tagged '(untagged)'", owner=None, rate_limit_per_min=60, project_tag="(untagged)")

    rollup = await store.usage_by_project_tag()

    untagged_rows = [row for row in rollup if row["project_tag"] == "(untagged)"]
    assert len(untagged_rows) == 1
    assert untagged_rows[0]["virtual_keys"] == 2
