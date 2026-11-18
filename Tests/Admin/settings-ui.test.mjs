// Settings: health summary, Integrations and the server-wide TV settings save/draft model.
// Uses the shared fixture (data/event behavior only; no browser layout, focus or scrolling claims).
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { Element, load, plain } from './fixture.mjs';

const healthy = {
  fullSync: { status: 'ok', startedAt: '2026-11-17T09:00:00Z', finishedAt: '2026-11-17T09:01:00Z' },
  webhookSync: null, nightly: '2026-11-17T03:00:00Z', jellyfinVersion: '10.11.0', playbackCredential: 'verified non-admin',
  logging: 'ok', live: { sidecar: 'unavailable', twitchToken: 'not configured', youtubeUsed: 0, youtubeBudget: 9000, youtubeDay: '2026-11-17' },
  channels: [{ id: 1, name: 'Sitcoms', seconds: 5 * 86400, warning: false }],
};
const health = load(['settings-health.js'], { formatDateTime: iso => `at ${iso}` }, '({ healthItems, healthHTML, SETTINGS_TARGETS })');
const items = (overrides, options) => plain(health.healthItems({ ...healthy, ...overrides }, options));

test('a healthy server reports nothing to fix, and disabled live streaming hides its service problems', () => {
  assert.deepEqual(items({}), []);
  assert.match(health.healthHTML([]), /Everything looks good/);
  const live = items({}, { liveEnabled: true });
  assert.equal(live.length, 1);
  assert.equal(live[0].action.jump, 'live-panel');
});

test('TV playback credential problems link to the Jellyfin connection controls', () => {
  for (const credential of ['missing', 'unverified or unavailable', 'not configured']) {
    const [first] = items({ playbackCredential: credential });
    assert.equal(first.level, 'problem');
    assert.equal(first.action.jump, 'jellyfin-panel');
    assert.equal(first.action.href, '#/settings?section=jellyfin-panel');
    assert.ok(health.SETTINGS_TARGETS.includes(first.action.jump));
  }
  assert.match(items({ playbackCredential: 'missing' })[0].title, /TV playback is not set up/);
  assert.equal(items({ jellyfinVersion: null }).at(0).action.jump, 'jellyfin-panel');
});

test('sync failures link to Library sync and low horizons link to each channel', () => {
  const failed = items({ fullSync: { status: 'failed', startedAt: '2026-11-17T09:00:00Z', finishedAt: '2026-11-17T09:02:00Z' } });
  assert.equal(failed[0].level, 'problem');
  assert.equal(failed[0].action.href, '#/library');
  assert.match(failed[0].detail, /at 2026-11-17T09:02:00Z/);
  assert.equal(items({ fullSync: null })[0].action.href, '#/library');
  // A webhook failure older than the last full sync is already resolved.
  assert.deepEqual(items({ webhookSync: { status: 'failed', finishedAt: '2026-11-17T08:00:00Z' } }), []);
  assert.equal(items({ webhookSync: { status: 'failed', finishedAt: '2026-11-17T10:00:00Z' } }).length, 1);

  const channels = [1, 2, 3, 4, 5].map(id => ({ id, name: `Ch <${id}>`, seconds: id === 1 ? 0 : 86400, warning: true }));
  const low = items({ channels });
  assert.equal(low.length, 4);
  assert.deepEqual(low.slice(0, 3).map(i => i.action.href), ['#/channels/1', '#/channels/2', '#/channels/3']);
  assert.match(low[0].title, /nothing scheduled/);
  assert.match(low[1].title, /only 1\.0 days/);
  assert.match(low[3].title, /2 more channels/);
  assert.equal(low[3].action.jump, 'system-panel');
  const html = health.healthHTML(health.healthItems({ ...healthy, channels }));
  assert.match(html, /Ch &#60;1&#62;/);
  assert.doesNotMatch(html, /Ch <1>/);
});

test('problems are listed before warnings', () => {
  const list = items({ logging: 'unavailable', playbackCredential: 'missing' });
  assert.deepEqual(list.map(i => i.level), ['problem', 'warning']);
});

const integrations = load(['settings-integrations.js'], { toast() {} }, '({ integrationsHTML, guideURL })');

test('Integrations shows the existing XMLTV URL separately from optional adapter steps', () => {
  const html = integrations.integrationsHTML({ origin: 'http://192.168.1.20:8090', hostname: '192.168.1.20' });
  assert.equal(integrations.guideURL('http://nas:8090'), 'http://nas:8090/api/guide.xml?days=7');
  assert.match(html, /value="http:\/\/192\.168\.1\.20:8090\/api\/guide\.xml\?days=7"/);
  assert.match(html, /XMLTV guide <span class="badge ok">Available/);
  assert.match(html, /Optional add-on/);
  assert.match(html, /can't tell whether it is installed or running/);
  assert.match(html, /--profile jellyfin-live-tv up -d --build jellyfin-live-tv/);
  assert.match(html, /http:\/\/192\.168\.1\.20:8091/);
  assert.match(html, /channels\.m3u/);
  assert.match(html, /Dashboard → Live TV → Tuner Devices → Add/);
  // The adapter steps are collapsed; the export is not.
  assert.ok(html.indexOf('<details') > html.indexOf('guide.xml'));
  assert.doesNotMatch(html, /api_key=|apikey=|token=|X-Emby/i);
});

test('Integrations warns when the page is opened on a local-only address', () => {
  const html = integrations.integrationsHTML({ origin: 'http://localhost:8090', hostname: 'localhost' });
  assert.match(html, /open on localhost/);
  assert.match(html, /http:\/\/NAS-LAN-IP:8091/);
});

function tvModule(saveImpl) {
  const saves = [];
  let stored = { bootToLastChannel: true, bannerSeconds: 5, guideWindowMinutes: 150, holdToJumpSeconds: 2, transition: 'static',
    transitionClipItemID: null, transitionWaitForReady: false, transitionSound: false, autoPlay: 'next' };
  const api = {
    appleTV: async () => ({ ...stored }),
    transitionClips: async () => ({ clips: [{ id: 7, title: 'Static', path: 'Bumpers/static.mp4' }] }),
    saveAppleTV: async body => { saves.push(body); if (saveImpl) return saveImpl(body); stored = { ...body }; return { ...stored }; },
  };
  const mod = load(['settings-tv.js'], { api, toast() {} }, '({ renderTVSettings, hasUnsavedTVSettings })');
  return { mod, saves, stored: () => stored };
}

async function editSelect(el, key, value) {
  const control = el.querySelector(`select[data-tv="${key}"]`);
  control.value = value;
  await control.fire('change');
}

test('TV settings show server-wide scope, unsaved state and save explicitly', async () => {
  const { mod, saves, stored } = tvModule();
  const el = new Element(), dirty = [];
  await mod.renderTVSettings(el, { onDirtyChange: d => dirty.push(d) });
  assert.match(el.text, /Server-wide/);
  assert.match(el.text, /every TV app that connects to it/);
  assert.match(el.text, /All changes saved/);
  assert.ok('disabled' in el.querySelector('[data-tv-save]').attrs, 'nothing to save yet');
  assert.ok('hidden' in el.querySelector('[data-tv-discard]').attrs);
  assert.equal(mod.hasUnsavedTVSettings(), false);

  await editSelect(el, 'bannerSeconds', '8');
  assert.equal(mod.hasUnsavedTVSettings(), true);
  assert.equal(el.querySelector('[data-tv-save]').disabled, false);
  assert.equal(el.querySelector('[data-tv-discard]').hidden, false);
  assert.match(el.querySelector('[data-tv-status]').textContent, /Unsaved changes/);
  assert.equal(saves.length, 0, 'editing never saves on its own');

  // Changing it back makes the form clean again.
  await editSelect(el, 'bannerSeconds', '5');
  assert.equal(mod.hasUnsavedTVSettings(), false);
  await editSelect(el, 'bannerSeconds', '8');
  const boot = el.querySelector('input[data-tv="bootToLastChannel"]');
  boot.checked = false;
  await boot.fire('change');

  await el.querySelector('[data-tv-save]').fire('click');
  assert.equal(saves.length, 1);
  assert.equal(saves[0].bannerSeconds, 8);
  assert.equal(saves[0].bootToLastChannel, false);
  assert.equal(saves[0].autoPlay, 'next');
  assert.equal(stored().bannerSeconds, 8);
  assert.equal(mod.hasUnsavedTVSettings(), false);
  assert.match(el.text, /TV settings saved/);
  assert.deepEqual(dirty, [false, true, false, true, false]);
});

test('an unsaved TV draft survives leaving Settings and can be discarded', async () => {
  const { mod, saves } = tvModule();
  const first = new Element();
  let disposed = false;
  await mod.renderTVSettings(first, { isDisposed: () => disposed });
  await editSelect(first, 'autoPlay', 'off');
  disposed = true; // navigate away

  const again = new Element();
  await mod.renderTVSettings(again);
  assert.equal(mod.hasUnsavedTVSettings(), true);
  assert.equal(again.querySelector('select[data-tv="autoPlay"]').value, 'off');
  assert.match(again.text, /Unsaved changes from earlier/);
  await again.querySelector('[data-tv-discard]').fire('click');
  assert.equal(mod.hasUnsavedTVSettings(), false);
  assert.equal(again.querySelector('select[data-tv="autoPlay"]').value, 'next');
  assert.match(again.text, /Unsaved changes discarded/);
  assert.equal(saves.length, 0);
});

test('a failed TV save keeps the draft and says why', async () => {
  const { mod } = tvModule(async () => { throw new Error('Server unreachable'); });
  const el = new Element();
  await mod.renderTVSettings(el);
  await editSelect(el, 'transition', 'none');
  await el.querySelector('[data-tv-save]').fire('click');
  assert.equal(mod.hasUnsavedTVSettings(), true);
  assert.match(el.text, /Not saved: Server unreachable/);
  assert.equal(el.querySelector('select[data-tv="transition"]').value, 'none');
});

test('Settings wiring: sections, integrations destination, beforeunload covers TV settings', () => {
  const settings = readFileSync(new URL('../../Public/src/settings.js', import.meta.url), 'utf8');
  const main = readFileSync(new URL('../../Public/src/main.js', import.meta.url), 'utf8');
  for (const id of ['settings-channels', 'settings-tv', 'settings-integrations', 'settings-library', 'settings-system',
    'groups-panel', 'renumber-panel', 'appletv-panel', 'live-panel', 'integrations-panel', 'jellyfin-panel', 'batches-panel',
    'backup-panel', 'system-panel', 'logs-panel', 'playout-panel', 'appearance-panel', 'health-panel']) {
    assert.match(settings, new RegExp(`id="${id}"|\\["${id}"`), id);
  }
  for (const id of health.SETTINGS_TARGETS) assert.match(settings, new RegExp(`"${id}"`), id);
  assert.match(settings, /renderConnectionPanel\(/);
  assert.match(settings, /renderLogsPanel\(/);
  assert.match(main, /hasUnsavedSettings\(\)\) event\.preventDefault/);
  assert.match(main, /renderSettings\(view, query\)/);
});
