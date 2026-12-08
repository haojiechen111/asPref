#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ASPerf 解析层单测(纯标准库 unittest,无需真机/adb)。

运行: python3 -m unittest discover -s tools/perf/tests -v
或:   bash tools/perf/run_tests.sh
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server as S  # noqa: E402


TOP_WITH_HDR = """Tasks: 512 total,   1 running
Mem:  7800000K total,  1200000K free
  PID USER     PR  NI VIRT  RES  SHR S[%CPU] %MEM     TIME+ ARGS
 1234 u0_a1    10 -10 4.2G 210M  90M S  12.5   2.7   1:02.34 com.foo.bar
  567 root     20   0    0    0    0 R   3.0   0.0   0:00.10 [kworker/0:1]
  890 system   20   0 2.1G  80M  40M S   0.5   1.0   0:12.00 /system/bin/servicemanager
"""

TOP_NO_HDR = """1234 u0_a1 12.5 210M S com.foo.bar -x -y
567 root 3.0 0 R [kworker/0:1]
"""


class TestProcName(unittest.TestCase):
    def test_kernel_thread_keeps_brackets(self):
        self.assertEqual(S.normalize_proc_name("[kworker/0:1-events]"), "[kworker/0:1-events]")

    def test_absolute_path_basename(self):
        self.assertEqual(S.normalize_proc_name("/system/bin/servicemanager"), "servicemanager")

    def test_cmdline_first_token(self):
        self.assertEqual(S.normalize_proc_name("com.foo.bar -x -y"), "com.foo.bar")
        self.assertEqual(S.normalize_proc_name("sh -c top -b -n 1"), "sh")

    def test_empty(self):
        self.assertEqual(S.normalize_proc_name(""), "?")
        self.assertEqual(S.normalize_proc_name(None), "?")
        self.assertEqual(S.normalize_proc_name("   "), "?")


class TestParseTop(unittest.TestCase):
    def test_with_header(self):
        procs = S.parse_top(TOP_WITH_HDR)
        self.assertEqual([p["pid"] for p in procs], [1234, 567, 890])
        a = procs[0]
        self.assertEqual(a["name"], "com.foo.bar")
        self.assertAlmostEqual(a["cpu"], 12.5)
        self.assertEqual(a["rss_kb"], 210 * 1024)
        self.assertEqual(a["state"], "S")
        # cmdline 保留原文(截断 200)
        self.assertTrue(a["cmdline"].startswith("com.foo.bar"))

    def test_without_header(self):
        procs = S.parse_top(TOP_NO_HDR)
        self.assertEqual(len(procs), 2)
        self.assertEqual(procs[0]["name"], "com.foo.bar")
        self.assertEqual(procs[0]["rss_kb"], 210 * 1024)
        self.assertEqual(procs[1]["name"], "[kworker/0:1]")

    def test_garbage_lines_ignored(self):
        self.assertEqual(S.parse_top(""), [])
        self.assertEqual(S.parse_top("no digits here\nrandom text\n"), [])

    def test_bad_cpu_skipped(self):
        txt = "  PID %CPU ARGS\n 1234 abc com.x\n"
        self.assertEqual(S.parse_top(txt), [])


class TestSizeKb(unittest.TestCase):
    def test_units(self):
        self.assertEqual(S.parse_size_kb("1024"), 1024)
        self.assertEqual(S.parse_size_kb("512k"), 512)
        self.assertEqual(S.parse_size_kb("210M"), 210 * 1024)
        self.assertEqual(S.parse_size_kb("1.5G"), int(1.5 * 1024 * 1024))

    def test_invalid(self):
        self.assertEqual(S.parse_size_kb("abc"), 0)
        self.assertEqual(S.parse_size_kb(""), 0)


class TestProcStat(unittest.TestCase):
    TEXT = ("cpu  100 10 50 800 20 5 5 10\n"
            "cpu0 50 5 25 400 10 2 3 5\n"
            "cpu1 50 5 25 400 10 3 2 5\n"
            "intr 12345\nctxt 999\n")

    def test_total_and_cores(self):
        total, cores = S.parse_proc_stat(self.TEXT)
        self.assertEqual(total["user"], 100)
        self.assertEqual(total["idle"], 800)
        self.assertEqual(len(cores), 2)

    def test_short_line_padded(self):
        total, _ = S.parse_proc_stat("cpu 1 2 3 4\n")
        self.assertEqual(total["steal"], 0)

    def test_delta(self):
        prev = dict(user=0, nice=0, sys=0, idle=0, iowait=0, irq=0, sirq=0, steal=0)
        cur = dict(prev, user=50, sys=25, idle=25)
        d = S.cpu_delta_pct(prev, cur)
        self.assertAlmostEqual(d["total"], 75.0)
        self.assertAlmostEqual(d["user"], 50.0)
        self.assertAlmostEqual(d["sys"], 25.0)

    def test_delta_none_when_no_progress(self):
        same = dict(user=1, nice=0, sys=0, idle=1, iowait=0, irq=0, sirq=0, steal=0)
        self.assertIsNone(S.cpu_delta_pct(same, dict(same)))
        self.assertIsNone(S.cpu_delta_pct(None, same))

    def test_counter_reset_clamped(self):
        # 计数器回退(重启/热插拔核)时按 0 处理,不得出现负值或异常
        prev = dict(user=100, nice=0, sys=50, idle=100, iowait=0, irq=0, sirq=0, steal=0)
        cur = dict(user=10, nice=0, sys=60, idle=20, iowait=0, irq=0, sirq=0, steal=0)
        d = S.cpu_delta_pct(prev, cur)
        self.assertIsNotNone(d)
        for v in d.values():
            self.assertGreaterEqual(v, 0.0)
        self.assertAlmostEqual(d["sys"], 100.0)   # 仅 sys 有正增量

    def test_all_counters_regress_returns_none(self):
        prev = dict(user=100, nice=0, sys=0, idle=100, iowait=0, irq=0, sirq=0, steal=0)
        cur = dict(user=10, nice=0, sys=0, idle=20, iowait=0, irq=0, sirq=0, steal=0)
        self.assertIsNone(S.cpu_delta_pct(prev, cur))


class TestMeminfoPsi(unittest.TestCase):
    def test_meminfo_whitelist(self):
        txt = ("MemTotal:       7800000 kB\nMemFree:  120000 kB\n"
               "MemAvailable:  3000000 kB\nSlab:  99999 kB\nBogus: notnum kB\n")
        m = S.parse_meminfo(txt)
        self.assertEqual(m["MemTotal"], 7800000)
        self.assertEqual(m["MemAvailable"], 3000000)
        self.assertNotIn("Slab", m)
        self.assertNotIn("Bogus", m)

    def test_psi(self):
        psi = S.parse_psi({
            "cpu": "some avg10=1.25 avg60=0.50 avg300=0.10 total=123\n",
            "io": "some avg10=2.00 avg60=1.00 avg300=0.50 total=1\n"
                  "full avg10=0.75 avg60=0.30 avg300=0.10 total=1\n",
        })
        self.assertAlmostEqual(psi["cpu_some_avg10"], 1.25)
        self.assertAlmostEqual(psi["io_full_avg10"], 0.75)
        self.assertNotIn("cpu_full_avg10", psi)


class TestGfxThermal(unittest.TestCase):
    GFX = """Applications Graphics Acceleration Info:
Total frames rendered: 1000
Janky frames: 120 (12.00%)
50th percentile: 6ms
90th percentile: 15ms
95th percentile: 22ms
99th percentile: 48ms
Number Missed Vsync: 30
Number High input latency: 5
Number Slow UI thread: 40
Number Slow issue draw commands: 12
"""

    def test_gfxinfo(self):
        g = S.parse_gfxinfo(self.GFX)
        self.assertEqual(g["total_frames"], 1000)
        self.assertEqual(g["janky_frames"], 120)
        self.assertAlmostEqual(g["janky_pct"], 12.0)
        self.assertEqual(g["p95_ms"], 22)
        self.assertEqual(g["missed_vsync"], 30)
        self.assertEqual(g["slow_draw"], 12)

    def test_gfxinfo_absent(self):
        self.assertIsNone(S.parse_gfxinfo("No process found."))

    def test_thermal_millicelsius_and_filter(self):
        zones = S.parse_thermal("cpu-0-0|45000\nbattery|31.5\nbad|x\nfake|999999999\nzero|-50000\n")
        by = {z["name"]: z["temp"] for z in zones}
        self.assertAlmostEqual(by["cpu-0-0"], 45.0)
        self.assertAlmostEqual(by["battery"], 31.5)
        self.assertNotIn("bad", by)
        self.assertNotIn("fake", by)     # 归一化后仍越界 -> 丢弃
        self.assertNotIn("zero", by)     # -50°C 越界 -> 丢弃


def _stat_line(pid=1234, comm="com.foo.bar", utime=100, stime=50, threads=42,
               minflt=1000, majflt=7, rss_pages=51200, starttime=98765):
    """构造合法的 /proc/<pid>/stat(comm 之后共 50 个字段)。"""
    # comm 之后为第 3~52 字段(共 50 个);此处按真实 /proc/<pid>/stat 顺序排列
    # 注意:第 8 字段是 cminflt、第 10 字段是 cmajflt,不能漏,否则整体错位一格
    f = ["S", 1, 1, 0, -1, 4194560,        # 3-8: state ppid pgrp session tty_nr tpgid
         0,                                # 9: flags
         minflt, 0, majflt, 0,             # 10-13: minflt cminflt majflt cmajflt
         utime, stime, 0, 0,               # 14-17: utime stime cutime cstime
         20, 0, threads, 0,                # 18-21: priority nice num_threads itrealvalue
         starttime, 200000, rss_pages]     # 22-24: starttime vsize rss
    f += [0] * (50 - len(f))              # 补齐到第 52 字段
    assert len(f) == 50, len(f)
    return "%d (%s) %s" % (pid, comm, " ".join(str(x) for x in f))


class TestProcDetail(unittest.TestCase):
    def test_merged_stat_io_auto_switch(self):
        txt = ("===P:1234===\n" + _stat_line() + "\n"
               "rchar: 111\nwchar: 222\nsyscr: 3\nsyscw: 4\n"
               "read_bytes: 4096\nwrite_bytes: 8192\ncancelled_write_bytes: 0\n")
        rec = S.parse_proc_detail(txt)[1234]
        self.assertEqual(rec["utime"], 100)
        self.assertEqual(rec["stime"], 50)
        self.assertEqual(rec["threads"], 42)
        self.assertEqual(rec["minflt"], 1000)
        self.assertEqual(rec["majflt"], 7)
        self.assertEqual(rec["rss_pages"], 51200)
        self.assertEqual(rec["starttime"], 98765)
        self.assertEqual(rec["read_bytes"], 4096)
        self.assertEqual(rec["write_bytes"], 8192)

    def test_comm_with_spaces_and_parens(self):
        txt = "===P:7===\n" + _stat_line(pid=7, comm="a b (c)") + "\n"
        rec = S.parse_proc_detail(txt)[7]
        self.assertEqual(rec["utime"], 100)

    def test_explicit_sections_status_fd(self):
        txt = ("===P:9===\n" + _stat_line(pid=9) + "\n--IO--\nread_bytes: 10\n"
               "--ST--\nVmRSS:\t  204800 kB\nVmSwap:\t 1024 kB\nThreads:\t42\nFDSize:\t256\n"
               "--FD--\n137\n")
        rec = S.parse_proc_detail(txt)[9]
        self.assertEqual(rec["vm_rss_kb"], 204800)
        self.assertEqual(rec["vm_swap_kb"], 1024)
        self.assertEqual(rec["fd_size"], 256)
        self.assertEqual(rec["fd_count"], 137)

    def test_multiple_pids_and_truncated_stat(self):
        txt = ("===P:1===\n1 (a) S 1 2\n"      # 字段不足 -> 不崩、不写字段
               "===P:2===\n" + _stat_line(pid=2) + "\n")
        out = S.parse_proc_detail(txt)
        self.assertIn(1, out)
        self.assertNotIn("utime", out[1])
        self.assertEqual(out[2]["utime"], 100)


class TestDumpsysMeminfo(unittest.TestCase):
    TEXT = """Applications Memory Usage (in Kilobytes):
Uptime: 1 Realtime: 2

                   Pss  Private  Private  SwapPss ...
                 Total    Dirty    Clean    Dirty
  Native Heap    50000    49000        0        0
  Dalvik Heap    20000    19000        0        0
    .so mmap     10000      500     8000        0
    .art mmap     5000     1000     3000        0
   EGL mtrack     8000     8000        0        0
    GL mtrack     2000     2000        0        0
      Unknown     1000      900        0        0
        TOTAL PSS:   120000            TOTAL RSS:   200000      TOTAL SWAP (KB):     3000
"""

    def test_totals_and_buckets(self):
        m = S.parse_dumpsys_meminfo(self.TEXT)
        self.assertEqual(m["total_pss_kb"], 120000)
        self.assertEqual(m["total_rss_kb"], 200000)
        self.assertEqual(m["total_swap_kb"], 3000)
        self.assertEqual(m["java_heap_kb"], 20000 + 5000)
        self.assertEqual(m["native_heap_kb"], 50000)
        self.assertEqual(m["graphics_kb"], 8000 + 2000)
        self.assertEqual(m["code_kb"], 10000)

    def test_legacy_total_row(self):
        m = S.parse_dumpsys_meminfo("Applications Memory Usage\n  TOTAL   99999   1 2 3\n")
        self.assertEqual(m["total_pss_kb"], 99999)

    def test_absent(self):
        self.assertIsNone(S.parse_dumpsys_meminfo(""))
        self.assertIsNone(S.parse_dumpsys_meminfo("No process found."))


class TestBuildProcCmd(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(S.build_proc_cmd([]), "")

    def test_contains_pid_and_toggles(self):
        cmd = S.build_proc_cmd([1234], with_fd=True, with_status=True)
        self.assertIn("===P:1234===", cmd)
        self.assertIn("/proc/1234/stat", cmd)
        self.assertIn("--FD--", cmd)
        self.assertIn("--ST--", cmd)
        lean = S.build_proc_cmd([1234], with_fd=False, with_status=False)
        self.assertNotIn("--FD--", lean)
        self.assertNotIn("--ST--", lean)


if __name__ == "__main__":
    unittest.main(verbosity=2)