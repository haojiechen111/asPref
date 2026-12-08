"use strict";
const $ = (id) => document.getElementById(id);
// ---------------- 统一网络层 / 轻提示 ----------------
let lastNetErr = 0;
function toast(msg, type) {
  let box = $("toastBox");
  if (!box) { box = document.createElement("div"); box.id = "toastBox"; box.className = "toast-box"; document.body.appendChild(box); }
  const el = document.createElement("div");
  el.className = "toast " + (type || "info");
  el.textContent = String(msg == null ? "" : msg);
  box.appendChild(el);
  setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 260); }, type === "error" ? 5200 : 2800);
  while (box.children.length > 4) box.firstChild.remove();
}
async function request(p, opt) {
  let r;
  try { r = await fetch(p, opt); }
  catch (e) {
    const now = Date.now();
    if (now - lastNetErr > 8000) { lastNetErr = now; toast("无法连接本地服务,请确认 ASPerf 仍在运行", "error"); }
    return { error: "network" };
  }
  let j = null;
  try { j = await r.json(); } catch (e) { j = null; }
  if (!r.ok) return Object.assign({ error: "HTTP " + r.status }, j || {});
  return j || {};
}
const api = (p) => request(p);
const post = (p, body) => request(p, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
});
// 自定义确认框(替代原生 confirm,风格统一且不阻塞渲染线程)
function confirmDialog(text, okText) {
  return new Promise((resolve) => {
    const mask = document.createElement("div");
    mask.className = "modal-mask";
    mask.innerHTML = '<div class="modal"><div class="modal-t">' + esc(text) + '</div>'
      + '<div class="modal-a"><button class="ghost" data-act="no">取消</button>'
      + '<button class="danger" data-act="yes">' + esc(okText || "确定") + "</button></div></div>";
    const done = (v) => { mask.remove(); document.removeEventListener("keydown", onKey); resolve(v); };
    const onKey = (e) => { if (e.key === "Escape") done(false); if (e.key === "Enter") done(true); };
    mask.addEventListener("click", (e) => {
      const b = e.target.closest("[data-act]");
      if (b) done(b.dataset.act === "yes"); else if (e.target === mask) done(false);
    });
    document.addEventListener("keydown", onKey);
    document.body.appendChild(mask);
    const btn = mask.querySelector('[data-act="yes"]'); if (btn) btn.focus();
  });
}
const debounce = (fn, ms) => { let t = null; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
const fmt = (v, d = 1) => (v === null || v === undefined || Number.isNaN(v)) ? "-" : Number(v).toFixed(d);
const esc = (s) => String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
// 时间展示:后端 started_at/stopped_at 是 Unix 秒(浮点),一律转成本地可读时间,不裸露时间戳。
const pad2 = (n) => String(n).padStart(2, "0");
function fmtClock(sec, withDate) {
  const t = Number(sec);
  if (!Number.isFinite(t) || t <= 0) return "-";
  const d = new Date(t * 1000);
  const hms = pad2(d.getHours()) + ":" + pad2(d.getMinutes()) + ":" + pad2(d.getSeconds());
  if (!withDate) return hms;
  return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate()) + " " + hms;
}
// 图表 X 轴刻度用的真实时钟:始终带小时(HH:mm:ss),避免只显示分秒时看不出是几点;
// 窗口超过 10 分钟时省略秒(HH:mm),防止标签过长重叠。
function fmtAxis(sec, spanSec) {
  const t = Number(sec);
  if (!Number.isFinite(t) || t <= 0) return "-";
  const d = new Date(t * 1000);
  const hm = pad2(d.getHours()) + ":" + pad2(d.getMinutes());
  return (spanSec != null && spanSec > 600) ? hm : hm + ":" + pad2(d.getSeconds());
}

// ---------------- 多选对比状态(前置声明) ----------------
// switchTab / applyTheme / showSummary 都会读写这些状态,而它们的调用点可能早于
// 各自功能区块的求值(如 init() 首屏调用 applyTheme)。若声明留在后面的区块里会触发
// TDZ ReferenceError,故统一提到最前面。
const DRILL_MAX = 8;              // 多选上限
const drillSet = new Set();       // 实时页已勾选进程名(有序,决定配色与图例顺序)
let drillBusy = false, drillSig = "", drillPending = false;
const histSet = new Set();        // 历史页已勾选进程名
let histBusy = false, histSig = "", histPending = false;

// ---------------- Tab ----------------
const TAB_ORDER = ["collect", "history", "compare"];
function switchTab(name) {
  const b = document.querySelector('.tab[data-tab="' + name + '"]');
  if (!b || b.classList.contains("active")) return;
  document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
  document.querySelectorAll(".tabpage").forEach((x) => x.classList.remove("active"));
  b.classList.add("active");
  $("tab-" + name).classList.add("active");
  if (name === "history") loadSessions();
  if (name === "compare") fillCompareSelects();
  // 切回任一页时补一次绘制:隐藏期间容器宽度为 0,画布尺寸需要重新测量。
  // 历史页的多进程对比图同样需要按新宽度重绘,否则回到该页会看到尺寸错位的旧图。
  if (name === "collect") { scheduleRender(); if (drillSet.size) { drillSig = ""; refreshDrill(); } }
  if (name === "history" && histSet.size) { histSig = ""; refreshHistDrill(); }
}
document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));

// ---------------- 主题 ----------------
// head 内联脚本已在首屏落定 dataset.theme(避免闪烁),这里只负责切换与持久化。
function applyTheme(t, persist) {
  document.documentElement.dataset.theme = t;
  if (persist) { try { localStorage.setItem("asperf.theme", t); } catch (e) { /* 隐私模式忽略 */ } }
  const btn = $("themeBtn");
  if (btn) { btn.textContent = t === "light" ? "◑" : "◐"; btn.title = "切换主题(T)· 当前" + (t === "light" ? "亮色" : "暗色"); }
  // chartTheme() 以 dataset.theme 为缓存键,主题变化后自动失效重建配色;
  // sparkline 的颜色已烘焙进像素,必须清签名缓存强制重绘。
  _sparkSig.clear();
  scheduleRender();
  // 多进程对比图的网格/坐标轴颜色同样已烘焙进像素,主题切换后必须强制重绘
  if (drillSet.size) { drillSig = ""; refreshDrill(); }
  if (histSet.size) { histSig = ""; refreshHistDrill(); }
}
function toggleTheme() {
  applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light", true);
}
$("themeBtn").addEventListener("click", toggleTheme);

// ---------------- 图表 ----------------
const PALETTE = ["#4f8cff", "#34d399", "#fbbf24", "#ff5d5d", "#a78bfa", "#22d3ee", "#f472b6", "#fb923c"];
const chartState = new Map();   // canvasId -> {series, t0, unit}

// 图表配色统一读取 CSS 设计令牌(支持亮/暗主题切换),按主题缓存避免每帧 getComputedStyle
let _themeKey = "", _chartTheme = null;
function chartTheme() {
  const key = document.documentElement.dataset.theme || "dark";
  if (_chartTheme && _themeKey === key) return _chartTheme;
  const cs = getComputedStyle(document.documentElement);
  const pick = (n, d) => (cs.getPropertyValue(n) || "").trim() || d;
  _themeKey = key;
  _chartTheme = {
    grid: pick("--line", "#263049"), axis: pick("--muted", "#8b94ab"),
    tick: pick("--tick", "#6b7590"), fg: pick("--fg", "#e8ecf5"),
  };
  return _chartTheme;
}

// 画布尺寸只由「父容器」决定,绝不读 canvas 自身宽度:
// canvas 是替换元素,其 width 属性会参与 grid/flex 的 min-content 计算,
// 一旦用 clientWidth 回写 width 就会形成正反馈,列宽被无限撑大(图表越跑越长)。
function chartSize(canvas) {
  const host = canvas.parentElement;
  const cs = host ? getComputedStyle(host) : null;
  const padX = cs ? (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0) : 0;
  const avail = host ? host.clientWidth - padX : 0;
  const w = Math.max(160, Math.floor(avail || 400));
  const h = parseInt(canvas.dataset.h || canvas.getAttribute("height"), 10) || 140;
  return { w, h };
}

// 图例排版:按画布宽度自动换行,最多 3 行;超出部分以 "+N" 汇总,绝不重叠或截断。
function layoutLegend(ctx, series, w) {
  ctx.font = "10px system-ui";
  const left = 40, right = 8, maxW = Math.max(40, w - left - right);
  const items = [];
  let x = left, row = 0, more = 0;
  for (let i = 0; i < series.length; i++) {
    const s = series[i];
    const label = s.name.length > 18 ? s.name.slice(-18) : s.name;
    const bw = 11 + ctx.measureText(label).width + 12;
    if (x + bw > left + maxW && x > left) { row++; x = left; }
    if (row >= 3) { more = series.length - i; break; }
    items.push({ x, y: 9 + row * 13, label, color: s.color || PALETTE[i % PALETTE.length] });
    x += bw;
  }
  return { items, rows: Math.min(3, row + 1), more, lastY: 9 + Math.min(2, row) * 13 };
}

function drawChart(canvas, series, opts) {
  opts = opts || {};
  if (!canvas.dataset.h) canvas.dataset.h = canvas.getAttribute("height") || "140";
  const dpr = window.devicePixelRatio || 1;
  const { w, h } = chartSize(canvas);
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  // 图例先排版:按可用宽度自动换行,行数决定画布高度与顶部留白 —— 不再截断/重叠。
  const legend = layoutLegend(ctx, series, w);
  const hh = h + Math.max(0, legend.rows - 1) * 13;   // 多行图例时按需增高,不挤压绘图区
  const bw = Math.round(w * dpr), bh = Math.round(hh * dpr);
  if (canvas.width !== bw) canvas.width = bw;
  if (canvas.height !== bh) canvas.height = bh;
  canvas.style.width = w + "px";
  canvas.style.height = hh + "px";
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, hh);
  const padL = 40, padR = 8, padT = 10 + legend.rows * 13, padB = 22;
  const iw = Math.max(10, w - padL - padR), ih = Math.max(10, h - padT - padB);
  let maxV = opts.maxHint || 0, n = 0;
  series.forEach((s) => { n = Math.max(n, s.values.length); s.values.forEach((v) => { if (v != null && v > maxV) maxV = v; }); });
  if (maxV <= 0) maxV = 1;
  maxV *= 1.12;
  const minV = opts.zeroBase === false ? Math.min(...series.flatMap((s) => s.values.filter((v) => v != null))) : 0;
  const lo = Number.isFinite(minV) ? Math.min(0, minV) : 0;
  const span = Math.max(1e-6, maxV - lo);
  // 网格
  const TH = chartTheme();
  ctx.strokeStyle = TH.grid; ctx.fillStyle = TH.axis; ctx.font = "10px system-ui"; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const y = padT + ih * i / 4;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
    ctx.fillText(fmt(maxV - span * i / 4, maxV < 10 ? 1 : 0), 4, y + 3);
  }
  // X 轴按「时间窗口」等分,而不是按点数铺开:窗口固定,曲线向左滚动
  const times = opts.times || null;
  const wall0 = Number.isFinite(opts.wall0) ? opts.wall0 : null;   // 相对时间 0 对应的 Unix 秒
  const tEnd = opts.winEnd != null ? opts.winEnd
    : (times && times.length ? times[times.length - 1] : (n - 1));
  const tStart = opts.t0 != null ? opts.t0 : (times && times.length ? times[0] : 0);
  const tSpan = Math.max(1e-6, tEnd - tStart);
  const xs = times
    ? (i) => padL + iw * ((times[i] - tStart) / tSpan)
    : (i) => padL + (n <= 1 ? iw / 2 : iw * i / (n - 1));
  const ys = (v) => padT + ih * (1 - (v - lo) / span);
  // 时间刻度
  ctx.fillStyle = TH.tick;
  for (let i = 0; i <= 3; i++) {
    const tv = tStart + tSpan * i / 3;
    const x = padL + iw * i / 3;
    // X 轴一律显示真实时钟(HH:mm:ss / mm:ss),不再显示相对秒数或时间戳
    const lab = times
      ? (wall0 != null ? fmtAxis(wall0 + tv, tSpan) : fmt(tv, 0) + "s")
      : "#" + Math.round(tv);
    const lw = ctx.measureText(lab).width;
    ctx.fillText(lab, Math.min(w - padR - lw, Math.max(padL - 6, x - lw / 2)), hh - 6);
  }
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
  // 图例:按预排版结果逐行绘制,全部序列都可见(不再 slice 截断)
  ctx.font = "10px system-ui";
  legend.items.forEach((it) => {
    ctx.fillStyle = it.color; ctx.fillRect(it.x, it.y - 5, 8, 3);
    ctx.fillStyle = TH.axis; ctx.fillText(it.label, it.x + 11, it.y);
  });
  if (legend.more) {
    ctx.fillStyle = TH.tick;
    ctx.fillText("+" + legend.more, w - padR - ctx.measureText("+" + legend.more).width, legend.lastY);
  }
  // 空数据占位:居中提示,而不是留一张只有网格的图让人误以为「没画出来」
  if (opts.empty || !n) {
    ctx.fillStyle = TH.tick;
    ctx.font = "11px system-ui";
    const msg = opts.empty || "暂无数据";
    const mw = ctx.measureText(msg).width;
    ctx.fillText(msg, Math.max(padL, padL + (iw - mw) / 2), padT + ih / 2);
  }
  chartState.set(canvas.id, {
    series, n, padL, padT, iw, ih, xs, ys, unit: opts.unit || "",
    times, tStart, tSpan, offset: opts.offset || 0, wall0,
  });
}

// ---------------- 卡片 sparkline ----------------
// 极简单折线 + 渐变填充,无坐标轴/图例。宽度同样只由父容器决定(见 chartSize),
// 且只在尺寸变化时回写 width/height,避免每帧重设画布导致的清空与重排开销。
const _sparkSig = new Map();   // canvasId -> "w|h|n|last",内容未变则跳过绘制
function drawSpark(canvas, values, color) {
  if (!canvas) return;
  const n = values.length;
  const sig0 = n ? (n + "|" + values[n - 1]) : "0";
  const dpr = window.devicePixelRatio || 1;
  const host = canvas.parentElement;
  const cs = host ? getComputedStyle(host) : null;
  const padX = cs ? (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0) : 0;
  const w = Math.max(40, Math.floor((host ? host.clientWidth - padX : 0) || 120));
  const h = parseInt(canvas.dataset.h || canvas.getAttribute("height"), 10) || 22;
  if (!canvas.dataset.h) canvas.dataset.h = String(h);
  const sig = w + "|" + h + "|" + sig0 + "|" + color;
  if (_sparkSig.get(canvas.id) === sig) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;                            // 拿不到上下文时不写签名,下次仍会重试
  _sparkSig.set(canvas.id, sig);
  const bw = Math.round(w * dpr), bh = Math.round(h * dpr);
  if (canvas.width !== bw) canvas.width = bw;
  if (canvas.height !== bh) canvas.height = bh;
  canvas.style.width = w + "px"; canvas.style.height = h + "px";
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const vals = values.filter((v) => v != null && Number.isFinite(v));
  if (vals.length < 2) return;
  let lo = Infinity, hi = -Infinity;
  for (const v of vals) { if (v < lo) lo = v; if (v > hi) hi = v; }
  const span = Math.max(1e-6, hi - lo);
  const pad = 2, ih = h - pad * 2;
  const xs = (i) => (n <= 1 ? w / 2 : w * i / (n - 1));
  const ys = (v) => pad + ih * (1 - (v - lo) / span);
  ctx.beginPath();
  let started = false, firstX = 0, lastX = 0;
  values.forEach((v, i) => {
    if (v == null || !Number.isFinite(v)) { started = false; return; }
    const x = xs(i), y = ys(v);
    if (!started) { ctx.moveTo(x, y); started = true; if (!firstX) firstX = x; } else ctx.lineTo(x, y);
    lastX = x;
  });
  ctx.strokeStyle = color; ctx.lineWidth = 1.3; ctx.lineJoin = "round"; ctx.stroke();
  ctx.lineTo(lastX, h); ctx.lineTo(firstX, h); ctx.closePath();
  ctx.globalAlpha = .16; ctx.fillStyle = color; ctx.fill(); ctx.globalAlpha = 1;
}

// ---------------- 卡片阈值着色 ----------------
// lowerIsBad=true 表示「越低越差」(FPS)。达到阈值 80% 预警、超阈值超标。
const _cardLv = new Map();
function setCardLevel(id, level) {
  if (_cardLv.get(id) === level) return;      // 等级未变不写 DOM
  _cardLv.set(id, level);
  const el = $(id);
  if (el) el.className = "card" + (level ? " lv-" + level : "");
}
function levelOf(v, limit, lowerIsBad) {
  if (v == null || !Number.isFinite(v) || !(limit > 0)) return "";
  if (lowerIsBad) return v <= limit ? "bad" : (v <= limit * 1.2 ? "warn" : "");
  return v >= limit ? "bad" : (v >= limit * 0.8 ? "warn" : "");
}
function thVal(k, def) {
  const el = document.querySelector('[data-th="' + k + '"]');
  const v = el && el.value !== "" ? parseFloat(el.value) : NaN;
  return Number.isFinite(v) ? v : (defaultTh[k] != null ? defaultTh[k] : def);
}

// 游标 tooltip
const tip = $("tooltip");
document.querySelectorAll("canvas:not(.spark)").forEach((cv) => {
  cv.addEventListener("mousemove", (e) => {
    const st = chartState.get(cv.id);
    // 空图/占位图(n=0)不弹 tooltip;times 与 series 长度不一致时同样放弃,避免读到 undefined
    if (!st || !st.n || !st.series.length) { tip.style.display = "none"; return; }
    const rect = cv.getBoundingClientRect();
    const x = e.clientX - rect.left;
    let idx;
    if (st.times && st.times.length) {
      const tv = st.tStart + (x - st.padL) / (st.iw || 1) * st.tSpan;
      idx = 0; let best = Infinity;
      for (let i = 0; i < st.times.length; i++) {
        const d = Math.abs(st.times[i] - tv);
        if (d < best) { best = d; idx = i; }
      }
    } else {
      idx = Math.round((x - st.padL) / (st.iw || 1) * (st.n - 1));
    }
    idx = Math.max(0, Math.min(st.n - 1, idx));
    const rows = st.series.map((s, si) => {
      const v = s.values[idx];
      const c = s.color || PALETTE[si % PALETTE.length];
      // 多进程对比时某进程在该时刻可能缺点(填 null),显式标注「无采样」而不是显示 "-" 让人误判为 0
      const val = v == null ? '<span class="muted">无采样</span>' : `<b>${fmt(v, 2)}</b>${esc(st.unit)}`;
      const nm = s.full || s.name;
      return `<div title="${esc(nm)}"><span style="color:${c}">■</span> ${esc(nm)}: ${val}</div>`;
    }).join("");
    // tooltip 头部给真实时间(带日期),相对秒数作为辅助信息保留
    const head = st.times
      ? (st.wall0 != null
        ? `${esc(fmtClock(st.wall0 + st.times[idx], true))} <span class="muted">(+${fmt(st.times[idx], 1)}s · #${st.offset + idx})</span>`
        : `+${fmt(st.times[idx], 1)}s · #${st.offset + idx}`)
      : `#${st.offset + idx}`;
    tip.innerHTML = `<div class="muted">${head}</div>${rows}`;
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
// 中文标签由后端 /api/thresholds 下发(单一来源);此处仅作离线兜底。
let TH_LABELS = {};
let defaultTh = {};
async function initThresholds() {
  const r = await api("/api/thresholds");
  defaultTh = r.thresholds || {};
  if (r.labels && Object.keys(r.labels).length) TH_LABELS = r.labels;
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
// 前端只保留最近 MAX_SAMPLES 个样本用于实时渲染(完整数据由服务端归档),
// 图表再按「时间窗口」裁剪,保证长时间采集下内存与画布宽度都恒定。
const MAX_SAMPLES = 3600;
let droppedBase = 0;      // 已被丢弃的样本数,用于 tooltip 全局序号
let sessionT0 = null;     // 会话首样本时间戳(丢弃后仍保持相对时间正确)
let renderPending = false;
// 告警增量协议:服务端只回传 i > alertSeq 的新告警,前端本地累积
let alertSeq = 0, alertsBuf = [];
const MAX_ALERTS = 500;
function resetAlerts() { alertSeq = 0; alertsBuf = []; }
function mergeAlerts(list, seq) {
  if (list && list.length) {
    alertsBuf = alertsBuf.concat(list);
    if (alertsBuf.length > MAX_ALERTS) alertsBuf = alertsBuf.slice(-MAX_ALERTS);
  }
  if (seq != null) alertSeq = Math.max(alertSeq, seq);
}

// ---------------- 曲线显隐(默认只展示 CPU / 内存,其余按需勾选) ----------------
const CHART_KEYS = ["cpu", "mem", "cores", "temp", "fps", "psi", "pss", "freq"];
const CHART_DEFAULT = ["cpu", "mem"];
const CHART_STORE = "asperf.charts";
let chartOn = new Set(CHART_DEFAULT);

// reset=true 用于初始化:无存储或存储损坏时强制回到默认,避免沿用内存中的旧选择。
function loadChartPick(reset) {
  let next = null;
  try {
    const raw = localStorage.getItem(CHART_STORE);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        const arr = parsed.filter((k) => CHART_KEYS.includes(k));
        if (arr.length) next = new Set(arr);
      }
    }
  } catch (e) { /* 隐私模式/损坏数据:回落默认 */ }
  if (next) chartOn = next;
  else if (reset) chartOn = new Set(CHART_DEFAULT);
}
function saveChartPick() {
  try { localStorage.setItem(CHART_STORE, JSON.stringify([...chartOn])); } catch (e) { /* ignore */ }
}
// 同步 checkbox、chip 高亮与 chart-box 的 hidden;返回是否有变化以便触发重绘。
function applyChartPick() {
  document.querySelectorAll("#chartPick input[data-chart]").forEach((cb) => {
    const on = chartOn.has(cb.dataset.chart);
    cb.checked = on;
    if (cb.parentElement) cb.parentElement.classList.toggle("on", on);
  });
  document.querySelectorAll("#liveCharts .chart-box[data-chart]").forEach((box) => {
    box.hidden = !chartOn.has(box.dataset.chart);
  });
}
function setChartPick(keys) {
  chartOn = new Set(keys.filter((k) => CHART_KEYS.includes(k)));
  if (!chartOn.size) chartOn = new Set(CHART_DEFAULT);   // 至少保留一张,避免空白区
  applyChartPick(); saveChartPick(); scheduleRender();
}
function chartVisible(key) { return chartOn.has(key); }

function windowSeconds() {
  const el = $("chartWin");
  const v = el ? parseInt(el.value, 10) : 120;
  return Number.isFinite(v) && v > 0 ? v : 0;   // 0 = 全量(仍受 MAX_SAMPLES 限制)
}
function pushSamples(list) {
  if (!list || !list.length) return;
  if (sessionT0 == null) sessionT0 = list[0].ts;
  samples = samples.concat(list);
  if (samples.length > MAX_SAMPLES) {
    const cut = samples.length - MAX_SAMPLES;
    samples = samples.slice(cut);
    droppedBase += cut;
  }
}
// rAF 在页面隐藏/无头环境下会被节流甚至完全不触发,一旦回调丢失,
// renderPending 会永久卡在 true,导致后续所有渲染请求被吞掉(界面冻结)。
// 因此:①隐藏时直接同步渲染;②给 pending 加超时兜底,保证状态一定复位。
let renderFallbackTimer = null;
function flushRender() {
  if (renderFallbackTimer) { clearTimeout(renderFallbackTimer); renderFallbackTimer = null; }
  renderPending = false;
  renderLive();
}
function scheduleRender() {
  if (document.hidden || typeof requestAnimationFrame !== "function") { flushRender(); return; }
  if (renderPending) return;
  renderPending = true;
  requestAnimationFrame(flushRender);
  renderFallbackTimer = setTimeout(() => { if (renderPending) flushRender(); }, 250);
}

$("startBtn").addEventListener("click", async () => {
  const body = {
    serial: $("deviceSel").value, interval: +$("interval").value || 2,
    duration: +$("duration").value || 0, package: $("package").value.trim(),
    label: $("label").value.trim(), deep: $("deep").checked,
    top_n: +$("topN").value || 0, thresholds: collectThresholds(),
  };
  $("startBtn").disabled = true;
  const r = await post("/api/start", body);
  if (r.error) {
    $("startBtn").disabled = false;
    $("runState").textContent = "启动失败:" + r.error;
    toast("启动失败:" + r.error, "error");
    return;
  }
  sid = r.id; samples = []; since = 0; meta = null;
  droppedBase = 0; sessionT0 = null; chartState.clear(); resetAlerts();
  // 新会话的进程集合与旧会话无关:必须清掉多选,否则会用旧进程名去查新会话(空图)
  closeDrill();
  $("alertList").innerHTML = '<div class="muted">暂无告警</div>';
  $("startBtn").disabled = true; $("stopBtn").disabled = false;
  $("runState").textContent = "采集中 " + sid;
  startPolling();
});
$("stopBtn").addEventListener("click", async () => {
  if (!sid) return;
  await post("/api/stop", { id: sid });
  $("stopBtn").disabled = true;
  $("runState").textContent = "已停止,归档中…";
});

// ---------------- 自适应轮询 ----------------
// 用 setTimeout 链替代固定 setInterval:间隔取服务端建议的 next_poll_ms(跟随采样周期与 adb 耗时),
// 页面隐藏时退避到最长 30s,避免后台标签页持续压 adb。pollTimer 非 null 即代表"轮询进行中"。
let pollBusy = false, pollBackoff = 0;
const POLL_MIN_MS = 500, POLL_MAX_MS = 10000, POLL_HIDDEN_MS = 30000;

function pollDelay() {
  const suggested = meta && Number(meta.next_poll_ms);
  let ms = suggested > 0 ? suggested : Math.max(POLL_MIN_MS, ((meta && meta.interval) || 1) * 800);
  ms = Math.min(POLL_MAX_MS, Math.max(POLL_MIN_MS, ms));
  return document.hidden ? POLL_HIDDEN_MS : ms;
}

function stopPolling() {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
}

function schedulePoll(delay) {
  stopPolling();
  if (!sid) return;
  pollTimer = setTimeout(async () => {
    pollTimer = null;
    const res = await poll();
    // poll 内部若判定会话结束/出错会置 polling=false,此时不再续期
    if (!polling || !sid) return;
    // 网络抖动时指数退避(上限 30s),恢复后自动回到建议间隔
    pollBackoff = res && res.retry ? Math.min(POLL_HIDDEN_MS, (pollBackoff || pollDelay()) * 2) : 0;
    schedulePoll(pollBackoff || pollDelay());
  }, delay == null ? pollDelay() : delay);
}

let polling = false;
function startPolling() {
  polling = true;
  schedulePoll(0);
}

async function poll() {
  if (!sid || pollBusy) return { ok: false };
  // 页面不可见时不拉数据、不渲染,回到前台由 visibilitychange 立即补一次
  if (document.hidden) return { ok: false };
  pollBusy = true;
  try {
    const r = await api(`/api/session?id=${encodeURIComponent(sid)}&since=${since}&asince=${alertSeq}`);
    if (r.error) {
      if (r.error === "network") return { ok: false, retry: true };   // 网络抖动:退避后重试
      $("runState").textContent = r.error; polling = false; stopPolling();
      $("startBtn").disabled = false; $("stopBtn").disabled = true;
      return { ok: false };
    }
    // light meta 只含高频字段,合并进本地完整 meta(保留 thresholds/device_info 等)
    if (r.meta) meta = Object.assign({}, meta || {}, r.meta);
    meta = meta || {};
    if (r.samples && r.samples.length) {
      // 服务端内存样本有上限,超出后最旧样本被丢弃:此时本地游标必须按 total 回退重拉,
      // 否则 since > total 会导致后续永远拿不到新数据。
      const total = typeof r.total === "number" ? r.total : since + r.samples.length;
      const base = Math.max(0, total - r.samples.length);   // 本批样本在服务端滑窗中的起始序号
      if (base < since) {
        // 服务端已丢弃部分旧样本:本地整体重置后重放本批,保证时间轴与全局序号连续
        samples = []; droppedBase = Math.max(droppedBase, base); sessionT0 = null; chartState.clear();
      }
      pushSamples(r.samples);
      since = total;
    }
    mergeAlerts(r.meta && r.meta.alerts, r.meta && r.meta.alert_seq);
    scheduleRender();
    renderAlerts(alertsBuf);
    if (meta.status !== "running") {
      polling = false; stopPolling();
      $("startBtn").disabled = false; $("stopBtn").disabled = true;
      $("runState").textContent = `${meta.status}${meta.error ? " · " + meta.error : ""} · 共 ${droppedBase + samples.length} 样本`;
      toast(meta.error ? ("采集结束:" + meta.error) : "采集完成,已归档", meta.error ? "error" : "ok");
      loadSessions();
    }
    return { ok: true };
  } finally { pollBusy = false; }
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
  const t0 = sessionT0 != null ? sessionT0 : samples[0].ts;
  const elapsed = last.ts - t0;
  $("cN").textContent = `${droppedBase + samples.length} / ${fmt(elapsed, 0)}s`;

  // ---- 有界滚动窗口:只渲染最近 winSec 秒,且点数上限 MAX_POINTS ----
  const winSec = windowSeconds();
  let view = samples;
  if (winSec > 0) {
    const cutTs = last.ts - winSec;
    let i = samples.length - 1;
    while (i > 0 && samples[i - 1].ts >= cutTs) i--;
    view = samples.slice(i);
  }
  const MAX_POINTS = 240;
  let offset = droppedBase + (samples.length - view.length);
  if (view.length > MAX_POINTS) {
    const step = Math.ceil(view.length / MAX_POINTS);
    const thin = [];
    for (let i = 0; i < view.length; i += step) thin.push(view[i]);
    if (thin[thin.length - 1] !== view[view.length - 1]) thin.push(view[view.length - 1]);
    view = thin;
  }
  const times = view.map((s) => s.ts - t0);
  // 固定时间轴:窗口未满时右侧留白,曲线从右往左生长,不会随时间被拉长
  const axisEnd = winSec > 0 ? Math.max(winSec, elapsed) : Math.max(elapsed, 1e-6);
  const axisStart = winSec > 0 ? axisEnd - winSec : 0;
  const CO = { times, t0: axisStart, offset, winEnd: axisEnd, wall0: t0 };
  const S = (fn) => view.map(fn);
  const winTxt = $("winInfo");
  if (winTxt) winTxt.textContent = `显示 ${view.length} 点 / ${winSec > 0 ? "最近 " + winSec + "s" : "全量"} · 累计 ${droppedBase + samples.length} 样本`;

  // 绘图异常隔离:任一图表/微趋势出错都不得中断本帧后续渲染(进程排行、速率文案等)。
  let paintErr = null;
  const guard = (fn) => { try { fn(); } catch (e) { if (!paintErr) paintErr = e; } };
  // 隐藏的图直接跳过绘制:省掉 canvas 尺寸回写与全部路径计算
  const DC = (key, id, series, extra) => {
    if (!chartVisible(key)) return;
    guard(() => drawChart($(id), series, Object.assign({}, extra || {}, CO)));
  };
  DC("cpu", "chCpu", [
    { name: "总占用", values: S((s) => (s.cpu_total || {}).total) },
    { name: "user", values: S((s) => (s.cpu_total || {}).user) },
    { name: "sys", values: S((s) => (s.cpu_total || {}).sys) },
    { name: "iowait", values: S((s) => (s.cpu_total || {}).iowait) },
  ], { maxHint: 100, unit: "%" });
  DC("mem", "chMem", [{ name: "内存占用", values: S((s) => memPct(s.mem)) }], { maxHint: 100, unit: "%" });
  if (chartVisible("cores")) {
    const nc = Math.max(0, ...view.map((s) => (s.cpu_cores || []).length));
    DC("cores", "chCores", Array.from({ length: Math.min(nc, 8) }, (_, i) => ({
      name: "core" + i, values: S((s) => (s.cpu_cores || [])[i]),
    })), { maxHint: 100, unit: "%" });
  }
  DC("temp", "chTemp", [{ name: "最高温", values: S((s) => (s.thermal || []).length ? Math.max(...s.thermal.map((z) => z.temp)) : null) }], { unit: "°C" });
  DC("fps", "chFps", [
    { name: "FPS", values: S((s) => (s.gfx || {}).fps_est) },
    { name: "卡顿率%", values: S((s) => (s.gfx || {}).delta_janky_pct), color: "#ff5d5d" },
  ]);
  DC("psi", "chPsi", [
    { name: "cpu some", values: S((s) => (s.psi || {}).cpu_some_avg10) },
    { name: "memory some", values: S((s) => (s.psi || {}).memory_some_avg10) },
    { name: "io full", values: S((s) => (s.psi || {}).io_full_avg10) },
  ]);
  DC("pss", "chPss", [
    { name: "PSS总", values: S((s) => (s.pkg_mem || {}).total_pss_kb ? s.pkg_mem.total_pss_kb / 1024 : null) },
    { name: "Java堆", values: S((s) => kbMb((s.pkg_mem || {}).java_heap_kb)) },
    { name: "Native堆", values: S((s) => kbMb((s.pkg_mem || {}).native_heap_kb)) },
    { name: "图形", values: S((s) => kbMb((s.pkg_mem || {}).graphics_kb)) },
  ], { unit: "MB" });
  if (chartVisible("freq")) {
    const nf = Math.max(0, ...view.map((s) => (s.cpu_freq_mhz || []).length));
    DC("freq", "chFreq", Array.from({ length: Math.min(nf, 8) }, (_, i) => ({
      name: "cpu" + i, values: S((s) => (s.cpu_freq_mhz || [])[i]),
    })), { unit: "MHz" });
  }

  // ---- 卡片微趋势 + 阈值着色(复用同一批抽稀数据,零额外计算) ----
  const spCpu = S((s) => (s.cpu_total || {}).total);
  const spMem = S((s) => memPct(s.mem));
  const spTemp = S((s) => (s.thermal || []).length ? Math.max(...s.thermal.map((z) => z.temp)) : null);
  const spFps = S((s) => (s.gfx || {}).fps_est);
  const spJank = S((s) => (s.gfx || {}).delta_janky_pct);
  const spPss = S((s) => (s.pkg_mem || {}).total_pss_kb ? s.pkg_mem.total_pss_kb / 1024 : null);
  const spPsi = S((s) => (s.psi || {}).cpu_some_avg10);
  const lvCpu = levelOf(ct.total, thVal("cpu_peak", 95));
  const lvMem = levelOf(memPct(last.mem), thVal("mem_used_peak_pct", 90));
  const lvTemp = levelOf(temps.length ? Math.max(...temps) : null, thVal("temp_peak", 65));
  const lvFps = levelOf(g.fps_est, thVal("fps_min", 45), true);
  const lvJank = levelOf(g.delta_janky_pct, thVal("janky_avg_pct", 10));
  const lvPsi = levelOf((last.psi || {}).cpu_some_avg10, thVal("psi_cpu_some_avg10", 30));
  const col = (lv, i) => lv === "bad" ? cssVar("--red", "#ff5d5d") : lv === "warn" ? cssVar("--amber", "#fbbf24") : PALETTE[i % PALETTE.length];
  const SP = (id, vals, color, cardId, lv) => guard(() => {
    drawSpark($(id), vals, color); setCardLevel(cardId, lv);
  });
  SP("sCpu", spCpu, col(lvCpu, 0), "kCpu", lvCpu);
  SP("sMem", spMem, col(lvMem, 1), "kMem", lvMem);
  SP("sTemp", spTemp, col(lvTemp, 2), "kTemp", lvTemp);
  SP("sFps", spFps, col(lvFps, 3), "kFps", lvFps);
  SP("sJank", spJank, col(lvJank, 4), "kJank", lvJank);
  SP("sPss", spPss, col("", 5), "kPss", "");
  SP("sPsi", spPsi, col(lvPsi, 6), "kPsi", lvPsi);

  // ---- 采样速率/健康度文案 ----
  const rate = $("cRate");
  if (rate) {
    const iv = meta && meta.interval ? meta.interval : parseFloat($("interval").value) || 1;
    const real = samples.length > 1 ? elapsed / (samples.length - 1) : iv;
    let txt = `实际间隔 ${fmt(real, 2)}s · 目标 ${iv}s`;
    if (droppedBase > 0) txt += ` · 已滚动丢弃 ${droppedBase} 点`;
    rate.textContent = txt;
  }
  guard(renderProcTable);
  if (paintErr && !_paintWarned) { _paintWarned = true; console.error("[ASPerf] 绘图异常(已隔离,不影响数据展示)", paintErr); }
}
let _paintWarned = false;
// CSS 变量读取按主题缓存:每帧 getComputedStyle 会强制样式重算,7 张卡片放大开销
let _varTheme = null, _varCache = {};
const cssVar = (name, fb) => {
  const t = document.documentElement.dataset.theme || "dark";
  if (_varTheme !== t) { _varTheme = t; _varCache = {}; }
  if (_varCache[name] === undefined) {
    _varCache[name] = getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fb;
  }
  return _varCache[name];
};
const kbMb = (v) => (v == null ? null : v / 1024);

function renderAlerts(alerts) {
  $("alertCount").textContent = alerts.length ? `(${alerts.length})` : "";
  if (!alerts.length) return;
  const show = alerts.slice(-60).reverse();
  const t0 = sessionT0 != null ? sessionT0 : (samples.length ? samples[0].ts : 0);
  $("alertList").innerHTML = show.map((a) =>
    `<div class="alert-item ${a.level === "high" ? "high" : "mid"}">
      <span class="at" title="${esc(fmtClock(a.ts, true))} (+${fmt(a.ts - t0, 0)}s)">${esc(fmtClock(a.ts))}</span><span>${esc(a.msg)}</span></div>`).join("");
}
$("alertClear").addEventListener("click", () => {
  $("alertList").innerHTML = '<div class="muted">已清空显示(数据仍保留)</div>';
});

// ---------------- 进程排行 + 下钻 ----------------
const PROC_SORT_KEY = { cpu: "cpu_norm", rss: "rss_kb", threads: "threads", fd_count: "fd_count", read_kbps: "read_kbps", write_kbps: "write_kbps" };
// drillSet / DRILL_MAX 已在文件顶部前置声明
const PROC_COLS = [
  () => "",                       // 第 0 列是复选框,由 innerHTML 单独维护
  (p) => String(p.pid),
  (p) => p.name || "",
  (p) => fmt(p.cpu_norm != null ? p.cpu_norm : p.cpu),
  (p) => fmt(p.cpu_sys),
  (p) => fmt((p.rss_kb || 0) / 1024),
  (p) => (p.threads == null ? "-" : String(p.threads)),
  (p) => (p.fd_count == null ? "-" : String(p.fd_count)),
  (p) => fmt(p.majflt_ps),
  (p) => fmt(p.read_kbps),
  (p) => fmt(p.write_kbps),
  (p) => p.state || "-",
];
// 行级 diff:只在内容真正变化时写 DOM,避免每秒重建 60×11 个单元格
function renderProcTable() {
  const last = samples[samples.length - 1];
  if (!last) return;
  const kw = $("procFilter").value.trim().toLowerCase();
  const key = PROC_SORT_KEY[$("procSort").value] || "cpu_norm";
  let rows = (last.procs || []).slice();
  if (kw) rows = rows.filter((p) => (p.name || "").toLowerCase().includes(kw));
  rows.sort((a, b) => (b[key] || 0) - (a[key] || 0));
  rows = rows.slice(0, 60);
  const tb = $("procTable").querySelector("tbody");
  if (!rows.length) {
    if (tb.dataset.empty !== "1") {
      tb.innerHTML = '<tr><td colspan="12" class="muted empty">无匹配进程</td></tr>';
      tb.dataset.empty = "1";
    }
    return;
  }
  if (tb.dataset.empty === "1") { tb.innerHTML = ""; tb.dataset.empty = "0"; }
  while (tb.children.length > rows.length) tb.lastChild.remove();
  rows.forEach((p, ri) => {
    let tr = tb.children[ri];
    if (!tr) {
      tr = document.createElement("tr");
      tr.className = "clickable";
      for (let c = 0; c < PROC_COLS.length; c++) tr.appendChild(document.createElement("td"));
      tr.children[0].className = "pickcol";
      tr.children[0].innerHTML = '<input type="checkbox" data-pick="1">';
      tb.appendChild(tr);
    }
    if (tr.dataset.name !== p.name) {
      tr.dataset.name = p.name;
      tr.children[2].title = p.args || "";
    }
    const on = drillSet.has(p.name);
    const sel = on ? "clickable sel" : "clickable";
    if (tr.className !== sel) tr.className = sel;
    const cb = tr.children[0].firstChild;
    if (cb && cb.checked !== on) cb.checked = on;
    for (let c = 1; c < PROC_COLS.length; c++) {
      const txt = PROC_COLS[c](p);
      const td = tr.children[c];
      if (td.textContent !== txt) td.textContent = txt;
    }
  });
}
// 事件委托:整表只绑一次,行增删无需重新绑定。点复选框与点整行等价(切换选中)。
$("procTable").querySelector("tbody").addEventListener("click", (e) => {
  const tr = e.target.closest("tr.clickable");
  if (!tr || !tr.dataset.name) return;
  if (e.target.tagName === "INPUT") e.preventDefault();   // 勾选态由 toggleDrill 统一维护
  toggleDrill(tr.dataset.name);
});
$("procFilter").addEventListener("input", debounce(renderProcTable, 150));
$("procSort").addEventListener("change", renderProcTable);
$("chartWin").addEventListener("change", scheduleRender);
// 曲线显隐:事件委托到 chips 容器,勾选即持久化 + 重绘
$("chartPick").addEventListener("change", (e) => {
  const cb = e.target.closest("input[data-chart]");
  if (!cb) return;
  const k = cb.dataset.chart;
  if (cb.checked) chartOn.add(k); else chartOn.delete(k);
  if (!chartOn.size) { chartOn.add(k); toast("至少保留一张曲线", "warn"); }
  applyChartPick(); saveChartPick(); scheduleRender();
});
$("chartAll").addEventListener("click", () => setChartPick(CHART_KEYS));
$("chartMin").addEventListener("click", () => setChartPick(CHART_DEFAULT));
// 窗口尺寸变化时,除实时主图外,多进程对比图也必须按新宽度重绘(画布像素已烘焙旧尺寸)
window.addEventListener("resize", debounce(() => {
  scheduleRender();
  if (drillSet.size) { drillSig = ""; refreshDrill(); }
  if (histSet.size && $("histDrillPanel").style.display !== "none") { histSig = ""; refreshHistDrill(); }
}, 120));
// 回到前台立即补一次数据与渲染(后台期间已暂停轮询)
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  if (polling) { schedulePoll(0); } else scheduleRender();
});

// ---------------- 多进程曲线对比(实时 / 历史共用) ----------------
// 各进程的采样时刻可能不同(进程中途启动/退出),因此先把所有点的时间戳取并集作为
// 统一 X 轴,再把每个进程的值按时间对齐填进去,缺失处留 null 由 drawChart 断线处理。
const TREND_MAX_PTS = 240;
function procLabel(n) { return n && n.length > 26 ? "…" + n.slice(-25) : (n || ""); }

function buildTrendSeries(trends, key) {
  const set = new Set();
  trends.forEach((t) => (t.points || []).forEach((p) => { if (p.ts != null) set.add(p.ts); }));
  let times = Array.from(set).sort((a, b) => a - b);
  if (!times.length) return null;
  if (times.length > TREND_MAX_PTS) {
    const step = times.length / TREND_MAX_PTS, thin = [];
    for (let i = 0; i < TREND_MAX_PTS; i++) thin.push(times[Math.floor(i * step)]);
    if (thin[thin.length - 1] !== times[times.length - 1]) thin.push(times[times.length - 1]);
    times = thin;
  }
  const idx = new Map(times.map((t, i) => [t, i]));
  const series = trends.map((t, ti) => {
    const vals = new Array(times.length).fill(null);
    (t.points || []).forEach((p) => {
      const i = idx.get(p.ts);
      if (i != null && p[key] != null) vals[i] = p[key];
    });
    // full 保留完整进程名:图例受宽度限制可截断,但 tooltip 必须能看清到底是哪个进程
    return { name: procLabel(t.name), full: t.name, values: vals, color: PALETTE[ti % PALETTE.length] };
  });
  return { times, series };
}

// 六张单指标对比图的画布/字段映射(实时与历史各一套),集中定义避免多处重复漂移
const DRILL_SPECS = [
  { canvasId: "dCpu", key: "cpu", unit: "%" },
  { canvasId: "dRss", key: "rss_mb", unit: "MB" },
  { canvasId: "dThr", key: "threads" },
  { canvasId: "dFd", key: "fd_count" },
  { canvasId: "dRead", key: "read_kbps", unit: "KB/s" },
  { canvasId: "dWrite", key: "write_kbps", unit: "KB/s" },
];
const HIST_SPECS = DRILL_SPECS.map((s) => ({ ...s, canvasId: "h" + s.canvasId.slice(1) }));

// 把若干进程趋势画到一组画布上;specs = [{canvasId, key, unit}]
function paintTrends(trends, specs, base) {
  const b = Number.isFinite(base) ? base : 0;
  specs.forEach((sp) => {
    const cv = $(sp.canvasId);
    if (!cv) return;
    const built = buildTrendSeries(trends, sp.key);
    // 该指标在本机不可用(如 SELinux 禁读 /proc/<pid>/io)或所选进程无点时,
    // 明确给出占位文案,避免用户把「只有网格的空图」误判为功能失效。
    const hasVal = built && built.series.some((s) => s.values.some((v) => v != null));
    if (!hasVal) {
      drawChart(cv, [], { empty: trends.length ? "该指标在本设备不可用或无采样" : "所选进程无采样点" });
      return;
    }
    const rel = built.times.map((t) => t - b);
    drawChart(cv, built.series, {
      unit: sp.unit || "", times: rel, t0: rel[0], winEnd: rel[rel.length - 1], wall0: b,
    });
  });
}

// 已选进程 chips:显示配色圆点 + 名称,点击即移除,便于在表格外快速取消
function renderPickChips(boxId, names, onRemove) {
  const box = $(boxId);
  if (!box) return;
  box.innerHTML = names.map((n, i) =>
    `<label class="on" data-name="${esc(n)}" title="${esc(n)}">` +
    `<span class="dot" style="background:${PALETTE[i % PALETTE.length]}"></span>${esc(procLabel(n))}</label>`).join("");
  box.onclick = (e) => {
    const lb = e.target.closest("label[data-name]");
    if (lb) onRemove(lb.dataset.name);
  };
}

async function toggleDrill(name) {
  if (drillSet.has(name)) {
    drillSet.delete(name);
    if (!drillSet.size) { closeDrill(); return; }
  } else {
    if (drillSet.size >= DRILL_MAX) { toast(`最多同时对比 ${DRILL_MAX} 个进程`, "warn"); renderProcTable(); return; }
    drillSet.add(name);
  }
  drillSig = "";
  $("drillPanel").style.display = "block";
  syncDrillHead();
  renderProcTable();
  await refreshDrill();
}
function syncDrillHead() {
  const names = [...drillSet];
  $("drillTitle").textContent = names.length > 1 ? `进程趋势对比(${names.length})` : "进程趋势:" + (names[0] || "");
  $("drillCount").textContent = `${names.length}/${DRILL_MAX}`;
  renderPickChips("drillPick", names, toggleDrill);
}
function closeDrill() {
  $("drillPanel").style.display = "none";
  drillSet.clear(); drillSig = ""; drillPending = false;
  renderProcTable();
}
// 竞态防护:请求在途时再次勾选进程,不能直接丢弃 —— 记 pending,由本次请求结束后补跑一次。
// 否则「快速连点两个进程」会出现第二个进程永远不画、且因无新样本而永不重试的空白/缺线。
async function refreshDrill() {
  if (!drillSet.size || !sid || document.hidden) return;
  if (drillBusy) { drillPending = true; return; }
  const names = [...drillSet];
  // 选择集合与样本数都未变化则跳过重绘(服务端 trend 已带缓存)
  const sig = names.join(",") + "|" + (droppedBase + samples.length);
  if (sig === drillSig) return;
  drillBusy = true;
  try {
    const r = await api(`/api/trend?id=${encodeURIComponent(sid)}&name=${encodeURIComponent(names.join(","))}`);
    // 请求期间用户已取消全部勾选/关闭面板:结果作废,不再绘制到隐藏面板上
    if (!drillSet.size) return;
    if (r.error) { toast("趋势获取失败:" + r.error, "error"); return; }
    // 请求期间选择集又变了:本次结果已过期,不写签名,交给 pending 补跑
    if ([...drillSet].join(",") !== names.join(",")) { drillPending = true; return; }
    drillSig = sig;
    const trends = (r.trends || (r.points ? [{ name: r.name, points: r.points }] : []))
      .filter((t) => (t.points || []).length);
    const base = sessionT0 != null ? sessionT0
      : (samples.length ? samples[0].ts : ((trends[0] || {}).points || [{}])[0].ts || 0);
    paintTrends(trends, DRILL_SPECS, base);
  } finally {
    drillBusy = false;
    if (drillPending) { drillPending = false; setTimeout(refreshDrill, 0); }
  }
}
$("drillClear").addEventListener("click", closeDrill);
$("drillClose").addEventListener("click", closeDrill);
setInterval(() => { if (polling && drillSet.size && !document.hidden) refreshDrill(); }, 3000);

// ---------------- 全局快捷键 ----------------
// S 开始/停止 · 1/2/3 切页签 · T 主题 · / 聚焦进程过滤 · Esc 关闭下钻。
// 输入控件聚焦或带修饰键时一律放行,避免吞掉正常输入与浏览器快捷键。
document.addEventListener("keydown", (e) => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const t = e.target;
  const tag = t && t.tagName ? t.tagName.toLowerCase() : "";
  const typing = tag === "input" || tag === "textarea" || tag === "select" || (t && t.isContentEditable);
  if (e.key === "Escape") {
    // 弹窗自带 Esc 处理(见 confirmDialog),此处只负责下钻面板
    if (document.querySelector(".modal-mask")) return;
    if ($("histDrillPanel").style.display !== "none") { $("histDrillClose").click(); e.preventDefault(); }
    else if ($("drillPanel").style.display !== "none") { $("drillClose").click(); e.preventDefault(); }
    else if (typing) t.blur();
    return;
  }
  if (typing) return;
  if (e.key >= "1" && e.key <= "3") { switchTab(TAB_ORDER[+e.key - 1]); e.preventDefault(); return; }
  const k = e.key.toLowerCase();
  if (k === "t") { toggleTheme(); e.preventDefault(); return; }
  if (k === "s") {
    const b = polling ? $("stopBtn") : $("startBtn");
    if (!b.disabled) b.click();
    e.preventDefault(); return;
  }
  if (e.key === "/") {
    switchTab("collect");
    const f = $("procFilter");
    if (f) { f.focus(); f.select(); }
    e.preventDefault();
  }
});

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
      <td title="${esc(fmtClock(s.started_at, true))}">${esc(fmtClock(s.started_at, true))}</td>
      <td><button class="linkbtn" data-act="sum" data-id="${esc(s.id)}">分析</button>
          <button class="linkbtn danger" data-act="del" data-id="${esc(s.id)}">删除</button></td>
    </tr>`).join("") || '<tr><td colspan="9" class="muted empty">暂无会话,先在「实时采集」开始一次测试</td></tr>';
  fillCompareSelects();
}
$("refreshSessions").addEventListener("click", loadSessions);
// 事件委托替代内联 onclick:避免字符串拼接注入,且行重建无需重绑
$("sessTable").querySelector("tbody").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  if (b.dataset.act === "sum") showSummary(b.dataset.id);
  else if (b.dataset.act === "del") delSession(b.dataset.id);
});

async function delSession(id) {
  if (!(await confirmDialog("确定删除会话 " + id + "?归档数据将一并移除,不可恢复。", "删除"))) return;
  const r = await post("/api/delete", { id });
  if (r.error) { toast("删除失败:" + r.error, "error"); return; }
  // 删掉的正是当前查看的会话:必须一并清掉多选与签名,否则面板里还挂着已不存在的数据
  if (curSumId === id) { closeHistDrill(); $("summaryPanel").style.display = "none"; curSumId = null; }
  toast("已删除 " + id, "ok");
  loadSessions();
}

function rangeParams() {
  const a = parseFloat($("rangeStart").value), b = parseFloat($("rangeEnd").value);
  let q = "";
  if (!Number.isNaN(a)) q += "&start=" + a;
  if (!Number.isNaN(b)) q += "&end=" + b;
  return q;
}

async function showSummary(id) {
  curSumId = id;
  // 切换会话时立即清空上一次的多选状态与签名:否则请求失败提前 return 会残留旧选择,
  // 新会话下 sig 命中导致跳过绘制(空白图)。清理必须在任何 await / 早退之前完成。
  histSet.clear(); histSig = ""; histPending = false;
  $("histDrillPanel").style.display = "none";
  document.querySelector('.tab[data-tab="history"]').click();
  const q = rangeParams();
  $("summaryPanel").style.display = "block";
  $("sumTitle").textContent = "分析中…";
  const s = await api(`/api/summary?id=${encodeURIComponent(id)}${q}`);
  if (s.error) { $("sumTitle").textContent = "分析失败"; toast("分析失败:" + s.error, "error"); return; }
  const m0 = s.meta || {};
  const tBegin = fmtClock(m0.started_at, true);
  const tOver = m0.stopped_at ? fmtClock(m0.stopped_at) : "进行中";
  $("sumTitle").textContent = `${m0.label || m0.id} · ${tBegin} → ${tOver} · ${s.sample_count}样本 / ${fmt(s.duration_s, 1)}s · ${s.ncpu || "?"}核`;
  $("sumTitle").title = `开始 ${tBegin} / 结束 ${m0.stopped_at ? fmtClock(m0.stopped_at, true) : "进行中"}`;
  $("exportLink").href = `/api/export?id=${encodeURIComponent(id)}${q}`;
  $("csvLink").href = `/api/csv?id=${encodeURIComponent(id)}${q}`;
  renderVerdict(s.verdict);
  $("sumSystem").innerHTML = Object.keys(s.system).map((k) =>
    `<div class="card" title="${esc(SYS_LABELS[k] || k)}"><div class="k">${esc(SYS_LABELS[k] || k)}</div><div class="v">${fmt(s.system[k], 2)}</div></div>`).join("");
  const v = s.verdict || {};
  $("checkTable").querySelector("tbody").innerHTML = (v.checks || []).map((c) => `
    <tr><td>${esc(c.label)}</td><td>${fmt(c.value, 2)}</td>
        <td>${esc(c.op)} ${fmt(c.limit, 2)}</td>
        <td class="res-${c.result}">${{ pass: "通过", warn: "预警", fail: "超标" }[c.result] || c.result}</td></tr>`).join("")
    || '<tr><td colspan="4" class="muted">无检查项</td></tr>';
  sumProcs = s.processes || [];
  histSet.clear(); histSig = "";
  $("histDrillPanel").style.display = "none";
  renderSumProcTable();
}

// ---------------- 历史进程表:搜索 + 排序 + 多选曲线 ----------------
let sumProcs = [];
// histSet / histBusy / histSig / histPending 已在文件顶部前置声明
const SUM_PROC_COLS = [
  () => "",                       // 复选框列
  (p) => p.name || "",
  (p) => fmt(p.cpu_avg),
  (p) => fmt(p.cpu_peak),
  (p) => fmt(p.cpu_sys_avg),
  (p) => fmt(p.rss_avg_mb),
  (p) => fmt(p.rss_peak_mb),
  (p) => fmt(p.rss_growth_mb),
  (p) => (p.threads_peak == null ? "-" : String(p.threads_peak)),
  (p) => (p.fd_peak == null ? "-" : String(p.fd_peak)),
  (p) => fmt(p.read_kbps_avg),
  (p) => fmt(p.write_kbps_avg),
  (p) => (p.restart_hint ? "是" : "否"),
];
function renderSumProcTable() {
  const kw = $("sumProcFilter").value.trim().toLowerCase();
  const key = $("sumProcSort").value || "cpu_avg";
  let rows = sumProcs.slice();
  if (kw) rows = rows.filter((p) => (p.name || "").toLowerCase().includes(kw));
  rows.sort((a, b) => (b[key] || 0) - (a[key] || 0));
  $("sumProcCount").textContent = ` ${rows.length}/${sumProcs.length}`;
  const tb = $("sumProcTable").querySelector("tbody");
  if (!rows.length) {
    tb.innerHTML = `<tr><td colspan="13" class="muted empty">${sumProcs.length ? "无匹配进程" : "无进程数据"}</td></tr>`;
    tb.dataset.empty = "1";   // 必须置位,否则下次有数据时占位行不会被清掉,首行错位
    return;
  }
  // 行级 diff:与实时表一致,避免大列表反复重建 DOM
  if (tb.dataset.empty === "1") { tb.innerHTML = ""; tb.dataset.empty = "0"; }
  while (tb.children.length > rows.length) tb.lastChild.remove();
  rows.forEach((p, ri) => {
    let tr = tb.children[ri];
    if (!tr || !tr.classList.contains("clickable")) {
      tr = document.createElement("tr");
      for (let c = 0; c < SUM_PROC_COLS.length; c++) tr.appendChild(document.createElement("td"));
      tr.children[0].className = "pickcol";
      tr.children[0].innerHTML = '<input type="checkbox" data-pick="1">';
      if (tb.children[ri]) tb.replaceChild(tr, tb.children[ri]); else tb.appendChild(tr);
    }
    tr.dataset.name = p.name;
    const on = histSet.has(p.name);
    const cls = on ? "clickable sel" : "clickable";
    if (tr.className !== cls) tr.className = cls;
    const cb = tr.children[0].firstChild;
    if (cb && cb.checked !== on) cb.checked = on;
    for (let c = 1; c < SUM_PROC_COLS.length; c++) {
      const txt = SUM_PROC_COLS[c](p);
      const td = tr.children[c];
      if (td.textContent !== txt) td.textContent = txt;
    }
    tr.children[1].title = p.name || "";
    tr.children[12].className = p.restart_hint ? "down" : "";
  });
  tb.dataset.empty = "0";
}
$("sumProcTable").querySelector("tbody").addEventListener("click", (e) => {
  const tr = e.target.closest("tr.clickable");
  if (!tr || !tr.dataset.name) return;
  if (e.target.tagName === "INPUT") e.preventDefault();
  toggleHistDrill(tr.dataset.name);
});
$("sumProcFilter").addEventListener("input", debounce(renderSumProcTable, 150));
$("sumProcSort").addEventListener("change", renderSumProcTable);

async function toggleHistDrill(name) {
  if (histSet.has(name)) {
    histSet.delete(name);
    if (!histSet.size) { closeHistDrill(); return; }
  } else {
    if (histSet.size >= DRILL_MAX) { toast(`最多同时对比 ${DRILL_MAX} 个进程`, "warn"); renderSumProcTable(); return; }
    histSet.add(name);
  }
  histSig = "";
  $("histDrillPanel").style.display = "block";
  syncHistHead();
  renderSumProcTable();
  await refreshHistDrill();
}
function syncHistHead() {
  const names = [...histSet];
  $("histDrillTitle").textContent = names.length > 1 ? `进程趋势对比(${names.length})` : "进程趋势:" + (names[0] || "");
  $("histDrillCount").textContent = `${names.length}/${DRILL_MAX}`;
  renderPickChips("histDrillPick", names, toggleHistDrill);
}
function closeHistDrill() {
  $("histDrillPanel").style.display = "none";
  histSet.clear(); histSig = ""; histPending = false;
  renderSumProcTable();
}
async function refreshHistDrill() {
  if (!histSet.size || !curSumId) return;
  if (histBusy) { histPending = true; return; }   // 同实时侧:在途时记 pending,结束后补跑
  const names = [...histSet];
  const q = rangeParams();
  const sig = curSumId + "|" + names.join(",") + "|" + q;
  if (sig === histSig) return;
  histBusy = true;
  try {
    const r = await api(`/api/trend?id=${encodeURIComponent(curSumId)}&name=${encodeURIComponent(names.join(","))}${q}`);
    // 面板已被关闭 / 会话已切换:结果作废,避免把旧数据画到新会话的隐藏面板上
    if (!histSet.size) return;
    if (r.error) { toast("趋势获取失败:" + r.error, "error"); return; }
    if ([...histSet].join(",") !== names.join(",") || curSumId !== sig.split("|")[0]) { histPending = true; return; }
    histSig = sig;
    const trends = (r.trends || (r.points ? [{ name: r.name, points: r.points }] : []))
      .filter((t) => (t.points || []).length);
    if (!trends.length) {
      // 不能只弹 toast 就返回:面板里会残留上一个进程的曲线,造成「选了 A 却显示 B」
      HIST_SPECS.forEach((sp) => { const cv = $(sp.canvasId); if (cv) drawChart(cv, [], { empty: "所选进程在该区间内无采样点" }); });
      toast("所选进程在该区间内无采样点", "warn");
      return;
    }
    const first = trends.map((t) => t.points[0].ts).filter((v) => v != null);
    const base = first.length ? Math.min(...first) : 0;
    paintTrends(trends, HIST_SPECS, base);
  } finally {
    histBusy = false;
    if (histPending) { histPending = false; setTimeout(refreshHistDrill, 0); }
  }
}
$("histDrillClear").addEventListener("click", closeHistDrill);
$("histDrillClose").addEventListener("click", closeHistDrill);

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
  // 下拉项带上真实开始时间,便于区分同名/同标签的多次采集
  const opts = allSessions.map((s) =>
    `<option value="${esc(s.id)}">${esc(s.label || s.id)} · ${esc(fmtClock(s.started_at, true))}</option>`).join("");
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
  if (!a || !b || a === b) { toast("请选择两个不同的会话", "error"); return; }
  $("cmpBtn").disabled = true;
  const r = await api(`/api/compare?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`);
  $("cmpBtn").disabled = false;
  if (r.error) { toast("对比失败:" + r.error, "error"); return; }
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
  // head 脚本已落定主题,这里只回填按钮字符/title(不写 localStorage)
  applyTheme(document.documentElement.dataset.theme || "dark", false);
  loadChartPick(true); applyChartPick();   // 恢复上次的曲线选择(默认仅 CPU/内存)
  await loadDevices();
  await initThresholds();
  await loadSessions();
  setInterval(() => { if (!document.hidden) loadDevices(); }, 15000);
  // 刷新页面后自动接管仍在运行的会话(避免"重开页面图表从零开始/无法停止")
  try {
    const list = await api("/api/sessions");
    const arr = Array.isArray(list) ? list : (list.sessions || []);
    const run = arr.find((s) => s.status === "running");
    if (run) {
      sid = run.id; samples = []; since = 0; meta = null;
      droppedBase = 0; sessionT0 = null; chartState.clear(); resetAlerts(); closeDrill();
      $("startBtn").disabled = true; $("stopBtn").disabled = false;
      $("runState").textContent = "已接管运行中的采集 " + sid;
      startPolling();
    }
  } catch (e) { /* 忽略 */ }
})();