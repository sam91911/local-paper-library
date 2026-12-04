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
