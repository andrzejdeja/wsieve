/**
 * Timeline table renderer: shows interleaved WS + XML-RPC rows with optional pinned columns.
 */
const DEFAULT_PINNED_WIDTH = 140;
const MIN_COL_WIDTH = 36;
const MIN_FLEX_SUMMARY_WIDTH = 120;

function syncTableWidth(thead, colgroup) {
  const table = thead.closest("table");
  if (!table || !colgroup) return;

  let fixedSum = 0;
  let hasFlex = false;
  for (const colEl of colgroup.children) {
    const raw = colEl.style.width;
    if (raw && raw.endsWith("px")) {
      fixedSum += parseFloat(raw) || 0;
    } else {
      hasFlex = true;
    }
  }

  if (hasFlex) {
    // Let the remaining flex column (Summary) absorb extra width while keeping a readable min-width
    table.style.width = "100%";
    table.style.minWidth = `${Math.round(fixedSum + MIN_FLEX_SUMMARY_WIDTH)}px`;
  } else {
    // All columns have explicit pixel widths: lock table width to exact sum so shrinking any column works
    table.style.width = `${Math.round(fixedSum)}px`;
    table.style.minWidth = "0";
  }
}

export function getTableColumns(state) {
  const cols = [
    { key: "seq", label: "#", defaultWidth: 56 },
    { key: "time", label: "Time (ms)", defaultWidth: 86 },
    { key: "proto", label: "Proto", defaultWidth: 74 },
    { key: "dir", label: "Dir", defaultWidth: 44 },
  ];
  if (!state.onlyPinnedCols || state.pinnedColumns.length === 0) {
    cols.push({ key: "summary", label: "Summary", defaultWidth: null, flex: true });
  }
  for (const col of state.pinnedColumns) {
    cols.push({ key: `col:${col}`, label: col, defaultWidth: DEFAULT_PINNED_WIDTH, pinned: true });
  }
  cols.push({ key: "size", label: "Size", defaultWidth: 62 });
  return cols;
}

export function renderTableHeader(thead, state, colgroup, callbacks) {
  const cols = getTableColumns(state);
  const colWidths = state.colWidths || {};
  const tr = document.createElement("tr");
  const colEls = [];

  for (const c of cols) {
    const saved = colWidths[c.key];
    const widthPx = typeof saved === "number" && saved >= MIN_COL_WIDTH ? saved : c.defaultWidth;

    const colEl = document.createElement("col");
    colEl.dataset.colKey = c.key;
    if (widthPx !== null) colEl.style.width = `${widthPx}px`;
    colEls.push(colEl);

    const th = document.createElement("th");
    th.textContent = c.label;
    th.title = c.label;
    th.dataset.colKey = c.key;
    if (c.pinned) th.className = "col-pinned";

    const resizer = document.createElement("span");
    resizer.className = "col-resizer";
    resizer.title = "Drag to resize column";
    resizer.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const startX = e.clientX;
      const startWidth = th.getBoundingClientRect().width;
      resizer.classList.add("dragging");
      document.body.classList.add("is-resizing");

      const applyWidth = (nextWidth, persist) => {
        colEl.style.width = `${nextWidth}px`;
        syncTableWidth(thead, colgroup);
        if (callbacks && callbacks.onResizeColumn) {
          callbacks.onResizeColumn(c.key, nextWidth, persist);
        }
      };

      const onMove = (moveEvt) => {
        const nextWidth = Math.max(MIN_COL_WIDTH, Math.round(startWidth + (moveEvt.clientX - startX)));
        applyWidth(nextWidth, false);
      };

      const onUp = (upEvt) => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", onUp);
        resizer.classList.remove("dragging");
        document.body.classList.remove("is-resizing");
        const finalWidth = Math.max(MIN_COL_WIDTH, Math.round(startWidth + (upEvt.clientX - startX)));
        applyWidth(finalWidth, true);
      };

      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", onUp);
    });
    th.appendChild(resizer);
    tr.appendChild(th);
  }

  if (colgroup) {
    colgroup.replaceChildren(...colEls);
  }
  thead.replaceChildren(tr);
  syncTableWidth(thead, colgroup);
}

export function createTableRow(row, state, callbacks) {
  const tr = document.createElement("tr");
  tr.dataset.seq = String(row.seq);
  if (state.selectedSeq === row.seq) tr.classList.add("selected");
  if (state.baselineSeq === row.seq) tr.classList.add("baseline");

  const tdSeq = document.createElement("td");
  tdSeq.textContent = String(row.seq);
  tr.appendChild(tdSeq);

  const tdTime = document.createElement("td");
  tdTime.textContent = row.ts_rel_ms.toFixed(1);
  tr.appendChild(tdTime);

  const tdProto = document.createElement("td");
  const badge = document.createElement("span");
  const protoCls =
    row.protocol === "ws" ? "proto-ws" : row.protocol === "xmlrpc" ? "proto-xmlrpc" : "proto-http";
  badge.className = `proto-badge ${protoCls}`;
  badge.textContent = row.protocol === "ws" ? "WS" : row.protocol === "xmlrpc" ? "XML-RPC" : "HTTP";
  tdProto.appendChild(badge);
  tr.appendChild(tdProto);

  const tdDir = document.createElement("td");
  tdDir.textContent = row.direction === "out" ? "→" : "←";
  tdDir.title = row.direction === "out" ? "GUI → Device / Request" : "Device → GUI / Response";
  tr.appendChild(tdDir);

  if (!state.onlyPinnedCols || state.pinnedColumns.length === 0) {
    const tdSum = document.createElement("td");
    const lat = row.latency_ms !== null && row.latency_ms !== undefined ? ` (${row.latency_ms}ms)` : "";
    tdSum.textContent = `${row.summary}${lat}`;
    tdSum.title = tdSum.textContent;
    tr.appendChild(tdSum);
  }

  for (const col of state.pinnedColumns) {
    const td = document.createElement("td");
    td.className = "col-pinned";
    const val = row.cols ? row.cols[col] : undefined;
    const text = formatCellVal(val);
    td.textContent = text;
    td.title = text;
    tr.appendChild(td);
  }

  const tdSize = document.createElement("td");
  tdSize.textContent = `${row.raw_size}B`;
  tr.appendChild(tdSize);

  tr.addEventListener("click", () => {
    callbacks.onSelectRow(row.seq);
  });

  return tr;
}

export function renderFullTable(thead, tbody, rows, state, callbacks, colgroup) {
  renderTableHeader(thead, state, colgroup, callbacks);
  const frag = document.createDocumentFragment();
  for (const row of rows) {
    frag.appendChild(createTableRow(row, state, callbacks));
  }
  tbody.innerHTML = "";
  tbody.appendChild(frag);
}

export function appendTableRows(tbody, newRows, maxDomRows, state, callbacks) {
  if (!newRows.length) return;
  const frag = document.createDocumentFragment();
  for (const row of newRows) {
    frag.appendChild(createTableRow(row, state, callbacks));
  }
  tbody.appendChild(frag);

  while (tbody.children.length > maxDomRows) {
    tbody.removeChild(tbody.firstElementChild);
  }
}

export function updateRowSelectionClasses(tbody, selectedSeq, baselineSeq) {
  for (const tr of tbody.children) {
    const seq = Number(tr.dataset.seq);
    tr.classList.toggle("selected", seq === selectedSeq);
    tr.classList.toggle("baseline", seq === baselineSeq);
  }
}

function formatCellVal(val) {
  if (val === undefined) return "—";
  if (val === null) return "null";
  if (Array.isArray(val)) {
    return val
      .map((v) => (v === null ? "null" : typeof v === "object" ? JSON.stringify(v) : String(v)))
      .join(" | ");
  }
  if (typeof val === "object") return JSON.stringify(val);
  return String(val);
}
