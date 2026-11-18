import { api } from "./api.js";
import { escapeHTML as h } from "./main.js";
import { renderConnectForm, renderViewerForm } from "./jellyfin-connect.js";

// Library-page checklist. Jellyfin credentials are entered here (and saved by the server) unless the
// container's environment variables provide them, in which case the steps are read-only guidance.
export function renderSetup(root) {
  let disposed = false, timer, editing = false;
  const ENV_NOTE = "Configured by container environment variables.";
  const row = (done, title, action) => `<li><b>${done ? "✓" : "○"} ${title}</b>${done ? "" : `<div>${action}</div>`}</li>`;
  const schedule = () => { clearTimeout(timer); timer = setTimeout(refresh, 30000); };
  async function changed() {
    editing = false;
    root.dispatchEvent(new Event("jellyfinchanged"));
    await refresh();
  }
  async function refresh() {
    clearTimeout(timer);
    try {
      const [library, system, channels, setup, connection, jellyfin] = await Promise.all([
        api.library(), api.systemStatus(), api.channels(), api.setup(), api.testConnection(),
        api.jellyfinConnection().catch(() => null),
      ]);
      if (disposed) return;
      const connected = connection.ok;
      const playback = system.playbackCredential === "verified non-admin";
      const synced = !!library.sync.lastSuccessAt;
      const hasChannel = channels.channels.length > 0;
      const complete = connected && playback && synced && hasChannel && setup.tvConnected;
      // Without a readable connection status, show the read-only guidance rather than forms.
      const editable = !!jellyfin && jellyfin.source !== "environment";
      let users = null;
      if (editable && connected && !playback) users = await api.jellyfinUsers().catch((error) => ({ error: error.message }));
      if (disposed) return;
      // Never replace a form the person is typing in.
      if (editing && root.querySelector?.("form")) { schedule(); return; }

      const envStep1 = `<p class="meta">${ENV_NOTE}</p><p>Set <code>JELLYFIN_URL</code> and <code>JELLYFIN_API_KEY</code>; set <code>JELLYFIN_USER_ID</code> when there are several users. Restart PrimeTime. ${h(connection.message || "")}</p>`;
      const envStep2 = `<p class="meta">${ENV_NOTE}</p><p>Set <code>JELLYFIN_PLAYBACK_TOKEN</code> to a session token for the same non-admin <code>JELLYFIN_USER_ID</code>, then restart. Current state: ${h(system.playbackCredential)}.</p>`;
      const step1 = editable
        ? (jellyfin.source === "saved" && connection.message ? `<p class="meta">${h(connection.message)}</p>` : "") + '<div data-slot="connect"></div>'
        : envStep1;
      const step2 = !editable ? envStep2
        : !connected ? '<p class="meta">Connect Jellyfin first.</p>'
        : '<div data-slot="viewer"></div>';
      root.dataset.complete = String(complete);
      root.hidden = complete;
      root.innerHTML = `<h2>Get ready to watch</h2><ol class="setup-list">
        ${row(connected, "Connect Jellyfin", step1)}
        ${row(playback, "Enable TV playback", step2)}
        ${row(synced, "Sync your library", '<p>Use <b>Sync now</b> in the Jellyfin panel below. Wait for it to finish successfully.</p>')}
        ${row(hasChannel, "Create your first channel", '<p><a href="#/channels/new">Create a channel</a>, add content, then save.</p>')}
        ${row(setup.tvConnected, "Connect a TV app", `<p>Open PrimeTime on Apple TV, Fire TV or Google TV and enter <code>${h(location.origin)}</code>. Waiting for the first successful app connection.</p>`)}
        </ol><p class="meta">Optional: enable automatic updates with the Jellyfin webhook instructions below. Set <code>FANART_API_KEY</code> and restart for channel logo suggestions.</p>`;
      const onInput = () => { editing = true; };
      const connectSlot = root.querySelector?.('[data-slot="connect"]');
      if (connectSlot) renderConnectForm(connectSlot, { url: jellyfin.url || "", onInput, onDone: changed });
      const viewerSlot = root.querySelector?.('[data-slot="viewer"]');
      if (viewerSlot && users?.error) viewerSlot.innerHTML = `<p class="meta">Couldn't load Jellyfin users: ${h(users.error)}</p>`;
      else if (viewerSlot) renderViewerForm(viewerSlot, { users: users.users, viewerUserId: jellyfin.viewerUserId, onInput, onDone: changed });
      root.dispatchEvent(new Event("setupstate"));
      if (!complete) schedule();
    } catch (error) {
      if (disposed) return;
      root.hidden = false;
      root.innerHTML = `<h2>Get ready to watch</h2><p>Setup status is unavailable: ${h(error.message)}</p>`;
      schedule();
    }
  }
  refresh();
  return () => { disposed = true; clearTimeout(timer); };
}
