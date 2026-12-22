/**
 * Interactive collapsible JSON tree inspector with inline filter (==, !=)
 * and column pinning (+Col), plus optional diff path highlighting.
 */
export function renderJsonTree(payload, pathOps, callbacks) {
  const root = document.createElement("div");
  root.className = "json-tree";
  root.appendChild(buildNode(null, payload, "", pathOps || {}, 0, callbacks));
  return root;
}

function buildNode(key, value, path, pathOps, depth, callbacks) {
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
  let expanded = depth < 3;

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
      const childPath = isArr ? `${path}[${childKey}]` : path ? `${path}.${childKey}` : String(childKey);
      childrenBox.appendChild(buildNode(childKey, childVal, childPath, pathOps, depth + 1, callbacks));
    }

    if (entries.length) {
      toggle.addEventListener("click", () => {
        expanded = !expanded;
        toggle.textContent = expanded ? "▾" : "▸";
        childrenBox.style.display = expanded ? "block" : "none";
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
    let mode = "parsed"; // "parsed" | "raw"
    expanded = depth < 4;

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
    modeBtn.textContent = "raw";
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
        // Sub-paths inside embedded strings aren't indexed server-side yet
        childrenBox.appendChild(buildNode(childKey, childVal, "", pathOps, depth + 1, callbacks));
      }
    };
    renderEmbeddedContent();

    toggle.addEventListener("click", () => {
      expanded = !expanded;
      toggle.textContent = expanded ? "▾" : "▸";
      childrenBox.style.display = expanded ? "block" : "none";
    });

    modeBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      mode = mode === "parsed" ? "raw" : "parsed";
      modeBtn.textContent = mode === "parsed" ? "raw" : "json";
      if (!expanded) {
        expanded = true;
        toggle.textContent = "▾";
        childrenBox.style.display = "block";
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
