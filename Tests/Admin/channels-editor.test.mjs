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
  get isConnected() { return !this.parent || (this.parent.isConnected && this.parent.children.includes(this)); }
  insertAdjacentHTML(_, html) { this.html += html; }
  setAttribute(k, v) { this.attrs[k] = v; }
  scrollIntoView() { this.scrolled = true; }
  focus() { this.focused = true; }
  showModal() { this.open = true; }
  close() { this.open = false; }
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

function setup({ detail, previews = () => ({ airings: [], timeZone: 'UTC' }), route = ['5'], empty = false, query,
  lineup, nextNumber = 106, renumber, withProgramming = false, saveFailure, skipped = false } = {}) {
  const calls = [], toasts = [], pickers = [], tagPickers = [], rules = [], navigations = [], modals = [];
  const root = new Element();
  const document = { getElementById: id => root.querySelector('#' + id) };
  const channelDetail = detail || {
    channel: { id: 5, number: 105, name: 'Holidays', favorite: false, orderMode: 'custom', groupIDs: [], logoURL: '/api/channels/5/logo' },
    entries: [SHOW, COLL], followCollectionOrder: true, programming: null, customLogoURL: null, hasUploadedLogo: false,
  };
  const channelSummaries = { channels: empty ? [] : [channelDetail.channel], groups: [] };
  const lineupData = lineup || { channels: channelSummaries.channels.map(channel => ({
    channel: { ...channel, entryCount: channelDetail.entries.length }, currentTitle: 'Holiday Special',
    hasScheduledMedia: true, missingEntries: 0, horizonSeconds: 7 * 86400,
  })), groups: [] };
  const api = {
    channels: async () => channelSummaries,
    channelLineup: async () => lineupData,
    nextChannelNumber: async () => ({ number: nextNumber }),
    renumber: async body => { calls.push(['renumber', body]); return renumber?.(body); },
    liveSettings: async () => ({ enabled: false }),
    channel: async id => { calls.push(['channel', id]); return structuredClone(channelDetail); },
    fillerFolders: async () => { calls.push(['fillerFolders']); return { folders: [] }; },
    fillerClips: async () => { calls.push(['fillerClips']); return { clips: [] }; },
    playout: async () => { calls.push(['playout']); return { today: '2026-11-21', timeZone: 'America/New_York' }; },
    upNext: async id => { calls.push(['upNext', id]); return previews({ upNext: true }); },
    preview: async body => { calls.push(['preview', body]); return previews(body); },
    timeline: async body => { calls.push(['timeline', body]); return {
      blocks: [], slots: [], date: body.date || '2026-11-21', timeZone: 'America/New_York',
      dayStart: '2026-11-21T05:00:00Z', dayEnd: '2026-11-22T05:00:00Z',
    }; },
    collection: async id => { calls.push(['collection', id]); return { summary: { title: 'Holiday Specials' }, plays: [{ itemID: 31 }, { itemID: 32 }], playCount: 2 }; },
    jellyfinCollection: async () => ({ title: 'J', items: [] }),
    createChannel: async body => { calls.push(['createChannel', body]); return { ...structuredClone(channelDetail), channel: { ...channelDetail.channel, id: 9 } }; },
    saveChannel: async (id, body) => {
      calls.push(['saveChannel', id, body]);
      const failure = saveFailure?.();
      if (failure) throw new Error(failure);
      return { ...structuredClone(channelDetail), channel: { ...channelDetail.channel, name: body.name } };
    },
    uploadLogo: async (id, file) => { calls.push(['uploadLogo', id, file.name]); return {}; },
    removeLogo: async id => { calls.push(['removeLogo', id]); return {}; },
    createGroup: async name => { calls.push(['createGroup', name]); return { id: 4, name, channelCount: 0 }; },
    duplicateChannel: async id => { calls.push(['duplicateChannel', id]); return { channel: { id: 11, number: 106, name: 'Holidays (copy)' } }; },
    deleteChannel: async id => { calls.push(['deleteChannel', id]); },
    liveStatus: async () => ({ status: null }),
  };
  const modules = ['entries.js', 'channel-lineup.js', 'schedule-timeline.js', 'channels.js'];
  if (withProgramming) modules.push('programming.js');
  const source = modules.map(name => readFileSync(new URL(`../../Public/src/${name}`, import.meta.url), 'utf8')
    .replace(/^import .*;\n/gm, '').replaceAll('export ', '')).join('\n');
  const window = { scrollY: 0, scrollTo: (_, y) => { window.scrollY = y; } };
  const renderChannels = runInNewContext(`${source}\nrenderChannels`, {
    api, document, structuredClone, JSON, Promise, Date, URLSearchParams, window,
    setTimeout: (fn) => setImmediate(fn), clearTimeout: clearImmediate, setInterval: () => 0, clearInterval: () => {},
    URL: { createObjectURL: f => `blob:${f.name}`, revokeObjectURL: u => calls.push(['revoke', u]) },
    confirm: () => assert.fail('the editor must not use confirm()'),
    h: s => String(s ?? '').replace(/[&<>"]/g, c => `&#${c.charCodeAt(0)};`),
    toast: m => toasts.push(m), formatRuntime: () => '30m', formatTime: () => '10:00',
    navigate: (path, query) => navigations.push(query ? [...path, query.toString()] : path),
    history: { replaceState: (_, __, url) => calls.push(['replaceURL', url]) },
    openPicker: o => pickers.push(o), openModal: (html) => { const modal = new Element(); modal.innerHTML = html; modals.push(modal); return modal; }, closeModal: () => {},
    KIND_LABELS: { series: 'Show', pcollection: 'Collection', movie: 'Movie' },
    openRuleEditor: o => rules.push(o),
    openJellyfinTagPicker: onChoose => tagPickers.push(onChoose),
    defaultProgramming: () => ({ mode: 'simple', templates: [], overrides: [] }),
    renderProgramming: (el) => { el.innerHTML = '<section class="panel"><h2>Schedule</h2></section>'; },
    renderSetup: (node, { channelCount, onSkip }) => {
      calls.push(['setup', node.attrs.id, channelCount]);
      node.innerHTML = '<button data-skip-setup>Skip for now</button>';
      node.querySelector('[data-skip-setup]').addEventListener('click', onSkip);
      return () => calls.push(['stopSetup']);
    },
    setupDismissed: () => skipped,
    setSetupDismissed: value => { skipped = value; },
  });
  let cleanup = renderChannels(root, route, new URLSearchParams(query));
  return { root, calls, toasts, pickers, tagPickers, rules, navigations, modals, window, stop: () => cleanup(),
    show: (path, search) => { cleanup(); cleanup = renderChannels(root, path, new URLSearchParams(search)); }, $: id => root.querySelector('#' + id) };
}

test('Channels home mounts authoring setup when the lineup is empty and disposes it on navigation', async () => {
  const ui = setup({ route: [], empty: true });
  await flush();
  assert.ok(ui.$('channels-layout').hidden);
  assert.ok(ui.$('new-channel').hidden);
  assert.equal(ui.$('channel-setup').hidden, false);
  assert.deepEqual(ui.calls, [['setup', 'channel-setup', 0]]);
  ui.stop();
  assert.deepEqual(ui.calls.at(-1), ['stopSetup']);
});

test('skipping leaves the ordinary empty lineup and can be resumed there or from Settings', async () => {
  const ui = setup({ route: [], empty: true });
  await flush();
  await ui.root.querySelector('[data-skip-setup]').fire('click');
  assert.ok(ui.$('channel-setup').hidden);
  assert.equal(ui.$('new-channel').hidden, false);
  assert.equal(ui.$('new-channel').focused, true);
  assert.deepEqual(ui.calls.at(-1), ['stopSetup']);
  ui.show([]);
  await flush();
  assert.ok(ui.$('channel-setup').hidden);
  await ui.root.querySelector('[data-resume-setup]').fire('click');
  assert.equal(ui.$('channel-setup').hidden, false);

  await ui.root.querySelector('[data-skip-setup]').fire('click');
  ui.show([], 'setup=resume');
  await flush();
  assert.equal(ui.$('channel-setup').hidden, false);
  assert.ok(ui.calls.some(call => call[0] === 'replaceURL' && call[1] === '#/channels'));
  ui.stop();
});

test('a guided first draft leads with shows and movies, and skipping preserves the draft', async () => {
  const ui = setup({ route: ['new'], query: 'setup=channel', empty: true });
  await flush();
  const paths = ui.$('start-paths');
  assert.match(ui.$('editor').all, /Create your first channel/);
  assert.deepEqual(paths.querySelector('details').querySelectorAll('[data-start]').map(b => b.dataset.start), ['collections', 'rule', 'tag']);
  await ui.root.querySelector('[data-start="series"]').fire('click');
  const picker = ui.pickers.at(-1);
  picker.owner.entries.push({ ...SHOW });
  picker.onChange();
  await ui.root.querySelector('[data-skip-channel-setup]').fire('click');
  assert.deepEqual([...ui.navigations.at(-1)], ['channels']);
  ui.show([]);
  await flush();
  assert.ok(ui.root.querySelector('a[href="#/channels/new"]'));
  ui.show(['new']);
  await flush();
  assert.match(ui.$('entries').all, /A Show/);
  await ui.$('save').fire('click');
  assert.deepEqual([...ui.navigations.at(-1)], ['channels', '9']);
  ui.stop();
});

test('Channels shows health, filters the lineup and restores the row and scroll after editing', async () => {
  const rows = [
    { channel: { id: 5, number: 105, name: 'Holidays', logoURL: '/logo', favorite: true, groupIDs: [2], entryCount: 2 },
      currentTitle: 'Winter movie', missingEntries: 1, hasScheduledMedia: true, horizonSeconds: 600 },
    { channel: { id: 8, number: 106, name: 'Empty', logoURL: '/logo', groupIDs: [], entryCount: 0 },
      currentTitle: null, missingEntries: 0, hasScheduledMedia: false, horizonSeconds: 0 },
  ];
  const ui = setup({ route: [], lineup: { channels: rows, groups: [{ id: 2, name: 'Movies' }] } });
  await flush();
  assert.deepEqual(ui.navigations, [], 'opening Channels shows the lineup before an editor');
  assert.match(ui.$('lineup-rows').text, /Winter movie.*1 missing entry.*Schedule running low/);
  assert.match(ui.$('lineup-rows').text, /Empty.*No entries/);
  const filter = ui.$('lineup-filter');
  filter.value = '2';
  await filter.fire('change');
  const search = ui.$('lineup-search');
  search.value = '10';
  await search.fire('input');
  assert.doesNotMatch(ui.$('lineup-rows').text, /Empty/);
  ui.window.scrollY = 220;
  await ui.root.querySelector('[data-open-channel="5"]').fire('click');
  ui.show(['5']);
  await flush();
  assert.ok(ui.$('back-to-lineup'));
  assert.equal(ui.window.scrollY, 0);
  ui.show([]);
  await flush();
  assert.equal(ui.$('lineup-search').value, '10');
  assert.equal(ui.$('lineup-filter').value, '2');
  assert.equal(ui.window.scrollY, 220);
  assert.ok(ui.root.querySelector('[data-open-channel="5"]').focused);
});

test('lineup duplication and renumbering require confirmation with the previewed moves', async () => {
  const move = { channelID: 5, name: 'Holidays', from: 105, to: 101 };
  const ui = setup({ route: [], renumber: ({ apply }) => ({ applied: apply, changes: [move] }) });
  await flush();
  await ui.$('rn-preview').fire('click');
  await ui.$('rn-apply').fire('click');
  assert.deepEqual(JSON.parse(JSON.stringify(ui.calls[1][1].expected)), [{ channelID: 5, from: 105, to: 101 }]);
  assert.match(ui.$('rn-result').text, /refresh guide data and review channel mappings/);
  await ui.root.querySelector('[data-duplicate-channel="5"]').fire('click');
  assert.equal(ui.calls.some(([action]) => action === 'duplicateChannel'), false);
  await ui.modals.at(-1).querySelector('[data-confirm-duplicate]').fire('click');
  assert.equal(ui.calls.some(([action]) => action === 'duplicateChannel'), true);
  assert.deepEqual([...ui.navigations.at(-1)], ['channels', '11']);
});

test('new channel suggests the current server number and lets Save allocate it', async () => {
  const ui = setup({ route: ['new'], nextNumber: 4 });
  await flush();
  assert.equal(ui.$('f-number').attrs.placeholder, '4');
  assert.equal(ui.$('f-number').value, '');
  await ui.$('f-name').fire('input', { target: { value: 'Automatic number' } });
  await ui.$('save').fire('click');
  assert.equal(ui.calls.find(([action]) => action === 'createChannel')[1].number, null);
  const full = setup({ route: ['new'], nextNumber: null });
  await flush();
  assert.match(full.$('editor').all, /All channel numbers from 1 to 999 are in use/);
});

test('saving the first channel highlights Watch in Jellyfin on the saved channel', async () => {
  const ui = setup({ route: ['new'], empty: true });
  await flush();
  assert.ok(ui.$('watch-in-jellyfin').hidden);
  await ui.root.querySelector('[data-start="series"]').fire('click');
  const picker = ui.pickers.at(-1);
  picker.owner.entries.push({ ...SHOW });
  picker.onChange();
  await ui.$('save').fire('click');
  assert.deepEqual([...ui.navigations.at(-1)], ['channels', '9', 'watch=jellyfin']);
  const saved = setup({ query: 'watch=jellyfin' });
  await flush();
  assert.equal(saved.$('first-channel-saved').hidden, false);
  assert.equal(saved.$('first-channel-watch').hidden, false);
  assert.ok(saved.$('first-channel-saved').querySelector('a[href="#/channels"]'));
  assert.equal(saved.$('watch-in-jellyfin').hidden, false);
  assert.equal(saved.$('watch-in-jellyfin').attrs.href, '#/settings?section=integrations-panel');
  ui.stop();
  saved.stop();
});

test('a first channel without scheduled media points to the editor beside the saved notice', async () => {
  const ui = setup({ query: 'watch=jellyfin', lineup: {
    channels: [{ channel: { id: 5 }, hasScheduledMedia: false }], groups: [],
  } });
  await flush();
  assert.match(ui.$('first-channel-status').text, /Nothing playable is scheduled yet/);
  assert.equal(ui.$('first-channel-watch').hidden, true);
  assert.equal(ui.$('first-channel-content').hidden, false);
  await ui.$('first-channel-content').fire('click');
  assert.equal(ui.$('add-content').focused, true);
  ui.stop();
});

test('editor is organized Content → Playback → Schedule → Appearance with a persistent save bar', async () => {
  const ui = setup();
  await flush();
  const html = ui.root.all;
  const order = ['id="savebar"', 'id="sec-content"', 'id="sec-playback"', 'id="sec-schedule"', 'id="sec-appearance"'].map(s => html.indexOf(s));
  assert.ok(order.every(i => i >= 0), 'all sections render');
  assert.deepEqual([...order].sort((a, b) => a - b), order, 'sections appear in workflow order');
  assert.deepEqual(ui.root.querySelectorAll('[data-jump]').map(b => b.dataset.jump), ['sec-content', 'sec-playback', 'sec-schedule', 'sec-appearance']);
  assert.equal(ui.$('schedule-preview').tag, 'dialog');
  assert.ok(ui.$('sec-schedule').querySelector('#programming'));
  assert.ok(ui.$('schedule-preview').querySelector('[data-preview-date]'));
  assert.ok(ui.$('channel-switcher'));
  assert.match(html, /id="save">Save channel</);
  assert.match(html, /id="revert">Discard unsaved changes</);
  assert.match(ui.$('save-note').text, /Name, number, groups, favorite and logo changes keep the current schedule/);
  assert.match(ui.$('save-note').text, /Programming changes take effect after the current program and its filler break/);
  await ui.root.querySelector('[data-jump="sec-appearance"]').fire('click');
  assert.equal(ui.$('sec-appearance').scrolled, true);
});

test('a new channel offers optional starting paths using the existing picker and rule editor', async () => {
  const ui = setup({ route: ['new'] });
  await flush();
  assert.deepEqual(ui.root.querySelectorAll('[data-start]').map(b => b.dataset.start), ['series', 'movie', 'collections', 'rule', 'tag']);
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

test('starting a channel from tags keeps existing draft edits and uses the normal Save boundary', async () => {
  const ui = setup({ route: ['new'] });
  await flush();
  ui.$('f-name').value = 'My existing draft';
  await ui.$('f-name').fire('input');
  await ui.root.querySelector('[data-start="tag"]').fire('click');
  const rule = { match: 'all', rows: [{ field: 'label', op: 'all', value: ['Retro', 'Family'] }] };
  ui.tagPickers.at(-1)({ rule, types: ['movie', 'show'], summary: 'Label is Retro and Family' });
  assert.equal(ui.$('f-name').value, 'My existing draft');
  assert.match(ui.$('entries').text, /Smart Rule/);
  await ui.root.querySelector('[data-edit-rule]').fire('click');
  assert.equal(ui.rules.at(-1).rule, rule);
  assert.ok(!ui.calls.some(([method]) => method === 'createChannel'));
  await ui.$('save').fire('click');
  const body = ui.calls.find(([method]) => method === 'createChannel')[1];
  assert.equal(body.name, 'My existing draft');
  assert.deepEqual(JSON.parse(JSON.stringify(body.entries)), [{ kind: 'rule', refID: 0, rule, ruleTypes: ['movie', 'show'] }]);
});

test('a saved channel rule with a retired Watched condition is flagged for repair and saved unchanged by unrelated edits', async () => {
  const retired = { kind: 'rule', refID: 0, rule: { match: 'all', rows: [], expr: 'GENRE "Comedy" AND UNWATCHED' }, ruleTypes: ['movie'],
    title: 'Smart Rule', subtitle: 'Comedy, unwatched', status: 'ok' };
  const backend = { kind: 'rule', refID: 0, rule: { match: 'all', rows: [{ field: 'genre', op: 'any', value: ['Drama'] }] }, ruleTypes: ['movie'],
    title: 'Smart Rule', status: 'ok', ruleError: 'This rule uses a retired condition.' };
  const ui = setup({ detail: {
    channel: { id: 5, number: 105, name: 'Holidays', favorite: false, orderMode: 'custom', groupIDs: [], logoURL: '/api/channels/5/logo' },
    entries: [SHOW, retired, backend], followCollectionOrder: true, programming: null, customLogoURL: null, hasUploadedLogo: false,
  } });
  await flush();
  const badges = ui.root.querySelectorAll('[data-rule-repair]');
  assert.equal(badges.length, 2);
  assert.match(badges[0].attrs.title, /retired Watched or Unwatched condition/);
  assert.equal(badges[1].attrs.title, 'This rule uses a retired condition.');
  ui.$('f-name').value = 'Renamed';
  await ui.$('f-name').fire('input');
  await ui.$('save').fire('click');
  const body = ui.calls.find(([method]) => method === 'saveChannel')[2];
  assert.deepEqual(JSON.parse(JSON.stringify(body.entries[1])), { kind: 'rule', refID: 0, rule: retired.rule, ruleTypes: ['movie'] });
});

test('Preview lists saved airings and marks collection blocks while following collection order', async () => {
  const previews = () => ({ timeZone: 'UTC', airings: [
    airing(1, 'A Show', { subtitle: 'S1E1' }), airing(0, 'Break', { airingKind: 'filler' }),
    airing(31, 'Special One'), airing(32, 'Special Two'), airing(2, 'A Show', { subtitle: 'S1E2' }),
  ] });
  const ui = setup({ previews });
  await flush();
  assert.ok(!ui.calls.some(c => c[0] === 'upNext' || c[0] === 'timeline'), 'forecasts are loaded when requested');
  await ui.$('open-preview').fire('click');
  await flush();
  const panel = ui.$('schedule-preview');
  const list = panel.querySelector('[data-preview-body]');
  assert.match(list.all, /Collection · Holiday Specials/);
  assert.equal(list.querySelectorAll('li').filter(li => li.attrs.class === 'ch-block').length, 1, 'consecutive items share one block');
  assert.match(list.all, /Break/, 'the consolidated list includes filler');
  assert.match(panel.querySelector('[data-preview-context]').textContent, /Saved · Scheduled/);
  assert.ok(ui.calls.some(c => c[0] === 'upNext'), 'clean saved channel uses stored airings');

  const follow = ui.$('f-follow'); follow.checked = false;
  await follow.fire('change', { target: { checked: false } });
  await flush();
  assert.doesNotMatch(list.all, /Collection · Holiday Specials/);
  assert.match(list.all, /mixed into the channel's order/);
  assert.match(panel.querySelector('[data-preview-context]').textContent, /Draft · Forecast/);
});

test('selected date shares one forecast between list and timeline, with the server time zone', async () => {
  const ui = setup();
  await flush();
  await ui.$('open-preview').fire('click');
  await flush();
  const panel = ui.$('schedule-preview');
  const date = panel.querySelector('[data-preview-date]');
  date.value = '2026-11-22';
  await date.fire('change');
  await flush();
  await panel.querySelector('[data-preview-timeline]').fire('click');
  await flush();
  await panel.querySelector('[data-preview-list]').fire('click');
  await flush();
  const requests = ui.calls.filter(([action]) => action === 'timeline');
  assert.equal(requests.length, 1);
  assert.equal(requests[0][1].date, '2026-11-22');
  assert.deepEqual(JSON.parse(JSON.stringify(requests[0][1].entries)), [{ kind: 'series', refID: 7 }, { kind: 'pcollection', refID: 3 }]);
  assert.match(panel.querySelector('[data-preview-context]').textContent, /Saved · Forecast · 2026-11-22 · America\/New_York/);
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

test('editor reuses schedule references and only refreshes on scheduling changes', async () => {
  const ui = setup({ withProgramming: true });
  const relevant = new Set(['fillerFolders', 'fillerClips', 'playout', 'upNext', 'preview', 'timeline']);
  const requests = () => ui.calls.map(([name]) => name).filter(name => relevant.has(name));
  await flush();
  assert.deepEqual(requests(), ['fillerFolders', 'fillerClips', 'playout']);
  await ui.$('open-preview').fire('click');
  await flush();
  const panel = ui.$('schedule-preview');
  const context = panel.querySelector('[data-preview-context]');
  await ui.$('f-name').fire('input', { target: { value: 'Renamed' } });
  await flush();
  assert.match(ui.$('status').text, /Unsaved changes/);
  assert.match(context.textContent, /Saved · Scheduled/);
  assert.deepEqual(requests().slice(3), ['upNext']);

  const date = panel.querySelector('[data-preview-date]');
  for (const value of ['2026-11-22', '2026-11-23', '2026-11-23']) {
    date.value = value;
    await date.fire('change');
  }
  await flush();
  assert.deepEqual(requests().slice(3), ['upNext', 'timeline']);
  assert.equal(ui.calls.find(([name]) => name === 'timeline')[1].date, '2026-11-23');

  const compare = ui.$('order-compare');
  compare.open = true;
  await compare.fire('toggle');
  await flush();
  const beforeEdit = requests().length;
  assert.equal(requests().slice(5).filter(name => name === 'preview').length, 7);
  await ui.$('add-content').fire('click');
  const picker = ui.pickers.at(-1);
  picker.owner.entries.push({ kind: 'movie', refID: 40, title: 'Fixture movie', status: 'ok' });
  picker.onChange();
  await flush();
  assert.deepEqual(requests().slice(beforeEdit), ['timeline']);
  assert.match(context.textContent, /Draft · Forecast/);
  assert.match(ui.$('order-compare-body').text, /Run comparison/);

  await ui.$('f-number').fire('input', { target: { value: '106' } });
  await flush();
  assert.deepEqual(requests().slice(beforeEdit), ['timeline']);
  await ui.$('refresh-order-compare').fire('click');
  await flush();
  assert.equal(requests().slice(beforeEdit + 1).filter(name => name === 'preview').length, 7);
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

test('a failed Save stays beside Save through edits and clears on retry', async () => {
  let fail = true;
  const ui = setup({ saveFailure: () => fail ? 'Give each day plan a name.' : null });
  await flush();
  ui.$('f-name').value = 'Holiday Movies';
  await ui.$('f-name').fire('input');
  await ui.$('save').fire('click');
  assert.equal(ui.$('save-error').hidden, false);
  assert.match(ui.$('save-error').textContent, /Give each day plan a name/);
  ui.$('f-name').value = 'Holiday Favorites';
  await ui.$('f-name').fire('input');
  assert.equal(ui.$('save-error').hidden, false);
  assert.equal(ui.$('save').disabled, false);
  fail = false;
  await ui.$('save').fire('click');
  assert.equal(ui.$('save-error').hidden, true);
  assert.match(ui.$('status').all, /All changes saved/);
  assert.equal(ui.calls.filter(([call]) => call === 'saveChannel').length, 2);
});
