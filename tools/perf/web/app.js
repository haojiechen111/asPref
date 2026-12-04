"use strict";
const $ = (id) => document.getElementById(id);
const api = async (p) => { const r = await fetch(p); return r.json(); };
const post = async (p, body) => {
  const r = await fetch(p, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  return r.json();
};
const fmt = (v, d = 1) => (v === null || v === undefined || Number.isNaN(v)) ? "-" : Number(v).toFixed(d);
const esc = (s) => String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

// ---------------- Tab ----------------
document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
  document.querySelectorAll(".tabpage").forEach((x) => x.classList.remove("active"));
  b.classList.add("active");
  $("tab-" + b.dataset.tab).classList.add("active");
  if (b.dataset.tab === "history") loadSessions();
  if (b.dataset.tab === "compare") fillCompareSelects();
}));

// ---------------- 图表 ----------------
const PALETTE = ["#4f8cff", "#34d399", "#fbbf24", "#ff5d5d", "#a78bfa", "#22d3ee", "#f472b6", "#fb923c"];
const chartState = new Map();   // canvasId -> {series, t0, unit}

function drawChart(canvas, series, opts) {
  opts = opts || {};
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 400, h = parseInt(canvas.getAttribute("height"), 10) || 140;
  canvas.width = w * dpr; canvas.height = h * dpr;
  canvas.style.height = h + "px";
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const padL = 40, padR = 8, padT = 16, padB = 18;
  const iw = Math.max(10, w - padL - padR), ih = Math.max(10, h - padT - padB);
  let maxV = opts.maxHint || 0, n = 0;
  series.forEach((s) => { n = Math.max(n, s.values.length); s.values.forEach((v) => { if (v != null && v > maxV) maxV = v; }); });
  if (maxV <= 0) maxV = 1;
  maxV *= 1.12;
  const minV = opts.zeroBase === false ? Math.min(...series.flatMap((s) => s.values.filter((v) => v != null))) : 0;
  const lo = Number.isFinite(minV) ? Math.min(0, minV) : 0;
  const span = Math.max(1e-6, maxV - lo);
  // 网格
  ctx.strokeStyle = "#263049"; ctx.fillStyle = "#8b94ab"; ctx.font = "10px system-ui"; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const y = padT + ih * i / 4;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
    ctx.fillText(fmt(maxV - span * i / 4, maxV < 10 ? 1 : 0), 4, y + 3);
  }
  const xs = (i) => padL + (n <= 1 ? iw / 2 : iw * i / (n - 1));
  const ys = (v) => padT + ih * (1 - (v - lo) / span);
  series.forEach((s, si) => {
    ctx.strokeStyle = s.color || PALETTE[si % PALETTE.length];
    ctx.lineWidth = 1.6; ctx.beginPath();
    let started = false;
    s.values.forEach((v, i) => {
      if (v == null) { started = false; return; }
      const x = xs(i), y = ys(v);
      if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
    });
    ctx.stroke();
  });
  // 图例
  let lx = padL;
  ctx.font = "10px system-ui";
  series.slice(0, 8).forEach((s, si) => {
    const c = s.color || PALETTE[si % PALETTE.length];
    ctx.fillStyle = c; ctx.fillRect(lx, 4, 8, 3);
    ctx.fillStyle = "#8b94ab";
    const label = s.name.length > 16 ? s.name.slice(-16) : s.name;
    ctx.fillText(label, lx + 11, 9);
    lx += 16 + ctx.measureText(label).width;
  });
  chartState.set(canvas.id, { series, n, padL, padT, iw, ih, xs, ys, unit: opts.unit || "", t0: opts.t0 || 0 });
}

// 游标 tooltip
const tip = $("tooltip");
document.querySelectorAll("canvas").forEach((cv) => {
  cv.addEventListener("mousemove", (e) => {
    const st = chartState.get(cv.id);
    if (!st || !st.n) { tip.style.display = "none"; return; }
    const rect = cv.getBoundingClientRect();
    const x = e.clientX - rect.left;
    let idx = Math.round((x - st.padL) / (st.iw || 1) * (st.n - 1));
    idx = Math.max(0, Math.min(st.n - 1, idx));
    const rows = st.series.map((s, si) => {
      const v = s.values[idx];
      const c = s.color || PALETTE[si % PALETTE.length];
      return `<div><span style="color:${c}">■</span> ${esc(s.name)}: <b>${fmt(v, 2)}</b>${esc(st.unit)}</div>`;
    }).join("");
    tip.innerHTML = `<div class="muted">#${idx}</div>${rows}`;
    tip.style.display = "block";
    tip.style.left = Math.min(window.innerWidth - 220, e.clientX + 14) + "px";
    tip.style.top = (e.clientY + 14) + "px";
  });
  cv.addEventListener("mouseleave", () => { tip.style.display = "none"; });
});

// ---------------- 设备 ----------------
async function loadDevices() {
  const d = await api("/api/devices");
  const sel = $("deviceSel");
  const cur = sel.value;
  sel.innerHTML = d.devices.map((s) => `<option value="${esc(s)}">${esc(s)}</option>`).join("")
    || '<option value="">无设备</option>';
  if (cur && d.devices.includes(cur)) sel.value = cur;
  $("devInfo").textContent = d.devices.length ? `adb: ${d.adb}` : `未检测到设备 · adb: ${d.adb || "未找到"}`;
}
$("refreshDev").addEventListener("click", loadDevices);

// ---------------- 阈值 ----------------
const TH_LABELS = {
  cpu_avg: "整机CPU均值 %", cpu_peak: "整机CPU峰值 %", mem_used_peak_pct: "内存占用峰值 %",
  temp_peak: "最高温度 °C", fps_min: "最低 FPS", janky_avg_pct: "平均卡顿率 %",
  proc_cpu_avg: "进程CPU均值 %(单核)", proc_rss_peak_mb: "进程RSS峰值 MB",
  psi_cpu_some_avg10: "CPU压力 avg10", psi_io_full_avg10: "IO阻塞 avg10",
};
let defaultTh = {};
async function initThresholds() {
  const r = await api("/api/thresholds");
  defaultTh = r.thresholds || {};
  $("thGrid").innerHTML = Object.keys(defaultTh).map((k) =>
    `<label>${esc(TH_LABELS[k] || k)}<input type="number" step="0.1" data-th="${k}" placeholder="${defaultTh[k]}"></label>`).join("");
}
$("thBtn").addEventListener("click", () => {
  const p = $("thPanel");
  p.style.display = p.style.display === "none" ? "block" : "none";
});
$("thReset").addEventListener("click", () => {
  document.querySelectorAll("[data-th]").forEach((i) => { i.value = ""; });
});
function collectThresholds() {
  const out = {};
  document.querySelectorAll("[data-th]").forEach((i) => {
    if (i.value !== "") out[i.dataset.th] = parseFloat(i.value);
  });
  return out;
}

// ---------------- 采集 ----------------
let sid = null, samples = [], since = 0, pollTimer = null, meta = null;

$("startBtn").addEventListener("click", async () => {
  const body = {
    serial: $("deviceSel").value, interval: +$("interval").value || 2,
    duration: +$("duration").value || 0, package: $("package").value.trim(),
    label: $("label").value.trim(), deep: $("deep").checked,
    top_n: +$("topN").value || 0, thresholds: collectThresholds(),
  };
  const r = await post("/api/start", body);
  if (r.error) { $("runState").textContent = "启动失败:" + r.error; return; }
  sid = r.id; samples = []; since = 0; meta = null;
  $("alertList").innerHTML = '<div class="muted">暂无告警</div>';
  $("startBtn").disabled = true; $("stopBtn").disabled = false;
  $("runState").textContent = "采集中 " + sid;
  clearInterval(pollTimer);
  pollTimer = setInterval(poll, 1000);
  poll();
});
$("stopBtn").addEventListener("click", async () => {
  if (!sid) return;
  await post("/api/stop", { id: sid });
  $("stopBtn").disabled = true;
  $("runState").textContent = "已停止,归档中…";
});

async function poll() {
  if (!sid) return;
  const r = await api(`/api/session?id=${encodeURIComponent(sid)}&since=${since}`);
  if (r.error) { $("runState").textContent = r.error; clearInterval(pollTimer); return; }
  meta = r.meta || meta || {};
  if (r.samples && r.samples.length) { samples = samples.concat(r.samples); since += r.samples.length; }
  renderLive();
  renderAlerts(meta.alerts || []);
  if (meta.status !== "running") {
    clearInterval(pollTimer); pollTimer = null;
    $("startBtn").disabled = false; $("stopBtn").disabled = true;
    $("runState").textContent = `${meta.status}${meta.error ? " · " + meta.error : ""} · 共 ${samples.length} 样本`;
    loadSessions();
  }
}

function memPct(m) {
  if (!m || !m.MemTotal || m.MemAvailable == null) return null;
  return (m.MemTotal - m.MemAvailable) * 100 / m.MemTotal;
}

function renderLive() {
  const last = samples[samples.length - 1];
  if (!last) return;
  const ct = last.cpu_total || {};
  $("cCpu").textContent = fmt(ct.total) + "%";
  $("cMem").textContent = fmt(memPct(last.mem)) + "%";
  const temps = (last.thermal || []).map((z) => z.temp);
  $("cTemp").textContent = temps.length ? fmt(Math.max(...temps)) + "°C" : "-";
  const g = last.gfx || {};
  $("cFps").textContent = g.fps_est != null ? fmt(g.fps_est) : "-";
  $("cJank").textContent = g.delta_janky_pct != null ? fmt(g.delta_janky_pct, 2) + "%" : "-";
  const pm = last.pkg_mem || {};
  $("cPss").textContent = pm.total_pss_kb ? fmt(pm.total_pss_kb / 1024) + "MB" : "-";
  $("cPsi").textContent = fmt((last.psi || {}).cpu_some_avg10, 2);
  const dur = samples.length > 1 ? samples[samples.length - 1].ts - samples[0].ts : 0;
  $("cN").textContent = `${samples.length} / ${fmt(dur, 0)}s`;

  const S = (fn) => samples.map(fn);
  drawChart($("chCpu"), [
    { name: "总占用", values: S((s) => (s.cpu_total || {}).total) },
    { name: "user", values: S((s) => (s.cpu_total || {}).user) },
    { name: "sys", values: S((s) => (s.cpu_total || {}).sys) },
    { name: "iowait", values: S((s) => (s.cpu_total || {}).iowait) },
  ], { maxHint: 100, unit: "%" });
  drawChart($("chMem"), [{ name: "内存占用", values: S((s) => memPct(s.mem)) }], { maxHint: 100, unit: "%" });
  const nc = Math.max(0, ...samples.map((s) => (s.cpu_cores || []).length));
  drawChart($("chCores"), Array.from({ length: Math.min(nc, 8) }, (_, i) => ({
    name: "core" + i, values: S((s) => (s.cpu_cores || [])[i]),
  })), { maxHint: 100, unit: "%" });
  drawChart($("chTemp"), [{ name: "最高温", values: S((s) => (s.thermal || []).length ? Math.max(...s.thermal.map((z) => z.temp)) : null) }], { unit: "°C" });
  drawChart($("chFps"), [
    { name: "FPS", values: S((s) => (s.gfx || {}).fps_est) },
    { name: "卡顿率%", values: S((s) => (s.gfx || {}).delta_janky_pct), color: "#ff5d5d" },
  ]);
  drawChart($("chPsi"), [
    { name: "cpu some", values: S((s) => (s.psi || {}).cpu_some_avg10) },
    { name: "memory some", values: S((s) => (s.psi || {}).memory_some_avg10) },
    { name: "io full", values: S((s) => (s.psi || {}).io_full_avg10) },
  ]);
  drawChart($("chPss"), [
    { name: "PSS总", values: S((s) => (s.pkg_mem || {}).total_pss_kb ? s.pkg_mem.total_pss_kb / 1024 : null) },
    { name: "Java堆", values: S((s) => kbMb((s.pkg_mem || {}).java_heap_kb)) },
    { name: "Native堆", values: S((s) => kbMb((s.pkg_mem || {}).native_heap_kb)) },
    { name: "图形", values: S((s) => kbMb((s.pkg_mem || {}).graphics_kb)) },
  ], { unit: "MB" });
  const nf = Math.max(0, ...samples.map((s) => (s.cpu_freq_mhz || []).length));
  drawChart($("chFreq"), Array.from({ length: Math.min(nf, 8) }, (_, i) => ({
    name: "cpu" + i, values: S((s) => (s.cpu_freq_mhz || [])[i]),
  })), { unit: "MHz" });
  renderProcTable();
}
const kbMb = (v) => (v == null ? null : v / 1024);

function renderAlerts(alerts) {
  $("alertCount").textContent = alerts.length ? `(${alerts.length})` : "";
  if (!alerts.length) return;
  const show = alerts.slice(-60).reverse();
  const t0 = samples.length ? samples[0].ts : 0;
  $("alertList").innerHTML = show.map((a) =>
    `<div class="alert-item ${a.level === "high" ? "high" : "mid"}">
      <span class="at">+${fmt(a.ts - t0, 0)}s</span><span>${esc(a.msg)}</span></div>`).join("");
}
$("alertClear").addEventListener("click", () => {
  $("alertList").innerHTML = '<div class="muted">已清空显示(数据仍保留)</div>';
});

// ---------------- 进程排行 + 下钻 ----------------
const PROC_SORT_KEY = { cpu: "cpu_norm", rss: "rss_kb", threads: "threads", fd_count: "fd_count", read_kbps: "read_kbps", write_kbps: "write_kbps" };
let drillName = null;

function renderProcTable() {
  const last = samples[samples.length - 1];
  if (!last) return;
  const kw = $("procFilter").value.trim().toLowerCase();
  const key = PROC_SORT_KEY[$("procSort").value] || "cpu_norm";
  let rows = (last.procs || []).slice();
  if (kw) rows = rows.filter((p) => (p.name || "").toLowerCase().includes(kw));
  rows.sort((a, b) => (b[key] || 0) - (a[key] || 0));
  $("procTable").querySelector("tbody").innerHTML = rows.slice(0, 60).map((p) => `
    <tr class="clickable${drillName === p.name ? " sel" : ""}" data-name="${esc(p.name)}">
      <td>${p.pid}</td><td title="${esc(p.args || "")}">${esc(p.name)}</td>
      <td>${fmt(p.cpu_norm != null ? p.cpu_norm : p.cpu)}</td><td>${fmt(p.cpu_sys)}</td>
      <td>${fmt((p.rss_kb || 0) / 1024)}</td><td>${p.threads == null ? "-" : p.threads}</td>
      <td>${p.fd_count == null ? "-" : p.fd_count}</td><td>${fmt(p.majflt_ps)}</td>
      <td>${fmt(p.read_kbps)}</td><td>${fmt(p.write_kbps)}</td><td>${esc(p.state || "-")}</td>
    </tr>`).join("") || '<tr><td colspan="11" class="muted">无数据</td></tr>';
  $("procTable").querySelectorAll("tr.clickable").forEach((tr) => {
    tr.addEventListener("click", () => openDrill(tr.dataset.name));
  });
}
$("procFilter").addEventListener("input", renderProcTable);
$("procSort").addEventListener("change", renderProcTable);

async function openDrill(name) {
  drillName = name;
  $("drillPanel").style.display = "block";
  $("drillTitle").textContent = "进程趋势:" + name;
  renderProcTable();
  await refreshDrill();
}
async function refreshDrill() {
  if (!drillName || !sid) return;
  const r = await api(`/api/trend?id=${encodeURIComponent(sid)}&name=${encodeURIComponent(drillName)}`);
  const pts = r.points || [];
  const V = (k) => pts.map((p) => p[k]);
  drawChart($("dCpu"), [{ name: "CPU%(单核)", values: V("cpu") }], { unit: "%" });
  drawChart($("dRss"), [{ name: "RSS MB", values: V("rss_mb") }], { unit: "MB" });
  drawChart($("dThr"), [
    { name: "线程数", values: V("threads") },
    { name: "FD数", values: V("fd_count") },
  ]);
  drawChart($("dIo"), [
    { name: "读 KB/s", values: V("read_kbps") },
    { name: "写 KB/s", values: V("write_kbps") },
    { name: "主缺页/s", values: V("majflt_ps"), color: "#ff5d5d" },
  ]);
}
$("drillClose").addEventListener("click", () => {
  $("drillPanel").style.display = "none"; drillName = null; renderProcTable();
});
setInterval(() => { if (pollTimer && drillName) refreshDrill(); }, 3000);

// ---------------- 历史 ----------------
const SYS_LABELS = {
  cpu_avg: "整机CPU均值 %", cpu_peak: "整机CPU峰值 %", cpu_p95: "整机CPU P95 %",
  iowait_avg: "iowait均值 %", mem_used_avg_pct: "内存占用均值 %", mem_used_peak_pct: "内存占用峰值 %",
  temp_peak: "最高温度 °C", temp_avg: "平均温度 °C", fps_avg: "FPS均值", fps_min: "FPS最低",
  fps_p5: "FPS P5", janky_avg_pct: "平均卡顿率 %", janky_peak_pct: "峰值卡顿率 %",
  frame_p95_ms: "帧耗时P95 ms", frame_p99_ms: "帧耗时P99 ms",
  psi_cpu_some_avg10: "CPU压力avg10", psi_io_full_avg10: "IO阻塞avg10", psi_memory_some_avg10: "内存压力avg10",
  pkg_pss_avg_mb: "应用PSS均值 MB", pkg_pss_peak_mb: "应用PSS峰值 MB",
  pkg_java_peak_mb: "Java堆峰值 MB", pkg_native_peak_mb: "Native堆峰值 MB", pkg_graphics_peak_mb: "图形内存峰值 MB",
};
let allSessions = [], curSumId = null;

async function loadSessions() {
  const r = await api("/api/sessions");
  allSessions = r.sessions || [];
  $("sessTable").querySelector("tbody").innerHTML = allSessions.map((s) => `
    <tr>
      <td>${esc(s.id)}</td><td>${esc(s.label || "-")}</td><td>${esc(s.serial)}</td>
      <td>${esc(s.package || "-")}</td><td>${fmt(s.interval, 1)}s</td><td>${s.sample_count}</td>
      <td><span class="badge ${esc(s.status)}">${esc(s.status)}</span></td>
      <td>${esc(s.started_at || "")}</td>
      <td><button class="linkbtn" onclick="showSummary('${esc(s.id)}')">分析</button>
          <button class="linkbtn danger" onclick="delSession('${esc(s.id)}')">删除</button></td>
    </tr>`).join("") || '<tr><td colspan="9" class="muted">暂无会话</td></tr>';
  fillCompareSelects();
}
$("refreshSessions").addEventListener("click", loadSessions);

window.delSession = async (id) => {
  if (!confirm("删除会话 " + id + "?")) return;
  await post("/api/delete", { id });
  if (curSumId === id) { $("summaryPanel").style.display = "none"; curSumId = null; }
  loadSessions();
};

function rangeParams() {
  const a = parseFloat($("rangeStart").value), b = parseFloat($("rangeEnd").value);
  let q = "";
  if (!Number.isNaN(a)) q += "&start=" + a;
  if (!Number.isNaN(b)) q += "&end=" + b;
  return q;
}

window.showSummary = async (id) => {
  curSumId = id;
  document.querySelector('.tab[data-tab="history"]').click();
  const q = rangeParams();
  const s = await api(`/api/summary?id=${encodeURIComponent(id)}${q}`);
  if (s.error) { alert(s.error); return; }
  $("summaryPanel").style.display = "block";
  $("sumTitle").textContent = `${s.meta.label || s.meta.id} · ${s.sample_count}样本 / ${fmt(s.duration_s, 1)}s · ${s.ncpu || "?"}核`;
  $("exportLink").href = `/api/export?id=${encodeURIComponent(id)}${q}`;
  $("csvLink").href = `/api/csv?id=${encodeURIComponent(id)}${q}`;
  renderVerdict(s.verdict);
  $("sumSystem").innerHTML = Object.keys(s.system).map((k) =>
    `<div class="card"><div class="k">${esc(SYS_LABELS[k] || k)}</div><div class="v">${fmt(s.system[k], 2)}</div></div>`).join("");
  const v = s.verdict || {};
  $("checkTable").querySelector("tbody").innerHTML = (v.checks || []).map((c) => `
    <tr><td>${esc(c.label)}</td><td>${fmt(c.value, 2)}</td>
        <td>${esc(c.op)} ${fmt(c.limit, 2)}</td>
        <td class="res-${c.result}">${{ pass: "通过", warn: "预警", fail: "超标" }[c.result] || c.result}</td></tr>`).join("")
    || '<tr><td colspan="4" class="muted">无检查项</td></tr>';
  $("sumProcTable").querySelector("tbody").innerHTML = (s.processes || []).map((p) => `
    <tr><td title="${esc(p.name)}">${esc(p.name)}</td>
      <td>${fmt(p.cpu_avg)}</td><td>${fmt(p.cpu_peak)}</td><td>${fmt(p.cpu_sys_avg)}</td>
      <td>${fmt(p.rss_avg_mb)}</td><td>${fmt(p.rss_peak_mb)}</td><td>${fmt(p.rss_growth_mb)}</td>
      <td>${p.threads_peak == null ? "-" : p.threads_peak}</td><td>${p.fd_peak == null ? "-" : p.fd_peak}</td>
      <td>${fmt(p.read_kbps_avg)}</td><td>${fmt(p.write_kbps_avg)}</td>
      <td>${p.restart_hint ? '<span class="down">是</span>' : "否"}</td></tr>`).join("")
    || '<tr><td colspan="12" class="muted">无进程数据</td></tr>';
};

function verdictBadge(v, tag) {
  if (!v) return "";
  return `<span class="verdict-badge ${esc(v.level)}">${esc(tag)} ${esc(v.text)} · 超标${v.fail_count} 预警${v.warn_count}</span>`;
}
function renderVerdict(v) {
  if (!v) { $("verdictBox").innerHTML = ""; return; }
  const notes = (v.notes || []).map((n) => `<li>${esc(n)}</li>`).join("");
  const leaks = (v.leak_suspects || []).map((l) => {
    const t = (l && typeof l === "object")
      ? `${l.name} 首尾增长 ${fmt(l.growth_mb, 1)} MB` : String(l);
    return `<li>疑似内存持续增长:${esc(t)}</li>`;
  }).join("");
  const unavail = (v.unavailable || []).map((u) =>
    `<li><b>${esc(u.label)}</b>:${esc(u.reason)}</li>`).join("");
  $("verdictBox").innerHTML = verdictBadge(v, "准入结论")
    + ((notes || leaks) ? `<ul class="notes">${notes}${leaks}</ul>` : "")
    + (unavail ? `<details class="unavail"><summary>本设备不可用指标 ${v.unavailable.length} 项(非采集失败)</summary><ul class="notes">${unavail}</ul></details>` : "");
}
$("rangeApply").addEventListener("click", () => { if (curSumId) showSummary(curSumId); });

// ---------------- 对比 ----------------
function fillCompareSelects() {
  const opts = allSessions.map((s) => `<option value="${esc(s.id)}">${esc(s.label || s.id)}</option>`).join("");
  ["cmpA", "cmpB"].forEach((id) => {
    const cur = $(id).value;
    $(id).innerHTML = opts || '<option value="">无会话</option>';
    if (cur) $(id).value = cur;
  });
}
function deltaCell(d) {
  if (d == null) return "<td>-</td>";
  const cls = d > 0 ? "up" : (d < 0 ? "down" : "");
  return `<td class="${cls}">${d > 0 ? "+" : ""}${fmt(d, 2)}</td>`;
}
$("cmpBtn").addEventListener("click", async () => {
  const a = $("cmpA").value, b = $("cmpB").value;
  if (!a || !b || a === b) { alert("请选择两个不同的会话"); return; }
  const r = await api(`/api/compare?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`);
  if (r.error) { alert(r.error); return; }
  $("cmpResult").style.display = "block";
  $("cmpVerdict").innerHTML = verdictBadge(r.verdict_a, "A") + verdictBadge(r.verdict_b, "B");
  $("cmpSysTable").querySelector("tbody").innerHTML = Object.keys(r.system).map((k) => {
    const x = r.system[k];
    return `<tr><td>${esc(SYS_LABELS[k] || k)}</td><td>${fmt(x.a, 2)}</td><td>${fmt(x.b, 2)}</td>${deltaCell(x.delta)}</tr>`;
  }).join("");
  $("cmpProcTable").querySelector("tbody").innerHTML = (r.processes || []).map((p) => {
    const d = (k) => deltaCell((p[k] || {}).delta);
    return `<tr><td title="${esc(p.name)}">${esc(p.name)}${p.status !== "both" ? ' <span class="muted">(' + esc(p.status) + ")</span>" : ""}</td>
      ${d("cpu_avg")}${d("cpu_peak")}
      ${d("rss_avg_mb")}${d("rss_peak_mb")}
      ${d("threads_peak")}${d("fd_peak")}
      ${d("write_kbps_avg")}</tr>`;
  }).join("") || '<tr><td colspan="8" class="muted">无进程数据</td></tr>';
});

// ---------------- 初始化 ----------------
(async function init() {
  await loadDevices();
  await initThresholds();
  await loadSessions();
  setInterval(loadDevices, 15000);
  window.addEventListener("resize", () => { if (samples.length) renderLive(); });
})();