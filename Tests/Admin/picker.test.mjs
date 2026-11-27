import assert from 'node:assert/strict';
import test from 'node:test';
import { Element, load, tick } from './fixture.mjs';

Object.defineProperty(Element.prototype, 'dataset', {
  set() {},
  get() { return { pick: this.attrs['data-pick'], tab: this.attrs['data-tab'], suggest: this.attrs['data-suggest'] }; },
});
Element.prototype.setAttribute = function (name, value) { this.attrs[name] = value; };
Element.prototype.focus = function () {};
const querySelectorAll = Element.prototype.querySelectorAll;
Element.prototype.querySelectorAll = function (selector) {
  return querySelectorAll.call(this, selector.startsWith('#') ? `[id="${selector.slice(1)}"]` : selector);
};

const item = (refID, kind = 'movie', title = `Title ${refID}`) => ({ kind, refID, title, subtitle: '' });
const page = (results, total = results.length) => ({ results, total });

function setup(search) {
  const modal = new Element('div', { hidden: '' });
  const backdrop = new Element('div', { hidden: '' });
  modal.classList = { toggle() {} };
  const listeners = {};
  const document = { getElementById: id => id === 'modal' ? modal : backdrop, addEventListener: (key, listener) => { listeners[key] = listener; } };
  const { openPicker, openModal } = load(['picker.js'], { document, api: { search }, clearTimeout, setTimeout },
    '({ openPicker, openModal })');
  const find = id => modal.querySelector(`[id="${id}"]`);
  return { modal, find, openPicker, openModal, document, listeners };
}

test('Tab and Shift+Tab wrap in the picker and Escape restores its opener', async () => {
  const { modal, find, openPicker, document, listeners } = setup(async () => page([]));
  const connect = node => {
    node.focus = () => { document.activeElement = node; };
    node.getClientRects = () => [1];
    node.isConnected = true;
    node.tabIndex = 0;
    node.matches = () => false;
    return node;
  };
  const opener = connect(new Element('button'));
  opener.focus();
  openPicker({ owner: { entries: [] }, tabs: [['movie', 'Movies']], onChange() {} });
  const first = connect(find('picker-cancel')), last = connect(find('picker-search'));
  const singleSelect = modal.querySelectorAll.bind(modal);
  modal.querySelectorAll = selector => selector.includes(',') ? [first, last] : singleSelect(selector);
  let prevented = 0;
  const key = (value, shiftKey = false) => listeners.keydown({
    key: value, shiftKey, preventDefault() { prevented++; }, stopPropagation() {},
  });
  first.focus();
  key('Tab', true);
  assert.equal(document.activeElement, last);
  key('Tab');
  assert.equal(document.activeElement, first);
  key('Escape');
  assert.equal(modal.hidden, true);
  assert.equal(prevented, 3);
  await tick();
  assert.equal(document.activeElement, opener);
});

test('picker counts and pages results, then adds selected items from multiple pages once', async () => {
  const calls = [];
  const items = Array.from({ length: 63 }, (_, i) => item(i + 1));
  const owner = { entries: [items[0]] };
  const { find, modal, openPicker } = setup(async ({ kind, q, limit, offset }) => {
    calls.push([kind, q, offset, limit]);
    return page(items.slice(offset, offset + limit), items.length);
  });
  let changes = 0;
  openPicker({ owner, tabs: [['movie', 'Movies']], onChange: () => { changes++; } });
  await tick();
  assert.match(find('picker-count').textContent, /Showing 1–60 of 63 · 60 per page/);
  assert.equal(modal.querySelector('[data-pick="movie:1"]'), null);
  const firstPick = modal.querySelector('[data-pick="movie:2"]');
  firstPick.checked = true;
  await firstPick.fire('change');
  await find('picker-next').fire('click');
  await tick();
  assert.match(find('picker-count').textContent, /Showing 61–63 of 63/);
  assert.equal(find('picker-next').disabled, true);
  await find('picker-all').fire('click');
  assert.equal(find('picker-status').textContent, '4 selected');
  assert.equal(owner.entries.length, 1);
  await find('picker-prev').fire('click');
  await tick();
  assert.equal(modal.querySelector('[data-pick="movie:2"]').checked, true);
  await find('picker-confirm').fire('click');
  assert.deepEqual(owner.entries.map(value => value.refID), [1, 2, 61, 62, 63]);
  assert.equal(changes, 1);
  assert.equal(modal.hidden, true);
  assert.deepEqual(calls, [['movie', '', 0, 60], ['movie', '', 60, 60], ['movie', '', 0, 60]]);
});

test('Programmed source picker stages one choice until confirmation', async () => {
  const owner = { entries: [] };
  const { find, modal, openPicker } = setup(async () => page([item(1), item(2)]));
  let changes = 0;
  openPicker({ owner, tabs: [['movie', 'Movies']], single: true, onChange: () => { changes++; } });
  await tick();
  assert.equal(find('picker-all'), null);
  const [a, b] = modal.querySelectorAll('[data-pick]');
  assert.equal(a.attrs.type, 'radio');
  a.checked = true;
  await a.fire('change');
  b.checked = true;
  await b.fire('change');
  assert.equal(a.checked, false);
  assert.equal(changes, 0);
  await find('picker-confirm').fire('click');
  assert.deepEqual(owner.entries.map(value => value.refID), [2]);
  assert.equal(changes, 1);
});

test('picker ignores searches invalidated by a query, tab, closed picker or replacement modal', async () => {
  const pending = [];
  const { find, modal, openPicker, openModal } = setup(({ kind, q }) =>
    new Promise((resolve, reject) => pending.push({ kind, q, resolve, reject })));
  const options = { owner: { entries: [] }, tabs: [['movie', 'Movies'], ['episode', 'Episodes']], onChange: () => {} };
  openPicker(options);
  const search = find('picker-search');
  search.value = 'Updated';
  await search.fire('input');
  pending[0].resolve(page([item(1)]));
  await tick();
  assert.equal(find('picker-results').innerHTML, '');
  await modal.querySelector('[data-tab="episode"]').fire('click');
  assert.deepEqual([pending[1].kind, pending[1].q], ['episode', 'Updated']);
  search.value = 'A';
  await search.fire('input');
  pending[1].reject(new Error('stale request failed'));
  await tick();
  assert.match(find('picker-count').textContent, /Type at least two characters/);
  assert.equal(pending.length, 2);

  await modal.querySelector('[data-suggest="Pilot"]').fire('click');
  assert.deepEqual([pending[2].kind, pending[2].q], ['episode', 'Pilot']);
  openModal('<p>Replacement modal</p>');
  pending[2].resolve(page([item(2, 'episode')]));
  await tick();
  assert.equal(modal.innerHTML, '<p>Replacement modal</p>');

  openPicker(options);
  await find('picker-cancel').fire('click');
  pending[3].resolve(page([item(3)]));
  await tick();
  assert.equal(modal.hidden, true);
  assert.deepEqual(options.owner.entries, []);
});
