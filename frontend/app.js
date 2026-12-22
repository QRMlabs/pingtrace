let targets = [];
let activeTargetId = null;
let currentView = "split";
// Time range shown everywhere: a live window ending now ({mode:"live", minutes}) or a
// fixed absolute range ({mode:"absolute", start, end} in epoch seconds), which is static.
let range = { mode: "live", minutes: 15 };
let retentionDays = 90;
let pollingPaused = false; // kill switch state (server is the source of truth)
// Graph selections per target: targetId -> Set of row keys. Keys identify routers, not
// positions, so a selection follows a router if the route moves it to another hop:
//   "dest"          the destination, wherever it is
//   "ip:<address>"  a router
//   "pos:<n>"       a hop position that has never answered ("???")
// A target that isn't in the map has never been viewed, so it gets the default
// (destination only) on first view.
const hopSelections = new Map();

let serverClockOffsetSec = 0; // browser clock minus server clock
const lastSweepAt = new Map(); // targetId -> Date.now() when its last live sweep arrived

const $ = (id) => document.getElementById(id);
const CHARTS_HEIGHT_KEY = "pingtrace-charts-height";
const AUTO_SCALE_KEY = "pingtrace-autoscale";
const DEFAULT_CHART_HEIGHT = 160;

// Route-change ticks on graphs: on/off, toggled from any graph's legend, remembered
const ROUTE_MARKERS_KEY = "pingtrace-route-markers";
let showRouteMarkers = localStorage.getItem(ROUTE_MARKERS_KEY) !== "0";
// Endpoint-change ticks (the pinned destination IP moved): same idea, own toggle
const ENDPOINT_MARKERS_KEY = "pingtrace-endpoint-markers";
let showEndpointMarkers = localStorage.getItem(ENDPOINT_MARKERS_KEY) !== "0";

function selectedHopsFor(targetId) {
  if (!hopSelections.has(targetId)) hopSelections.set(targetId, new Set());
  return hopSelections.get(targetId);
}

function targetLabel(t) {
  return (t.alias ? `${t.alias} (${t.host})` : t.host) + pinText(t);
}

// Sticky DNS pin: a hostname target is traced at one IP, kept while DNS still returns it
// (see backend/resolve.py). " → 203.0.113.10 (1 of 4)", or "" for IP-address targets.
function pinText(t) {
  if (!t?.resolved_ip || t.resolved_ip === t.host) return "";
  const n = (t.resolved_addrs || []).length;
  return ` → ${t.resolved_ip}${n > 1 ? ` (1 of ${n})` : ""}`;
}

function pinTitle(t) {
  const addrs = (t.resolved_addrs || []).join(", ");
  const checked = t.resolved_at ? formatLocal(Date.parse(t.resolved_at) / 1000) : "?";
  return `${t.host} is traced at ${t.resolved_ip}, kept as long as DNS still returns it. ` +
    `DNS returned: ${addrs || "?"} (last checked ${checked}).`;
}

// Route-change info for a table row (lifetime, since the target was added)
function routeChangeTitle(h) {
  if (!h.route_changes) return "";
  const n = h.route_changes;
  const last = h.last_route_change ? formatLocal(Date.parse(h.last_route_change) / 1000) : "?";
  const seen = (h.routers_seen || []).join(", ");
  return `The router at hop ${h.hop_number} has changed ${n} time${n === 1 ? "" : "s"} since this target was added (last: ${last}). Routers seen here: ${seen}`;
}

function ipCellAttrs(h) {
  return h.route_changes ? ` class="mono route-changed" title="${routeChangeTitle(h)}"` : ` class="mono"`;
}

// --- Time range helpers ---
const isAbsolute = () => range.mode === "absolute";

function rangeQuery() {
  return isAbsolute()
    ? `start=${range.start}&end=${range.end}`
    : `window_minutes=${range.minutes}`;
}

function humanMinutes(minutes) {
  const units = [
    [525600, "year"], [43200, "month"], [10080, "week"], [1440, "day"], [60, "hour"], [1, "minute"],
  ];
  for (const [size, name] of units) {
    // "7 days" reads better than "1 week"; use weeks from 2 weeks up
    if (size === 10080 && minutes < 20160) continue;
    if (minutes >= size && minutes % size === 0) {
      const n = minutes / size;
      return `${n} ${name}${n === 1 ? "" : "s"}`;
    }
  }
  return `${minutes} minutes`;
}

const pad2 = (n) => String(n).padStart(2, "0");
function formatLocal(epochSec, withSeconds = true) {
  const d = new Date(epochSec * 1000);
  const base = `${d.getFullYear()}/${pad2(d.getMonth() + 1)}/${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  return withSeconds ? `${base}:${pad2(d.getSeconds())}` : base;
}

// Parse "YYYY/MM/DD HH:MM[:SS]" (also accepts - separators or a T) as local time
function parseLocal(text) {
  const m = text.trim().match(/^(\d{4})[\/-](\d{1,2})[\/-](\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?$/);
  if (!m) return null;
  const [y, mo, d, h, mi, sec] = m.slice(1).map((v) => Number(v || 0));
  const date = new Date(y, mo - 1, d, h, mi, sec);
  // Reject impossible dates (e.g. 2026/02/31) that JS would silently roll over
  if (date.getFullYear() !== y || date.getMonth() !== mo - 1 || date.getDate() !== d) return null;
  if (h > 23 || mi > 59 || sec > 59) return null;
  return Math.floor(date.getTime() / 1000);
}

// Short label for graph headers and NOC ("15m", "last 3 weeks", "11/20 08:00 → 11/21 08:00")
function rangeLabel() {
  if (isAbsolute()) return `${formatLocal(range.start, false)} → ${formatLocal(range.end, false)}`;
  return range.minutes < 60 ? `last ${range.minutes}m` : `last ${humanMinutes(range.minutes)}`;
}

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
  redrawCharts();
});

// --- View Switcher ---
// Views: "overview" (graphs only), "split" (Selectable), "compact" (Trace View), "terminal" (NOC View)
function setView(view) {
  currentView = view;
  document.querySelectorAll("#viewSwitcher button").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === view);
  });

  const isTerminal = view === "terminal";
  $("standardWorkspace").classList.toggle("hidden", isTerminal);
  $("terminalWorkspace").classList.toggle("hidden", !isTerminal);

  $("tablePanel").classList.toggle("hidden", view === "overview");
  $("panelResizer").classList.toggle("hidden", view !== "split");
  $("chartsPanel").classList.toggle("hidden", view === "compact");
  $("chartsPanel").classList.toggle("fill", view === "overview");
  $("autoScaleLabel").classList.toggle("hidden", !(view === "split" || view === "overview"));

  // The draggable split height only applies to Selectable; Overview fills the workspace
  const savedHeight = localStorage.getItem(CHARTS_HEIGHT_KEY);
  $("chartsPanel").style.height = view === "split" && savedHeight ? `${savedHeight}px` : "";

  // Overview and Selectable show different sets of graphs; start clean on every switch
  $("chartsContainer").innerHTML = "";
  refreshCurrentView();
}

document.querySelectorAll("#viewSwitcher button").forEach((btn) => {
  btn.addEventListener("click", () => setView(btn.dataset.view));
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
    opt.textContent = targetLabel(t);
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
  }
  refreshCurrentView();
}

document.getElementById("targetSelect").addEventListener("change", async (e) => {
  activeTargetId = Number(e.target.value);
  const activeObj = targets.find((t) => t.id === activeTargetId);
  if (activeObj) {
    document.getElementById("intervalSelect").value = String(activeObj.interval_sec);
  }
  refreshCurrentView();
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

// Range picker: presets apply directly; Custom…/Absolute… open a dialog. Applied custom
// and absolute ranges show as their own entry in the dropdown.
let lastRangeSelectValue = "15";

function applyRange(newRange) {
  range = newRange;
  overviewCache.clear();
  if (isAbsolute()) lastSweepAt.clear(); // nothing is live while a fixed range is shown
  refreshCurrentView();
}

function showAppliedRangeOption(label) {
  const opt = $("appliedRangeOption");
  opt.textContent = label;
  opt.hidden = false;
  $("windowSelect").value = "applied";
  lastRangeSelectValue = "applied";
}

$("windowSelect").addEventListener("change", (e) => {
  const value = e.target.value;
  if (value === "custom") return openCustomRangeDialog();
  if (value === "absolute") return openAbsoluteRangeDialog();
  if (value === "applied") return;
  $("appliedRangeOption").hidden = true;
  lastRangeSelectValue = value;
  applyRange({ mode: "live", minutes: Number(value) });
});

function retentionWarning(oldestEpochSec) {
  const keptFrom = Date.now() / 1000 - retentionDays * 86400;
  return oldestEpochSec < keptFrom
    ? `Only the last ${retentionDays} days are kept, so the older part of this range will be empty.`
    : "";
}

function openCustomRangeDialog() {
  const dlg = $("customRangeDialog");
  const update = () => {
    const minutes = Number($("customAmount").value) * Number($("customUnit").value);
    $("customWarning").textContent = minutes > 0 ? retentionWarning(Date.now() / 1000 - minutes * 60) : "";
  };
  $("customAmount").oninput = update;
  $("customUnit").onchange = update;
  update();
  dlg.onclose = () => {
    const amount = Math.floor(Number($("customAmount").value));
    if (dlg.returnValue === "apply" && amount >= 1) {
      const minutes = amount * Number($("customUnit").value);
      showAppliedRangeOption(`Last ${humanMinutes(minutes)}`);
      applyRange({ mode: "live", minutes });
    } else {
      $("windowSelect").value = lastRangeSelectValue; // cancelled: put the picker back
    }
  };
  dlg.returnValue = "";
  dlg.showModal();
}

function openAbsoluteRangeDialog() {
  const dlg = $("absoluteRangeDialog");
  const now = Math.floor(Date.now() / 1000);
  // Prefill: the currently shown range, or the last hour
  const [s0, e0] = isAbsolute() ? [range.start, range.end] : [now - 3600, now];
  $("absStart").value = formatLocal(s0);
  $("absEnd").value = formatLocal(e0);

  const validate = () => {
    const start = parseLocal($("absStart").value);
    const end = parseLocal($("absEnd").value);
    const warn = $("absWarning");
    let error = "";
    if (start == null) error = "Start isn't a valid YYYY/MM/DD HH:MM:SS time.";
    else if (end == null) error = "End isn't a valid YYYY/MM/DD HH:MM:SS time.";
    else if (end <= start) error = "End must be after start.";
    warn.classList.toggle("error", !!error);
    warn.textContent = error || retentionWarning(start);
    $("absApply").disabled = !!error;
    return error ? null : { start, end };
  };
  $("absStart").oninput = validate;
  $("absEnd").oninput = validate;
  validate();

  dlg.onclose = () => {
    const parsed = validate();
    if (dlg.returnValue === "apply" && parsed) {
      showAppliedRangeOption(`${formatLocal(parsed.start, false)} → ${formatLocal(parsed.end, false)}`);
      applyRange({ mode: "absolute", ...parsed });
    } else {
      $("windowSelect").value = lastRangeSelectValue;
    }
  };
  dlg.returnValue = "";
  dlg.showModal();
}

function showAddTargetError(msg) {
  const el = document.getElementById("addTargetError");
  el.textContent = msg || "";
  el.classList.toggle("hidden", !msg);
}
// Editing the host clears a previous error
document.getElementById("newHostInput").addEventListener("input", () => showAddTargetError(null));

document.getElementById("addTargetBtn").addEventListener("click", async () => {
  const host = document.getElementById("newHostInput").value.trim();
  const alias = document.getElementById("newAliasInput").value.trim();
  if (!host) return;

  const btn = document.getElementById("addTargetBtn");
  btn.disabled = true; // the backend resolves the hostname first, which can take a moment
  showAddTargetError(null);
  let res;
  try {
    res = await apiFetch("/api/targets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ host, alias: alias || null }),
    }, 20000); // allow for the backend's DNS check (up to 10s)
  } catch (err) {
    showAddTargetError(`Could not add target: ${err.message}`);
    return;
  } finally {
    btn.disabled = false;
  }

  if (res.ok) {
    const created = await res.json();
    document.getElementById("newHostInput").value = "";
    document.getElementById("newAliasInput").value = "";
    activeTargetId = created.id;
    await loadTargets();
  } else {
    const body = await res.json().catch(() => ({}));
    const detail = typeof body.detail === "string" ? body.detail : null; // 422 validation errors are lists
    showAddTargetError(detail || `Could not add target (HTTP ${res.status})`);
  }
});

document.getElementById("deleteTargetBtn").addEventListener("click", async () => {
  if (!activeTargetId) return;
  let res;
  try {
    res = await apiFetch(`/api/targets/${activeTargetId}`, { method: "DELETE" });
  } catch (err) {
    alert(`Could not remove target: ${err.message}`);
    return;
  }
  if (!res.ok && res.status !== 404) {
    alert(`Could not remove target (HTTP ${res.status})`);
    return;
  }
  hopSelections.delete(activeTargetId);
  lastSweepAt.delete(activeTargetId);
  activeTargetId = null;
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
  const isSelected = hopSelections.get(targetObj.id)?.has(h.key) ?? false;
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
    <td${ipCellAttrs(h)} style="${ipStyle}">${h.ip_address}${
      h.key === "dest" && pinText(targetObj)
        ? ` <span class="pin-tag" title="${pinTitle(targetObj)}">pinned</span>`
        : ""
    }</td>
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
        apiFetch(`/api/targets/${t.id}/summary?${rangeQuery()}`).then((r) => (r.ok ? r.json() : null))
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
      const label = targetLabel(t);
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
            hopSelections.set(t.id, new Set([h.key]));
            // Jump to Selectable to inspect this hop's graph
            setView("split");
          });
          tbody.appendChild(tr);
        });
      }
    });
    return;
  }

  if (currentView !== "split") return;

  // Selectable view: single active target table with multi-select checkboxes
  const targetId = activeTargetId;
  const res = await apiFetch(`/api/targets/${targetId}/summary?${rangeQuery()}`);
  if (!res.ok) return;
  const data = await res.json();

  // First time this target is viewed: graph only the destination
  if (!hopSelections.has(targetId) && data.hops.length > 0) {
    hopSelections.set(targetId, new Set(["dest"]));
    refreshCharts();
  }
  const selectedHops = selectedHopsFor(targetId);

  tbody.innerHTML = "";
  data.hops.forEach((h) => {
    const isSelected = selectedHops.has(h.key);
    const tr = document.createElement("tr");
    tr.dataset.key = h.key;
    if (isSelected) tr.classList.add("selected");
    tr.innerHTML = renderHopRowHTML(h, data.target, "");

    tr.addEventListener("click", (e) => {
      if (e.target.type !== "checkbox") {
        const cb = tr.querySelector('input[type="checkbox"]');
        cb.checked = !cb.checked;
      }
      if (selectedHops.has(h.key)) {
        selectedHops.delete(h.key);
      } else {
        selectedHops.add(h.key);
      }
      refreshSummary();
      refreshCharts();
    });

    tbody.appendChild(tr);
  });
}

const refreshSummary = coalesce(refreshSummaryNow);

document.getElementById("selectAllHops").addEventListener("change", (e) => {
  if (!activeTargetId || currentView !== "split") return;
  const selectedHops = selectedHopsFor(activeTargetId);
  if (e.target.checked) {
    document.querySelectorAll("#hopTableBody tr[data-key]").forEach((tr) => selectedHops.add(tr.dataset.key));
  } else {
    selectedHops.clear();
  }
  refreshSummary();
  refreshCharts();
});

// --- Render Stacked Canvas Charts (Overview & Selectable) ---

// Tick spacing for the time axis: the smallest round step giving at most ~10 ticks
const TICK_STEPS_SEC = [30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200,
  86400, 172800, 604800, 1209600, 2592000, 7776000, 31536000];
function getTickStepSeconds(spanSec) {
  return TICK_STEPS_SEC.find((s) => spanSec / s <= 10) || TICK_STEPS_SEC.at(-1);
}

function tickLabel(epochSec, spanSec, stepSec) {
  const d = new Date(epochSec * 1000);
  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  const md = `${pad2(d.getMonth() + 1)}/${pad2(d.getDate())}`;
  if (spanSec <= 3600) return `${hm}:${pad2(d.getSeconds())}`;
  if (spanSec <= 36 * 3600) return hm;
  if (spanSec > 400 * 86400) return `${d.getFullYear()}/${md}`;
  return stepSec >= 86400 ? md : `${md} ${hm}`;
}

// view: {start, end} in epoch seconds, as returned with the data. For live ranges end is the
// server time the data was fetched, so a graph only moves when new data arrives, never on
// redraws (resize, theme change, etc.). Absolute ranges are fixed.
// markers: epoch seconds of route changes to draw as thin vertical lines
function drawHopCanvas(canvas, seriesData, target, height = DEFAULT_CHART_HEIGHT, view = null, markers = []) {
  const dpr = window.devicePixelRatio || 1;
  // Fit the card's content box (clientWidth includes padding)
  const parentStyle = getComputedStyle(canvas.parentElement);
  const width =
    canvas.parentElement.clientWidth - parseFloat(parentStyle.paddingLeft) - parseFloat(parentStyle.paddingRight) || 800;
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
  const routeColor = styles.getPropertyValue("--route-changed").trim();

  const padL = 52, padR = 42, padT = 10, padB = 24;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const rtts = seriesData.rtt;
  const pls = seriesData.pl;
  const times = seriesData.timestamps;
  const validRtts = rtts.filter((v) => v !== null);
  const maxRtt = Math.max(validRtts.length ? Math.max(...validRtts) * 1.2 : 50, (target?.warn_ms || 100) * 1.2, 10);

  // X-axis covers [view.start, view.end]
  const nowSec = view?.end ?? Date.now() / 1000 - serverClockOffsetSec;
  const startSec = view?.start ?? nowSec - 900;
  const windowSec = nowSec - startSec;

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
  const stepSec = getTickStepSeconds(windowSec);
  // Align ticks to local time (so day ticks land on local midnight, hours on the hour)
  const tzOffsetSec = -new Date(startSec * 1000).getTimezoneOffset() * 60;
  const firstTick = Math.ceil((startSec + tzOffsetSec) / stepSec) * stepSec - tzOffsetSec;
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
    const label = tickLabel(tick, windowSec, stepSec);
    ctx.fillStyle = textColor;
    ctx.fillText(label, x, height - 6);
  }
  ctx.textAlign = "left";

  // Route-change / endpoint-change markers: a short tick just below the plot's bottom edge.
  // Route changes sit in the middle of the time slice where the route changed (at or
  // before this hop on the path); endpoint changes (the pinned destination IP moved, see
  // backend/resolve.py) at their exact time, in their own color. Drawn outside the plot box
  // so they can never overlap the latency line or loss bars, and a fixed 5px tall so they
  // stay visible at any graph size (a % of the plot height would be ~1px).
  if (markers && markers.length) {
    const mBucket = seriesData.bucketSec || 1;
    const endpointColor = styles.getPropertyValue("--cur-marker").trim();
    const baseY = padT + plotH;
    ctx.save();
    ctx.lineWidth = 2;
    for (const m of markers) {
      const isRoute = m.kind === "route";
      if (isRoute ? !showRouteMarkers : !showEndpointMarkers) continue;
      if (m.t < startSec) continue;
      const x = Math.round(xForTime(isRoute ? m.t + mBucket / 2 : m.t));
      if (x < padL || x > padL + plotW) continue;
      ctx.strokeStyle = isRoute ? routeColor : endpointColor;
      ctx.beginPath();
      ctx.moveTo(x, baseY + 1);
      ctx.lineTo(x, baseY + 6);
      ctx.stroke();
    }
    ctx.restore();
  }

  // Clip data drawing strictly inside the plot box
  ctx.save();
  ctx.beginPath();
  ctx.rect(padL, padT, plotW, plotH);
  ctx.clip();

  // Packet Loss vertical red bars: one per bucket, exactly as wide as the bucket's time
  // slice, with height = share of probes lost in it. (Previously each bar was at least 2px
  // wide even for 1-sample buckets, so single drops looked like solid walls of loss.)
  const bucketSec = seriesData.bucketSec || target?.interval_sec || 1;
  const barW = Math.max(1, (bucketSec / windowSec) * plotW);
  ctx.fillStyle = lossColor;
  for (let i = 0; i < pls.length; i++) {
    if (pls[i] > 0 && times[i] >= startSec) {
      const x = xForTime(times[i]);
      const barH = (pls[i] / 100) * plotH;
      ctx.globalAlpha = 0.45;
      ctx.fillRect(x, padT + plotH - barH, barW, barH);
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

// Canvas height for each graph. With auto-scale on, divide the panel's height evenly so
// every graph fits without scrolling; otherwise use the fixed default.
function chartCanvasHeight(cards) {
  if (!$("autoScaleCharts").checked || cards.length === 0) return DEFAULT_CHART_HEIGHT;
  const panel = $("chartsPanel");
  const cs = getComputedStyle(panel);
  const available = panel.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom) - 2;
  const gap = parseFloat(getComputedStyle($("chartsContainer")).rowGap) || 0;
  // Card chrome = everything in a card except the canvas (header, padding, border)
  const sample = cards[0];
  const canvas = sample.querySelector("canvas");
  const chrome = canvas.offsetHeight ? sample.offsetHeight - canvas.offsetHeight : 44;
  const perCard = (available - gap * (cards.length - 1)) / cards.length - chrome;
  return Math.max(60, Math.floor(perCard));
}

// Redraw every graph from the data it already has (no fetch). Used after resizes,
// divider drags, auto-scale toggles, and theme changes.
function redrawCharts() {
  const panel = $("chartsPanel");
  if (panel.classList.contains("hidden") || panel.clientHeight === 0) return;
  const cards = Array.from($("chartsContainer").children);
  const height = chartCanvasHeight(cards);
  cards.forEach((card) => {
    const c = card._chart;
    if (c) drawHopCanvas(card.querySelector("canvas"), c.series, c.target, height, c.view, c.markers);
  });
}

// Create/update/remove graph cards to match `items`
// ({key, title, series, target, view, onClick, popout}),
// reusing existing cards so the page doesn't flicker on every live update.
function renderChartCards(items) {
  const container = $("chartsContainer");
  const keys = new Set(items.map((i) => i.key));
  Array.from(container.children).forEach((el) => {
    if (!keys.has(el.dataset.key)) el.remove();
  });

  items.forEach((item) => {
    let card = container.querySelector(`[data-key="${item.key}"]`);
    if (!card) {
      card = document.createElement("div");
      card.className = "chart-card";
      card.dataset.key = item.key;
      card.innerHTML = `
        <div class="chart-card-header">
          <strong class="chart-title"></strong>
          <span class="chart-meta">
            <label class="route-legend hidden" title="Ticks below the graph mark when the route changed at or before this hop. Uncheck to hide them on all graphs."><input type="checkbox" class="route-toggle" /> ╹ route change</label>
            <label class="endpoint-legend hidden" title="Ticks below the graph mark when the destination's pinned IP moved because DNS stopped returning it. Uncheck to hide them on all graphs."><input type="checkbox" class="endpoint-toggle" /> ╹ endpoint change</label>
            <span class="chart-window-label"></span>
            ${item.popout ? `<button class="popout-btn" title="Pop out this graph into its own window">⧉</button>` : ""}
          </span>
        </div>
        <canvas></canvas>
      `;
      card.querySelectorAll(".route-legend, .endpoint-legend").forEach((legend) =>
        legend.addEventListener("click", (e) => e.stopPropagation()) // don't open the graph
      );
      card.querySelector(".route-toggle").addEventListener("change", (e) => {
        showRouteMarkers = e.target.checked;
        localStorage.setItem(ROUTE_MARKERS_KEY, showRouteMarkers ? "1" : "0");
        document.querySelectorAll(".route-toggle").forEach((cb) => (cb.checked = showRouteMarkers));
        redrawCharts();
      });
      card.querySelector(".endpoint-toggle").addEventListener("change", (e) => {
        showEndpointMarkers = e.target.checked;
        localStorage.setItem(ENDPOINT_MARKERS_KEY, showEndpointMarkers ? "1" : "0");
        document.querySelectorAll(".endpoint-toggle").forEach((cb) => (cb.checked = showEndpointMarkers));
        redrawCharts();
      });
      const popBtn = card.querySelector(".popout-btn");
      if (popBtn) {
        popBtn.addEventListener("click", (e) => {
          e.stopPropagation(); // don't trigger the card's own click
          openPopout(card._chart);
        });
      }
      if (item.onClick) {
        card.classList.add("clickable");
        card.addEventListener("click", () => card._chart?.onClick?.());
      }
    }
    card.querySelector(".chart-title").textContent = item.title;
    const kinds = new Set((item.markers || []).map((m) => m.kind));
    card.querySelector(".route-legend").classList.toggle("hidden", !kinds.has("route"));
    card.querySelector(".route-toggle").checked = showRouteMarkers;
    card.querySelector(".endpoint-legend").classList.toggle("hidden", !kinds.has("endpoint"));
    card.querySelector(".endpoint-toggle").checked = showEndpointMarkers;
    card.querySelector(".chart-window-label").textContent = isAbsolute() ? rangeLabel() : `Window: ${rangeLabel()}`;
    card._chart = item;
    container.appendChild(card); // (re)append keeps cards in the requested order
  });

  redrawCharts();
}

// Graph plot width in px (card content minus the canvas's axis-label margins). Sent as
// max_points so the server returns about one bucket per pixel column.
function chartPlotPoints() {
  const w = $("chartsContainer").clientWidth || $("chartsPanel").clientWidth || 1200;
  return Math.max(200, Math.floor(w - 24 - 94));
}

// Attach the bucket size to a series so the loss bars can be drawn at the right width
function withBucket(series, hist) {
  return series ? { ...series, bucketSec: hist.bucket_sec } : series;
}

// Route-change marker times relevant to a graph: changes at or before hop `position` on
// the path (a change upstream affects everything after it). Infinity = all changes.
// Destination graphs also get endpoint changes (the pinned IP moved). Returns
// [{t, kind: "route" | "endpoint"}].
function markersFor(hist, position = Infinity, isDest = false) {
  const route = (hist.route_changes || [])
    .filter(([, hop]) => hop <= position)
    .map(([t]) => ({ t, kind: "route" }));
  const endpoint = isDest ? (hist.endpoint_changes || []).map(([t]) => ({ t, kind: "endpoint" })) : [];
  return route.concat(endpoint);
}

function noteServerTime(hist) {
  if (hist && hist.server_time) serverClockOffsetSec = Date.now() / 1000 - hist.server_time;
}

async function refreshChartsNow() {
  if (currentView === "popout") return refreshPopoutNow();
  if (currentView === "overview") return refreshOverviewNow();
  if (currentView !== "split" || !activeTargetId) return;
  const emptyMsg = $("chartsEmptyMsg");
  const targetId = activeTargetId;
  const selectedHops = hopSelections.get(targetId) || new Set();

  if (selectedHops.size === 0) {
    emptyMsg.textContent =
      "Check one or more hops in the table above to display stacked time-series latency & packet-loss graphs.";
    emptyMsg.classList.remove("hidden");
    renderChartCards([]);
    return;
  }
  emptyMsg.classList.add("hidden");

  const res = await apiFetch(
    `/api/targets/${targetId}/history?${rangeQuery()}&max_points=${chartPlotPoints()}&by=ip`
  );
  if (!res.ok) return;
  const hist = await res.json();
  // The view or target may have changed while we were waiting
  if (currentView !== "split" || activeTargetId !== targetId) return;
  noteServerTime(hist);
  const target = targets.find((t) => t.id === targetId);
  // Current hop number of each series (from the same response, so it can't lag behind)
  const positions = hist.positions || {};

  // Graphs in path order; routers pinned earlier that are no longer in the path go last
  const position = (key) => (key === "dest" ? 1e6 : positions[key] ?? 1e5);
  const items = Array.from(selectedHops)
    .sort((a, b) => position(a) - position(b))
    .filter((key) => hist.series?.[key] && hist.series[key].timestamps.length > 0)
    .map((key) => {
      const hopNow = positions[key];
      let title;
      if (key === "dest") title = `Destination${hist.dest_hop ? ` (hop #${hist.dest_hop})` : ""} — Latency (ms) & Packet Loss (%)`;
      else if (key.startsWith("pos:")) title = `Hop #${key.slice(4)} (not answering) — Latency (ms) & Packet Loss (%)`;
      else if (hopNow != null) title = `Hop #${hopNow} · ${key.slice(3)} — Latency (ms) & Packet Loss (%)`;
      else title = `${key.slice(3)} — no longer in the path (pinned) — Latency (ms) & Packet Loss (%)`;
      return {
        key: `t${targetId}-${key}`,
        title,
        series: withBucket(hist.series[key], hist),
        target,
        view: { start: hist.range_start, end: hist.range_end },
        markers: markersFor(hist, key === "dest" || hopNow == null ? Infinity : hopNow, key === "dest"),
        popout: { target: targetId, series: key },
      };
    });
  renderChartCards(items);
}

// Overview: one large graph per target, destination hop only. Click a graph to open
// that target in Selectable. Each target's graph is fetched (and moves) only when that
// target delivers a new sweep, so every graph follows its own polling interval.
const overviewCache = new Map(); // targetId -> { series, destHop, view }
const overviewFetchers = new Map(); // targetId -> coalesced fetch function

function overviewFetcher(targetId) {
  if (!overviewFetchers.has(targetId)) {
    overviewFetchers.set(
      targetId,
      coalesce(async function fetchOverviewTarget() {
        const res = await apiFetch(
          `/api/targets/${targetId}/history?${rangeQuery()}&dest_only=true` +
            `&max_points=${chartPlotPoints()}`
        );
        if (!res.ok) return;
        const hist = await res.json();
        noteServerTime(hist);
        // dest_only returns one series under key 0 (the destination's samples wherever the
        // route put it), plus dest_hop = where the destination is right now
        const series = hist.hops["0"] || null;
        overviewCache.set(targetId, {
          series: withBucket(series, hist),
          destHop: series ? hist.dest_hop : null,
          view: { start: hist.range_start, end: hist.range_end },
          markers: markersFor(hist, Infinity, true), // any route change affects the destination
        });
        if (currentView === "overview") renderOverview();
      })
    );
  }
  return overviewFetchers.get(targetId);
}

function renderOverview() {
  const emptySeries = { timestamps: [], rtt: [], pl: [] };
  const items = targets.map((t) => {
    const cached = overviewCache.get(t.id);
    const hasData = cached && cached.destHop != null;
    return {
      key: `overview-t${t.id}`,
      title: hasData
        ? `◉ ${targetLabel(t)} — destination (hop ${cached.destHop})`
        : `◉ ${targetLabel(t)} — waiting for data…`,
      series: hasData ? cached.series : emptySeries,
      target: t,
      view: cached ? cached.view : null,
      markers: cached ? cached.markers : [],
      popout: { target: t.id, series: "dest" },
      onClick: () => {
        activeTargetId = t.id;
        $("targetSelect").value = t.id;
        $("intervalSelect").value = String(t.interval_sec);
        setView("split");
      },
    };
  });
  renderChartCards(items);
}

async function refreshOverviewNow() {
  if (currentView !== "overview") return;
  const emptyMsg = $("chartsEmptyMsg");
  if (targets.length === 0) {
    emptyMsg.textContent = "No targets yet. Add an IP or domain above with + Trace.";
    emptyMsg.classList.remove("hidden");
    renderChartCards([]);
    return;
  }
  emptyMsg.classList.add("hidden");
  renderOverview(); // show what we have right away
  await Promise.all(targets.map((t) => overviewFetcher(t.id)()));
}

const refreshCharts = coalesce(refreshChartsNow);

// --- Pop-out graphs ---
// Opens one graph in its own window: /?popout=1&target=ID&series=<row key>&<range>
// (row key: "dest", "ip:<router>", or "pos:<n>").
// It stays live (follows its target's updates) for live ranges, static for absolute ones.
function openPopout(chart) {
  if (!chart || !chart.popout) return;
  const params = new URLSearchParams(rangeQuery());
  params.set("popout", "1");
  params.set("target", chart.popout.target);
  params.set("series", chart.popout.series);
  window.open(`/?${params}`, `pingtrace-popout-${chart.key}`, "width=1100,height=360");
}

async function refreshPopoutNow() {
  $("chartsEmptyMsg").classList.add("hidden");
  const { target: targetId, series: which } = POPOUT;
  const target = targets.find((t) => t.id === targetId);
  const isDest = which === "dest";
  const res = await apiFetch(
    `/api/targets/${targetId}/history?${rangeQuery()}&max_points=${chartPlotPoints()}` +
      (isDest ? "&dest_only=true" : "&by=ip")
  );
  if (!res.ok) return;
  const hist = await res.json();
  noteServerTime(hist);
  const empty = { timestamps: [], rtt: [], pl: [] };
  const series = (isDest ? hist.hops?.["0"] : hist.series?.[which]) || empty;
  const name = target ? targetLabel(target) : `target ${targetId}`;
  const title = isDest
    ? `◉ ${name} — destination${hist.dest_hop ? ` (hop ${hist.dest_hop})` : ""}`
    : which.startsWith("pos:")
      ? `◉ ${name} — hop #${which.slice(4)}`
      : `◉ ${name} — router ${which.slice(3)}`;
  document.title = `${title} · PingTrace`;
  renderChartCards([
    {
      key: "popout", title, series: withBucket(series, hist), target,
      view: { start: hist.range_start, end: hist.range_end },
      markers: markersFor(hist, Infinity, isDest),
    },
  ]);
}

// --- Kill switch (logo dot) ---
// Stops all pinging server-side. The state is saved in the database, so it survives page
// reloads and container restarts, and every open browser is told when it changes.
function renderPollingState() {
  const dot = $("killSwitch");
  dot.classList.toggle("stopped", pollingPaused);
  dot.title = pollingPaused
    ? "Polling is STOPPED. Click to resume."
    : "Polling is running. Click to stop all polling.";
  dot.setAttribute("aria-pressed", String(pollingPaused));
  $("pausedLabel").classList.toggle("hidden", !pollingPaused);
  // Red tab icon while stopped, so it's obvious even from a background tab
  $("favicon").href = pollingPaused ? "/static/icons/favicon-stopped.svg" : "/static/icons/favicon.svg";
}

function setPollingPaused(paused) {
  pollingPaused = paused;
  if (paused) lastSweepAt.clear();
  renderPollingState();
}

async function loadPollingState() {
  try {
    const res = await apiFetch("/api/polling");
    if (res.ok) setPollingPaused((await res.json()).paused);
  } catch (err) {
    console.warn("Couldn't load polling state:", err);
  }
}

$("killSwitch").addEventListener("click", async () => {
  const dot = $("killSwitch");
  dot.disabled = true;
  try {
    const res = await apiFetch("/api/polling", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paused: !pollingPaused }),
    });
    if (res.ok) setPollingPaused((await res.json()).paused);
  } catch (err) {
    console.warn("Kill switch failed:", err);
  } finally {
    dot.disabled = false;
  }
});

// --- Auto-scale toggle (remembered across reloads) ---
$("autoScaleCharts").checked = localStorage.getItem(AUTO_SCALE_KEY) === "1";
$("autoScaleCharts").addEventListener("change", (e) => {
  localStorage.setItem(AUTO_SCALE_KEY, e.target.checked ? "1" : "0");
  redrawCharts();
});

// --- Draggable divider between hop table and graphs (Selectable) ---
(function setupPanelResizer() {
  const resizer = $("panelResizer");
  const panel = $("chartsPanel");
  const MIN_CHARTS = 120;
  const MIN_TABLE = 100;

  resizer.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    resizer.setPointerCapture(e.pointerId);
    resizer.classList.add("dragging");
    document.body.classList.add("resizing");
    const wsRect = $("standardWorkspace").getBoundingClientRect();
    const tableTop = $("tablePanel").getBoundingClientRect().top;

    const onMove = (ev) => {
      const maxCharts = wsRect.bottom - tableTop - MIN_TABLE;
      const h = Math.min(maxCharts, Math.max(MIN_CHARTS, wsRect.bottom - ev.clientY));
      panel.style.height = `${Math.round(h)}px`;
    };
    const onUp = () => {
      resizer.classList.remove("dragging");
      document.body.classList.remove("resizing");
      resizer.removeEventListener("pointermove", onMove);
      resizer.removeEventListener("pointerup", onUp);
      resizer.removeEventListener("pointercancel", onUp);
      localStorage.setItem(CHARTS_HEIGHT_KEY, parseInt(panel.style.height, 10));
    };
    resizer.addEventListener("pointermove", onMove);
    resizer.addEventListener("pointerup", onUp);
    resizer.addEventListener("pointercancel", onUp);
  });

  // Double-click: back to the default split
  resizer.addEventListener("dblclick", () => {
    localStorage.removeItem(CHARTS_HEIGHT_KEY);
    panel.style.height = "";
  });
})();

// Redraw graphs whenever the graph panel changes size (window resize, divider drag)
let redrawQueued = false;
new ResizeObserver(() => {
  if (redrawQueued) return;
  redrawQueued = true;
  requestAnimationFrame(() => {
    redrawQueued = false;
    redrawCharts();
  });
}).observe($("chartsPanel"));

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
      const hRes = await apiFetch(`/api/targets/${tid}/history?${rangeQuery()}&max_points=96&by=ip`);
      if (hRes.ok) {
        const hJson = await hRes.json();
        histories[tid] = hJson.series || {};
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
    const statusColor = isUp ? "#00ff41" : "#ff3333";
    const timeStr = dest.last_rtt_ms != null ? `${Math.round(dest.last_rtt_ms)} ms` : "—";
    const sinceStr = new Date(dest.state_changed_at).toLocaleTimeString([], { hour12: false });
    const title = (dest.target_alias ? `${dest.target_alias} (${dest.target_host})` : dest.target_host) + pinText(targetObj);
    const destSpark = buildAnsiSparkline(hopHistMap[dest.key], targetObj);

    // 1. Parent Target Row (Target / Last Hop summary first)
    const parentTr = document.createElement("tr");
    parentTr.innerHTML = `
      <td style="color:var(--accent); font-weight:700">◉ ${title}</td>
      <td style="color:${statusColor}; font-weight:700">${dest.status}</td>
      <td>${timeStr}</td>
      <td>${sinceStr}</td>
      <td style="letter-spacing:1px">${destSpark}</td>
      <td style="color:#555">[TARGET · ${rangeLabel()}]</td>
    `;
    tbody.appendChild(parentTr);

    // 2. Indented ASCII Tree Child Hops (including destination hop at └─)
    hops.forEach((h, idx) => {
      const isLast = idx === hops.length - 1;
      const branch = isLast ? "└─" : "├─";
      const hUp = h.status === "UP";
      const hStatusColor = hUp ? "#00ff41" : "#ff3333";
      const hTime = h.last_rtt_ms != null ? `${Math.round(h.last_rtt_ms)} ms` : "—";
      const hSince = new Date(h.state_changed_at).toLocaleTimeString([], { hour12: false });
      const hopSpark = buildAnsiSparkline(hopHistMap[h.key], targetObj);
      // Router at this hop has changed at some point: show the IP in the route-change color
      const ipAttrs = h.route_changes
        ? ` class="noc-route-changed" title="${routeChangeTitle(h)}"`
        : "";

      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td style="white-space:pre"><span style="color:#555">${branch}</span> <span${ipAttrs}>${h.ip_address}</span></td>
        <td style="color:${hStatusColor}">${h.status}</td>
        <td>${hTime}</td>
        <td>${hSince}</td>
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
  if (currentView === "popout") {
    refreshCharts();
  } else if (currentView === "terminal") {
    refreshTerminalView();
  } else if (currentView === "overview") {
    refreshCharts();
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
    // Catch up on anything missed while disconnected (including kill switch changes, and
    // a server that was restarted with new code)
    loadPollingState();
    loadServerConfig();
    refreshCurrentView();
  };

  ws.onmessage = (event) => {
    lastSocketMsgAt = Date.now();
    const msg = JSON.parse(event.data);
    if (msg.type === "polling") {
      setPollingPaused(msg.paused); // kill switch flipped (maybe from another browser)
      return;
    }
    if (msg.type === "sweep") {
      // A fixed (absolute) range is static: ignore live updates entirely
      if (isAbsolute()) return;
      lastSweepAt.set(msg.target_id, Date.now());
      if (currentView === "popout") {
        if (msg.target_id === activeTargetId) refreshCharts();
      } else if (currentView === "terminal") {
        refreshTerminalView();
      } else if (currentView === "overview") {
        overviewFetcher(msg.target_id)();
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

// --- "time to update" indicator ---
// Follows the target selected in the dropdown (the one whose interval you set there).
// Polling every 1s or faster: a spinning quarter-circle. Slower: a real-time countdown in
// whole seconds to its next expected update (last sweep arrival + interval). If an update
// lands a few ms late, the countdown holds at 1 rather than flashing the spinner.
const SPINNER_FRAMES = ["◴", "◷", "◶", "◵"];
let spinnerFrame = 0;

function tickUpdateIndicator() {
  spinnerFrame = (spinnerFrame + 1) % SPINNER_FRAMES.length;
  const spin = SPINNER_FRAMES[spinnerFrame];
  const target = targets.find((t) => t.id === activeTargetId);

  let text;
  if (pollingPaused) {
    text = "— polling stopped";
  } else if (isAbsolute()) {
    text = "— fixed range, not live";
  } else if (!liveSocket || liveSocket.readyState !== WebSocket.OPEN) {
    text = `${spin} reconnecting`;
  } else if (!target) {
    text = "—";
  } else {
    const intervalMs = Number(target.interval_sec) * 1000;
    const last = lastSweepAt.get(target.id);
    if (intervalMs <= 1000) {
      text = spin;
    } else if (last == null) {
      text = "—"; // no update seen yet since the page loaded
    } else {
      const remainingMs = last + intervalMs - Date.now();
      text = `${Math.max(1, Math.ceil(remainingMs / 1000))}s`;
    }
  }

  // Views showing several targets name which one the countdown belongs to
  const showName = target && currentView !== "split";
  const nameText = showName ? ` (${target.alias || target.host})` : "";
  document.querySelectorAll(".update-indicator").forEach((el) => {
    el.querySelector(".update-target").textContent = nameText;
    el.querySelector(".update-value").textContent = text;
  });
}
setInterval(tickUpdateIndicator, 150);

// Pop-out window? (opened from a graph's ⧉ button)
const popoutParams = new URLSearchParams(location.search);
const POPOUT =
  popoutParams.get("popout") === "1"
    ? { target: Number(popoutParams.get("target")), series: popoutParams.get("series") || "dest" }
    : null;

if (POPOUT) {
  if (popoutParams.has("start") && popoutParams.has("end")) {
    range = { mode: "absolute", start: Number(popoutParams.get("start")), end: Number(popoutParams.get("end")) };
  } else {
    range = { mode: "live", minutes: Number(popoutParams.get("window_minutes")) || 15 };
  }
  activeTargetId = POPOUT.target; // the countdown follows this graph's target
  currentView = "popout";
  document.body.classList.add("popout");
  $("standardWorkspace").classList.remove("hidden");
  $("chartsPanel").classList.add("fill");
  $("chartsPanel").classList.remove("hidden");
  $("autoScaleCharts").checked = true; // fill the window (not saved as a preference)
} else {
  setView(currentView);
}

// Server settings, plus the "restart needed" check: if the server's code was updated on
// disk (e.g. after a git pull) without restarting the app, show a warning banner instead
// of half-working. Checked at load, on every reconnect, and once a minute.
async function loadServerConfig() {
  try {
    const res = await apiFetch("/api/config");
    if (!res.ok) return;
    const cfg = await res.json();
    retentionDays = cfg.retention_days;
    $("restartBanner").classList.toggle("hidden", !cfg.restart_needed);
  } catch (err) {
    console.warn("Couldn't load server config:", err);
  }
}
loadServerConfig();
setInterval(loadServerConfig, 60000);

loadTargets();
connectWebSocket();
