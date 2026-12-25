"""Unit tests for stock_radar.runtime — single-flight lock, no network."""
import sys
import time
import tempfile
import shutil
import multiprocessing
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import unittest
from stock_radar.runtime import single_flight_lock, LockBusyError


def _lock_worker(lock_path, results, idx):
    """Module-level (not a nested closure) so it is picklable for
    multiprocessing's spawn start method (default on macOS/Python 3.8+)."""
    try:
        with single_flight_lock(lock_path):
            time.sleep(0.2)
            results[idx] = 'acquired'
    except LockBusyError:
        results[idx] = 'busy'


class TestSingleFlightLock(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='radar-lock-test-')
        self.lock_path = Path(self.tmpdir) / 'test.lock'

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_lock_can_be_acquired_and_released(self):
        with single_flight_lock(self.lock_path):
            pass  # should not raise
        with single_flight_lock(self.lock_path):
            pass  # released cleanly, reacquirable

    def test_nested_non_blocking_acquire_in_same_process_raises(self):
        """flock is per-fd, not per-process, but opening the file again
        with a fresh fd while the first fd's lock is held must still be
        seen as busy by the OS -- this is exactly the scenario of two
        separate `python3 -m stock_radar.cli` invocations racing."""
        with single_flight_lock(self.lock_path):
            with self.assertRaises(LockBusyError):
                with single_flight_lock(self.lock_path):
                    pass

    def test_lock_released_after_block_allows_reacquire(self):
        with single_flight_lock(self.lock_path):
            pass
        # must not raise -- lock was released when the first `with` exited
        with single_flight_lock(self.lock_path):
            pass

    def test_lock_released_even_if_block_raises(self):
        class Boom(Exception):
            pass
        with self.assertRaises(Boom):
            with single_flight_lock(self.lock_path):
                raise Boom()
        # lock must still be released despite the exception
        with single_flight_lock(self.lock_path):
            pass

    def test_concurrent_processes_only_one_holds_lock_at_a_time(self):
        """Real cross-process test using multiprocessing (separate OS
        processes, not just threads) -- proves this is a real OS-level
        lock, not an in-process-only mutex that a second CLI invocation
        could bypass."""
        manager = multiprocessing.Manager()
        results = manager.dict()
        p1 = multiprocessing.Process(target=_lock_worker, args=(self.lock_path, results, 0))
        p2 = multiprocessing.Process(target=_lock_worker, args=(self.lock_path, results, 1))
        p1.start()
        time.sleep(0.05)  # ensure p1 grabs the lock first
        p2.start()
        p1.join(timeout=5)
        p2.join(timeout=5)
        values = sorted(results.values())
        self.assertEqual(values, ['acquired', 'busy'])


if __name__ == '__main__':
    unittest.main()
