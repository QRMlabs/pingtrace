let targets = [];
let activeTargetId = null;
let currentView = "split";
let windowMinutes = 15;
let selectedHops = new Set();
let chartInstances = {};
let serverClockOffsetSec = 0; // browser clock minus server clock

// --- Request helpers ---
// Every fetch gets a timeout so a hung request can never wedge a refresh loop forever.
function apiFetch(url, opts = {}, timeoutMs = 10000) {
  return fetch(url, { ...opts, signal: AbortSignal.timeout(timeoutMs) });
}

// Wrap a refresh function so at most one run is in flight. Calls that arrive while it's
// running collapse into a single follow-up run, instead of piling up unbounded requests
// (which used to slowly overwhelm the backend and make the UI appear to freeze).
function coalesce(fn) {
  let running = null;
  let pending = false;
  return function () {
    if (running) {
      pending = true;
      return running;
    }
    running = (async () => {
      try {
        do {
          pending = false;
          try {
            await fn();
          } catch (err) {
            console.warn(`${fn.name} failed:`, err);
          }
        } while (pending);
      } finally {
        running = null;
      }
    })();
    return running;
  };
}

// --- Theme Management ---
const themeSelect = document.getElementById("themeSelect");
const savedTheme = localStorage.getItem("pingtrace-theme") || "midnight";
document.documentElement.setAttribute("data-theme", savedTheme);
themeSelect.value = savedTheme;

themeSelect.addEventListener("change", () => {
  const theme = themeSelect.value;
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem("pingtrace-theme", theme);
  refreshCharts();
});

// --- View Switcher ---
document.querySelectorAll("#viewSwitcher button").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#viewSwitcher button").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    currentView = btn.dataset.view;

    const stdWs = document.getElementById("standardWorkspace");
    const termWs = document.getElementById("terminalWorkspace");
    const chartsPanel = document.getElementById("chartsPanel");

    if (currentView === "terminal") {
      stdWs.classList.add("hidden");
      termWs.classList.remove("hidden");
      refreshTerminalView();
    } else {
      termWs.classList.add("hidden");
      stdWs.classList.remove("hidden");
      if (currentView === "compact") {
        chartsPanel.classList.add("hidden");
        refreshSummary();
      } else {
        chartsPanel.classList.remove("hidden");
        refreshCharts();
      }
    }
  });
});

// --- Target Management ---
async function loadTargets() {
  const res = await apiFetch("/api/targets");
  targets = await res.json();
  const select = document.getElementById("targetSelect");
  select.innerHTML = "";

  targets.forEach((t) => {
    const opt = document.createElement("option");
    opt.value = t.id;
    opt.textContent = t.alias ? `${t.alias} (${t.host})` : t.host;
    select.appendChild(opt);
  });

  if (targets.length > 0) {
    if (!activeTargetId || !targets.some((t) => t.id === activeTargetId)) {
      activeTargetId = targets.at(0).id;
    }
    select.value = activeTargetId;
    const activeObj = targets.find((t) => t.id === activeTargetId);
    if (activeObj) {
      document.getElementById("intervalSelect").value = String(activeObj.interval_sec);
    }
    await refreshSummary();
    await refreshCharts();
  }
}

document.getElementById("targetSelect").addEventListener("change", async (e) => {
  activeTargetId = Number(e.target.value);
  const activeObj = targets.find((t) => t.id === activeTargetId);
  if (activeObj) {
    document.getElementById("intervalSelect").value = String(activeObj.interval_sec);
  }
  selectedHops.clear();
  await refreshSummary();
  await refreshCharts();
});

document.getElementById("intervalSelect").addEventListener("change", async (e) => {
  if (!activeTargetId) return;
  const interval_sec = Number(e.target.value);
  const res = await apiFetch(`/api/targets/${activeTargetId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ interval_sec }),
  });
  if (res.ok) {
    const updated = await res.json();
    const idx = targets.findIndex((t) => t.id === activeTargetId);
    if (idx !== -1) targets[idx] = updated;
  }
});

document.getElementById("windowSelect").addEventListener("change", async (e) => {
  windowMinutes = Number(e.target.value);
  if (currentView === "terminal") {
    await refreshTerminalView();
  } else {
    await refreshSummary();
    await refreshCharts();
  }
});

document.getElementById("addTargetBtn").addEventListener("click", async () => {
  const host = document.getElementById("newHostInput").value.trim();
  const alias = document.getElementById("newAliasInput").value.trim();
  if (!host) return;

  const res = await apiFetch("/api/targets", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ host, alias: alias || null }),
  });

  if (res.ok) {
    const created = await res.json();
    document.getElementById("newHostInput").value = "";
    document.getElementById("newAliasInput").value = "";
    activeTargetId = created.id;
    selectedHops.clear();
    await loadTargets();
  }
});

document.getElementById("deleteTargetBtn").addEventListener("click", async () => {
  if (!activeTargetId) return;
  await apiFetch(`/api/targets/${activeTargetId}`, { method: "DELETE" });
  activeTargetId = null;
  selectedHops.clear();
  await loadTargets();
});

// --- Horizontal Range Mini-Graph Builder ---
function buildMiniGraphHTML(hop, target) {
  const warnMs = target.warn_ms || 100;
  const badMs = target.bad_ms || 200;
  const scaleMax = Math.max(badMs * 1.4, hop.max_ms || 0, 50);

  const goodPct = Math.min(100, (warnMs / scaleMax) * 100);
  const warnPct = Math.min(100 - goodPct, ((badMs - warnMs) / scaleMax) * 100);

  if (hop.min_ms == null || hop.max_ms == null) {
    return `<div class="mini-graph">
      <div class="zone-good" style="width:${goodPct}%"></div>
      <div class="zone-warn" style="width:${warnPct}%"></div>
      <div class="zone-bad"></div>
    </div>`;
  }

  const minPct = Math.min(99, (hop.min_ms / scaleMax) * 100);
  const maxPct = Math.min(99, (hop.max_ms / scaleMax) * 100);
  const avgPct = Math.min(98, (hop.avg_ms / scaleMax) * 100);
  const curPct = hop.last_rtt_ms != null ? Math.min(98, (hop.last_rtt_ms / scaleMax) * 100) : null;
  const widthPct = Math.max(1.5, maxPct - minPct);

  return `
    <div class="mini-graph" title="Min: ${hop.min_ms.toFixed(1)}ms | Avg: ${hop.avg_ms.toFixed(1)}ms | Max: ${hop.max_ms.toFixed(1)}ms | Cur: ${hop.last_rtt_ms != null ? hop.last_rtt_ms.toFixed(1) + 'ms' : 'DROP'}">
      <div class="zone-good" style="width:${goodPct}%"></div>
      <div class="zone-warn" style="width:${warnPct}%"></div>
      <div class="zone-bad"></div>
      <div class="whisker-line" style="left:${minPct}%; width:${widthPct}%"></div>
      <div class="avg-tick" style="left:${avgPct}%"></div>
      ${curPct !== null ? `<div class="cur-tick" style="left:${curPct}%"></div>` : ""}
    </div>
  `;
}

// --- Render Hop Table (Split & Compact Views) ---
let collapsedTargets = new Set();

function renderHopRowHTML(h, targetObj, treePrefix = "") {
  const isSelected = selectedHops.has(h.hop_number);
  const fmt = (v) => (v != null ? `${v.toFixed(1)} ms` : "—");
  const statusClass = h.status === "UP" ? "status-up" : "status-down";
  const hopCol = treePrefix
    ? `<span class="tree-branch-indent">${treePrefix}</span>${h.hop_number}`
    : `${h.hop_number}`;
  const ipStyle = treePrefix ? "padding-left: calc(10px + 2ch);" : "";

  return `
    <td><input type="checkbox" ${isSelected ? "checked" : ""} /></td>
    <td class="mono">${hopCol}</td>
    <td class="${statusClass}">${h.status}</td>
    <td class="mono" style="${ipStyle}">${h.ip_address}</td>
    <td style="color: var(--text-secondary)">${h.hostname || ""}</td>
    <td class="mono">${fmt(h.avg_ms)}</td>
    <td class="mono">${fmt(h.min_ms)}</td>
    <td class="mono">${fmt(h.max_ms)}</td>
    <td class="mono" style="font-weight:700">${h.last_rtt_ms != null ? h.last_rtt_ms.toFixed(1) + " ms" : "DROP"}</td>
    <td class="mono">${fmt(h.jitter_ms)}</td>
    <td class="mono" style="color:${h.pl_pct > 0 ? "var(--down-color)" : "inherit"}">${h.pl_pct.toFixed(1)}%</td>
    <td>${buildMiniGraphHTML(h, targetObj)}</td>
  `;
}

async function refreshSummaryNow() {
  if (!activeTargetId) return;
  const tbody = document.getElementById("hopTableBody");

  // In Compact Row View, show ALL targets as collapsible retro ASCII trees!
  if (currentView === "compact" && targets.length > 0) {
    const summaries = await Promise.all(
      targets.map((t) =>
        apiFetch(`/api/targets/${t.id}/summary?window_minutes=${windowMinutes}`).then((r) => (r.ok ? r.json() : null))
      )
    );

    tbody.innerHTML = "";
    summaries.forEach((data, groupIdx) => {
      if (!data) return;
      if (groupIdx > 0) {
        const spacer = document.createElement("tr");
        spacer.className = "group-spacer";
        spacer.innerHTML = `<td colspan="12"></td>`;
        tbody.appendChild(spacer);
      }
      const t = data.target;
      const hops = data.hops || [];
      const destHop = hops.length > 0 ? hops.at(-1) : null;
      const isCollapsed = collapsedTargets.has(t.id);
      const caret = isCollapsed ? "▸" : "▾";
      const label = t.alias ? `${t.alias} (${t.host})` : t.host;
      const fmt = (v) => (v != null ? `${v.toFixed(1)} ms` : "—");
      const status = destHop ? destHop.status : "WAIT";
      const statusClass = status === "UP" ? "status-up" : "status-down";

      // 1. Parent Target Row (Destination summary on top)
      const parentTr = document.createElement("tr");
      parentTr.className = "tree-parent";
      parentTr.style.cursor = "pointer";
      parentTr.innerHTML = `
        <td></td>
        <td class="mono" style="color: var(--accent)">${caret}</td>
        <td class="${statusClass}">${status}</td>
        <td class="mono" colspan="2" style="color: var(--accent)">◉ ${label}</td>
        <td class="mono">${destHop ? fmt(destHop.avg_ms) : "—"}</td>
        <td class="mono">${destHop ? fmt(destHop.min_ms) : "—"}</td>
        <td class="mono">${destHop ? fmt(destHop.max_ms) : "—"}</td>
        <td class="mono">${destHop && destHop.last_rtt_ms != null ? destHop.last_rtt_ms.toFixed(1) + " ms" : "—"}</td>
        <td class="mono">${destHop ? fmt(destHop.jitter_ms) : "—"}</td>
        <td class="mono" style="color:${destHop && destHop.pl_pct > 0 ? "var(--down-color)" : "inherit"}">${destHop ? destHop.pl_pct.toFixed(1) + "%" : "—"}</td>
        <td>${destHop ? buildMiniGraphHTML(destHop, t) : ""}</td>
      `;
      parentTr.addEventListener("click", () => {
        if (collapsedTargets.has(t.id)) {
          collapsedTargets.delete(t.id);
        } else {
          collapsedTargets.add(t.id);
        }
        refreshSummary();
      });
      tbody.appendChild(parentTr);

      // 2. Indented ASCII Tree Child Hops (including destination hop at └─)
      if (!isCollapsed) {
        hops.forEach((h, idx) => {
          const isLast = idx === hops.length - 1;
          const prefix = isLast ? "└─ " : "├─ ";
          const tr = document.createElement("tr");
          tr.className = isLast ? "tree-child-last" : "tree-child";
          tr.innerHTML = renderHopRowHTML(h, t, prefix);
          tr.addEventListener("click", () => {
            activeTargetId = t.id;
            document.getElementById("targetSelect").value = t.id;
            selectedHops.clear();
            selectedHops.add(h.hop_number);
            // Switch to Split View to inspect this hop graph
            document.querySelector('#viewSwitcher button[data-view="split"]').click();
          });
          tbody.appendChild(tr);
        });
      }
    });
    return;
  }

  // Standard Split View: Single active target table with multi-select checkboxes
  const res = await apiFetch(`/api/targets/${activeTargetId}/summary?window_minutes=${windowMinutes}`);
  if (!res.ok) return;
  const data = await res.json();

  if (selectedHops.size === 0 && data.hops.length > 0) {
    selectedHops.add(data.hops.at(-1).hop_number);
  }

  tbody.innerHTML = "";
  data.hops.forEach((h) => {
    const isSelected = selectedHops.has(h.hop_number);
    const tr = document.createElement("tr");
    if (isSelected) tr.classList.add("selected");
    tr.innerHTML = renderHopRowHTML(h, data.target, "");

    tr.addEventListener("click", (e) => {
      if (e.target.type !== "checkbox") {
        const cb = tr.querySelector('input[type="checkbox"]');
        cb.checked = !cb.checked;
      }
      if (selectedHops.has(h.hop_number)) {
        selectedHops.delete(h.hop_number);
      } else {
        selectedHops.add(h.hop_number);
      }
      refreshSummary();
      refreshCharts();
    });

    tbody.appendChild(tr);
  });
}

const refreshSummary = coalesce(refreshSummaryNow);

document.getElementById("selectAllHops").addEventListener("change", (e) => {
  const checkboxes = document.querySelectorAll("#hopTableBody input[type='checkbox']");
  if (e.target.checked) {
    checkboxes.forEach((_, idx) => selectedHops.add(idx + 1));
  } else {
    selectedHops.clear();
  }
  refreshSummary();
  refreshCharts();
});

// --- Render Stacked Canvas Charts (Split View) ---

function getTickStepSeconds(winMinutes) {
  if (winMinutes <= 5) return 30;        // Every 30s (12:36:00, 12:36:30)
  if (winMinutes <= 15) return 120;      // Every 2m  (12:36:00, 12:38:00)
  if (winMinutes <= 60) return 600;      // Every 10m (12:30:00, 12:40:00)
  if (winMinutes <= 360) return 3600;    // Every 1h  (12:00, 13:00)
  return 14400;                          // Every 4h  (08:00, 12:00)
}

function drawHopCanvas(canvas, seriesData, target) {
  const dpr = window.devicePixelRatio || 1;
  const width = canvas.parentElement.clientWidth || 800;
  const height = 160;
  canvas.width = width * dpr;
  canvas.height = height * dpr;
  canvas.style.width = width + "px";
  canvas.style.height = height + "px";

  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);

  const styles = getComputedStyle(document.documentElement);
  const textColor = styles.getPropertyValue("--text-secondary").trim();
  const gridColor = styles.getPropertyValue("--border-color").trim();
  const lineColor = styles.getPropertyValue("--accent").trim();
  const lossColor = styles.getPropertyValue("--down-color").trim();
  const zoneGood = styles.getPropertyValue("--zone-good").trim();
  const zoneWarn = styles.getPropertyValue("--zone-warn").trim();
  const zoneBad = styles.getPropertyValue("--zone-bad").trim();

  const padL = 52, padR = 42, padT = 10, padB = 24;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const rtts = seriesData.rtt;
  const pls = seriesData.pl;
  const times = seriesData.timestamps;
  const validRtts = rtts.filter((v) => v !== null);
  const maxRtt = Math.max(validRtts.length ? Math.max(...validRtts) * 1.2 : 50, (target?.warn_ms || 100) * 1.2, 10);

  // Sliding real-time X-axis locked to [now - window, now]
  const nowSec = Date.now() / 1000 - serverClockOffsetSec;
  const windowSec = windowMinutes * 60;
  const startSec = nowSec - windowSec;

  const xForTime = (t) => padL + ((t - startSec) / windowSec) * plotW;
  const yForMs = (ms) => padT + plotH - (Math.min(ms, maxRtt) / maxRtt) * plotH;

  // Threshold background bands (Green / Yellow / Red)
  const warnMs = target?.warn_ms || 100;
  const badMs = target?.bad_ms || 200;
  const yWarn = yForMs(warnMs);
  const yBad = yForMs(badMs);

  ctx.fillStyle = zoneGood;
  ctx.fillRect(padL, yWarn, plotW, padT + plotH - yWarn);
  if (yWarn > padT) {
    ctx.fillStyle = zoneWarn;
    ctx.fillRect(padL, Math.max(padT, yBad), plotW, yWarn - Math.max(padT, yBad));
  }
  if (yBad > padT) {
    ctx.fillStyle = zoneBad;
    ctx.fillRect(padL, padT, plotW, yBad - padT);
  }

  // Horizontal grid & Y-axis labels
  ctx.strokeStyle = gridColor;
  ctx.fillStyle = textColor;
  ctx.font = "11px monospace";
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const val = (maxRtt / 4) * i;
    const y = padT + plotH - (plotH / 4) * i;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(padL + plotW, y);
    ctx.stroke();
    ctx.fillText(val.toFixed(0) + "ms", 4, y + 4);
  }

  // Right-side Packet Loss % labels
  ctx.fillStyle = lossColor;
  ctx.fillText("100%", padL + plotW + 6, padT + 10);
  ctx.fillText("0%", padL + plotW + 6, padT + plotH);

  // Evenly aligned X-axis timestamps & vertical marker lines
  const stepSec = getTickStepSeconds(windowMinutes);
  const firstTick = Math.ceil(startSec / stepSec) * stepSec;
  ctx.textAlign = "center";
  for (let tick = firstTick; tick <= nowSec; tick += stepSec) {
    const x = xForTime(tick);
    if (x < padL + 15 || x > padL + plotW - 15) continue;

    // Vertical marker line matching textColor
    ctx.save();
    ctx.strokeStyle = textColor;
    ctx.globalAlpha = 0.25;
    ctx.setLineDash(new Array(3, 3));
    ctx.beginPath();
    ctx.moveTo(x, padT);
    ctx.lineTo(x, padT + plotH);
    ctx.stroke();
    ctx.restore();

    // Timestamp label
    const d = new Date(tick * 1000);
    const label = windowMinutes <= 60
      ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false })
      : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
    ctx.fillStyle = textColor;
    ctx.fillText(label, x, height - 6);
  }
  ctx.textAlign = "left";

  // Clip data drawing strictly inside the plot box
  ctx.save();
  ctx.beginPath();
  ctx.rect(padL, padT, plotW, plotH);
  ctx.clip();

  // Packet Loss vertical red bars
  const intervalSec = target?.interval_sec || 1;
  const barW = Math.max(2, (intervalSec / windowSec) * plotW);
  ctx.fillStyle = lossColor;
  for (let i = 0; i < pls.length; i++) {
    if (pls[i] > 0 && times[i] >= startSec) {
      const x = xForTime(times[i]);
      const barH = (pls[i] / 100) * plotH;
      ctx.globalAlpha = 0.45;
      ctx.fillRect(x - barW / 2, padT + plotH - barH, barW, barH);
      ctx.globalAlpha = 1.0;
    }
  }

  // Latency line
  ctx.strokeStyle = lineColor;
  ctx.lineWidth = 2;
  ctx.beginPath();
  let penDown = false;
  for (let i = 0; i < rtts.length; i++) {
    if (rtts[i] === null || times[i] < startSec) {
      penDown = false;
      continue;
    }
    const x = xForTime(times[i]);
    const y = yForMs(rtts[i]);
    if (!penDown) {
      ctx.moveTo(x, y);
      penDown = true;
    } else {
      ctx.lineTo(x, y);
    }
  }
  ctx.stroke();
  ctx.restore();
}

async function refreshChartsNow() {
  if (currentView !== "split" || !activeTargetId) return;
  const container = document.getElementById("chartsContainer");
  const emptyMsg = document.getElementById("chartsEmptyMsg");

  if (selectedHops.size === 0) {
    emptyMsg.classList.remove("hidden");
    container.innerHTML = "";
    return;
  }
  emptyMsg.classList.add("hidden");

  const res = await apiFetch(`/api/targets/${activeTargetId}/history?window_minutes=${windowMinutes}`);
  if (!res.ok) return;
  const hist = await res.json();
  if (hist.server_time) serverClockOffsetSec = Date.now() / 1000 - hist.server_time;
  const activeTarget = targets.find((t) => t.id === activeTargetId);

  const sortedHops = Array.from(selectedHops).sort((a, b) => a - b);

  Array.from(container.children).forEach((el) => {
    const hopId = Number(el.dataset.hop);
    if (!selectedHops.has(hopId)) el.remove();
  });

  sortedHops.forEach((hopNum) => {
    const seriesData = hist.hops[hopNum];
    if (!seriesData || seriesData.timestamps.length === 0) return;

    let card = container.querySelector(`[data-hop="${hopNum}"]`);
    if (!card) {
      card = document.createElement("div");
      card.className = "chart-card";
      card.dataset.hop = hopNum;
      card.innerHTML = `
        <div class="chart-card-header">
          <strong>Hop #${hopNum} — Latency (ms) &amp; Packet Loss (%)</strong>
          <span class="chart-window-label">Window: ${windowMinutes}m</span>
        </div>
        <canvas id="canvas-hop-${hopNum}"></canvas>
      `;
      container.appendChild(card);
    } else {
      card.querySelector(".chart-window-label").textContent = `Window: ${windowMinutes}m`;
    }
    drawHopCanvas(document.getElementById(`canvas-hop-${hopNum}`), seriesData, activeTarget);
  });
}
const refreshCharts = coalesce(refreshChartsNow);

// --- Render Terminal / NOC View ---
function buildAnsiSparkline(seriesData, targetObj) {
  const width = 24;
  if (!seriesData || !seriesData.rtt || seriesData.rtt.length === 0) {
    return `<span style="color:#333">${"·".repeat(width)}</span>`;
  }

  const rtts = seriesData.rtt;
  const warnMs = targetObj?.warn_ms || 100;
  const badMs = targetObj?.bad_ms || 200;
  const blocks = new Array("▁", "▂", "▃", "▄", "▅", "▆", "▇", "█");

  // Downsample into `width` buckets
  const buckets = [];
  const step = rtts.length / width;
  for (let i = 0; i < width; i++) {
    const sIdx = Math.floor(i * step);
    const eIdx = Math.max(sIdx + 1, Math.floor((i + 1) * step));
    const slice = rtts.slice(sIdx, eIdx);
    if (slice.length === 0) {
      buckets.push(undefined);
      continue;
    }
    const valid = slice.filter((v) => v !== null);
    if (valid.length === 0) {
      buckets.push(null); // All drops in this bucket
    } else {
      const avg = valid.reduce((a, b) => a + b, 0) / valid.length;
      buckets.push(avg);
    }
  }

  const validVals = buckets.filter((v) => v !== null && v !== undefined);
  const scaleMax = Math.max(badMs, validVals.length ? Math.max(...validVals) : 50, 10);

  return buckets
    .map((val) => {
      if (val === undefined) return `<span style="color:#333">·</span>`;
      if (val === null) return `<span style="color:#ff3333; font-weight:700">✕</span>`;

      const ratio = Math.min(1, Math.max(0, val / scaleMax));
      const idx = Math.min(blocks.length - 1, Math.floor(ratio * blocks.length));
      const ch = blocks[idx];

      let color = "#00ff41"; // Healthy green
      if (val >= badMs) color = "#ff3333";       // Bad red
      else if (val >= warnMs) color = "#ffcc00"; // Warn amber

      return `<span style="color:${color}">${ch}</span>`;
    })
    .join("");
}

async function refreshTerminalViewNow() {
  if (currentView !== "terminal") return;
  document.getElementById("terminalClock").textContent = new Date().toLocaleTimeString([], { hour12: false });

  const res = await apiFetch("/api/states");
  if (!res.ok) return;
  let rows = await res.json();

  const showAll = document.getElementById("terminalAllTargets").checked;
  if (!showAll && activeTargetId) {
    rows = rows.filter((r) => r.target_id === activeTargetId);
  }

  // Group hops by target_id
  const grouped = new Map();
  rows.forEach((r) => {
    if (!grouped.has(r.target_id)) grouped.set(r.target_id, []);
    grouped.get(r.target_id).push(r);
  });

  // Fetch rolling history for all visible targets in parallel for the ANSI sparklines
  const targetIds = Array.from(grouped.keys());
  const histories = {};
  await Promise.all(
    targetIds.map(async (tid) => {
      // Sparklines are only ~24 chars wide, so ask the server for a pre-bucketed, small series
      const hRes = await apiFetch(`/api/targets/${tid}/history?window_minutes=${windowMinutes}&max_points=96`);
      if (hRes.ok) {
        const hJson = await hRes.json();
        histories[tid] = hJson.hops || {};
      }
    })
  );

  const tbody = document.getElementById("terminalTableBody");
  tbody.innerHTML = "";

  grouped.forEach((hops, tid) => {
    const targetObj = targets.find((t) => t.id === tid);
    const hopHistMap = histories[tid] || {};
    const dest = hops.at(-1);
    const isUp = dest.status === "UP";
    const color = isUp ? "#00ff41" : "#ff3333";
    const timeStr = dest.last_rtt_ms != null ? `${Math.round(dest.last_rtt_ms)} ms` : "—";
    const sinceStr = new Date(dest.state_changed_at).toLocaleTimeString([], { hour12: false });
    const title = dest.target_alias ? `${dest.target_alias} (${dest.target_host})` : dest.target_host;
    const destSpark = buildAnsiSparkline(hopHistMap[dest.hop_number], targetObj);

    // 1. Parent Target Row (Target / Last Hop summary first)
    const parentTr = document.createElement("tr");
    parentTr.innerHTML = `
      <td style="color:${color}; font-weight:700">◉ ${title}</td>
      <td style="color:${color}; font-weight:700">${dest.status}</td>
      <td style="color:${color}; font-weight:700">${timeStr}</td>
      <td style="color:${color}; font-weight:700">${sinceStr}</td>
      <td style="letter-spacing:1px">${destSpark}</td>
      <td style="color:#555">[TARGET · ${windowMinutes}m]</td>
    `;
    tbody.appendChild(parentTr);

    // 2. Indented ASCII Tree Child Hops (including destination hop at └─)
    hops.forEach((h, idx) => {
      const isLast = idx === hops.length - 1;
      const branch = isLast ? "└─" : "├─";
      const hUp = h.status === "UP";
      const hColor = hUp ? "#00ff41" : "#ff3333";
      const hTime = h.last_rtt_ms != null ? `${Math.round(h.last_rtt_ms)} ms` : "—";
      const hSince = new Date(h.state_changed_at).toLocaleTimeString([], { hour12: false });
      const hopSpark = buildAnsiSparkline(hopHistMap[h.hop_number], targetObj);

      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td style="color:${hColor}; white-space:pre"><span style="color:#555">${branch}</span> ${h.ip_address}</td>
        <td style="color:${hColor}">${h.status}</td>
        <td style="color:${hColor}">${hTime}</td>
        <td style="color:${hColor}">${hSince}</td>
        <td style="letter-spacing:1px">${hopSpark}</td>
        <td style="color:#666">Hop ${h.hop_number}${h.hostname ? " · " + h.hostname : ""}</td>
      `;
      tbody.appendChild(tr);
    });

    // Subtle spacer row between target trees
    const spacer = document.createElement("tr");
    spacer.className = "group-spacer";
    spacer.innerHTML = `<td colspan="6"></td>`;
    tbody.appendChild(spacer);
  });
}

const refreshTerminalView = coalesce(refreshTerminalViewNow);

document.getElementById("terminalAllTargets").addEventListener("change", refreshTerminalView);

// --- Live WebSocket Updates ---
let liveSocket = null;
let lastSocketMsgAt = 0;
const SOCKET_STALE_MS = 30000; // server heartbeats every 10s; 30s of silence = dead socket

function refreshCurrentView() {
  if (currentView === "terminal") {
    refreshTerminalView();
  } else {
    refreshSummary();
    if (currentView === "split") refreshCharts();
  }
}

function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws/live`);
  liveSocket = ws;
  lastSocketMsgAt = Date.now();

  ws.onopen = () => {
    // Catch up on anything missed while disconnected
    refreshCurrentView();
  };

  ws.onmessage = (event) => {
    lastSocketMsgAt = Date.now();
    const msg = JSON.parse(event.data);
    if (msg.type === "sweep") {
      if (currentView === "terminal") {
        refreshTerminalView();
      } else if (currentView === "compact" || msg.target_id === activeTargetId) {
        refreshSummary();
        if (currentView === "split") refreshCharts();
      }
    }
  };

  ws.onerror = () => ws.close();

  ws.onclose = () => {
    if (liveSocket === ws) {
      liveSocket = null;
      setTimeout(connectWebSocket, 2000);
    }
  };
}

// Watchdog: a socket can die silently (laptop sleep, network change, proxy timeout) without
// ever firing onclose. If we haven't heard anything in a while, force a reconnect.
setInterval(() => {
  if (liveSocket && Date.now() - lastSocketMsgAt > SOCKET_STALE_MS) {
    console.warn("Live socket went quiet; reconnecting");
    const dead = liveSocket;
    liveSocket = null;
    dead.close();
    connectWebSocket();
  }
}, 5000);

// Browsers throttle background tabs heavily; refresh right away when the tab comes back.
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") refreshCurrentView();
});

setInterval(() => {
  if (currentView === "split") refreshCharts();
}, 2000);

loadTargets();
connectWebSocket();
