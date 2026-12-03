// Channel authoring setup: next-step focus, in-step Sync, completed summary and library access. Stub API only: no real provider
// requests or mutations. Uses the shared fixture without changing it; makes no browser layout claims.
import assert from 'node:assert/strict';
import test from 'node:test';
import { Element, load, tick } from './fixture.mjs';

const settle = async () => { for (let i = 0; i < 6; i += 1) await tick(); };

function harness(overrides = {}, apiOverrides = {}, options = {}) {
  const state = {
    source: 'saved', url: 'http://j:8096',
    connected: true, synced: true, syncState: 'idle', channels: 1,
    counts: { movies: 3, series: 2, episodes: 2, videos: 4, playable: 9, flagged: 0 }, libraries: [{ name: 'Movies' }, { name: 'Shows' }],
    ...overrides,
  };
  const calls = [], timers = [], events = [], root = new Element();
  root.dispatchEvent = event => events.push(event.type);
  const sync = () => ({ state: state.syncState, waitingForScan: state.waitingForScan, lastSuccessAt: state.synced ? '2026-11-10T12:00:00Z' : null, error: state.syncError,
    step: state.syncStep, stepIndex: 1, stepCount: 4 });
  const api = {
    library: async () => { calls.push('library'); return { sync: sync(), counts: state.counts }; },
    channels: async () => ({ channels: Array.from({ length: state.channels }, () => ({})) }),
    testConnection: async () => { calls.push('testConnection'); return state.connected ? { ok: true, libraries: state.libraries } : { ok: false, libraries: [], message: state.message || 'Jellyfin connection failed.', failure: state.failure }; },
    jellyfinConnection: async () => ({ source: state.source, url: state.url, apiKeySaved: state.source === 'saved', viewerUserId: state.viewerUserId, viewerName: state.viewerName }),
    syncStatus: async () => { calls.push('syncStatus'); return sync(); },
    startSync: async () => { calls.push('startSync'); state.syncState = 'running'; },
    connectJellyfin: async () => { calls.push('connectJellyfin'); },
    waitForServer: async () => {},
    ...apiOverrides,
  };
  const renderSetup = load(['jellyfin-connect.js', 'setup.js'], {
    api, toast() {}, location: { origin: 'http://tv' }, Event, Date, Object, Promise,
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; }, clearTimeout() {},
  }, 'renderSetup');
  const stop = renderSetup(root, options);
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

const phases = root => Object.fromEntries(root.querySelectorAll('[data-step]').map(li => [li.attrs['data-step'], li.attrs['data-phase']]));
const fire = (timers, ms) => { const t = timers.filter(x => x.ms === ms).at(-1); assert.ok(t, `no ${ms} ms timer`); t.fn(); };

test('the first unfinished step is expanded; finished steps are summaries and later steps are collapsed', async () => {
  const { root } = harness({ synced: false, channels: 0, tv: false });
  await settle();
  assert.deepEqual(phases(root), { sync: 'current', channel: 'later' });
  const current = root.querySelector('[data-phase="current"]');
  assert.equal(current.attrs['aria-current'], 'step');
  assert.match(step(root, 'sync'), /Next step/);
  // Later steps are collapsed disclosures the person can still open.
  const later = root.querySelector('[data-step="channel"]').querySelector('details');
  assert.ok(later);
  assert.equal('open' in later.attrs, false);
  assert.match(step(root, 'sync'), /Sync your Jellyfin library/);
  assert.equal(root.querySelector('form'), null);
  assert.equal(root.hidden, false);
});

test('Sync is offered inside its step, starts the sync, follows progress and finishes in place', async () => {
  const { root, calls, timers, events, state } = harness({ synced: false, channels: 0, tv: false });
  await settle();
  const button = root.querySelector('[data-setup-sync]');
  assert.ok(button, 'Sync button inside the sync step');
  assert.match(root.querySelector('[data-slot="sync"]').all, /Sync library/);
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
  assert.deepEqual(phases(root), { sync: 'done', channel: 'current' });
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
  assert.equal(phases(root).sync, 'current');
  assert.equal(root.querySelector('[data-setup-sync]'), null);
  assert.equal(root.querySelector('[data-setup-checks]'), null, 'checks wait for a connection');
});

test('setup follows a sync deferred during a Jellyfin scan', async () => {
  const { root, calls, timers, state } = harness({ synced: false, waitingForScan: true, channels: 0 });
  await settle();
  const slot = root.querySelector('[data-slot="sync"]');
  assert.match(slot.all, /Waiting for Jellyfin’s library scan/);
  assert.match(slot.all, /Check again/);
  assert.ok(!calls.includes('testConnection'));
  state.waitingForScan = false;
  state.synced = true;
  fire(timers, 5000);
  await settle();
  assert.deepEqual(phases(root), { sync: 'done', channel: 'current' });
});

test('the disconnected 503 keeps the connect form in Channels and Library', async () => {
  for (const channelCount of [0, undefined]) {
    const { root } = harness(
      { source: 'none', url: null, connected: false, synced: false, channels: 0, tv: false },
      { testConnection: async () => { throw Object.assign(new Error('No provider.'), { status: 503 }); } },
      { channelCount },
    );
    await settle();
    assert.equal(phases(root).sync, 'current');
    assert.match(step(root, 'sync'), /Jellyfin is not connected yet/);
    assert.ok(root.querySelector('form'));
    assert.doesNotMatch(root.all, /Setup status is unavailable/);
  }
});

test('Channels moves from connection to sync and creation without asking for a playback user or TV app', async () => {
  const { root, calls, state, timers } = harness(
    { synced: false, channels: 0, credential: 'missing', tv: false },
    { jellyfinUsers: async () => assert.fail('authoring never needs a user lookup') },
    { channelCount: 0 },
  );
  await settle();
  assert.deepEqual(phases(root), { sync: 'current', channel: 'later' });
  assert.equal(root.querySelector('a[href="#/channels/new?setup=channel"]'), null);
  assert.ok(!calls.includes('systemStatus'));
  await root.querySelector('[data-setup-sync]').fire('click');
  state.syncState = 'idle';
  state.synced = true;
  fire(timers, 1500);
  await settle();
  assert.deepEqual(phases(root), { sync: 'done', channel: 'current' });
  assert.ok(root.querySelector('a[href="#/channels/new?setup=channel"]'));
});

test('the reachability retry can recover in place without losing an edited connection form', async () => {
  const { root, state } = harness(
    { connected: false, failure: 'unreachable', message: 'PrimeTime couldn’t reach Jellyfin.', synced: false },
    {}, { channelCount: 0 },
  );
  await settle();
  const form = root.querySelector('form');
  const address = form.querySelector('[name="url"]');
  address.value = 'http://candidate';
  await form.fire('input');
  const retry = () => root.querySelector('[data-setup-retry]');
  assert.match(step(root, 'sync'), /reach Jellyfin/);
  await retry().fire('click');
  assert.equal(root.querySelector('form'), form);
  assert.equal(address.value, 'http://candidate');
  state.connected = true;
  await retry().fire('click');
  assert.equal(root.querySelector('form'), form);
  assert.match(step(root, 'sync'), /Continue setup/);
  await retry().fire('click');
  assert.equal(phases(root).sync, 'current');
  assert.equal(root.querySelector('form'), null);
});

test('saved rejected credentials remain editable and environment-managed credentials stay read-only', async () => {
  for (const source of ['saved', 'environment']) {
    const { root } = harness(
      { source, connected: false, failure: 'credentials', message: "Jellyfin rejected PrimeTime's API key.", synced: false },
      {}, { channelCount: 0 },
    );
    await settle();
    assert.match(step(root, 'sync'), /rejected PrimeTime.*API key/);
    assert.equal(!!root.querySelector('form'), source === 'saved');
    assert.equal(root.querySelector('[data-setup-retry]'), null);
    if (source === 'environment') assert.match(step(root, 'sync'), /JELLYFIN_API_KEY/);
  }
});

test('an existing environment-managed connection can sync immediately', async () => {
  const { root } = harness({ source: 'environment', synced: false, channels: 0 });
  await settle();
  assert.equal(root.querySelector('form'), null);
  assert.ok(root.querySelector('[data-setup-sync]'));
  assert.doesNotMatch(root.all, /JELLYFIN_PLAYBACK_TOKEN|Connect a TV app/);
});

test('an already-synced library advances directly to channel creation without probing Jellyfin', async () => {
  const { root, calls } = harness({ channels: 0, connected: false });
  await settle();
  assert.deepEqual(phases(root), { sync: 'done', channel: 'current' });
  assert.ok(root.querySelector('a[href="#/channels/new?setup=channel"]'));
  assert.ok(!calls.includes('testConnection'));
});

test('a successful sync with zero schedulable media offers a fix and another sync', async () => {
  for (const [movies, message] of [[0, /has no movies, episodes or videos/], [3, /has no media PrimeTime can schedule/]]) {
    const { root } = harness({ channels: 0, counts: { movies, episodes: 0, videos: 0, playable: 0 } });
    await settle();
    assert.deepEqual(phases(root), { sync: 'current', channel: 'later' });
    assert.match(root.all, message);
    assert.match(root.querySelector('[data-slot="sync"]').all, /Sync again/);
    assert.equal(root.querySelector('a[href="#/channels/new?setup=channel"]'), null);
  }
});

test('skipping while a sync is running stops following it without cancelling the sync', async () => {
  const ui = harness({ channels: 0, synced: false, syncState: 'running' }, {}, { onSkip: () => ui.stop() });
  await settle();
  assert.match(ui.root.querySelector('[data-slot="sync"]').all, /Syncing/);
  await ui.root.querySelector('[data-skip-setup]').fire('click');
  fire(ui.timers, 1500);
  await settle();
  assert.equal(ui.state.syncState, 'running');
  assert.ok(!ui.calls.includes('syncStatus'));
});

test('setup dismissal survives reloading the browser module and can be cleared', () => {
  const values = new Map();
  const localStorage = {
    getItem: key => values.get(key),
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  };
  const open = () => load(['setup.js'], { localStorage }, '({ setupDismissed, setSetupDismissed })');
  open().setSetupDismissed(true);
  assert.equal(open().setupDismissed(), true);
  open().setSetupDismissed(false);
  assert.equal(open().setupDismissed(), false);
});

test('authoring completes and opens a separate viewing setup regardless of the playback user or TV connection', async () => {
  const { root, timers, events } = harness({}, {
    systemStatus: async () => assert.fail('authoring never reads playback readiness'),
    setup: async () => assert.fail('authoring never checks TV connection'),
    jellyfinUsers: async () => assert.fail('authoring never looks up playback users'),
  });
  await settle();
  assert.equal(root.hidden, false);
  assert.equal(root.dataset.complete, 'true');
  assert.match(root.all, /Channel setup complete/);
  assert.match(root.all, /Watch in Jellyfin/);
  assert.doesNotMatch(root.all, /Ready to watch|Connect a TV app/);
  const review = root.querySelector('details[data-disclosure="review"]');
  assert.ok(review);
  assert.equal('open' in review.attrs, false, 'the review is closed by default');
  assert.deepEqual(Object.values(phases(root)), ['done', 'done']);
  assert.ok(root.querySelector('[data-setup-checks]'), 'library access can be checked manually');
  assert.equal(timers.length, 0);
  assert.ok(events.includes('setupstate'));
});

test('idle setup never polls and a manual retry keeps opened disclosures', async () => {
  const { root, timers, state } = harness({ connected: false, failure: 'unreachable', synced: false, channels: 0 });
  await settle();
  const later = root.querySelector('details[data-disclosure="later-channel"]');
  later.open = true;
  await later.fire('toggle');
  assert.equal(timers.length, 0);
  state.connected = true;
  await root.querySelector('[data-setup-retry]').fire('click');
  assert.ok('open' in root.querySelector('details[data-disclosure="later-channel"]').attrs);
  assert.equal(timers.length, 0);
});

test('an unavailable setup status has an explicit retry and no timer', async () => {
  let fail = true;
  const { root, timers } = harness({ channels: 0 }, {
    library: async () => {
      if (fail) throw new Error('Server not ready');
      return { sync: { state: 'idle' } };
    },
  });
  await settle();
  assert.match(root.all, /Setup status is unavailable/);
  assert.equal(timers.length, 0);
  fail = false;
  await root.querySelector('[data-retry-setup]').fire('click');
  await settle();
  assert.equal(phases(root).sync, 'current');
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
