#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ASPerf - Android 性能采集与分析本地服务(纯标准库,零依赖)。

功能对齐并增强 JDPerf:
  * adb top 周期采样 -> CPU/内存/线程/FD/IO 进程级指标
  * /proc/stat 整机 CPU、/proc/meminfo 整机内存、thermal 温度、PSI 压力
  * dumpsys gfxinfo 目标应用帧率/卡顿(Jank)统计
  * 会话归档(JSON)、双次采集对比、一键 HTML 报告导出
启动: python3 tools/perf/server.py [--port 8765] [--open-browser]
"""
import argparse
import errno
import glob
import gzip
import html as _htmlmod
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from urllib.request import urlopen

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"

# Windows 控制台默认 GBK,中文输出会乱码/报错;统一切到 UTF-8(Python 3.7+)
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE_DIR, "web")
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)


def _adb_candidates():
    """按平台给出 adb 常见安装位置(环境变量 ADB / ANDROID_HOME / ANDROID_SDK_ROOT 优先)。"""
    exe = "adb.exe" if IS_WIN else "adb"
    home = os.path.expanduser("~")
    roots = []
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        v = os.environ.get(env)
        if v:
            roots.append(v)
    if IS_WIN:
        roots += [
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk"),
            os.path.join(os.environ.get("PROGRAMFILES", ""), "Android", "android-sdk"),
            os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Android", "android-sdk"),
            "C:\\Android\\sdk", "C:\\platform-tools",
        ]
    elif IS_MAC:
        roots += [os.path.join(home, "Library", "Android", "sdk")]
    else:
        roots += [
            os.path.join(home, "Android", "Sdk"),
            os.path.join(home, "android-sdk"),
            "/usr/lib/android-sdk", "/opt/android-sdk",
        ]
    cands = [os.environ.get("ADB"), shutil.which("adb")]
    cands += [os.path.join(r, "platform-tools", exe) for r in roots if r]
    cands += [os.path.join(r, exe) for r in roots if r]
    if IS_WIN:
        cands += [os.path.join(home, "scoop", "shims", "adb.exe"),
                  "C:\\ProgramData\\chocolatey\\bin\\adb.exe"]
    elif IS_MAC:
        cands += ["/opt/homebrew/bin/adb", "/usr/local/bin/adb"]
        # scrcpy 自带 adb(目录名含版本号,用通配匹配)
        cands += sorted(glob.glob(os.path.join(home, "Applications", "scrcpy*", "adb")), reverse=True)
        cands += sorted(glob.glob("/Applications/scrcpy*/adb"), reverse=True)
    else:
        cands += ["/usr/bin/adb", "/usr/local/bin/adb", "/snap/bin/adb",
                  os.path.join(home, ".local", "bin", "adb")]
    return cands


def find_adb():
    for cand in _adb_candidates():
        if not cand:
            continue
        cand = os.path.expandvars(os.path.expanduser(cand))
        if os.path.isfile(cand) and (IS_WIN or os.access(cand, os.X_OK)):
            return cand
    return "adb.exe" if IS_WIN else "adb"


ADB = find_adb()


def _run(args, timeout):
    """跨平台执行外部命令:Windows 不弹黑窗,统一 UTF-8 解码并归一化换行。"""
    kw = {}
    if IS_WIN:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        kw["startupinfo"] = si
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                       timeout=timeout, **kw)
    text = p.stdout.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def adb_shell(serial, cmd, timeout=15):
    args = [ADB] + (["-s", serial] if serial else []) + ["shell", cmd]
    try:
        return _run(args, timeout)
    except Exception:
        return ""


def adb_devices():
    try:
        out = []
        for line in _run([ADB, "devices"], 10).splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                out.append(parts[0])
        return out
    except Exception:
        return []


# ---------------- 解析器 ----------------

TOP_HDR_RE = re.compile(r"^\s*PID\s")

# top 的 -o 字段在不同 Android/toybox 版本上支持度差异极大(例如部分华为 Android 10
# 机型不认 THR),因此按优先级准备多套列组合,启动时探测一次并缓存。
TOP_FIELD_VARIANTS = (
    "PID,%CPU,RES,THR,S,ARGS",
    "PID,%CPU,RES,S,ARGS",
    "PID,%CPU,RES,ARGS",
    "PID,%CPU,ARGS",
)
_TOP_CMD_CACHE = {}


def _top_cmd(serial):
    """探测本设备可用的 top 命令(带缓存),失败则回退到默认 top -b -n 1。"""
    if serial in _TOP_CMD_CACHE:
        return _TOP_CMD_CACHE[serial]
    chosen = "top -b -n 1"
    for fields in TOP_FIELD_VARIANTS:
        cmd = f"top -b -n 1 -q -m 5 -o {fields}"
        try:
            out = adb_shell(serial, cmd + " 2>/dev/null", timeout=12)
        except Exception:
            out = ""
        rows = [ln for ln in out.splitlines() if ln.split()[:1] and ln.split()[0].isdigit()]
        if rows and "bad -o" not in out:
            chosen = f"top -b -n 1 -o {fields}"
            break
    _TOP_CMD_CACHE[serial] = chosen
    return chosen


def normalize_proc_name(raw):
    """把 top ARGS/CMDLINE 归一化为稳定的进程名。

    - 内核线程 "[kworker/0:1]" 保留方括号形式
    - "/system/bin/servicemanager" → "servicemanager"
    - "com.foo.bar -x -y" / "sh -c top -b -n 1 ..." → 首 token
    避免把整条命令行当进程名,导致聚合表被一次性 shell 进程污染。
    """
    s = (raw or "").strip()
    if not s:
        return "?"
    if s.startswith("["):
        return s.split("]")[0] + "]" if "]" in s else s
    first = s.split()[0]
    if "/" in first:
        first = first.rsplit("/", 1)[-1]
    return first or "?"


def parse_top(text):
    """解析 toybox/busybox top -b -n 1 输出,返回进程列表。

    兼容两种形态:
    1) 有表头(默认 top / -o 指定列)→ 按表头列名定位
    2) 无表头(-q 静默模式或表头被裁剪)→ 按 "PID 数字 %CPU 内存 状态 名称" 启发式定位
    """
    procs = []
    idx = None
    for line in text.splitlines():
        if TOP_HDR_RE.match(line) and ("CPU" in line or "%CPU" in line):
            cols = line.replace("[", " ").replace("]", " ").split()
            idx = {}
            for i, c in enumerate(cols):
                cu = c.upper()
                if cu == "PID":
                    idx["pid"] = i
                elif cu in ("%CPU", "CPU%"):
                    idx["cpu"] = i
                elif cu in ("RES", "RSS"):
                    idx["res"] = i
                elif cu in ("THR", "THREADS", "#THR"):
                    idx["thr"] = i
                elif cu in ("S", "STAT", "STATE"):
                    idx["state"] = i
                elif cu in ("ARGS", "CMD", "COMMAND", "NAME", "CMDLINE", "COMM"):
                    idx["name"] = i
            if "name" in idx:
                # 名称列必须是最后一列,否则 split(None, n) 会把后续列并入名称
                idx["name"] = max(idx.values())
            continue
        if not line.strip() or not line.split()[0].isdigit():
            continue
        if idx is None:
            idx = _guess_top_idx(line)
            if idx is None:
                continue
        cols = line.split(None, idx["name"]) if "name" in idx else line.split()
        if len(cols) <= idx["cpu"] or not cols[idx["pid"]].isdigit():
            continue
        try:
            cpu = float(cols[idx["cpu"]].rstrip("%"))
        except ValueError:
            continue
        rss_kb = 0
        if "res" in idx and len(cols) > idx["res"]:
            rss_kb = parse_size_kb(cols[idx["res"]])
        thr = 0
        if "thr" in idx and len(cols) > idx["thr"] and cols[idx["thr"]].isdigit():
            thr = int(cols[idx["thr"]])
        raw_name = cols[idx["name"]] if "name" in idx and len(cols) > idx["name"] else "?"
        state = cols[idx["state"]] if "state" in idx and len(cols) > idx["state"] else ""
        procs.append({
            "pid": int(cols[idx["pid"]]), "cpu": cpu, "rss_kb": rss_kb,
            "threads": thr, "state": state,
            "name": normalize_proc_name(raw_name), "cmdline": raw_name.strip()[:200],
        })
    return procs


# 采样自身产生的短命进程(top / sh -c / cat /proc/stat …),必须剔除,
# 否则会污染 Top 榜、进程聚合表,并被误判为"疑似重启"。
_SELF_NAMES = {"top", "sh", "cat", "echo", "printf", "sleep", "dumpsys", "toybox", "busybox"}

# 天然短命的系统进程:PID 轮换属正常,不应判为"疑似重启"
_TRANSIENT_NAMES = {
    "dex2oat", "dexoptanalyzer", "profman", "oatdump", "idmap2", "installd",
    "bootanimation", "logcat", "cmd", "app_process", "app_process32", "app_process64",
    "sh", "top", "cat", "dumpsys", "toybox", "busybox", "linker", "linker64",
}


def _is_self_proc(p):
    name = (p.get("name") or "").strip()
    cmd = p.get("cmdline") or ""
    if "ASPERF_" in cmd or "===P:" in cmd:
        return True
    if name in _SELF_NAMES and ("top -b" in cmd or "-c " in cmd or "/proc/" in cmd):
        return True
    return name == "top"


def _parse_self_pids(text):
    """从 `ps -A -o PID,PPID,ARGS` 输出里解析 adbd 及其后代进程 PID。

    这些是采集链路自身(adbd / process-tracker / sh -c …),既不该出现在 Top 榜,
    也是判断 fd/io 权限的"对照组":它们与 shell 同上下文,/proc 一定可读。
    """
    tree = {}          # pid -> ppid(全量,用于向下展开)
    roots = set()      # adbd / process-tracker / 当前 shell
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("SELF:"):
            try:
                roots.add(int(line[5:].split(":")[0]))
            except (ValueError, IndexError):
                pass
            continue
        cols = line.split(None, 2)
        if len(cols) < 3 or not cols[0].isdigit() or not cols[1].isdigit():
            continue
        pid, ppid, args = int(cols[0]), int(cols[1]), cols[2]
        tree[pid] = ppid
        if "adbd" in args or "process-tracker" in args:
            roots.add(pid)
    out = set(roots)
    for _ in range(4):     # 逐层展开:adbd → sh -c → top/cat/grep …
        added = {p for p, pp in tree.items() if pp in out and p not in out}
        if not added:
            break
        out |= added
    return out


_SIZE_RE = re.compile(r"^[\d.]+[kKmMgGtT]?$")
_STATE_SET = set("RSDTtXZPIKWr")


def _guess_top_idx(line):
    """无表头时的列定位:PID(0) → 第一个浮点数为 %CPU → 其后内存列 → 单字母状态 → 名称。"""
    cols = line.split()
    if len(cols) < 3 or not cols[0].isdigit():
        return None
    cpu_i = None
    for i in range(1, min(len(cols), 8)):
        tok = cols[i].rstrip("%")
        if re.match(r"^\d+\.\d+$", tok) or (tok.isdigit() and i >= 1 and "." in "".join(cols[1:i + 1])):
            cpu_i = i
            break
    if cpu_i is None:
        return None
    idx = {"pid": 0, "cpu": cpu_i}
    j = cpu_i + 1
    if j < len(cols) and _SIZE_RE.match(cols[j]):
        idx["res"] = j
        j += 1
    if j < len(cols) and len(cols[j]) == 1 and cols[j] in _STATE_SET:
        idx["state"] = j
        j += 1
    if j >= len(cols):
        return None
    idx["name"] = j
    return idx


def parse_size_kb(s):
    m = re.match(r"^([\d.]+)([kKmMgGtT]?)$", s)
    if not m:
        return 0
    v = float(m.group(1))
    unit = m.group(2).lower()
    mult = {"": 1, "k": 1, "m": 1024, "g": 1024 * 1024, "t": 1024 * 1024 * 1024}
    return int(v * mult.get(unit, 1))


def parse_proc_stat(text):
    """整机与每核 CPU jiffies。"""
    total, cores = None, []
    for line in text.splitlines():
        if not line.startswith("cpu"):
            break
        parts = line.split()
        vals = [int(x) for x in parts[1:9]]
        while len(vals) < 8:
            vals.append(0)
        rec = {"user": vals[0], "nice": vals[1], "sys": vals[2], "idle": vals[3],
               "iowait": vals[4], "irq": vals[5], "sirq": vals[6], "steal": vals[7]}
        if parts[0] == "cpu":
            total = rec
        else:
            cores.append(rec)
    return total, cores


def cpu_delta_pct(prev, cur):
    if not prev or not cur:
        return None
    keys = ("user", "nice", "sys", "idle", "iowait", "irq", "sirq", "steal")
    d = {k: max(0, cur[k] - prev[k]) for k in keys}
    tot = sum(d.values())
    if tot <= 0:
        return None
    busy = tot - d["idle"] - d["iowait"]
    return {
        "total": round(busy * 100.0 / tot, 2),
        "user": round((d["user"] + d["nice"]) * 100.0 / tot, 2),
        "sys": round(d["sys"] * 100.0 / tot, 2),
        "iowait": round(d["iowait"] * 100.0 / tot, 2),
        "irq": round((d["irq"] + d["sirq"]) * 100.0 / tot, 2),
    }


MEM_KEYS = ("MemTotal", "MemFree", "MemAvailable", "Buffers", "Cached",
            "SwapTotal", "SwapFree", "Dirty", "Writeback", "AnonPages")


def parse_meminfo(text):
    out = {}
    for line in text.splitlines():
        m = re.match(r"^(\w+):\s+(\d+)\s*kB", line)
        if m and m.group(1) in MEM_KEYS:
            out[m.group(1)] = int(m.group(2))
    return out


def parse_psi(text_map):
    out = {}
    for res, text in text_map.items():
        for line in text.splitlines():
            parts = line.split()
            if not parts:
                continue
            kind = parts[0]  # some / full
            for kv in parts[1:]:
                if kv.startswith("avg10="):
                    try:
                        out[f"{res}_{kind}_avg10"] = float(kv[6:])
                    except ValueError:
                        pass
    return out


GFX_FRAME_RE = re.compile(r"Janky frames:\s*(\d+)\s*\(([\d.]+)%\)")
GFX_TOTAL_RE = re.compile(r"Total frames rendered:\s*(\d+)")
GFX_PCTL_RE = re.compile(r"(\d+)th percentile:\s*(\d+)ms")
GFX_MISS_VSYNC_RE = re.compile(r"Number Missed Vsync:\s*(\d+)")
GFX_HIGH_INPUT_RE = re.compile(r"Number High input latency:\s*(\d+)")
GFX_SLOW_UI_RE = re.compile(r"Number Slow UI thread:\s*(\d+)")
GFX_SLOW_DRAW_RE = re.compile(r"Number Slow issue draw commands:\s*(\d+)")


def parse_gfxinfo(text):
    if "Total frames rendered" not in text:
        return None
    out = {}
    m = GFX_TOTAL_RE.search(text)
    out["total_frames"] = int(m.group(1)) if m else 0
    m = GFX_FRAME_RE.search(text)
    if m:
        out["janky_frames"] = int(m.group(1))
        out["janky_pct"] = float(m.group(2))
    for m in GFX_PCTL_RE.finditer(text):
        out[f"p{m.group(1)}_ms"] = int(m.group(2))
    for key, rx in (("missed_vsync", GFX_MISS_VSYNC_RE), ("high_input_latency", GFX_HIGH_INPUT_RE),
                    ("slow_ui", GFX_SLOW_UI_RE), ("slow_draw", GFX_SLOW_DRAW_RE)):
        m = rx.search(text)
        if m:
            out[key] = int(m.group(1))
    return out


def parse_thermal(text):
    """输入 `for z in ...; do cat type temp; done` 拼接结果:type|temp 行。"""
    zones = []
    for line in text.splitlines():
        if "|" not in line:
            continue
        name, _, val = line.partition("|")
        try:
            t = float(val.strip())
        except ValueError:
            continue
        if t > 1000:
            t /= 1000.0
        if -40 < t < 150:
            zones.append({"name": name.strip(), "temp": round(t, 1)})
    return zones


# ---- 进程级 /proc 深度指标(单次 shell 批量拉取) ----

PROC_HDR_RE = re.compile(r"^===P:(\d+)===$")
# /proc/<pid>/io 的行形态,用于在 stat/io 合并输出中自动识别边界
_PROC_IO_LINE_RE = re.compile(r"^(rchar|wchar|syscr|syscw|read_bytes|write_bytes|cancelled_write_bytes):\s*\d+$")


PAGE_KB = 4          # Android/Linux 常见页大小 4KB(rss 字段单位为页),按设备探测后覆盖
USER_HZ = 100.0      # /proc/<pid>/stat 中 utime/stime 的时钟节拍,按设备探测后覆盖

# 页大小/时钟节拍并非所有内核都是 4KB/100Hz(部分 ARM64 内核用 16KB 页、CONFIG_HZ=250),
# 硬编码会让 RSS 与 cpu_proc 出现成倍偏差。启动时 getconf 探测一次并按 serial 缓存。
_DEV_CONST_CACHE = {}


def device_constants(serial):
    """返回该设备的 (page_kb, user_hz);探测失败回退到通用默认值。"""
    if serial in _DEV_CONST_CACHE:
        return _DEV_CONST_CACHE[serial]
    page_kb, hz = PAGE_KB, USER_HZ
    out = adb_shell(serial, "getconf PAGESIZE 2>/dev/null; echo '|'; "
                            "getconf CLK_TCK 2>/dev/null", timeout=10)
    parts = [x.strip() for x in out.split("|")]
    if len(parts) >= 2:
        try:
            v = int(parts[0])
            if 1024 <= v <= 1 << 20 and v % 1024 == 0:
                page_kb = v // 1024
        except ValueError:
            pass
        try:
            v = int(parts[1])
            if 10 <= v <= 10000:
                hz = float(v)
        except ValueError:
            pass
    _DEV_CONST_CACHE[serial] = (page_kb, hz)
    return page_kb, hz


FD_EVERY = 5         # fd 数量每 N 个样本实采一次(遍历目录项开销大,趋势为分钟级)
PKGMEM_EVERY = 3     # dumpsys meminfo 每 N 个样本实采一次(binder 往返 ~0.34s)
STATUS_EVERY = 4     # /proc/<pid>/status 每 N 个样本实采一次(per-pid grep ~0.29s)
SELF_EVERY = 7       # 全量 ps(进程树,约 36KB)每 N 个样本刷新一次,其余轮沿用缓存


def parse_proc_detail(text):
    """解析 ===P:<pid>=== 分段中的 stat/io/status/fd 数据。

    返回 {pid: {"utime","stime","majflt","minflt","threads","rss_pages",
                "read_bytes","write_bytes","fd_count","vm_rss_kb"}}
    """
    out = {}
    cur = None
    mode = None
    for line in text.splitlines():
        m = PROC_HDR_RE.match(line.strip())
        if m:
            cur = int(m.group(1))
            out[cur] = {}
            mode = "stat"
            continue
        if cur is None:
            continue
        rec = out[cur]
        s = line.strip()
        if s == "--IO--":
            mode = "io"
            continue
        if s == "--ST--":
            mode = "status"
            continue
        if s == "--FD--":
            mode = "fd"
            continue
        if not s:
            continue
        if mode == "stat":
            # stat 与 io 已合并为一次 cat(省一半 fork),io 行形如 "read_bytes: 123"。
            # 这里按形态自动切换,兼容旧的显式 --IO-- 分隔符。
            if _PROC_IO_LINE_RE.match(s):
                mode = "io"
                k, _, v = s.partition(":")
                try:
                    rec[k] = int(v.strip())
                except ValueError:
                    pass
                continue
            # comm 可能含空格/括号,用最后一个 ')' 切分
            rp = s.rfind(")")
            if rp < 0 or "utime" in rec:
                continue
            fields = s[rp + 1:].split()
            # fields[0]=state(第3字段), utime=第14 -> idx 11
            try:
                rec["utime"] = int(fields[11])
                rec["stime"] = int(fields[12])
                rec["threads"] = int(fields[17])
                rec["minflt"] = int(fields[7])
                rec["majflt"] = int(fields[9])
                rec["rss_pages"] = int(fields[21])
                rec["starttime"] = int(fields[19])   # PID 复用检测
            except (IndexError, ValueError):
                pass
        elif mode == "io":
            k, _, v = s.partition(":")
            if k in ("read_bytes", "write_bytes", "syscr", "syscw"):
                try:
                    rec[k] = int(v.strip())
                except ValueError:
                    pass
        elif mode == "status":
            k, _, v = s.partition(":")
            k = k.strip()
            if k in ("VmRSS", "VmSwap", "Threads", "FDSize"):
                num = re.match(r"\s*(\d+)", v)
                if num:
                    key = {"VmRSS": "vm_rss_kb", "VmSwap": "vm_swap_kb",
                           "Threads": "threads", "FDSize": "fd_size"}[k]
                    rec[key] = int(num.group(1))
        elif mode == "fd":
            if s.isdigit():
                rec["fd_count"] = int(s)
    return out


MEMINFO_PKG_TOTAL_RE = re.compile(r"TOTAL PSS:\s*(\d+)|^\s*TOTAL\s+(\d+)", re.M)


def parse_dumpsys_meminfo(text):
    """从 dumpsys meminfo <pkg> 提取 PSS 细分与 Java/Native 堆。"""
    if not text or ("Applications Memory Usage" not in text and "TOTAL" not in text):
        return None
    out = {}
    m = re.search(r"TOTAL PSS:\s*(\d+)", text)
    if m:
        out["total_pss_kb"] = int(m.group(1))
    else:
        m = re.search(r"^\s*TOTAL\s+(\d+)", text, re.M)
        if m:
            out["total_pss_kb"] = int(m.group(1))
    m = re.search(r"TOTAL RSS:\s*(\d+)", text)
    if m:
        out["total_rss_kb"] = int(m.group(1))
    m = re.search(r"TOTAL SWAP.*?:\s*(\d+)", text)
    if m:
        out["total_swap_kb"] = int(m.group(1))
    # 明细表:Native Heap / Dalvik Heap / .so mmap / EGL mtrack / GL mtrack ...
    row_re = re.compile(
        r"^\s*(Native Heap|Dalvik Heap|Dalvik Other|Stack|Ashmem|Gfx dev|"
        r"Other dev|\.so mmap|\.jar mmap|\.apk mmap|\.ttf mmap|\.dex mmap|"
        r"\.oat mmap|\.art mmap|Other mmap|EGL mtrack|GL mtrack|Unknown)"
        r"\s+(\d+)\s+(\d+)", re.M)
    detail = {}
    for mm in row_re.finditer(text):
        detail[mm.group(1)] = int(mm.group(2))
    if detail:
        out["detail_kb"] = detail
        out["java_heap_kb"] = detail.get("Dalvik Heap", 0) + detail.get(".art mmap", 0)
        out["native_heap_kb"] = detail.get("Native Heap", 0)
        out["graphics_kb"] = (detail.get("EGL mtrack", 0) + detail.get("GL mtrack", 0)
                              + detail.get("Gfx dev", 0))
        out["code_kb"] = sum(detail.get(k, 0) for k in
                             (".so mmap", ".jar mmap", ".apk mmap", ".dex mmap",
                              ".oat mmap", ".ttf mmap"))
    if not out:
        return None
    return out


def build_proc_cmd(pids, with_fd=True, with_status=True):
    """构造批量读取进程 /proc 的 shell(单次往返)。

    性能要点(真机实测,15 个进程):
      * stat 与 io 合并成一次 `cat a b`,省掉一半 fork/exec —— 1.48s → 1.04s;
      * `ls /proc/<pid>/fd | wc -l` 需要遍历上千个目录项,单项就占 ~0.46s,
        因此 fd 数量按低频采样(with_fd=False 时整段跳过)—— 1.04s → 0.58s;
      * per-pid `grep status` 再占 ~0.29s,而 VmRSS/VmSwap/Threads 都能从
        stat(rss_pages、num_threads)近似或精确得到,故 status 同样低频采集。
    cat 多文件时会把内容顺序拼接,stat 恒为单行,故解析侧用 "--IO--"/rfind(')')
    区分即可,无需显式分隔符。
    """
    if not pids:
        return ""
    parts = []
    for raw_pid in pids:
        # pid 会被直接拼进 shell 命令,必须强制转成整数,杜绝注入/畸形路径
        try:
            pid = int(raw_pid)
        except (TypeError, ValueError):
            continue
        if pid <= 0:
            continue
        seg = (
            f"echo '===P:{pid}==='; cat /proc/{pid}/stat /proc/{pid}/io 2>/dev/null; "
        )
        if with_status:
            seg += (f"echo '--ST--'; grep -E '^(VmRSS|VmSwap|Threads|FDSize):' "
                    f"/proc/{pid}/status 2>/dev/null; ")
        if with_fd:
            seg += f"echo '--FD--'; ls /proc/{pid}/fd 2>/dev/null | wc -l; "
        parts.append(seg)
    return "".join(parts)


# ---------------- 采集会话 ----------------

DEFAULT_THRESHOLDS = {
    "cpu_avg": 70.0,          # 整机 CPU 均值 %
    "cpu_peak": 95.0,         # 整机 CPU 峰值 %
    "mem_used_peak_pct": 90.0,  # 整机内存占用峰值 %
    "temp_peak": 65.0,        # 最高温度 °C
    "fps_min": 45.0,          # 目标应用最低 FPS
    "janky_avg_pct": 10.0,    # 平均卡顿率 %
    "proc_cpu_avg": 80.0,     # 单进程 CPU 均值 %(单核口径)
    "proc_rss_peak_mb": 1024.0,  # 单进程 RSS 峰值 MB
    "psi_cpu_some_avg10": 30.0,  # CPU 压力
    "psi_io_full_avg10": 20.0,   # IO 阻塞压力
}

# 阈值中文标签的唯一来源:后端下发给前端(/api/thresholds),避免前后端各维护一份。
THRESHOLD_LABELS = {
    "cpu_avg": "整机CPU均值 %",
    "cpu_peak": "整机CPU峰值 %",
    "mem_used_peak_pct": "内存占用峰值 %",
    "temp_peak": "最高温度 °C",
    "fps_min": "最低 FPS",
    "janky_avg_pct": "平均卡顿率 %",
    "proc_cpu_avg": "进程CPU均值 %(单核)",
    "proc_rss_peak_mb": "进程RSS峰值 MB",
    "psi_cpu_some_avg10": "CPU压力 avg10",
    "psi_io_full_avg10": "IO阻塞 avg10",
}

# ---- 内存/磁盘治理参数(可用环境变量覆盖) ----
def _env_int(name, default):
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


MAX_LIVE_SAMPLES = _env_int("ASPERF_MAX_SAMPLES", 7200)   # 单会话内存中最多保留的样本数
SESSION_IDLE_TTL = _env_int("ASPERF_SESSION_TTL", 3600)   # 已结束会话在内存中的空闲存活秒数
MAX_SESSIONS_MEM = _env_int("ASPERF_MAX_SESSIONS", 8)     # 内存中最多驻留的已结束会话数
ARCHIVE_CACHE_MB = _env_int("ASPERF_ARCHIVE_CACHE_MB", 96)  # 归档全量缓存字节上限(MB)
DATA_KEEP_DAYS = _env_int("ASPERF_DATA_KEEP_DAYS", 30)    # 归档保留天数,0 = 不清理
DATA_KEEP_MAX = _env_int("ASPERF_DATA_KEEP_MAX", 200)     # 归档最多保留份数,0 = 不限


class Session:
    def __init__(self, sid, serial, interval, duration, package, label,
                 thresholds=None, deep=True, top_n=12):
        self.id = sid
        self.serial = serial
        self.interval = max(1, int(interval))
        self.duration = int(duration)  # 0 = 不限
        self.package = (package or "").strip()
        self.label = label or ""
        self.thresholds = dict(DEFAULT_THRESHOLDS)
        if isinstance(thresholds, dict):
            for k, v in thresholds.items():
                if k in self.thresholds:
                    try:
                        self.thresholds[k] = float(v)
                    except (TypeError, ValueError):
                        pass
        self.deep = bool(deep)      # 是否采集进程级 /proc 深度指标
        self.top_n = max(0, min(40, int(top_n)))
        self.samples = []          # 每周期一条
        self.status = "running"    # running / stopped / error
        self.error = ""
        self.started_at = time.time()
        self.stopped_at = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.device_info = {}
        self.ncpu = 0
        self.alerts = []           # 实时告警(去重后追加)
        self._alert_seen = set()
        self._alert_seq = 0
        self._prev_proc = {}       # pid -> 上一轮 /proc 明细
        self._prev_ts = None
        self._prev_meminfo_pkg = None
        self._tick = 0             # 采样计数,用于低频指标调度
        self._last_fd = {}         # pid -> 最近一次真实 fd 数(低频采样时沿用)
        self._last_pkgmem = None   # 最近一次 dumpsys meminfo 结果(低频采样时沿用)
        self._last_swap = {}       # pid -> 最近一次 VmSwap(status 低频采样时沿用)
        self._shell_pids = set()   # adbd 及其子进程(采集自身),用于剔除与权限判定
        self.page_kb, self.user_hz = PAGE_KB, USER_HZ   # _run 启动时按设备探测覆盖
        self.overruns = 0          # 单轮采集耗时超过 interval 的次数(采样被拖慢)
        self.last_cost_ms = 0      # 最近一轮采集耗时,供前端自适应轮询参考
        self.dropped = 0           # 因内存上限被丢弃的样本数(仅内存,归档同样受限)
        self._last_touch = time.time()   # 最近一次被读取的时间,用于空闲淘汰

    def touch(self):
        self._last_touch = time.time()

    def next_poll_ms(self):
        """建议的前端轮询间隔:跟随采样周期,并为本轮 adb 耗时留出余量。"""
        base = self.interval * 1000
        cost = self.last_cost_ms
        return int(max(500, min(10000, max(base * 0.8, cost * 1.1))))

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()

    def to_meta(self, light=False):
        """light=True 用于列表页/高频轮询:不带 alerts 与 thresholds,体积可小一个量级。"""
        if light:
            return {
                "id": self.id, "serial": self.serial, "interval": self.interval,
                "duration": self.duration, "package": self.package, "label": self.label,
                "status": self.status, "error": self.error,
                "started_at": self.started_at, "stopped_at": self.stopped_at,
                "sample_count": len(self.samples), "ncpu": self.ncpu,
                "deep": self.deep, "top_n": self.top_n,
                "alert_count": len(self.alerts),
                "overruns": self.overruns, "dropped": self.dropped,
                "next_poll_ms": self.next_poll_ms(),
            }
        return {
            "id": self.id, "serial": self.serial, "interval": self.interval,
            "duration": self.duration, "package": self.package, "label": self.label,
            "status": self.status, "error": self.error,
            "started_at": self.started_at, "stopped_at": self.stopped_at,
            "sample_count": len(self.samples), "device_info": self.device_info,
            "ncpu": self.ncpu, "thresholds": self.thresholds,
            "deep": self.deep, "top_n": self.top_n,
            "overruns": self.overruns, "dropped": self.dropped,
            "page_kb": self.page_kb, "user_hz": self.user_hz,
            "alerts": self.alerts[-200:],
        }

    # ---- 实时告警 ----
    def _check_alerts(self, sample):
        th = self.thresholds
        ts = sample["ts"]
        hits = []
        ct = sample.get("cpu_total") or {}
        if ct.get("total") is not None and ct["total"] >= th["cpu_peak"]:
            hits.append(("cpu_peak", f"整机 CPU 峰值 {ct['total']}% ≥ {th['cpu_peak']}%", "high"))
        m = sample.get("mem") or {}
        if m.get("MemTotal") and m.get("MemAvailable") is not None:
            pct = round((m["MemTotal"] - m["MemAvailable"]) * 100.0 / m["MemTotal"], 2)
            if pct >= th["mem_used_peak_pct"]:
                hits.append(("mem", f"整机内存占用 {pct}% ≥ {th['mem_used_peak_pct']}%", "high"))
        if sample.get("thermal"):
            z = max(sample["thermal"], key=lambda x: x["temp"])
            if z["temp"] >= th["temp_peak"]:
                hits.append(("temp", f"{z['name']} 温度 {z['temp']}°C ≥ {th['temp_peak']}°C", "high"))
        g = sample.get("gfx") or {}
        if g.get("fps_est") is not None and g["delta_frames"] > 0 and g["fps_est"] < th["fps_min"]:
            hits.append(("fps", f"FPS {g['fps_est']} < {th['fps_min']}", "mid"))
        if g.get("delta_janky_pct") is not None and g["delta_janky_pct"] >= th["janky_avg_pct"]:
            hits.append(("jank", f"卡顿率 {g['delta_janky_pct']}% ≥ {th['janky_avg_pct']}%", "mid"))
        psi = sample.get("psi") or {}
        for key, label in (("psi_cpu_some_avg10", "CPU 压力"), ("psi_io_full_avg10", "IO 阻塞")):
            field = key[4:]
            v = psi.get(field)
            if v is not None and v >= th[key]:
                hits.append((key, f"{label} avg10={v} ≥ {th[key]}", "mid"))
        for p in sample.get("procs", [])[:5]:
            norm = p.get("cpu_norm")
            if norm is not None and norm >= th["proc_cpu_avg"]:
                hits.append(("proc_cpu", f"{p['name']} CPU {norm}%(单核口径)", "mid"))
            rss_mb = p.get("rss_kb", 0) / 1024.0
            if rss_mb >= th["proc_rss_peak_mb"]:
                hits.append(("proc_rss", f"{p['name']} RSS {rss_mb:.0f}MB ≥ {th['proc_rss_peak_mb']:.0f}MB", "mid"))
        for key, msg, level in hits:
            sig = (key, msg.split(" ")[0])
            if sig in self._alert_seen and len(self.alerts) and ts - self.alerts[-1]["ts"] < 30:
                continue
            self._alert_seen.add(sig)
            self._alert_seq += 1
            self.alerts.append({"i": self._alert_seq, "ts": ts, "key": key,
                                "msg": msg, "level": level})
        if len(self.alerts) > 500:
            self.alerts = self.alerts[-500:]

    # ---- 采集主循环 ----
    def _run(self):
        try:
            info_text = adb_shell(
                self.serial,
                "getprop ro.product.model; echo '|'; getprop ro.build.version.release; echo '|'; "
                "getprop ro.build.version.sdk; echo '|'; getprop ro.product.cpu.abi; echo '|'; "
                "getprop ro.build.display.id; echo '|'; cat /proc/cpuinfo | grep -c ^processor")
            fields = [x.strip() for x in info_text.split("|")]
            while len(fields) < 6:
                fields.append("")
            self.device_info = {
                "model": fields[0], "android": fields[1], "sdk": fields[2],
                "abi": fields[3], "build": fields[4],
            }
            try:
                self.ncpu = int(fields[5])
            except ValueError:
                self.ncpu = 0
            # 页大小 / 时钟节拍按设备实测(16KB 页、CONFIG_HZ=250 等机型不能沿用默认值)
            try:
                self.page_kb, self.user_hz = device_constants(self.serial)
            except Exception:
                pass
            prev_stat, prev_cores = None, None
            prev_gfx = None
            fail_streak = 0
            while not self._stop.is_set():
                t0 = time.time()
                sample = self._collect_once(prev_stat, prev_cores, prev_gfx)
                if sample is None:
                    fail_streak += 1
                    if fail_streak >= 3:
                        self.status = "error"
                        self.error = "设备连续 3 次无响应或已断开(top 采样为空)"
                        break
                    if self._stop.wait(self.interval):
                        break
                    continue
                fail_streak = 0
                prev_stat = sample.pop("_stat")
                prev_cores = sample.pop("_cores")
                prev_gfx = sample.pop("_gfx_raw")
                if not self.ncpu:
                    self.ncpu = len(sample.get("cpu_cores") or [])
                self.samples.append(sample)
                if MAX_LIVE_SAMPLES > 0 and len(self.samples) > MAX_LIVE_SAMPLES:
                    drop = len(self.samples) - MAX_LIVE_SAMPLES
                    del self.samples[:drop]
                    self.dropped += drop
                self._check_alerts(sample)
                # 墙钟判定采集时长,避免 adb 耗时导致实际时长偏长
                if self.duration and (time.time() - self.started_at) >= self.duration:
                    break
                cost_ms = int((time.time() - t0) * 1000)
                self.last_cost_ms = cost_ms
                if cost_ms > self.interval * 1000:
                    self.overruns += 1   # 本轮已超时,不再空等,但仍留最小间隔避免打满 adb
                wait = max(0.2, self.interval - cost_ms / 1000.0)
                if self._stop.wait(wait):
                    break
            if self.status == "running":
                self.status = "stopped"
            self.stopped_at = time.time()
            self._archive()
        except Exception as e:
            self.status = "error"
            self.error = str(e)
            self.stopped_at = time.time()
            try:
                self._archive()
            except Exception:
                pass

    @staticmethod
    def _split_sections(text):
        sections = {}
        cur_key = "top"
        buf = []
        for line in text.splitlines():
            if line.startswith("===ASPERF_") and line.endswith("==="):
                sections[cur_key] = "\n".join(buf)
                buf = []
                cur_key = line[10:-3].lower()
            else:
                buf.append(line)
        sections[cur_key] = "\n".join(buf)
        return sections

    def _collect_once(self, prev_stat, prev_cores, prev_gfx):
        now = time.time()
        dt = (now - self._prev_ts) if self._prev_ts else float(self.interval)
        dt = max(0.2, dt)
        # 一次 shell 拉齐整机数据 + gfxinfo(+ 目标应用 PSS),减少 adb 往返
        combo = (
            _top_cmd(self.serial) + "; "
            "echo '===ASPERF_STAT==='; cat /proc/stat; "
            "echo '===ASPERF_MEM==='; cat /proc/meminfo; "
            "echo '===ASPERF_PSI==='; "
            "for r in cpu memory io; do echo \"PSI:$r\"; cat /proc/pressure/$r 2>/dev/null; done; "
            "echo '===ASPERF_THERMAL==='; "
            "for z in /sys/class/thermal/thermal_zone*; do "
            "printf '%s|' \"$(cat $z/type 2>/dev/null)\"; cat $z/temp 2>/dev/null; done; "
            "echo '===ASPERF_FREQ==='; "
            "for c in /sys/devices/system/cpu/cpu[0-9]*; do "
            "cat $c/cpufreq/scaling_cur_freq 2>/dev/null || echo 0; done; "
        )
        # dumpsys meminfo 单次约 0.34s(binder 往返 + 全量 PSS 统计),而 PSS 变化是秒级趋势,
        # 每 PKGMEM_EVERY 个样本采一次即可,其余样本沿用上次值。
        self._tick += 1
        # 采集自身(adbd 子进程树)的 PID/PPID:用于剔除噪声,并判定 fd/io 是否真的不可读。
        # adbd 的子进程与 shell 同 SELinux 上下文,/proc/<pid>/fd、io 一定可读,若混入
        # procs 会让"全局能力缺失"判定失效。全量 ps 约 36KB/轮,故每 SELF_EVERY 轮刷新一次。
        if self._tick % SELF_EVERY == 1 or not self._shell_pids:
            combo += ("echo '===ASPERF_SELF==='; echo \"SELF:$$:$PPID\"; "
                      "ps -A -o PID,PPID,ARGS 2>/dev/null; ")
        want_pkgmem = bool(self.package) and (self._tick % PKGMEM_EVERY == 1)
        if self.package:
            combo += f"echo '===ASPERF_GFX==='; dumpsys gfxinfo {self.package} 2>/dev/null; "
            if want_pkgmem:
                combo += f"echo '===ASPERF_PKGMEM==='; dumpsys meminfo {self.package} 2>/dev/null; "
        combo += "echo '===ASPERF_END==='"
        text = adb_shell(self.serial, combo, timeout=max(25, self.interval * 4))
        if "===ASPERF_STAT===" not in text:
            return None
        sections = self._split_sections(text)

        if "self" in sections:
            self._shell_pids = _parse_self_pids(sections["self"])
        procs = [p for p in parse_top(sections.get("top", ""))
                 if not _is_self_proc(p) and p["pid"] not in self._shell_pids]
        stat, cores = parse_proc_stat(sections.get("stat", ""))
        cpu_total = cpu_delta_pct(prev_stat, stat)
        core_pcts = []
        if prev_cores and len(prev_cores) == len(cores):
            for pc, cc in zip(prev_cores, cores):
                d = cpu_delta_pct(pc, cc)
                core_pcts.append(d["total"] if d else None)
        ncpu = self.ncpu or len(cores) or 1
        # top 的 %CPU 是"单核口径"(可 >100%),换算整机占比便于横向比较
        for p in procs:
            p["cpu_norm"] = p["cpu"]                       # 单核口径,保留原值
            p["cpu_sys"] = round(p["cpu"] / ncpu, 2)       # 折算到整机的占比
        procs.sort(key=lambda x: x["cpu"], reverse=True)

        mem = parse_meminfo(sections.get("mem", ""))
        psi_map = {}
        cur_res = None
        for line in sections.get("psi", "").splitlines():
            if line.startswith("PSI:"):
                cur_res = line[4:].strip()
                psi_map[cur_res] = ""
            elif cur_res:
                psi_map[cur_res] += line + "\n"
        psi = parse_psi(psi_map)
        thermal = parse_thermal(sections.get("thermal", ""))
        freqs = []
        for line in sections.get("freq", "").splitlines():
            line = line.strip()
            if line.isdigit():
                v = int(line)
                freqs.append(round(v / 1000.0, 0) if v > 0 else None)

        gfx = None
        g = None
        pkg_mem = None
        if self.package:
            gfx_raw = sections.get("gfx", "")
            g = parse_gfxinfo(gfx_raw)
            if g:
                gfx = dict(g)
                if prev_gfx:
                    df = g["total_frames"] - prev_gfx.get("total_frames", 0)
                    dj = g.get("janky_frames", 0) - prev_gfx.get("janky_frames", 0)
                    if df < 0:      # 应用重启导致计数归零
                        df, dj = g["total_frames"], g.get("janky_frames", 0)
                        gfx["counter_reset"] = True
                    gfx["delta_frames"] = max(0, df)
                    gfx["delta_janky"] = max(0, dj)
                    gfx["dt_s"] = round(dt, 3)
                    gfx["fps_est"] = round(max(0, df) / dt, 1)   # 真实墙钟 Δt
                    gfx["delta_janky_pct"] = round(dj * 100.0 / df, 2) if df > 0 else 0.0
            if want_pkgmem:
                pkg_mem = parse_dumpsys_meminfo(sections.get("pkgmem", "")) or self._last_pkgmem
                if pkg_mem:
                    self._last_pkgmem = pkg_mem
            else:
                pkg_mem = self._last_pkgmem

        # 进程级深度指标:对 CPU Top N + 目标应用进程读取 /proc
        detail = {}
        if self.deep and self.top_n and procs:
            targets = [p["pid"] for p in procs[:self.top_n]]
            if self.package:
                for p in procs:
                    if p["name"] == self.package or p["name"].startswith(self.package + ":"):
                        if p["pid"] not in targets:
                            targets.append(p["pid"])
            # fd 数量需要遍历 /proc/<pid>/fd 全部目录项,单次约占深度采集的 45%,
            # 而 fd 泄漏是分钟级趋势,无需每秒精确 —— 每 FD_EVERY 个样本采一次。
            with_fd = (self._tick % FD_EVERY == 1)
            # status 里的 VmRSS/VmSwap/Threads 变化同样是秒级趋势,低频采集即可;
            # 其余样本用 stat 的 rss_pages 兜底 RSS,swap 沿用上次值。
            with_status = (self._tick % STATUS_EVERY == 1)
            pcmd = build_proc_cmd(targets[:40], with_fd=with_fd, with_status=with_status)
            if pcmd:
                ptext = adb_shell(self.serial, pcmd + "echo '===ASPERF_PEND==='",
                                  timeout=max(20, self.interval * 3))
                detail = parse_proc_detail(ptext)
            if not with_fd:
                # 沿用上一次已知的 fd 数,避免图表出现锯齿状空洞
                for pid, d in detail.items():
                    if "fd_count" not in d and pid in self._last_fd:
                        d["fd_count"] = self._last_fd[pid]
            for pid, d in detail.items():
                if d.get("fd_count") is not None:
                    self._last_fd[pid] = d["fd_count"]
                if d.get("vm_swap_kb") is not None:
                    self._last_swap[pid] = d["vm_swap_kb"]
                elif pid in self._last_swap:
                    d["vm_swap_kb"] = self._last_swap[pid]
        hz = self.user_hz
        page_kb = self.page_kb
        for p in procs:
            d = detail.get(p["pid"])
            if not d:
                continue
            prev = self._prev_proc.get(p["pid"])
            # PID 复用保护:进程启动时间(starttime)变化说明是新进程,丢弃差分基线
            if prev and d.get("starttime") is not None and prev.get("starttime") is not None \
                    and d["starttime"] != prev["starttime"]:
                prev = None
            if d.get("rss_pages"):
                p["rss_kb"] = max(p["rss_kb"], d["rss_pages"] * page_kb)
            for k in ("threads", "vm_swap_kb", "fd_count", "majflt", "minflt"):
                val = d.get(k)
                if val is not None:
                    p[k] = val
            if prev:
                du = d.get("utime", 0) - prev.get("utime", 0)
                ds = d.get("stime", 0) - prev.get("stime", 0)
                if du >= 0 and ds >= 0:
                    p["cpu_proc"] = round((du + ds) / hz / dt * 100.0, 2)
                    p["cpu_user"] = round(du / hz / dt * 100.0, 2)
                    p["cpu_sys_p"] = round(ds / hz / dt * 100.0, 2)
                for k in ("read_bytes", "write_bytes", "majflt", "minflt", "syscr", "syscw"):
                    if k in d and k in prev:
                        delta = d[k] - prev[k]
                        if delta >= 0:
                            if k.endswith("_bytes"):
                                p[k.replace("_bytes", "_kbps")] = round(delta / 1024.0 / dt, 1)
                            else:
                                p[k + "_ps"] = round(delta / dt, 1)
        self._prev_proc = detail
        self._prev_ts = now

        sample = {
            "ts": round(now, 3),
            "dt_s": round(dt, 3),
            "ncpu": ncpu,
            "cpu_total": cpu_total,
            "cpu_cores": core_pcts,
            "cpu_freq_mhz": freqs,
            "mem": mem,
            "psi": psi,
            "thermal": thermal,
            "gfx": gfx,
            "pkg_mem": pkg_mem,
            "procs": procs,
            "_stat": stat, "_cores": cores,
            "_gfx_raw": g,
        }
        return sample

    def _archive(self):
        path = os.path.join(DATA_DIR, f"{self.id}.json")
        tmp = path + ".tmp"
        payload = {"meta": self.to_meta(), "samples": self.samples}
        # 紧凑分隔符 + 原子落盘,避免半截文件被列表页读到
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)
        invalidate_session_cache(self.id)


SESSIONS = {}
SESSIONS_LOCK = threading.Lock()


# ---------------- 缓存层(全部按 mtime+size 失效,零第三方依赖) ----------------

_STATIC_CACHE = OrderedDict()   # path -> (tag, raw, gzip_bytes)
_ARCHIVE_CACHE = OrderedDict()  # sid  -> (tag, data)
_META_CACHE = OrderedDict()     # sid  -> (tag, meta)
_RESULT_CACHE = OrderedDict()   # key  -> value
_CACHE_LOCK = threading.Lock()
_MAX_ARCHIVE = 6                # 归档全量最多驻留 6 份,防内存膨胀
_MAX_RESULT = 48


def _lru_get(cache, key, tag=None):
    with _CACHE_LOCK:
        hit = cache.get(key)
        if hit is None:
            return None
        if tag is not None and hit[0] != tag:
            cache.pop(key, None)
            return None
        cache.move_to_end(key)
        return hit


def _entry_bytes(entry):
    """缓存条目约定为 (tag, payload[, nbytes]),缺省 nbytes 视为 0。"""
    try:
        return int(entry[2])
    except (IndexError, TypeError, ValueError):
        return 0


def _lru_put(cache, key, value, cap, byte_cap=0):
    """条数 + 字节双重限额淘汰;byte_cap=0 时退化为纯条数 LRU。"""
    with _CACHE_LOCK:
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > cap:
            cache.popitem(last=False)
        if byte_cap > 0:
            total = sum(_entry_bytes(v) for v in cache.values())
            while total > byte_cap and len(cache) > 1:
                _, ev = cache.popitem(last=False)
                total -= _entry_bytes(ev)


def _file_tag(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return "%x-%x" % (int(st.st_mtime), st.st_size)


def load_archived(sid):
    """带 LRU + mtime 校验的归档读取,避免每次请求都反序列化整份 JSON。"""
    path = os.path.join(DATA_DIR, f"{sid}.json")
    tag = _file_tag(path)
    if tag is None:
        return None
    hit = _lru_get(_ARCHIVE_CACHE, sid, tag)
    if hit:
        return hit[1]
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    try:
        nbytes = os.path.getsize(path)   # 以文件体积近似内存占用,避免额外序列化开销
    except OSError:
        nbytes = 0
    _lru_put(_ARCHIVE_CACHE, sid, (tag, data, nbytes), _MAX_ARCHIVE,
             byte_cap=ARCHIVE_CACHE_MB * 1024 * 1024)
    return data


def _archived_meta(sid):
    """列表页只需要 meta:命中缓存则完全不读样本体。"""
    path = os.path.join(DATA_DIR, f"{sid}.json")
    tag = _file_tag(path)
    if tag is None:
        return None
    hit = _lru_get(_META_CACHE, sid, tag)
    if hit:
        return hit[1]
    data = load_archived(sid)
    if not data:
        return None
    meta = data.get("meta")
    if meta:
        _lru_put(_META_CACHE, sid, (tag, meta), 256)
    return meta


def invalidate_session_cache(sid):
    with _CACHE_LOCK:
        _ARCHIVE_CACHE.pop(sid, None)
        _META_CACHE.pop(sid, None)
        for k in [k for k in _RESULT_CACHE if isinstance(k, tuple) and sid in k[:2]]:
            _RESULT_CACHE.pop(k, None)


def evict_idle_sessions(now=None):
    """把长时间无人查看的已结束会话移出内存(磁盘归档保留),防止常驻进程无限膨胀。"""
    now = now or time.time()
    with SESSIONS_LOCK:
        idle = [(s._last_touch, sid) for sid, s in SESSIONS.items()
                if s.status != "running" and now - s._last_touch > SESSION_IDLE_TTL]
        idle.sort()
        for _, sid in idle:
            SESSIONS.pop(sid, None)
        finished = sorted(((s._last_touch, sid) for sid, s in SESSIONS.items()
                           if s.status != "running"))
        while MAX_SESSIONS_MEM > 0 and len(finished) > MAX_SESSIONS_MEM:
            _, sid = finished.pop(0)
            SESSIONS.pop(sid, None)


def prune_archives():
    """按天数 + 份数清理最旧归档;返回删除的文件名列表。正在采集的会话不动。"""
    try:
        names = [fn for fn in os.listdir(DATA_DIR) if fn.endswith(".json")]
    except OSError:
        return []
    items = []
    for fn in names:
        try:
            st = os.stat(os.path.join(DATA_DIR, fn))
        except OSError:
            continue
        items.append((st.st_mtime, st.st_size, fn))
    items.sort()
    cutoff = (time.time() - DATA_KEEP_DAYS * 86400) if DATA_KEEP_DAYS > 0 else None
    removed = []
    with SESSIONS_LOCK:
        live = set(SESSIONS)
    keep = [it for it in items if it[2][:-5] in live]
    cand = [it for it in items if it[2][:-5] not in live]
    for mt, _sz, fn in cand:
        over_cnt = DATA_KEEP_MAX > 0 and (len(cand) - len(removed) + len(keep)) > DATA_KEEP_MAX
        expired = cutoff is not None and mt < cutoff
        if not (over_cnt or expired):
            continue
        try:
            os.remove(os.path.join(DATA_DIR, fn))
        except OSError:
            continue
        invalidate_session_cache(fn[:-5])
        removed.append(fn)
    return removed


def data_usage():
    total, count = 0, 0
    try:
        for fn in os.listdir(DATA_DIR):
            if fn.endswith(".json"):
                try:
                    total += os.path.getsize(os.path.join(DATA_DIR, fn))
                    count += 1
                except OSError:
                    pass
    except OSError:
        pass
    return {"count": count, "bytes": total}


def list_sessions():
    evict_idle_sessions()
    out = {}
    with SESSIONS_LOCK:
        for sid, s in SESSIONS.items():
            out[sid] = s.to_meta(light=True)
    for fn in os.listdir(DATA_DIR):
        if fn.endswith(".json"):
            sid = fn[:-5]
            if sid not in out:
                meta = _archived_meta(sid)
                if meta:
                    out[sid] = meta
    return sorted(out.values(), key=lambda m: m.get("started_at", ""), reverse=True)


# ---------------- 统计与对比 ----------------

def _avg(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def _peak(vals):
    vals = [v for v in vals if v is not None]
    return round(max(vals), 2) if vals else None


def _pctl(vals, p):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    k = (len(vals) - 1) * p / 100.0
    lo, hi = int(k), min(int(k) + 1, len(vals) - 1)
    return round(vals[lo] + (vals[hi] - vals[lo]) * (k - lo), 2)


def slice_samples(data, start=None, end=None):
    """按时间区间(秒偏移或绝对 ts)截取样本,用于区间统计。"""
    samples = data.get("samples") or []
    if not samples or (start is None and end is None):
        return data
    t0 = samples[0].get("ts") or 0

    def norm(v):
        if v is None:
            return None
        v = float(v)
        return v if v > 1e9 else t0 + v   # 大于 1e9 视为绝对时间戳

    a, b = norm(start), norm(end)
    sel = [s for s in samples
           if (a is None or s.get("ts", 0) >= a) and (b is None or s.get("ts", 0) <= b)]
    if not sel:
        sel = samples
    return {"meta": data["meta"], "samples": sel}


PROC_NUM_FIELDS = ("cpu_norm", "cpu_sys", "cpu_proc", "rss_kb", "threads",
                   "fd_count", "majflt_ps", "read_kbps", "write_kbps", "vm_swap_kb")


def summarize(data):
    """对会话样本做全字段统计:整机 + 每进程聚合 + 准入结论。"""
    samples = data["samples"]
    meta = data["meta"]
    cpu_totals = [s["cpu_total"]["total"] for s in samples if s.get("cpu_total")]
    mem_used_pct = []
    for s in samples:
        m = s.get("mem") or {}
        if m.get("MemTotal") and m.get("MemAvailable") is not None:
            mem_used_pct.append((m["MemTotal"] - m["MemAvailable"]) * 100.0 / m["MemTotal"])
    temps = [max(z["temp"] for z in s["thermal"]) for s in samples if s.get("thermal")]
    fps_vals = [s["gfx"]["fps_est"] for s in samples if s.get("gfx") and "fps_est" in s["gfx"]]
    janky_vals = [s["gfx"]["delta_janky_pct"] for s in samples if s.get("gfx") and "delta_janky_pct" in s["gfx"]]

    psi_cpu = [s["psi"].get("cpu_some_avg10") for s in samples if s.get("psi")]
    psi_io = [s["psi"].get("io_full_avg10") for s in samples if s.get("psi")]
    psi_mem = [s["psi"].get("memory_some_avg10") for s in samples if s.get("psi")]
    iowait = [s["cpu_total"].get("iowait") for s in samples if s.get("cpu_total")]
    pkg_pss = [s["pkg_mem"]["total_pss_kb"] / 1024.0 for s in samples
               if s.get("pkg_mem") and s["pkg_mem"].get("total_pss_kb")]
    pkg_java = [s["pkg_mem"]["java_heap_kb"] / 1024.0 for s in samples
                if s.get("pkg_mem") and s["pkg_mem"].get("java_heap_kb") is not None]
    pkg_native = [s["pkg_mem"]["native_heap_kb"] / 1024.0 for s in samples
                  if s.get("pkg_mem") and s["pkg_mem"].get("native_heap_kb") is not None]
    pkg_gfx = [s["pkg_mem"]["graphics_kb"] / 1024.0 for s in samples
               if s.get("pkg_mem") and s["pkg_mem"].get("graphics_kb") is not None]
    p95_ms = [s["gfx"].get("p95_ms") for s in samples if s.get("gfx")]
    p99_ms = [s["gfx"].get("p99_ms") for s in samples if s.get("gfx")]

    proc_agg = {}
    for s in samples:
        for p in s.get("procs", []):
            key = p["name"]
            a = proc_agg.get(key)
            if a is None:
                a = {"name": key, "pids": set(), "first_ts": s.get("ts"), "last_ts": s.get("ts")}
                for f in PROC_NUM_FIELDS:
                    a[f] = []
                proc_agg[key] = a
            for f in PROC_NUM_FIELDS:
                v = p.get(f if f != "cpu_norm" else "cpu")
                if v is not None:
                    a[f].append(v)
            a["pids"].add(p["pid"])
            a["last_ts"] = s.get("ts")
    procs_out = []
    for a in proc_agg.values():
        row = {
            "name": a["name"],
            "cpu_avg": _avg(a["cpu_norm"]), "cpu_peak": _peak(a["cpu_norm"]),
            "cpu_sys_avg": _avg(a["cpu_sys"]),
            "cpu_proc_avg": _avg(a["cpu_proc"]), "cpu_proc_peak": _peak(a["cpu_proc"]),
            "rss_avg_mb": round((_avg(a["rss_kb"]) or 0) / 1024.0, 1),
            "rss_peak_mb": round((_peak(a["rss_kb"]) or 0) / 1024.0, 1),
            "rss_growth_mb": round(((a["rss_kb"][-1] - a["rss_kb"][0]) / 1024.0), 1) if len(a["rss_kb"]) > 1 else 0.0,
            "threads_peak": _peak(a["threads"]),
            "fd_peak": _peak(a["fd_count"]),
            "majflt_ps_avg": _avg(a["majflt_ps"]),
            "read_kbps_avg": _avg(a["read_kbps"]), "write_kbps_avg": _avg(a["write_kbps"]),
            "swap_peak_mb": round((_peak(a["vm_swap_kb"]) or 0) / 1024.0, 1),
            "restart_hint": len(a["pids"]) > 1,
            "pid_count": len(a["pids"]),
            "samples": len(a["cpu_norm"]),
        }
        procs_out.append(row)
    procs_out.sort(key=lambda x: (x["cpu_avg"] or 0), reverse=True)

    system = {
        "cpu_avg": _avg(cpu_totals), "cpu_peak": _peak(cpu_totals),
        "cpu_p95": _pctl(cpu_totals, 95),
        "iowait_avg": _avg(iowait),
        "mem_used_avg_pct": _avg(mem_used_pct), "mem_used_peak_pct": _peak(mem_used_pct),
        "temp_peak": _peak(temps), "temp_avg": _avg(temps),
        "fps_avg": _avg(fps_vals), "fps_min": round(min(fps_vals), 1) if fps_vals else None,
        "fps_p5": _pctl(fps_vals, 5),
        "janky_avg_pct": _avg(janky_vals), "janky_peak_pct": _peak(janky_vals),
        "frame_p95_ms": _pctl(p95_ms, 95), "frame_p99_ms": _peak(p99_ms),
        "psi_cpu_some_avg10": _avg(psi_cpu), "psi_io_full_avg10": _avg(psi_io),
        "psi_memory_some_avg10": _avg(psi_mem),
        "pkg_pss_avg_mb": _avg(pkg_pss), "pkg_pss_peak_mb": _peak(pkg_pss),
        "pkg_java_peak_mb": _peak(pkg_java), "pkg_native_peak_mb": _peak(pkg_native),
        "pkg_graphics_peak_mb": _peak(pkg_gfx),
    }
    duration_s = (round(samples[-1]["ts"] - samples[0]["ts"], 1)
                  if len(samples) > 1 and samples[0].get("ts")
                  else round((meta.get("stopped_at") or time.time()) - meta["started_at"], 1))
    th = dict(DEFAULT_THRESHOLDS)
    if isinstance(meta.get("thresholds"), dict):
        th.update({k: v for k, v in meta["thresholds"].items() if k in th})
    unavailable = detect_unavailable(samples, meta)
    verdict = build_verdict(system, procs_out, th, meta.get("alerts") or [], unavailable)
    return {
        "meta": meta,
        "duration_s": duration_s,
        "sample_count": len(samples),
        "ncpu": meta.get("ncpu") or (samples[0].get("ncpu") if samples else 0),
        "system": system,
        "processes": procs_out,
        "thresholds": th,
        "verdict": verdict,
    }


SYS_LABELS = {
    "cpu_avg": "整机 CPU 均值 %", "cpu_peak": "整机 CPU 峰值 %", "cpu_p95": "整机 CPU P95 %",
    "iowait_avg": "IO Wait 均值 %",
    "mem_used_avg_pct": "内存占用均值 %", "mem_used_peak_pct": "内存占用峰值 %",
    "temp_peak": "最高温度 °C", "temp_avg": "平均最高温 °C",
    "fps_avg": "平均 FPS", "fps_min": "最低 FPS", "fps_p5": "FPS P5(低分位)",
    "janky_avg_pct": "平均卡顿率 %", "janky_peak_pct": "峰值卡顿率 %",
    "frame_p95_ms": "帧耗时 P95 ms", "frame_p99_ms": "帧耗时 P99 ms",
    "psi_cpu_some_avg10": "CPU 压力 some avg10", "psi_io_full_avg10": "IO 阻塞 full avg10",
    "psi_memory_some_avg10": "内存压力 some avg10",
    "pkg_pss_avg_mb": "应用 PSS 均值 MB", "pkg_pss_peak_mb": "应用 PSS 峰值 MB",
    "pkg_java_peak_mb": "Java 堆峰值 MB", "pkg_native_peak_mb": "Native 堆峰值 MB",
    "pkg_graphics_peak_mb": "图形内存峰值 MB",
}

VERDICT_LABELS = {
    "cpu_avg": "整机 CPU 均值", "cpu_peak": "整机 CPU 峰值",
    "mem_used_peak_pct": "整机内存占用峰值", "temp_peak": "最高温度",
    "fps_min": "最低 FPS", "janky_avg_pct": "平均卡顿率",
    "psi_cpu_some_avg10": "CPU 压力(avg10)", "psi_io_full_avg10": "IO 阻塞(avg10)",
}


def detect_unavailable(samples, meta=None):
    """探测本设备/本次采集不可用的指标,避免用户把"读不到"误当成"没负载"。

    返回 [{"key","label","reason"}],跨平台无关,只取决于设备内核能力与 SELinux 权限。
    """
    out = []
    if not samples:
        return out
    n = len(samples)

    def _none_all(getter):
        return all(not getter(s) for s in samples)

    if _none_all(lambda s: s.get("thermal")):
        out.append({"key": "thermal", "label": "温度(thermal)",
                    "reason": "/sys/class/thermal 不可读(shell 无权限或厂商屏蔽),温度曲线与温度阈值检查已跳过"})
    if _none_all(lambda s: s.get("psi")):
        out.append({"key": "psi", "label": "压力指标(PSI)",
                    "reason": "内核未启用 PSI(/proc/pressure 不存在,常见于 Android 10 及以下),CPU/内存/IO 压力为空"})
    if _none_all(lambda s: s.get("cpu_freq_mhz")):
        out.append({"key": "freq", "label": "CPU 频率",
                    "reason": "scaling_cur_freq 不可读(权限限制),无法判断降频"})
    if (meta or {}).get("deep") and _none_all(
            lambda s: any((p.get("fd_count") or 0) > 0 for p in s.get("procs", []))):
        out.append({"key": "fd", "label": "进程 FD 数",
                    "reason": "SELinux 禁止 shell 读取其他进程 /proc/<pid>/fd,FD 列恒为 0(非真实值)"})
    if (meta or {}).get("deep") and _none_all(
            lambda s: any(p.get("read_kbps") is not None or p.get("write_kbps") is not None
                          for p in s.get("procs", []))):
        out.append({"key": "proc_io", "label": "进程 IO 速率",
                    "reason": "/proc/<pid>/io 被 SELinux 拒绝(shell 用户无权读取其他进程),读写 KB/s 与系统调用速率为空"})
    if (meta or {}).get("package") and _none_all(lambda s: s.get("gfx")):
        out.append({"key": "gfx", "label": "帧率 / 卡顿",
                    "reason": f"dumpsys gfxinfo {(meta or {}).get('package')} 无有效帧数据(应用未在后台前台渲染、包名有误或系统不支持)"})
    if (meta or {}).get("package") and _none_all(lambda s: s.get("pkg_mem")):
        out.append({"key": "pkg_mem", "label": "应用 PSS 细分",
                    "reason": f"dumpsys meminfo {(meta or {}).get('package')} 无输出(进程未运行或包名有误)"})
    if n < 3:
        out.append({"key": "samples", "label": "样本量",
                    "reason": f"仅 {n} 个样本,均值/峰值/P95 与泄漏判定参考价值有限,建议延长采集时长"})
    return out


def build_verdict(system, procs, th, alerts, unavailable=None):
    """性能准入判定:逐项对照阈值,给出 通过 / 风险 / 不通过。"""
    checks = []
    for key, label in VERDICT_LABELS.items():
        val = system.get(key)
        limit = th.get(key)
        if val is None or limit is None:
            continue
        lower_better = key == "fps_min"      # FPS 越低越差
        bad = val < limit if lower_better else val > limit
        warn = (val < limit * 1.1) if lower_better else (val > limit * 0.85)
        checks.append({
            "key": key, "label": label, "value": val, "limit": limit,
            "op": ">=" if lower_better else "<=",
            "result": "fail" if bad else ("warn" if warn else "pass"),
        })
    hot = [p for p in procs[:20]
           if (p.get("cpu_avg") or 0) > th.get("proc_cpu_avg", 80)]
    fat = [p for p in procs[:20]
           if (p.get("rss_peak_mb") or 0) > th.get("proc_rss_peak_mb", 1024)]
    leaks = [p for p in procs[:20]
             if (p.get("rss_growth_mb") or 0) > 50 and (p.get("samples") or 0) >= 5]
    # PID 变化对短命进程(dex2oat/编译器)与内核线程([kworker] 等)是正常现象,
    # 只有"长驻且全程在场"的进程换 PID 才值得提示,否则会把准入结论无谓拉低。
    total_samples = max((p.get("samples") or 0) for p in procs) if procs else 0
    restarts = []
    churn = []
    for p in procs:
        if not p.get("restart_hint"):
            continue
        name = p.get("name") or ""
        long_lived = (p.get("samples") or 0) >= max(3, int(total_samples * 0.8))
        if name.startswith("[") or name in _TRANSIENT_NAMES or not long_lived:
            churn.append(name)
        else:
            restarts.append(name)
    for p in hot:
        checks.append({"key": "proc_cpu_avg", "label": f"{p['name']} CPU 均值",
                       "value": p["cpu_avg"], "limit": th["proc_cpu_avg"], "op": "<=", "result": "fail"})
    for p in fat:
        checks.append({"key": "proc_rss_peak_mb", "label": f"{p['name']} RSS 峰值(MB)",
                       "value": p["rss_peak_mb"], "limit": th["proc_rss_peak_mb"], "op": "<=", "result": "fail"})
    fails = [c for c in checks if c["result"] == "fail"]
    warns = [c for c in checks if c["result"] == "warn"]
    level = "fail" if fails else ("warn" if warns or leaks or restarts else "pass")
    notes = []
    if leaks:
        notes.append("疑似内存持续增长:" + ", ".join(
            f"{p['name']}(+{p['rss_growth_mb']}MB)" for p in leaks[:5]))
    if restarts:
        notes.append("长驻进程 PID 变化(疑似重启):" + ", ".join(restarts[:5]))
    if churn:
        notes.append(f"另有 {len(churn)} 个短命进程/内核线程发生 PID 轮换(正常现象,不计入风险):"
                     + ", ".join(churn[:5]))
    high_alerts = [a for a in alerts if a.get("level") == "high"]
    if high_alerts:
        notes.append(f"实时高危告警 {len(high_alerts)} 条")
    unavailable = unavailable or []
    if unavailable:
        notes.append("以下指标本设备不可用(非采集失败):" + "、".join(u["label"] for u in unavailable))
    return {
        "level": level,
        "text": {"pass": "通过", "warn": "有风险", "fail": "不通过"}[level],
        "checks": checks, "fail_count": len(fails), "warn_count": len(warns),
        "notes": notes,
        "unavailable": unavailable,
        "leak_suspects": [{"name": p["name"], "growth_mb": p["rss_growth_mb"]} for p in leaks[:10]],
    }


def compare(data_a, data_b):
    sa, sb = summarize(data_a), summarize(data_b)
    sys_diff = {}
    for k in sa["system"]:
        va, vb = sa["system"][k], sb["system"][k]
        d = None
        if va is not None and vb is not None:
            d = round(vb - va, 2)
        sys_diff[k] = {"a": va, "b": vb, "delta": d}
    map_a = {p["name"]: p for p in sa["processes"]}
    map_b = {p["name"]: p for p in sb["processes"]}
    rows = []
    for name in sorted(set(map_a) | set(map_b)):
        pa, pb = map_a.get(name), map_b.get(name)
        row = {"name": name, "status": "both" if pa and pb else ("only_a" if pa else "only_b")}
        for k in ("cpu_avg", "cpu_peak", "rss_avg_mb", "rss_peak_mb",
                  "threads_peak", "fd_peak", "read_kbps_avg", "write_kbps_avg"):
            va = pa.get(k) if pa else None
            vb = pb.get(k) if pb else None
            row[k] = {"a": va, "b": vb,
                      "delta": round(vb - va, 2) if va is not None and vb is not None else None}
        rows.append(row)
    rows.sort(key=lambda r: abs(r["cpu_avg"]["delta"] or 0), reverse=True)
    return {"a": sa["meta"], "b": sb["meta"], "system": sys_diff, "processes": rows,
            "verdict_a": sa["verdict"], "verdict_b": sb["verdict"]}


def proc_trend(data, name, limit=600):
    """单进程时序趋势(用于前端下钻)。"""
    samples = data.get("samples") or []
    out = []
    for s in samples:
        hit = [p for p in s.get("procs", []) if p["name"] == name]
        if not hit:
            continue
        agg = {"ts": s.get("ts"), "pid": hit[0]["pid"], "pids": len(hit)}
        agg["cpu"] = round(sum(p.get("cpu", 0) for p in hit), 2)
        agg["rss_mb"] = round(sum(p.get("rss_kb", 0) for p in hit) / 1024.0, 1)
        for k in ("threads", "fd_count", "majflt_ps", "read_kbps", "write_kbps"):
            vals = [p[k] for p in hit if p.get(k) is not None]
            agg[k] = round(sum(vals), 2) if vals else None
        out.append(agg)
    if len(out) > limit:
        step = len(out) / float(limit)
        out = [out[int(i * step)] for i in range(limit)]
    return {"name": name, "points": out}


def _fmt_wall(ts):
    """Unix 秒 → 本地可读时间(导出用);非法值返回空串。"""
    try:
        t = float(ts)
    except (TypeError, ValueError):
        return ""
    if t <= 0:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


CSV_COLUMNS = [
    ("time", lambda s, n: _fmt_wall(s.get("ts"))),
    ("ts", lambda s, n: s.get("ts")),
    ("elapsed_s", None),
    ("cpu_total_pct", lambda s, n: (s.get("cpu_total") or {}).get("total")),
    ("cpu_user_pct", lambda s, n: (s.get("cpu_total") or {}).get("user")),
    ("cpu_sys_pct", lambda s, n: (s.get("cpu_total") or {}).get("sys")),
    ("iowait_pct", lambda s, n: (s.get("cpu_total") or {}).get("iowait")),
    ("mem_used_pct", None),
    ("mem_available_kb", lambda s, n: (s.get("mem") or {}).get("MemAvailable")),
    ("swap_used_kb", None),
    ("temp_max_c", lambda s, n: max((z["temp"] for z in s["thermal"]), default=None) if s.get("thermal") else None),
    ("psi_cpu_some_avg10", lambda s, n: (s.get("psi") or {}).get("cpu_some_avg10")),
    ("psi_memory_some_avg10", lambda s, n: (s.get("psi") or {}).get("memory_some_avg10")),
    ("psi_io_full_avg10", lambda s, n: (s.get("psi") or {}).get("io_full_avg10")),
    ("fps", lambda s, n: (s.get("gfx") or {}).get("fps_est")),
    ("janky_pct", lambda s, n: (s.get("gfx") or {}).get("delta_janky_pct")),
    ("frame_p95_ms", lambda s, n: (s.get("gfx") or {}).get("p95_ms")),
    ("pkg_pss_mb", lambda s, n: round(s["pkg_mem"]["total_pss_kb"] / 1024.0, 1)
        if s.get("pkg_mem") and s["pkg_mem"].get("total_pss_kb") else None),
]


def render_csv(data, package=""):
    """导出整机时序 CSV;若指定进程名则导出该进程时序。"""
    import io as _io
    import csv as _csv
    samples = data.get("samples") or []
    buf = _io.StringIO()
    w = _csv.writer(buf)
    t0 = samples[0].get("ts") if samples else 0
    if package:
        w.writerow(["time", "ts", "elapsed_s", "pid", "cpu_single_core_pct", "cpu_system_pct",
                    "rss_mb", "threads", "fd_count", "majflt_per_s",
                    "read_kbps", "write_kbps", "swap_mb"])
        for s in samples:
            hit = [p for p in s.get("procs", []) if p["name"] == package]
            if not hit:
                continue
            p = hit[0]
            w.writerow([_fmt_wall(s.get("ts")), s.get("ts"), round((s.get("ts") or 0) - t0, 2), p["pid"],
                        p.get("cpu"), p.get("cpu_sys"),
                        round(p.get("rss_kb", 0) / 1024.0, 1), p.get("threads"),
                        p.get("fd_count"), p.get("majflt_ps"),
                        p.get("read_kbps"), p.get("write_kbps"),
                        round(p.get("vm_swap_kb", 0) / 1024.0, 1)])
        return buf.getvalue()
    heads = [c[0] for c in CSV_COLUMNS] + ["core%d_pct" % i for i in range(
        max((len(s.get("cpu_cores") or []) for s in samples), default=0))]
    w.writerow(heads)
    for s in samples:
        m = s.get("mem") or {}
        row = []
        for key, fn in CSV_COLUMNS:
            if key == "elapsed_s":
                row.append(round((s.get("ts") or 0) - t0, 2))
            elif key == "mem_used_pct":
                row.append(round((m["MemTotal"] - m["MemAvailable"]) * 100.0 / m["MemTotal"], 2)
                           if m.get("MemTotal") and m.get("MemAvailable") is not None else "")
            elif key == "swap_used_kb":
                row.append(m["SwapTotal"] - m["SwapFree"]
                           if m.get("SwapTotal") is not None and m.get("SwapFree") is not None else "")
            else:
                v = fn(s, None)
                row.append("" if v is None else v)
        row.extend("" if v is None else v for v in (s.get("cpu_cores") or []))
        w.writerow(row)
    return buf.getvalue()


# ---------------- HTTP 服务 ----------------

def _num(vals):
    if not vals:
        return None
    try:
        return float(vals[0])
    except (TypeError, ValueError):
        return None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    # ---- 传输层优化:gzip + ETag/304 ----
    def _accepts_gzip(self):
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _send_body(self, body, ctype, extra=None, cache=None):
        """统一出口:>1KB 且客户端支持时 gzip;可选 ETag 协商缓存。"""
        etag = None
        if cache is not None:
            etag = '"%s"' % cache
            if (self.headers.get("If-None-Match") or "") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return
        enc = None
        if len(body) > 1024 and self._accepts_gzip():
            body = gzip.compress(body, 5)
            enc = "gzip"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if enc:
            self.send_header("Content-Encoding", enc)
            self.send_header("Vary", "Accept-Encoding")
        if etag:
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if code != 200:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self._send_body(body, "application/json; charset=utf-8",
                        extra={"Cache-Control": "no-store"})

    def _file(self, path, ctype):
        try:
            st = os.stat(path)
        except OSError:
            self._json({"error": "not found"}, 404)
            return
        tag = "%x-%x" % (int(st.st_mtime), st.st_size)
        cached = _STATIC_CACHE.get(path)
        if not cached or cached[0] != tag:
            try:
                with open(path, "rb") as f:
                    raw = f.read()
            except OSError:
                self._json({"error": "not found"}, 404)
                return
            gz = gzip.compress(raw, 6) if len(raw) > 1024 else None
            cached = (tag, raw, gz)
            _STATIC_CACHE[path] = cached
        _, raw, gz = cached
        if gz is not None and self._accepts_gzip():
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("ETag", '"%s-g"' % tag)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(gz)))
            self.end_headers()
            self.wfile.write(gz)
            return
        self._send_body(raw, ctype, cache=tag)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        p = u.path
        if p == "/" or p == "/index.html":
            return self._file(os.path.join(WEB_DIR, "index.html"), "text/html; charset=utf-8")
        if p.startswith("/static/"):
            fn = os.path.basename(p)
            ctype = {"js": "application/javascript", "css": "text/css", "svg": "image/svg+xml",
                     "html": "text/html", "json": "application/json", "png": "image/png",
                     "ico": "image/x-icon", "woff2": "font/woff2", "map": "application/json"}
            ext = fn.rsplit(".", 1)[-1]
            return self._file(os.path.join(WEB_DIR, fn), ctype.get(ext, "application/octet-stream") + "; charset=utf-8")
        if p == "/api/devices":
            return self._json({"adb": ADB, "devices": adb_devices()})
        if p == "/api/sessions":
            return self._json({"sessions": list_sessions(), "storage": data_usage()})
        if p == "/api/session":
            sid = q.get("id", [""])[0]
            with SESSIONS_LOCK:
                s = SESSIONS.get(sid)
            if s:
                s.touch()
                since = max(0, int(q.get("since", ["0"])[0]))
                n = len(s.samples)
                # 增量轮询:只回传新增样本 + 轻量 meta;无新增时返回空数组(极小报文)
                meta = s.to_meta(light=(since > 0))
                if since > 0:
                    asince = max(0, int(q.get("asince", ["0"])[0]))
                    meta["alerts"] = [a for a in s.alerts[-200:] if a.get("i", 0) > asince]
                    meta["alert_seq"] = s._alert_seq
                return self._json({"meta": meta, "samples": s.samples[since:n],
                                   "since": since, "total": n})
            data = load_archived(sid)
            if data:
                return self._json(data)
            return self._json({"error": "session not found"}, 404)
        if p == "/api/summary":
            sid = q.get("id", [""])[0]
            st, en = _num(q.get("start")), _num(q.get("end"))
            ver = self._data_version(sid)
            key = self._cache_key("sum", sid, ver, st, en)

            def calc():
                data = self._get_data(sid)
                return summarize(slice_samples(data, st, en)) if data else None

            res = self._cached_result(key, calc)
            if res is None:
                return self._json({"error": "session not found"}, 404)
            return self._json(res)
        if p == "/api/trend":
            sid = q.get("id", [""])[0]
            # 支持多进程对比:name 可用逗号分隔(最多 8 个),返回 trends 列表;
            # 单进程时仍保留原有 name/points 字段,老前端与导出逻辑不受影响。
            raw = q.get("name", [""])[0]
            names = []
            for nm in raw.split(","):
                nm = nm.strip()
                if nm and nm not in names:
                    names.append(nm)
            names = names[:8]
            if not names:
                return self._json({"error": "缺少进程名 name"}, 400)
            st, en = _num(q.get("start")), _num(q.get("end"))
            key = self._cache_key("trend", sid, self._data_version(sid), ",".join(names), st, en)

            def calc():
                data = self._get_data(sid)
                if not data:
                    return None
                sub = slice_samples(data, st, en)
                trends = [proc_trend(sub, nm) for nm in names]
                out = {"trends": trends}
                if len(trends) == 1:
                    out.update(trends[0])
                return out

            res = self._cached_result(key, calc)
            if res is None:
                return self._json({"error": "session not found"}, 404)
            return self._json(res)
        if p == "/api/csv":
            sid = q.get("id", [""])[0]
            data = self._get_data(sid)
            if not data:
                return self._json({"error": "session not found"}, 404)
            data = slice_samples(data, _num(q.get("start")), _num(q.get("end")))
            proc = q.get("proc", [""])[0]
            body = ("\ufeff" + render_csv(data, proc)).encode("utf-8")
            suffix = ("_" + re.sub(r"[^\w.\-]", "_", proc)) if proc else ""
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self._send_body(body, "text/csv; charset=utf-8", extra={
                "Content-Disposition": f'attachment; filename="asperf_{sid}{suffix}.csv"'})
            return
        if p == "/api/thresholds":
            # 标签随阈值一起下发,前端不再硬编码中文名
            return self._json({"thresholds": DEFAULT_THRESHOLDS,
                               "labels": THRESHOLD_LABELS})
        if p == "/api/compare":
            a, b = q.get("a", [""])[0], q.get("b", [""])[0]
            key = self._cache_key("cmp", a, b, self._data_version(a), self._data_version(b))

            def calc():
                da, db = self._get_data(a), self._get_data(b)
                return compare(da, db) if da and db else None

            res = self._cached_result(key, calc)
            if res is None:
                return self._json({"error": "session not found"}, 404)
            return self._json(res)
        if p == "/api/export":
            sid = q.get("id", [""])[0]
            data = self._get_data(sid)
            if not data:
                return self._json({"error": "session not found"}, 404)
            data = slice_samples(data, _num(q.get("start")), _num(q.get("end")))
            html = render_report(summarize(data), data)
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self._send_body(body, "text/html; charset=utf-8", extra={
                "Content-Disposition": f'attachment; filename="asperf_report_{sid}.html"'})
            return
        self._json({"error": "not found"}, 404)

    def _get_data(self, sid):
        """只读消费:直接复用样本列表引用,避免每次请求全量浅拷贝。"""
        with SESSIONS_LOCK:
            s = SESSIONS.get(sid)
        if s:
            s.touch()
            return {"meta": s.to_meta(), "samples": s.samples}
        return load_archived(sid)

    @staticmethod
    def _cache_key(kind, *parts):
        return (kind,) + parts

    def _cached_result(self, key, fn):
        hit = _lru_get(_RESULT_CACHE, key)
        if hit is not None:
            return hit[1]
        val = fn()
        _lru_put(_RESULT_CACHE, key, (None, val), _MAX_RESULT)
        return val

    def _data_version(self, sid):
        """归档用 mtime+size;运行中会话用样本数,保证结果缓存不会读到旧统计。"""
        with SESSIONS_LOCK:
            s = SESSIONS.get(sid)
        if s:
            return "live%d" % len(s.samples)
        return _file_tag(os.path.join(DATA_DIR, f"{sid}.json")) or "none"

    def do_POST(self):
        u = urlparse(self.path)
        length = int(self.headers.get("Content-Length", 0))
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json({"error": "invalid json"}, 400)
        if u.path == "/api/start":
            serial = payload.get("serial") or ""
            devs = adb_devices()
            if not devs:
                return self._json({"error": "没有已连接的 adb 设备"}, 400)
            if serial and serial not in devs:
                return self._json({"error": f"设备 {serial} 不在线"}, 400)
            if not serial:
                serial = devs[0]
            with SESSIONS_LOCK:
                for s in SESSIONS.values():
                    if s.status == "running" and s.serial == serial:
                        return self._json({"error": "该设备已有进行中的采集,请先停止"}, 409)
                sid = time.strftime("%Y%m%d_%H%M%S")
                base_sid = sid
                i = 1
                while sid in SESSIONS or os.path.exists(os.path.join(DATA_DIR, sid + ".json")):
                    i += 1
                    sid = f"{base_sid}_{i}"
                s = Session(sid, serial, payload.get("interval", 2),
                            payload.get("duration", 0), payload.get("package", ""),
                            payload.get("label", ""),
                            thresholds=payload.get("thresholds"),
                            deep=payload.get("deep", True),
                            top_n=payload.get("top_n", 12))
                SESSIONS[sid] = s
            s.start()
            return self._json({"id": sid})
        if u.path == "/api/stop":
            sid = payload.get("id", "")
            with SESSIONS_LOCK:
                s = SESSIONS.get(sid)
            if not s:
                return self._json({"error": "session not found"}, 404)
            s.stop()
            return self._json({"ok": True})
        if u.path == "/api/delete":
            sid = payload.get("id", "")
            with SESSIONS_LOCK:
                s = SESSIONS.pop(sid, None)
            if s and s.status == "running":
                s.stop()
            path = os.path.join(DATA_DIR, f"{sid}.json")
            if re.match(r"^[\w]+$", sid) and os.path.isfile(path):
                os.remove(path)
            invalidate_session_cache(sid)
            return self._json({"ok": True})
        self._json({"error": "not found"}, 404)


def _esc(v):
    return _htmlmod.escape(str(v if v is not None else ""), quote=True)


def render_report(summary, data):
    """独立 HTML 报告(内嵌数据与 SVG 趋势图,可离线打开)。"""
    meta = summary["meta"]
    sysm = summary["system"]
    samples = data["samples"]
    di = meta.get("device_info")
    if not isinstance(di, dict):
        di = {"model": str(di or ""), "android": ""}
    t_base = samples[0]["ts"] if samples else 0

    def series(fn):
        out = []
        for s in samples:
            try:
                out.append(fn(s))
            except Exception:
                out.append(None)
        return out

    def svg_chart(vals, color, title, unit=""):
        pts = [(i, v) for i, v in enumerate(vals) if v is not None]
        if not pts:
            return f"<h3>{title}</h3><p>无数据</p>"
        vmax = max(v for _, v in pts) or 1
        w, h = 860, 160
        ph = h - 18  # 底部留出时间轴刻度高度
        step = w / max(1, len(vals) - 1)
        path = " ".join(f"{'M' if i == 0 else 'L'}{x * step:.1f},{ph - v / vmax * (ph - 14):.1f}" for i, (x, v) in enumerate(pts))
        # 横轴用真实本地时钟标注起止与中点,避免只看到裸样本序号
        ticks = []
        span = (samples[-1]["ts"] - t_base) if len(samples) > 1 else 0
        tfmt = "%H:%M" if span > 600 else "%H:%M:%S"
        for frac in (0.0, 0.5, 1.0):
            idx = int(round((len(vals) - 1) * frac))
            ts = samples[idx]["ts"] if 0 <= idx < len(samples) else t_base
            lab = time.strftime(tfmt, time.localtime(ts)) if ts else ""
            x = min(w - 30, max(0, idx * step - 24))
            ticks.append(f'<text x="{x:.1f}" y="{h - 4}" font-size="10" fill="#888">{lab}</text>')
        return (f"<h3>{title} <small>峰值 {max(v for _, v in pts):.1f}{unit} / 均值 "
                f"{sum(v for _, v in pts) / len(pts):.1f}{unit}</small></h3>"
                f'<svg viewBox="0 0 {w} {h}" style="width:100%;background:#fafafa;border:1px solid #eee">'
                f'<path d="{path}" fill="none" stroke="{color}" stroke-width="1.5"/>'
                + "".join(ticks) + '</svg>')

    cpu_series = series(lambda s: s["cpu_total"]["total"] if s.get("cpu_total") else None)
    mem_series = series(lambda s: ((s["mem"]["MemTotal"] - s["mem"]["MemAvailable"]) * 100.0 / s["mem"]["MemTotal"])
                        if s.get("mem", {}).get("MemTotal") and s["mem"].get("MemAvailable") is not None else None)
    temp_series = series(lambda s: max(z["temp"] for z in s["thermal"]) if s.get("thermal") else None)
    fps_series = series(lambda s: s["gfx"].get("fps_est") if s.get("gfx") else None)

    jank_series = series(lambda s: s["gfx"].get("janky_pct") if s.get("gfx") else None)
    pss_series = series(lambda s: (s["pkg_mem"].get("total_pss_kb") or 0) / 1024.0 if s.get("pkg_mem") else None)

    verdict = summary.get("verdict") or {}
    vcolor = {"pass": "#16a34a", "warn": "#d97706", "fail": "#dc2626"}.get(verdict.get("level"), "#555")
    _cc = {"pass": "#16a34a", "warn": "#d97706", "fail": "#dc2626"}
    _ct = {"pass": "通过", "warn": "预警", "fail": "超标"}
    checks_rows = "".join(
        '<tr><td>%s</td><td>%s</td><td>%s %s</td><td style="color:%s">%s</td></tr>' % (
            c["label"], c["value"], c["op"], c["limit"],
            _cc.get(c["result"], "#555"), _ct.get(c["result"], "-"))
        for c in verdict.get("checks", []))
    notes_html = "".join(f"<li>{_esc(n)}</li>" for n in verdict.get("notes", []))
    unavail = verdict.get("unavailable") or []
    unavail_html = ""
    if unavail:
        unavail_html = (
            '<h3>本设备不可用指标说明</h3><table><tr><th>指标</th><th>原因</th></tr>'
            + "".join(f"<tr><td>{_esc(u['label'])}</td><td>{_esc(u['reason'])}</td></tr>"
                      for u in unavail)
            + '</table><p><small>以上为设备内核能力 / SELinux 权限限制,不代表采集失败,'
              '相关阈值检查已自动跳过。</small></p>')
    alerts = (data.get("meta") or {}).get("alerts") or []
    alerts_html = "".join(
        '<tr><td>%s <small>(+%.0fs)</small></td><td>%s</td><td>%s</td></tr>' % (
            _fmt_wall(a.get("ts")), (a.get("ts") or 0) - t_base,
            a.get("level", ""), _esc(a.get("msg", "")))
        for a in alerts[:200])

    rows = "".join(
        f"<tr><td>{_esc(p['name'])}</td><td>{p['cpu_avg']}</td><td>{p['cpu_peak']}</td>"
        f"<td>{p['cpu_sys_avg']}</td><td>{p['rss_avg_mb']}</td><td>{p['rss_peak_mb']}</td>"
        f"<td>{p['rss_growth_mb']}</td><td>{p['threads_peak'] or '-'}</td><td>{p['fd_peak'] or '-'}</td>"
        f"<td>{p['majflt_ps_avg'] or '-'}</td><td>{p['read_kbps_avg'] or '-'}</td><td>{p['write_kbps_avg'] or '-'}</td>"
        f"<td>{'是' if p['restart_hint'] else ''}</td></tr>"
        for p in summary["processes"][:80])
    kv = "".join(f"<tr><td>{SYS_LABELS.get(k, k)}</td><td>{v if v is not None else '-'}</td></tr>" for k, v in sysm.items())
    return f"""<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<title>ASPerf 性能报告 {meta['id']}</title>
<style>body{{font-family:-apple-system,'PingFang SC',sans-serif;margin:24px auto;max-width:920px;color:#222}}
table{{border-collapse:collapse;width:100%;margin:8px 0}}td,th{{border:1px solid #ddd;padding:5px 8px;font-size:13px;text-align:left}}
th{{background:#f5f5f5}}small{{color:#888;font-weight:normal}}h1{{font-size:22px}}h3{{margin:18px 0 6px}}</style></head><body>
<h1>ASPerf 性能测试报告</h1>
<p>会话:{_esc(meta['id'])} | 标签:{_esc(meta.get('label') or '-')} | 设备:{_esc(di.get('model'))} ({_esc(meta['serial'])}) Android {_esc(di.get('android'))}
| 采样间隔:{meta['interval']}s | 样本数:{summary['sample_count']} | 时长:{summary['duration_s']}s | 目标应用:{meta.get('package') or '未指定'}
| 深度采集:{'开' if meta.get('deep') else '关'}</p>
<p>采集时间:{_fmt_wall(meta.get('started_at')) or '-'} → {_fmt_wall(meta.get('stopped_at')) or '进行中'}</p>
<div style="border-left:6px solid {vcolor};background:#fafafa;padding:12px 16px;margin:16px 0">
<b style="color:{vcolor};font-size:17px">性能准入结论:{verdict.get('text', '-')}</b>
<span style="color:#666">(超标 {verdict.get('fail_count', 0)} 项 / 预警 {verdict.get('warn_count', 0)} 项)</span>
<ul style="margin:8px 0 0">{notes_html}</ul></div>
<h3>准入检查明细</h3>
<table><tr><th>检查项</th><th>实测</th><th>阈值</th><th>结果</th></tr>{checks_rows}</table>
{unavail_html}
<h3>整机指标汇总</h3><table><tr><th>指标</th><th>值</th></tr>{kv}</table>
{svg_chart(cpu_series, '#e5484d', '整机 CPU 占用', '%')}
{svg_chart(mem_series, '#3b82f6', '整机内存占用', '%')}
{svg_chart(temp_series, '#f59e0b', '最高温度', '°C')}
{svg_chart(fps_series, '#10b981', '目标应用估算 FPS', '')}
{svg_chart(jank_series, '#a855f7', '卡顿帧占比', '%')}
{svg_chart(pss_series, '#0ea5e9', '目标应用 PSS', 'MB')}
<h3>实时告警({len(alerts)} 条)</h3>
<table><tr><th>时间</th><th>级别</th><th>内容</th></tr>{alerts_html or '<tr><td colspan=3>无告警</td></tr>'}</table>
<h3>进程资源排行(按 CPU 均值,CPU% 为单核口径)</h3>
<table><tr><th>进程</th><th>CPU均值%</th><th>CPU峰值%</th><th>整机CPU%</th><th>RSS均值MB</th><th>RSS峰值MB</th>
<th>RSS增长MB</th><th>线程峰值</th><th>FD峰值</th><th>主缺页/s</th><th>读KB/s</th><th>写KB/s</th><th>疑似重启</th></tr>{rows}</table>
<p style="color:#999;font-size:12px">由 ASPerf 生成 · {time.strftime('%Y-%m-%d %H:%M:%S')}</p>
</body></html>"""


def _is_asperf(port):
    """探测端口上跑的是不是本工具(而不是别的程序)。"""
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/thresholds", timeout=1.5) as r:
            return "thresholds" in json.loads(r.read().decode("utf-8"))
    except Exception:
        return False


# Windows 的 socket 错误码与 POSIX errno 不同,这里做并集兼容
_BUSY_ERRNOS = {errno.EADDRINUSE, errno.EACCES, 10048, 10013, 98, 13}
if hasattr(errno, "WSAEADDRINUSE"):
    _BUSY_ERRNOS.add(errno.WSAEADDRINUSE)
if hasattr(errno, "WSAEACCES"):
    _BUSY_ERRNOS.add(errno.WSAEACCES)


def _open_browser(url):
    """尽量打开浏览器;无 GUI 环境(Linux server / WSL)失败时只打印地址。"""
    try:
        if webbrowser.open(url):
            return True
    except Exception:
        pass
    print(f"请手动在浏览器打开: {url}")
    return False


def main():
    ap = argparse.ArgumentParser(description="ASPerf - Android 性能采集与分析(macOS / Windows / Linux)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1", help="监听地址,默认仅本机回环")
    ap.add_argument("--open-browser", action="store_true")
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    ap.add_argument("--adb", default=None, help="显式指定 adb 可执行文件路径")
    args = ap.parse_args()

    global ADB
    if args.adb:
        ADB = os.path.expandvars(os.path.expanduser(args.adb))

    host = args.host
    show_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    port = args.port
    srv = None
    for p in range(port, port + 20):
        if host in ("127.0.0.1", "localhost") and _is_asperf(p):
            # 已有实例在跑,直接复用,不再重复启动
            url = f"http://{show_host}:{p}"
            print(f"ASPerf 已在运行,直接打开: {url}")
            if args.open_browser and not args.no_browser:
                _open_browser(url)
            return
        try:
            srv = ThreadingHTTPServer((host, p), Handler)
            port = p
            break
        except OSError as e:
            if e.errno not in _BUSY_ERRNOS:
                raise
            print(f"端口 {p} 被占用,尝试 {p + 1} ...")
    if srv is None:
        print(f"错误: {args.port}~{args.port + 19} 端口均不可用,请用 --port 指定其他端口。")
        sys.exit(1)

    removed = prune_archives()
    if removed:
        print(f"已按保留策略清理 {len(removed)} 份历史归档"
              f"(>{DATA_KEEP_DAYS}天 或 超出 {DATA_KEEP_MAX} 份)。")
    usage = data_usage()
    print(f"归档占用: {usage['count']} 份 / {usage['bytes'] / 1048576.0:.1f} MB")

    def _housekeeping():
        while True:
            time.sleep(300)
            try:
                evict_idle_sessions()
                prune_archives()
            except Exception:
                pass

    threading.Thread(target=_housekeeping, daemon=True).start()

    url = f"http://{show_host}:{port}"
    print(f"ASPerf 服务已启动: {url}  (adb: {ADB or '未找到'})")
    if not shutil.which(ADB) and not os.path.isfile(ADB):
        print("提示: 未找到 adb,请把 platform-tools 加入 PATH,或用 --adb /path/to/adb 指定。")
    print("Ctrl-C 仅停止本地服务,不影响已归档数据。")
    if args.open_browser and not args.no_browser:
        threading.Timer(0.5, lambda: _open_browser(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        try:
            srv.server_close()
        except Exception:
            pass


if __name__ == "__main__":
    main()