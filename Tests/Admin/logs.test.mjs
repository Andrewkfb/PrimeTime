// Settings → Logs panel: rendering, filtering, refresh and the api.js helper.
import assert from 'node:assert/strict';
import test from 'node:test';
import { Element, load } from './fixture.mjs';

const entries = [
  { time: '2026-11-17T10:05:00Z', event: 'playback', outcome: 'failed', id: 42, subject: 'Pilot <1>' },
  { time: '2026-11-17T10:04:00Z', event: 'live', outcome: 'live', id: 3, subject: null },
  { time: '2026-11-17T10:00:00Z', event: 'sync', outcome: 'succeeded', id: null, subject: null },
  { time: '2026-11-17T09:59:00Z', event: 'sync', outcome: 'started', id: null, subject: null },
];

async function panel(pages) {
  const el = new Element();
  let calls = 0;
  const api = { operationLogs: async () => { const page = pages[Math.min(calls, pages.length - 1)]; calls += 1; if (page instanceof Error) throw page; return page; } };
  const render = load(['logs.js'], { api, formatDateTime: iso => `at ${iso}` }, 'renderLogsPanel');
  await render(el);
  return { el, calls: () => calls };
}

test('lists recent events newest first with readable names and escaped details', async () => {
  const { el } = await panel([{ available: true, entries }]);
  const rows = el.querySelectorAll('tr').slice(1);
  assert.equal(rows.length, 4);
  assert.match(el.text, /Playback problem .*Failed .*Pilot &#60;1&#62;/);
  assert.match(el.text, /Live status .*Live .*Channel 3/);
  assert.match(el.text, /Showing 4 of the latest 4 events/);
  assert.ok(el.querySelector('a[href="/api/system/logs/download"]'));
  assert.equal(el.querySelectorAll('span[class="badge flagged"]').length, 1);
});

test('filter narrows to problems or one event type without refetching', async () => {
  const { el, calls } = await panel([{ available: true, entries }]);
  const select = el.querySelector('select');
  select.value = 'problems';
  await select.fire('change');
  assert.equal(el.querySelectorAll('tr').length - 1, 1);
  assert.match(el.text, /Showing 1 of the latest 4/);
  const again = el.querySelector('select');
  assert.equal(again.value, 'problems');
  again.value = 'sync';
  await again.fire('change');
  assert.equal(el.querySelectorAll('tr').length - 1, 2);
  assert.equal(calls(), 1);
});

test('refresh fetches again and shows empty, unavailable and error states', async () => {
  const { el, calls } = await panel([{ available: true, entries: [] }, { available: false, entries: [] }, new Error('Server unreachable')]);
  assert.match(el.text, /No events yet/);
  await el.querySelector('[data-log-refresh]').fire('click');
  assert.match(el.text, /Logging is not available/);
  await el.querySelector('[data-log-refresh]').fire('click');
  assert.match(el.text, /Server unreachable/);
  assert.equal(calls(), 3);
});

test('api.operationLogs requests the logs route with a limit', async () => {
  const paths = [];
  const api = load(['api.js'], { fetch: async path => { paths.push(path); return { ok: true, status: 200, text: async () => '{"available":true,"entries":[]}' }; }, setTimeout, Date, URLSearchParams, JSON, Promise, Error }, 'api');
  await api.operationLogs();
  await api.operationLogs(50);
  assert.deepEqual(paths, ['/api/system/logs?limit=200', '/api/system/logs?limit=50']);
});
