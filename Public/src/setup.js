import { api } from "./api.js";
import { escapeHTML as h } from "./main.js";

// Read-only configuration guidance; credentials remain in the server environment.
export function renderSetup(root) {
  let disposed = false, timer;
  const row = (done, title, action) => `<li><b>${done ? "✓" : "○"} ${title}</b>${done ? "" : `<p>${action}</p>`}</li>`;
  async function refresh() {
    try {
      const [library, system, channels, setup, connection] = await Promise.all([
        api.library(), api.systemStatus(), api.channels(), api.setup(), api.testConnection(),
      ]);
      if (disposed) return;
      const connected = connection.ok;
      const playback = system.playbackCredential === "verified non-admin";
      const synced = !!library.sync.lastSuccessAt;
      const hasChannel = channels.channels.length > 0;
      const complete = connected && playback && synced && hasChannel && setup.tvConnected;
      root.dataset.complete = String(complete);
      root.hidden = complete;
      root.innerHTML = `<h2>Get ready to watch</h2><ol class="setup-list">
        ${row(connected, "Connect Jellyfin", 'Set <code>JELLYFIN_URL</code> and <code>JELLYFIN_API_KEY</code>; set <code>JELLYFIN_USER_ID</code> when there are several users. Restart PrimeTime. ' + h(connection.message || ""))}
        ${row(playback, "Enable TV playback", 'Set <code>JELLYFIN_PLAYBACK_TOKEN</code> to a session token for the same non-admin <code>JELLYFIN_USER_ID</code>, then restart. Current state: ' + h(system.playbackCredential) + '.')}
        ${row(synced, "Sync your library", 'Use <b>Sync now</b> in the Jellyfin panel below. Wait for it to finish successfully.')}
        ${row(hasChannel, "Create your first channel", '<a href="#/channels/new">Create a channel</a>, add content, then save.')}
        ${row(setup.tvConnected, "Connect a TV app", `Open PrimeTime on Apple TV, Fire TV or Google TV and enter <code>${h(location.origin)}</code>. Waiting for the first successful app connection.`)}
        </ol><p class="meta">Optional: enable automatic updates with the Jellyfin webhook instructions below. Set <code>FANART_API_KEY</code> and restart for channel logo suggestions.</p>`;
      root.dispatchEvent(new Event("setupstate"));
      if (!complete) timer = setTimeout(refresh, 30000);
    } catch (error) {
      if (disposed) return;
      root.hidden = false;
      root.innerHTML = `<h2>Get ready to watch</h2><p>Setup status is unavailable: ${h(error.message)}</p>`;
      timer = setTimeout(refresh, 30000);
    }
  }
  refresh();
  return () => { disposed = true; clearTimeout(timer); };
}
