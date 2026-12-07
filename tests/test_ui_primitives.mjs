import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../paper_app/web/api.js', import.meta.url), 'utf8');

function node(tag) {
  const attributes = {};
  return {
    tagName: tag.toUpperCase(), children: [], dataset: {}, listeners: {}, hidden: false, tabIndex: 0,
    append(child) { this.children.push(child); },
    setAttribute(name, value) { attributes[name] = String(value); },
    getAttribute(name) { return attributes[name] ?? null; },
    addEventListener(type, listener) { this.listeners[type] = listener; },
    focus() { focused = this; },
  };
}
let focused;

function context(hash = '') {
  const panels = new Map();
  const replaced = [];
  const sandbox = {
    document: {createElement: node, getElementById: id => panels.get(id)},
    location: {hash},
    history: {replaceState: (_, __, url) => replaced.push(url)},
    Intl, Date, fetch: () => { throw new Error('unused'); },
  };
  vm.runInNewContext(source, sandbox);
  const tabs = ['one', 'two', 'three'].map(name => {
    const tab = node('button');
    tab.setAttribute('role', 'tab');
    tab.setAttribute('aria-controls', `panel-${name}`);
    panels.set(`panel-${name}`, node('div'));
    return tab;
  });
  tabs[0].setAttribute('aria-selected', 'true');
  const root = {querySelectorAll: () => tabs};
  return {sandbox, tabs, panels, replaced, root};
}

const selected = tabs => tabs.map(tab => tab.getAttribute('aria-selected'));

test('tabs select from the URL hash and keep one panel visible', () => {
  const ui = context('#panel-two');
  ui.sandbox.setupTabs(ui.root);
  assert.deepEqual(selected(ui.tabs), ['false', 'true', 'false']);
  assert.deepEqual([...ui.panels.values()].map(panel => panel.hidden), [true, false, true]);
  assert.deepEqual(ui.replaced, []);
});

test('arrow keys wrap, move focus and record the tab in the hash', () => {
  const ui = context();
  const picks = [];
  ui.sandbox.setupTabs(ui.root, tab => picks.push(tab.getAttribute('aria-controls')));
  ui.tabs[0].listeners.keydown({key: 'ArrowLeft', preventDefault() {}});
  assert.deepEqual(selected(ui.tabs), ['false', 'false', 'true']);
  assert.equal(focused, ui.tabs[2]);
  assert.deepEqual(ui.replaced, ['#panel-three']);
  ui.tabs[2].listeners.click();
  assert.equal(ui.tabs[2].tabIndex, 0);
  assert.equal(ui.tabs[0].tabIndex, -1);
  assert.deepEqual(picks, ['panel-one', 'panel-three', 'panel-three']);
});

test('status chips map statuses to tones and leave unknown labels neutral', () => {
  const {sandbox} = context();
  const parent = node('p');
  assert.equal(sandbox.addChip(parent, 'In progress').dataset.tone, 'warning');
  assert.equal(sandbox.addChip(parent, 'Done', 'completed').dataset.tone, 'success');
  assert.equal(sandbox.addChip(parent, 'research').dataset.tone, undefined);
  assert.equal(parent.children.length, 3);
});

test('empty states in lists use a list item and wire the action', () => {
  const {sandbox} = context();
  const list = node('ul');
  let clicked = false;
  const box = sandbox.addEmptyState(list, 'Nothing here.', {label: 'Add', onClick: () => { clicked = true; }});
  assert.equal(box.tagName, 'LI');
  assert.equal(box.children[0].textContent, 'Nothing here.');
  box.children[1].listeners.click();
  assert.equal(clicked, true);
  const link = sandbox.addEmptyState(node('div'), 'None.', {label: 'Open', href: '/x'}).children[1];
  assert.equal(link.href, '/x');
});

test('collectPages finds an active goal past a page of terminal history', async () => {
  const {sandbox} = context();
  const pages = {
    null: {items: Array.from({length: 50}, (_, index) => ({id: 60 - index, status: 'completed'})), next: 11},
    11: {items: [{id: 10, status: 'assigned'}], next: null},
  };
  const cursors = [];
  const result = await sandbox.collectPages(async cursor => { cursors.push(cursor); return pages[cursor]; },
    goal => goal.status !== 'completed', 5);
  assert.deepEqual(cursors, [null, 11]);
  assert.deepEqual(Array.from(result.items, goal => goal.id), [10]);
  assert.equal(result.complete, true);
});

test('collectPages stops once enough items match', async () => {
  const {sandbox} = context();
  let calls = 0;
  const result = await sandbox.collectPages(async () => {
    calls++;
    return {items: [{id: 1}, {id: 2}, {id: 3}], next: 'more'};
  }, () => true, 2);
  assert.equal(calls, 1);
  assert.deepEqual(Array.from(result.items, item => item.id), [1, 2]);
  assert.equal(result.complete, false);
});

test('collectPages reports a capped scan with no matches as incomplete', async () => {
  const {sandbox} = context();
  let calls = 0;
  const result = await sandbox.collectPages(async () => {
    calls++;
    return {items: [{id: calls, status: 'completed'}], next: calls + 1};
  }, goal => goal.status !== 'completed', 5, 3);
  assert.equal(calls, 3);
  assert.equal(result.items.length, 0);
  assert.equal(result.complete, false);
});

test('goalTitle falls back for masked goals without breaking other rows', () => {
  const {sandbox} = context();
  const goals = [
    {id: 3, status: 'assigned', objective: 'Build a robot hand\nDetails follow'},
    {id: 2, status: 'assigned', source_unavailable: true},
    {id: 1, status: 'in_progress', objective: 'x'.repeat(300)},
  ];
  const titles = goals.map(goal => sandbox.goalTitle(goal));
  assert.deepEqual(titles.slice(0, 2), ['#3 Build a robot hand', 'Goal #2 · Source unavailable']);
  assert.equal(titles[2], `#1 ${'x'.repeat(140)}`);
});

test('chips wrap long labels and darken tone text for contrast', () => {
  const css = readFileSync(new URL('../paper_app/web/style.css', import.meta.url), 'utf8');
  const chip = css.match(/\n\.chip \{([^}]*)\}/)[1];
  assert.doesNotMatch(chip, /white-space:\s*nowrap/);
  assert.match(chip, /overflow-wrap:\s*anywhere/);
  assert.match(chip, /max-width:\s*100%/);
  assert.match(chip, /color:\s*color-mix\(in srgb, var\(--chip\) 75%, var\(--ink\)\)/);
});
