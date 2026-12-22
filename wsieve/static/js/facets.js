/**
 * Facets sidebar: displays JSON field paths and distinct values seen.
 * Clicking a value toggles equality filtering; != excludes it; +Col pins the path as a column.
 */
export function renderFacets(container, facets, state, callbacks) {
  const query = (state.facetSearch || "").trim().toLowerCase();
  const filteredFacets = query
    ? facets.filter((f) => f.path.toLowerCase().includes(query))
    : facets;

  if (!filteredFacets.length) {
    container.innerHTML = `<div class="empty-state">No fields matching "${escapeHtml(query)}"</div>`;
    return;
  }

  const frag = document.createDocumentFragment();

  for (const facet of filteredFacets) {
    const group = document.createElement("div");
    group.className = "facet-group";

    const isExpanded = state.expandedFacets.has(facet.path);
    const isPinned = state.pinnedColumns.includes(facet.path);
    const eqCount = (state.filter.equals[facet.path] || []).length;
    const neqCount = (state.filter.not_equals[facet.path] || []).length;

    const head = document.createElement("div");
    head.className = "facet-head";
    head.title = facet.path;

    const pathSpan = document.createElement("span");
    pathSpan.className = "facet-path";
    const arrow = isExpanded ? "▼" : "▶";
    const activeTag = eqCount || neqCount ? ` *` : "";
    pathSpan.textContent = `${arrow} ${facet.path}${activeTag}`;
    head.appendChild(pathSpan);

    const right = document.createElement("div");
    right.className = "facet-head-right";

    if (!facet.path.startsWith("$")) {
      const colBtn = document.createElement("button");
      colBtn.className = `btn btn-xs ${isPinned ? "btn-accent" : ""}`;
      colBtn.textContent = isPinned ? "−Col" : "+Col";
      colBtn.title = isPinned ? "Unpin column" : "Pin field as table column";
      colBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        callbacks.onToggleColumn(facet.path);
      });
      right.appendChild(colBtn);
    }

    const cnt = document.createElement("span");
    cnt.className = "facet-count";
    cnt.textContent = facet.high_cardinality ? "200+" : String(facet.values.length);
    right.appendChild(cnt);

    head.appendChild(right);
    head.addEventListener("click", () => {
      callbacks.onToggleFacetExpand(facet.path);
    });
    group.appendChild(head);

    if (isExpanded) {
      const valsDiv = document.createElement("div");
      valsDiv.className = "facet-values";

      if (facet.high_cardinality) {
        const note = document.createElement("div");
        note.className = "muted";
        note.style.padding = "4px 6px";
        note.textContent = "High-cardinality field (>200 unique values). Use text search or pin as column.";
        valsDiv.appendChild(note);
      } else {
        const eqList = state.filter.equals[facet.path] || [];
        const neqList = state.filter.not_equals[facet.path] || [];

        for (const item of facet.values) {
          const row = document.createElement("div");
          const isEq = eqList.includes(item.value);
          const isNeq = neqList.includes(item.value);
          row.className = `facet-val-row${isEq ? " active-eq" : ""}${isNeq ? " active-neq" : ""}`;

          const valSpan = document.createElement("span");
          valSpan.className = "facet-val-text";
          valSpan.textContent = item.value;
          valSpan.title = item.value;
          row.appendChild(valSpan);

          const actions = document.createElement("span");
          actions.className = "facet-val-actions";

          const neqBtn = document.createElement("button");
          neqBtn.className = "btn btn-xs";
          neqBtn.textContent = "!=";
          neqBtn.title = `Exclude ${facet.path} == ${item.value}`;
          neqBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            callbacks.onToggleFilter(facet.path, item.value, "not_equals");
          });
          actions.appendChild(neqBtn);

          const countSpan = document.createElement("span");
          countSpan.className = "facet-count";
          countSpan.textContent = String(item.count);
          actions.appendChild(countSpan);

          row.appendChild(actions);
          row.addEventListener("click", () => {
            callbacks.onToggleFilter(facet.path, item.value, "equals");
          });

          valsDiv.appendChild(row);
        }
      }
      group.appendChild(valsDiv);
    }

    frag.appendChild(group);
  }

  container.innerHTML = "";
  container.appendChild(frag);
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
