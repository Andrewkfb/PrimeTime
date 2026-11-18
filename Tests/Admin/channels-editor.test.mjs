// Channel editor regressions: section order, starting paths, the order example from server previews,
// collection-block marks, staged logos and explicit immediate actions. A tiny local DOM fixture checks
// bindings and data only; it makes no browser layout, accessibility or focus claims.
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import assert from 'node:assert/strict';
import test from 'node:test';

class Element {
  constructor(tag = 'root', attrs = {}, parent = null) {
    this.tag = tag; this.attrs = attrs; this.parent = parent; this.children = []; this.listeners = {};
    this.dataset = Object.fromEntries(Object.entries(attrs).filter(([k]) => k.startsWith('data-'))
      .map(([k, v]) => [k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase()), v]));
    this.hidden = 'hidden' in attrs; this.disabled = 'disabled' in attrs; this.open = 'open' in attrs;
    this.value = attrs.value || ''; this.checked = 'checked' in attrs; this.html = ''; this.textContent = '';
    this.classes = new Set((attrs.class || '').split(/\s+/).filter(Boolean));
    this.classList = { toggle: (c, on) => (on ? this.classes.add(c) : this.classes.delete(c)), add: c => this.classes.add(c), remove: c => this.classes.delete(c) };
  }
  set innerHTML(html) {
    this.html = html; this.children = [];
    const stack = [this];
    for (const token of html.matchAll(/<\/?[a-z][^>]*>/gi)) {
      if (token[0].startsWith('</')) { if (stack.length > 1) stack.pop(); continue; }
      const tag = token[0].match(/^<(\w+)/)[1];
      const attrs = {};
      for (const a of token[0].slice(tag.length + 1, -1).matchAll(/([^\s=]+)(?:="([^"]*)")?/g)) attrs[a[1]] = a[2] ?? '';
      const parent = stack.at(-1), node = new Element(tag, attrs, parent);
      parent.children.push(node);
      if (!['input', 'img', 'br', 'hr'].includes(tag)) stack.push(node);
    }
    for (const select of this.querySelectorAll('select')) {
      const options = select.querySelectorAll('option');
      select.value = (options.find(o => 'selected' in o.attrs) || options[0])?.attrs.value || '';
    }
  }
  get innerHTML() { return this.html; }
  insertAdjacentHTML(_, html) { this.html += html; }
  setAttribute(k, v) { this.attrs[k] = v; }
  scrollIntoView() { this.scrolled = true; }
  querySelectorAll(selector) {
    const matches = (el) => {
      if (selector.startsWith('#')) return el.attrs.id === selector.slice(1);
      const m = selector.match(/^(\w+)?(?:\[([^=\]]+)(?:="([^"]*)")?\])?$/);
      assert.ok(m, `Unsupported fixture selector: ${selector}`);
      return (!m[1] || el.tag === m[1]) && (!m[2] || m[2] in el.attrs && (m[3] === undefined || el.attrs[m[2]] === m[3]));
    };
    return this.children.flatMap(c => [...(matches(c) ? [c] : []), ...c.querySelectorAll(selector)]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  async fire(name, extra = {}) {
    for (const cb of this.listeners[name] || []) await cb({ target: this, currentTarget: this, preventDefault() {}, ...extra });
  }
  // Markup including descendants rendered separately.
  get all() { return this.html + this.children.map(c => c.all).join(''); }
  get text() { return (this.all + this.textContent).replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim(); }
}

const flush = async () => { for (let i = 0; i < 6; i++) await new Promise(r => setImmediate(r)); };

const SHOW = { kind: 'series', refID: 7, title: 'A Show', subtitle: '3 seasons', status: 'ok' };
const COLL = { kind: 'pcollection', refID: 3, title: 'Holiday Specials', status: 'ok' };
const airing = (itemID, title, extra = {}) => ({ itemID, title, kind: 'episode', start: '2026-11-17T10:00:00Z', end: '2026-11-17T10:30:00Z', airingKind: 'program', ...extra });

function setup({ detail, previews = () => ({ airings: [], timeZone: 'UTC' }), route = ['5'] } = {}) {
  const calls = [], toasts = [], pickers = [], rules = [], navigations = [];
  const root = new Element();
  const document = { getElementById: id => root.querySelector('#' + id) };
  const channelDetail = detail || {
    channel: { id: 5, number: 105, name: 'Holidays', favorite: false, orderMode: 'custom', groupIDs: [], logoURL: '/api/channels/5/logo' },
    entries: [SHOW, COLL], followCollectionOrder: true, programming: null, customLogoURL: null, hasUploadedLogo: false,
  };
  const api = {
    channels: async () => ({ channels: [{ id: 5, number: 105, name: 'Holidays', favorite: false, groupIDs: [], logoURL: '' }], groups: [] }),
    liveSettings: async () => ({ enabled: false }),
    channel: async id => { calls.push(['channel', id]); return structuredClone(channelDetail); },
    upNext: async id => { calls.push(['upNext', id]); return previews({ upNext: true }); },
    preview: async body => { calls.push(['preview', body]); return previews(body); },
    collection: async id => { calls.push(['collection', id]); return { summary: { title: 'Holiday Specials' }, plays: [{ itemID: 31 }, { itemID: 32 }], playCount: 2 }; },
    jellyfinCollection: async () => ({ title: 'J', items: [] }),
    createChannel: async body => { calls.push(['createChannel', body]); return { ...structuredClone(channelDetail), channel: { ...channelDetail.channel, id: 9 } }; },
    saveChannel: async (id, body) => { calls.push(['saveChannel', id, body]); return { ...structuredClone(channelDetail), channel: { ...channelDetail.channel, name: body.name } }; },
    uploadLogo: async (id, file) => { calls.push(['uploadLogo', id, file.name]); return {}; },
    removeLogo: async id => { calls.push(['removeLogo', id]); return {}; },
    createGroup: async name => { calls.push(['createGroup', name]); return { id: 4, name, channelCount: 0 }; },
    duplicateChannel: async id => { calls.push(['duplicateChannel', id]); return { channel: { id: 11, number: 106, name: 'Holidays (copy)' } }; },
    deleteChannel: async id => { calls.push(['deleteChannel', id]); },
    liveStatus: async () => ({ status: null }),
  };
  const source = ['entries.js', 'channels.js'].map(name => readFileSync(new URL(`../../Public/src/${name}`, import.meta.url), 'utf8')
    .replace(/^import .*;\n/gm, '').replaceAll('export ', '')).join('\n');
  const renderChannels = runInNewContext(`${source}\nrenderChannels`, {
    api, document, structuredClone, JSON, Promise, Date,
    setTimeout: (fn) => setImmediate(fn), clearTimeout: () => {}, setInterval: () => 0, clearInterval: () => {},
    URL: { createObjectURL: f => `blob:${f.name}`, revokeObjectURL: u => calls.push(['revoke', u]) },
    confirm: () => assert.fail('the editor must not use confirm()'),
    h: s => String(s ?? '').replace(/[&<>"]/g, c => `&#${c.charCodeAt(0)};`),
    toast: m => toasts.push(m), formatRuntime: () => '30m', formatTime: () => '10:00', navigate: p => navigations.push(p),
    openPicker: o => pickers.push(o), openModal: () => new Element(), closeModal: () => {},
    KIND_LABELS: { series: 'Show', pcollection: 'Collection', movie: 'Movie' },
    openRuleEditor: o => rules.push(o),
    defaultProgramming: () => ({ mode: 'simple', templates: [], overrides: [] }),
    renderProgramming: (el) => { el.innerHTML = '<section class="panel"><h2>Schedule</h2></section>'; },
    createScheduleTimeline: () => ({ update() {}, dispose() {} }),
  });
  renderChannels(root, route, new URLSearchParams());
  return { root, calls, toasts, pickers, rules, navigations, $: id => root.querySelector('#' + id) };
}

test('editor is organized Content → Playback → Schedule → Appearance with a persistent save bar', async () => {
  const ui = setup();
  await flush();
  const html = ui.root.all;
  const order = ['id="savebar"', 'id="sec-content"', 'id="sec-playback"', 'id="sec-schedule"', 'id="sec-appearance"'].map(s => html.indexOf(s));
  assert.ok(order.every(i => i >= 0), 'all sections render');
  assert.deepEqual([...order].sort((a, b) => a - b), order, 'sections appear in workflow order');
  assert.deepEqual(ui.root.querySelectorAll('[data-jump]').map(b => b.dataset.jump), ['sec-content', 'sec-playback', 'sec-schedule', 'sec-appearance']);
  assert.ok(ui.$('schedule-timeline'), 'timeline placeholder for parent integration');
  assert.ok(ui.$('sec-schedule').querySelector('#programming'));
  assert.ok(ui.$('preview-date'));
  assert.match(html, /id="save">Save channel</);
  assert.match(html, /id="revert">Discard unsaved changes</);
  assert.match(ui.$('save-note').text, /What's on now keeps playing/);
  await ui.root.querySelector('[data-jump="sec-appearance"]').fire('click');
  assert.equal(ui.$('sec-appearance').scrolled, true);
});

test('a new channel offers optional starting paths using the existing picker and rule editor', async () => {
  const ui = setup({ route: ['new'] });
  await flush();
  assert.deepEqual(ui.root.querySelectorAll('[data-start]').map(b => b.dataset.start), ['series', 'movie', 'collections', 'rule']);
  assert.match(ui.root.all, /id="discard">Discard new channel</);
  assert.ok(ui.$('add-content') && ui.$('add-rule'), 'experienced users can skip the paths');
  await ui.root.querySelector('[data-start="series"]').fire('click');
  const picker = ui.pickers.at(-1);
  assert.equal(picker.tabs[0][0], 'series');
  picker.owner.entries.push({ ...SHOW });
  picker.onChange();
  assert.equal(picker.owner.name, 'A Show', 'an unnamed channel takes its first pick as a name');
  assert.equal(ui.root.querySelectorAll('[data-start]').length, 0, 'paths disappear once there is content');
  const rule = setup({ route: ['new'] });
  await flush();
  await rule.root.querySelector('[data-start="rule"]').fire('click');
  assert.equal(rule.rules.at(-1).saveLabel, 'Use this rule');
});

test('order example shows actual preview programs and marks collection blocks only when followed', async () => {
  const previews = () => ({ timeZone: 'UTC', airings: [
    airing(1, 'A Show', { subtitle: 'S1E1' }), airing(0, 'Break', { airingKind: 'filler' }),
    airing(31, 'Special One'), airing(32, 'Special Two'), airing(2, 'A Show', { subtitle: 'S1E2' }),
  ] });
  const ui = setup({ previews });
  await flush();
  const example = ui.$('order-example');
  assert.match(example.all, /Collection block · Holiday Specials/);
  assert.equal(example.querySelectorAll('li').filter(li => li.attrs.class === 'ch-block').length, 1, 'consecutive items share one block');
  assert.doesNotMatch(example.all, /Break/, 'filler is left out');
  assert.match(example.all, /actually scheduled/);
  assert.ok(ui.calls.some(c => c[0] === 'upNext'), 'clean saved channel uses stored airings');

  const follow = ui.$('f-follow'); follow.checked = false;
  await follow.fire('change', { target: { checked: false } });
  await flush();
  assert.doesNotMatch(ui.$('order-example').all, /Collection block/);
  assert.match(ui.$('order-example').all, /mixed into the channel's order/);
  assert.match(ui.$('order-example').all, /server's preview of this draft/);
});

test('compare orders asks the server for each order and can apply one to the draft', async () => {
  const ui = setup({ previews: body => ({ timeZone: 'UTC', airings: [airing(1, `First ${body.orderMode ?? 'saved'}`)] }) });
  await flush();
  const details = ui.$('order-compare'); details.open = true;
  await details.fire('toggle');
  await flush();
  const modes = ui.calls.filter(c => c[0] === 'preview').map(c => c[1].orderMode);
  for (const mode of ['custom', 'random', 'releaseDate', 'show', 'season', 'seasonEpisode', 'miniMarathon']) assert.ok(modes.includes(mode));
  assert.match(ui.$('order-compare-body').all, /First seasonEpisode/);
  await ui.root.querySelector('[data-use-order="random"]').fire('click');
  assert.equal(ui.$('f-order').value, 'random');
  assert.match(ui.$('status').all, /Unsaved changes/);
  assert.ok(!ui.calls.some(c => c[0] === 'saveChannel'), 'choosing an order is a draft change');
});

test('logo uploads and removals are staged until Save channel', async () => {
  const ui = setup();
  await flush();
  const file = { name: 'logo.png', type: 'image/png', size: 1000 };
  await ui.$('f-upload').fire('change', { target: { files: [file] } });
  assert.ok(!ui.calls.some(c => c[0] === 'uploadLogo'), 'nothing uploads before save');
  assert.match(ui.$('status').all, /Unsaved changes/);
  assert.match(ui.$('logo-fields').all, /Staged/);
  assert.match(ui.$('save-note').text, /logo upload is applied on save/);
  await ui.$('save').fire('click');
  await flush();
  const names = ui.calls.map(c => c[0]);
  assert.ok(names.indexOf('saveChannel') < names.indexOf('uploadLogo'), 'channel saves first, then the logo');
  assert.ok(ui.calls.some(c => c[0] === 'revoke' && c[1] === 'blob:logo.png'));

  const uploaded = setup({ detail: {
    channel: { id: 5, number: 105, name: 'Holidays', favorite: false, orderMode: 'custom', groupIDs: [], logoURL: '/api/channels/5/logo?v=1' },
    entries: [SHOW], followCollectionOrder: true, programming: null, customLogoURL: null, hasUploadedLogo: true } });
  await flush();
  await uploaded.$('remove-logo').fire('click');
  assert.ok(!uploaded.calls.some(c => c[0] === 'removeLogo'));
  await uploaded.$('unstage-logo').fire('click');
  assert.match(uploaded.$('status').all, /All changes saved/, 'undoing the staged removal leaves no change');
  await uploaded.$('remove-logo').fire('click');
  await uploaded.$('save').fire('click');
  await flush();
  assert.ok(uploaded.calls.some(c => c[0] === 'removeLogo'));
});

test('group creation is immediate but membership waits for save; duplicate confirms inline', async () => {
  const ui = setup();
  await flush();
  ui.$('new-group').value = 'Holidays';
  await ui.$('add-group').fire('click');
  assert.ok(ui.calls.some(c => c[0] === 'createGroup'));
  assert.ok(!ui.calls.some(c => c[0] === 'saveChannel'));
  assert.match(ui.toasts.at(-1), /joins it when you save/);
  assert.match(ui.$('status').all, /Unsaved changes/);
  assert.match(ui.root.all, /id="add-group">Create group now</);

  await ui.$('duplicate').fire('click');
  assert.ok(!ui.calls.some(c => c[0] === 'duplicateChannel'), 'a dirty draft asks first');
  assert.match(ui.$('duplicate-area').all, /Unsaved changes here aren't copied/);
  await ui.$('confirm-duplicate').fire('click');
  assert.ok(ui.calls.some(c => c[0] === 'duplicateChannel'));
  assert.match(ui.root.all, /happen right away and don't use Save channel/);
});
