const MAX_TREE_STATE_ENTRIES = 200;

/**
 * Interactive collapsible JSON tree inspector with inline filter (==, !=)
 * and column pinning (+Col), plus optional diff path highlighting.
 *
 * Optionally accepts `treeState` ({ expanded: Set, collapsed: Set, embeddedMode: Map })
 * to preserve user expand/collapse and raw/json choices across message switches.
 */
export function renderJsonTree(payload, pathOps, callbacks, treeState) {
  const root = document.createElement("div");
  root.className = "json-tree";
  root.appendChild(buildNode(null, payload, "", "", pathOps || {}, 0, callbacks, treeState || null));
  return root;
}

/**
 * Remove expand/collapse and raw/json overrides only for paths present in `payload`.
 * Leaves overrides for fields unique to other messages untouched.
 */
export function resetPayloadTreeStateForPayload(payload, treeState) {
  if (!treeState) return false;
  let changed = false;

  const visit = (value, stateKey) => {
    if (stateKey) {
      if (treeState.expanded.delete(stateKey)) changed = true;
      if (treeState.collapsed.delete(stateKey)) changed = true;
      if (treeState.embeddedMode.delete(stateKey)) changed = true;
    }
    if (value !== null && typeof value === "object") {
      if (Array.isArray(value)) {
        for (let i = 0; i < value.length; i++) {
          visit(value[i], `${stateKey}[${i}]`);
        }
      } else {
        for (const [k, v] of Object.entries(value)) {
          visit(v, stateKey ? `${stateKey}.${k}` : String(k));
        }
      }
      return;
    }
    const embedded = tryParseEmbeddedJson(value);
    if (embedded !== null) {
      if (Array.isArray(embedded)) {
        for (let i = 0; i < embedded.length; i++) {
          visit(embedded[i], `${stateKey}#json[${i}]`);
        }
      } else {
        for (const [k, v] of Object.entries(embedded)) {
          visit(v, `${stateKey}#json.${k}`);
        }
      }
    }
  };

  visit(payload, "");
  return changed;
}

function getExpandedState(stateKey, defaultExpanded, treeState) {
  if (!treeState || !stateKey) return defaultExpanded;
  if (treeState.expanded.has(stateKey)) return true;
  if (treeState.collapsed.has(stateKey)) return false;
  return defaultExpanded;
}

function setBoundedSetEntry(set, key) {
  set.add(key);
  while (set.size > MAX_TREE_STATE_ENTRIES) {
    const oldest = set.values().next().value;
    set.delete(oldest);
  }
}

function setExpandedState(stateKey, isExpanded, defaultExpanded, treeState) {
  if (!treeState || !stateKey) return;
  if (isExpanded === defaultExpanded) {
    treeState.expanded.delete(stateKey);
    treeState.collapsed.delete(stateKey);
  } else if (isExpanded) {
    treeState.collapsed.delete(stateKey);
    setBoundedSetEntry(treeState.expanded, stateKey);
  } else {
    treeState.expanded.delete(stateKey);
    setBoundedSetEntry(treeState.collapsed, stateKey);
  }
}

function setEmbeddedModeState(stateKey, mode, treeState) {
  if (!treeState || !stateKey) return;
  if (mode === "parsed") {
    treeState.embeddedMode.delete(stateKey);
    return;
  }
  treeState.embeddedMode.set(stateKey, mode);
  while (treeState.embeddedMode.size > MAX_TREE_STATE_ENTRIES) {
    const oldest = treeState.embeddedMode.keys().next().value;
    treeState.embeddedMode.delete(oldest);
  }
}

function buildNode(key, value, path, stateKey, pathOps, depth, callbacks, treeState) {
  const wrapper = document.createElement("div");
  wrapper.className = depth === 0 ? "" : "json-node";

  const isObj = value !== null && typeof value === "object";
  const isArr = Array.isArray(value);

  const row = document.createElement("div");
  row.className = "json-row";
  const op = path ? pathOps[path] : null;
  if (op === "add") row.classList.add("diff-add");
  else if (op === "remove") row.classList.add("diff-remove");
  else if (op === "change") row.classList.add("diff-change");

  const toggle = document.createElement("span");
  toggle.className = "json-toggle";

  const childrenBox = document.createElement("div");
  const defaultExpanded = depth < 3;
  let expanded = getExpandedState(stateKey, defaultExpanded, treeState);

  if (isObj) {
    const entries = isArr ? value.map((v, i) => [i, v]) : Object.entries(value);
    toggle.textContent = entries.length ? (expanded ? "▾" : "▸") : " ";
    row.appendChild(toggle);

    if (key !== null) {
      const kSpan = document.createElement("span");
      kSpan.className = "json-key";
      kSpan.textContent = `${key}: `;
      row.appendChild(kSpan);
    }

    const preview = document.createElement("span");
    preview.className = "muted";
    preview.textContent = isArr ? `Array(${entries.length})` : `{${entries.length} keys}`;
    row.appendChild(preview);

    if (path) {
      row.appendChild(buildTools(path, null, false, callbacks));
    }

    childrenBox.style.display = expanded ? "block" : "none";
    for (const [childKey, childVal] of entries) {
      const childPath = path
        ? isArr
          ? `${path}[${childKey}]`
          : `${path}.${childKey}`
        : isArr
        ? ""
        : depth === 0
        ? String(childKey)
        : "";
      const childStateKey = isArr
        ? `${stateKey}[${childKey}]`
        : stateKey
        ? `${stateKey}.${childKey}`
        : String(childKey);
      childrenBox.appendChild(
        buildNode(childKey, childVal, childPath, childStateKey, pathOps, depth + 1, callbacks, treeState)
      );
    }

    if (entries.length) {
      toggle.addEventListener("click", () => {
        expanded = !expanded;
        toggle.textContent = expanded ? "▾" : "▸";
        childrenBox.style.display = expanded ? "block" : "none";
        setExpandedState(stateKey, expanded, defaultExpanded, treeState);
      });
    }

    wrapper.appendChild(row);
    wrapper.appendChild(childrenBox);
    return wrapper;
  }

  const embedded = tryParseEmbeddedJson(value);
  if (embedded !== null) {
    const isEmbeddedArr = Array.isArray(embedded);
    const entries = isEmbeddedArr ? embedded.map((v, i) => [i, v]) : Object.entries(embedded);
    const defaultEmbeddedExpanded = depth < 4;
    let mode = (treeState && stateKey && treeState.embeddedMode.get(stateKey)) || "parsed";
    expanded = getExpandedState(stateKey, defaultEmbeddedExpanded, treeState);

    toggle.textContent = entries.length ? (expanded ? "▾" : "▸") : " ";
    row.appendChild(toggle);

    if (key !== null) {
      const kSpan = document.createElement("span");
      kSpan.className = "json-key";
      kSpan.textContent = `${key}: `;
      row.appendChild(kSpan);
    }

    const badge = document.createElement("span");
    badge.className = "json-embedded-badge";
    badge.textContent = "JSON";
    badge.title = "Parsed from JSON-encoded string";
    row.appendChild(badge);

    const preview = document.createElement("span");
    preview.className = "muted";
    preview.textContent = isEmbeddedArr ? `Array(${entries.length})` : `{${entries.length} keys}`;
    row.appendChild(preview);

    const modeBtn = document.createElement("button");
    modeBtn.className = "btn btn-xs json-mode-btn";
    modeBtn.textContent = mode === "parsed" ? "raw" : "json";
    modeBtn.title = "Toggle between parsed JSON tree and raw string";
    row.appendChild(modeBtn);

    if (path) {
      row.appendChild(buildTools(path, formatScalar(value), true, callbacks));
    }

    childrenBox.className = "json-embedded-box";
    childrenBox.style.display = expanded ? "block" : "none";

    const renderEmbeddedContent = () => {
      childrenBox.replaceChildren();
      if (mode === "raw") {
        const rawEl = document.createElement("div");
        rawEl.className = "json-node json-str json-embedded-raw";
        rawEl.textContent = `"${value}"`;
        childrenBox.appendChild(rawEl);
        return;
      }
      for (const [childKey, childVal] of entries) {
        const childStateKey = isEmbeddedArr
          ? `${stateKey}#json[${childKey}]`
          : `${stateKey}#json.${childKey}`;
        // Sub-paths inside embedded strings aren't indexed server-side yet
        childrenBox.appendChild(
          buildNode(childKey, childVal, "", childStateKey, pathOps, depth + 1, callbacks, treeState)
        );
      }
    };
    renderEmbeddedContent();

    toggle.addEventListener("click", () => {
      expanded = !expanded;
      toggle.textContent = expanded ? "▾" : "▸";
      childrenBox.style.display = expanded ? "block" : "none";
      setExpandedState(stateKey, expanded, defaultEmbeddedExpanded, treeState);
    });

    modeBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      mode = mode === "parsed" ? "raw" : "parsed";
      modeBtn.textContent = mode === "parsed" ? "raw" : "json";
      setEmbeddedModeState(stateKey, mode, treeState);
      if (!expanded) {
        expanded = true;
        toggle.textContent = "▾";
        childrenBox.style.display = "block";
        setExpandedState(stateKey, true, defaultEmbeddedExpanded, treeState);
      }
      renderEmbeddedContent();
    });

    wrapper.appendChild(row);
    wrapper.appendChild(childrenBox);
    return wrapper;
  }

  toggle.textContent = " ";
  row.appendChild(toggle);

  if (key !== null) {
    const kSpan = document.createElement("span");
    kSpan.className = "json-key";
    kSpan.textContent = `${key}: `;
    row.appendChild(kSpan);
  }

  const vSpan = document.createElement("span");
  vSpan.className = valueClass(value);
  vSpan.textContent = value === null ? "null" : typeof value === "string" ? `"${value}"` : String(value);
  row.appendChild(vSpan);

  if (path) {
    row.appendChild(buildTools(path, formatScalar(value), true, callbacks));
  }

  wrapper.appendChild(row);
  return wrapper;
}

function tryParseEmbeddedJson(value) {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (trimmed.length < 2) return null;
  const first = trimmed[0];
  const last = trimmed[trimmed.length - 1];
  if (!((first === "{" && last === "}") || (first === "[" && last === "]"))) {
    return null;
  }
  try {
    const parsed = JSON.parse(trimmed);
    return parsed !== null && typeof parsed === "object" ? parsed : null;
  } catch (_err) {
    return null;
  }
}

function buildTools(path, scalarVal, canFilterValue, callbacks) {
  const tools = document.createElement("span");
  tools.className = "node-tools";

  const wildcardPath = path.replace(/\[\d+\]/g, "[*]");
  const hasArrayIndex = wildcardPath !== path;

  if (canFilterValue) {
    const eqBtn = document.createElement("button");
    eqBtn.className = "btn btn-xs";
    eqBtn.textContent = "==";
    eqBtn.title = `Filter ${wildcardPath} == ${scalarVal}`;
    eqBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      callbacks.onQuickFilter(wildcardPath, scalarVal, "equals");
    });
    tools.appendChild(eqBtn);

    const neqBtn = document.createElement("button");
    neqBtn.className = "btn btn-xs";
    neqBtn.textContent = "!=";
    neqBtn.title = `Exclude ${wildcardPath} == ${scalarVal}`;
    neqBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      callbacks.onQuickFilter(wildcardPath, scalarVal, "not_equals");
    });
    tools.appendChild(neqBtn);
  }

  if (hasArrayIndex) {
    const wildColBtn = document.createElement("button");
    wildColBtn.className = "btn btn-xs";
    wildColBtn.textContent = "+Col[*]";
    wildColBtn.title = `Toggle wildcard column ${wildcardPath}`;
    wildColBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      callbacks.onToggleColumn(wildcardPath);
    });
    tools.appendChild(wildColBtn);

    const idxColBtn = document.createElement("button");
    idxColBtn.className = "btn btn-xs";
    idxColBtn.textContent = "+Col[i]";
    idxColBtn.title = `Toggle positional column ${path}`;
    idxColBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      callbacks.onToggleColumn(path);
    });
    tools.appendChild(idxColBtn);
  } else {
    const colBtn = document.createElement("button");
    colBtn.className = "btn btn-xs";
    colBtn.textContent = "+Col";
    colBtn.title = `Toggle column ${path}`;
    colBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      callbacks.onToggleColumn(path);
    });
    tools.appendChild(colBtn);
  }

  return tools;
}

function valueClass(v) {
  if (v === null) return "json-null";
  if (typeof v === "string") return "json-str";
  if (typeof v === "number") return "json-num";
  if (typeof v === "boolean") return "json-bool";
  return "";
}

function formatScalar(v) {
  if (v === null) return "null";
  if (typeof v === "boolean") return v ? "true" : "false";
  return String(v);
}
