"use strict";

const statusText = element("skill-status");
const search = element("skill-search");
const form = element("skill-form");
const list = element("skill-results");
const detailPanel = element("skill-detail");
const editor = element("skill-editor");
const more = element("more-skills");
const edit = element("edit-skill");
const archive = element("archive-skill");
let account;
let selected;
let editing;
let cursor;
let searchParameters;
let listRequest = 0;
let detailRequest = 0;

function report(error) {
  statusText.textContent = error.message;
  if (error.status === 401) {
    element("skill-sign-in").hidden = false;
    element("skill-library").hidden = true;
  }
}

async function loadSkills(append = false) {
  const request = ++listRequest;
  if (!append) {
    searchParameters = {
      q: search.elements.q.value,
      tag: search.elements.tag.value,
      archived: search.elements.view.value === "archived" ? "1" : "0",
    };
    more.hidden = true;
  }
  const params = new URLSearchParams(searchParameters);
  if (append) params.set("after", cursor);
  more.disabled = true;
  try {
    const [data, menu] = await Promise.all([
      api(`skills?${params}`),
      append || params.get("archived") === "1" ? null : api("skills/menu"),
    ]);
    if (request !== listRequest) return;
    if (!append) list.replaceChildren();
    const builtins = (menu?.skills || []).filter(skill => typeof skill.id === "string" && skill.id !== "default")
      .filter(skill => {
        const query = params.get("q").trim().toLowerCase();
        const tag = params.get("tag").trim().toLowerCase();
        const tags = skill.tags.map(value => value.toLowerCase());
        return [skill.title, skill.description, ...tags].join(" ").toLowerCase().includes(query)
          && (!tag || tags.includes(tag));
      });
    for (const skill of [...builtins, ...data.skills]) {
      const item = document.createElement("li");
      const link = document.createElement("button");
      link.type = "button";
      link.className = "secondary";
      link.textContent = skill.title;
      link.addEventListener("click", () => openSkill(skill.id));
      item.append(link);
      if (skill.description) {
        const description = document.createElement("p");
        description.textContent = skill.description;
        item.append(description);
      }
      list.append(item);
    }
    if (!list.childElementCount) {
      const empty = document.createElement("li");
      empty.textContent = "No skills found.";
      list.append(empty);
    }
    cursor = data.next_after;
    more.hidden = cursor === null;
  } catch (error) {
    if (request === listRequest) report(error);
  } finally {
    if (request === listRequest) more.disabled = false;
  }
}

function showSkill(skill) {
  selected = skill;
  element("skill-tabs").hidden = typeof skill.id !== "number" || skill.archived
    || (!skill.can_manage && !skill.latest_code_revision);
  showSkillTab(false);
  const owned = skill.can_manage || skill.owner_id === account.id;
  element("skill-title").textContent = skill.title;
  element("skill-description").textContent = skill.description;
  element("skill-meta").textContent = [skill.id === "default" ? "Built in" : `ID ${skill.id}`,
    ...skill.tags, ...(skill.archived ? ["Archived"] : [])].join(" · ");
  element("skill-markdown").textContent = skill.markdown;
  edit.hidden = !owned || skill.archived;
  archive.hidden = !owned || skill.id === "default";
  archive.textContent = skill.archived ? "Restore" : "Archive";
  detailPanel.hidden = false;
  editor.hidden = true;
  element("skill-browse-controls").open = false;
  element("skill-title").focus();
}

async function openSkill(id) {
  const request = ++detailRequest;
  statusText.textContent = "";
  try {
    const data = await api(`skills/${id}`);
    if (request === detailRequest) showSkill(data.skill);
  } catch (error) {
    if (request === detailRequest) report(error);
  }
}

function openEditor(skill) {
  ++detailRequest;
  editing = skill;
  form.reset();
  if (skill) {
    for (const name of ["title", "description", "markdown", "audience"]) {
      form.elements[name].value = skill[name] ?? "owner";
    }
    form.elements.tags.value = skill.tags.join(", ");
    form.elements.recipients.value = (skill.recipients || []).join(", ");
  }
  for (const name of ["audience", "tags", "recipients"]) {
    form.elements[name].disabled = skill?.id === "default";
  }
  statusText.textContent = "";
  element("skill-editor-title").textContent = skill ? "Edit skill" : "New skill";
  detailPanel.hidden = true;
  editor.hidden = false;
  element("skill-browse-controls").open = false;
  form.elements.title.focus();
}

async function saveSkill(data, button) {
  const request = ++detailRequest;
  button.disabled = true;
  try {
    const result = await api(data.id === "default" ? "skills/default" : "skills", data);
    if (request === detailRequest) {
      showSkill(result.skill);
      statusText.textContent = "Skill saved.";
    }
    await loadSkills();
  } catch (error) {
    if (request === detailRequest) report(error);
  } finally {
    button.disabled = false;
  }
}

search.addEventListener("submit", (event) => {
  event.preventDefault();
  statusText.textContent = "";
  loadSkills();
});
more.addEventListener("click", () => loadSkills(true));
element("new-skill").addEventListener("click", () => openEditor(null));
element("default-skill").addEventListener("click", () => openSkill("default"));
edit.addEventListener("click", () => openEditor(selected));
archive.addEventListener("click", () => {
  saveSkill({ action: selected.archived ? "restore" : "archive", id: selected.id, revision: selected.revision }, archive);
});
element("cancel-skill").addEventListener("click", () => {
  ++detailRequest;
  editor.hidden = true;
  if (selected) showSkill(selected);
  else element("skill-browse-controls").open = true;
});
form.addEventListener("submit", (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(form));
  for (const name of ["tags", "recipients"]) {
    if (!(name in data)) continue;
    data[name] = data[name].split(",").map((value) => value.trim()).filter(Boolean);
  }
  Object.assign(data, editing ? { action: "update", id: editing.id, revision: editing.revision } : { action: "create" });
  saveSkill(data, event.submitter);
});

function showSkillTab(code, focus = false) {
  for (const key of ["markdown", "code"]) {
    const active = (key === "code") === code;
    const tab = element(`skill-${key}-tab`);
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    tab.classList.toggle("secondary", !active);
    element(`skill-${key}-panel`).hidden = !active;
    if (active && focus) tab.focus();
  }
  if (code) loadCode();
  else ++codeRequest;
}

element("skill-markdown-tab").addEventListener("click", () => showSkillTab(false));
element("skill-code-tab").addEventListener("click", () => showSkillTab(true));
element("skill-tabs").addEventListener("keydown", (event) => {
  if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  event.preventDefault();
  const code = event.key === "End" || (event.key !== "Home" && event.target.id === "skill-markdown-tab");
  showSkillTab(code, true);
});

const codeStatus = element("skill-code-status");
const codeRevision = element("skill-code-revision");
const runForm = element("skill-code-run");
const runHistory = element("skill-run-history");
const runDetail = element("skill-run-detail");
const runMore = element("skill-run-more");
let historyBefore;
let codeRequest = 0;

function codeButton(parent, title, action) {
  const button = add(parent, "button", title, "secondary");
  button.type = "button";
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      await action();
    } catch (error) {
      codeStatus.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  return button;
}

function saveBase64(name, encoded) {
  const bytes = Uint8Array.from(atob(encoded), (character) => character.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], { type: "application/octet-stream" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function inputControl(parent, name, schema, required) {
  const label = add(parent, "label", schema.title || name);
  let field, read;
  if (schema.enum || schema.type === "boolean") {
    const choices = schema.enum || [true, false];
    field = add(label, "select");
    add(field, "option", "Choose…").value = "";
    choices.forEach((value, index) => {
      add(field, "option", typeof value === "string" ? value : JSON.stringify(value)).value = String(index);
    });
    const initial = choices.findIndex((value) => value === schema.default);
    if (initial !== -1) field.value = String(initial);
    read = () => field.value === "" ? undefined : choices[Number(field.value)];
  } else if (["number", "integer", "string"].includes(schema.type)) {
    field = add(label, "input");
    field.type = schema.type === "string" ? "text" : "number";
    if (field.type === "number") {
      field.step = schema.type === "integer" ? "1" : "any";
      if (schema.minimum !== undefined) field.min = schema.minimum;
      if (schema.maximum !== undefined) field.max = schema.maximum;
    } else if (schema.maxLength !== undefined) field.maxLength = schema.maxLength;
    if (schema.default !== undefined) field.value = schema.default;
    read = () => field.value === "" && !required ? undefined
      : field.type === "number" ? field.valueAsNumber : field.value;
  } else {
    field = add(label, "textarea");
    field.rows = 4;
    if (schema.default !== undefined) field.value = JSON.stringify(schema.default);
    read = () => field.value === "" ? undefined : JSON.parse(field.value);
  }
  field.required = required && !(schema.type === "string" && !(schema.minLength > 0));
  return read;
}

function renderRunForm(code, skill) {
  const schema = code.manifest.input_schema;
  let read;
  if (schema.type === "object" && Object.keys(schema.properties || {}).length) {
    const readers = Object.entries(schema.properties).map(([name, property]) => [name,
      inputControl(runForm, name, property, (schema.required || []).includes(name))]);
    const extras = schema.additionalProperties === false ? null
      : inputControl(runForm, "Additional properties (JSON)", { type: "object" }, false);
    read = () => {
      const other = extras?.() ?? {};
      if (typeof other !== "object" || Array.isArray(other) || other === null) {
        throw new Error("Enter additional properties as a JSON object.");
      }
      const fields = readers.map(([name, value]) => [name, value()]).filter(([, value]) => value !== undefined);
      return { ...other, ...Object.fromEntries(fields) };
    };
  } else {
    read = inputControl(runForm, "Input", schema, true);
  }
  const run = add(runForm, "button", "Run skill");
  runForm.hidden = false;
  runForm.onsubmit = async (event) => {
    event.preventDefault();
    run.disabled = true;
    try {
      const launched = await api("skill-runs", { skill_id: skill.id, revision: code.revision, input: read() });
      if (selected !== skill) return;
      await loadRunHistory(skill);
      await showRun(launched.id, skill);
    } catch (error) {
      if (selected === skill) codeStatus.textContent = error.message;
    } finally {
      run.disabled = false;
    }
  };
}

async function loadRunHistory(skill, before) {
  const data = await api(`skill-runs?skill_id=${skill.id}${before ? `&before=${before}` : ""}`);
  if (selected !== skill) return;
  if (!before) runHistory.replaceChildren();
  for (const run of data.runs) {
    const item = add(runHistory, "li");
    codeButton(item, `Run ${run.id} · ${run.status}`, () => showRun(run.id, skill));
    add(item, "span", ` · ${formatTimestamp(new Date(run.created_at * 1000))}`);
  }
  historyBefore = data.next_before;
  runMore.hidden = !historyBefore;
  if (!runHistory.childElementCount) add(runHistory, "li", "No runs yet.");
}

runMore.addEventListener("click", () => loadRunHistory(selected, historyBefore).catch(report));

async function showRun(id, skill) {
  const run = await api(`skill-runs?id=${id}`);
  if (selected !== skill) return;
  runDetail.replaceChildren();
  add(runDetail, "h4", `Run ${run.id} · ${run.status}`);
  if (["queued", "running"].includes(run.status)) {
    codeButton(runDetail, "Refresh", () => showRun(id, skill));
    codeButton(runDetail, "Cancel run", async () => {
      await api("skill-runs", { action: "cancel", id });
      await loadRunHistory(skill);
      await showRun(id, skill);
    });
  }
  const { result } = run;
  if (result.error) add(runDetail, "p", result.error);
  for (const stream of ["stdout", "stderr"]) {
    if (!result[stream] && !result[`${stream}_truncated`]) continue;
    add(runDetail, "h5", result[`${stream}_truncated`] ? `${stream} (truncated)` : stream);
    add(runDetail, "pre", result[stream], "skill-markdown");
  }
  if (result.output_truncated) add(runDetail, "p", "Output was truncated or contains unsupported entries.");
  for (const file of result.files || []) {
    codeButton(runDetail, `Download ${file.name}`, () => saveBase64(file.name, file.base64));
  }
}

async function loadCode() {
  const request = ++codeRequest;
  const skill = selected;
  codeStatus.textContent = "";
  codeRevision.replaceChildren();
  runForm.replaceChildren();
  runForm.hidden = true;
  runHistory.replaceChildren();
  runDetail.replaceChildren();
  runMore.hidden = true;
  element("skill-code-publish").hidden = !skill.can_manage;
  try {
    await loadRunHistory(skill);
    if (selected !== skill || request !== codeRequest) return;
    if (!skill.latest_code_revision) {
      add(codeRevision, "p", "This skill has no code bundle.");
      return;
    }
    const params = new URLSearchParams({ skill_id: skill.id, revision: skill.latest_code_revision });
    const code = await api(`skill-code?${params}`);
    if (selected !== skill || request !== codeRequest) return;
    add(codeRevision, "p", `Code revision ${code.revision} · ${code.approval}${code.approver ? ` by ${code.approver}` : ""}`);
    add(codeRevision, "p", `SHA-256 ${code.sha256}`);
    add(codeRevision, "pre", JSON.stringify(code.manifest, null, 2), "skill-markdown");
    if (code.run_counts && Object.keys(code.run_counts).length) {
      add(codeRevision, "p", Object.entries(code.run_counts).map(([status, count]) => `${status}: ${count}`).join(" · "));
    }
    if (code.can_approve || skill.can_manage) {
      codeButton(codeRevision, "Download bundle for review", async () => {
        const data = await api(`skill-code?${params}&download=1`);
        saveBase64(`skill-${skill.id}-${code.revision}.${code.manifest.format}`, data.bundle);
      });
    }
    if (code.can_approve) {
      const action = code.approval === "approved" ? "revoke" : "approve";
      codeButton(codeRevision, action === "approve" ? "Approve exact revision" : "Revoke approval", async () => {
        await api("skill-code", { action, skill_id: skill.id, revision: code.revision, sha256: code.sha256 });
        if (selected === skill) await loadCode();
      });
    }
    if (code.approval === "approved") renderRunForm(code, skill);
  } catch (error) {
    if (selected === skill && request === codeRequest) codeStatus.textContent = error.message;
  }
}

element("skill-code-upload").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const skill = selected;
  const button = event.submitter;
  button.disabled = true;
  try {
    const file = form.elements.bundle.files[0];
    if (!file || file.size > 20 * 1024 * 1024) throw new Error("Choose a bundle of up to 20 MiB.");
    const manifest = JSON.parse(form.elements.manifest.value);
    const bundle = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.addEventListener("load", () => resolve(reader.result.split(",")[1]));
      reader.addEventListener("error", () => reject(new Error("Could not read the bundle.")));
      reader.readAsDataURL(file);
    });
    await api("skill-code", { action: "publish", skill_id: skill.id, revision: skill.revision, manifest, bundle });
    if (selected === skill) {
      form.reset();
      await openSkill(skill.id);
      if (selected?.id === skill.id) showSkillTab(true);
    }
  } catch (error) {
    if (selected === skill) codeStatus.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

async function initialize() {
  try {
    ({ account } = await api("account"));
    element("skill-sign-in").hidden = Boolean(account);
    if (account) {
      element("skill-library").hidden = false;
      await loadSkills();
      if (new URLSearchParams(location.search).get("skill") === "default") await openSkill("default");
    }
  } catch (error) {
    report(error);
  }
}
initialize();
