// Setup checklist (audit item 8): next-step focus, in-step Sync, administrator vs TV viewing user,
// completed summary, and the library-access / playback-readiness checks. Stub API only: no real provider
// requests or mutations. Uses the shared fixture without changing it; makes no browser layout claims.
import assert from 'node:assert/strict';
import test from 'node:test';
import { Element, load, tick } from './fixture.mjs';

const settle = async () => { for (let i = 0; i < 6; i += 1) await tick(); };

function harness(overrides = {}, apiOverrides = {}) {
  const state = {
    source: 'saved', url: 'http://j:8096', viewerUserId: 'b', viewerName: 'Living Room',
    connected: true, credential: 'verified non-admin', synced: true, syncState: 'idle', channels: 1, tv: true,
    counts: { movies: 3, series: 2, videos: 4, flagged: 0 }, libraries: [{ name: 'Movies' }, { name: 'Shows' }],
    users: [{ id: 'a', name: 'Admin', isAdministrator: true }, { id: 'b', name: 'Living Room', isAdministrator: false }],
    ...overrides,
  };
  const calls = [], timers = [], events = [], root = new Element();
  root.dispatchEvent = event => events.push(event.type);
  const sync = () => ({ state: state.syncState, lastSuccessAt: state.synced ? '2026-11-10T12:00:00Z' : null, error: state.syncError,
    step: state.syncStep, stepIndex: 1, stepCount: 4 });
  const api = {
    library: async () => { calls.push('library'); return { sync: sync(), counts: state.counts }; },
    systemStatus: async () => { calls.push('systemStatus'); return { playbackCredential: state.credential }; },
    channels: async () => ({ channels: Array.from({ length: state.channels }, () => ({})) }),
    setup: async () => ({ tvConnected: state.tv }),
    testConnection: async () => { calls.push('testConnection'); return state.connected ? { ok: true, libraries: state.libraries } : { ok: false, libraries: [], message: state.message || 'Jellyfin connection failed.' }; },
    jellyfinConnection: async () => ({ source: state.source, url: state.url, apiKeySaved: state.source === 'saved', viewerUserId: state.viewerUserId, viewerName: state.viewerName }),
    jellyfinUsers: async () => ({ users: state.users }),
    syncStatus: async () => { calls.push('syncStatus'); return sync(); },
    startSync: async () => { calls.push('startSync'); state.syncState = 'running'; },
    connectJellyfin: async () => { calls.push('connectJellyfin'); },
    setViewer: async () => { calls.push('setViewer'); },
    waitForServer: async () => {},
    ...apiOverrides,
  };
  const renderSetup = load(['jellyfin-connect.js', 'setup.js'], {
    api, toast() {}, location: { origin: 'http://tv' }, Event, Date, Object, Promise,
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; }, clearTimeout() {},
  }, 'renderSetup');
  const stop = renderSetup(root);
  return { root, calls, timers, events, state, stop };
}

// The fixture keeps parsed children's static markup only on the root; slice it out by marker and add
// anything rendered into the element separately (forms, repainted checks).
function section(root, attr, value) {
  const html = root.html, start = html.indexOf(`${attr}="${value}"`);
  assert.ok(start >= 0, `${attr}=${value} rendered`);
  const next = html.indexOf(`${attr}=`, start + 1);
  return html.slice(start, next === -1 ? undefined : next) + root.querySelector(`[${attr}="${value}"]`).all;
}
const step = (root, id) => section(root, 'data-step', id);
const checkText = (root, id) => section(root, 'data-check', id);

const phases = root => Object.fromEntries(root.querySelectorAll('[data-step]').map(li => [li.attrs['data-step'], li.attrs['data-phase']]));
const fire = (timers, ms) => { const t = timers.filter(x => x.ms === ms).at(-1); assert.ok(t, `no ${ms} ms timer`); t.fn(); };

test('the first unfinished step is expanded; finished steps are summaries and later steps are collapsed', async () => {
  const { root } = harness({ synced: false, channels: 0, tv: false });
  await settle();
  assert.deepEqual(phases(root), { connect: 'done', viewer: 'done', sync: 'current', channel: 'later', tv: 'later' });
  const current = root.querySelector('[data-phase="current"]');
  assert.equal(current.attrs['aria-current'], 'step');
  assert.match(step(root, 'sync'), /Next step/);
  // Later steps are collapsed disclosures the person can still open.
  const later = root.querySelector('[data-step="channel"]').querySelector('details');
  assert.ok(later);
  assert.equal('open' in later.attrs, false);
  // Finished steps summarise what was done.
  assert.match(step(root, 'connect'), /http:\/\/j:8096/);
  assert.match(step(root, 'viewer'), /Living Room/);
  assert.equal(root.hidden, false);
});

test('Sync is offered inside its step, starts the sync, follows progress and finishes in place', async () => {
  const { root, calls, timers, events, state } = harness({ synced: false, channels: 0, tv: false });
  await settle();
  const button = root.querySelector('[data-setup-sync]');
  assert.ok(button, 'Sync button inside the sync step');
  assert.match(root.querySelector('[data-slot="sync"]').all, /Sync now/);
  assert.doesNotMatch(root.all, /in the Jellyfin panel below/);
  state.syncStep = 'Reading movies';
  await button.fire('click');
  assert.ok(calls.includes('startSync'));
  assert.ok(events.includes('jellyfinchanged'), 'Library page is told to follow the sync');
  fire(timers, 1500);
  await settle();
  const slot = root.querySelector('[data-slot="sync"]');
  assert.match(slot.all, /Syncing \(step 2 of 4\): Reading movies/);
  assert.ok('disabled' in slot.querySelector('[data-setup-sync]').attrs);
  state.syncState = 'idle'; state.synced = true;
  fire(timers, 1500);
  await settle();
  assert.deepEqual(phases(root), { connect: 'done', viewer: 'done', sync: 'done', channel: 'current', tv: 'later' });
});

test('a failed sync shows the error and a Try again button; an already-running sync is followed, not reported as an error', async () => {
  const failed = harness({ synced: false, syncState: 'failed', syncError: 'Jellyfin timed out.', channels: 0, tv: false });
  await settle();
  const slot = failed.root.querySelector('[data-slot="sync"]');
  assert.match(slot.all, /The last sync failed: Jellyfin timed out\./);
  assert.match(slot.all, /Try again/);

  const conflict = Object.assign(new Error('A sync is already running.'), { status: 409 });
  const busy = harness({ synced: false, channels: 0, tv: false }, { startSync: async () => { throw conflict; } });
  await settle();
  await busy.root.querySelector('[data-setup-sync]').fire('click');
  assert.doesNotMatch(busy.root.all, /Couldn't start the sync/);
  assert.ok(busy.timers.some(t => t.ms === 1500));

  const broken = harness({ synced: false, channels: 0, tv: false }, { startSync: async () => { throw new Error('Jellyfin is not connected.'); } });
  await settle();
  await broken.root.querySelector('[data-setup-sync]').fire('click');
  assert.match(broken.root.all, /Couldn't start the sync: Jellyfin is not connected\./);
  assert.match(broken.root.querySelector('[data-slot="sync"]').all, /Try again/);
});

test('sync is not offered before Jellyfin is connected', async () => {
  const { root } = harness({ source: 'none', url: null, connected: false, credential: 'not configured', synced: false, channels: 0, tv: false, viewerName: null });
  await settle();
  assert.equal(phases(root).connect, 'current');
  assert.equal(root.querySelector('[data-setup-sync]'), null);
  assert.equal(root.querySelector('[data-setup-checks]'), null, 'checks wait for a connection');
});

test('the administrator connection and the TV viewing user are explained separately', async () => {
  const connect = harness({ source: 'none', url: null, connected: false, credential: 'not configured', synced: false, channels: 0, tv: false, viewerName: null });
  await settle();
  const step1 = step(connect.root, 'connect');
  assert.match(step1, /administrator/);
  assert.match(step1, /signs in once/);
  assert.match(step1, /TVs never use this/);
  assert.match(step1, /Admin password/);

  const viewer = harness({ credential: 'missing', synced: false, channels: 0, tv: false, viewerName: null, viewerUserId: null });
  await settle();
  const step2 = step(viewer.root, 'viewer');
  assert.equal(phases(viewer.root).viewer, 'current');
  assert.match(step2, /TV viewing user/);
  assert.match(step2, /non-administrator/);
  assert.match(step2, /watch history/);
  assert.match(step2, /not the administrator's/);
  assert.deepEqual(viewer.root.querySelector('select').querySelectorAll('option').map(o => o.attrs.value), ['b']);
});

test('environment-managed connection stays read-only with no forms', async () => {
  const { root } = harness({ source: 'environment', credential: 'missing', synced: false, channels: 0, tv: false, viewerName: null });
  await settle();
  assert.equal(root.querySelector('form'), null);
  assert.match(step(root, 'viewer'), /Configured by container environment variables\./);
  assert.match(step(root, 'viewer'), /JELLYFIN_PLAYBACK_TOKEN/);
  assert.match(step(root, 'connect'), /from environment variables/);
});

test('a finished setup becomes a compact, revisitable summary and stops polling', async () => {
  const { root, timers, events } = harness();
  await settle();
  assert.equal(root.hidden, false);
  assert.equal(root.dataset.complete, 'true');
  assert.match(root.all, /Ready to watch/);
  const review = root.querySelector('details[data-disclosure="review"]');
  assert.ok(review);
  assert.equal('open' in review.attrs, false, 'the review is closed by default');
  assert.deepEqual(Object.values(phases(root)), ['done', 'done', 'done', 'done', 'done']);
  assert.ok(root.querySelector('[data-setup-checks]'), 'checks can be run while reviewing');
  assert.equal(timers.filter(t => t.ms === 30000).length, 0);
  assert.ok(events.includes('setupstate'));
});

test('an opened disclosure stays open across refreshes', async () => {
  const { root, timers } = harness({ channels: 0, tv: false });
  await settle();
  const later = root.querySelector('details[data-disclosure="later-tv"]');
  later.open = true;
  await later.fire('toggle');
  fire(timers, 30000);
  await settle();
  assert.ok('open' in root.querySelector('details[data-disclosure="later-tv"]').attrs);
});

test('the TV step means an app connected, not that a video played', async () => {
  const waiting = harness({ tv: false });
  await settle();
  const tv = step(waiting.root, 'tv');
  assert.match(tv, /http:\/\/tv/);
  assert.match(tv, /connects to PrimeTime successfully/);
  assert.match(tv, /not that a video played/);
  const done = harness();
  await settle();
  assert.match(step(done.root, 'tv'), /doesn(&#39;|')t confirm playback/);
});

test('library access check reports libraries and cached counts, with retry, using reads only', async () => {
  const { root, calls } = harness({ channels: 0, tv: false });
  await settle();
  const before = calls.length;
  await root.querySelector('[data-run-check="library"]').fire('click');
  const check = root.querySelector('[data-check="library"]');
  assert.match(check.all, /✓ Jellyfin answered and lists 2 libraries: Movies, Shows\./);
  assert.match(check.all, /3 movies, 2 shows and 4 videos/);
  assert.match(check.all, /Check again/);
  assert.deepEqual(calls.slice(before).sort(), ['library', 'testConnection']);
});

test('library access check shows the failure message honestly', async () => {
  const { root, state } = harness({ channels: 0, tv: false });
  await settle();
  state.connected = false; state.message = 'Jellyfin connection failed: HTTP 401';
  await root.querySelector('[data-run-check="library"]').fire('click');
  assert.match(root.querySelector('[data-check="library"]').all, /✕ Jellyfin connection failed: HTTP 401/);
});

test('playback readiness check distinguishes verified, missing and unverified, and never claims a video played', async () => {
  const { root, state, calls } = harness({ channels: 0, tv: false, counts: { movies: 1, series: 0, videos: 0, flagged: 2 } });
  await settle();
  const check = () => root.querySelector('[data-check="playback"]');
  assert.match(checkText(root, 'playback'), /doesn(&#39;|')t play a video/);
  const before = calls.length;
  await check().querySelector('[data-run-check="playback"]').fire('click');
  assert.match(check().all, /✓ TV sign-in verified for a regular \(non-administrator\) Jellyfin user\. 2 files can(&#39;|')t play/);
  assert.deepEqual(calls.slice(before).sort(), ['library', 'systemStatus']);
  state.credential = 'missing';
  await check().querySelector('[data-run-check="playback"]').fire('click');
  assert.match(check().all, /✕ No TV viewing user is set yet\./);
  state.credential = 'unverified or unavailable';
  await check().querySelector('[data-run-check="playback"]').fire('click');
  assert.match(check().all, /couldn(&#39;|')t verify the TV sign-in yet .* try again shortly/);
});

test('running a check or following a sync never replaces a half-typed form', async () => {
  const { root, timers, state } = harness({ credential: 'missing', synced: false, channels: 0, tv: false, viewerName: null, viewerUserId: null });
  await settle();
  const form = root.querySelector('form');
  root.querySelector('[name="password"]').value = 'typing';
  await form.fire('input');
  await root.querySelector('[data-run-check="library"]').fire('click');
  state.syncState = 'running';
  fire(timers, 30000);
  await settle();
  assert.equal(root.querySelector('form'), form);
  assert.equal(root.querySelector('[name="password"]').value, 'typing');
});
