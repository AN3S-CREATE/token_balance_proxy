import os
import stat
from pathlib import Path

from cryptography.fernet import Fernet

from tokenbalancer.logging import get_logger

logger = get_logger(__name__)


def load_or_create_fernet(explicit_key: str | None, key_file_path: str) -> Fernet:
    """Resolve the Fernet key used to encrypt backend_keys.api_key at rest.

    This is the one secret that actually matters in this project (see
    docs/ARCHITECTURE.md): anyone who has both the SQLite file and this key
    can recover every stored backend API key, so it must never live next to
    a public repo or an unencrypted backup of the database alone.

    Precedence: TOKENBALANCER_ENCRYPTION_KEY env var, then a key file
    persisted next to the database from a previous run, then generate one
    now and persist it (0600 permissions) so restarts don't lose access to
    already-encrypted rows.
    """
    if explicit_key:
        return Fernet(explicit_key.encode())

    path = Path(key_file_path)
    if path.exists():
        return Fernet(path.read_bytes())

    key = Fernet.generate_key()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(key)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    logger.warning(
        "encryption_key_generated",
        path=key_file_path,
        note="no TOKENBALANCER_ENCRYPTION_KEY set — generated and persisted a new one; "
        "back this file up alongside the database, losing it makes stored backend keys unrecoverable",
    )
    return Fernet(key)
