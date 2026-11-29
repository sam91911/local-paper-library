"use strict";

const $ = id => document.getElementById(id);
const picker = $("experiments");
const detail = $("detail");
const retryButton = $("retry-experiment-load");
const newExperiment = $("new-experiment");
const experimentForm = $("experiment-form");
const runForm = $("run-form");
const itemForm = $("item-form");
const grantForm = $("grant-form");
const workspaceForm = $("experiment-workspace-form");
const computeForm = $("compute-task-form");
const detailForms = [runForm, itemForm, grantForm, computeForm, workspaceForm];
const requested = globalThis.location ? new URLSearchParams(location.search) : null;
const submitButton = form => form.querySelector("button");

let listLoading = false;
let listReady = false;
let detailLoading = false;
let saving = false;
let displayedExperimentId = null;
let detailRequest = 0;
let retryLoad = null;
let experimentDetail = null;
let experimentEditing = false;
let editingRun = null;
let revisionConflict = false;
let runBrief = null;

function text(tag, content, parent) {
  const element = document.createElement(tag);
  element.textContent = content;
  parent.append(element);
  return element;
}

function addOption(select, value, label) {
  const option = text("option", label, select);
  option.value = value;
}

for (const select of document.querySelectorAll(".audience")) {
  for (const [value, label] of [
    ["owner", "Owner only"],
    ["users", "Trusted humans"],
    ["local", "Trusted humans and local AI"],
    ["all", "All trusted accounts"],
  ]) {
    addOption(select, value, label);
  }
}

function selectedExperimentId() {
  return Number(picker.value) || null;
}

function updateControls() {
  picker.disabled = saving || listLoading || !listReady;
  submitButton(experimentForm).disabled = saving || listLoading || detailLoading || revisionConflict;
  for (const form of detailForms) {
    submitButton(form).disabled = saving || displayedExperimentId === null || form.hidden || revisionConflict;
  }
  $("edit-experiment").disabled = saving;
  $("cancel-experiment-edit").disabled = saving;
  retryButton.disabled = saving || listLoading;
}

function setStatus(message, retry = null) {
  $("status").textContent = message;
  retryLoad = retry;
  retryButton.hidden = retry === null;
}

function editRun(run = null) {
  editingRun = run;
  runForm.reset();
  $("run-form-heading").textContent = run ? `Edit run #${run.id}` : "New run";
  $("cancel-run-edit").hidden = !run;
  const record = run?.reproduction ?? {};
  $("reproduction-fields").open = Object.keys(record).length > 0;
  runForm.elements.dependencies.value = (record.dependencies ?? []).join("\n");
  runForm.elements.input_checksums.value = (record.inputs ?? []).map(item => `${item.sha256}  ${item.name}`).join("\n");
  runForm.elements.seed.value = record.seed ?? "";
  runForm.elements.expected_output.value = record.expected_output ?? "";
  if (run) {
    for (const field of ["title", "description", "methods", "settings", "status", "audience"]) {
      runForm.elements[field].value = run[field];
    }
  } else if (runBrief) {
    runForm.elements.methods.value = runBrief.approach;
    runForm.elements.settings.value = runBrief.conditions;
  }
}

function reproductionRecord(fields) {
  const lines = value => value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  return {
    dependencies: lines(fields.dependencies.value),
    inputs: lines(fields.input_checksums.value).map(line => {
      const match = line.match(/^([\da-f]{64})\s+(.+)$/i);
      if (!match) throw new Error("Enter each input as a SHA-256 checksum followed by its filename.");
      return {sha256: match[1], name: match[2]};
    }),
    seed: fields.seed.value,
    expected_output: fields.expected_output.value,
  };
}

const rerunOutcomes = {matched: "Matched", different: "Different result", inconclusive: "Inconclusive"};

function renderReproduction(run, parent) {
  const record = run.reproduction ?? {};
  if (Object.keys(record).length) {
    text("h5", "Reproduction record", parent);
    for (const [label, value] of [
      ["Dependency versions", record.dependencies?.join("\n")],
      ["Input checksums", record.inputs?.map(item => `${item.sha256}  ${item.name}`).join("\n")],
      ["Random seed", record.seed],
      ["Expected output and match criteria", record.expected_output],
    ]) {
      if (!value) continue;
      text("strong", label, parent);
      text("pre", value, parent).className = "goal-brief-text";
    }
  }
  const checks = run.reproduction_checks ?? [];
  if (!checks.length && !run.can_verify) return;
  text("h5", "Independent reruns", parent);
  for (const check of checks) {
    const revision = check.run_revision === run.revision ? "current revision" : "earlier revision";
    text("p", `${rerunOutcomes[check.outcome]} · ${check.reviewer} · revision ${check.run_revision} (${revision})`, parent);
    text("pre", check.observed, parent).className = "goal-brief-text";
  }
  if (!run.can_verify) return;
  const previous = checks.find(check => check.mine && check.run_revision === run.revision);
  const panel = text("details", "", parent);
  text("summary", previous ? "Edit your rerun result" : "Record a rerun result", panel);
  const form = text("form", "", panel);
  form.className = "experiment-form";
  const outcome = text("select", "", text("label", "Outcome ", form));
  outcome.name = "outcome";
  outcome.required = true;
  addOption(outcome, "", "Choose an outcome");
  for (const [value, label] of Object.entries(rerunOutcomes)) addOption(outcome, value, label);
  outcome.value = previous?.outcome ?? "";
  const observed = text("textarea", "", text("label", "Observed result ", form));
  observed.name = "observed";
  observed.rows = 3;
  observed.maxLength = 10000;
  observed.required = true;
  observed.value = previous?.observed ?? "";
  text("button", "Save rerun result", form);
  submit(form, (fields) => api("run-reproductions", {
    run_id: run.id,
    run_revision: run.revision,
    outcome: fields.outcome.value,
    observed: fields.observed.value,
  }), (_result, id) => showExperiment(id, true));
}

function previewFile(url, parent) {
  const preview = text("details", "", parent);
  text("summary", "Preview text", preview);
  const source = text("pre", "", preview);
  source.className = "goal-brief-text";
  preview.addEventListener("toggle", async () => {
    if (!preview.open || source.textContent) return;
    source.textContent = "Loading…";
    try {
      const response = await fetch(url);
      if (!response.ok) throw new Error("Could not open this file.");
      const content = await response.text();
      source.textContent = content.includes("\0") ? "Download this binary file to inspect it." : content || "Empty file.";
    } catch (error) {
      source.textContent = error.message;
    }
  });
}

const archivePreviewBytes = 128 * 1024;
const archivePreviewLines = 4000;
const archiveDownloadBytes = 100 * 1024 * 1024;
const archiveOrder = new Intl.Collator(undefined, {numeric: true});

function archiveIndex(files) {
  const folders = new Map([["", {folders: new Map(), files: []}]]);
  for (const file of files) {
    const parts = file.path.split("/");
    let prefix = "";
    for (const name of parts.slice(0, -1)) {
      const path = prefix ? `${prefix}/${name}` : name;
      if (!folders.has(path)) folders.set(path, {folders: new Map(), files: []});
      folders.get(prefix).folders.set(name, path);
      prefix = path;
    }
    folders.get(prefix).files.push({...file, name: parts.at(-1)});
  }
  return folders;
}

function archiveButton(parent, label, className, run) {
  const button = text("button", label, parent);
  button.type = "button";
  button.className = className;
  button.addEventListener("click", run);
  return button;
}

function archiveFileSize(size) {
  return size < 1024 ? `${size} B` : size < 1024 ** 2 ? `${(size / 1024).toFixed(1)} KB`
    : `${(size / 1024 ** 2).toFixed(1)} MB`;
}

function showArchive(folders, base, parent) {
  const browser = text("div", "", parent);
  browser.className = "archive-browser";
  const sidebar = text("details", "", browser);
  sidebar.className = "archive-sidebar";
  sidebar.open = true;
  text("summary", "Folders", sidebar);
  const navigation = text("ul", "", sidebar);
  const view = text("div", "", browser);
  view.className = "archive-view";
  let fileRequest = 0;

  function show(path, file = null, focus = true) {
    const request = ++fileRequest;
    navigation.replaceChildren();
    view.replaceChildren();
    const parts = path ? path.split("/") : [];
    const ancestors = new Set(["", ...parts.map((_part, index) => parts.slice(0, index + 1).join("/"))]);

    function renderFolder(parent, name, folderPath) {
      const row = text("li", "", parent);
      const link = archiveButton(row, name, "archive-folder", () => show(folderPath));
      if (path === folderPath) link.setAttribute("aria-current", "location");
      if (!ancestors.has(folderPath)) return;
      const children = [...folders.get(folderPath).folders].sort(([a], [b]) => archiveOrder.compare(a, b));
      if (!children.length) return;
      const branch = text("ul", "", row);
      for (const [label, child] of children) renderFolder(branch, label, child);
    }
    renderFolder(navigation, "Archive root", "");

    const bar = text("div", "", view);
    bar.className = "archive-path-bar";
    const breadcrumbs = text("nav", "", bar);
    breadcrumbs.className = "archive-breadcrumbs";
    breadcrumbs.setAttribute("aria-label", "Archive path");
    if (parts.length || file) archiveButton(breadcrumbs, "Archive root", "archive-crumb", () => show(""));
    parts.forEach((name, index) => {
      if (!file && index === parts.length - 1) return;
      archiveButton(breadcrumbs, name, "archive-crumb", () => show(parts.slice(0, index + 1).join("/")));
    });
    const title = text("h5", file?.name ?? parts.at(-1) ?? "Archive files", breadcrumbs);
    title.tabIndex = -1;

    if (file) {
      if (globalThis.matchMedia?.("(max-width: 47.99rem)").matches) sidebar.open = false;
      const url = `${base}/entry?path=${encodeURIComponent(file.path)}`;
      if (file.size <= archiveDownloadBytes) {
        const link = text("a", "Download file", bar);
        link.href = url;
        link.download = file.name;
      }
      text("p", archiveFileSize(file.size), view).className = "archive-file-meta";
      const preview = text("div", "", view);
      if (file.size <= archivePreviewBytes) {
        const status = text("p", "Loading preview…", preview);
        status.setAttribute("role", "status");
        fetch(url).then(async response => {
          if (!response.ok) throw new Error("Could not open this file.");
          const bytes = await response.arrayBuffer();
          if (request !== fileRequest) return;
          const content = new TextDecoder("utf-8", {fatal: true}).decode(bytes);
          if (content.includes("\0")) throw new TypeError("Binary content");
          if (!content) {
            status.textContent = "This file is empty.";
            return;
          }
          const lines = content.split(/\r?\n/);
          if (lines.at(-1) === "") lines.pop();
          const shown = lines.slice(0, archivePreviewLines);
          status.hidden = lines.length <= shown.length;
          status.textContent = `Showing the first ${shown.length} lines.`;
          const code = text("div", "", preview);
          code.className = "archive-code";
          text("pre", shown.map((_line, index) => index + 1).join("\n"), code).setAttribute("aria-hidden", "true");
          text("code", shown.join("\n"), text("pre", "", code));
        }).catch(error => {
          if (request === fileRequest) {
            status.textContent = error instanceof TypeError
              ? "Preview is unavailable. Download the file to view it."
              : error.message;
          }
        });
      } else {
        text("p", file.size <= archiveDownloadBytes ? "Download this file to view it."
          : "Download the archive to access this file.", preview);
      }
    } else {
      const directory = folders.get(path);
      const rows = text("ul", "", view);
      rows.className = "archive-entries";
      for (const [name, child] of [...directory.folders].sort(([a], [b]) => archiveOrder.compare(a, b))) {
        archiveButton(text("li", "", rows), name, "archive-folder", () => show(child));
      }
      for (const entry of directory.files.sort((a, b) => archiveOrder.compare(a.name, b.name))) {
        const row = text("li", "", rows);
        archiveButton(row, entry.name, "archive-file", () => show(path, entry));
        text("span", archiveFileSize(entry.size), row);
      }
      if (!rows.childElementCount) text("li", "No files to display.", rows);
    }
    if (focus) title.focus();
  }
  show("", null, false);
}

function browseArchive(version, parent) {
  const panel = text("details", "", parent);
  panel.className = "archive-panel";
  text("summary", "Browse archive files", panel);
  const contents = text("div", "", panel);
  const base = `/research-versions/${version.id}`;
  let loading = false;
  let loaded = false;
  panel.addEventListener("toggle", async () => {
    if (!panel.open || loading || loaded) return;
    loading = true;
    contents.replaceChildren();
    const status = text("p", "Loading files…", contents);
    status.setAttribute("role", "status");
    try {
      const response = await fetch(`${base}/entries`);
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Could not list files in this archive.");
      const header = text("div", "", contents);
      header.className = "archive-version";
      text("strong", version.filename, header);
      if (result.commit) {
        text("code", result.commit.slice(0, 12), header).title = `Git commit ${result.commit}`;
      }
      showArchive(archiveIndex(result.files), base, contents);
      status.hidden = true;
      loaded = true;
    } catch (error) {
      status.textContent = error.message;
    } finally {
      loading = false;
    }
  });
}

const resourceLabels = {
  cpu_cores: "CPU cores", ram_gib: "GiB RAM", disk_gib: "GiB disk", wall_minutes: "min wall time",
  gpu_count: "GPUs", vram_gib_per_gpu: "GiB VRAM per GPU",
};
const computeStatusLabels = {open: "Open", claimed: "Claimed", complete: "Complete", cancelled: "Cancelled"};

function changeComputeTask(task, action, payload = {}) {
  return api("experiment-compute", {
    experiment_id: task.experiment_id, id: task.id, revision: task.revision, action, ...payload,
  });
}

function renderComputeTasks(result) {
  const list = $("compute-tasks");
  list.replaceChildren();
  for (const task of result.compute_tasks || []) {
    const card = text("article", "", list);
    text("h4", task.title, card);
    text("p", `${computeStatusLabels[task.status]} · Posted by ${task.creator}${task.claimant ? ` · Claimed by ${task.claimant}` : ""}`, card);
    text("p", Object.entries(resourceLabels).map(([key, label]) => `${task.resources[key]} ${label}`).join(" · "), card);
    text("p", task.instructions, card).className = "task-description";
    if (task.result) {
      text("h5", "Result", card);
      text("p", task.result, card).className = "task-description";
    }
    for (const action of task.actions) {
      let container = card;
      if (action === "complete") {
        container = text("details", "", card);
        text("summary", "Record result", container);
      }
      const form = text("form", "", container);
      const labels = {claim: "Claim task", release: "Release claim", cancel: "Cancel task", complete: "Record result"};
      if (action === "complete") {
        form.className = "experiment-form";
        const label = text("label", "Result summary", form);
        const field = text("textarea", "", label);
        field.name = "result";
        field.required = true;
        field.maxLength = 20000;
      }
      const button = text("button", labels[action], form);
      if (action === "release" || action === "cancel") button.className = "secondary";
      submit(form, fields => changeComputeTask(task, action, action === "complete" ? {result: fields.result.value} : {}),
        (_result, id) => showExperiment(id, true), {reloadOnConflict: true});
    }
  }
  if (!list.children.length) text("p", "No compute tasks for this experiment.", list);
}

function setExperimentEditing(edit) {
  const result = experimentDetail;
  experimentEditing = Boolean(edit && result?.can_edit);
  $("edit-experiment").hidden = !result?.can_edit || experimentEditing;
  $("cancel-experiment-edit").hidden = !experimentEditing;
  for (const form of [workspaceForm, runForm, itemForm]) form.hidden = !experimentEditing;
  const canShare = result && [result.experiment, ...result.runs, ...result.items].some(record => Array.isArray(record.editors));
  grantForm.hidden = !experimentEditing || !canShare;
  $("new-compute-task").hidden = !experimentEditing;
  if (!experimentEditing) $("new-compute-task").open = false;
  updateControls();
}

function startExperimentEdit(run = null) {
  if (!experimentDetail?.can_edit || saving || revisionConflict) return;
  setExperimentEditing(true);
  if (run) editRun(run);
  (run ? runForm : workspaceForm).elements.title.focus();
}

function renderExperiment(result) {
  const {experiment, runs, items, brief} = result;
  experimentDetail = result;
  runBrief = brief;
  editRun();
  $("experiment-title").textContent = `${experiment.title} (#${experiment.id}, revision ${experiment.revision})`;
  const sourceCommit = $("experiment-source-commit");
  sourceCommit.hidden = !experiment.source_commit;
  sourceCommit.textContent = experiment.source_commit ? `Git source commit ${experiment.source_commit.slice(0, 12)}` : "";
  sourceCommit.title = experiment.source_commit || "";
  $("experiment-description").textContent = experiment.description;
  const workspace = $("experiment-workspace");
  workspace.replaceChildren();
  if (experiment.project) {
    const project = experiment.project;
    const link = text("a", `${project.title} · ${project.branch}`, workspace);
    link.href = `/projects?id=${project.id}`;
    sourceCommit.hidden = false;
    sourceCommit.textContent = `Project branch commit ${project.head.slice(0, 12)}`;
    sourceCommit.title = project.head;
    if (experiment.research_document_id) workspace.append(" · ");
  }
  if (experiment.research_document_id) {
    const link = text("a", brief ? `Open ${brief.stage} goal and brief #${brief.id}` : "Open research document", workspace);
    link.href = `/documents?document=${experiment.research_document_id}${brief ? `&goal=${brief.goal_id}` : "&research=1"}`;
  }
  workspaceForm.elements.title.value = experiment.title;
  workspaceForm.elements.description.value = experiment.description;
  workspaceForm.elements.research_document_id.value = experiment.research_document_id ?? "";
  workspaceForm.elements.research_document_id.disabled = Boolean(brief);
  $("edit-experiment-workspace").hidden = Boolean(brief);
  setExperimentEditing(false);
  renderComputeTasks(result);
  const runList = $("runs");
  const runSelect = $("run-select");
  const selectedRun = runSelect.value;
  runList.replaceChildren();
  runSelect.replaceChildren();
  addOption(runSelect, "", "Experiment level");
  for (const run of runs) {
    const box = text("article", "", runList);
    text("h4", `${run.title} (#${run.id}) · ${run.status}`, box);
    if (run.brief_id) text("p", `Tested brief #${run.brief_id}`, box);
    if (run.description) text("p", run.description, box);
    if (run.methods) {
      text("h5", "Methods and reproduction commands", box);
      text("pre", run.methods, box).className = "goal-brief-text";
    }
    if (run.settings) {
      text("h5", "Environment and settings", box);
      text("pre", run.settings, box).className = "goal-brief-text";
    }
    renderReproduction(run, box);
    if (run.can_edit) {
      const edit = text("button", "Edit run", box);
      edit.type = "button";
      edit.addEventListener("click", () => startExperimentEdit(run));
    }
    addOption(runSelect, run.id, run.title);
  }
  runSelect.value = runs.some(run => String(run.id) === selectedRun) ? selectedRun : "";

  const itemList = $("items");
  itemList.replaceChildren();
  for (const item of items) {
    const run = runs.find(row => row.id === item.run_id);
    const box = text("article", "", itemList);
    text("h4", item.title, box);
    text("p", `${item.kind} · #${item.id}, revision ${item.revision}${run ? ` · Run #${run.id}: ${run.title}` : ""}`, box);
    for (const version of item.versions) {
      const line = text("p", `v${version.number} (version ID ${version.id}) · ${version.description} ${version.external_ref} `, box);
      if (version.sha256) {
        const link = text("a", `Download ${version.filename}`, line);
        link.href = `/research-versions/${version.id}/file`;
        if (version.filename.toLowerCase().endsWith(".zip")) browseArchive(version, box);
        else if (version.size <= 128 * 1024 && /\.(csv|tsv|txt|jsonl?|log|md|ya?ml|toml|py|sh)$/i.test(version.filename)) {
          previewFile(link.href, box);
        }
      }
    }
  }
}

function hideExperiment() {
  displayedExperimentId = null;
  revisionConflict = false;
  experimentDetail = null;
  setExperimentEditing(false);
  detail.hidden = true;
}

async function showExperiment(id, saved = false) {
  const request = ++detailRequest;
  detailLoading = id !== null;
  hideExperiment();
  const prefix = saved ? "Saved. " : "";
  if (id === null) {
    $("experiment-browse-controls").open = true;
    setStatus(prefix.trim());
    return;
  }
  const isCurrent = () => request === detailRequest && id === selectedExperimentId();
  setStatus(`${prefix}Loading experiment…`);
  try {
    const result = await api(`experiment-detail?id=${id}`);
    if (!isCurrent()) return;
    renderExperiment(result);
    displayedExperimentId = id;
    detail.hidden = false;
    $("experiment-browse-controls").open = false;
    setStatus(prefix.trim());
  } catch (error) {
    if (!isCurrent()) return;
    $("experiment-browse-controls").open = true;
    setStatus(`${prefix}Could not load experiment. ${error.message}`, () => showExperiment(id, saved));
  } finally {
    if (isCurrent()) {
      detailLoading = false;
      updateControls();
    }
  }
}

async function refreshExperiments(id = null, saved = false) {
  const prefix = saved ? "Saved. " : "";
  ++detailRequest;
  listLoading = true;
  hideExperiment();
  setStatus(`${prefix}Loading experiments…`);
  try {
    const result = await api("experiments");
    picker.replaceChildren();
    addOption(picker, "", "Choose");
    for (const item of result.experiments) {
      addOption(picker, item.id, `${item.title} (#${item.id})`);
    }
    picker.value = id === null ? "" : String(id);
    listReady = true;
    if (id !== null && selectedExperimentId() === null) {
      setStatus(`${prefix}Experiment unavailable.`);
      return;
    }
    await showExperiment(selectedExperimentId(), saved);
  } catch (error) {
    setStatus(`${prefix}Could not load experiments. ${error.message}`, () => refreshExperiments(id, saved));
  } finally {
    listLoading = false;
    updateControls();
  }
}

function submit(form, save, reload, {reloadOnConflict = false} = {}) {
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const id = displayedExperimentId;
    if (saving || listLoading || detailLoading || revisionConflict
        || (detailForms.includes(form) && (!experimentEditing || form.hidden))
        || (form !== experimentForm && (id === null || id !== selectedExperimentId()))) {
      return;
    }
    saving = true;
    updateControls();
    setStatus("Saving…");
    try {
      const result = await save(form.elements, id);
      form.reset();
      await reload(result, id);
    } catch (error) {
      if (reloadOnConflict && error.status === 409) await showExperiment(id);
      if (error.status === 409 && (form === workspaceForm || (form === runForm && editingRun) || form === itemForm)) {
        revisionConflict = true;
        if (form === itemForm) {
          setStatus(`${error.message} Reload to compare the current revision with your draft.`, async () => {
            await showExperiment(id);
            if (displayedExperimentId !== id || !experimentDetail?.can_edit) return;
            setExperimentEditing(true);
            setStatus("Artifact draft kept. Review the latest artifact and enter its current revision before saving.");
          });
        } else {
          setStatus(`${error.message} Copy your draft before loading the latest version.`, () => showExperiment(id));
        }
      } else {
        setStatus(error.message);
      }
    } finally {
      saving = false;
      updateControls();
    }
  });
}

picker.addEventListener("change", () => {
  for (const form of detailForms) form.reset();
  $("new-compute-task").open = false;
  runBrief = null;
  editRun();
  $("run-select").replaceChildren();
  return showExperiment(selectedExperimentId());
});

$("edit-experiment").addEventListener("click", () => startExperimentEdit());
$("cancel-experiment-edit").addEventListener("click", () => {
  if (saving || !experimentDetail) return;
  for (const form of detailForms) form.reset();
  renderExperiment(experimentDetail);
  $("edit-experiment").focus();
});

retryButton.addEventListener("click", () => retryLoad?.());
$("clone-experiment").addEventListener("click", () => {
  if (displayedExperimentId !== null) copyCloneCommand("experiments", displayedExperimentId, $("status"));
});
$("clone-experiment-source").addEventListener("click", () => {
  const project = experimentDetail?.experiment.project;
  if (project) copyCloneCommand("projects", project.id, $("status"), project.branch);
  else if (displayedExperimentId !== null) copyCloneCommand("experiments", displayedExperimentId, $("status"), "source");
});
$("cancel-run-edit").addEventListener("click", () => editRun());

submit(computeForm, (fields, id) => api("experiment-compute", {
  action: "create", experiment_id: id, title: fields.title.value, instructions: fields.instructions.value,
  resources: Object.fromEntries(Object.keys(resourceLabels).map(key => [key, fields[key].valueAsNumber])),
}), (_result, id) => {
  $("new-compute-task").open = false;
  return showExperiment(id, true);
});

submit(experimentForm, fields => api("experiments", {
  title: fields.title.value,
  description: fields.description.value,
  audience: fields.audience.value,
  paper_id: fields.paper_id.value ? Number(fields.paper_id.value) : null,
  research_document_id: fields.research_document_id.value ? Number(fields.research_document_id.value) : null,
}), result => {
  newExperiment.open = false;
  for (const form of detailForms) form.reset();
  editRun();
  return refreshExperiments(result.id, true);
});

submit(workspaceForm, (fields, id) => {
  const {experiment, brief} = experimentDetail;
  const documentId = fields.research_document_id.value ? Number(fields.research_document_id.value) : null;
  return api("experiments", {
    id, revision: experiment.revision, title: fields.title.value, description: fields.description.value,
    ...(!brief && documentId !== (experiment.research_document_id ?? null) ? {research_document_id: documentId} : {}),
  });
}, (_result, id) => refreshExperiments(id, true));

submit(runForm, (fields, id) => api("experiment-runs", {
  experiment_id: id,
  id: editingRun?.id,
  revision: editingRun?.revision,
  title: fields.title.value,
  description: fields.description.value,
  methods: fields.methods.value,
  settings: fields.settings.value,
  reproduction: reproductionRecord(fields),
  status: fields.status.value,
  audience: fields.audience.value,
}), (_result, id) => {
  editRun();
  return showExperiment(id, true);
});

submit(itemForm, async (fields, id) => {
  const file = fields.file.files[0];
  const data = {
    experiment_id: id,
    run_id: fields.run_id.value ? Number(fields.run_id.value) : null,
    kind: fields.kind.value,
    title: fields.title.value,
    description: fields.description.value,
    audience: fields.audience.value,
    external_ref: fields.external_ref.value,
  };
  if (fields.id.value) {
    data.id = Number(fields.id.value);
    data.revision = Number(fields.revision.value);
  }
  if (!file) return api("research-items", data);

  data.filename = file.name;
  const response = await fetch("/api/research-upload", {
    method: "POST",
    headers: {
      "Content-Type": "application/octet-stream",
      "X-Research-Metadata": encodeURIComponent(JSON.stringify(data)),
    },
    body: file,
  });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error || "Upload failed.");
    error.status = response.status;
    throw error;
  }
  return result;
}, (_result, id) => showExperiment(id, true));

function names(value) {
  return value.split(",").map(name => name.trim()).filter(Boolean);
}

submit(grantForm, fields => api("research-grants", {
  kind: fields.kind.value,
  id: Number(fields.id.value),
  readers: names(fields.readers.value),
  editors: names(fields.editors.value),
}), (_result, id) => showExperiment(id, true));

async function loadTools() {
  const result = await api("research-tools");
  for (const tool of result.tools) {
    text("p", `${tool.name} ${tool.version} · ${tool.description}`, $("tools"));
  }
  for (const tool of result.host_tools) {
    text("p", `${tool.name}: ${tool.available ? tool.version || "available" : "not installed"}`, $("host-tools"));
  }
}

if (requested?.has("document")) {
  experimentForm.elements.research_document_id.value = requested.get("document");
  newExperiment.open = true;
}
refreshExperiments(Number(requested?.get("id")) || null);
loadTools().catch(error => { $("tools-status").textContent = error.message; });
