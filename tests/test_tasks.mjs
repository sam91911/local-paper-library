import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../paper_app/web/tasks.js', import.meta.url), 'utf8');
const task = {id: 7, revision: 1, title: 'Check sources', status: 'open', can_manage: true};
const current = {...task, revision: 2, title: 'Sources checked', status: 'closed'};

function element() {
  return {
    children: [],
    listeners: {},
    addEventListener(type, listener) { this.listeners[type] = listener; },
    append(child) { this.children.push(child); },
    replaceChildren() { this.children = []; },
    setAttribute() {},
    focus() {},
  };
}

async function editor(api) {
  const controls = new Map();
  const getElementById = id => {
    if (!controls.has(id)) controls.set(id, element());
    return controls.get(id);
  };
  const form = getElementById('task-editor');
  const save = element();
  const filter = getElementById('task-filter');
  const list = getElementById('task-list');
  filter.value = '';
  getElementById('task-search').value = '';
  form.elements = Object.fromEntries(
    ['title', 'description', 'assignee', 'due_on', 'issue_url', 'status', 'tags'].map(name => [name, {...element(), value: ''}]),
  );
  form.querySelector = () => save;
  form.reset = () => {
    for (const field of Object.values(form.elements)) field.value = '';
  };
  vm.runInNewContext(source, {document: {getElementById, createElement: element}, api,
    URLSearchParams, location: {search: ''}});
  await new Promise(setImmediate);
  const editListedTask = () => list.children[0].children[0].children[1].listeners.click();
  editListedTask();
  form.elements.description.value = 'Keep my draft';
  return {
    form, save, filter, list, editListedTask,
    search: getElementById('task-search'),
    tag: getElementById('task-tag'),
    status: getElementById('task-status'),
    submit: () => form.listeners.submit({preventDefault() {}}),
  };
}

test('a revision conflict preserves the draft and requires reopening the current task', async () => {
  const revisions = [];
  const ui = await editor(async (route, data) => {
    if (route === 'account') return {account: {id: 1}};
    if (!data) return {tasks: [revisions.length ? current : task]};
    revisions.push(data.revision);
    if (data.revision === 1) throw Object.assign(new Error('Conflict'), {status: 409});
  });

  await ui.submit();
  assert.equal(ui.form.hidden, false);
  assert.equal(ui.form.elements.description.value, 'Keep my draft');
  assert.equal(ui.save.disabled, true);
  assert.match(ui.status.textContent, /different filter/);
  assert.equal(ui.list.children[0].textContent, 'No tasks match this view.');
  await ui.submit();
  assert.deepEqual(revisions, [1]);

  ui.filter.value = 'closed';
  ui.filter.listeners.change();
  ui.editListedTask();
  assert.equal(ui.form.elements.title.value, current.title);
  assert.equal(ui.save.disabled, false);
  await ui.submit();
  assert.deepEqual(revisions, [1, 2]);
});

test('a successful save reports success when refreshing the task list fails', async () => {
  let saved = false;
  const ui = await editor(async (route, data) => {
    if (route === 'account') return {account: {id: 1}};
    if (data) {
      saved = true;
      return;
    }
    if (saved) throw new Error('List unavailable');
    return {tasks: [task]};
  });

  await ui.submit();
  assert.equal(saved, true);
  assert.equal(ui.form.hidden, true);
  assert.equal(ui.save.disabled, false);
  assert.equal(ui.status.textContent, 'Task saved. Reload the page to refresh the task list.');
});


test('search and normalized tag filters combine across task fields', async () => {
  const tagged = {...task, tags: ['Straße'], tag_keys: ['strasse'], description: 'Read the source'};
  const second = {...task, id: 8, tags: ['STRASSE'], tag_keys: ['strasse'], description: 'Inspect other evidence'};
  const ui = await editor(async route => route === 'account' ? {account: {id: 1}} : {tasks: [tagged, second]});
  ui.tag.value = 'strasse';
  ui.tag.listeners.change();
  assert.equal(ui.list.children.length, 2);
  ui.search.value = 'read the source';
  ui.search.listeners.input();
  assert.match(ui.list.children[0].children[0].children[0].textContent, /^#7 /);
  assert.equal(ui.list.children.length, 1);
  ui.search.value = '#8';
  ui.search.listeners.input();
  assert.match(ui.list.children[0].children[0].children[0].textContent, /^#8 /);
  assert.equal(ui.list.children.length, 1);
});
