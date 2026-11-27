import assert from 'node:assert/strict';
import test from 'node:test';
import { Element, load, plain } from './fixture.mjs';

const sources = [
  { id: 1, title: 'Watch together', count: 2, importedCollectionID: 9 },
  { id: 2, title: 'Weekend', count: 3 },
  { id: 3, title: 'Rainy day', count: 1 },
];

function setup(importJellyfinCollections) {
  const modal = new Element();
  modal.setAttribute = (name, value) => { modal.attrs[name] = value; };
  modal.removeAttribute = name => { delete modal.attrs[name]; };
  const find = id => modal.querySelector(`[id="${id}"]`);
  const pick = id => modal.querySelector(`[data-import-id="${id}"]`);
  const queries = modal.querySelector.bind(modal);
  let close;
  const open = load(['collection-import.js'], {
    api: { importJellyfinCollections },
    openModal: (html, { onClose }) => {
      modal.innerHTML = html;
      close = onClose;
      modal.querySelector = selector => selector.startsWith('#') ? find(selector.slice(1)) : queries(selector);
      for (const row of modal.querySelectorAll('[data-import-id]')) {
        row.dataset.importId = row.attrs['data-import-id'];
        row.checked = 'checked' in row.attrs;
        row.focus = () => {};
      }
      find('co-import-close').focus = () => {};
      return modal;
    },
    closeModal: () => close(),
  }, 'openCollectionImport');
  return { open, find, pick, modal };
}

test('bulk collection import reports each result and leaves only failed snapshots selected for retry', async () => {
  const requests = [];
  const { open, find, pick, modal } = setup(async ids => {
    requests.push(plain(ids));
    if (requests.length > 1) return { results: [{ jellyfinID: 3, status: 'imported', collectionID: 11 }] };
    return { results: [
      { jellyfinID: 1, status: 'skipped', collectionID: 9, message: 'Already imported.' },
      { jellyfinID: 2, status: 'imported', collectionID: 10 },
      { jellyfinID: 3, status: 'failed', message: 'Retry after sync.' },
    ] };
  });
  let refreshed = 0;
  open(sources, { select: 1, refresh: () => { refreshed++; } });
  assert.match(modal.text, /editable snapshot.*latest library sync/);
  assert.equal(pick(1).checked, true);
  for (const id of [2, 3]) {
    pick(id).checked = true;
    await pick(id).fire('change');
  }
  await find('co-import-submit').fire('click');
  const report = find('co-import-results').text;
  assert.match(report, /Watch together.*Skipped.*Already imported/);
  assert.match(report, /Weekend.*Imported.*Open snapshot/);
  assert.match(report, /Rainy day.*Failed.*Retry after sync/);
  assert.equal(find('co-import-results').querySelectorAll('a').length, 2);
  assert.deepEqual([pick(1).checked, pick(2).checked, pick(3).checked], [false, false, true]);
  await find('co-import-submit').fire('click');
  assert.deepEqual(requests, [[1, 2, 3], [3]]);
  assert.equal(find('co-import-submit').disabled, true);
  assert.equal(refreshed, 2);
});

test('an empty import dialog points to syncing the library', () => {
  const { open, find, modal } = setup(() => assert.fail('an empty collection list cannot be submitted'));
  open([], { select: 12 });
  assert.match(modal.text, /No Jellyfin collections have synced yet/);
  assert.equal(find('co-import-submit').disabled, true);
});
