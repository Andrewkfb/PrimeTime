// Settings: health summary, Integrations (Watch in Jellyfin) and section wiring.
// Uses the shared fixture (data/event behavior only; no browser layout, focus or scrolling claims).
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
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

test('health never asks for a playback user; an unconfigured connection and a failing legacy user still link to a fix', () => {
  assert.deepEqual(items({ playbackCredential: 'missing' }), [], 'no playback user is needed to finish setup');
  assert.deepEqual(items({ playbackCredential: undefined }), [], 'servers without the legacy field stay healthy');
  const [unconfigured] = items({ playbackCredential: 'not configured' });
  assert.equal(unconfigured.level, 'problem');
  assert.equal(unconfigured.action.jump, 'jellyfin-panel');
  assert.equal(unconfigured.action.href, '#/settings?section=jellyfin-panel');
  const [legacy] = items({ playbackCredential: 'unverified or unavailable' });
  assert.equal(legacy.level, 'warning');
  assert.match(legacy.title, /legacy playback user/);
  assert.equal(legacy.action.jump, 'integrations-panel');
  for (const item of [unconfigured, legacy]) assert.ok(health.SETTINGS_TARGETS.includes(item.action.jump));
  for (const credential of ['missing', 'unverified or unavailable', 'not configured']) {
    assert.doesNotMatch(JSON.stringify(items({ playbackCredential: credential })), /Choose a playback user|password/i);
  }
  assert.equal(items({ jellyfinVersion: null }).at(0).action.jump, 'jellyfin-panel');
  assert.match(health.healthHTML([]), /Jellyfin is connected/);
  assert.doesNotMatch(health.healthHTML([]), /playback user/i);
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
  const list = items({ logging: 'unavailable', playbackCredential: 'not configured' });
  assert.deepEqual(list.map(i => i.level), ['problem', 'warning']);
});

const integrations = load(['settings-integrations.js'], { toast() {} }, '({ integrationsHTML, guideURL, renderIntegrations, sourceMessage, adapterMessage })');

test('Integrations shows XMLTV alongside separate Jellyfin setup and playback checks', () => {
  const html = integrations.integrationsHTML({ origin: 'http://192.168.1.20:8090', hostname: '192.168.1.20' });
  assert.equal(integrations.guideURL('http://nas:8090'), 'http://nas:8090/api/guide.xml?days=7');
  assert.match(html, /value="http:\/\/192\.168\.1\.20:8090\/api\/guide\.xml\?days=7"/);
  assert.match(html, /XMLTV guide <span class="badge ok">Available/);
  assert.match(html, /Watch in Jellyfin/);
  assert.match(html, /docker-compose\.ghcr\.yml up -d<\/code>/);
  assert.match(html, /http:\/\/192\.168\.1\.20:8091/);
  assert.match(html, /channels\.m3u/);
  assert.match(html, /Dashboard → Live TV → Tuner Devices → Add/);
  const steps = Array.from(html.matchAll(/<li><b>([^<]+)\.<\/b>/g), match => match[1]);
  assert.deepEqual(steps, ['Check the tuner', 'Import the tuner', 'Add the guide', 'Check the channel mappings', 'Check playback']);
  assert.doesNotMatch(html, /playback user|password/i);
  // The adapter steps are collapsed; the export is not.
  assert.ok(html.indexOf('<details') > html.indexOf('guide.xml'));
  assert.doesNotMatch(html, /api_key=|apikey=|token=|X-Emby/i);
});

test('Watch in Jellyfin reports observed service state and keeps playback a separate step', async () => {
  let status = { adapter: 'reachable', tunerCount: 2, channelCount: 1, tunerURL: 'http://tuner:8091',
    sourceAccess: 'available', sourceMode: 'private' };
  const { renderIntegrations } = load(['settings-integrations.js'], {
    api: { jellyfinViewing: async () => status },
  }, '({ renderIntegrations })');
  const el = new Element();
  renderIntegrations(el, { origin: 'http://nas:8090', hostname: 'nas' }, { showViewing: true });
  await new Promise(resolve => setImmediate(resolve));
  assert.match(el.querySelector('[data-tuner-status]').textContent, /Tuner reachable from PrimeTime.*2 concurrent streams.*lists 1 channel/);
  assert.match(el.querySelector('[data-source-status]').textContent, /can read media from Jellyfin.*on the server with its API key/);
  assert.equal(el.querySelector('[data-copy-source="tuner"]').value, 'http://tuner:8091');
  assert.equal(el.querySelector('[data-copy-source="m3u"]').value, 'http://tuner:8091/channels.m3u');
  assert.match(el.all, /Check playback.*Watch until the next program begins/);
  assert.equal(el.querySelector('[data-playback-confirmed]').textContent, undefined);
  await el.querySelector('[data-confirm-playback]').fire('click');
  assert.equal(el.querySelector('[data-playback-confirmed]').textContent, 'You confirmed playback in Jellyfin.');
  assert.match(el.all, /Do this later/);

  status = { adapter: 'unreachable', sourceAccess: 'unavailable', sourceMode: 'legacy' };
  await el.querySelector('[data-check-viewing]').fire('click');
  assert.match(el.querySelector('[data-tuner-status]').textContent, /couldn't reach the tuner/);
  assert.match(el.querySelector('[data-source-status]').textContent, /couldn't read media from Jellyfin.*legacy playback user/);
  assert.equal(el.querySelector('[data-copy-source="tuner"]').value, 'http://nas:8091');

  // A reachable tuner with an empty lineup is distinct from a source failure.
  status = { adapter: 'reachable', tunerCount: 1, channelCount: 0, sourceAccess: 'available' };
  await el.querySelector('[data-check-viewing]').fire('click');
  assert.match(el.querySelector('[data-tuner-status]').textContent, /lists no channels yet/);
  assert.equal(el.querySelector('[data-source-status]').textContent, 'The tuner can read media from Jellyfin.');

  const failing = load(['settings-integrations.js'], { api: { jellyfinViewing: async () => { throw new Error('down'); } } }, 'renderIntegrations');
  const down = new Element();
  failing(down, { origin: 'http://nas:8090', hostname: 'nas' }, { showViewing: true });
  await new Promise(resolve => setImmediate(resolve));
  assert.match(down.querySelector('[data-tuner-status]').textContent, /Tuner status is unavailable/);
  assert.equal(down.querySelector('[data-source-status]').textContent, 'Media access status is unavailable.');
});

test('source access covers every state and older servers without the new health fields', () => {
  const { sourceMessage, adapterMessage } = integrations;
  assert.match(sourceMessage({ sourceAccess: 'available', sourceMode: 'private' }), /^The tuner can read media/);
  assert.match(sourceMessage({ sourceAccess: 'missing' }), /no access to Jellyfin media yet/);
  assert.match(sourceMessage({ sourceAccess: 'unavailable' }), /couldn't read media/);
  assert.match(sourceMessage({ sourceAccess: 'unchecked' }), /hasn't been checked yet/);
  assert.match(sourceMessage({ sourceAccess: 'unchecked', sourceMode: 'legacy' }), /legacy playback user/);
  // Unknown modes are not described; unknown access values fall back to the legacy field, then to "unavailable".
  assert.equal(sourceMessage({ sourceAccess: 'available', sourceMode: 'future' }), 'The tuner can read media from Jellyfin.');
  assert.equal(sourceMessage({ sourceAccess: 'other' }), 'Media access status is unavailable.');
  // Legacy servers: only playbackCredential; never asks for a password.
  assert.match(sourceMessage({ playbackCredential: 'verified non-admin' }), /can read media/);
  assert.match(sourceMessage({ playbackCredential: 'unverified or unavailable' }), /couldn't read media/);
  assert.match(sourceMessage({ playbackCredential: 'missing' }), /no access/);
  assert.equal(sourceMessage({}), 'Media access status is unavailable.');
  assert.equal(sourceMessage(), 'Media access status is unavailable.');
  for (const credential of ['verified non-admin', 'missing', 'unverified or unavailable', 'not configured']) {
    assert.doesNotMatch(sourceMessage({ playbackCredential: credential }), /Choose a playback user|password/i);
  }
  // Legacy servers without capacity or lineup still report reachability.
  assert.equal(adapterMessage({ adapter: 'reachable' }), 'Tuner reachable from PrimeTime. Configured capacity unavailable. Tuner lineup unavailable.');
  assert.match(adapterMessage({ adapter: 'notConfigured' }), /no tuner address configured/);
  assert.match(adapterMessage({}), /couldn't reach the tuner/);
});

test('Integrations warns when the page is opened on a local-only address', () => {
  const html = integrations.integrationsHTML({ origin: 'http://localhost:8090', hostname: 'localhost' });
  assert.match(html, /open on localhost/);
  assert.match(html, /http:\/\/NAS-LAN-IP:8091/);
});

test('Settings wiring: sections and integrations destination, with no TV app settings', () => {
  const settings = readFileSync(new URL('../../Public/src/settings.js', import.meta.url), 'utf8');
  const main = readFileSync(new URL('../../Public/src/main.js', import.meta.url), 'utf8');
  const index = readFileSync(new URL('../../Public/index.html', import.meta.url), 'utf8');
  assert.deepEqual(Array.from(index.matchAll(/data-nav="([^"]+)"/g), match => match[1]), ['channels', 'guide', 'collections', 'library', 'settings']);
  for (const id of ['settings-channels', 'settings-integrations', 'settings-library', 'settings-system',
    'groups-panel', 'renumber-panel', 'live-panel', 'integrations-panel', 'jellyfin-panel', 'batches-panel',
    'backup-panel', 'system-panel', 'logs-panel', 'playout-panel', 'appearance-panel', 'health-panel']) {
    assert.match(settings, new RegExp(`id="${id}"|\\["${id}"`), id);
  }
  for (const id of health.SETTINGS_TARGETS) assert.match(settings, new RegExp(`"${id}"`), id);
  assert.match(settings, /renderConnectionPanel\(/);
  assert.doesNotMatch(settings, /settings-tv|appletv-panel|tv-options|TV app|Apple TV|Fire TV|Google TV/);
  assert.doesNotMatch(health.SETTINGS_TARGETS.join(' '), /settings-tv|appletv-panel/);
  assert.equal(existsSync(new URL('../../Public/src/settings-tv.js', import.meta.url)), false);
  const api = readFileSync(new URL('../../Public/src/api.js', import.meta.url), 'utf8');
  assert.doesNotMatch(api, /appletv|transition-clips/);
  assert.match(settings, /data-refresh-health/);
  assert.doesNotMatch(settings, /setInterval\(loadSystem/);
  assert.match(settings, /renderLogsPanel\(/);
  assert.match(main, /hasUnsavedChannels\(\) \|\| hasUnsavedCollections\(\)\) event\.preventDefault/);
  assert.match(main, /renderSettings\(view, query\)/);
});
