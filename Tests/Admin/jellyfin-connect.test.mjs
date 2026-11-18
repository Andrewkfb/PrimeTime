// Jellyfin connection UI: Library checklist forms, Settings panel and the api.js helpers they use.
import assert from 'node:assert/strict';
import test from 'node:test';
import { Element, load, plain, tick } from './fixture.mjs';

// MARK: api.js

function realAPI(fetch) {
  return load(['api.js'], { fetch, setTimeout, Date, URLSearchParams, JSON, Promise, Error }, 'api');
}
const reply = (status, body) => ({ ok: status < 400, status, text: async () => JSON.stringify(body), json: async () => body });

test('mutating setup calls send X-PrimeTime-Setup; reads do not', async () => {
  const calls = [];
  const api = realAPI(async (path, options) => { calls.push({ path, ...options }); return reply(200, { ok: true }); });
  await api.connectJellyfin({ url: 'http://j:8096', apiKey: 'k' });
  await api.setViewer({ userId: 'u', password: '' });
  await api.disconnectJellyfin();
  await api.jellyfinConnection();
  await api.jellyfinUsers();
  assert.deepEqual(calls.map(c => [c.method, c.path]), [
    ['POST', '/api/setup/jellyfin'], ['POST', '/api/setup/jellyfin/viewer'], ['DELETE', '/api/setup/jellyfin'],
    ['GET', '/api/setup/jellyfin'], ['GET', '/api/setup/jellyfin/users']]);
  assert.deepEqual(calls.slice(0, 3).map(c => c.headers['X-PrimeTime-Setup']), ['1', '1', '1']);
  assert.equal(calls[3].headers['X-PrimeTime-Setup'], undefined);
  assert.equal(calls[4].headers['X-PrimeTime-Setup'], undefined);
  assert.deepEqual(JSON.parse(calls[0].body), { url: 'http://j:8096', apiKey: 'k' });
});

test('waitForServer polls /health through failures until status ok', async () => {
  let n = 0;
  const api = realAPI(async path => {
    assert.equal(path, '/health');
    n += 1;
    if (n === 1) throw new TypeError('connection refused');
    if (n === 2) return reply(503, {});
    if (n === 3) return reply(200, { status: 'starting' });
    return reply(200, { status: 'ok' });
  });
  await api.waitForServer({ initialDelay: 0, interval: 1, timeout: 5000 });
  assert.equal(n, 4);
  await assert.rejects(realAPI(async () => { throw new Error('down'); }).waitForServer({ initialDelay: 0, interval: 1, timeout: 20 }), /taking longer/);
});

test('API errors surface the server message', async () => {
  const api = realAPI(async () => reply(401, { error: { message: 'Jellyfin rejected that username or password.' } }));
  await assert.rejects(api.connectJellyfin({ url: 'x', username: 'a', password: 'b' }), /rejected that username/);
});

// MARK: Library checklist

async function checklist(overrides = {}, apiOverrides = {}) {
  const state = { source: 'none', url: null, viewerUserId: null, viewerName: null, connected: false, credential: 'not configured', synced: false, ...overrides };
  const calls = [], root = new Element();
  const api = {
    library: async () => ({ sync: { lastSuccessAt: state.synced ? '2026-11-10' : null } }),
    systemStatus: async () => ({ playbackCredential: state.credential }),
    channels: async () => ({ channels: [] }),
    setup: async () => ({ tvConnected: false }),
    testConnection: async () => ({ ok: state.connected, message: state.message || '' }),
    jellyfinConnection: async () => ({ source: state.source, url: state.url, apiKeySaved: state.source !== 'none', viewerUserId: state.viewerUserId, viewerName: state.viewerName }),
    jellyfinUsers: async () => ({ users: state.users || [] }),
    connectJellyfin: async body => { calls.push(['connect', body]); },
    setViewer: async body => { calls.push(['viewer', body]); },
    waitForServer: async () => { calls.push(['wait']); },
    ...apiOverrides,
  };
  const events = [];
  root.dispatchEvent = event => events.push(event.type);
  const renderSetup = load(['jellyfin-connect.js', 'setup.js'], { api, toast() {}, location: { origin: 'http://tv' }, Event, setTimeout: () => 1, clearTimeout() {} }, 'renderSetup');
  const stop = renderSetup(root);
  await tick(); await tick();
  stop();
  return { root, calls, events, state };
}

const fill = (root, values) => { for (const [name, value] of Object.entries(values)) root.querySelector(`[name="${name}"]`).value = value; };

test('connect form is shown when nothing is connected', async () => {
  const { root } = await checklist();
  const form = root.querySelector('form');
  assert.ok(form);
  assert.equal(form.querySelector('[name="url"]').attrs.type, 'url');
  assert.equal(form.querySelector('[name="url"]').attrs.placeholder, 'http://192.168.1.50:8096');
  assert.equal(form.querySelector('[name="password"]').attrs.autocomplete, 'new-password');
  assert.equal(form.querySelector('[name="apiKey"]').attrs.autocomplete, 'off');
  assert.match(root.all, /Jellyfin admin username/);
  assert.match(root.all, /Have an API key instead\?/);
  assert.match(root.all, /not localhost/);
  assert.match(root.all, /password is not stored/);
  assert.doesNotMatch(root.all, /JELLYFIN_URL/);
  assert.ok(root.querySelector('[data-jf-status]').attrs['aria-live']);
});

test('submitting posts the credentials, polls for the restart, clears secrets and keeps the address', async () => {
  const { root, calls, events } = await checklist();
  const form = root.querySelector('form');
  fill(root, { url: '192.168.1.50:8096', username: 'admin', password: 's3cret' });
  await form.fire('submit');
  assert.deepEqual(calls.map(c => c[0]), ['connect', 'wait']);
  assert.deepEqual(plain(calls[0][1]), { url: 'http://192.168.1.50:8096', username: 'admin', password: 's3cret' });
  assert.equal(root.querySelector('[name="password"]').value, '');
  assert.equal(root.querySelector('[name="url"]').value, 'http://192.168.1.50:8096');
  assert.ok(events.includes('jellyfinchanged'));
});

test('while connecting the button is disabled and progress is announced; password is cleared immediately', async () => {
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const { root } = await checklist({}, { connectJellyfin: async () => gate });
  const form = root.querySelector('form'), password = root.querySelector('[name="password"]');
  fill(root, { url: 'http://j:8096', username: 'admin', password: 's3cret' });
  const pending = form.fire('submit');
  await tick();
  assert.equal(password.value, '');
  assert.equal(form.querySelector('button').disabled, true);
  assert.match(form.querySelector('[data-jf-status]').text, /Connecting… PrimeTime is restarting its connection/);
  release();
  await pending;
  assert.equal(form.querySelector('button').disabled, false);
  assert.match(form.querySelector('[data-jf-status]').text, /Connected to Jellyfin/);
});

test('an API key submits {url, apiKey} only', async () => {
  const { root, calls } = await checklist();
  fill(root, { url: 'http://j:8096', username: 'ignored', password: 'ignored', apiKey: 'abc123' });
  await root.querySelector('form').fire('submit');
  assert.deepEqual(plain(calls[0]), ['connect', { url: 'http://j:8096', apiKey: 'abc123' }]);
  assert.equal(root.querySelector('[name="apiKey"]').value, '');
  assert.equal(root.querySelector('[name="password"]').value, '');
});

test('server errors are shown inline; the address stays and secrets are cleared', async () => {
  const { root, calls } = await checklist({}, { connectJellyfin: async () => { throw new Error('Jellyfin rejected that username or password.'); } });
  const form = root.querySelector('form');
  fill(root, { url: 'http://j:8096', username: 'admin', password: 'wrong' });
  await form.fire('submit');
  const status = form.querySelector('[data-jf-status]');
  assert.match(status.text, /rejected that username or password/);
  assert.match(status.className, /error/);
  assert.equal(root.querySelector('[name="url"]').value, 'http://j:8096');
  assert.equal(root.querySelector('[name="password"]').value, '');
  assert.equal(form.querySelector('button').disabled, false);
  assert.deepEqual(calls, []);
});

test('missing address or username is reported without sending anything', async () => {
  const { root, calls } = await checklist();
  const form = root.querySelector('form');
  await form.fire('submit');
  assert.match(form.querySelector('[data-jf-status]').text, /address of your Jellyfin server/);
  fill(root, { url: 'http://j:8096' });
  await form.fire('submit');
  assert.match(form.querySelector('[data-jf-status]').text, /username/);
  assert.deepEqual(calls, []);
});

test('environment source shows read-only guidance and no forms', async () => {
  const { root } = await checklist({ source: 'environment', connected: false });
  assert.equal(root.querySelector('form'), null);
  assert.match(root.all, /Configured by container environment variables\./);
  assert.match(root.all, /JELLYFIN_URL/);
});

test('environment source with a connection only mentions the steps still incomplete', async () => {
  const { root } = await checklist({ source: 'environment', connected: true, credential: 'missing' });
  assert.equal(root.querySelector('form'), null);
  assert.match(root.all, /JELLYFIN_PLAYBACK_TOKEN/);
  assert.doesNotMatch(root.all, /JELLYFIN_API_KEY/);
});

const users = [
  { id: 'a', name: 'Admin', isAdministrator: true },
  { id: 'b', name: 'Living Room', isAdministrator: false },
  { id: 'c', name: 'Kids', isAdministrator: false },
];

test('playback step lists only non-admin users, preselects the saved one and posts the choice', async () => {
  const { root, calls } = await checklist({ source: 'saved', url: 'http://j:8096', connected: true, credential: 'missing', users, viewerUserId: 'c' });
  const select = root.querySelector('select');
  assert.deepEqual(select.querySelectorAll('option').map(o => o.attrs.value), ['b', 'c']);
  assert.doesNotMatch(select.all, /Admin/);
  assert.equal(select.value, 'c');
  assert.match(root.all, /leave empty if they have none/);
  assert.match(root.all, /watch history/);
  assert.equal(root.querySelector('[name="url"]'), null);
  fill(root, { password: 'pw' });
  const form = root.querySelector('form');
  await form.fire('submit');
  assert.deepEqual(plain(calls[0]), ['viewer', { userId: 'c', password: 'pw' }]);
  assert.equal(root.querySelector('[name="password"]').value, '');
  assert.equal(form.querySelector('button').attrs.type, 'submit');
  assert.match(root.all, /Enable TV playback/);
});

test('playback step with only admin users explains how to create one and shows no form', async () => {
  const { root } = await checklist({ source: 'saved', url: 'http://j:8096', connected: true, credential: 'missing', users: [users[0]] });
  assert.equal(root.querySelector('form'), null);
  assert.match(root.all, /Create a regular \(non-admin\) user in Jellyfin → Dashboard → Users, then reload this page\./);
});

test('user list failure is explained instead of breaking the checklist', async () => {
  const { root } = await checklist({ source: 'saved', url: 'http://j:8096', connected: true, credential: 'missing' },
    { jellyfinUsers: async () => { throw new Error('Not connected yet.'); } });
  assert.match(root.all, /Couldn't load Jellyfin users: Not connected yet\./);
  assert.equal(root.hidden, false);
});

test('a half-typed form is not replaced by the periodic refresh', async () => {
  const timers = [], root = new Element();
  const base = { library: async () => ({ sync: { lastSuccessAt: null } }), systemStatus: async () => ({ playbackCredential: 'not configured' }),
    channels: async () => ({ channels: [] }), setup: async () => ({ tvConnected: false }), testConnection: async () => ({ ok: false }),
    jellyfinConnection: async () => ({ source: 'none', url: null }) };
  const renderSetup = load(['jellyfin-connect.js', 'setup.js'], { api: base, toast() {}, location: { origin: 'http://tv' }, Event, setTimeout: fn => timers.push(fn), clearTimeout() {} }, 'renderSetup');
  renderSetup(root);
  await tick(); await tick();
  const form = root.querySelector('form');
  fill(root, { url: 'http://j' });
  await form.fire('input');
  timers.at(-1)();
  await tick(); await tick();
  assert.equal(root.querySelector('form'), form);
  assert.equal(root.querySelector('[name="url"]').value, 'http://j');
});

// MARK: Settings panel

async function panel(info, { confirmAnswer = true } = {}) {
  const calls = [], el = new Element();
  const api = {
    jellyfinConnection: async () => info,
    jellyfinUsers: async () => ({ users }),
    disconnectJellyfin: async () => { calls.push('disconnect'); },
    connectJellyfin: async body => { calls.push(['connect', body]); },
    waitForServer: async () => { calls.push('wait'); },
  };
  const confirms = [];
  const render = load(['jellyfin-connect.js'], { api, toast() {}, confirm: message => { confirms.push(message); return confirmAnswer; } }, 'renderConnectionPanel');
  await render(el);
  return { el, calls, confirms, render };
}

test('settings panel for a saved connection offers change and disconnect', async () => {
  const { el, calls, confirms } = await panel({ source: 'saved', url: 'http://j:8096', apiKeySaved: true, viewerUserId: 'b', viewerName: 'Living Room' });
  assert.match(el.text, /Saved in PrimeTime/);
  assert.match(el.text, /http:\/\/j:8096/);
  assert.match(el.text, /Living Room/);
  assert.ok(el.querySelector('[data-jf-change]'));
  const disconnect = el.querySelector('[data-jf-disconnect]');
  assert.ok(disconnect);
  assert.match(el.text, /Change connection/);
  assert.match(el.text, /Disconnect/);
  await disconnect.fire('click');
  assert.equal(confirms.length, 1);
  assert.match(confirms[0], /TVs stop working/);
  assert.deepEqual(calls, ['disconnect', 'wait']);
});

test('declining the confirmation leaves the connection alone', async () => {
  const { el, calls } = await panel({ source: 'saved', url: 'http://j', viewerName: null }, { confirmAnswer: false });
  await el.querySelector('[data-jf-disconnect]').fire('click');
  assert.deepEqual(calls, []);
});

test('Change connection reveals the connect form with the current address', async () => {
  const { el } = await panel({ source: 'saved', url: 'http://j:8096', viewerName: null });
  assert.equal(el.querySelector('form'), null);
  await el.querySelector('[data-jf-change]').fire('click');
  assert.equal(el.querySelector('[name="url"]').value, 'http://j:8096');
});

test('Change TV playback user lists only non-admin users', async () => {
  const { el } = await panel({ source: 'saved', url: 'http://j', viewerUserId: 'b', viewerName: 'Living Room' });
  await el.querySelector('[data-jf-viewer]').fire('click');
  await tick(); // the user list loads in the background
  assert.deepEqual(el.querySelector('select').querySelectorAll('option').map(o => o.attrs.value), ['b', 'c']);
  assert.equal(el.querySelector('select').value, 'b');
});

test('settings panel for environment configuration has no buttons or forms', async () => {
  const { el } = await panel({ source: 'environment', url: 'http://j:8096', apiKeySaved: true, viewerUserId: null, viewerName: null });
  assert.match(el.text, /Container environment variables/);
  assert.match(el.text, /edit the container's variables/);
  assert.equal(el.querySelector('button'), null);
  assert.equal(el.querySelector('form'), null);
});

test('settings panel when not connected offers connecting but never disconnect', async () => {
  const { el } = await panel({ source: 'none', url: null, apiKeySaved: false, viewerUserId: null, viewerName: null });
  assert.match(el.text, /Not connected/);
  assert.ok(el.querySelector('[data-jf-change]'));
  assert.equal(el.querySelector('[data-jf-disconnect]'), null);
});
