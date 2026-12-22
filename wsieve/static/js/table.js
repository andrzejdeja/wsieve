/**
 * Timeline table renderer: shows interleaved WS + XML-RPC rows with optional pinned columns.
 */
export function renderTableHeader(thead, state) {
  const tr = document.createElement("tr");
  const baseCols = [
    { label: "#", width: "56px" },
    { label: "Time (ms)", width: "86px" },
    { label: "Proto", width: "74px" },
    { label: "Dir", width: "44px" },
  ];
  if (!state.onlyPinnedCols || state.pinnedColumns.length === 0) {
    baseCols.push({ label: "Summary", width: "" });
  }
  for (const col of state.pinnedColumns) {
    baseCols.push({ label: col, width: "", pinned: true });
  }
  baseCols.push({ label: "Size", width: "62px" });

  for (const c of baseCols) {
    const th = document.createElement("th");
    th.textContent = c.label;
    if (c.width) th.style.width = c.width;
    if (c.pinned) th.className = "col-pinned";
    tr.appendChild(th);
  }

  thead.innerHTML = "";
  thead.appendChild(tr);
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

export function renderFullTable(thead, tbody, rows, state, callbacks) {
  renderTableHeader(thead, state);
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
