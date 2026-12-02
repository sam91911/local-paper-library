"""On-disk cache of immutable project repositories shared by server workers."""

import hashlib
import os
import re
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from . import database

try:
    import fcntl
except ImportError:
    fcntl = None

MAX_ENTRIES = 8
ENTRY = re.compile(r"[0-9]+-[0-9a-f]{64}")


def directory(target):
    configured = os.environ.get("PAPER_PROJECT_CACHE_DIR")
    if configured:
        return Path(configured)
    if isinstance(target, database.PostgreSQL):
        return target.pdf_dir.parent / (target.pdf_dir.name + ".project-cache")
    path = Path(target).absolute()
    return path.with_name(path.name + ".project-cache")


def for_connection(db):
    if isinstance(db, database.PostgreSQLConnection):
        return directory(db.target)
    filename = db.execute("PRAGMA database_list").fetchone()[2]
    return directory(filename) if filename else None


def key(project_id, pack):
    return f"{project_id}-{hashlib.sha256(pack).hexdigest()}"


@contextmanager
def locked(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def entries(root):
    return [entry for entry in root.iterdir() if ENTRY.fullmatch(entry.name) and entry.is_dir()]


def remove_idle(entry):
    try:
        with (entry / ".lease").open("rb") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            shutil.rmtree(entry)
    except BlockingIOError:
        return False
    return True


def retire(entry):
    (entry / ".retired").touch()
    remove_idle(entry)


def invalidate(target, project_id, pack=None):
    """Clean up after a committed push or deletion without interrupting readers."""
    if fcntl is None:
        return
    root = directory(target)
    current = key(project_id, pack) if pack is not None else None
    try:
        if root.is_dir():
            with locked(root):
                for entry in entries(root):
                    if entry.name.startswith(f"{project_id}-") and entry.name != current:
                        retire(entry)
    except OSError:
        # Derived data must not affect the outcome of a committed write.
        pass


@contextmanager
def checkout(root, project_id, pack, build):
    """Lease a repository directory or yield None to use a temporary checkout."""
    if root is None or fcntl is None:
        yield None
        return
    entry = root / key(project_id, pack)
    lease = None
    try:
        with locked(root):
            if not entry.is_dir():
                candidates = sorted(entries(root), key=lambda path: path.stat().st_mtime_ns)
                remaining = len(candidates)
                for candidate in candidates:
                    if remaining < MAX_ENTRIES:
                        break
                    if remove_idle(candidate):
                        remaining -= 1
                if remaining < MAX_ENTRIES:
                    with TemporaryDirectory(prefix=".build-", dir=root) as staging:
                        ready = Path(staging) / "ready"
                        ready.mkdir(mode=0o700)
                        build(ready)
                        (ready / ".lease").touch()
                        ready.rename(entry)
            if entry.is_dir() and not (entry / ".retired").exists():
                entry.touch()
                lease = (entry / ".lease").open("rb")
                fcntl.flock(lease, fcntl.LOCK_SH)
    except (OSError, subprocess.CalledProcessError):
        if lease is not None:
            lease.close()
            lease = None

    try:
        yield entry if lease is not None else None
    finally:
        if lease is not None:
            lease.close()
            try:
                if (entry / ".retired").exists():
                    with locked(root):
                        if (entry / ".retired").exists():
                            remove_idle(entry)
            except OSError:
                pass
