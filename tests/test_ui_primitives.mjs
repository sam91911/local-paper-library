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
