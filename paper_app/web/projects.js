"use strict";

const status = element("project-status");
const picker = element("project-picker").elements.project;
const edit = element("project-edit");
const saveProject = edit.querySelector("button");
const recoverSettings = element("project-recover-settings");
const link = element("project-link");
const tokenForm = element("git-token-form");
const branchPicker = element("project-browser-branch");
const branchBase = element("project-branch-base");
const browserStatus = element("project-browser-status");
const cloneStatus = element("project-clone-status");
const permalinkStatus = element("project-permalink-status");
const previousCommits = element("project-history-previous");
const nextCommits = element("project-history-next");
let browserRequest = 0, browserResult, browserView = "files";
let searchRequest = 0;
let account, projects = [], experiments = [], current, busy;
let recoveringSettings = false;
let pendingProjectHistory = false;

async function run(action) {
  if (busy) return;
  busy = true;
  status.textContent = "";
  try {
    await action();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    busy = false;
    if (pendingProjectHistory) {
      pendingProjectHistory = false;
      await restoreProjectHistory();
    }
  }
}

function submit(id, action) {
  element(id).addEventListener("submit", event => {
    event.preventDefault();
    run(() => action(event.currentTarget || element(id)));
  });
}

function options(field, records, placeholder) {
  field.replaceChildren();
  if (placeholder) add(field, "option", placeholder).value = "";
  for (const {id, title} of records) add(field, "option", title).value = id;
}

function showProject(project, {preserveEditsAgainst} = {}) {
  current = project;
  saveProject.disabled = false;
  recoverSettings.hidden = true;
  recoveringSettings = false;
  recoverSettings.setAttribute("aria-disabled", "false");
  ++browserRequest;
  browserResult = undefined;
  element("project-detail").hidden = !project;
  element("project-repository-controls").hidden = !project;
  const settings = element("project-settings-menu");
  settings.hidden = !project;
  if (!preserveEditsAgainst) settings.open = false;
  element("project-empty").hidden = Boolean(project);
  picker.value = project?.id || "";
  if (!project) return;
  element("project-title").textContent = `${project.title} · #${project.id}`;
  element("project-description").textContent = project.description;
  element("project-issues-link").href = `/project-issues?project_id=${project.id}`;
  element("project-logs-link").href = `/logs?project_id=${project.id}`;
  element("project-physical-experiments").href = `/physical-experiments?project=${project.id}`;
  const deletion = element("project-delete-settings");
  deletion.hidden = project.access !== "owner";
  deletion.open = false;
  element("project-clone-url").value = location.origin + project.git_path;
  element("project-ssh-clone-url").value = project.git_ssh_url || "";
  element("project-ssh-clone").hidden = !project.git_ssh_url;
  element("project-ssh-unavailable").hidden = Boolean(project.git_ssh_url);
  tokenForm.elements.kind.value = "projects";
  tokenForm.elements.resource_id.value = project.id;
  edit.hidden = project.access === "read";
  for (const field of ["title", "description"]) {
    const input = edit.elements[field];
    if (!preserveEditsAgainst || input.value === preserveEditsAgainst[field]) input.value = project[field];
  }
  const owned = experiments.filter(experiment => experiment.owner_id === account.id &&
    !project.experiments.some(item => item.id === experiment.id));
  options(link.elements.experiment, owned, "Choose an experiment");
  link.hidden = edit.hidden || !owned.length || !project.default_branch;
  element("project-collaborators").hidden = !project.members;
  const members = element("project-members");
  members.replaceChildren();
  for (const member of project.members || []) add(members, "li", `${member.username} · ${member.access}`);
  const branches = Object.keys(project.branches).sort((left, right) =>
    Number(right === project.default_branch) - Number(left === project.default_branch) || left.localeCompare(right));
  const branchOptions = branches.map(branch => ({id: branch, title: branch}));
  options(branchPicker, branchOptions);
  options(branchBase, branchOptions);
  branchPicker.disabled = branchBase.disabled = !project.default_branch;
  const mergePanel = element("project-merge-panel");
  const mergeForm = element("project-merge");
  mergePanel.hidden = project.access === "read" || branchOptions.length < 2;
  if (!mergePanel.hidden) {
    const {source_branch, target_branch, username, comment} = mergeForm.elements;
    const sameProject = mergeForm.dataset.project === String(project.id);
    const source = sameProject && source_branch.value;
    const target = sameProject && target_branch.value;
    options(source_branch, branchOptions, "Choose a source branch");
    options(target_branch, branchOptions);
    source_branch.value = Object.hasOwn(project.branches, source) ? source : "";
    target_branch.value = Object.hasOwn(project.branches, target) ? target : project.default_branch;
    if (!sameProject) {
      username.value = comment.value = "";
      mergePanel.open = false;
      element("project-merge-status").replaceChildren();
    }
    mergeForm.dataset.project = project.id;
  }
  restoreRepositoryLocation(project);
}

function restoreRepositoryLocation(project) {
  branchPicker.value = branchBase.value = project.default_branch || "";
  const params = new URLSearchParams(location.search);
  const matchesProject = params.get("id") === String(project.id);
  if (matchesProject) {
    const branch = params.get("branch");
    const base = params.get("base");
    if (Object.hasOwn(project.branches, branch)) branchPicker.value = branch;
    if (Object.hasOwn(project.branches, base)) branchBase.value = base;
  }
  const view = matchesProject && params.get("view");
  setBrowserView(["commits", "branches", "diff", "compare", "blame"].includes(view) ? view : "files");
  loadBrowser(matchesProject ? {
    path: params.get("path") || "", commit: params.get("commit") || undefined,
    offset: Number(params.get("offset")) || 0,
  } : {});
}

function browserButton(parent, text, action) {
  const button = add(parent, "button", text, "secondary");
  button.type = "button";
  button.addEventListener("click", action);
  return button;
}

function setBrowserView(view) {
  browserView = view;
  const files = view === "files" || view === "blame";
  element("project-code-view").setAttribute("aria-pressed", String(files));
  element("project-history-view").setAttribute("aria-pressed", String(view === "commits"));
  element("project-branches-view").setAttribute("aria-pressed", String(view === "branches"));
  element("project-file-view").hidden = !files;
  element("project-history-panel").hidden = view !== "commits";
  element("project-branch-panel").hidden = view !== "branches";
  element("project-diff-panel").hidden = !["diff", "compare"].includes(view);
  element("project-browser-branch-label").hidden = view === "branches";
}

function browserUrl({path = "", commit, branch, offset = 0, view = browserView, line} = {}) {
  const params = new URLSearchParams({id: current.id});
  if (view === "branches" || view === "compare") {
    if (branchBase.value && branchBase.value !== current.default_branch) params.set("base", branchBase.value);
  }
  const includeSelectedBranch = commit || branchPicker.value !== current.default_branch;
  const selectedBranch = branch ?? (includeSelectedBranch ? branchPicker.value : "");
  if (selectedBranch) params.set("branch", selectedBranch);
  if (path) params.set("path", path);
  if (commit) params.set("commit", commit);
  if (offset && view !== "branches") params.set("offset", offset);
  if (view !== "files") params.set("view", view);
  return `/projects?${params}${line ? "#L" + line : ""}`;
}

function navigateBrowser(options = {}) {
  const url = browserUrl(options);
  if (location.pathname + location.search + (location.hash || "") !== url) history.pushState(null, "", url);
  if (options.branch !== undefined) branchPicker.value = options.branch;
  setBrowserView(options.view || browserView);
  return loadBrowser(options);
}

function repositoryLink(parent, text, options, focusTarget) {
  const anchor = add(parent, "a", text);
  anchor.href = browserUrl(options);
  anchor.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigateBrowser(options);
    focusTarget?.focus();
  });
  return anchor;
}

async function loadBrowser({path = "", commit, offset = 0, fallbackToRoot = false} = {}) {
  permalinkStatus.textContent = "";
  cloneStatus.textContent = "";
  ++searchRequest;
  element("project-search-status").textContent = "";
  element("project-search-results").replaceChildren();
  if (!current) return;
  if (browserView === "branches") return loadBranches();
  if (["diff", "compare"].includes(browserView)) return loadDiff(commit);
  const request = ++browserRequest;
  const params = new URLSearchParams({id: current.id, branch: branchPicker.value, path, offset});
  if (commit) params.set("commit", commit);
  const line = /^#L([1-9]\d{0,8})$/.exec(location.hash || "")?.[1];
  if (path && line) params.set("line", line);
  if (browserView === "blame") params.set("blame", "true");
  browserResult = undefined;
  browserStatus.textContent = "Loading repository…";
  for (const id of ["project-path", "project-files", "project-history"]) element(id).replaceChildren();
  element("project-preview").hidden = true;
  element("project-file-table").hidden = true;
  element("project-latest-commit").textContent = "";
  element("project-tip").hidden = true;
  previousCommits.disabled = nextCommits.disabled = true;
  try {
    const result = await api(`project-browser?${params}`);
    if (request !== browserRequest) return;
    browserResult = {...result, pinnedCommit: commit ? result.commit : undefined};
    renderBrowser(browserResult, browserResult.pinnedCommit);
  } catch (error) {
    if (request !== browserRequest) return;
    if (fallbackToRoot && path && error.status === 404) {
      history.replaceState(null, "", browserUrl());
      return loadBrowser();
    }
    browserStatus.textContent = error.message;
  }
}

async function searchRepository(event) {
  event.preventDefault();
  if (!browserResult?.commit) return;
  const request = ++searchRequest;
  const form = event.currentTarget.elements;
  const {branch, commit} = browserResult;
  const params = new URLSearchParams({id: current.id, branch, commit, q: form.query.value,
    path: form.path.value, ignore_case: form.ignoreCase.checked});
  const status = element("project-search-status");
  const results = element("project-search-results");
  results.replaceChildren();
  status.textContent = "Searching…";
  try {
    const data = await api(`project-search?${params}`);
    if (request !== searchRequest) return;
    for (const match of data.matches) {
      const row = add(results, "li");
      repositoryLink(row, `${match.path}:${match.line}`, {path: match.path, branch: data.branch,
        commit: data.commit, line: match.line, view: "files"});
      add(row, "pre", match.text);
    }
    status.textContent = data.truncated ? "Results were truncated." : data.matches.length ? "" : "No matches.";
  } catch (error) {
    if (request === searchRequest) status.textContent = error.message;
  }
}

function renderLinePreview(preview, text, hash, firstLine = 1) {
  const line = Number(/^#L([1-9]\d*)$/.exec(hash || "")?.[1]);
  if (!line) return false;
  const lines = text.split("\n");
  const index = line - firstLine;
  if (index < 0 || index >= lines.length) return false;
  preview.replaceChildren();
  const pre = add(preview, "pre");
  if (index) pre.append(lines.slice(0, index).join("\n") + "\n");
  const marker = add(pre, "mark", lines[index] || " ");
  marker.id = `L${line}`;
  marker.tabIndex = -1;
  if (index + 1 < lines.length) pre.append("\n" + lines.slice(index + 1).join("\n"));
  marker.focus?.({preventScroll: true});
  marker.scrollIntoView?.({block: "center"});
  return true;
}

element("project-search").addEventListener("submit", searchRepository);

async function loadDiff(commit) {
  const request = ++browserRequest;
  browserResult = undefined;
  const panel = element("project-diff-panel");
  panel.replaceChildren();
  browserStatus.textContent = "Loading changes…";
  const params = new URLSearchParams({id: current.id, branch: branchPicker.value});
  if (browserView === "compare") params.set("base", branchBase.value);
  else if (commit) params.set("commit", commit);
  try {
    const diff = await api(`project-diff?${params}`);
    if (request !== browserRequest) return;
    browserStatus.textContent = diff.base ? `${diff.base}…${diff.branch}` : `Changes in ${diff.commit.slice(0, 12)}`;
    renderDiff(panel, diff);
  } catch (error) {
    if (request === browserRequest) browserStatus.textContent = error.message;
  }
}

function renderDiff(panel, diff) {
  if (diff.truncated) add(panel, "p", "Some changes were omitted because the diff exceeds preview limits.");
  if (!diff.files.length) add(panel, "p", "No changed files.");
  for (const file of diff.files) {
    const details = add(panel, "details");
    const name = file.old_path ? `${file.old_path} → ${file.path}` : file.path;
    const counts = file.binary ? "Binary" : `+${file.added} −${file.deleted}`;
    add(details, "summary", `${file.status} · ${name} · ${counts}`);
    if (file.truncated) add(details, "p", "Diff preview truncated.");
    if (file.patch) {
      const pre = add(details, "pre");
      for (const line of file.patch.split("\n")) {
        const style = /^\+(?!\+\+)/.test(line) ? "project-diff-add"
          : /^-(?!--)/.test(line) ? "project-diff-remove" : undefined;
        add(pre, "span", line + "\n", style);
      }
    } else if (file.binary) add(details, "p", "Binary file changed.");
  }
}

async function loadBranches() {
  const request = ++browserRequest;
  browserResult = undefined;
  const rows = element("project-branches");
  const table = element("project-branch-table");
  rows.replaceChildren();
  table.hidden = true;
  if (!current.default_branch) {
    browserStatus.textContent = "No branches yet. Push the first commit to get started.";
    return;
  }
  browserStatus.textContent = "Comparing branches…";
  try {
    const params = new URLSearchParams({id: current.id, base: branchBase.value});
    const {base, branches} = await api(`project-branches?${params}`);
    if (request !== browserRequest) return;
    const maxCount = Math.max(1, ...branches.flatMap(branch => [branch.ahead, branch.behind]));
    for (const branch of branches) renderBranch(rows, branch, base, maxCount);
    table.hidden = branches.length === 0;
    browserStatus.textContent = branches.length ? "" : "No branches yet.";
  } catch (error) {
    if (request === browserRequest) browserStatus.textContent = error.message;
  }
}

function renderBranch(rows, branch, base, maxCount) {
  const {name, tip, ahead, behind, common_ancestors: ancestors} = branch;
  const row = add(rows, "tr");
  const identity = add(row, "th");
  identity.scope = "row";
  if (name === base) row.className = "project-branch-base-row";
  add(identity, "strong", name);
  if (name === current.default_branch) {
    add(identity, "span", "Default").className = "project-branch-default";
  }
  const tipLabel = add(identity, "code", tip.slice(0, 12));
  tipLabel.title = tip;
  const experiment = current.experiments.find(item => item.branch === name);
  if (experiment) add(identity, "a", experiment.title).href = `/experiments?id=${experiment.id}`;

  const counts = add(row, "td");
  const comparison = add(counts, "div");
  comparison.className = "project-branch-counts";
  for (const [label, count] of [["Behind", behind], ["Ahead", ahead]]) {
    const side = add(comparison, "div");
    add(side, "span", `${count} ${label.toLowerCase()}`);
    const track = add(side, "div");
    track.className = `project-branch-track project-branch-${label.toLowerCase()}`;
    track.setAttribute("aria-hidden", "true");
    add(track, "span").style.width = `${100 * count / maxCount}%`;
  }

  const relationship = add(row, "td");
  if (name === base) {
    add(relationship, "strong", "Comparison base");
  } else if (!ahead && !behind) {
    add(relationship, "strong", "Same tip");
  } else if (!ancestors.length) {
    add(relationship, "strong", "Unrelated histories");
  } else {
    add(relationship, "strong", !ahead ? `Included in ${base}` : !behind ? `Contains ${base}` : "Diverged");
    const ancestor = add(relationship, "small", ancestors.length === 1 ? "Common ancestor " : "Common ancestors ");
    for (const hash of ancestors) {
      const label = add(ancestor, "code", hash.slice(0, 12));
      label.title = hash;
    }
  }

  const actions = add(add(row, "td"), "div");
  actions.className = "project-branch-actions";
  for (const [label, view, controlId] of [
    ["Files", "files", "project-code-view"],
    ["Commits", "commits", "project-history-view"],
  ]) {
    const anchor = repositoryLink(actions, label, {branch: name, view}, element(controlId));
    anchor.setAttribute("aria-label", `Browse ${label.toLowerCase()} for ${name}`);
  }
  if (name !== base && ancestors.length) {
    repositoryLink(actions, "Compare", {branch: name, view: "compare"});
  }
  const request = browserRequest;
  browserButton(actions, "Copy clone", () => copyProjectCloneCommand(current.id, name, undefined,
    () => request === browserRequest))
    .setAttribute("aria-label", `Copy clone command for ${name}`);
}

function repositoryMarkdownTarget(result, raw, image) {
  const href = raw.replace(/^<|>$/g, "").replace(/\\([()])/g, "$1");
  if (/^(?:[a-z][a-z\d+.-]*:|\/\/|#)|[\\\x00-\x20\x7f]/i.test(href)) return null;
  try {
    const directory = result.path.split("/").filter(Boolean).map(encodeURIComponent).join("/");
    const url = new URL(href, `https://repository.invalid/${directory ? directory + "/" : ""}`);
    if (/%2f|%5c/i.test(url.pathname)) return null;
    const path = decodeURIComponent(url.pathname.slice(1)).replace(/\/$/, "");
    if (!image) return browserUrl({path, commit: result.commit, branch: result.branch, view: "files"}) + url.hash;
    if (!path) return null;
    return `/api/project-image?${new URLSearchParams({id: current.id, branch: result.branch, commit: result.commit, path})}`;
  } catch {
    return null;
  }
}

function renderReadme(preview, result, focusTarget) {
  const readme = result.readme;
  preview.hidden = false;
  preview.replaceChildren();
  add(preview, "h4", readme.path.split("/").at(-1));
  if (readme.preview !== "text") {
    repositoryLink(preview, "Open README", {path: readme.path, commit: result.commit}, focusTarget);
  } else if (/\.(?:md|markdown)$/i.test(readme.path)) {
    renderMarkdownBlocks(add(preview, "div"), readme.text, (parent, text) =>
      appendMarkdownInline(parent, text, undefined, true,
        (href, image) => repositoryMarkdownTarget(result, href, image)));
  } else {
    add(preview, "pre", readme.text);
  }
}

function appendIssueReferences(parent, text, issueRefs, projectId) {
  const ids = new Set(issueRefs);
  let offset = 0;
  const pattern = /(?<![\p{L}\p{N}_#])(?:#|issue[ \t]+)([1-9][0-9]{0,18})(?![\p{L}\p{N}_])/giu;
  for (const match of text.matchAll(pattern)) {
    if (!ids.has(match[1])) continue;
    parent.append(text.slice(offset, match.index));
    add(parent, "a", match[0]).href = `/project-issues?${new URLSearchParams({project_id: projectId, id: match[1]})}`;
    offset = match.index + match[0].length;
  }
  parent.append(text.slice(offset));
}

function renderBrowser(result, commit) {
  if (result.kind === "empty") {
    browserStatus.textContent = "This repository is empty. Push your first commit to populate the project.";
    add(element("project-history"), "li", "No commits yet.");
    return;
  }
  browserStatus.textContent = `Viewing ${result.branch} at ${result.commit.slice(0, 12)}`;
  element("project-tip").hidden = !commit;
  const breadcrumb = element("project-path");
  const filesControl = element("project-code-view");
  const segments = result.path ? result.path.split("/") : [];
  if (segments.length) repositoryLink(breadcrumb, current.title, {commit, view: "files"}, filesControl);
  else add(breadcrumb, "strong", current.title);
  for (const [index, segment] of segments.entries()) {
    breadcrumb.append(" / ");
    if (index === segments.length - 1) add(breadcrumb, "strong", segment);
    else repositoryLink(breadcrumb, segment, {path: segments.slice(0, index + 1).join("/"), commit, view: "files"}, filesControl);
  }

  const revision = element("project-latest-commit");
  const headline = result.history.find(entry => entry.id === result.commit);
  if (headline) {
    appendIssueReferences(add(revision, "span"), headline.subject || "(no commit message)", headline.issue_refs, current.id);
    revision.append(` · ${headline.author} · `);
  }
  const pinned = {path: result.path, commit: result.commit, branch: result.branch};
  repositoryLink(revision, result.kind === "file" ? "History" : "View commits",
    result.kind === "file" ? {...pinned, view: "commits"} : {path: result.path, commit, view: "commits"},
    element("project-history-view"));
  if (result.kind === "file") {
    revision.append(" · ");
    if (browserView === "blame" || browserView === "commits") {
      repositoryLink(revision, "File", {...pinned, view: "files"}, filesControl);
      revision.append(" · ");
    }
    repositoryLink(revision, "Blame", {...pinned, view: "blame"}, filesControl);
  }
  if (browserView === "files") {
    const download = new URLSearchParams({id: current.id, branch: result.branch, commit: result.commit});
    revision.append(" · ");
    if (result.kind === "file") {
      download.set("path", result.path);
      add(revision, "a", "Raw").href = `/api/project-raw?${download}`;
    } else {
      add(revision, "a", "Download source").href = `/api/project-archive?${download}`;
    }
    revision.append(" · ");
    const permalink = {path: result.path, commit: result.commit, branch: result.branch, view: "files"};
    repositoryLink(revision, "Permalink", permalink, element("project-code-view"));
    const url = location.origin + browserUrl(permalink);
    revision.append(" ");
    const request = browserRequest;
    let fallback;
    let latestAttempt = 0;
    const copyPermalink = browserButton(revision, "Copy permalink", async () => {
      const initialFocus = document.activeElement;
      const attempt = ++latestAttempt;
      permalinkStatus.textContent = "";
      try {
        await navigator.clipboard.writeText(url);
        if (request !== browserRequest || attempt !== latestAttempt) return;
        if (fallback) {
          if (document.activeElement === fallback) copyPermalink.focus();
          fallback.hidden = true;
        }
        permalinkStatus.textContent = "Permalink copied.";
      } catch {
        if (request !== browserRequest || attempt !== latestAttempt) return;
        if (!fallback) {
          fallback = add(revision, "input");
          fallback.type = "text";
          fallback.readOnly = true;
          fallback.value = url;
          fallback.setAttribute("aria-label", "Permalink URL");
        }
        fallback.hidden = false;
        if (document.activeElement === initialFocus) {
          fallback.focus();
          fallback.select();
          permalinkStatus.textContent = "Copy the selected permalink.";
        } else {
          permalinkStatus.textContent = "Copy the permalink from the URL field.";
        }
      }
    });
  }
  const files = element("project-files");
  if (result.kind === "directory") {
    element("project-file-table").hidden = false;
    if (segments.length) {
      const row = add(files, "tr");
      repositoryLink(add(row, "td"), "..", {path: segments.slice(0, -1).join("/"), commit}, filesControl);
      add(row, "td", "Parent directory");
    }
    if (!result.entries.length) {
      const cell = add(add(files, "tr"), "td", "This directory is empty.");
      cell.colSpan = 2;
    }
    for (const entry of result.entries) {
      const row = add(files, "tr");
      const name = add(row, "td");
      if (entry.kind === "other") add(name, "span", entry.name);
      else repositoryLink(name, entry.name, {path: [...segments, entry.name].join("/"), commit}, filesControl);
      add(row, "td", {directory: "Directory", file: "File", other: "Other"}[entry.kind]);
    }
    if (result.readme) renderReadme(element("project-preview"), result, filesControl);
  } else {
    const preview = element("project-preview");
    preview.hidden = false;
    if (browserView === "blame") {
      renderBlame(preview, result);
    } else if (result.excerpt) {
      renderLinePreview(preview, result.excerpt.text, location.hash, result.excerpt.line);
      add(preview, "p", `Line ${result.excerpt.line} · Full file exceeds the preview limit.`);
    } else if (result.preview === "text" && renderLinePreview(preview, result.text, location.hash)) {
      // A source-line permalink uses plain text so line numbers match the repository file.
    } else if (result.preview === "text" && result.text && /\.(?:md|markdown|mdown|mkd)$/i.test(result.path)) {
      renderMarkdownBlocks(preview, result.text, (parent, text) => parent.append(text));
    } else if (result.preview === "text") {
      preview.replaceChildren();
      add(preview, "pre", result.text || "Empty file");
    } else {
      const message = result.preview === "binary" ? "Binary file" : "File is too large to preview";
      preview.textContent = `${message} · ${result.size.toLocaleString()} bytes`;
    }
  }

  renderHistory(result);
}

function renderBlame(preview, {blame, branch}) {
  preview.replaceChildren();
  if (blame.unavailable) {
    add(preview, "p", blame.unavailable);
    return;
  }
  if (!blame.groups.length) add(preview, "p", "Empty file");
  for (const group of blame.groups) {
    const attribution = add(preview, "p", "", "record-byline");
    repositoryLink(attribution, group.id.slice(0, 12), {branch, commit: group.id, view: "diff"});
    attribution.append(` · ${group.author} · ${formatTimestamp(new Date(group.date))} · ${group.subject}`);
    const lines = group.lines.map((line, index) => `${group.start + index}  ${line}`);
    add(preview, "pre", lines.join("\n"));
  }
  if (blame.truncated) add(preview, "p", "Additional lines omitted by the blame limit.");
}

function renderHistory(result) {
  const history = element("project-history");
  if (!result.history.length) add(history, "li", "No commits on this page.");
  for (const entry of result.history) {
    const row = add(history, "li");
    appendIssueReferences(add(row, "span"), entry.subject || "(no commit message)", entry.issue_refs, current.id);
    row.append(" · ");
    repositoryLink(row, "Changes", {commit: entry.id, view: "diff"});
    row.append(" · ");
    repositoryLink(row, "Browse files", {commit: entry.id, view: "files"}, element("project-code-view"));
    const date = new Date(entry.date);
    const byline = add(row, "p", `${entry.id.slice(0, 12)} · ${entry.author} · ${formatTimestamp(date)}`, "record-byline");
    byline.title = entry.id;
  }
  previousCommits.disabled = result.previous_offset === null;
  nextCommits.disabled = result.next_offset === null;
}

branchPicker.addEventListener("change", () => {
  const path = browserResult?.path ?? new URLSearchParams(location.search).get("path") ?? "";
  return navigateBrowser({path, view: browserView === "blame" ? "files" : browserView, fallbackToRoot: true});
});
element("project-tip").addEventListener("click", () => {
  element("project-code-view").focus();
  return navigateBrowser({path: browserResult?.path, view: "files", fallbackToRoot: true});
});
function selectBrowserView(view) {
  if (!current) return;
  const params = new URLSearchParams(location.search);
  const path = browserResult?.path ?? params.get("path") ?? "";
  const commit = browserResult ? browserResult.pinnedCommit : params.get("commit");
  return navigateBrowser({path, commit, view});
}
element("project-code-view").addEventListener("click", () => selectBrowserView("files"));
element("project-history-view").addEventListener("click", () => selectBrowserView("commits"));
element("project-branches-view").addEventListener("click", () => selectBrowserView("branches"));
branchBase.addEventListener("change", () => selectBrowserView("branches"));
function pageHistory(offset) {
  if (browserResult && offset !== null) {
    const {path, pinnedCommit} = browserResult;
    element("project-history-panel").focus();
    return navigateBrowser({path, commit: pinnedCommit, offset});
  }
}
previousCommits.addEventListener("click", () => pageHistory(browserResult?.previous_offset ?? null));
nextCommits.addEventListener("click", () => pageHistory(browserResult?.next_offset ?? null));

async function selectProject(id) {
  const selectionSuperseded = () => pendingProjectHistory &&
    (new URLSearchParams(location.search).get("id") || "") !== String(id || "");
  let project;
  if (id) {
    try {
      ({project} = await api(`projects?id=${id}`));
    } catch (error) {
      if (!selectionSuperseded()) throw error;
    }
  }
  if (selectionSuperseded()) {
    picker.value = current?.id || "";
    return;
  }
  const locationId = new URLSearchParams(location.search).get("id") || "";
  showProject(project);
  if (!pendingProjectHistory && locationId !== String(project?.id || "")) {
    history.replaceState(null, "", (project ? `/projects?id=${project.id}` : "/projects") + location.hash);
  }
}

async function loadProjectOptions(id) {
  ({projects} = await api("projects"));
  options(picker, projects, "Choose a project");
  picker.value = id || "";
}

async function loadProjects(id = current?.id) {
  await loadProjectOptions(current?.id);
  await selectProject(id);
}

async function loadTokens(result) {
  const {tokens} = result || await api("git-tokens");
  const list = element("git-token-list");
  list.replaceChildren();
  for (const token of tokens) {
    const row = add(list, "li", `${token.kind}/${token.resource_id} · ${token.access} · Expires ${formatTimestamp(token.expires * 1000)}`);
    const revoke = add(row, "button", "Revoke");
    revoke.className = "secondary";
    revoke.addEventListener("click", () => run(async () => {
      element("git-token-secret").value = "";
      element("new-git-token").hidden = true;
      await loadTokens(await api("git-tokens", {action: "revoke", id: token.id}));
      status.textContent = "Token revoked.";
    }));
  }
}

submit("new-project", async form => {
  const {project} = await api("projects", {action: "create", title: form.elements.title.value,
    description: form.elements.description.value});
  form.reset();
  element("new-project-panel").open = false;
  await loadProjects(project.id);
  status.textContent = "Project created.";
});
submit("project-edit", async form => {
  if (saveProject.disabled) return;
  const submittedSettings = {title: form.elements.title.value, description: form.elements.description.value};
  let project;
  try {
    ({project} = await api("projects", {action: "edit", id: current.id, revision: current.revision,
      ...submittedSettings}));
  } catch (error) {
    if (error.status !== 409) throw error;
    recoverSettings.hidden = false;
    if (document.activeElement === saveProject) recoverSettings.focus();
    saveProject.disabled = true;
    status.textContent = "This project changed. Reload the latest details to review your edits before saving again.";
    return;
  }
  showProject(project, {preserveEditsAgainst: submittedSettings});
  status.textContent = "Project saved.";
  await loadProjectOptions(project.id).catch(() => {
    status.textContent = "Project saved. Refresh to update the project list.";
  });
});
recoverSettings.addEventListener("click", async () => {
  if (busy || !current || recoverSettings.hidden || recoveringSettings) return;
  const previousProject = current;
  recoveringSettings = true;
  recoverSettings.setAttribute("aria-disabled", "true");
  status.textContent = "";
  let project;
  try {
    ({project} = await api(`projects?id=${previousProject.id}`));
  } catch (error) {
    if (current === previousProject) status.textContent = error.message;
    return;
  } finally {
    if (current === previousProject) {
      recoveringSettings = false;
      recoverSettings.setAttribute("aria-disabled", "false");
    }
  }
  if (current !== previousProject) return;
  const focusedRecovery = document.activeElement === recoverSettings;
  const focusedHiddenForm = project.access === "read" &&
    (edit.contains(document.activeElement) || link.contains(document.activeElement));
  showProject(project, {preserveEditsAgainst: previousProject});
  if (project.access === "read") {
    if (focusedHiddenForm) element("project-settings-summary").focus();
    status.textContent = "This project is read-only.";
    return;
  }
  if (focusedRecovery) saveProject.focus();
  status.textContent = "Latest project details loaded. Review your edits before saving.";
});
submit("project-link", async form => {
  const {project} = await api("projects", {action: "link_experiment", id: current.id,
    experiment_id: Number(form.elements.experiment.value)});
  showProject(project);
  status.textContent = "Experiment branch created from main.";
});
submit("project-merge", async form => {
  const feedback = element("project-merge-status");
  feedback.replaceChildren();
  const {source_branch, target_branch, username, comment} = form.elements;
  try {
    const {task_id} = await api("projects", {action: "request_merge", id: current.id,
      git_revision: current.git_revision, source_branch: source_branch.value, target_branch: target_branch.value,
      username: username.value.trim(), comment: comment.value});
    comment.value = "";
    feedback.append(`Merge task #${task_id} assigned. `);
    add(feedback, "a", "View tasks").href = "/tasks";
  } catch (error) {
    feedback.textContent = error.message;
  }
});
submit("project-share", async form => {
  const {project} = await api("projects", {action: "share", id: current.id,
    username: form.elements.username.value, access: form.elements.access.value});
  form.reset();
  showProject(project);
  status.textContent = "Collaborator access updated.";
});
submit("git-token-form", async form => {
  const {kind, resource_id, access, days} = form.elements;
  const result = await api("git-tokens", {action: "create", kind: kind.value,
    resource_id: Number(resource_id.value), access: access.value, days: Number(days.value)});
  const secret = element("git-token-secret");
  secret.value = result.token;
  element("new-git-token").hidden = false;
  secret.select();
  await loadTokens(result);
  status.textContent = "Git token created.";
});
function restoreProjectHistory() {
  if (busy) {
    pendingProjectHistory = true;
    return;
  }
  const id = new URLSearchParams(location.search).get("id");
  if (current && String(current.id) === id) return restoreRepositoryLocation(current);
  return run(() => selectProject(id));
}

window.addEventListener("popstate", restoreProjectHistory);
picker.addEventListener("change", () => {
  if (busy) {
    picker.value = current?.id || "";
    return;
  }
  return run(async () => {
    try {
      await selectProject(picker.value);
    } catch (error) {
      picker.value = current?.id || "";
      throw error;
    }
  });
});
element("project-refresh").addEventListener("click", () => run(() => loadProjects()));
element("project-delete").addEventListener("click", () => run(async () => {
  const project = current;
  if (!project || project.access !== "owner") return;
  if (!window.confirm(`Delete “${project.title}” and its Git history? This cannot be undone.`)) return;
  await api("projects", {action: "delete", id: project.id, revision: project.revision, git_revision: project.git_revision});
  element("git-token-secret").value = "";
  element("new-git-token").hidden = true;
  await loadProjects(null);
  await loadTokens();
  status.textContent = "Project deleted.";
}));
function copyProjectCloneCommand(id, branch, sshUrl, isCurrent) {
  if (!isCurrent()) return;
  cloneStatus.textContent = "";
  return copyCloneCommand("projects", id, cloneStatus, branch, sshUrl, isCurrent);
}

function copyProjectClone(sshUrl) {
  const project = current;
  const selectedBranch = branchPicker.value;
  const branch = selectedBranch === project.default_branch ? "" : selectedBranch;
  const request = browserRequest;
  return copyProjectCloneCommand(project.id, branch, sshUrl,
    () => request === browserRequest);
}

element("project-copy-clone").addEventListener("click", () => copyProjectClone());
element("project-copy-ssh-clone").addEventListener("click", () => {
  if (current?.git_ssh_url) return copyProjectClone(current.git_ssh_url);
});

run(async () => {
  if (location.hash === "#physical-proposals") {
    const project = new URLSearchParams(location.search).get("id");
    location.replace(project ? `/physical-experiments?project=${encodeURIComponent(project)}` : "/physical-experiments");
    return;
  }
  ({account} = await api("account"));
  element("project-sign-in").hidden = Boolean(account);
  if (!account) return;
  ({experiments} = await api("experiments"));
  element("project-workspace").hidden = false;
  const id = Number(new URLSearchParams(location.search).get("id"));
  await loadProjects(id > 0 ? id : undefined);
  await loadTokens();
});
