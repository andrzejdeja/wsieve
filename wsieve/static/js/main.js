import { bindFacetEvents, renderFacets } from "./facets.js";
import {
  renderFullTable,
  appendTableRows,
  updateRowSelectionClasses,
} from "./table.js";
import { renderJsonTree, resetPayloadTreeStateForPayload } from "./inspector.js";
import { renderDiffView } from "./diff.js";

const MAX_DOM_ROWS = 800;
const PANE_STORAGE_KEY = "wsieve.paneWidths";
const COL_STORAGE_KEY = "wsieve.colWidths";
const MIN_FACETS_W = 180;
const MIN_CENTER_W = 260;
const MIN_INSPECTOR_W = 240;
const RESIZER_TOTAL_W = 10; // two 5px pane resizers

function loadJsonStorage(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : fallback;
  } catch (_err) {
    return fallback;
  }
}

function saveJsonStorage(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch (_err) {
    // ignore storage quota errors
  }
}

const savedPanes = loadJsonStorage(PANE_STORAGE_KEY, {});
const state = {
  connected: false,
  paused: false,
  autoScroll: true,
  onlyPinnedCols: false,
  facetSearch: "",
  expandedFacets: new Set(["type", "method"]),
  pinnedColumns: [],
  paneWidths: {
    facets: typeof savedPanes.facets === "number" ? savedPanes.facets : 270,
    inspector: typeof savedPanes.inspector === "number" ? savedPanes.inspector : 420,
  },
  colWidths: loadJsonStorage(COL_STORAGE_KEY, {}),
  filter: {
    protocol: "all",
    equals: {},
    not_equals: {},
    search: "",
    time_min_ms: null,
    time_max_ms: null,
  },
  rows: [],
  facets: [],
  stats: { total_stored: 0, paused: false, evicted: 0, paused_dropped: 0, parse_errors: 0 },
  totalMatching: 0,
  expectedDeltaSeq: 1,
  deltaGaps: 0,
  selectedSeq: null,
  baselineSeq: null,
  inspectorTab: "tree",
  selectedDetail: null,
  explicitDiff: null,
  payloadTreeState: {
    expanded: new Set(),
    collapsed: new Set(),
    embeddedMode: new Map(),
  },
};

const els = {
  connDot: document.getElementById("conn-dot"),
  statsPill: document.getElementById("stats-pill"),
  dropPill: document.getElementById("drop-pill"),
  protoTabs: document.getElementById("proto-tabs"),
  searchInput: document.getElementById("search-input"),
  onlyPinnedChk: document.getElementById("only-pinned-chk"),
  autoscrollChk: document.getElementById("autoscroll-chk"),
  btnPause: document.getElementById("btn-pause"),
  btnEmitRpc: document.getElementById("btn-emit-rpc"),
  btnClear: document.getElementById("btn-clear"),
  chipBar: document.getElementById("chip-bar"),
  facetSearch: document.getElementById("facet-search"),
  facetsRoot: document.getElementById("facets-root"),
  workspace: document.querySelector(".workspace"),
  tableScroll: document.getElementById("table-scroll"),
  tableColgroup: document.getElementById("table-colgroup"),
  tableHead: document.getElementById("table-head"),
  tableBody: document.getElementById("table-body"),
  inspectorTabs: document.querySelector(".inspector-tabs"),
  inspectorActions: document.getElementById("inspector-actions"),
  inspectorBody: document.getElementById("inspector-body"),
  diffBadge: document.getElementById("diff-badge"),
};

let ws = null;
let searchDebounce = null;
const FACET_IDLE_MS = 450;
let facetPointerDown = false;
let facetIdleTimer = null;
let facetActiveUntil = 0;
let pendingFacetFlush = false;

function connectWs() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${proto}//${location.host}/ws`);

  ws.addEventListener("open", () => {
    state.connected = true;
    updateStatusDot();
    sendViewUpdate();
  });

  ws.addEventListener("close", () => {
    state.connected = false;
    updateStatusDot();
    setTimeout(connectWs, 1200);
  });

  ws.addEventListener("message", (evt) => {
    const msg = JSON.parse(evt.data);
    if (msg.stats) {
      state.stats = msg.stats;
      state.paused = Boolean(msg.stats.paused);
      els.btnPause.textContent = state.paused ? "Resume" : "Pause";
      updateStatusDot();
    }

    if (msg.kind === "snapshot") {
      state.expectedDeltaSeq = 1;
      state.rows = msg.rows || [];
      state.totalMatching = msg.total_matching ?? state.rows.length;
      state.facets = msg.facets || [];
      renderAllTable();
      renderFacetsSidebar(true);
      updateStatsPill();
      if (state.autoScroll) scrollToBottom();
    } else if (msg.kind === "delta") {
      if (typeof msg.delta_seq === "number") {
        if (msg.delta_seq !== state.expectedDeltaSeq) {
          state.deltaGaps += 1;
          state.expectedDeltaSeq = msg.delta_seq + 1;
          if (ws && ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ action: "refresh" }));
          }
        } else {
          state.expectedDeltaSeq = msg.delta_seq + 1;
        }
      }
      const incoming = msg.rows || [];
      if (incoming.length) {
        state.rows.push(...incoming);
        state.totalMatching += incoming.length;
        if (state.rows.length > MAX_DOM_ROWS) {
          state.rows.splice(0, state.rows.length - MAX_DOM_ROWS);
        }
        appendTableRows(els.tableBody, incoming, MAX_DOM_ROWS, state, tableCallbacks);
        if (state.autoScroll) scrollToBottom();
      }
      if (msg.facets) {
        state.facets = msg.facets;
        renderFacetsSidebar(false);
      }
      updateStatsPill();
    }
  });
}

function sendViewUpdate() {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  ws.send(
    JSON.stringify({
      action: "set_view",
      filter: state.filter,
      columns: state.pinnedColumns,
      limit: MAX_DOM_ROWS,
    })
  );
  renderChipBar();
}

function updateStatusDot() {
  els.connDot.classList.toggle("connected", state.connected && !state.paused);
  els.connDot.classList.toggle("paused", state.connected && state.paused);
  els.connDot.title = !state.connected
    ? "Disconnected"
    : state.paused
    ? "Paused"
    : "Streaming";
}

function updateStatsPill() {
  els.statsPill.textContent = `${state.totalMatching} / ${state.stats.total_stored || 0}`;

  const parts = [];
  if (state.deltaGaps > 0) parts.push(`ws-gaps:${state.deltaGaps}`);
  if ((state.stats.paused_dropped || 0) > 0) parts.push(`paused-drop:${state.stats.paused_dropped}`);
  if ((state.stats.evicted || 0) > 0) parts.push(`evicted:${state.stats.evicted}`);
  if ((state.stats.parse_errors || 0) > 0) parts.push(`parse-err:${state.stats.parse_errors}`);

  if (parts.length) {
    els.dropPill.textContent = parts.join(" · ");
    els.dropPill.classList.remove("hidden");
    els.dropPill.classList.toggle("danger", state.deltaGaps > 0 || (state.stats.parse_errors || 0) > 0);
    els.dropPill.title = "Capture/stream drop & error counters";
  } else {
    els.dropPill.classList.add("hidden");
  }
}

function scrollToBottom() {
  els.tableScroll.scrollTop = els.tableScroll.scrollHeight;
}

/* Callbacks */
const facetCallbacks = {
  onToggleFacetExpand(path) {
    if (state.expandedFacets.has(path)) state.expandedFacets.delete(path);
    else state.expandedFacets.add(path);
    renderFacetsSidebar(true);
  },
  onToggleFilter(path, value, bucket) {
    toggleFilterValue(path, value, bucket);
  },
  onToggleColumn(path) {
    togglePinnedColumn(path);
  },
};

const tableCallbacks = {
  onSelectRow(seq) {
    selectEvent(seq);
  },
  onResizeColumn(colKey, width, persist) {
    state.colWidths[colKey] = width;
    if (persist) saveJsonStorage(COL_STORAGE_KEY, state.colWidths);
  },
};

const inspectorCallbacks = {
  onQuickFilter(path, value, bucket) {
    toggleFilterValue(path, value, bucket);
  },
  onToggleColumn(path) {
    togglePinnedColumn(path);
  },
};

function toggleFilterValue(path, value, bucket) {
  const map = state.filter[bucket];
  const arr = map[path] ? [...map[path]] : [];
  const idx = arr.indexOf(value);
  if (idx >= 0) {
    arr.splice(idx, 1);
  } else {
    arr.push(value);
  }
  if (arr.length) map[path] = arr;
  else delete map[path];

  sendViewUpdate();
}

function togglePinnedColumn(path) {
  const idx = state.pinnedColumns.indexOf(path);
  if (idx >= 0) state.pinnedColumns.splice(idx, 1);
  else state.pinnedColumns.push(path);
  sendViewUpdate();
}

async function selectEvent(seq) {
  state.selectedSeq = seq;
  state.explicitDiff = null;
  updateRowSelectionClasses(els.tableBody, state.selectedSeq, state.baselineSeq);

  const res = await fetch(`/api/event/${seq}`);
  if (!res.ok) return;
  state.selectedDetail = await res.json();

  if (state.baselineSeq !== null && state.baselineSeq !== seq) {
    const dres = await fetch(`/api/diff?a=${state.baselineSeq}&b=${seq}`);
    if (dres.ok) {
      state.explicitDiff = await dres.json();
    }
  }
  renderInspectorPane();
}

/* Renderers */
function renderFacetsSidebar(immediate = true) {
  if (!immediate && (facetPointerDown || Date.now() < facetActiveUntil)) {
    pendingFacetFlush = true;
    scheduleFacetFlush();
    return;
  }
  pendingFacetFlush = false;
  renderFacets(els.facetsRoot, state.facets, state);
}

function scheduleFacetFlush() {
  if (facetIdleTimer) clearTimeout(facetIdleTimer);
  const wait = Math.max(50, facetActiveUntil - Date.now());
  facetIdleTimer = setTimeout(() => {
    facetIdleTimer = null;
    if (!facetPointerDown && pendingFacetFlush) {
      renderFacetsSidebar(true);
    }
  }, wait);
}

function markFacetInteraction() {
  facetActiveUntil = Date.now() + FACET_IDLE_MS;
  if (pendingFacetFlush) scheduleFacetFlush();
}

function renderAllTable() {
  renderFullTable(
    els.tableHead,
    els.tableBody,
    state.rows,
    state,
    tableCallbacks,
    els.tableColgroup
  );
}

function clampPaneWidths(facetsW, inspectorW) {
  const totalW = els.workspace.getBoundingClientRect().width || window.innerWidth;
  const maxSides = Math.max(MIN_FACETS_W + MIN_INSPECTOR_W, totalW - MIN_CENTER_W - RESIZER_TOTAL_W);
  let left = Math.max(MIN_FACETS_W, Math.round(facetsW));
  let right = Math.max(MIN_INSPECTOR_W, Math.round(inspectorW));
  if (left + right > maxSides) {
    const excess = left + right - maxSides;
    const leftRoom = left - MIN_FACETS_W;
    const rightRoom = right - MIN_INSPECTOR_W;
    const totalRoom = leftRoom + rightRoom;
    if (totalRoom > 0) {
      left = Math.round(left - excess * (leftRoom / totalRoom));
      right = Math.round(right - excess * (rightRoom / totalRoom));
    } else {
      left = MIN_FACETS_W;
      right = MIN_INSPECTOR_W;
    }
  }
  return { facets: left, inspector: right };
}

function applyPaneWidths(facetsW, inspectorW) {
  const clamped = clampPaneWidths(facetsW, inspectorW);
  els.workspace.style.setProperty("--facets-w", `${clamped.facets}px`);
  els.workspace.style.setProperty("--inspector-w", `${clamped.inspector}px`);
  return clamped;
}

function bindPaneResizers() {
  for (const handle of els.workspace.querySelectorAll(".pane-resizer")) {
    const side = handle.dataset.resize;
    handle.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      const startX = e.clientX;
      const startFacets = state.paneWidths.facets;
      const startInspector = state.paneWidths.inspector;
      const current = applyPaneWidths(startFacets, startInspector);
      handle.classList.add("dragging");
      document.body.classList.add("is-resizing");

      const onMove = (moveEvt) => {
        const dx = moveEvt.clientX - startX;
        const next =
          side === "facets"
            ? applyPaneWidths(current.facets + dx, current.inspector)
            : applyPaneWidths(current.facets, current.inspector - dx);
        state.paneWidths.facets = next.facets;
        state.paneWidths.inspector = next.inspector;
      };

      const onUp = () => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", onUp);
        handle.classList.remove("dragging");
        document.body.classList.remove("is-resizing");
        saveJsonStorage(PANE_STORAGE_KEY, state.paneWidths);
      };

      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", onUp);
    });
  }

  window.addEventListener("resize", () => {
    applyPaneWidths(state.paneWidths.facets, state.paneWidths.inspector);
  });
}

function renderChipBar() {
  const chips = [];

  for (const [path, vals] of Object.entries(state.filter.equals)) {
    for (const val of vals) {
      chips.push({
        cls: "chip",
        label: `${path} == ${val}`,
        onRemove: () => toggleFilterValue(path, val, "equals"),
      });
    }
  }
  for (const [path, vals] of Object.entries(state.filter.not_equals)) {
    for (const val of vals) {
      chips.push({
        cls: "chip chip-neg",
        label: `${path} != ${val}`,
        onRemove: () => toggleFilterValue(path, val, "not_equals"),
      });
    }
  }
  for (const col of state.pinnedColumns) {
    chips.push({
      cls: "chip chip-col",
      label: `col: ${col}`,
      onRemove: () => togglePinnedColumn(col),
    });
  }
  if (state.filter.time_min_ms !== null || state.filter.time_max_ms !== null) {
    chips.push({
      cls: "chip chip-time",
      label: `time: ${state.filter.time_min_ms?.toFixed(0)}..${state.filter.time_max_ms?.toFixed(0)} ms`,
      onRemove: () => {
        state.filter.time_min_ms = null;
        state.filter.time_max_ms = null;
        sendViewUpdate();
      },
    });
  }

  els.chipBar.innerHTML = "";
  if (!chips.length) {
    els.chipBar.innerHTML = `<span class="chip-hint">Click any field in the left Facets pane or right JSON tree to filter or pin columns.</span>`;
    return;
  }

  for (const ch of chips) {
    const el = document.createElement("span");
    el.className = ch.cls;
    const text = document.createElement("span");
    text.textContent = ch.label;
    const btn = document.createElement("button");
    btn.textContent = "×";
    btn.addEventListener("click", ch.onRemove);
    el.appendChild(text);
    el.appendChild(btn);
    els.chipBar.appendChild(el);
  }
}

function renderInspectorPane() {
  const detail = state.selectedDetail;
  if (!detail) {
    els.inspectorActions.innerHTML = "";
    els.inspectorBody.innerHTML = `<div class="empty-state">Select a message to inspect its JSON tree and diffs.</div>`;
    els.diffBadge.textContent = "";
    return;
  }

  const ev = detail.event;
  const activeDiff = state.explicitDiff || detail.diff_prev;
  const diffTotal = activeDiff
    ? (activeDiff.summary.add || 0) + (activeDiff.summary.change || 0) + (activeDiff.summary.remove || 0)
    : 0;
  els.diffBadge.textContent = activeDiff ? `(${diffTotal})` : "";

  // Inspector header action buttons
  els.inspectorActions.innerHTML = "";
  const pinBtn = document.createElement("button");
  const isBaseline = state.baselineSeq === ev.seq;
  pinBtn.className = `btn btn-xs ${isBaseline ? "btn-accent" : ""}`;
  pinBtn.textContent = isBaseline ? "Unpin A" : "Pin as A";
  pinBtn.title = "Pin this message as baseline A to diff against any other message";
  pinBtn.addEventListener("click", () => {
    state.baselineSeq = isBaseline ? null : ev.seq;
    state.explicitDiff = null;
    updateRowSelectionClasses(els.tableBody, state.selectedSeq, state.baselineSeq);
    renderInspectorPane();
  });
  els.inspectorActions.appendChild(pinBtn);

  const focusBtn = document.createElement("button");
  focusBtn.className = "btn btn-xs";
  focusBtn.textContent = "±1.5s";
  focusBtn.title = "Filter timeline to ±1500ms around this event (great for matching XML-RPC to WS)";
  focusBtn.addEventListener("click", () => {
    state.filter.time_min_ms = Math.max(0, ev.ts_rel_ms - 1500);
    state.filter.time_max_ms = ev.ts_rel_ms + 1500;
    sendViewUpdate();
  });
  els.inspectorActions.appendChild(focusBtn);

  if (state.inspectorTab === "tree") {
    const resetViewBtn = document.createElement("button");
    resetViewBtn.className = "btn btn-xs";
    resetViewBtn.textContent = "Reset view";
    resetViewBtn.title = "Reset expand/collapse and raw/json overrides for fields in this message";
    resetViewBtn.addEventListener("click", () => {
      resetPayloadTreeStateForPayload(ev.payload, state.payloadTreeState);
      renderInspectorPane();
    });
    els.inspectorActions.appendChild(resetViewBtn);
  }

  els.inspectorBody.innerHTML = "";

  const meta = document.createElement("div");
  meta.className = "meta-banner";
  meta.innerHTML = `
    <span><strong>#${ev.seq}</strong></span>
    <span>${ev.protocol.toUpperCase()} ${ev.direction === "out" ? "→" : "←"}</span>
    <span>+${ev.ts_rel_ms.toFixed(1)} ms</span>
    <span>${ev.raw_size} B</span>
    ${ev.latency_ms !== null ? `<span>RTT ${ev.latency_ms} ms</span>` : ""}
  `;
  els.inspectorBody.appendChild(meta);

  if (state.inspectorTab === "tree") {
    const pathOps = activeDiff ? activeDiff.path_ops : {};
    els.inspectorBody.appendChild(
      renderJsonTree(ev.payload, pathOps, inspectorCallbacks, state.payloadTreeState)
    );
  } else {
    const label = state.explicitDiff ? "pinned A" : "prev similar";
    els.inspectorBody.appendChild(renderDiffView(activeDiff, label));
  }
}

/* UI Event Wiring */
els.protoTabs.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-proto]");
  if (!btn) return;
  for (const b of els.protoTabs.querySelectorAll(".tab-btn")) {
    b.classList.toggle("active", b === btn);
  }
  state.filter.protocol = btn.dataset.proto;
  sendViewUpdate();
});

els.inspectorTabs.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-itab]");
  if (!btn) return;
  for (const b of els.inspectorTabs.querySelectorAll(".tab-btn")) {
    b.classList.toggle("active", b === btn);
  }
  state.inspectorTab = btn.dataset.itab;
  renderInspectorPane();
});

els.searchInput.addEventListener("input", () => {
  clearTimeout(searchDebounce);
  searchDebounce = setTimeout(() => {
    state.filter.search = els.searchInput.value;
    sendViewUpdate();
  }, 150);
});

els.facetSearch.addEventListener("input", () => {
  state.facetSearch = els.facetSearch.value;
  renderFacetsSidebar(true);
});

els.onlyPinnedChk.addEventListener("change", () => {
  state.onlyPinnedCols = els.onlyPinnedChk.checked;
  renderAllTable();
});

els.autoscrollChk.addEventListener("change", () => {
  state.autoScroll = els.autoscrollChk.checked;
  if (state.autoScroll) scrollToBottom();
});

els.tableScroll.addEventListener("scroll", () => {
  const el = els.tableScroll;
  const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 28;
  if (!nearBottom && state.autoScroll) {
    state.autoScroll = false;
    els.autoscrollChk.checked = false;
  }
});

els.btnPause.addEventListener("click", async () => {
  await fetch("/api/control", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paused: !state.paused }),
  });
});

els.btnEmitRpc.addEventListener("click", async () => {
  await fetch("/api/control", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: "emit_rpc" }),
  });
});

els.btnClear.addEventListener("click", async () => {
  state.selectedSeq = null;
  state.baselineSeq = null;
  state.selectedDetail = null;
  state.explicitDiff = null;
  state.deltaGaps = 0;
  renderInspectorPane();
  await fetch("/api/control", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: "clear" }),
  });
});

document.addEventListener("keydown", (e) => {
  if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
  if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
  if (!state.rows.length) return;
  e.preventDefault();

  const idx = state.rows.findIndex((r) => r.seq === state.selectedSeq);
  let nextIdx = idx;
  if (idx === -1) {
    nextIdx = e.key === "ArrowDown" ? 0 : state.rows.length - 1;
  } else {
    nextIdx = e.key === "ArrowDown" ? Math.min(state.rows.length - 1, idx + 1) : Math.max(0, idx - 1);
  }
  const targetSeq = state.rows[nextIdx].seq;
  selectEvent(targetSeq);
  const tr = els.tableBody.querySelector(`tr[data-seq="${targetSeq}"]`);
  if (tr) tr.scrollIntoView({ block: "nearest" });
});

bindFacetEvents(els.facetsRoot, facetCallbacks);
els.facetsRoot.addEventListener("pointerdown", () => {
  facetPointerDown = true;
});
els.facetsRoot.addEventListener("pointermove", markFacetInteraction);
els.facetsRoot.addEventListener("scroll", markFacetInteraction, true);
window.addEventListener("pointerup", () => {
  if (!facetPointerDown) return;
  facetPointerDown = false;
  if (pendingFacetFlush) renderFacetsSidebar(true);
});
window.addEventListener("pointercancel", () => {
  if (!facetPointerDown) return;
  facetPointerDown = false;
  if (pendingFacetFlush) renderFacetsSidebar(true);
});

bindPaneResizers();
applyPaneWidths(state.paneWidths.facets, state.paneWidths.inspector);
renderChipBar();
connectWs();
