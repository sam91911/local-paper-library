"use strict";

const logElement = id => document.getElementById(id);
const logParams = new URLSearchParams(location.search);
const logProject = logParams.get("project_id");
const logStatus = logElement("log-status");
const logForm = logElement("log-form");

function logUrl(path, fields = {}) {
  const params = new URLSearchParams(logProject ? {project_id: logProject} : {});
  for (const [name, value] of Object.entries(fields)) {
    if (value != null) params.set(name, value);
  }
  return params.size ? `${path}?${params}` : path;
}

function logLink(parent, label, id) {
  const link = document.createElement("a");
  link.textContent = label;
  link.href = logUrl("/logs", {id});
  parent.append(link);
}

async function setupLogs() {
  const {account} = await api("account");
  logElement("log-sign-in").hidden = Boolean(account);
  if (!account) return;
  const id = logParams.get("id");
  const before = logParams.get("before");
  const [{projects}, {log, logs, next_before, can_write}] = await Promise.all([
    api("projects"), api(logUrl("logs", {id, before})),
  ]);
  const scope = logElement("log-project");
  for (const project of projects) {
    const option = document.createElement("option");
    option.value = project.id;
    option.textContent = project.title;
    scope.append(option);
  }
  scope.value = logProject || "";
  scope.addEventListener("change", () => {
    location.href = scope.value ? `/logs?project_id=${encodeURIComponent(scope.value)}` : "/logs";
  });
  if (logProject) {
    const link = logElement("log-project-link");
    link.href = `/projects?id=${encodeURIComponent(logProject)}`;
    link.hidden = false;
  }
  const listLink = logElement("log-list-link");
  listLink.href = logUrl("/logs");
  listLink.hidden = !id && !before;
  if (log) {
    logElement("log-detail").hidden = false;
    logElement("log-title").textContent = log.title;
    logElement("log-meta").textContent = `#${log.id} · ${log.author} · ${formatTimestamp(log.created)}`;
    logElement("log-body").textContent = log.body;
    const links = logElement("log-links");
    if (log.parent_id) {
      if (log.parent_deleted) links.append("Previous log deleted");
      else logLink(links, `Continues #${log.parent_id}`, log.parent_id);
      links.append(" · ");
      if (log.root_title) logLink(links, `Log type: ${log.root_title}`, log.root_id);
      else links.append("Original log type deleted");
    } else {
      links.textContent = "Start of this log type";
    }
    logElement("log-list-title").textContent = "Direct continuations";
    const remove = logElement("log-delete");
    remove.hidden = !log.can_delete;
    remove.addEventListener("click", async () => {
      if (remove.disabled || !window.confirm(`Delete log “${log.title}”?`)) return;
      remove.disabled = true;
      try {
        await api("logs", {action: "delete", id: log.id, project_id: logProject ? Number(logProject) : null});
        location.href = logUrl("/logs");
      } catch (error) {
        logStatus.textContent = error.message;
        remove.disabled = false;
      }
    });
  }
  const list = logElement("log-list");
  for (const entry of logs) {
    const row = document.createElement("li");
    row.className = "task-card";
    logLink(row, `#${entry.id} ${entry.title}`, entry.id);
    const meta = document.createElement("p");
    const preceding = entry.parent_deleted ? "Previous log deleted" : `Continues #${entry.parent_id}`;
    const relationship = entry.parent_id ? `${preceding} · ${entry.root_title || "Original log type deleted"}` : "New log type";
    meta.textContent = `${relationship} · ${entry.author} · ${formatTimestamp(entry.created)}`;
    row.append(meta);
    list.append(row);
  }
  if (!logs.length) {
    const empty = document.createElement("li");
    empty.textContent = log ? "No continuations yet." : "No logs in this scope.";
    list.append(empty);
  }
  if (next_before) {
    const older = logElement("log-older");
    older.href = logUrl("/logs", {id, before: next_before});
    older.hidden = false;
  }

  let parent;
  function openForm(entry) {
    parent = entry;
    logElement("log-form-title").textContent = parent ? `Continue #${parent.id} ${parent.title}` : "Start a new log type";
    logForm.hidden = false;
    logForm.elements.title.focus();
  }
  logElement("log-actions").hidden = !can_write;
  logElement("log-new").addEventListener("click", () => openForm());
  logElement("log-continue").hidden = !log;
  logElement("log-continue").addEventListener("click", () => openForm(log));
  logElement("log-cancel").addEventListener("click", () => { logForm.hidden = true; });
  logForm.addEventListener("submit", async event => {
    event.preventDefault();
    const submit = logForm.querySelector("button");
    if (submit.disabled) return;
    submit.disabled = true;
    try {
      const saved = await api("logs", {project_id: logProject ? Number(logProject) : null,
        parent_id: parent?.id ?? null, title: logForm.elements.title.value, body: logForm.elements.body.value});
      location.href = logUrl("/logs", {id: saved.id});
    } catch (error) {
      logStatus.textContent = error.message;
      submit.disabled = false;
    }
  });
  logElement("log-workspace").hidden = false;
}

setupLogs().catch(error => { logStatus.textContent = error.message; });
