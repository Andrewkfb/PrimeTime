import assert from 'node:assert/strict';
import test from 'node:test';
import { Element, load, plain, tick } from './fixture.mjs';

const originalQuery = Element.prototype.querySelectorAll;
Element.prototype.querySelectorAll = function (selector) {
  return originalQuery.call(this, selector.startsWith('#') ? `[id="${selector.slice(1)}"]` : selector);
};
Element.prototype.focus = function () {};
Object.defineProperty(Element.prototype, 'dataset', {
  set() {},
  get() { return { pick: this.attrs['data-pick'] }; },
});

function setup(api) {
  const modal = new Element();
  let onClose;
  const timers = new Map();
  let timerID = 0;
  const open = load(['jellyfin-tag.js'], {
    api, KIND_LABELS: { movie: 'Movie', series: 'Show' },
    openModal: (html, opts) => { modal.innerHTML = html; onClose = opts.onClose; return modal; },
    closeModal: () => onClose(),
    setTimeout: callback => { timers.set(++timerID, callback); return timerID; },
    clearTimeout: id => timers.delete(id),
  }, 'openJellyfinTagPicker');
  const flush = async () => {
    for (const [id, callback] of [...timers]) { timers.delete(id); callback(); }
    await tick();
  };
  return { open, modal, flush, find: id => modal.querySelector(`#${id}`) };
}

test('tag selection survives search and creates an editable Labels rule only after confirmation', async () => {
  const requests = [], chosen = [];
  const { open, find, modal, flush } = setup({
    ruleSuggestions: async (field, q) => {
      assert.equal(field, 'label');
      return { values: q ? ['Retro'] : ['Family', 'Retro'] };
    },
    rulePreview: async (rule, types, limit) => {
      requests.push(plain({ rule, types, limit }));
      return {
        count: 2, byKind: { show: 1, movie: 1 }, summary: 'Label is Family and Retro',
        items: [{ title: 'The Film', kind: 'movie', playable: true }, { title: 'The Show', kind: 'series', playable: true }],
      };
    },
  });
  open(selection => chosen.push(plain(selection)));
  await tick();
  const family = modal.querySelector('[data-pick="0"]');
  family.checked = true;
  await family.fire('change');
  await flush();
  assert.equal(requests[0].rule.rows[0].op, 'any');
  const search = find('jf-tag-search');
  search.value = 'retro';
  await search.fire('input');
  await flush();
  const retro = modal.querySelector('[data-pick="0"]');
  retro.checked = true;
  await retro.fire('change');
  const match = find('jf-tag-match');
  match.value = 'all';
  await match.fire('change');
  assert.equal(find('jf-tag-use').disabled, true, 'new selection invalidates the earlier preview');
  await flush();
  assert.match(find('jf-tag-selected').textContent, /Family, Retro/);
  assert.match(find('jf-tag-preview').text, /The Film.*Movie.*The Show.*Show/);
  assert.equal(chosen.length, 0);
  await find('jf-tag-use').fire('click');
  const rule = { match: 'all', rows: [{ field: 'label', op: 'all', value: ['Family', 'Retro'] }] };
  assert.deepEqual(requests.at(-1), { rule, types: ['movie', 'show'], limit: 12 });
  assert.deepEqual(chosen, [{ rule, types: ['movie', 'show'], summary: 'Label is Family and Retro' }]);
});

test('tag picker rejects stale search and previews, including after Cancel', async () => {
  const tags = [], previews = [];
  const { open, find, modal, flush } = setup({
    ruleSuggestions: (field, query) => new Promise(resolve => tags.push({ query, resolve })),
    rulePreview: () => new Promise(resolve => previews.push(resolve)),
  });
  open(() => assert.fail('Cancel does not create a rule'));
  const search = find('jf-tag-search');
  search.value = 'retro';
  await search.fire('input');
  await flush();
  tags[1].resolve({ values: ['Retro'] });
  tags[0].resolve({ values: ['Old response'] });
  await tick();
  assert.match(find('jf-tag-options').text, /Retro/);
  assert.doesNotMatch(find('jf-tag-options').text, /Old response/);
  const retro = modal.querySelector('[data-pick]');
  retro.checked = true;
  await retro.fire('change');
  await flush();
  const match = find('jf-tag-match');
  match.value = 'all';
  await match.fire('change');
  await flush();
  previews[0]({ count: 0, byKind: {}, items: [] });
  await tick();
  assert.match(find('jf-tag-preview-status').textContent, /Checking matches/);
  await find('jf-tag-cancel').fire('click');
  previews[1]({ count: 0, byKind: {}, items: [] });
  await tick();
  assert.equal(find('jf-tag-use').disabled, true);
});

test('starting a collection from tags preserves its name and hand-picked items until Save', async () => {
  const view = new Element();
  const find = id => view.querySelector(`#${id}`);
  const saves = [];
  let picker, chooseTag, editRule;
  const renderCollections = load(['entries.js', 'collections.js'], {
    api: {
      collections: async () => ({ collections: [], jellyfin: [] }),
      createCollection: async draft => { saves.push(plain(draft)); return { id: 61, draft, usedBy: [] }; },
    },
    document: { getElementById: find },
    openPicker: options => { picker = options; },
    openJellyfinTagPicker: onChoose => { chooseTag = onChoose; },
    openRuleEditor: options => { editRule = options; },
    setTimeout: () => 0, clearTimeout() {}, toast() {}, navigate() {},
  }, 'renderCollections');
  renderCollections(view, ['new']);
  await tick();
  find('co-name').value = 'My movies';
  await find('co-name').fire('input');
  await find('co-add').fire('click');
  picker.owner.entries.push({ kind: 'movie', refID: 5, title: 'Manual pick', status: 'ok' });
  picker.onChange();
  await find('co-rule-tag').fire('click');
  const rule = { match: 'all', rows: [{ field: 'label', op: 'any', value: ['Retro'] }] };
  chooseTag({ rule, types: ['movie', 'show'] });
  assert.equal(find('co-name').value, 'My movies');
  assert.equal(find('co-rule-tag'), null, 'an existing Smart Rule can be edited but not overwritten by the shortcut');
  await find('co-rule-edit').fire('click');
  assert.deepEqual(plain(editRule.rule), rule);
  assert.equal(saves.length, 0);
  await find('co-save').fire('click');
  assert.equal(saves[0].title, 'My movies');
  assert.deepEqual(saves[0].entries, [{ kind: 'movie', refID: 5 }]);
  assert.deepEqual(saves[0].rule, rule);
});
