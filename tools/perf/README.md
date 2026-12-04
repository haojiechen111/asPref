# asPerf — Android 性能采集与分析工具

零第三方依赖(仅 Python 3.8+ 标准库)、免 root、免推送二进制,全部数据来自 `adb shell`。
对标 JDPerf,并在指标维度、分析能力与交互体验上做了增强。

## 跨平台支持

macOS / Windows / Linux 通用,只需 **Python 3.8+**(纯标准库)与 **adb**,无需编译、无需 pip 安装。

| 平台 | 启动方式 |
|---|---|
| macOS | Finder 双击 `start_perf.command`,或终端 `./start_perf.sh` |
| Windows | 资源管理器双击 `start_perf.bat`(自动找 `py -3` / `python`,已切 UTF-8 代码页) |
| Linux | 终端 `./start_perf.sh`(自动挑 python3/python 并校验版本 ≥3.8) |
| 任意平台 | `python3 tools/perf/server.py --port 8765 --open-browser`(Windows 用 `python`) |

常用参数:`--port` 起始端口、`--host` 监听地址(默认 127.0.0.1)、`--no-browser` 不开浏览器、`--adb <路径>` 显式指定 adb。

### adb 查找顺序

1. 环境变量 `ADB` 或命令行 `--adb`
2. `PATH` 中的 `adb` / `adb.exe`
3. `ANDROID_HOME` / `ANDROID_SDK_ROOT` 下的 `platform-tools`
4. 平台默认位置:
   - Windows:`%LOCALAPPDATA%\Android\Sdk\platform-tools`、`Program Files\Android\android-sdk`、scoop/chocolatey shims
   - macOS:`~/Library/Android/sdk/platform-tools`、homebrew、`scrcpy*` 自带 adb(通配版本号)
   - Linux:`~/Android/Sdk`、`/usr/lib/android-sdk`、`/opt/android-sdk`、`/snap/bin`、`~/.local/bin`

找不到时终端会给出提示,设备列表为空;把 platform-tools 加进 PATH 或用 `--adb` 即可。

### 跨平台细节

- 子进程统一按 UTF-8 解码并把 `\r\n` 归一为 `\n`,Windows 下 adb 输出不会解析错位;
- Windows 调用 adb 使用 `CREATE_NO_WINDOW`,采集期间不会反复弹黑窗;
- 控制台强制 UTF-8 输出,中文提示在 GBK 终端也不乱码;
- 端口占用错误码同时兼容 POSIX(`EADDRINUSE`)与 Winsock(`10048/10013`);
- `.gitattributes` 锁定 `.bat` 为 CRLF、`.sh/.command/.py` 为 LF,跨平台 checkout 后脚本仍可直接执行;
- 无 GUI 环境(Linux server / WSL)自动降级为打印访问地址,不会因打不开浏览器而失败。

浏览器打开 http://127.0.0.1:8765 。默认只监听回环地址,不对外暴露。

启动是幂等的,**重复双击不会报错**:
- 若已有 asPerf 实例在跑,直接复用并打开浏览器(终端提示「ASPerf 已在运行」),不会起第二个服务;
- 若 8765 被**其他程序**占用,自动顺延尝试 8766…8784,实际地址以终端输出为准;
- 20 个端口都不可用时才报错退出,可用 `--port` 指定其他端口。

## 三个页签

| 页签 | 能力 |
|---|---|
| 实时采集 | 选设备 → 设采样间隔/时长/目标包名/标签/TopN/深度采集 → 开始;8 张指标卡 + 8 张多序列曲线 + 实时告警流 + 进程表(可排序/过滤),点击进程行下钻该进程的 CPU/RSS/线程/IO 趋势 |
| 历史会话 | 列出全部归档会话,查看统计摘要、准入判定、逐项阈值核对表、进程明细;支持**区间统计**(只看某段时间);一键导出离线 HTML 报告 / CSV |
| 双次对比 | 选 A/B 两次会话,输出整机指标 Δ 与按进程名对齐的 Δ 表(含 only_a / only_b 标记),用于版本前后回归 |

图表鼠标悬停有全局游标 tooltip,显示该时刻各序列数值。

## 指标口径(重要)

CPU 有三套口径,**不要混用**:

- `cpu_total.total`:整机 CPU%,由 `/proc/stat` jiffies 差分算出,`busy = total - idle - iowait`,范围 0~100。
- `cpu_norm`:进程 CPU%,来自 `top` 的 `%CPU`,**单核口径,多线程进程可以 >100%**。
- `cpu_sys`:`cpu_norm / ncpu`,换算成整机占比,便于和整机 CPU 对齐看。
- `cpu_proc`:由 `/proc/<pid>/stat` 的 utime+stime 差分 ÷ USER_HZ(100) ÷ 真实 Δt 得到,独立于 top,用于交叉校验。

其他要点:

- **Δt 用真实墙钟**,不是配置的 interval。adb 往返有抖动,FPS/CPU 若按名义间隔算会系统性失真。FPS 计算要求 Δt ≥ 0.2s,否则跳过该点。
- FPS / Jank% 来自 `dumpsys gfxinfo <pkg>` 的**累计计数增量**,不是瞬时值。
- 内存:`/proc/meminfo`(整机)+ `dumpsys meminfo <pkg>`(PSS/RSS/Swap 及 Java Heap / Native Heap / Graphics / Code 细分)。
- 温度:`/sys/class/thermal/thermal_zone*/temp`,>1000 视为毫摄氏度自动除 1000,并过滤 -40~150°C 之外的脏值。
- 压力:PSI `/proc/pressure/{cpu,memory,io}` 的 avg10。
- PID 复用保护:比对 `/proc/<pid>/stat` 的 starttime(field 22),不一致则丢弃该次差分,避免把新进程的历史 jiffies 当成增量。
- 采集连续失败 3 次自动停止,不会空转。

## 阈值与准入判定

面板「阈值设置」可调,默认值:

| key | 默认 | 含义 |
|---|---|---|
| cpu_avg | 70 | 整机 CPU 均值 % |
| cpu_peak | 95 | 整机 CPU 峰值 % |
| mem_used_peak_pct | 90 | 整机内存占用峰值 % |
| temp_peak | 65 | 最高温度 °C |
| fps_min | 45 | 目标应用最低 FPS(**反向指标**) |
| janky_avg_pct | 10 | 平均卡顿率 % |
| proc_cpu_avg | 80 | 单进程 CPU 均值 %(单核口径) |
| proc_rss_peak_mb | 1024 | 单进程 RSS 峰值 MB |
| psi_cpu_some_avg10 | 30 | CPU 压力 |
| psi_io_full_avg10 | 20 | IO 阻塞压力 |

判定规则:超过阈值为 `fail`;达到阈值 **85%** 为 `warn`(FPS 反向,低于阈值 **1.1 倍**为 warn)。
另外,RSS 首尾增长 >50MB 且样本数 ≥5 记为疑似泄漏,PID 集合变化记为疑似重启,二者会把整体结论压到至少 `warn`。
最终结论三档:**通过 / 有风险 / 不通过**。

## HTTP API

GET:

| 路径 | 参数 | 返回 |
|---|---|---|
| `/api/devices` | — | `{adb, devices:[serial]}` |
| `/api/sessions` | — | `{sessions:[meta]}` |
| `/api/session` | `id`,`since` | `{meta, samples, since}`,`since` 为增量游标 |
| `/api/summary` | `id`,`start`,`end` | 统计摘要 + verdict |
| `/api/trend` | `id`,`name`,`start`,`end` | 单进程趋势(最多 600 点) |
| `/api/csv` | `id`,`proc`,`start`,`end` | CSV 附件(带 BOM,Excel 直开) |
| `/api/thresholds` | — | `{thresholds:{...}}` |
| `/api/compare` | `a`,`b` | 整机 Δ + 进程 Δ + 双方 verdict |
| `/api/export` | `id`,`start`,`end` | 自包含离线 HTML 报告(内嵌 SVG,可直接发给他人) |

POST(JSON body):

- `/api/start`:`{serial, interval, duration, package, label, thresholds, deep, top_n}` → `{id}`
- `/api/stop`:`{id}`
- `/api/delete`:`{id}`

**区间参数语义**:`start`/`end` 大于 1e9 视为绝对 Unix 时间戳,否则视为相对会话起点的秒数。例如 `start=10&end=40` 表示第 10~40 秒。

CSV:不带 `proc` 导出整机 25 列;带 `proc=<进程名>` 导出该进程 12 列。

## 数据与目录

```
tools/perf/
├── server.py            # 采集 + 统计 + HTTP 服务(单文件)
├── start_perf.command   # macOS 双击启动
├── web/                 # index.html / app.js / style.css(原生,无构建)
└── data/{id}.json       # 会话归档(已 gitignore)
```

会话结束即落盘 JSON,重启服务后历史仍可查。删除会话会同时删掉归档文件。

## 已知限制

- 无 root 时 `ls /proc/<pid>/fd` 可能被 SELinux 拒绝,`fd_count` 会退化为 0;非本人进程同理。
- 部分机型 `scaling_cur_freq` 不可读,频率曲线为空。
- 不同 Android 版本 `top` 列名与 `dumpsys meminfo` 表头存在差异,已做回退解析(`top -b -n 1`),但极端定制 ROM 仍可能缺字段。
- `gfxinfo` 只对前台有渲染的包有效,后台应用无帧数据。
- 所有缺失字段在统计与报告层均按 `None` 处理(曲线断线而非补 0),不会污染均值。

## 质量验证

已用覆盖全部 v2 字段的 mock 会话做过端到端回归,**32 项断言全部通过**,覆盖:
会话列表 / 阈值 / 摘要字段完整性 / 区间切片 / 进程趋势 / CSV 列数与 BOM / 离线报告 SVG 与告警 / 双次对比 Δ / 静态资源。
真机场景建议首次使用时抽验一次 `top` 列名与 thermal 单位。