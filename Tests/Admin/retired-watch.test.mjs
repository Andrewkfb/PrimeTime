// Retired Watched/Unwatched rules and the Date Watched sort, plus the native-only collection controls removed for the
// Jellyfin Live TV release. Saved values must stay intact until someone explicitly repairs them.
// Uses the shared fixture (data/event behavior only; no browser layout, focus or scrolling claims).
import assert from 'node:assert/strict';
import test from 'node:test';
import { Element, load, plain, tick } from './fixture.mjs';

const originalQuery = Element.prototype.querySelectorAll;
// Adds #id and simple descendant selectors ("[data-row="1"] select") to the shared fixture.
Element.prototype.querySelectorAll = function (selector) {
  const parts = selector.match(/(?:[^\s"]|"[^"]*")+/g);
  const one = (node, part) => originalQuery.call(node, part.startsWith('#') ? `[id="${part.slice(1)}"]` : part);
  return parts.slice(1).reduce((nodes, part) => nodes.flatMap(node => one(node, part)), one(this, parts[0]));
};
Element.prototype.focus = function () {};
Element.prototype.setAttribute = function (name, value) { this.attrs[name] = value; };
Element.prototype.removeAttribute = function (name) { delete this.attrs[name]; };

const flush = async () => { for (let i = 0; i < 6; i += 1) await tick(); };
// Text inside an element the fixture parsed from a parent's markup (only directly rendered elements keep their own html).
const inner = (root, id) => root.all.match(new RegExp(`id="${id}"[^>]*>([^<]*)<`))?.[1];

test('retired conditions are found in rows and outside quoted values of expressions', () => {
  const { retiredTerms, ruleNeedsRepair } = load(['entries.js'], {}, '({ retiredTerms, ruleNeedsRepair })');
  assert.deepEqual(plain(retiredTerms('GENRE "Comedy" AND NOT (WATCHED OR TITLE "Unwatched")')), ['WATCHED']);
  assert.deepEqual(plain(retiredTerms('unplayed AND played')), ['UNPLAYED', 'PLAYED']);
  assert.deepEqual(plain(retiredTerms('TITLE "Watched \\" it" AND GENRE "x"')), []);
  assert.equal(ruleNeedsRepair({ match: 'all', rows: [{ field: 'watched', op: 'isNot', value: true }] }), true);
  assert.equal(ruleNeedsRepair({ match: 'all', rows: [{ field: 'favorite', op: 'is', value: true }] }), false);
  assert.equal(ruleNeedsRepair({ match: 'all', rows: [], expr: 'GENRE "Comedy" AND UNWATCHED' }), true);
  // An expression is authoritative over its converted rows.
  assert.equal(ruleNeedsRepair({ match: 'all', rows: [{ field: 'watched', op: 'is', value: true }], expr: 'TITLE "Watched"' }), false);
  assert.equal(ruleNeedsRepair(null), false);
});

// MARK: Collections

function savedDetail(id, overrides = {}, detailOverrides = {}) {
  return {
    id, hasUploadedImage: false, usedBy: [],
    draft: { title: `Saved ${id}`, sortName: null, entries: [{ kind: 'movie', refID: 3 }],
      rule: { match: 'all', rows: [{ field: 'genre', op: 'any', value: ['Comedy'] }, { field: 'watched', op: 'isNot', value: true }] },
      ruleTypes: ['movie'], sortBy: 'watched', direction: 'reverse', playback: 'order', autoplay: 'next', inMovies: true, imageURL: null, ...overrides },
    summary: { type: 'movie', countText: '1 movie', imageURL: null },
    items: [], ruleMatches: 0, plays: [], playCount: 0, playSeconds: 0, live: [], fromRule: 0, skipped: 0,
    ...detailOverrides,
  };
}

function collectionsUI(details) {
  const view = new Element();
  const find = id => view.querySelector(`#${id}`);
  const saves = [];
  const renderCollections = load(['entries.js', 'collections.js'], {
    api: {
      collections: async () => ({ collections: Object.values(details).map(d => ({ id: d.id, title: d.draft.title, type: 'movie', countText: '1 movie' })), jellyfin: [] }),
      collection: async id => structuredClone(details[id]),
      publication: async () => ({ enabled: false, message: '' }),
      jellyfinConnection: async () => ({ source: 'saved', personalName: 'Living Room' }),
      previewCollection: async () => { throw new Error('preview is not part of this test'); },
      saveCollection: async (id, body) => { saves.push(plain(body)); return { ...structuredClone(details[id]), draft: structuredClone(body) }; },
    },
    personalDataSource: info => info ? `Favorites for ${info.personalName}` : 'Checking',
    document: { getElementById: find, activeElement: null },
    openPicker() {}, openRuleEditor() {}, openJellyfinTagPicker() {}, openCollectionImport() {}, closeModal() {},
    KIND_LABELS: {}, setTimeout: () => 0, clearTimeout() {}, toast() {}, navigate() {}, JSON, structuredClone,
  }, 'renderCollections');
  return { view, find, saves, render: id => renderCollections(view, [String(id)]) };
}

test('collections no longer show TV-app controls, and an unrelated save keeps saved native values and the retired sort', async () => {
  const ui = collectionsUI({ 7: savedDetail(7) });
  ui.render(7);
  await flush();
  assert.equal(ui.find('co-autoplay'), null);
  assert.equal(ui.find('co-inmovies'), null);
  assert.doesNotMatch(ui.view.text, /Auto Play|TV apps|Movies section|on-demand/);
  // Play in order remains: it sets the initial order of a channel created from the collection.
  assert.match(ui.view.text, /Channel order/);
  assert.match(ui.view.text, /starts in this collection's order/);

  const select = ui.find('co-sortby');
  const options = select.querySelectorAll('option').map(o => [o.attrs.value, 'selected' in o.attrs]);
  assert.deepEqual(options.filter(([value]) => value === 'watched'), [['watched', true]], 'the saved retired sort is shown, not rewritten');
  assert.equal(select.value, 'watched');
  assert.match(inner(ui.view, 'co-sort-retired'), /keeps this collection&#39;s last resolved order/);
  assert.match(inner(ui.view, 'co-rule-error'), /retired Watched or Unwatched condition/);
  assert.match(ui.view.text, /Date Watched \(retired\), reversed/);

  ui.find('co-name').value = 'Renamed';
  await ui.find('co-name').fire('input');
  await ui.find('co-save').fire('click');
  assert.equal(ui.saves.length, 1);
  const [body] = ui.saves;
  assert.equal(body.title, 'Renamed');
  assert.equal(body.sortBy, 'watched');
  assert.equal(body.direction, 'reverse');
  assert.equal(body.autoplay, 'next');
  assert.equal(body.inMovies, true);
  assert.equal(body.playback, 'order');
  assert.deepEqual(body.rule, savedDetail(7).draft.rule, 'a partial rule is never rewritten by an unrelated save');
});

test('choosing a supported sort is the explicit repair, and the retired sort stays restorable until Save', async () => {
  const ui = collectionsUI({ 7: savedDetail(7) });
  ui.render(7);
  await flush();
  const select = ui.find('co-sortby');
  select.value = 'alpha';
  await select.fire('change');
  const after = ui.find('co-sortby');
  assert.equal(after.value, 'alpha');
  assert.ok(after.querySelectorAll('option').some(o => o.attrs.value === 'watched'), 'the saved sort can be restored before saving');
  assert.equal(ui.find('co-sort-retired'), null);
  after.value = 'watched';
  await after.fire('change');
  assert.ok('disabled' in ui.find('co-save').attrs, 'restoring the saved sort leaves nothing to save');
});

test('new collections never offer Date Watched, and backend repair messages take precedence', async () => {
  const ui = collectionsUI({
    8: savedDetail(8, { sortBy: 'favorited', direction: 'forward', rule: { match: 'all', rows: [], expr: 'GENRE "Comedy" AND UNWATCHED' } },
      { ruleError: 'WATCHED is no longer available. Using the last resolved matches.', sortError: 'Favorites are unavailable until the account syncs.' }),
  });
  ui.render(8);
  await flush();
  const values = ui.find('co-sortby').querySelectorAll('option').map(o => o.attrs.value);
  assert.equal(values.includes('watched'), false);
  assert.ok(values.includes('favorited'));
  assert.equal(inner(ui.view, 'co-rule-error'), 'WATCHED is no longer available. Using the last resolved matches.');
  assert.equal(inner(ui.view, 'co-sort-error'), 'Favorites are unavailable until the account syncs.');
  assert.match(ui.view.all, /<code>GENRE &#34;Comedy&#34; AND UNWATCHED<\/code>/);
});

// MARK: Rule editor

const FIELDS = [
  { key: 'genre', label: 'Genre', kind: 'list', operators: [['any', 'is any of']] },
  { key: 'year', label: 'Year', kind: 'number', operators: [['gte', 'is at least']] },
  { key: 'favorite', label: 'Favorited', kind: 'bool', operators: [['is', 'is'], ['isNot', 'is not']] },
  { key: 'watched', label: 'Watched', kind: 'bool', operators: [['is', 'is'], ['isNot', 'is not']] },
];

function ruleEditor({ fields = FIELDS } = {}) {
  let modal = null;
  const toasts = [], saves = [], previews = [];
  const openRuleEditor = load(['entries.js', 'rules.js'], {
    api: {
      ruleFields: async () => ({ fields }),
      ruleSuggestions: async () => ({ values: [] }),
      rulePreview: async (rule, types) => {
        previews.push(plain(rule));
        const retired = (rule.rows || []).some(r => r.field === 'watched') || /\bUNWATCHED\b/.test(rule.expr?.replace(/"[^"]*"/g, '') || '');
        return retired ? { error: 'WATCHED is no longer available.', position: 1, count: 0, byKind: {}, items: [] }
          : { count: 0, byKind: {}, items: [], summary: 'ok', convertible: true, expression: 'GENRE "Comedy"', match: 'all', rows: rule.rows };
      },
      jellyfinConnection: async () => ({ source: 'saved' }),
    },
    personalDataSource: () => 'Favorites are synced.',
    openModal: html => { modal = new Element(); modal.innerHTML = html; return modal; },
    closeModal: () => { modal.hidden = true; },
    KIND_LABELS: {}, toast: message => toasts.push(message),
    setTimeout: fn => setImmediate(fn), clearTimeout() {},
  }, 'openRuleEditor');
  return {
    open: async options => { await openRuleEditor({ ...options, onSave: selection => saves.push(plain(selection)) }); await flush(); return modal; },
    toasts, saves, previews,
  };
}

test('a saved rule with a retired condition opens unchanged, offers only supported fields and must be repaired before saving', async () => {
  for (const fields of [FIELDS, FIELDS.filter(f => f.key !== 'watched')]) {
    const editor = ruleEditor({ fields });
    const rule = { match: 'all', rows: [{ field: 'genre', op: 'any', value: ['Comedy'] }, { field: 'watched', op: 'isNot', value: true }] };
    const modal = await editor.open({ rule, types: ['movie'] });
    const retired = modal.querySelector('li[data-retired="watched"]');
    assert.ok(retired, 'the retired condition is shown as is');
    const retiredText = modal.text;
    assert.match(retiredText, /Watched \(retired\)/);
    assert.match(retiredText, /Unwatched Needs repair/);
    const retiredOptions = retired.querySelector('select').querySelectorAll('option');
    assert.deepEqual(retiredOptions.filter(o => o.attrs.value === 'watched').map(o => 'disabled' in o.attrs), [true]);
    const genre = modal.querySelector('li[data-row="0"]');
    assert.deepEqual(genre.querySelector('select').querySelectorAll('option').map(o => o.attrs.value), ['genre', 'year', 'favorite']);
    assert.equal(modal.querySelector('#rl-retired').hidden, false);
    assert.deepEqual(editor.previews[0], rule, 'the preview sends the saved rule without rewriting it');

    await modal.querySelector('[data-save]').fire('click');
    assert.deepEqual(editor.saves, []);
    assert.match(editor.toasts.at(-1), /Replace or remove the retired Watched or Unwatched condition/);

    // Advanced Mode would need the server to convert a rule it can't evaluate, so it's refused instead.
    await modal.querySelector('#rl-advanced').fire('click');
    assert.equal(modal.querySelector('#rl-expr'), null);
    assert.match(editor.toasts.at(-1), /before switching to Advanced Mode/);

    // Replacing the retired field is the explicit repair.
    const field = modal.querySelector('li[data-retired="watched"]').querySelector('select');
    field.value = 'favorite';
    await field.fire('change');
    await flush();
    assert.equal(modal.querySelector('li[data-retired="watched"]'), null);
    assert.equal(modal.querySelector('#rl-retired').hidden, true);
    await modal.querySelector('[data-save]').fire('click');
    await flush();
    assert.deepEqual(editor.saves.at(-1).rule, { match: 'all', rows: [rule.rows[0], { field: 'favorite', op: 'is', value: true }] });
  }
});

test('removing a retired row saves only what remains; new rows never default to Watched', async () => {
  const editor = ruleEditor();
  const modal = await editor.open({ rule: { match: 'any', rows: [{ field: 'genre', op: 'any', value: ['Drama'] }, { field: 'watched', op: 'is', value: true }] }, types: ['movie'] });
  await modal.querySelector('li[data-retired="watched"]').querySelector('[data-role="remove"]').fire('click');
  await modal.querySelector('#rl-add').fire('click');
  await flush();
  const fields = modal.querySelectorAll('li[data-row]').map(li => li.querySelector('select').value);
  assert.deepEqual(fields, ['genre', 'year']);
  assert.doesNotMatch(modal.all, /value="watched"/);
});

test('an Advanced Mode expression with WATCHED keeps its text and saves only after the operator edits it', async () => {
  const editor = ruleEditor();
  const expr = 'GENRE "Comedy" AND UNWATCHED';
  const modal = await editor.open({ rule: { match: 'all', rows: [], expr }, types: ['movie'] });
  const area = modal.querySelector('#rl-expr');
  assert.equal(inner(modal, 'rl-expr'), 'GENRE &#34;Comedy&#34; AND UNWATCHED');
  assert.equal(modal.querySelector('#rl-retired').hidden, false);
  assert.doesNotMatch(modal.all, /<code>(UN)?WATCHED<\/code>/, 'the syntax help no longer lists retired keywords');
  await modal.querySelector('[data-save]').fire('click');
  assert.deepEqual(editor.saves, []);

  area.value = 'GENRE "Comedy" AND TITLE "Unwatched"';
  await area.fire('input');
  await flush();
  assert.equal(modal.querySelector('#rl-retired').hidden, true, 'quoted text is not a retired keyword');
  await modal.querySelector('[data-save]').fire('click');
  await flush();
  assert.equal(editor.saves.at(-1).rule.expr, 'GENRE "Comedy" AND TITLE "Unwatched"');
});
