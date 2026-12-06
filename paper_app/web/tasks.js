"use strict";

const taskElement = id => document.getElementById(id);
const taskStatus = taskElement("task-status");
const taskForm = taskElement("task-editor");
const taskFilter = taskElement("task-filter");
const taskSearch = taskElement("task-search");
const taskTag = taskElement("task-tag");
const taskStatusLabels = {open: "Open", in_progress: "In progress", closed: "Closed"};
let taskItems = [];
let editingTask;
let savingTask = false;
let staleTask = false;
let linkedTask = new URLSearchParams(location.search).get("task");

function taskPart(parent, tag, content) {
  const item = document.createElement(tag);
  item.textContent = content;
  parent.append(item);
  return item;
}

const taskTones = {open: "accent", in_progress: "warning", closed: "success"};

function taskChip(parent, content, tone) {
  const chip = taskPart(parent, "span", content);
  chip.className = "chip";
  if (tone) chip.setAttribute("data-tone", tone);
  return chip;
}

function openTaskEditor(task) {
  editingTask = task;
  staleTask = false;
  taskForm.querySelector("button").disabled = false;
  taskStatus.textContent = "";
  taskForm.reset();
  taskElement("task-details").disabled = Boolean(task && !task.can_manage);
  taskElement("task-editor-title").textContent = task ? `Edit task #${task.id}` : "New task";
  for (const name of ["title", "description", "assignee", "due_on", "issue_url", "status"]) {
    if (task) taskForm.elements[name].value = task[name] ?? "";
  }
  taskForm.elements.tags.value = (task?.tags || []).join(", ");
  taskForm.hidden = false;
  (taskElement("task-details").disabled ? taskForm.elements.status : taskForm.elements.title).focus();
}

function renderTasks() {
  const list = taskElement("task-list");
  list.replaceChildren();
  const filter = taskFilter.value;
  const query = taskSearch.value.trim().toLowerCase();
  const tag = taskTag.value;
  const today = new Date();
  const localDate = [today.getFullYear(), String(today.getMonth() + 1).padStart(2, "0"),
    String(today.getDate()).padStart(2, "0")].join("-");
  for (const task of taskItems) {
    if (filter !== "all" && (task.status === "closed") !== (filter === "closed")) continue;
    if (query && query.replace(/^#/, "") !== String(task.id) &&
        ![task.title, task.description, task.assignee].some(value => value?.toLowerCase().includes(query))) continue;
    if (tag && !task.tag_keys?.includes(tag)) continue;
    const row = taskPart(list, "li", "");
    row.className = "list-row";
    row.id = `task-${task.id}`;
    const header = taskPart(row, "div", "");
    header.className = "list-row-head";
    taskPart(header, "h2", `#${task.id} ${task.title}`).className = "list-row-title";
    const edit = taskPart(header, "button", "Edit");
    edit.className = "secondary";
    edit.setAttribute("aria-label", `Edit task #${task.id}`);
    edit.addEventListener("click", () => {
      if (!savingTask) openTaskEditor(task);
    });
    if (task.can_manage) {
      const remove = taskPart(header, "button", "Delete");
      remove.className = "secondary";
      remove.setAttribute("aria-label", `Delete task #${task.id}`);
      remove.addEventListener("click", async () => {
        if (savingTask || !window.confirm(`Delete task “${task.title}”?`)) return;
        savingTask = true;
        remove.disabled = true;
        try {
          await api("tasks", {action: "delete", id: task.id, revision: task.revision});
          if (editingTask?.id === task.id) taskForm.hidden = true;
          taskItems = taskItems.filter(item => item.id !== task.id);
          renderTasks();
          taskStatus.textContent = "Task deleted.";
        } catch (error) {
          taskStatus.textContent = error.message;
        } finally {
          savingTask = false;
          remove.disabled = false;
        }
      });
    }
    const meta = taskPart(row, "p", "");
    meta.className = "list-meta";
    taskChip(meta, taskStatusLabels[task.status], taskTones[task.status]);
    taskPart(meta, "span", `Created by ${task.creator} · ${task.assignee || "Unassigned"}`);
    for (const label of task.tags || []) taskChip(meta, label);
    if (task.due_on) {
      const overdue = task.status !== "closed" && task.due_on < localDate;
      const deadline = taskPart(meta, "span", overdue ? "Overdue · " : "Due ");
      deadline.classList.toggle("task-overdue", overdue);
      taskPart(deadline, "time", task.due_on).dateTime = task.due_on;
    }
    if (task.description) taskPart(row, "p", task.description).className = "list-body task-description";
    if (task.issue_url) taskPart(row, "a", "View GitHub issue").href = task.issue_url;
  }
  if (!list.children.length) taskPart(list, "li", "No tasks match this view.").className = "empty-state";
}

async function loadTasks() {
  ({tasks: taskItems} = await api("tasks"));
  const currentTag = taskTag.value;
  const labels = new Map(taskItems.flatMap(task => (task.tags || []).map((label, index) => [task.tag_keys[index], label])));
  taskTag.replaceChildren();
  taskPart(taskTag, "option", "All tags").value = "";
  for (const [key, label] of [...labels].sort((a, b) => a[1].localeCompare(b[1]))) {
    taskPart(taskTag, "option", label).value = key;
  }
  taskTag.value = labels.has(currentTag) ? currentTag : "";
  if (linkedTask) {
    const target = taskItems.find(task => String(task.id) === linkedTask);
    if (target) taskFilter.value = "all";
    renderTasks();
    if (target) taskElement(`task-${target.id}`)?.scrollIntoView();
    linkedTask = null;
  } else renderTasks();
}

taskFilter.addEventListener("change", renderTasks);
taskSearch.addEventListener("input", renderTasks);
taskTag.addEventListener("change", renderTasks);
taskElement("new-task").addEventListener("click", () => openTaskEditor());
taskElement("cancel-task").addEventListener("click", () => { taskForm.hidden = true; });
taskForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (savingTask || staleTask) return;
  savingTask = true;
  const fields = taskForm.elements;
  const data = {id: editingTask?.id, revision: editingTask?.revision, status: fields.status.value};
  if (!taskElement("task-details").disabled) {
    Object.assign(data, {title: fields.title.value, description: fields.description.value,
      assignee: fields.assignee.value.trim() || null, due_on: fields.due_on.value || null,
      issue_url: fields.issue_url.value.trim() || null,
      tags: fields.tags.value.split(",").map(tag => tag.trim()).filter(Boolean)});
  }
  const submit = taskForm.querySelector("button");
  taskElement("new-task").disabled = true;
  submit.disabled = true;
  try {
    await api("tasks", data);
    taskForm.hidden = true;
    if (taskFilter.value !== "all") taskFilter.value = data.status === "closed" ? "closed" : "";
    taskStatus.textContent = "Task saved.";
    await loadTasks().catch(() => {
      taskStatus.textContent = "Task saved. Reload the page to refresh the task list.";
    });
  } catch (error) {
    taskStatus.textContent = error.message;
    if (error.status === 409) {
      staleTask = true;
      try {
        await loadTasks();
        taskStatus.textContent = "This task changed. Copy any edits you want to keep, then reopen the task from the list. It may be under a different filter.";
      } catch {
        taskStatus.textContent = "This task changed. Copy any edits you want to keep, then reload the page to get the current task.";
      }
    }
  } finally {
    savingTask = false;
    submit.disabled = staleTask;
    taskElement("new-task").disabled = false;
  }
});

async function setupTasks() {
  const {account} = await api("account");
  taskElement("task-sign-in").hidden = Boolean(account);
  if (!account) return;
  await loadTasks();
  taskElement("task-workspace").hidden = false;
  taskElement("new-task").hidden = false;
  if (location.hash === "#new") {
    history.replaceState?.(null, "", location.pathname + location.search);
    openTaskEditor();
  }
}

setupTasks().catch(error => { taskStatus.textContent = error.message; });
