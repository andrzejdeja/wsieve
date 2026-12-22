/**
 * Facets sidebar: displays JSON field paths and distinct values seen.
 * Clicking a value toggles equality filtering; != excludes it; +Col pins the path as a column.
 *
 * Uses event delegation (bindFacetEvents) and keyed in-place DOM reconciliation (renderFacets)
 * so live updates never detach clicked elements or reset scroll positions.
 */
export function bindFacetEvents(container, callbacks) {
  container.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-facet-action]");
    if (btn && container.contains(btn)) {
      e.stopPropagation();
      const action = btn.dataset.facetAction;
      const path = btn.dataset.facetPath;
      if (action === "toggle-col") {
        callbacks.onToggleColumn(path);
      } else if (action === "filter-neq") {
        callbacks.onToggleFilter(path, btn.dataset.facetValue, "not_equals");
      }
      return;
    }

    const valRow = e.target.closest(".facet-val-row");
    if (valRow && container.contains(valRow)) {
      callbacks.onToggleFilter(valRow.dataset.facetPath, valRow.dataset.facetValue, "equals");
      return;
    }

    const head = e.target.closest(".facet-head");
    if (head && container.contains(head)) {
      callbacks.onToggleFacetExpand(head.dataset.facetPath);
    }
  });
}

export function renderFacets(container, facets, state) {
  const query = (state.facetSearch || "").trim().toLowerCase();
  const filteredFacets = query
    ? facets.filter((f) => f.path.toLowerCase().includes(query))
    : facets;

  if (!filteredFacets.length) {
    const existingEmpty = container.querySelector(":scope > .empty-state");
    const msg = `No fields matching "${query}"`;
    if (container.children.length === 1 && existingEmpty) {
      if (existingEmpty.textContent !== msg) existingEmpty.textContent = msg;
      return;
    }
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = msg;
    container.replaceChildren(empty);
    return;
  }

  // Remove any empty-state placeholder before reconciling facet groups
  const emptyEl = container.querySelector(":scope > .empty-state");
  if (emptyEl) emptyEl.remove();

  // Map existing groups by path for in-place reuse
  const existingGroups = new Map();
  for (const child of container.children) {
    const path = child.dataset && child.dataset.facetPath;
    if (path !== undefined) existingGroups.set(path, child);
  }

  const desiredGroups = [];
  for (const facet of filteredFacets) {
    let group = existingGroups.get(facet.path);
    if (!group) {
      group = createFacetGroup(facet.path);
    } else {
      existingGroups.delete(facet.path);
    }
    updateFacetGroup(group, facet, state);
    desiredGroups.push(group);
  }

  // Remove groups that are no longer present
  for (const stale of existingGroups.values()) {
    stale.remove();
  }

  // Reorder/insert only where necessary to preserve scroll and hover state
  for (let i = 0; i < desiredGroups.length; i++) {
    const group = desiredGroups[i];
    if (container.children[i] !== group) {
      container.insertBefore(group, container.children[i] || null);
    }
  }
}

function createFacetGroup(path) {
  const group = document.createElement("div");
  group.className = "facet-group";
  group.dataset.facetPath = path;

  const head = document.createElement("div");
  head.className = "facet-head";
  head.title = path;
  head.dataset.facetPath = path;

  const pathSpan = document.createElement("span");
  pathSpan.className = "facet-path";
  head.appendChild(pathSpan);

  const right = document.createElement("div");
  right.className = "facet-head-right";

  if (!path.startsWith("$")) {
    const colBtn = document.createElement("button");
    colBtn.className = "btn btn-xs";
    colBtn.dataset.facetAction = "toggle-col";
    colBtn.dataset.facetPath = path;
    right.appendChild(colBtn);
  }

  const cnt = document.createElement("span");
  cnt.className = "facet-count";
  right.appendChild(cnt);

  head.appendChild(right);
  group.appendChild(head);
  return group;
}

function updateFacetGroup(group, facet, state) {
  const isExpanded = state.expandedFacets.has(facet.path);
  const isPinned = state.pinnedColumns.includes(facet.path);
  const eqList = state.filter.equals[facet.path] || [];
  const neqList = state.filter.not_equals[facet.path] || [];
  const hasActiveFilter = eqList.length > 0 || neqList.length > 0;

  const head = group.firstElementChild;
  const pathSpan = head.firstElementChild;
  const arrow = isExpanded ? "▼" : "▶";
  const activeTag = hasActiveFilter ? " *" : "";
  const nextPathText = `${arrow} ${facet.path}${activeTag}`;
  if (pathSpan.textContent !== nextPathText) {
    pathSpan.textContent = nextPathText;
  }

  const right = head.lastElementChild;
  const colBtn = right.querySelector("[data-facet-action='toggle-col']");
  if (colBtn) {
    colBtn.classList.toggle("btn-accent", isPinned);
    const nextLabel = isPinned ? "−Col" : "+Col";
    if (colBtn.textContent !== nextLabel) colBtn.textContent = nextLabel;
    const nextTitle = isPinned ? "Unpin column" : "Pin field as table column";
    if (colBtn.title !== nextTitle) colBtn.title = nextTitle;
  }

  const cnt = right.lastElementChild;
  const nextCount = facet.high_cardinality ? "200+" : String(facet.values.length);
  if (cnt.textContent !== nextCount) cnt.textContent = nextCount;

  let valsDiv = group.querySelector(":scope > .facet-values");
  if (!isExpanded) {
    if (valsDiv) valsDiv.remove();
    return;
  }

  if (!valsDiv) {
    valsDiv = document.createElement("div");
    valsDiv.className = "facet-values";
    group.appendChild(valsDiv);
  }

  if (facet.high_cardinality) {
    const existingNote = valsDiv.querySelector(":scope > .facet-high-card");
    if (valsDiv.children.length === 1 && existingNote) return;
    const note = document.createElement("div");
    note.className = "muted facet-high-card";
    note.style.padding = "4px 6px";
    note.textContent = "High-cardinality field (>200 unique values). Use text search or pin as column.";
    valsDiv.replaceChildren(note);
    return;
  }

  const hcNote = valsDiv.querySelector(":scope > .facet-high-card");
  if (hcNote) hcNote.remove();

  // Map existing value rows by value string for in-place reuse
  const existingRows = new Map();
  for (const child of valsDiv.children) {
    const val = child.dataset && child.dataset.facetValue;
    if (val !== undefined) existingRows.set(val, child);
  }

  const desiredRows = [];
  for (const item of facet.values) {
    let row = existingRows.get(item.value);
    if (!row) {
      row = createFacetValueRow(facet.path, item.value);
    } else {
      existingRows.delete(item.value);
    }
    const isEq = eqList.includes(item.value);
    const isNeq = neqList.includes(item.value);
    row.classList.toggle("active-eq", isEq);
    row.classList.toggle("active-neq", isNeq);

    const countSpan = row.lastElementChild.lastElementChild;
    const nextItemCount = String(item.count);
    if (countSpan.textContent !== nextItemCount) {
      countSpan.textContent = nextItemCount;
    }
    desiredRows.push(row);
  }

  for (const stale of existingRows.values()) {
    stale.remove();
  }

  for (let i = 0; i < desiredRows.length; i++) {
    const row = desiredRows[i];
    if (valsDiv.children[i] !== row) {
      valsDiv.insertBefore(row, valsDiv.children[i] || null);
    }
  }
}

function createFacetValueRow(path, value) {
  const row = document.createElement("div");
  row.className = "facet-val-row";
  row.dataset.facetPath = path;
  row.dataset.facetValue = value;

  const valSpan = document.createElement("span");
  valSpan.className = "facet-val-text";
  valSpan.textContent = value;
  valSpan.title = value;
  row.appendChild(valSpan);

  const actions = document.createElement("span");
  actions.className = "facet-val-actions";

  const neqBtn = document.createElement("button");
  neqBtn.className = "btn btn-xs";
  neqBtn.textContent = "!=";
  neqBtn.title = `Exclude ${path} == ${value}`;
  neqBtn.dataset.facetAction = "filter-neq";
  neqBtn.dataset.facetPath = path;
  neqBtn.dataset.facetValue = value;
  actions.appendChild(neqBtn);

  const countSpan = document.createElement("span");
  countSpan.className = "facet-count";
  actions.appendChild(countSpan);

  row.appendChild(actions);
  return row;
}
