import os
import tempfile

_tmp_dir = tempfile.mkdtemp(prefix="tokenbalancer-test-")
os.environ.setdefault("TOKENBALANCER_DB_PATH", os.path.join(_tmp_dir, "test.db"))
os.environ.setdefault("TOKENBALANCER_ADMIN_MASTER_KEY", "test-admin-key")
