import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import assert from 'node:assert/strict';
import test from 'node:test';

async function render(overrides = {}) {
  const defaults = { source: 'environment', connected: true, configured: true, synced: true, channel: true, ...overrides };
  const root = { dataset: {}, hidden: true, innerHTML: '', dispatchEvent() {} };
  const load = name => readFileSync(new URL(`../../Public/src/${name}`, import.meta.url), 'utf8').replace(/^import .*;\n/gm, '').replaceAll('export ', '');
  const source = load('jellyfin-connect.js') + '\n' + load('setup.js');
  const start = runInNewContext(source + '\nrenderSetup', {
    h: s => String(s ?? ''), toast() {}, location: { origin: 'http://test-server:8090' }, Event,
    setTimeout: () => 1, clearTimeout() {},
    api: {
      library: async () => ({ configured: defaults.configured, sync: { lastSuccessAt: defaults.synced ? '2026-11-10' : null } }),
      channels: async () => ({ channels: defaults.channel ? [{}] : [] }),
      jellyfinConnection: async () => ({ source: defaults.source, url: null, apiKeySaved: false, viewerUserId: null, viewerName: null }),
      testConnection: async () => ({ ok: defaults.connected }),
    },
  });
  const stop = start(root);
  await new Promise(resolve => setImmediate(resolve));
  stop();
  return root;
}

test('authoring completes once a configured library has synced and a channel has been saved', async () => {
  // A finished setup stays visible as a compact, revisitable summary rather than disappearing.
  const done = await render();
  assert.equal(done.dataset.complete, 'true');
  assert.match(done.innerHTML, /Channel setup complete/);
  assert.match(done.innerHTML, /Review channel setup/);
  for (const overrides of [{ configured: false, connected: false }, { synced: false }, { channel: false }]) {
    const root = await render(overrides);
    assert.equal(root.hidden, false);
    assert.equal(root.dataset.complete, 'false');
  }
});
