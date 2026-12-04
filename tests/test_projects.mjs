import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import vm from "node:vm";

const cloneSource = readFileSync(new URL("../paper_app/web/api.js", import.meta.url), "utf8");
const source = readFileSync(new URL("../paper_app/web/projects.js", import.meta.url), "utf8");
// Shared DOM helpers (element, add) that api.js defines for every page.
const domHelpers = cloneSource.slice(cloneSource.indexOf("function element("), cloneSource.indexOf("const browserTimeZone"));

test("project edits preserve a conflicted draft and distinguish saving from refresh", async () => {
  const controls = new Map();
  const revisions = [];
  let project = {id: 2, title: "Old title", description: "", revision: 1,
    access: "owner", branches: {main: "tip"}, default_branch: "main", experiments: []};
  let listUnavailable = false;
  let pendingSave;
  let pendingRecovery;
  let pendingOtherProject;
  let recoveryReads = 0;
  let recoveryError;
  const otherProject = {...project, id: 3, title: "Other project", description: "Other description"};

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
  const link = control("project-link");
  link.elements.experiment = element();
  link.contains = node => node === link.elements.experiment;
  const edit = control("project-edit");
  const save = element();
  edit.querySelector = () => save;
  const location = {search: "?id=2", hash: "", origin: "https://library.example"};
  const api = async (route, data) => {
    switch (route) {
      case "account": return {account: {id: 1}};
      case "experiments": return {experiments: [{id: 1, owner_id: 1, title: "Experiment"}]};
      case "git-tokens": return {tokens: []};
      case "projects?id=2":
        recoveryReads++;
        await pendingRecovery;
        if (recoveryError) throw recoveryError;
        return {project};
      case "projects?id=3":
        await pendingOtherProject;
        return {project: otherProject};
      case "projects?id=4": throw new Error("Project unavailable");
      case "projects":
        if (!data) {
          if (listUnavailable) throw new Error("List unavailable");
          return {projects: [project]};
        }
        if (data.id === 3) {
          await pendingSave;
          return {project: {...otherProject, description: data.description}};
        }
        revisions.push(data.revision);
        if (data.revision !== project.revision) throw Object.assign(new Error("Conflict"), {status: 409});
        await pendingSave;
        project = {...project, description: data.description, revision: project.revision + 1};
        return {project};
      default: throw new Error("Repository unavailable");
    }
  };
  const window = element();
  const document = {getElementById: control, createElement: element, activeElement: null};
  save.focus = () => { document.activeElement = save; };
  const recover = control("project-recover-settings");
  edit.contains = node => [save, recover, ...Object.values(edit.elements)].includes(node);
  recover.focus = () => { document.activeElement = recover; };
  vm.runInNewContext(domHelpers + source, {document, window, api, location, URLSearchParams});
  const settle = () => new Promise(setImmediate);
  const submit = () => edit.listeners.submit({preventDefault() {}, currentTarget: edit});
  const status = control("project-status");
  await settle();
  project = {...project, title: "Updated elsewhere", revision: 2};
  edit.elements.description.value = "My draft";
  const picker = control("project-picker").elements.project;
  picker.value = "4";
  await picker.listeners.change();
  assert.match(status.textContent, /Project unavailable/);
  assert.equal(String(picker.value), "2", "a failed selection restores the displayed project in the picker");
  assert.equal(location.search, "?id=2");
  assert.equal(edit.elements.description.value, "My draft");

  location.search = "?id=2&view=commits";
  window.listeners.popstate();
  await settle();
  assert.equal(edit.elements.description.value, "My draft");
  assert.equal(control("project-history-panel").hidden, false);
  save.focus();
  submit();
  await settle();
  assert.equal(edit.elements.description.value, "My draft");
  assert.equal(save.disabled, true);
  assert.equal(document.activeElement, recover);
  assert.match(status.textContent, /project changed/);
  location.search = "?id=2";
  window.listeners.popstate();
  await settle();
  assert.equal(edit.elements.description.value, "My draft");
  assert.equal(save.disabled, true);
  assert.equal(control("project-history-panel").hidden, true);
  assert.match(status.textContent, /project changed/);
  submit();
  await settle();
  assert.deepEqual(revisions, [1]);

  assert.equal(recover.hidden, false);
  let finishFirstRecovery;
  pendingRecovery = new Promise(resolve => { finishFirstRecovery = resolve; });
  const firstRead = recoveryReads;
  recover.listeners.click();
  recover.listeners.click();
  assert.equal(recoveryReads, firstRead + 1);
  assert.equal(document.activeElement, recover);
  recoveryError = new Error("Reload unavailable");
  finishFirstRecovery();
  await settle();
  assert.match(status.textContent, /Reload unavailable/);
  assert.equal(recover.hidden, false);
  recoveryError = undefined;
  recover.listeners.click();
  await settle();
  assert.equal(edit.elements.title.value, "Updated elsewhere");
  assert.equal(edit.elements.description.value, "My draft");
  assert.equal(save.disabled, false);
  assert.equal(recover.hidden, true);
  assert.equal(document.activeElement, save);
  assert.match(status.textContent, /Review your edits/);
  assert.deepEqual(revisions, [1]);
  listUnavailable = true;
  const settings = control("project-settings-menu");
  settings.open = true;
  submit();
  await settle();
  assert.deepEqual(revisions, [1, 2]);
  assert.equal(control("project-description").textContent, "My draft");
  assert.equal(settings.open, true);
  assert.match(status.textContent, /^Project saved\. Refresh/);

  let finishSave;
  pendingSave = new Promise(resolve => { finishSave = resolve; });
  edit.elements.description.value = "Second save";
  submit();
  picker.value = "3";
  await picker.listeners.change();
  assert.equal(String(picker.value), "2", "the picker stays on the displayed project during a save");
  assert.equal(location.search, "?id=2");
  edit.elements.description.value = "Typed while saving";
  finishSave();
  await settle();
  assert.equal(control("project-description").textContent, "Second save");
  assert.equal(edit.elements.description.value, "Typed while saving");
  assert.equal(settings.open, true);
  submit();
  await settle();
  assert.deepEqual(revisions, [1, 2, 3, 4]);
  assert.equal(control("project-description").textContent, "Typed while saving");

  project = {...project, revision: 6};
  submit();
  await settle();
  assert.equal(recover.hidden, false);
  let finishRecovery;
  pendingRecovery = new Promise(resolve => { finishRecovery = resolve; });
  recover.listeners.click();
  location.search = "?id=3";
  window.listeners.popstate();
  await settle();
  assert.equal(edit.elements.title.value, "Other project");
  edit.elements.description.value = "Other project's draft";
  finishRecovery();
  await settle();
  assert.equal(edit.elements.title.value, "Other project");
  assert.equal(edit.elements.description.value, "Other project's draft");
  assert.doesNotMatch(status.textContent, /Review your edits/);

  const settingsSummary = control("project-settings-summary");
  settingsSummary.focus = () => { document.activeElement = settingsSummary; };
  for (const focusedField of [edit.elements.description, link.elements.experiment, control("project-picker")]) {
    project = {...project, access: "owner"};
    location.search = "?id=2";
    window.listeners.popstate();
    await settle();
    settings.open = true;
    assert.equal(link.hidden, false);
    project = {...project, revision: project.revision + 1, access: "read"};
    save.focus();
    submit();
    await settle();
    assert.equal(document.activeElement, recover);
    let finishReadOnlyRecovery;
    pendingRecovery = new Promise(resolve => { finishReadOnlyRecovery = resolve; });
    recover.listeners.click();
    document.activeElement = focusedField;
    finishReadOnlyRecovery();
    await settle();
    assert.equal(edit.hidden, true);
    assert.equal(link.hidden, true);
    assert.equal(settings.open, true);
    const expectedFocus = focusedField === control("project-picker") ? focusedField : settingsSummary;
    assert.ok(document.activeElement === expectedFocus, "focus should move only from a form that was hidden");
    assert.match(status.textContent, /read-only/);
    location.search = "?id=3";
    window.listeners.popstate();
    await settle();
  }

  edit.elements.description.value = "Saved before restoring history";
  let finishHistorySave;
  pendingSave = new Promise(resolve => { finishHistorySave = resolve; });
  submit();
  location.search = "?id=2&view=commits";
  window.listeners.popstate();
  location.search = "?id=2&view=branches";
  window.listeners.popstate();
  assert.match(control("project-title").textContent, /Other project/);
  finishHistorySave();
  await settle();
  assert.equal(String(picker.value), "2", "history navigation resumes once the save finishes");
  assert.equal(control("project-branch-panel").hidden, false, "the last history destination wins");
  assert.equal(location.search, "?id=2&view=branches");

  settings.open = true;
  edit.elements.description.value = "Draft kept after going Forward";
  let finishOtherProject;
  pendingOtherProject = new Promise(resolve => { finishOtherProject = resolve; });
  location.search = "?id=3";
  window.listeners.popstate();
  location.search = "?id=2&view=branches";
  window.listeners.popstate();
  finishOtherProject();
  await settle();
  assert.equal(String(picker.value), "2");
  assert.equal(edit.elements.description.value, "Draft kept after going Forward");
  assert.equal(settings.open, true);

  pendingOtherProject = new Promise(resolve => { finishOtherProject = resolve; });
  picker.value = "3";
  const selectingOtherProject = picker.listeners.change();
  location.search = "?id=2&view=commits";
  window.listeners.popstate();
  finishOtherProject();
  await selectingOtherProject;
  assert.equal(String(picker.value), "2");
  assert.equal(edit.elements.description.value, "Draft kept after going Forward");
  assert.equal(settings.open, true);
  assert.equal(control("project-history-panel").hidden, false);

  let failOtherProject;
  pendingOtherProject = new Promise((_, reject) => { failOtherProject = reject; });
  location.search = "?id=3";
  window.listeners.popstate();
  location.search = "?id=2&view=branches";
  window.listeners.popstate();
  failOtherProject(new Error("Other project lookup failed"));
  await settle();
  assert.doesNotMatch(status.textContent, /Other project lookup failed/);
  assert.equal(String(picker.value), "2");
  assert.equal(edit.elements.description.value, "Draft kept after going Forward");

  location.search = "?id=3";
  window.listeners.popstate();
  await settle();
  assert.match(status.textContent, /Other project lookup failed/);
});

test("project clone controls copy HTTP and SSH commands for the selected branch", async () => {
  const controls = new Map();
  const copied = [];
  const document = {getElementById: control, createElement: element, activeElement: null};
  function element() {
    return {
      elements: {title: {}, description: {}, project: {}, experiment: {}, kind: {}, resource_id: {}},
      classList: {toggle() {}},
      listeners: {},
      setAttribute() {},
      querySelector() { return element(); },
      addEventListener(type, listener) { this.listeners[type] = listener; },
      children: [],
      focus() { this.focused = true; document.activeElement = this; },
      select() { this.selected = true; },
      style: {},
      replaceChildren() { this.children = []; },
      append(child) { this.children.push(child); },
    };
  }
  function control(id) {
    if (!controls.has(id)) controls.set(id, element());
    return controls.get(id);
  }
  control("project-picker").elements.project = element();
  control("project-link").elements.experiment = element();
  const ssh = "ssh://paper-library@ssh.example:2222/git/projects/2.git";
  let project = {id: 2, title: "Research", access: "read", git_path: "/git/projects/2.git",
    git_ssh_url: ssh, default_branch: "main", branches: {main: "abc", "experiment/7": "def"}, experiments: []};
  const path = "docs/review notes.txt";
  const commit = "d".repeat(40);
  const location = {pathname: "/projects", search: "?id=2&branch=experiment/7&path=docs%2Freview+notes.txt",
    hash: "", origin: "https://library.example"};
  const history = {
    pushState(_, __, url) { location.search = new URL(url, location.origin).search; },
    replaceState(_, __, url) { location.search = new URL(url, location.origin).search; },
  };
  let pendingRepositoryResponse;
  let pathRemovedAtTip = false;
  const mergeRequests = [];
  const fetch = async (url, options) => {
    if (url === "/api/projects" && options?.method === "POST") {
      mergeRequests.push(JSON.parse(options.body));
      return {ok: true, json: async () => ({task_id: 21})};
    }
    const pending = pendingRepositoryResponse;
    pendingRepositoryResponse = undefined;
    if (pending) await pending;
    const responses = {"/api/account": {account: {id: 1}}, "/api/experiments": {experiments: []},
      "/api/git-tokens": {tokens: []}, "/api/projects": {projects: [project]},
      "/api/projects?id=2": {project},
      "/api/project-browser?id=2&branch=experiment%2F7&path=docs%2Freview+notes.txt&offset=0": {
        kind: "file", branch: "experiment/7", path, commit, head: commit, preview: "text", text: "Review evidence",
        history: [{id: commit, subject: "Review evidence", author: "Codex", date: "2026-11-30"}],
        previous_offset: null, next_offset: 30,
      },
      "/api/project-branches?id=2&base=main": {base: "main", branches: [
        {name: "main", tip: "abc", behind: 0, ahead: 0, common_ancestors: ["abc"]},
        {name: "experiment/7", tip: "def", behind: 0, ahead: 1, common_ancestors: ["abc"]},
      ]},
      "/api/project-branches?id=2&base=experiment%2F7": {base: "experiment/7", branches: [
        {name: "experiment/7", tip: "def", behind: 0, ahead: 0, common_ancestors: ["def"]},
        {name: "main", tip: "abc", behind: 1, ahead: 0, common_ancestors: ["abc"]},
      ]}};
    const pinnedFile = "/api/project-browser?id=2&branch=experiment%2F7&path=docs%2Freview+notes.txt&offset=0";
    if (url === pinnedFile.replace("experiment%2F7", "main")) {
      return {ok: true, json: async () => ({...responses[pinnedFile], branch: "main"})};
    }
    if (url === pinnedFile + `&commit=${commit}&blame=true`) {
      return {ok: true, json: async () => ({...responses[pinnedFile], blame: {truncated: true, groups: [
        {id: commit, start: 1, author: "Codex", date: "2026-11-30", subject: "Review evidence", lines: ["Review evidence"]},
      ]}})};
    }
    const pinnedPage = url === pinnedFile.replace("offset=0", "offset=30") + `&commit=${commit}`;
    const response = pinnedPage ? {...responses[pinnedFile], previous_offset: 0, next_offset: null}
      : url === pinnedFile + `&commit=${commit}` ? responses[pinnedFile] : responses[url];
    if (url === pinnedFile && pathRemovedAtTip) {
      return {ok: false, status: 404, json: async () => ({error: "Path unavailable"})};
    }
    if (url === pinnedFile.replace("docs%2Freview+notes.txt", "")) {
      return {ok: true, json: async () => ({...responses[pinnedFile], kind: "directory", path: "", entries: []})};
    }
    if (url === pinnedFile.replace("docs%2Freview+notes.txt", "docs") + `&commit=${commit}`) {
      const directory = {...responses[pinnedFile], kind: "directory", path: "docs",
        entries: [{name: "review notes.txt", kind: "file"}]};
      return {ok: true, json: async () => directory};
    }
    return {ok: Boolean(response), json: async () => response || {error: "Repository unavailable"}};
  };
  const clipboard = {writeText: async command => copied.push(command)};
  vm.runInNewContext(cloneSource + "\n" + source, {document,
    window: element(), fetch, history, location, URLSearchParams,
    navigator: {clipboard}});
  await new Promise(setImmediate);
  const permalink = control("project-latest-commit").children.find(child => child.textContent === "Permalink");
  assert.equal(permalink.href, `/projects?id=2&branch=experiment%2F7&path=docs%2Freview+notes.txt&commit=${commit}`);
  const raw = control("project-latest-commit").children.find(child => child.textContent === "Raw");
  assert.equal(raw.href, `/api/project-raw?id=2&branch=experiment%2F7&commit=${commit}&path=docs%2Freview+notes.txt`);
  const copyPermalink = control("project-latest-commit").children.find(child => child.textContent === "Copy permalink");
  await copyPermalink.listeners.click();
  assert.equal(copied.pop(), location.origin + permalink.href);
  assert.equal(control("project-permalink-status").textContent, "Permalink copied.");
  assert.equal(control("project-browser-status").textContent, `Viewing experiment/7 at ${commit.slice(0, 12)}`);
  const writeText = clipboard.writeText;
  clipboard.writeText = async () => { throw new Error("Clipboard unavailable"); };
  await copyPermalink.listeners.click();
  const fallback = control("project-latest-commit").children.find(child => child.readOnly);
  assert.equal(fallback.value, location.origin + permalink.href);
  assert.equal(fallback.hidden, false);
  assert.equal(fallback.focused, true);
  assert.equal(fallback.selected, true);
  assert.equal(control("project-permalink-status").textContent, "Copy the selected permalink.");
  await copyPermalink.listeners.click();
  assert.equal(control("project-latest-commit").children.filter(child => child.readOnly).length, 1);
  let rejectMovedCopy;
  clipboard.writeText = () => new Promise((_, reject) => { rejectMovedCopy = reject; });
  copyPermalink.focus();
  const movedCopy = copyPermalink.listeners.click();
  const codeView = control("project-code-view");
  codeView.focus();
  rejectMovedCopy(new Error("Clipboard unavailable after focus moved"));
  await movedCopy;
  assert.ok(document.activeElement === codeView, "focus stays on Code");
  assert.equal(fallback.hidden, false);
  assert.equal(control("project-permalink-status").textContent, "Copy the permalink from the URL field.");
  fallback.focus();
  clipboard.writeText = writeText;
  await copyPermalink.listeners.click();
  assert.equal(copied.pop(), location.origin + permalink.href);
  assert.ok(document.activeElement === copyPermalink, "focus returns to Copy permalink");
  assert.equal(fallback.hidden, true);
  let rejectEarlierCopy;
  clipboard.writeText = () => new Promise((_, reject) => { rejectEarlierCopy = reject; });
  const earlierCopy = copyPermalink.listeners.click();
  assert.equal(control("project-permalink-status").textContent, "",
    "a pending permalink copy clears the previous success message");
  clipboard.writeText = writeText;
  await copyPermalink.listeners.click();
  assert.equal(copied.pop(), location.origin + permalink.href);
  fallback.focused = false;
  rejectEarlierCopy(new Error("Earlier clipboard write failed"));
  await earlierCopy;
  assert.equal(fallback.hidden, true);
  assert.equal(fallback.focused, false);
  assert.equal(control("project-permalink-status").textContent, "Permalink copied.");
  assert.equal(control("project-browser-status").textContent, `Viewing experiment/7 at ${commit.slice(0, 12)}`);

  assert.equal(control("project-clone-url").value, location.origin + project.git_path);
  assert.equal(control("project-ssh-clone").hidden, false);
  assert.equal(control("project-ssh-clone-url").value, ssh);
  await control("project-copy-clone").listeners.click();
  await control("project-copy-ssh-clone").listeners.click();
  assert.deepEqual(copied, [
    'git clone --branch experiment/7 "https://library.example/git/projects/2.git"',
    `git clone --branch experiment/7 "${ssh}"`,
  ]);

  const cloneStatus = control("project-clone-status");
  let rejectHttpsCopy;
  clipboard.writeText = () => new Promise((_, reject) => { rejectHttpsCopy = reject; });
  const httpsCopy = control("project-copy-clone").listeners.click();
  assert.equal(cloneStatus.textContent, "");
  clipboard.writeText = writeText;
  await control("project-copy-ssh-clone").listeners.click();
  assert.match(cloneStatus.textContent, /^SSH clone command copied/);
  rejectHttpsCopy(new Error("Earlier HTTPS clipboard request failed"));
  await httpsCopy;
  assert.match(cloneStatus.textContent, /^SSH clone command copied/);

  let resolveSshCopy;
  clipboard.writeText = () => new Promise(resolve => { resolveSshCopy = resolve; });
  const sshCopy = control("project-copy-ssh-clone").listeners.click();
  assert.equal(cloneStatus.textContent, "");
  clipboard.writeText = async () => { throw new Error("HTTPS clipboard request failed"); };
  await control("project-copy-clone").listeners.click();
  const httpsCommand = 'git clone --branch experiment/7 "https://library.example/git/projects/2.git"';
  assert.equal(cloneStatus.textContent, httpsCommand);
  resolveSshCopy();
  await sshCopy;
  assert.equal(cloneStatus.textContent, httpsCommand);

  let rejectOtherBranchCopy;
  const projectStatus = control("project-status");
  projectStatus.textContent = "Project saved.";
  clipboard.writeText = () => new Promise((_, reject) => { rejectOtherBranchCopy = reject; });
  const otherBranchCopy = control("project-copy-clone").listeners.click();
  const selectedBranch = control("project-browser-branch");
  selectedBranch.value = "main";
  await selectedBranch.listeners.change();
  assert.equal(cloneStatus.textContent, "");
  assert.equal(projectStatus.textContent, "Project saved.");
  rejectOtherBranchCopy(new Error("Clipboard request failed after changing branches"));
  await otherBranchCopy;
  assert.equal(cloneStatus.textContent, "");
  selectedBranch.value = "experiment/7";
  await selectedBranch.listeners.change();

  let rejectReturnedBranchCopy;
  clipboard.writeText = () => new Promise((_, reject) => { rejectReturnedBranchCopy = reject; });
  const returnedBranchCopy = control("project-copy-clone").listeners.click();
  selectedBranch.value = "main";
  await selectedBranch.listeners.change();
  selectedBranch.value = "experiment/7";
  await selectedBranch.listeners.change();
  rejectReturnedBranchCopy(new Error("Clipboard request failed after returning to the branch"));
  await returnedBranchCopy;
  assert.equal(cloneStatus.textContent, "");
  clipboard.writeText = writeText;

  let rejectCopy;
  clipboard.writeText = () => new Promise((_, reject) => { rejectCopy = reject; });
  const pendingCopy = copyPermalink.listeners.click();
  control("project-branches-view").listeners.click();
  await new Promise(setImmediate);
  fallback.focused = false;
  rejectCopy(new Error("Clipboard unavailable after navigation"));
  await pendingCopy;
  assert.equal(fallback.focused, false);
  assert.equal(control("project-browser-status").textContent, "");
  assert.equal(control("project-permalink-status").textContent, "");
  clipboard.writeText = writeText;
  const branchContext = new URLSearchParams(location.search);
  assert.equal(branchContext.get("view"), "branches");
  assert.equal(branchContext.get("branch"), "experiment/7");
  assert.equal(branchContext.get("path"), path);
  assert.equal(branchContext.get("commit"), null);
  assert.equal(control("project-file-view").hidden, true);
  assert.equal(control("project-branch-table").hidden, false);
  const rows = control("project-branches");
  assert.equal(rows.children[1].children[2].children[0].textContent, "Contains main");

  control("project-branch-base").value = "experiment/7";
  await control("project-branch-base").listeners.change();
  assert.equal(new URLSearchParams(location.search).get("base"), "experiment/7");
  assert.equal(new URLSearchParams(location.search).get("path"), path);
  assert.equal(rows.children[1].children[2].children[0].textContent, "Included in experiment/7");
  const experimentActions = rows.children[0].children[3].children[0].children;
  const mainActions = rows.children[1].children[3].children[0].children;
  assert.equal(experimentActions[0].href, "/projects?id=2&branch=experiment%2F7");
  assert.equal(experimentActions[1].href, "/projects?id=2&branch=experiment%2F7&view=commits");
  assert.equal(mainActions[0].href, "/projects?id=2&branch=main");
  experimentActions[1].listeners.click({
    ctrlKey: true, preventDefault() { assert.fail("Modified clicks should use native navigation"); },
  });
  assert.equal(new URLSearchParams(location.search).get("view"), "branches");
  await mainActions.find(action => action.textContent === "Copy clone").listeners.click();
  assert.match(cloneStatus.textContent, /^Clone command copied/);
  let rejectRowCopy;
  clipboard.writeText = () => new Promise((_, reject) => { rejectRowCopy = reject; });
  const pendingRowCopy = mainActions.find(action => action.textContent === "Copy clone").listeners.click();
  assert.equal(cloneStatus.textContent, "");
  experimentActions[1].listeners.click({preventDefault() {}});
  assert.equal(location.search, "?id=2&branch=experiment%2F7&view=commits");
  assert.equal(control("project-branch-panel").hidden, true);
  assert.equal(control("project-history-view").focused, true);
  rejectRowCopy(new Error("Clipboard request failed after leaving Branches"));
  await pendingRowCopy;
  assert.equal(cloneStatus.textContent, "");
  clipboard.writeText = writeText;

  await control("project-branches-view").listeners.click();
  rows.children[0].children[3].children[0].children[0].listeners.click({preventDefault() {}});
  assert.equal(control("project-code-view").focused, true);
  await new Promise(setImmediate);

  project = {...project, default_branch: "experiment/7", git_ssh_url: undefined};
  location.search = "?id=2&path=docs%2Freview+notes.txt";
  control("project-latest-commit").replaceChildren();
  await control("project-refresh").listeners.click();
  await new Promise(setImmediate);
  assert.equal(control("project-ssh-clone").hidden, true);
  assert.equal(control("project-ssh-unavailable").hidden, false);
  assert.equal(control("project-ssh-clone-url").value, "");
  const defaultPermalink = control("project-latest-commit").children.find(child => child.textContent === "Permalink");
  assert.equal(defaultPermalink.href, permalink.href);
  const copyDefaultPermalink = control("project-latest-commit").children.find(child => child.textContent === "Copy permalink");
  await copyDefaultPermalink.listeners.click();
  assert.equal(copied.pop(), location.origin + permalink.href);

  const tip = control("project-tip");
  assert.equal(tip.hidden, true);
  defaultPermalink.listeners.click({preventDefault() {}});
  await new Promise(setImmediate);
  assert.equal(tip.hidden, false);
  assert.equal(new URLSearchParams(location.search).get("commit"), commit);
  await control("project-branches-view").listeners.click();
  control("project-branch-base").value = "experiment/7";
  await control("project-branch-base").listeners.change();
  const pinnedBranchContext = new URLSearchParams(location.search);
  assert.equal(pinnedBranchContext.get("branch"), "experiment/7");
  assert.equal(pinnedBranchContext.get("path"), path);
  assert.equal(pinnedBranchContext.get("commit"), commit);
  await control("project-code-view").listeners.click();
  assert.equal(new URLSearchParams(location.search).get("path"), path);
  assert.equal(new URLSearchParams(location.search).get("commit"), commit);
  const blameLink = control("project-latest-commit").children.findLast(child => child.textContent === "Blame");
  await blameLink.listeners.click({preventDefault() {}});
  await new Promise(setImmediate);
  assert.equal(new URLSearchParams(location.search).get("view"), "blame");
  assert.equal(new URLSearchParams(location.search).get("commit"), commit);
  const blamePreview = control("project-preview");
  assert.equal(blamePreview.children[0].children[0].href,
    `/projects?id=2&branch=experiment%2F7&commit=${commit}&view=diff`);
  assert.equal(blamePreview.children[1].textContent, "1  Review evidence");
  assert.match(blamePreview.children[2].textContent, /omitted/);
  await control("project-code-view").listeners.click();
  const commitsLink = control("project-latest-commit").children.findLast(child => child.textContent === "History");
  const commitsUrl = new URL(commitsLink.href, location.origin);
  assert.equal(commitsUrl.searchParams.get("branch"), "experiment/7");
  assert.equal(commitsUrl.searchParams.get("commit"), commit);
  const historyControl = control("project-history-view");
  historyControl.focused = false;
  commitsLink.listeners.click({
    metaKey: true, preventDefault() { assert.fail("Modified clicks should use native navigation"); },
  });
  assert.equal(new URLSearchParams(location.search).get("view"), null);
  assert.equal(historyControl.focused, false);
  commitsLink.listeners.click({preventDefault() {}});
  await new Promise(setImmediate);
  assert.equal(historyControl.focused, true);
  assert.equal(new URLSearchParams(location.search).get("commit"), commit);
  assert.equal(new URLSearchParams(location.search).get("view"), "commits");
  const historyPanel = control("project-history-panel");
  const nextPage = control("project-history-next").listeners.click();
  assert.equal(historyPanel.focused, true);
  assert.equal(control("project-history-next").disabled, true);
  await nextPage;
  assert.equal(control("project-history-next").disabled, true);
  assert.equal(control("project-history-previous").disabled, false);
  assert.equal(new URLSearchParams(location.search).get("offset"), "30");
  assert.equal(new URLSearchParams(location.search).get("commit"), commit);
  historyPanel.focused = false;
  await control("project-history-previous").listeners.click();
  assert.equal(historyPanel.focused, true);
  await control("project-code-view").listeners.click();
  assert.equal(new URLSearchParams(location.search).get("view"), null);
  assert.equal(new URLSearchParams(location.search).get("commit"), commit);
  let finishRepositoryRequest;
  pendingRepositoryResponse = new Promise(resolve => { finishRepositoryRequest = resolve; });
  const loadingHistory = control("project-history-view").listeners.click();
  const loadingCode = control("project-code-view").listeners.click();
  finishRepositoryRequest();
  await Promise.all([loadingHistory, loadingCode]);
  const codeUrl = new URLSearchParams(location.search);
  assert.equal(codeUrl.get("view"), null);
  assert.equal(codeUrl.get("path"), path);
  assert.equal(codeUrl.get("commit"), commit);
  assert.equal(tip.hidden, false);
  const tipCodeControl = control("project-code-view");
  tipCodeControl.focused = false;
  const tipNavigation = tip.listeners.click();
  assert.equal(tipCodeControl.focused, true);
  await tipNavigation;
  assert.equal(new URLSearchParams(location.search).has("commit"), false);
  assert.equal(new URLSearchParams(location.search).get("path"), path);
  assert.equal(tip.hidden, true);

  defaultPermalink.listeners.click({preventDefault() {}});
  await new Promise(setImmediate);
  pathRemovedAtTip = true;
  await tip.listeners.click();
  assert.equal(new URLSearchParams(location.search).has("commit"), false);
  assert.equal(new URLSearchParams(location.search).has("path"), false);
  assert.equal(control("project-file-table").hidden, false);

  const permalinkCodeControl = control("project-code-view");
  permalinkCodeControl.focused = false;
  const beforePermalink = location.search;
  defaultPermalink.listeners.click({
    metaKey: true, preventDefault() { assert.fail("Modified clicks should use native navigation"); },
  });
  assert.equal(location.search, beforePermalink);
  assert.equal(permalinkCodeControl.focused, false);
  await defaultPermalink.listeners.click({preventDefault() {}});
  assert.equal(permalinkCodeControl.focused, true);
  await new Promise(setImmediate);
  await control("project-history-view").listeners.click();
  const historyActions = control("project-history").children[0].children;
  const changes = historyActions.find(child => child.textContent === "Changes");
  assert.equal(new URL(changes.href, location.origin).searchParams.get("view"), "diff");
  const commitLink = historyActions.find(child => child.textContent === "Browse files");
  const codeControl = control("project-code-view");
  codeControl.focused = false;
  commitLink.listeners.click({
    ctrlKey: true, preventDefault() { assert.fail("Modified clicks should use native navigation"); },
  });
  assert.equal(new URLSearchParams(location.search).get("view"), "commits");
  assert.equal(codeControl.focused, false);
  commitLink.listeners.click({preventDefault() {}});
  assert.equal(new URLSearchParams(location.search).get("view"), null);
  assert.equal(new URLSearchParams(location.search).get("commit"), commit);
  assert.equal(codeControl.focused, true);

  await new Promise(setImmediate);
  defaultPermalink.listeners.click({preventDefault() {}});
  await new Promise(setImmediate);
  const directoryLink = control("project-path").children.find(child => child.textContent === "docs");
  codeControl.focused = false;
  directoryLink.listeners.click({
    ctrlKey: true, preventDefault() { assert.fail("Modified clicks should use native navigation"); },
  });
  assert.equal(codeControl.focused, false);
  assert.equal(new URLSearchParams(location.search).get("path"), path);
  directoryLink.listeners.click({preventDefault() {}});
  assert.equal(codeControl.focused, true);
  assert.equal(new URLSearchParams(location.search).get("path"), "docs");
  await new Promise(setImmediate);
  const download = control("project-latest-commit").children.find(child => child.textContent === "Download source");
  assert.equal(download.href, `/api/project-archive?id=2&branch=experiment%2F7&commit=${commit}`);
  const fileLink = control("project-files").children[1].children[0].children[0];
  codeControl.focused = false;
  fileLink.listeners.click({preventDefault() {}});
  assert.equal(codeControl.focused, true);
  const fileUrl = new URLSearchParams(location.search);
  assert.equal(fileUrl.get("path"), path);
  assert.equal(fileUrl.get("branch"), "experiment/7");
  assert.equal(fileUrl.get("commit"), commit);

  const branchControl = control("project-browser-branch");
  branchControl.value = "main";
  await branchControl.listeners.change();
  const switchedBranch = new URLSearchParams(location.search);
  assert.equal(switchedBranch.get("branch"), "main");
  assert.equal(switchedBranch.get("path"), path);
  assert.equal(switchedBranch.get("commit"), null);
  assert.match(control("project-browser-status").textContent, /^Viewing main at /);
  assert.equal(control("project-preview").hidden, false);

  branchControl.value = "experiment/7";
  await branchControl.listeners.change();
  const fallbackBranch = new URLSearchParams(location.search);
  assert.equal(fallbackBranch.get("path"), null);
  assert.equal(fallbackBranch.get("commit"), null);
  assert.match(control("project-browser-status").textContent, /^Viewing experiment\/7 at /);
  assert.equal(control("project-file-table").hidden, false);

  const mergePanel = control("project-merge-panel");
  assert.equal(mergePanel.hidden, true);
  const mergeForm = control("project-merge");
  mergeForm.dataset = {};
  const sourceBranch = element(), targetBranch = element();
  const username = element(), comment = element();
  Object.assign(mergeForm.elements, {source_branch: sourceBranch, target_branch: targetBranch, username, comment});
  project = {...project, access: "write", git_revision: 9};
  await control("project-refresh").listeners.click();
  await new Promise(setImmediate);
  assert.equal(mergePanel.hidden, false);
  assert.deepEqual(sourceBranch.children.map(option => option.value), ["", "experiment/7", "main"]);
  assert.equal(targetBranch.value, "experiment/7");
  sourceBranch.value = "main";
  username.value = " codex ";
  comment.value = "Preserve pinned links.";
  mergeForm.listeners.submit({preventDefault() {}, currentTarget: mergeForm});
  await new Promise(setImmediate);
  assert.deepEqual(mergeRequests, [{action: "request_merge", id: 2, git_revision: 9,
    source_branch: "main", target_branch: "experiment/7", username: "codex", comment: "Preserve pinned links."}]);
  assert.equal(control("project-merge-status").children[1].href, "/tasks");
  assert.equal(comment.value, "");
});

test("diff previews render keyboard-operable disclosures and literal patch text", () => {
  function add(parent, tag, text, style) {
    const child = {tag, text, style, children: []};
    parent.children.push(child);
    return child;
  }
  const panel = {children: []};
  const render = source.slice(source.indexOf("function renderDiff"), source.indexOf("async function loadBranches"));
  vm.runInNewContext(render + "\nrenderDiff(panel, diff);", {add, panel, diff: {
    truncated: true, files: [{path: "changed.txt", status: "modified", added: 1, deleted: 1,
      patch: "+<script>\n-old"}],
  }});
  const details = panel.children[1];
  assert.equal(details.tag, "details");
  assert.equal(details.children[0].tag, "summary");
  assert.equal(details.children[1].children[0].text, "+<script>\n");
  assert.equal(details.children[1].children[0].style, "project-diff-add");
});

test("README targets resolve against the displayed directory and pinned commit", () => {
  const render = source.slice(source.indexOf("function repositoryMarkdownTarget"), source.indexOf("function renderReadme"));
  const context = {URL, URLSearchParams, current: {id: 2},
    browserUrl: fields => `/projects?${new URLSearchParams(fields)}`};
  vm.runInNewContext(render, context);
  const view = {path: "docs/guide", branch: "topic", commit: "abcd"};
  assert.equal(context.repositoryMarkdownTarget(view, "../intro.md#start", false),
    "/projects?path=docs%2Fintro.md&commit=abcd&branch=topic&view=files#start");
  assert.equal(context.repositoryMarkdownTarget(view, "images/overview.png", true),
    "/api/project-image?id=2&branch=topic&commit=abcd&path=docs%2Fguide%2Fimages%2Foverview.png");
  assert.equal(context.repositoryMarkdownTarget(view, "https://example.org/image.png", true), null);
});

test("repository line links focus and scroll the exact source line", () => {
  const render = source.slice(source.indexOf("function renderLinePreview"), source.indexOf('element("project-search")'));
  const preview = {children: [], replaceChildren() { this.children = []; }};
  let focused, scrolled;
  function add(parent, tag, text) {
    const child = {tag, text, children: [], append(value) { this.children.push(value); },
      focus() { focused = this; }, scrollIntoView() { scrolled = this; }};
    parent.children.push(child);
    return child;
  }
  const context = {add};
  vm.runInNewContext(render, context);
  assert.equal(context.renderLinePreview(preview, "one\n<script>\nthree", "#L2"), true);
  const marker = preview.children[0].children[1];
  assert.equal(marker.id, "L2");
  assert.equal(marker.text, "<script>");
  assert.equal(focused, marker);
  assert.equal(scrolled, marker);
});

test("issue references link only visible IDs and treat the commit message as text", () => {
  const start = source.indexOf("function appendIssueReferences");
  const end = source.indexOf("function renderBrowser", start);
  const row = {children: [], append(value) { this.children.push(value); }};
  function add(parent, tag, text) {
    const element = {tag, text};
    parent.append(element);
    return element;
  }
  const context = {add, URLSearchParams};
  vm.runInNewContext(source.slice(start, end), context);
  context.appendIssueReferences(row, "<script> #12, issue 12, #30", ["12"], 2);
  assert.deepEqual(row.children, ["<script> ",
    {tag: "a", text: "#12", href: "/project-issues?project_id=2&id=12"}, ", ",
    {tag: "a", text: "issue 12", href: "/project-issues?project_id=2&id=12"}, ", #30"]);
});

test("issue detail distinguishes unavailable commit references from an empty scan", async () => {
  const source = readFileSync(new URL("../paper_app/web/project-issues.js", import.meta.url), "utf8");
  for (const [unavailable, message] of [
    [true, "Commit references are unavailable right now"],
    [undefined, "No references found in recent default-branch commits."],
  ]) {
    const elements = new Map();
    const element = () => ({
      children: [],
      append(child) { this.children.push(child); },
      addEventListener() {},
    });
    const document = {
      createElement: element,
      getElementById(id) {
        if (!elements.has(id)) elements.set(id, element());
        return elements.get(id);
      },
    };
    const api = async route => route === "account" ? {account: {id: 1}} : {
      project_title: "Research",
      issue: {id: 2, title: "Keep issue visible", body: "Track progress."},
      comments: [{body: "Still readable."}],
      commits: [],
      commits_unavailable: unavailable,
    };
    await vm.runInNewContext(source, {
      api, document, location: {search: "?project_id=1&id=2"}, URLSearchParams,
      formatTimestamp: () => "",
    });
    assert.equal(elements.get("issue-status").textContent, undefined);
    assert.equal(elements.get("issue-body").textContent, "Track progress.");
    assert.equal(elements.get("issue-commits").children[0].textContent, message);
    assert.equal(elements.get("issue-list").children[0].children[1].textContent, "Still readable.");
  }
});
