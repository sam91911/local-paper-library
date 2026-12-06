"use strict";

function element(id) {
  return document.getElementById(id);
}

function add(parent, tag, text, className) {
  const child = document.createElement(tag);
  if (className) child.className = className;
  if (text !== undefined) child.textContent = text;
  parent.append(child);
  return child;
}

const browserTimeZone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
let responseTimeZone = browserTimeZone;

function formatTimestamp(value) {
  const date = typeof value === "string" && /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(value)
    ? new Date(value.replace(" ", "T") + "Z")
    : new Date(value);
  return date.toLocaleString(undefined, { timeZone: responseTimeZone, timeZoneName: "short" });
}

async function api(route, data) {
  const options = data === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  };
  options.headers = { ...options.headers, "Time-Zone": browserTimeZone };
  const response = await fetch(`/api/${route}`, options);
  responseTimeZone = response.headers?.get("Time-Zone") || browserTimeZone;
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error || "Request failed.");
    error.status = response.status;
    throw error;
  }
  return result;
}

const latestCloneCopy = new WeakMap();

async function copyCloneCommand(kind, id, status, branch = "", sshUrl, isCurrent = () => true) {
  const url = sshUrl || `${location.origin}/git/${kind}/${id}.git`;
  const git = kind === "projects" ? "git" : "git --config-env=http.extraHeader=PAPER_GIT_AUTH";
  const command = `${git} clone${branch ? ` --branch ${branch}` : ""} "${url}"`;
  const attempt = {};
  latestCloneCopy.set(status, attempt);
  const canReport = () => latestCloneCopy.get(status) === attempt && isCurrent();
  try {
    await navigator.clipboard.writeText(command);
    if (!canReport()) return;
    if (sshUrl) {
      status.textContent = "SSH clone command copied. Use the private key matching your registered project Git SSH key.";
      return;
    }
    status.textContent = kind === "projects"
      ? "Clone command copied. Enter your username and Git token when prompted."
      : "Clone command copied. Set PAPER_GIT_AUTH to an Authorization header for your Git token or application key.";
  } catch {
    if (canReport()) status.textContent = command;
  }
}

const chipTones = {
  open: "accent", assigned: "accent", in_progress: "warning", pending: "warning", unseen: "accent",
  closed: "success", completed: "success", approved: "success", merged: "success",
  blocked: "danger", canceled: "danger", failed: "danger", rejected: "danger",
};

// Status chip primitive (docs/ui.md): a short label whose color follows the status.
function addChip(parent, label, status = label) {
  const chip = add(parent, "span", label, "chip");
  const tone = chipTones[String(status).toLowerCase().replace(/[\s-]+/g, "_")];
  if (tone) chip.dataset.tone = tone;
  return chip;
}

// One-line goal title. Requesters get a masked summary without objective when a source is
// unavailable (agent_goals.summary), so fall back to the goal number instead of failing the row.
function goalTitle(goal, length = 140) {
  if (goal.source_unavailable || typeof goal.objective !== "string") return `Goal #${goal.id} · Source unavailable`;
  return `#${goal.id} ${goal.objective.split("\n")[0].slice(0, length)}`;
}

// Follow a cursor-paged list until `limit` items pass `keep` or the pages run out.
// fetchPage(cursor) resolves to {items, next}; next is null on the last page.
async function collectPages(fetchPage, keep, limit, maxPages = 20) {
  const found = [];
  let cursor = null;
  for (let page = 0; page < maxPages; page++) {
    const {items, next} = await fetchPage(cursor);
    for (const item of items) {
      if (keep(item)) found.push(item);
      if (found.length >= limit) return {items: found, complete: false};
    }
    if (next === null || next === undefined) return {items: found, complete: true};
    cursor = next;
  }
  return {items: found, complete: false};
}

// Empty-state primitive: one sentence and an optional primary action.
function addEmptyState(parent, text, action) {
  const box = add(parent, parent.tagName === "UL" || parent.tagName === "OL" ? "li" : "div", undefined, "empty-state");
  add(box, "p", text);
  if (action) {
    const control = action.href ? add(box, "a", action.label, "button") : add(box, "button", action.label);
    if (action.href) control.href = action.href;
    else {
      control.type = "button";
      control.addEventListener("click", action.onClick);
    }
  }
  return box;
}

// Tabs primitive: <div class="tabs"><div role="tablist"><button role="tab" aria-controls="panel-id">…
// The URL hash keeps the selected tab when it names one of the panels.
function setupTabs(root, onSelect) {
  const tabs = [...root.querySelectorAll('[role="tab"]')];
  if (!tabs.length) return null;
  const panelOf = tab => document.getElementById(tab.getAttribute("aria-controls"));
  function select(tab, {focus = false, updateHash = true} = {}) {
    for (const item of tabs) {
      const selected = item === tab;
      item.setAttribute("aria-selected", String(selected));
      item.tabIndex = selected ? 0 : -1;
      const panel = panelOf(item);
      if (panel) panel.hidden = !selected;
    }
    if (focus) tab.focus();
    if (updateHash && history.replaceState) history.replaceState(null, "", `#${tab.getAttribute("aria-controls")}`);
    onSelect?.(tab);
  }
  tabs.forEach((tab, index) => {
    tab.type = "button";
    tab.addEventListener("click", () => select(tab));
    tab.addEventListener("keydown", event => {
      const step = {ArrowRight: 1, ArrowLeft: -1}[event.key];
      if (step) {
        event.preventDefault();
        select(tabs[(index + step + tabs.length) % tabs.length], {focus: true});
      } else if (event.key === "Home" || event.key === "End") {
        event.preventDefault();
        select(tabs[event.key === "Home" ? 0 : tabs.length - 1], {focus: true});
      }
    });
  });
  const fromHash = tabs.find(tab => `#${tab.getAttribute("aria-controls")}` === location.hash);
  select(fromHash || tabs.find(tab => tab.getAttribute("aria-selected") === "true") || tabs[0], {updateHash: false});
  return {select: tab => select(tab)};
}
