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
| 实时采集 | 选设备 → 设采样间隔/时长/目标包名/标签/TopN/深度采集 → 开始;8 张指标卡 + 8 张多序列曲线(**默认只显示 CPU / 内存,其余勾选开启,选择会被记住**)+ 实时告警流 + 进程表(可排序/过滤),**多选进程同图对比**(见下) |
| 历史会话 | 列出全部归档会话,查看统计摘要、准入判定、逐项阈值核对表、进程明细(**支持关键词搜索 + 9 项排序 + 多选进程同图对比**);支持**区间统计**(只看某段时间);一键导出离线 HTML 报告 / CSV |
| 双次对比 | 选 A/B 两次会话,输出整机指标 Δ 与按进程名对齐的 Δ 表(含 only_a / only_b 标记),用于版本前后回归 |

图表鼠标悬停有全局游标 tooltip,显示该时刻各序列数值。

### 多进程对比(实时 / 历史通用)

- **选中**:点击进程行任意位置,或点首列复选框,即加入对比;再点一次取消。**最多 8 个**,超出会 toast 提示。
- **移除**:点对比面板顶部的彩色 chips(带进程名)可单独移除;「清空」一次性取消全部;`Esc` 关闭面板并清空选择。
- **六张单指标图**:CPU% / RSS(MB) / 线程数 / FD 数 / 读 KB/s / 写 KB/s,每张图内叠加所选进程的同指标曲线,避免不同量纲混画。
- **时间对齐**:各进程采样时刻可能不齐,按时间戳**并集**对齐,缺失点留空断线而不是补 0;超过 240 点等距抽稀并保留末点。
- **X 轴为真实时钟**(跨天自动带日期),实时以会话起点为基准、历史以所选进程最早采样点为基准。
- 实时对比每 3 秒随采集自动刷新;页面切到后台时暂停刷新。
- 同名多 PID 的进程按进程名聚合求和后再画。

### 历史进程列表搜索

进程明细上方提供搜索框(150ms 防抖,子串匹配、忽略大小写)与排序下拉(CPU 均值/峰值、系统 CPU、RSS 均值/峰值/增长、线程峰值、FD 峰值、读/写速率),右侧计数显示 `匹配数/总数`,无匹配时显示「无匹配进程」。搜索与排序不影响已选中的对比进程。

## 指标口径(重要)

CPU 有三套口径,**不要混用**:

- `cpu_total.total`:整机 CPU%,由 `/proc/stat` jiffies 差分算出,`busy = total - idle - iowait`,范围 0~100。
- `cpu_norm`:进程 CPU%,来自 `top` 的 `%CPU`,**单核口径,多线程进程可以 >100%**。
- `cpu_sys`:`cpu_norm / ncpu`,换算成整机占比,便于和整机 CPU 对齐看。
- `cpu_proc`:由 `/proc/<pid>/stat` 的 utime+stime 差分 ÷ USER_HZ ÷ 真实 Δt 得到,独立于 top,用于交叉校验。

### 设备常量自动探测

页大小与内核节拍**不再写死**。会话启动时执行一次 `getconf PAGESIZE` / `getconf CLK_TCK`,按设备 serial 缓存:

- 页大小合法区间 1KB~1MB 且为 1024 整数倍,否则回退 4KB;
- USER_HZ 合法区间 10~10000,否则回退 100;
- 探测失败(无 getconf / 输出异常)静默回退默认值,不影响采集。

因此在 **16KB 页**(Android 15+ 部分机型)与 **HZ=250/300** 的内核上,RSS 与 `cpu_proc` 不会再出现 4× / 2.5× 的系统性偏差。实际取值可在会话 meta 的 `page_kb` / `user_hz` 中查看。

其他要点:

- **Δt 用真实墙钟**,不是配置的 interval。adb 往返有抖动,FPS/CPU 若按名义间隔算会系统性失真。FPS 计算要求 Δt ≥ 0.2s,否则跳过该点。
- FPS / Jank% 来自 `dumpsys gfxinfo <pkg>` 的**累计计数增量**,不是瞬时值。
- 内存:`/proc/meminfo`(整机)+ `dumpsys meminfo <pkg>`(PSS/RSS/Swap 及 Java Heap / Native Heap / Graphics / Code 细分)。
- 温度:`/sys/class/thermal/thermal_zone*/temp`,>1000 视为毫摄氏度自动除 1000,并过滤 -40~150°C 之外的脏值。
- 压力:PSI `/proc/pressure/{cpu,memory,io}` 的 avg10。
- PID 复用保护:比对 `/proc/<pid>/stat` 的 starttime(field 22),不一致则丢弃该次差分,避免把新进程的历史 jiffies 当成增量。
- 目标 PID 一律 `int()` 强转后再拼进 shell 命令,非法/非正数直接丢弃,杜绝命令注入面。
- 采集连续失败 3 次自动停止,不会空转。
- **采样健康度计数**:每轮记录真实耗时 `last_cost_ms`;超过目标间隔记一次 `overruns`;等待时间按 `max(0.2, interval - 本轮耗时)` 自适应,避免慢机型上越采越挤。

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
| `/api/sessions` | — | `{sessions:[meta], storage:{count,bytes}}`,storage 为归档目录占用 |
| `/api/session` | `id`,`since` | `{meta, samples, since}`,`since` 为增量游标 |
| `/api/summary` | `id`,`start`,`end` | 统计摘要 + verdict |
| `/api/trend` | `id`,`name`,`start`,`end` | 进程趋势。`name` 支持逗号分隔多进程(去重后取前 8 个),返回 `{trends:[{name,points}]}`;**单进程时额外平铺 `name`/`points` 保持旧契约兼容**。每进程最多 600 点 |
| `/api/csv` | `id`,`proc`,`start`,`end` | CSV 附件(带 BOM,Excel 直开) |
| `/api/thresholds` | — | `{thresholds:{...}, labels:{key:中文名}}`,标签由后端单一来源下发,前端不再硬编码 |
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
├── start_perf.sh/.command/.bat  # 各平台启动入口
├── run_tests.sh         # 单测入口(零依赖)
├── tests/               # test_parsers.py / test_runtime.py
├── web/                 # index.html / app.js / style.css(原生,无构建)
└── data/{id}.json       # 会话归档(已 gitignore)
```

会话结束即落盘 JSON,重启服务后历史仍可查。删除会话会同时删掉归档文件。

### 内存与磁盘治理

长跑与长期使用下有三重防线,**全部可用环境变量调整,设为 `0` 表示关闭该策略**:

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `ASPERF_MAX_SAMPLES` | 7200 | 单会话常驻样本上限,超出丢弃最旧并累加 `dropped` |
| `ASPERF_SESSION_TTL` | 3600 | 已结束会话的空闲存活秒数,到期从内存卸载(归档仍在) |
| `ASPERF_MAX_SESSIONS` | 8 | 内存中最多保留的会话数,按最近访问淘汰 |
| `ASPERF_ARCHIVE_CACHE_MB` | 96 | 归档原文 LRU 的**字节**上限(条数上限之外再加一维) |
| `ASPERF_DATA_KEEP_DAYS` | 30 | 归档保留天数 |
| `ASPERF_DATA_KEEP_MAX` | 200 | 归档保留份数,超出删最旧 |

要点:

- **运行中的会话永不被淘汰、永不被清理**,即使超过 TTL 或份数上限;
- 每次访问 `/api/session`、`/api/data` 都会 `touch()` 刷新活跃时间,正在看的会话不会被踢;
- 服务启动时清理一次,之后每 5 分钟后台 housekeeping 线程再清理一次,启动日志打印删除清单与当前占用;
- 样本被滑窗丢弃后,前端用 `total - samples.length` 反推基准游标,发现服务端已丢弃则整体重置本地缓冲,**保证全局序号与时间轴连续**,不会出现曲线跳变。

## 性能优化(v3)

### 采集开销:四路错峰降频 + 值沿用

单次采样把整机与进程指标合并成**一条 adb shell**(分段标记 `===ASPERF_*===`),再按开销对昂贵子项错峰采集:

| 子项 | 常量 | 周期 | 单轮实测耗时 | 说明 |
| --- | --- | --- | --- | --- |
| `/proc/<pid>/fd` 计数 | `FD_EVERY` | 5 | ~0.45s | 目录项遍历,fork 最多 |
| `dumpsys meminfo <pkg>` | `PKGMEM_EVERY` | 3 | ~0.34s | binder 往返 |
| `/proc/<pid>/status` | `STATUS_EVERY` | 4 | ~0.29s | per-pid grep |
| `ps -A`(进程树) | `SELF_EVERY` | 7 | ~0.12s | 约 36KB 输出,拓扑变化慢 |

四个周期互质错峰,避免同一轮同时命中多个昂贵项。**非采样轮沿用上一次的值**,因此曲线不会出现空洞(实测 pkgmem / VmSwap / RSS 均为 N/N 全非空)。
另外把 `cat stat` 与 `cat io` 合并为一次调用,省掉一半 fork。

端到端效果(target interval = 1s,真机 Android 10):

```
实际采样间隔均值  3.06s → 2.31s(fd)→ 2.08s(pkgmem)→ 1.88s(status)→ 1.91s(含进程树剔除)
最快一轮 1.45s,相对最初约 -38%
```

### 传输与计算

- **gzip**:响应 >1KB 且客户端支持时压缩。`/api/session` 全量 **967768B → 111263B(-88.5%)**;`app.js` **44018B → 15010B(-66%)**。
- **ETag / 304**:静态资源用 `mtime-size` 生成 ETag,命中 `If-None-Match` 直接返回 **304 / 0 字节**。
- **四级 LRU 缓存**:静态资源、归档原文、会话 meta、统计结果。结果缓存键包含数据版本(运行中用样本数、归档用 mtime+size),不会读到旧统计。`/api/summary` **19.7ms → 1.6ms**,`/api/trend` 约 2×。归档缓存额外受**字节上限**约束(默认 96MB,按文件实际大小计量),单条超大也至少保留一份以免永远读不到。
- **增量协议**:`/api/session?since=&asince=` 只回传新样本与新告警;meta 提供轻量形态。
- **原子落盘**:归档先写 `.tmp` 再 `os.replace`,避免半截 JSON。

### 前端渲染

- Canvas 尺寸**单向流动**(只读父容器宽度),配合 `min-width:0`,根治图表无限延伸。
- 网格一律用 `auto-fill + minmax(固定下限, 1fr)`:卡片 **152px**、图表 **420px**。元素再多也只会换行,不会被压成极窄列导致标题/数值截断(`auto-fit + minmax(0,1fr)` 无下限是此前布局塌陷的根因)。≤900px 时图表强制单列。
- 图例**先排版后绘制**:按 `measureText` 预测行数(最多 3 行,超出记「+N」),再据此决定 `padT` 与画布高度,多序列(每核 CPU / PSS 分项)不再重叠截断,绘图区也不被挤压。
- 有界时间窗口 + 最多 240 点抽稀 + 3600 样本环形上限,长跑不泄漏。
- 进程表**行级 diff**(11 列逐格比较后才写 DOM)、事件委托、输入 debounce、sparkline 签名跳绘。
- 渲染调度三重保险:`requestAnimationFrame` + `document.hidden` 时同步渲染 + **250ms 兜底定时器**。修复了"切后台再回来界面永久冻结"(rAF 被暂停导致 pending 标志无法复位)的真实缺陷。

### 自适应轮询

数据拉取由固定 `setInterval` 改为 **`setTimeout` 链**,节奏由服务端与页面状态共同决定:

- 服务端在 meta 中下发 `next_poll_ms = clamp(500, 10000, max(interval×800, 本轮耗时×1.1))`,采集慢就自动放慢轮询,不再空转打请求;
- 页面切到后台降到 **30s** 一次,回到前台立即补一次(`schedulePoll(0)`);
- 网络失败按 **指数退避**(每次翻倍,上限 30s),恢复后立刻回到正常节奏;
- 用独立的 `polling` 布尔判活而非定时器句柄(`setTimeout` 回调期间句柄为空,旧判据会误判为已停止),杜绝重复调度与"停不下来"。

### 采集自身进程剔除

adb 链路上的 `adbd` 及其后代(`sh -c`、`top`、`process-tracker` 等)与被测应用同处 shell SELinux 上下文,**它们的 `/proc/<pid>/fd`、`io` 恰好可读**。若混入 Top 榜,会让"本设备 fd/io 不可用"的判定失效,并污染 CPU/内存排名。

做法:采集 `ps -A -o PID,PPID,ARGS` 构建完整进程树,以 `adbd` / `process-tracker` / 当前 shell 为根向下展开 4 层,得到 `_shell_pids` 并从进程列表中剔除(**不能用 grep 预过滤,否则中间 `sh -c` 层丢失会导致展开断链**)。

## UI

- 设计令牌 + **亮/暗双主题**(head 内联预置脚本,零闪烁;切换后图表与 sparkline 全量重绘)。
- 8 张指标卡带 **sparkline** 与**分级色条**(正常 / warn / bad,FPS 采用"越低越差"判定)。
- **曲线按需显示**:默认只画「整机 CPU」「内存占用」两张,其余 6 张(每核 CPU / 温度 / FPS 卡顿 / PSI / 应用 PSS / CPU 频率)由 chip 勾选;提供「全选」「仅核心」快捷键位。选择写入 `localStorage`,刷新后恢复;损坏或隐私模式下回落默认;至少保留一张,取消最后一张会 toast 拦截。隐藏的图**完全跳过绘制**(不计算序列、不回写 canvas 尺寸)。
- 历史汇总的 20+ 张系统卡标题允许两行完整显示(`min-height` 对齐),并带 `title` 全文提示,不再出现「整…」「内…」这类截断。
- 第 8 卡显示**采样健康度**:「实际间隔 X s · 目标 Y s」。
- Toast / 原生风格确认框 / 空态 / 骨架屏 / 粘性表头 / `prefers-reduced-motion`。
- 快捷键:`S` 开始或停止、`1`/`2`/`3` 切页签、`T` 切主题、`/` 聚焦进程过滤、`Esc` 关闭弹层(输入态与修饰键自动让路)。

## 已知限制

- 无 root 时 `ls /proc/<pid>/fd` 可能被 SELinux 拒绝,`fd_count` 会退化为 0;非本人进程同理。
- 部分机型 `scaling_cur_freq` 不可读,频率曲线为空。
- 不同 Android 版本 `top` 列名与 `dumpsys meminfo` 表头存在差异,已做回退解析(`top -b -n 1`),但极端定制 ROM 仍可能缺字段。
- `gfxinfo` 只对前台有渲染的包有效,后台应用无帧数据。
- `/proc/<pid>/io` 同样受 SELinux 限制,shell 用户无法读取其他进程的 IO 计数。
- 所有缺失字段在统计与报告层均按 `None` 处理(曲线断线而非补 0),不会污染均值。
- **读不到 ≠ 没负载**:`detect_unavailable()` 对 thermal / psi / freq / fd / proc_io / gfx / pkg_mem / samples 八类做结构化判定,输出 `{key,label,reason}`,在摘要、离线报告与前端「本设备不可用指标」折叠区三处显式说明原因。

## 质量验证

### 单元测试(离线,无需真机)

```bash
bash tools/perf/run_tests.sh        # 详细输出
bash tools/perf/run_tests.sh -q     # 精简输出
# 等价于: python3 -m unittest discover -s tools/perf/tests
```

脚本自动挑选 Python ≥3.8,**零第三方依赖**,当前 **56 例全绿**:

| 文件 | 例数 | 覆盖 |
|---|---|---|
| `tests/test_parsers.py` | 30 | `/proc/stat`、`/proc/<pid>/stat`(含 comm 带空格/括号)、meminfo、smaps_rollup、status、PSI、thermal、top 列名回退、gfxinfo、freq、计数器回绕钳制等解析层 |
| `tests/test_runtime.py` | 26 | 设备常量探测(16KB/250Hz、非法值回退、按 serial 缓存)、pid 注入过滤、`next_poll_ms` 上下限、LRU 条数+字节双限额、会话 TTL/数量淘汰(running 永不淘汰)、归档过期/份数清理(在册会话受保护)、`data_usage`、阈值标签与键一致性 |

所有 adb 调用以桩函数替换,归档清理用临时目录,**不会碰真实 `data/`**。

### 历史行为级验证

- v2 阶段用覆盖全部字段的 mock 会话做过端到端回归,**32 项断言全部通过**(会话列表 / 阈值 / 摘要完整性 / 区间切片 / 进程趋势 / CSV 列数与 BOM / 离线报告 SVG 与告警 / 双次对比 Δ / 静态资源)。
- v3 阶段改为**真机 + headless 行为级验证**:Chrome headless 加载真实页面并执行断言脚本,核对主题切换、页签与快捷键、输入态守卫、sparkline 尺寸自适应、卡片分级与阈值回落、Toast 层级、粘性表头、进程表行列数等 30 余项;并用 `curl -w` 量化 gzip / ETag / 缓存收益。
- v4 布局与显隐专项(headless 实测):1440px 下曲线两列(每张 431px)、760px 下单列(690px);默认仅 CPU/内存可见,其余 6 个 `chart-box` 为 `hidden` 且 canvas 无尺寸回写(证明零绘制开销);「全选」后 8 张全部绘制,8 序列的每核图图例换行、画布高度 140→153px;历史汇总 23 张卡最小宽度 162px、分 3 行、**截断数 0**;勾选持久化恢复、坏 JSON 回落默认、空选兜底均通过。
- v5 多进程对比与历史搜索专项(headless 实测 **51 项断言全绿、JS 错误 0**):后端 `name=a,b` 返回 2 条趋势(85 / 68 点,证明采样数不齐时仍正确对齐),单进程顶层 `name`/`points` 兼容不变;实时表 60 行 × 12 列,选 2 个进程后六图 series 均为 2、chips 2、计数 `2/8`、复选框与行高亮同步、时间并集 85 点、时钟基准正确;复选框点击、chips 移除、连点 12 行触发上限 8 + toast、「清空」归零全部符合预期;历史表 439 行 × 13 列,搜索 `com.jd` → 12/439 且全部命中,排序单调性(含换键交叉验证)通过,无匹配文案正确;历史多选六图 series 均为 2,`Esc` 关闭并清空。
- 真机长跑(Android 10 / 8 核)81 样本正常收尾,`error` 为空,自身进程零泄漏,降频字段全非空。
真机场景建议首次使用时抽验一次 `top` 列名与 thermal 单位。