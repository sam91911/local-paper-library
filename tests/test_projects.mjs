import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../paper_app/web/projects.js", import.meta.url), "utf8");

test("project edits preserve a conflicted draft and distinguish saving from refresh", async () => {
  const controls = new Map();
  const revisions = [];
  let project = {id: 2, title: "Old title", description: "", revision: 1,
    access: "owner", branches: {}, experiments: []};
  let listUnavailable = false;

  function element() {
    return {
      elements: {title: {}, description: {}, project: {}, experiment: {}, kind: {}, resource_id: {}},
      classList: {toggle() {}},
      listeners: {},
      setAttribute() {},
      addEventListener(type, listener) { this.listeners[type] = listener; },
      replaceChildren() {},
      append() {},
    };
  }
  function control(id) {
    if (!controls.has(id)) controls.set(id, element());
    return controls.get(id);
  }
  control("project-picker").elements.project = element();
  control("project-link").elements.experiment = element();
  const edit = control("project-edit");
  const save = element();
  edit.querySelector = () => save;
  const location = {search: "?id=2", hash: "", origin: "https://library.example"};
  const api = async (route, data) => {
    switch (route) {
      case "account": return {account: {id: 1}};
      case "experiments": return {experiments: []};
      case "git-tokens": return {tokens: []};
      case "projects?id=2": return {project};
      case "projects":
        if (!data) {
          if (listUnavailable) throw new Error("List unavailable");
          return {projects: [project]};
        }
        revisions.push(data.revision);
        if (data.revision !== project.revision) throw Object.assign(new Error("Conflict"), {status: 409});
        project = {...project, description: data.description, revision: project.revision + 1};
        return {project};
      default: throw new Error("Repository unavailable");
    }
  };
  vm.runInNewContext(source, {document: {getElementById: control, createElement: element},
    window: element(), api, location, URLSearchParams});
  const settle = () => new Promise(setImmediate);
  const submit = () => edit.listeners.submit({preventDefault() {}, currentTarget: edit});
  const status = control("project-status");
  await settle();
  project = {...project, title: "Updated elsewhere", revision: 2};
  edit.elements.description.value = "My draft";
  submit();
  await settle();
  assert.equal(edit.elements.description.value, "My draft");
  assert.equal(save.disabled, true);
  assert.match(status.textContent, /project changed/);
  submit();
  await settle();
  assert.deepEqual(revisions, [1]);

  control("project-refresh").listeners.click();
  await settle();
  assert.equal(edit.elements.title.value, "Updated elsewhere");
  assert.equal(save.disabled, false);
  edit.elements.description.value = "My draft";
  listUnavailable = true;
  submit();
  await settle();
  assert.deepEqual(revisions, [1, 2]);
  assert.equal(control("project-description").textContent, "My draft");
  assert.match(status.textContent, /^Project saved\. Refresh/);
});
