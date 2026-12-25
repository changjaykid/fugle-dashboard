"""A single-flight process lock, so two runs of the same job cannot overlap."""
from __future__ import annotations

import fcntl
from contextlib import contextmanager
from pathlib import Path


class LockBusyError(RuntimeError):
    """Raised when another process already holds the lock. Callers should
    treat this as 'skip this run, don't queue/retry indefinitely' for a
    quote-sync context -- stacking up blocked cron ticks waiting on a lock
    is worse than one tick cleanly skipping with a clear log line."""


@contextmanager
def single_flight_lock(lock_path: Path, *, blocking: bool = False):
    """POSIX advisory file lock (fcntl.flock) so only one process at a time
    can be inside the `with` block. Non-blocking by default: if another
    process already holds the lock, raises LockBusyError immediately rather
    than waiting (a cron-triggered sync-quotes run that can't get the lock
    should skip this tick cleanly, not pile up waiting processes each
    burning their own timeout against a rate-limited API).

    This is a real OS-level lock (works across separate `python3 -m
    stock_radar.cli` process invocations, not just threads within one
    process), released automatically on process exit even if the process
    is killed -- flock locks are held by the file descriptor/process, not
    by any application-level bookkeeping that could be left in a stuck
    state after a crash.
    """
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, 'a+')
    try:
        flags = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            fcntl.flock(fh.fileno(), flags)
        except OSError as exc:
            raise LockBusyError(f'another process already holds {lock_path}') from exc
        yield
    finally:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()
