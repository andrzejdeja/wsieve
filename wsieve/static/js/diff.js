/**
 * Structural JSON diff view: compares either pinned baseline A vs selected B,
 * or selected message vs the closest earlier message of the same type/method.
 */
export function renderDiffView(diffData, baselineLabel) {
  const wrap = document.createElement("div");

  if (!diffData) {
    wrap.innerHTML = `<div class="empty-state">No earlier message of the same type/method to diff against yet.</div>`;
    return wrap;
  }

  const { seq_a, seq_b, summary, changes } = diffData;

  const bar = document.createElement("div");
  bar.className = "diff-summary";
  bar.innerHTML = `
    <span>Comparing <strong>#${seq_a}</strong> (${escapeHtml(baselineLabel)}) → <strong>#${seq_b}</strong></span>
    <span>
      <span class="diff-op-add">+${summary.add || 0}</span>
      <span class="diff-op-change">~${summary.change || 0}</span>
      <span class="diff-op-remove">-${summary.remove || 0}</span>
    </span>
  `;
  wrap.appendChild(bar);

  if (!changes.length) {
    const identical = document.createElement("div");
    identical.className = "empty-state";
    identical.textContent = "Payloads are structurally identical.";
    wrap.appendChild(identical);
    return wrap;
  }

  const table = document.createElement("table");
  table.className = "diff-table";
  table.innerHTML = `
    <thead>
      <tr>
        <th>Op</th>
        <th>Path</th>
        <th>Old</th>
        <th>New</th>
      </tr>
    </thead>
  `;

  const tbody = document.createElement("tbody");
  for (const ch of changes) {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td class="diff-op-${ch.op}">${ch.op}</td>
      <td>${escapeHtml(ch.path)}</td>
      <td class="muted">${escapeHtml(fmt(ch.old))}</td>
      <td>${escapeHtml(fmt(ch.new))}</td>
    `;
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  wrap.appendChild(table);
  return wrap;
}

function fmt(v) {
  if (v === undefined) return "";
  if (v === null) return "null";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
