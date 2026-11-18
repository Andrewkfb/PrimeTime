import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import assert from 'node:assert/strict';
import test from 'node:test';

async function render(overrides = {}) {
  const defaults = { source: 'environment', connected: true, credential: 'verified non-admin', synced: true, channel: true, tv: true, ...overrides };
  const root = { dataset: {}, hidden: true, innerHTML: '', dispatchEvent() {} };
  const load = name => readFileSync(new URL(`../../Public/src/${name}`, import.meta.url), 'utf8').replace(/^import .*;\n/gm, '').replaceAll('export ', '');
  const source = load('jellyfin-connect.js') + '\n' + load('setup.js');
  const start = runInNewContext(source + '\nrenderSetup', {
    h: s => String(s ?? ''), toast() {}, location: { origin: 'http://test-server:8090' }, Event,
    setTimeout: () => 1, clearTimeout() {},
    api: {
      library: async () => ({ sync: { lastSuccessAt: defaults.synced ? '2026-11-10' : null } }),
      systemStatus: async () => ({ playbackCredential: defaults.credential }),
      channels: async () => ({ channels: defaults.channel ? [{}] : [] }),
      setup: async () => ({ tvConnected: defaults.tv }),
      jellyfinConnection: async () => ({ source: defaults.source, url: null, apiKeySaved: false, viewerUserId: null, viewerName: null }),
      testConnection: async () => ({ ok: defaults.connected }),
    },
  });
  const stop = start(root);
  await new Promise(resolve => setImmediate(resolve));
  stop();
  return root;
}

test('setup completes only after provider, playback, sync, channel and actual TV connection', async () => {
  // A finished setup stays visible as a compact, revisitable summary rather than disappearing.
  const done = await render();
  assert.equal(done.dataset.complete, 'true');
  assert.match(done.innerHTML, /Ready to watch/);
  assert.match(done.innerHTML, /Review setup/);
  for (const overrides of [{ connected: false }, { credential: 'missing' }, { synced: false }, { channel: false }, { tv: false }]) {
    const root = await render(overrides);
    assert.equal(root.hidden, false);
    assert.equal(root.dataset.complete, 'false');
  }
});

test('missing playback token and disconnected TV have actionable configuration/address guidance', async () => {
  const root = await render({ credential: 'missing', tv: false });
  assert.match(root.innerHTML, /JELLYFIN_PLAYBACK_TOKEN/);
  assert.match(root.innerHTML, /non-admin/);
  assert.match(root.innerHTML, /http:\/\/test-server:8090/);
});
