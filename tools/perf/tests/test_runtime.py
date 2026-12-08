#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ASPerf 运行时治理单测:设备常量探测、pid 校验、轮询节流、缓存与保留策略。

无需真机/adb:所有 adb 调用均以桩函数替换。
运行: bash tools/perf/run_tests.sh
"""
import os
import shutil
import sys
import tempfile
import time
import unittest
from collections import OrderedDict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server as S  # noqa: E402


class _FakeSession:
    """只带治理相关字段的最小会话替身,避免真的起采集线程。"""

    def __init__(self, sid, status="stopped", touch=None, interval=1, cost=0):
        self.id = sid
        self.status = status
        self.interval = interval
        self.last_cost_ms = cost
        self._last_touch = touch if touch is not None else time.time()

    next_poll_ms = S.Session.next_poll_ms
    touch = S.Session.touch


class TestDeviceConstants(unittest.TestCase):
    def setUp(self):
        S._DEV_CONST_CACHE.clear()
        self._orig = S.adb_shell

    def tearDown(self):
        S.adb_shell = self._orig
        S._DEV_CONST_CACHE.clear()

    def _stub(self, out):
        S.adb_shell = lambda *a, **k: out

    def test_16kb_page_and_250hz(self):
        self._stub("16384\n|\n250\n")
        self.assertEqual(S.device_constants("devA"), (16, 250.0))

    def test_default_4kb_100hz(self):
        self._stub("4096|100")
        self.assertEqual(S.device_constants("devB"), (4, 100.0))

    def test_garbage_falls_back(self):
        self._stub("getconf: unknown|oops")
        self.assertEqual(S.device_constants("devC"), (S.PAGE_KB, S.USER_HZ))

    def test_out_of_range_rejected(self):
        self._stub("1536|999999")     # 页非 1024 整数倍;HZ 超上限
        self.assertEqual(S.device_constants("devD"), (S.PAGE_KB, S.USER_HZ))

    def test_empty_output_falls_back(self):
        self._stub("")
        self.assertEqual(S.device_constants("devE"), (S.PAGE_KB, S.USER_HZ))

    def test_cached_per_serial(self):
        calls = []

        def stub(serial, *a, **k):
            calls.append(serial)
            return "8192|300"

        S.adb_shell = stub
        S.device_constants("devF")
        S.device_constants("devF")
        self.assertEqual(calls, ["devF"])
        self.assertEqual(S.device_constants("devF"), (8, 300.0))


class TestPidSanitize(unittest.TestCase):
    def test_injection_dropped(self):
        cmd = S.build_proc_cmd(["123; rm -rf /", "$(id)", "abc", None])
        self.assertEqual(cmd, "")

    def test_non_positive_dropped(self):
        self.assertEqual(S.build_proc_cmd([0, -1, "-5"]), "")

    def test_valid_pid_kept(self):
        cmd = S.build_proc_cmd(["1234", 5678], with_fd=False, with_status=False)
        self.assertIn("/proc/1234/stat", cmd)
        self.assertIn("/proc/5678/stat", cmd)

    def test_mixed_keeps_only_valid(self):
        cmd = S.build_proc_cmd(["12", "x; echo hi", "0", "34"], with_fd=False, with_status=False)
        self.assertIn("===P:12===", cmd)
        self.assertIn("===P:34===", cmd)
        self.assertNotIn("echo hi", cmd)


class TestNextPollMs(unittest.TestCase):
    def test_follows_interval(self):
        s = _FakeSession("a", interval=2, cost=100)
        self.assertEqual(s.next_poll_ms(), 1600)

    def test_slow_collection_raises_interval(self):
        s = _FakeSession("a", interval=1, cost=3000)
        self.assertEqual(s.next_poll_ms(), 3300)

    def test_lower_bound(self):
        s = _FakeSession("a", interval=1, cost=0)
        self.assertGreaterEqual(s.next_poll_ms(), 500)

    def test_upper_bound(self):
        s = _FakeSession("a", interval=60, cost=99999)
        self.assertEqual(s.next_poll_ms(), 10000)


class TestLruByteCap(unittest.TestCase):
    def test_count_cap(self):
        c = OrderedDict()
        for i in range(10):
            S._lru_put(c, i, ("t", i, 10), 3)
        self.assertEqual(len(c), 3)
        self.assertEqual(list(c), [7, 8, 9])

    def test_byte_cap_evicts_oldest(self):
        c = OrderedDict()
        for i in range(5):
            S._lru_put(c, i, ("t", i, 100), 100, byte_cap=250)
        self.assertEqual(list(c), [3, 4])   # 总量 200 <= 250

    def test_single_oversize_entry_kept(self):
        c = OrderedDict()
        S._lru_put(c, "big", ("t", 1, 10 ** 9), 10, byte_cap=1024)
        self.assertEqual(list(c), ["big"])  # 至少保留一份,避免永远读不到

    def test_overwrite_does_not_leak_budget(self):
        c = OrderedDict()
        S._lru_put(c, "k", ("t", 1, 100), 10, byte_cap=250)
        S._lru_put(c, "k", ("t", 2, 100), 10, byte_cap=250)
        S._lru_put(c, "j", ("t", 3, 100), 10, byte_cap=250)
        self.assertEqual(len(c), 2)


class TestEvictIdleSessions(unittest.TestCase):
    def setUp(self):
        self._saved = dict(S.SESSIONS)
        S.SESSIONS.clear()

    def tearDown(self):
        S.SESSIONS.clear()
        S.SESSIONS.update(self._saved)

    def test_running_never_evicted(self):
        old = time.time() - 10 * S.SESSION_IDLE_TTL
        S.SESSIONS["run"] = _FakeSession("run", status="running", touch=old)
        S.evict_idle_sessions()
        self.assertIn("run", S.SESSIONS)

    def test_idle_stopped_evicted(self):
        old = time.time() - S.SESSION_IDLE_TTL - 10
        S.SESSIONS["idle"] = _FakeSession("idle", touch=old)
        S.SESSIONS["fresh"] = _FakeSession("fresh")
        S.evict_idle_sessions()
        self.assertNotIn("idle", S.SESSIONS)
        self.assertIn("fresh", S.SESSIONS)

    def test_mem_cap_keeps_most_recent(self):
        now = time.time()
        for i in range(S.MAX_SESSIONS_MEM + 3):
            S.SESSIONS[str(i)] = _FakeSession(str(i), touch=now - 100 + i)
        S.evict_idle_sessions()
        self.assertEqual(len(S.SESSIONS), S.MAX_SESSIONS_MEM)
        self.assertIn(str(S.MAX_SESSIONS_MEM + 2), S.SESSIONS)


class TestPruneArchives(unittest.TestCase):
    def setUp(self):
        self._dir = S.DATA_DIR
        self._tmp = tempfile.mkdtemp(prefix="asperf_test_")
        S.DATA_DIR = self._tmp
        self._saved = dict(S.SESSIONS)
        S.SESSIONS.clear()
        S.invalidate_session_cache("x")

    def tearDown(self):
        S.DATA_DIR = self._dir
        S.SESSIONS.clear()
        S.SESSIONS.update(self._saved)
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _mk(self, name, age_days=0, size=16):
        p = os.path.join(self._tmp, name)
        with open(p, "w") as f:
            f.write("x" * size)
        t = time.time() - age_days * 86400
        os.utime(p, (t, t))
        return p

    def test_expired_removed(self):
        self._mk("old.json", age_days=S.DATA_KEEP_DAYS + 5)
        self._mk("new.json", age_days=0)
        removed = S.prune_archives()
        self.assertEqual(removed, ["old.json"])
        self.assertTrue(os.path.exists(os.path.join(self._tmp, "new.json")))

    def test_live_session_protected(self):
        self._mk("live.json", age_days=S.DATA_KEEP_DAYS + 50)
        S.SESSIONS["live"] = _FakeSession("live", status="running")
        self.assertEqual(S.prune_archives(), [])

    def test_count_cap_removes_oldest(self):
        orig = S.DATA_KEEP_MAX
        try:
            S.DATA_KEEP_MAX = 2
            for i in range(5):
                self._mk("s%d.json" % i, age_days=5 - i)
            S.prune_archives()
            left = sorted(f for f in os.listdir(self._tmp) if f.endswith(".json"))
            self.assertEqual(left, ["s3.json", "s4.json"])
        finally:
            S.DATA_KEEP_MAX = orig

    def test_data_usage(self):
        self._mk("a.json", size=100)
        self._mk("b.json", size=50)
        u = S.data_usage()
        self.assertEqual(u["count"], 2)
        self.assertEqual(u["bytes"], 150)


class TestThresholdLabels(unittest.TestCase):
    def test_labels_cover_all_thresholds(self):
        self.assertEqual(set(S.THRESHOLD_LABELS), set(S.DEFAULT_THRESHOLDS))


if __name__ == "__main__":
    unittest.main()