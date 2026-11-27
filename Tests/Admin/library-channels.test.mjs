import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import { Element, load, plain } from './fixture.mjs';

const item = (id, kind, title, status = 'ok') => ({ id, kind, title, status });
const detail = {
  channel: { id: 5, name: 'Saved', number: 5, groupIDs: [2], orderMode: 'show' },
  programming: { mode: 'programmed', templates: [{ name: 'Morning' }] },
  entries: [{ kind: 'movie', refID: 3, title: 'Already present' }],
};

function fixture(api = {}) {
  const routes = [];
  const modals = [];
  const toasts = [];
  let onClose;
  const close = () => { onClose?.(); onClose = null; };
  const modules = load(['entries.js', 'channels.js', 'library.js'], {
    api,
    navigate: path => routes.push(path),
    toast: message => toasts.push(message),
    defaultProgramming: () => ({ mode: 'simple', templates: [] }),
    openModal: (html, options) => {
      const modal = new Element();
      modal.innerHTML = html;
      onClose = options.onClose;
      modals.push(modal);
      return modal;
    },
    closeModal: close,
  }, '({ drafts, openChannelDraft, pickDestination, renderChannelActions })');
  return { ...modules, routes, modals, toasts, close };
}

test('opening a channel from selected items appends distinct entries and preserves the existing new draft', () => {
  const f = fixture();
  f.openChannelDraft([item(3, 'movie', 'First movie')], { name: 'First movie' });
  const draft = f.drafts.get('new');
  draft.name = 'My edited draft';
  draft.logoURL = 'https://example.com/logo.png';
  f.openChannelDraft([
    item(3, 'movie', 'First movie'),
    item(3, 'series', 'Show'),
    item(3, 'series', 'Show'),
  ], { name: 'Replacement name' });
  assert.deepEqual(plain(f.routes), [['channels', 'new'], ['channels', 'new']]);
  assert.equal(draft.name, 'My edited draft');
  assert.equal(draft.logoURL, 'https://example.com/logo.png');
  assert.deepEqual(plain(draft.entries.map(e => [e.kind, e.refID])), [['movie', 3], ['series', 3]]);
  assert.equal(draft.dirty, true);
});

test('show and folder details distinguish following a source from adding current titles', async () => {
  const f = fixture();
  const show = new Element();
  f.renderChannelActions(show, item(1, 'series', 'Show'), [item(2, 'episode', 'Episode')]);
  assert.match(show.text, /Follow includes new episodes/);
  await show.querySelector('[data-channel-new]').fire('click');
  const folder = new Element();
  f.renderChannelActions(folder, item(8, 'videoGroup', 'Folder'), [
    item(6, 'video', 'First video'), item(4, 'video', 'Missing video', 'missing'), item(5, 'video', 'Second video'),
  ]);
  folder.querySelector('[data-channel-content]').value = 'snapshot';
  await folder.querySelector('[data-channel-new]').fire('click');
  assert.deepEqual(plain(f.drafts.get('new').entries.map(e => [e.kind, e.refID])), [
    ['series', 1], ['video', 6], ['video', 5],
  ]);
});

test('choosing a saved channel keeps schedule and other unsaved edits while dropping duplicate references', async () => {
  const f = fixture({
    channels: async () => ({ channels: [detail.channel] }),
    channel: async id => { assert.equal(id, 5); return detail; },
  });
  f.openChannelDraft([item(4, 'movie', 'Staged movie')], { detail });
  const draft = f.drafts.get(5);
  draft.name = 'Edited before adding';
  draft.programming = { mode: 'programmed', templates: [{ name: 'Edited plan' }] };
  await f.pickDestination([item(3, 'movie', 'Duplicate'), item(4, 'movie', 'Duplicate draft entry'), item(9, 'movie', 'New')]);
  const modal = f.modals.at(-1);
  const choice = modal.querySelector('[data-channel-choice]');
  choice.value = '5';
  await choice.fire('change');
  await modal.querySelector('form').fire('submit');
  assert.deepEqual(plain(f.routes.at(-1)), ['channels', '5']);
  assert.equal(draft.name, 'Edited before adding');
  assert.equal(draft.programming.templates[0].name, 'Edited plan');
  assert.deepEqual(plain(draft.entries.map(e => e.refID)), [3, 4, 9]);
  assert.deepEqual(JSON.parse(draft.saved).entries, [{ kind: 'movie', refID: 3 }]);
  assert.match(f.toasts.at(-1), /Added 1 entry to the draft/);
});

test('canceling while the destination loads leaves drafts and navigation alone', async () => {
  let finish;
  const f = fixture({
    channels: async () => ({ channels: [detail.channel] }),
    channel: () => new Promise(resolve => { finish = resolve; }),
  });
  await f.pickDestination([item(9, 'movie', 'New')]);
  const modal = f.modals.at(-1);
  const choice = modal.querySelector('[data-channel-choice]');
  choice.value = '5';
  await choice.fire('change');
  const operation = modal.querySelector('form').fire('submit');
  f.close();
  finish(detail);
  await operation;
  assert.equal(f.drafts.size, 0);
  assert.equal(f.routes.length, 0);
});

test('batch selection retains earlier results for channel and metadata actions when the current page changes', async () => {
  const source = readFileSync(new URL('../../Public/src/library.js', import.meta.url), 'utf8');
  const start = source.indexOf('  function renderBatchBar()');
  const end = source.indexOf('\n  return () => {', start);
  const bar = new Element();
  bar.querySelector = s => bar.querySelectorAll(`[id="${s.slice(1)}"]`)[0];
  const picked = item(7, 'series', 'Previously selected');
  const shown = item(2, 'series', 'New result');
  const state = { selecting: true, picked: new Map([[picked.id, picked]]), tab: 'shows', entries: [shown] };
  const edits = [], creates = [], adds = [];
  const renderBar = runInNewContext(source.slice(start, end) + '\nrenderBatchBar', {
    state,
    document: { getElementById: () => bar },
    renderResults: () => renderBar(),
    openBatchEditor: ids => edits.push(ids),
    openChannelDraft: items => creates.push(items),
    pickDestination: items => adds.push(items),
  });
  renderBar();
  assert.match(bar.text, /New episodes join after Jellyfin sync/);
  await bar.querySelector('#batch-all').fire('click');
  await bar.querySelector('#batch-new-channel').fire('click');
  await bar.querySelector('#batch-add-channel').fire('click');
  await bar.querySelector('#batch-edit').fire('click');
  assert.deepEqual(plain(creates), [[picked, shown]]);
  assert.deepEqual(plain(adds), [[picked, shown]]);
  assert.deepEqual(plain(edits), [[7, 2]]);
});
