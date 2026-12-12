"use strict";

const data = JSON.parse(document.querySelector("#dashboard-data").textContent);
const planPicker = document.querySelector("#plan");
const summary = document.querySelector("#summary");
const plot = document.querySelector("#plot");
const svg = plot.querySelector("svg");
const tooltip = plot.querySelector("#plot-tooltip");
const selection = document.querySelector("#selection");
const table = document.querySelector("#catalog table");
const body = document.querySelector("#model-rows");
const search = document.querySelector("#search");
const filter = document.querySelector("#filter");
const excludeTraining = document.querySelector("#exclude-training");
const requireZdr = document.querySelector("#require-zdr");
const rowCount = document.querySelector("#row-count");
const number = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const index = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const cost = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 5 });
const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 2, minimumFractionDigits: 0 });
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
const statusLabels = {
  frontier: "Frontier", ranked: "Plotted", unmatched: "No matched benchmark",
  "unmetered-frontier": "Frontier · Unmetered",
  unmetered: "Unmetered", decision: "Decision endpoint", embedding: "Embedding endpoint",
};

let plan = "go";
let selectedKey = null;
let sortBy = "tasks";
let sortDirection = -1;
let activeRows = [];

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function modelLabel(row) {
  if (!row.effort) return row.model_name;
  const effort = row.effort === "none" ? "Non-reasoning" : row.effort[0].toUpperCase() + row.effort.slice(1);
  return row.model_name + " (" + effort + ")";
}

function isFrontier(row) {
  return row.status === "frontier" || row.status === "unmetered-frontier";
}

function policyCell(field, value) {
  const good = field === "zdr" ? value === true : value === false;
  let className = "policy";
  let label = "—";
  let title;
  if (value === true || value === false) {
    label = value ? "Yes" : "No";
    className += good ? " policy-good" : " policy-warn";
    title = field === "zdr"
      ? (value ? "Zero data retention reported." : "Request data may be retained.")
      : (value ? "Provider may use request data for training." : "Provider does not use request data for training.");
  } else {
    className += " unknown";
    title = field === "zdr" ? "Zero-retention policy unknown." : "Training policy unknown.";
  }
  const cell = element("td", label, className);
  cell.title = title;
  return cell;
}

function isPlotted(row) {
  return row.tasks !== null || row.status === "unmetered-frontier";
}

function policyActive() {
  return excludeTraining.checked || requireZdr.checked;
}

function passesPolicy(row) {
  if (excludeTraining.checked && row.training !== false) return false;
  if (requireZdr.checked && row.zdr !== true) return false;
  return true;
}

function baseStatus(row) {
  if (row.allowance === null) return "unmetered";
  if (row.type !== "chat") return row.type;
  return row.tasks !== null ? "ranked" : "unmatched";
}

function dominates(other, row) {
  const otherTasks = other.tasks === null ? Infinity : other.tasks;
  const rowTasks = row.tasks === null ? Infinity : row.tasks;
  return other.score >= row.score && otherTasks >= rowTasks &&
    (other.score > row.score || otherTasks > rowTasks);
}

function classifyRows(rows) {
  for (const row of rows) row.status = baseStatus(row);
  const ranked = rows.filter(row => row.status === "ranked");
  const unmetered = rows.filter(row => row.status === "unmetered" && Number.isFinite(row.score))
    .reduce((best, row) => !best || row.score > best.score ? row : best, null);
  const candidates = ranked.slice();
  if (unmetered) {
    unmetered.status = "unmetered-frontier";
    candidates.push(unmetered);
  }
  for (const row of ranked) {
    if (!candidates.some(other => dominates(other, row))) row.status = "frontier";
  }
  return rows;
}

function updateRows() {
  activeRows = classifyRows(
    data.plans[plan].rows.filter(passesPolicy).map(row => ({ ...row }))
  );
}

function sourceLink(row) {
  const link = element("a", "Benchmark source");
  link.href = "https://artificialanalysis.ai/models/" + row.slug;
  return link;
}

function highlightSelection() {
  for (const node of svg.querySelectorAll("[data-key]")) {
    const active = node.dataset.key === selectedKey;
    node.classList.toggle("selected", active);
    node.setAttribute("aria-pressed", String(active));
  }
  for (const button of body.querySelectorAll(".model-button")) {
    const active = button.dataset.key === selectedKey;
    button.setAttribute("aria-pressed", String(active));
    button.closest("tr").classList.toggle("selected", active);
    button.parentElement.querySelector(".catalog-detail").hidden = !active;
  }
}

function selectModel(key) {
  selectedKey = key;
  const row = activeRows.find(entry => entry.key === key);
  selection.replaceChildren();
  if (!row) {
    selection.append(element("span", "Select a configuration in the catalog.", "secondary"));
  } else {
    const values = [];
    if (row.score != null) values.push(index.format(row.score) + " index");
    if (row.tasks != null) values.push(number.format(row.tasks) + " tasks/mo.");
    if (row.allowance != null) values.push(usd.format(row.allowance) + "/mo. allowance");
    else values.push("No monthly cap");
    if (row.cost != null) values.push(cost.format(row.cost) + "/task");
    if (row.tasks == null && row.allowance != null) values.push(statusLabels[row.status]);
    selection.append(element("strong", modelLabel(row)), element("span", values.join(" · "), "values"));
    if (row.slug) selection.append(sourceLink(row));
    if (row.note) selection.append(element("p", row.note, "note"));
  }
  highlightSelection();
}

function chartNode(tag, attributes, value, parent = svg) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, content] of Object.entries(attributes)) node.setAttribute(name, content);
  if (value != null) node.textContent = value;
  parent.append(node);
  return node;
}

function showTooltip(row, cx, cy) {
  tooltip.textContent = modelLabel(row);
  tooltip.dataset.key = row.key;
  tooltip.hidden = false;
  const maxLeft = plot.clientWidth - tooltip.offsetWidth - 4;
  const left = Math.max(4, Math.min(maxLeft, cx - tooltip.offsetWidth / 2));
  const above = cy - tooltip.offsetHeight - 12;
  tooltip.style.left = left + "px";
  tooltip.style.top = (above >= 0 ? above : cy + 12) + "px";
}

function hideTooltip(key) {
  if (!key || tooltip.dataset.key === key) tooltip.hidden = true;
}

function chartPoint(row, cx, cy) {
  const tasks = row.tasks === null ? "no monthly cap" : number.format(row.tasks) + " tasks per month";
  const label = modelLabel(row) + ", index " + index.format(row.score) +
    ", " + tasks + ", " + statusLabels[row.status];
  const point = chartNode("g", {
    transform: "translate(" + cx + " " + cy + ")", role: "button", tabindex: 0,
    class: "point", "data-key": row.key, "aria-label": label,
  });
  chartNode("circle", { r: 7, fill: "transparent" }, null, point);
  chartNode("circle", { r: 10, class: "point-ring" }, null, point);
  if (isFrontier(row)) {
    chartNode("path", { d: "M 0 -6 L 6 0 L 0 6 L -6 0 Z", class: "frontier-marker" }, null, point);
  } else {
    chartNode("circle", { r: 4.25, class: "ranked-marker" }, null, point);
  }
  point.addEventListener("pointerenter", () => showTooltip(row, cx, cy));
  point.addEventListener("pointerleave", () => {
    if (document.activeElement !== point) hideTooltip(row.key);
  });
  point.addEventListener("focus", () => showTooltip(row, cx, cy));
  point.addEventListener("blur", () => hideTooltip(row.key));
  point.addEventListener("click", () => selectModel(row.key));
  point.addEventListener("keydown", event => {
    if (event.key === "Escape") hideTooltip(row.key);
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      selectModel(row.key);
    }
  });
}

function renderChart() {
  const plotted = activeRows.filter(isPlotted);
  const unmetered = plotted.find(row => row.status === "unmetered-frontier");
  const metered = plotted.filter(row => row.tasks !== null);
  const width = Math.round(plot.getBoundingClientRect().width);
  if (width < 200) return;
  const compactLayout = width < 600;
  const height = compactLayout ? 318 : 398;
  svg.setAttribute("viewBox", "0 0 " + width + " " + height);
  hideTooltip();
  svg.replaceChildren();
  if (!plotted.length) {
    chartNode("text", { x: width / 2, y: height / 2, "text-anchor": "middle" }, "No comparable configurations for this plan.");
    return;
  }

  const left = 41;
  const right = width - (unmetered ? 88 : 18);
  const unmeteredX = width - 39;
  const top = 26;
  const bottom = height - 51;
  const logs = metered.map(row => Math.log10(row.tasks));
  const xMin = metered.length ? Math.min(...logs) - .15 : 0;
  const xMax = metered.length ? Math.max(...logs) + .19 : 1;
  const scores = plotted.map(row => row.score);
  const yMin = Math.max(0, Math.floor((Math.min(...scores) - 2) / 10) * 10);
  const yMax = Math.min(100, Math.ceil((Math.max(...scores) + 2) / 10) * 10);
  const x = row => row.tasks === null ? unmeteredX
    : left + (Math.log10(row.tasks) - xMin) * (right - left) / (xMax - xMin);
  const y = value => bottom - (value - yMin) * (bottom - top) / (yMax - yMin);
  chartNode("text", { x: 4, y: 15, class: "axis-title" }, "Intelligence Index");
  if (metered.length) {
    const axisLabel = compactLayout && unmetered ? "Tasks/month · log scale" : "Estimated tasks/month · log scale";
    chartNode("text", { x: (left + right) / 2, y: height - 6, "text-anchor": "middle", class: "axis-title" }, axisLabel);
  }

  for (let score = yMin; score <= yMax; score += 10) {
    const py = y(score);
    chartNode("line", { x1: left, x2: width - 18, y1: py, y2: py, class: "gridline" });
    chartNode("text", { x: left - 8, y: py + 4, "text-anchor": "end" }, score);
  }
  let previousTick = -Infinity;
  for (let power = Math.floor(xMin); metered.length && power <= Math.ceil(xMax); power++) {
    for (const step of (compactLayout ? [1, 3] : [1, 2, 5])) {
      const tasks = step * 10 ** power;
      const px = x({ tasks });
      if (px < left || px > right || px - previousTick < 34) continue;
      chartNode("line", { x1: px, x2: px, y1: top, y2: bottom, class: "gridline" });
      chartNode("text", { x: px, y: bottom + 21, "text-anchor": "middle" }, compact.format(tasks));
      previousTick = px;
    }
  }

  const frontier = metered.filter(isFrontier).sort((a, b) => a.tasks - b.tasks || b.score - a.score);
  if (frontier.length) {
    chartNode("polyline", { points: frontier.map(row => x(row) + "," + y(row.score)).join(" "), class: "frontier-line" });
  }
  const ordered = metered.filter(row => !isFrontier(row)).concat(frontier);
  if (unmetered) {
    const divider = right + 12;
    chartNode("line", { x1: divider, x2: divider, y1: top, y2: bottom, class: "unmetered-divider" });
    chartNode("text", { x: unmeteredX, y: bottom + 21, "text-anchor": "middle", class: "unmetered-tick" }, "Unlimited");
    const last = frontier.at(-1);
    if (last) {
      chartNode("line", {
        x1: x(last), y1: y(last.score), x2: x(unmetered), y2: y(unmetered.score),
        class: "frontier-line unmetered-link",
      });
    }
    ordered.push(unmetered);
  }
  for (const row of ordered) chartPoint(row, x(row), y(row.score));

  if (!compactLayout) {
    const labels = [];
    const labeledModels = new Set();
    for (const row of frontier) {
      if (labeledModels.has(row.model_id)) continue;
      const name = modelLabel(row).replace("Claude ", "").replace(" 1017", "").replace("Tencent ", "");
      const cx = x(row), cy = y(row.score);
      const labelWidth = name.length * 7.3;
      for (const [tx, ty, anchor] of [[cx + 10, cy - 9, "start"], [cx - 11, cy - 9, "end"], [cx + 11, cy + 15, "start"]]) {
        const labelLeft = anchor === "start" ? tx : tx - labelWidth;
        const labelRight = labelLeft + labelWidth;
        if (labelLeft < left || labelRight > right || ty < top || ty > bottom) continue;
        if (labels.some(label => label.left < labelRight + 6 && label.right > labelLeft - 6 && Math.abs(label.y - ty) < 17)) continue;
        chartNode("text", { x: tx, y: ty, "text-anchor": anchor, class: "point-name", "aria-hidden": "true" }, name);
        labels.push({ left: labelLeft, right: labelRight, y: ty });
        labeledModels.add(row.model_id);
        break;
      }
    }
  }

  highlightSelection();
}

function renderTable() {
  const rows = activeRows;
  const term = search.value.trim().toLowerCase();
  const visible = rows.filter(row => {
    const matched = modelLabel(row).toLowerCase().includes(term) ||
      row.model_id.toLowerCase().includes(term) || row.name?.toLowerCase().includes(term);
    const status = filter.value;
    return matched && (status === "all" || (status === "frontier" && isFrontier(row)) ||
      (status === "plotted" && isPlotted(row)) || (status === "unplotted" && !isPlotted(row)));
  });
  visible.sort((a, b) => {
    if (sortBy === "model") return sortDirection * modelLabel(a).localeCompare(modelLabel(b));
    if (a[sortBy] == null || b[sortBy] == null) return Number(a[sortBy] == null) - Number(b[sortBy] == null);
    return sortDirection * (a[sortBy] - b[sortBy]) || modelLabel(a).localeCompare(modelLabel(b));
  });

  body.replaceChildren();
  for (const row of visible) {
    const tr = element("tr");
    const name = element("td", null, "name-cell");
    const button = element("button", modelLabel(row), "model-button");
    button.type = "button";
    button.dataset.key = row.key;
    button.addEventListener("click", () => selectModel(row.key));
    const more = element("div", null, "catalog-detail secondary");
    more.hidden = true;
    if (row.note) more.append(element("p", row.note));
    if (row.slug) more.append(sourceLink(row));
    name.append(button, more);
    tr.append(name);
    for (const [value, formatter] of [[row.score, index], [row.cost, cost], [row.allowance, usd], [row.tasks, number]]) {
      tr.append(element("td", value == null ? "—" : formatter.format(value), value == null ? "number unknown" : "number"));
    }
    tr.append(policyCell("training", row.training));
    tr.append(policyCell("zdr", row.zdr));
    tr.append(element("td", statusLabels[row.status], "status " + row.status));
    body.append(tr);
  }

  if (!visible.length) {
    const empty = element("td", "No models match.");
    empty.colSpan = 8;
    const row = element("tr");
    row.append(empty);
    body.append(row);
  }
  const scope = policyActive() ? "eligible entries" : "entries";
  rowCount.textContent = number.format(visible.length) + " of " + number.format(rows.length) + " " + scope + " shown";
  highlightSelection();
}

function metric(title, row, key, format) {
  const group = element("div", null, "metric");
  group.append(element("dt", title), element("dd", row ? format(row[key]) : "—"),
    element("dd", row ? modelLabel(row) : "No comparable configuration"));
  return group;
}

function renderPlan() {
  updateRows();
  const rows = activeRows;
  const plotted = rows.filter(isPlotted);
  const highest = plotted.reduce((best, row) => !best || row.score > best.score ? row : best, null);
  const mostTasks = plotted.filter(row => row.tasks !== null)
    .reduce((best, row) => !best || row.tasks > best.tasks ? row : best, null);
  const frontierCount = plotted.filter(isFrontier).length;
  const eligible = new Set(rows.map(row => row.model_id)).size;
  let coverage = frontierCount + " on the frontier · " + plotted.length + " plotted configurations · ";
  if (policyActive()) {
    coverage += number.format(eligible) + " eligible models · " +
      number.format(data.catalog_size - eligible) + " filtered out";
  } else {
    coverage += number.format(data.catalog_size) + " catalog models";
  }
  document.querySelector("#coverage").textContent = coverage;
  summary.replaceChildren(metric("Highest intelligence", highest, "score", value => index.format(value)),
    metric("Most estimated tasks/month (metered)", mostTasks, "tasks", value => number.format(value)));
  if (!rows.some(row => row.key === selectedKey)) selectedKey = null;
  renderChart();
  renderTable();
  selectModel(selectedKey || highest?.key);
}

const day = new Intl.DateTimeFormat("en-US", { dateStyle: "long", timeZone: "UTC" });
document.querySelector("#snapshot").textContent =
  day.format(new Date(data.as_of + "T00:00:00Z")) + " · Artificial Analysis v" + data.index_version;

for (const [slug, { name }] of Object.entries(data.plans)) {
  const label = element("label");
  const radio = element("input");
  radio.type = "radio";
  radio.name = "plan";
  radio.value = slug;
  radio.checked = (plan === slug);
  radio.addEventListener("change", () => { plan = slug; renderPlan(); });
  label.append(radio, element("span", name));
  planPicker.append(label);
}
for (const button of table.querySelectorAll("[data-sort]")) {
  button.addEventListener("click", () => {
    const column = button.dataset.sort;
    sortDirection = sortBy === column ? -sortDirection : (column === "model" ? 1 : -1);
    sortBy = column;
    table.querySelector("th[aria-sort]")?.removeAttribute("aria-sort");
    button.parentElement.setAttribute("aria-sort", sortDirection === 1 ? "ascending" : "descending");
    renderTable();
  });
}
search.addEventListener("input", renderTable);
filter.addEventListener("change", renderTable);
for (const toggle of [excludeTraining, requireZdr]) {
  toggle.addEventListener("change", renderPlan);
}
new ResizeObserver(renderChart).observe(plot);
renderPlan();
