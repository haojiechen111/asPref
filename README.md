# asPerfUtils

Android 性能采集与分析工具集。**纯 Python + 原生 JS,零第三方依赖、免 root、免推送二进制**,全部数据来自 `adb shell`。

> 本仓库不含 Android App 模块。根目录的 Gradle 文件仅用于 IDE 工程识别,不声明任何插件与依赖。

## 快速开始

前置条件:**Python 3.8+** 与 **adb**(platform-tools)。无需 pip 安装、无需编译。

| 平台 | 启动方式 |
|---|---|
| macOS | Finder 双击 `tools/perf/start_perf.command`,或终端 `bash tools/perf/start_perf.sh` |
| Windows | 双击 `tools/perf/start_perf.bat` |
| Linux | `bash tools/perf/start_perf.sh` |
| 任意平台 | `python3 tools/perf/server.py --port 8765 --open-browser` |

浏览器打开 <http://127.0.0.1:8765>。默认只监听回环地址,不对外暴露;重复启动会自动复用已有实例。

## 能做什么

- **实时采集**:整机 CPU / 每核 CPU / 内存 / 温度 / FPS 与卡顿 / PSI 压力 / 应用 PSS 分项 / CPU 频率,8 张指标卡 + 8 张多序列曲线 + 实时告警流 + 可排序过滤的进程表,支持最多 8 个进程同图对比。
- **历史会话**:统计摘要、准入判定(通过 / 有风险 / 不通过)、逐项阈值核对、进程明细搜索与排序、区间统计,一键导出离线 HTML 报告或 CSV。
- **双次对比**:A/B 两次会话的整机指标 Δ 与按进程名对齐的 Δ 表,用于版本前后回归。

## 目录结构

```
tools/perf/
├── server.py                    # 采集 + 统计 + HTTP 服务(单文件)
├── start_perf.sh/.command/.bat  # 各平台启动入口
├── run_tests.sh                 # 单测入口(零依赖)
├── tests/                       # 解析层 + 运行时治理单测
├── web/                         # index.html / app.js / style.css(原生,无构建)
├── data/{id}.json               # 会话归档(已 gitignore)
└── README.md                    # 完整文档:指标口径 / API / 治理参数 / 优化细节
```

## 测试

```bash
bash tools/perf/run_tests.sh        # 详细输出
bash tools/perf/run_tests.sh -q     # 精简输出
```

自动挑选 Python ≥3.8,当前 **56 例全绿**,覆盖 `/proc` 与 `dumpsys` 解析层、设备常量探测、pid 注入防护、轮询节流、缓存限额与归档保留策略。全程使用桩函数与临时目录,**不需要真机、不会改动真实归档**。

## 长跑与资源治理

样本滑窗上限、会话空闲淘汰、归档缓存字节限额、归档天数/份数保留均可通过环境变量调整(`ASPERF_MAX_SAMPLES` / `ASPERF_SESSION_TTL` / `ASPERF_MAX_SESSIONS` / `ASPERF_ARCHIVE_CACHE_MB` / `ASPERF_DATA_KEEP_DAYS` / `ASPERF_DATA_KEEP_MAX`,设 `0` 关闭对应策略)。运行中的会话永不被淘汰或清理。

## 更多文档

指标口径(CPU 三套口径的区别、真实墙钟 Δt、PID 复用保护)、完整 HTTP API、阈值默认值与判定规则、采集降频与缓存/gzip 收益实测、已知限制等,见 **[tools/perf/README.md](tools/perf/README.md)**。