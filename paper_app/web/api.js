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
