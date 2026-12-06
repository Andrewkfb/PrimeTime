// Jellyfin connection UI: channel setup forms, Settings panel and the api.js helpers they use.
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
  await api.setPersonalAccount(null);
  await api.disconnectJellyfin();
  await api.jellyfinConnection();
  await api.jellyfinUsers();
  assert.deepEqual(calls.map(c => [c.method, c.path]), [
    ['POST', '/api/setup/jellyfin'], ['POST', '/api/setup/jellyfin/viewer'], ['PUT', '/api/setup/jellyfin/personal-account'], ['DELETE', '/api/setup/jellyfin'],
    ['GET', '/api/setup/jellyfin'], ['GET', '/api/setup/jellyfin/users']]);
  assert.deepEqual(calls.map(c => c.headers['X-PrimeTime-Setup']), ['1', '1', '1', '1', undefined, undefined]);
  assert.deepEqual(JSON.parse(calls[0].body), { url: 'http://j:8096', apiKey: 'k' });
  assert.deepEqual(JSON.parse(calls[2].body), { userId: null });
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
    connectJellyfin: async body => {
      calls.push(['connect', body]);
      Object.assign(state, { source: 'saved', url: body.url, connected: true });
    },
    setViewer: async body => { calls.push(['viewer', body]); },
    waitForServer: async () => { calls.push(['wait']); },
    ...apiOverrides,
  };
  const events = [];
  root.dispatchEvent = event => events.push(event.type);
  const renderSetup = load(['jellyfin-connect.js', 'setup.js'], { api, toast() {}, location: { origin: 'http://tv' }, Event, setTimeout: () => 1, clearTimeout() {} }, 'renderSetup');
  renderSetup(root);
  await tick(); await tick();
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
  assert.match(root.all, /password once.*discards it/);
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
  assert.equal(form.querySelector('[name="password"]').value, '');
  assert.equal(form.querySelector('[name="url"]').value, 'http://192.168.1.50:8096');
  assert.equal(root.querySelector('form'), null);
  assert.ok(root.querySelector('[data-setup-sync]'));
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
  const form = root.querySelector('form');
  fill(root, { url: 'http://j:8096', username: 'ignored', password: 'ignored', apiKey: 'abc123' });
  await form.fire('submit');
  assert.deepEqual(plain(calls[0]), ['connect', { url: 'http://j:8096', apiKey: 'abc123' }]);
  assert.equal(form.querySelector('[name="apiKey"]').value, '');
  assert.equal(form.querySelector('[name="password"]').value, '');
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

test('environment source with a connection keeps playback guidance out of authoring', async () => {
  const { root } = await checklist({ source: 'environment', connected: true, credential: 'missing' });
  assert.equal(root.querySelector('form'), null);
  assert.doesNotMatch(root.all, /JELLYFIN_PLAYBACK_TOKEN/);
  assert.doesNotMatch(root.all, /JELLYFIN_API_KEY/);
});

const users = [
  { id: 'a', name: 'Admin', isAdministrator: true },
  { id: 'b', name: 'Living Room', isAdministrator: false },
  { id: 'c', name: 'Kids', isAdministrator: false },
];

// MARK: Settings panel

async function panel(info, { confirmAnswer = true, listUsers = async () => ({ users }) } = {}) {
  const calls = [], el = new Element();
  const api = {
    jellyfinConnection: async () => info,
    jellyfinUsers: listUsers,
    setViewer: async body => { calls.push(['viewer', body]); },
    setPersonalAccount: async id => { calls.push(['personal', id]); },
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
  assert.match(confirms[0], /Sync and playback pause/);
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

test('the legacy playback user stays in a collapsed Settings disclosure, outside the primary connection controls', async () => {
  const { el } = await panel({ source: 'saved', url: 'http://j', viewerUserId: 'c', viewerName: 'Kids' });
  const legacy = el.querySelector('[data-jf-legacy]');
  assert.equal(legacy.tag, 'details');
  assert.equal('open' in legacy.attrs, false);
  assert.ok(legacy.querySelector('[data-jf-viewer]'), 'the legacy control lives inside the disclosure');
  assert.match(el.text, /Setup no longer asks for it/);
  const primary = el.querySelector('div[class="field-row"]');
  assert.deepEqual(primary.querySelectorAll('button').map(b => Object.keys(b.attrs).find(k => k.startsWith('data-jf-'))),
    ['data-jf-change', 'data-jf-personal-account', 'data-jf-disconnect']);
});

test('Settings lists only regular playback users, preselects the saved user and submits the new choice', async () => {
  const { el, calls } = await panel({ source: 'saved', url: 'http://j', viewerUserId: 'c', viewerName: 'Kids' });
  assert.match(el.text, /Legacy playback user Kids/);
  await el.querySelector('[data-jf-viewer]').fire('click');
  await tick();
  const select = el.querySelector('select');
  assert.deepEqual(select.querySelectorAll('option').map(o => o.attrs.value), ['b', 'c']);
  assert.equal(select.value, 'c');
  select.value = 'b';
  fill(el, { password: 'pw' });
  const form = el.querySelector('form');
  assert.match(el.text, /Save playback user/);
  await form.fire('submit');
  assert.deepEqual(plain(calls[0]), ['viewer', { userId: 'b', password: 'pw' }]);
  assert.equal(form.querySelector('[name="password"]').value, '');
});

test('Settings offers recovery when regular playback users are absent or fail to load', async () => {
  let attempts = 0;
  const listUsers = async () => {
    attempts += 1;
    if (attempts === 1) throw new Error('Could not reach Jellyfin.');
    return { users: [users[0]] };
  };
  const { el } = await panel({ source: 'saved', url: 'http://j', viewerUserId: null }, { listUsers });
  await el.querySelector('[data-jf-viewer]').fire('click');
  await tick();
  assert.match(el.text, /Select the legacy playback user button to retry/);
  await el.querySelector('[data-jf-viewer]').fire('click');
  await tick();
  assert.equal(el.querySelector('form'), null);
  assert.match(el.text, /Create a regular \(non-admin\) user in Jellyfin → Dashboard → Users/);
});

test('personal data picker includes admin and metadata-only choices without a password', async () => {
  const { el, calls } = await panel({ source: 'saved', viewerName: 'Kids', personalUserId: 'b', personalName: 'Living Room' });
  await el.querySelector('[data-jf-personal-account]').fire('click');
  await tick();
  const select = el.querySelector('select');
  assert.deepEqual(select.querySelectorAll('option').map(o => o.attrs.value), ['', 'a', 'b', 'c']);
  assert.equal(select.value, 'b');
  assert.equal(el.querySelector('[name="password"]'), null);
  select.value = 'a';
  await el.querySelector('form').fire('submit');
  assert.deepEqual(calls[0], ['personal', 'a']);
  await el.querySelector('[data-jf-personal-account]').fire('click');
  await tick();
  el.querySelector('select').value = '';
  await el.querySelector('form').fire('submit');
  assert.deepEqual(calls[2], ['personal', null]);
});

test('personal data guidance distinguishes the selected account, pending sync and no account', () => {
  const describe = load(['jellyfin-connect.js'], {}, 'personalDataSource');
  assert.match(describe({ source: 'saved', personalName: 'Living Room' }), /synced for Living Room/);
  assert.match(describe({ source: 'saved', personalDataState: 'pending' }), /finishes syncing/);
  assert.match(describe({ source: 'environment' }), /JELLYFIN_PERSONAL_USER_ID/);
  assert.match(describe({ source: 'saved' }), /Select a Jellyfin account/);
});

test('settings panel for environment configuration has no buttons or forms', async () => {
  const { el } = await panel({ source: 'environment', url: 'http://j:8096', apiKeySaved: true, viewerUserId: null, viewerName: null });
  assert.match(el.text, /Container environment variables/);
  assert.match(el.text, /JELLYFIN_PERSONAL_USER_ID/);
  assert.doesNotMatch(el.text, /JELLYFIN_PLAYBACK_TOKEN/, 'environment installs are not asked for a playback token');
  assert.equal(el.querySelector('button'), null);
  assert.equal(el.querySelector('form'), null);
  const legacy = await panel({ source: 'environment', url: 'http://j:8096', viewerUserId: 'c', viewerName: 'Kids' });
  assert.match(legacy.el.text, /Legacy playback user: Kids through JELLYFIN_USER_ID and JELLYFIN_PLAYBACK_TOKEN/);
  assert.equal(legacy.el.querySelector('button'), null);
});

test('settings panel when not connected offers connecting but never disconnect', async () => {
  const { el } = await panel({ source: 'none', url: null, apiKeySaved: false, viewerUserId: null, viewerName: null });
  assert.match(el.text, /Not connected/);
  assert.ok(el.querySelector('[data-jf-change]'));
  assert.equal(el.querySelector('[data-jf-disconnect]'), null);
});
