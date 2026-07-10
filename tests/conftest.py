import os
import tempfile

import pytest
from cryptography.fernet import Fernet

_tmp_dir = tempfile.mkdtemp(prefix="tokenbalancer-test-")
os.environ.setdefault("TOKENBALANCER_DB_PATH", os.path.join(_tmp_dir, "test.db"))
os.environ.setdefault("TOKENBALANCER_ADMIN_MASTER_KEY", "test-admin-key")
os.environ.setdefault("TOKENBALANCER_ENCRYPTION_KEY", Fernet.generate_key().decode())


@pytest.fixture
def fernet():
    """A fresh Fernet instance for tests that construct KeyStore directly
    (not through the app's lifespan, which resolves its own via encryption.py)."""
    return Fernet(Fernet.generate_key())
