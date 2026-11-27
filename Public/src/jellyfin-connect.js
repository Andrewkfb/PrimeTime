// Shared Jellyfin connection UI: the connect form, the playback user form and the Settings panel.
// Secrets are only ever read from the form, sent once and cleared; they are never stored in the page,
// the URL, web storage or the console.
import { api } from "./api.js";
import { escapeHTML as h, toast } from "./main.js";

const RESTARTING = "Connecting… PrimeTime is restarting its connection";

const controls = (form) => ["input", "select", "button"].flatMap((tag) => form.querySelectorAll(tag));
function setBusy(form, busy) { for (const control of controls(form)) control.disabled = busy; }
function say(status, text, kind = "") { status.className = `jf-message ${kind}`.trim(); status.innerHTML = h(text); }

// Runs one server-changing request, then waits for the server to finish reloading.
async function run(form, status, { progress, success, request, onDone }) {
  setBusy(form, true);
  say(status, progress);
  try {
    await request();
    await api.waitForServer();
    say(status, success, "ok");
    await onDone?.();
  } catch (error) {
    say(status, error.message || "Something went wrong.", "error");
  } finally {
    setBusy(form, false);
  }
}

// Accepts "192.168.1.50:8096" as well as a full address.
function normalizeURL(value) {
  const trimmed = value.trim();
  if (!trimmed) return "";
  return /^[a-z][a-z0-9+.-]*:\/\//i.test(trimmed) ? trimmed : `http://${trimmed}`;
}

export function renderConnectForm(container, { url = "", onInput, onDone } = {}) {
  container.innerHTML = `<form class="jf-form" novalidate>
    <label class="field"><span>Jellyfin address</span>
      <input name="url" type="url" inputmode="url" placeholder="http://192.168.1.50:8096" value="${h(url)}" autocomplete="off" autocapitalize="off" spellcheck="false" required>
      <small class="meta">The address you use to open Jellyfin in a browser. Use the server's network address, not localhost, unless Jellyfin runs inside this same container.</small></label>
    <label class="field"><span>Jellyfin admin username</span>
      <input name="username" type="text" autocomplete="off" autocapitalize="off" spellcheck="false"></label>
    <label class="field"><span>Admin password</span>
      <input name="password" type="password" autocomplete="new-password"></label>
    <p class="meta">PrimeTime uses the password once to create its own API key, then discards it. Playback uses a separate regular Jellyfin user.</p>
    <details><summary>Have an API key instead?</summary>
      <label class="field"><span>API key</span>
        <input name="apiKey" type="password" autocomplete="off" autocapitalize="off" spellcheck="false"></label>
      <p class="meta">Create one in Jellyfin under Dashboard → API Keys. When an API key is entered, the username and password above are ignored.</p></details>
    <div><button type="submit" class="btn primary">Connect</button></div>
    <p class="jf-message" role="status" aria-live="polite" data-jf-status></p></form>`;
  const form = container.querySelector("form"), status = container.querySelector("[data-jf-status]");
  const field = (name) => form.querySelector(`[name="${name}"]`);
  form.addEventListener("input", () => onInput?.());
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const address = normalizeURL(field("url").value);
    const apiKey = field("apiKey").value.trim(), username = field("username").value.trim(), password = field("password").value;
    if (!address) return say(status, "Enter the address of your Jellyfin server.", "error");
    if (!apiKey && !username) return say(status, "Enter the Jellyfin admin username, or use an API key.", "error");
    const body = apiKey ? { url: address, apiKey } : { url: address, username, password };
    field("url").value = address;
    field("password").value = "";
    field("apiKey").value = "";
    await run(form, status, {
      progress: RESTARTING, success: "Connected to Jellyfin.", onDone,
      request: () => api.connectJellyfin(body),
    });
  });
}

export const viewerUsers = (users) => (users || []).filter((user) => !user.isAdministrator);

export function playbackRuleSource(info) {
  if (info?.viewerName) return `Watched and Favorited conditions use the Jellyfin watch history and favorites synced for ${info.viewerName}.`;
  if (info?.source === "environment") {
    return info.viewerUserId
      ? "Watched and Favorited conditions use the Jellyfin data synced for the user set by JELLYFIN_USER_ID."
      : "Watched and Favorited conditions use the sole Jellyfin user's synced data when your server has one user. Set JELLYFIN_USER_ID to choose an account on a server with multiple users.";
  }
  if (info?.viewerUserId) return "Watched and Favorited conditions use the synced data for the selected Jellyfin playback user.";
  if (info) return "Choose a playback user in Settings → Library and Jellyfin to sync Jellyfin watch history and favorites for these conditions.";
  return "Check Settings → Library and Jellyfin for the playback user whose synced watch history and favorites drive these conditions.";
}

export function renderViewerForm(container, { users, viewerUserId = null, onInput, onDone } = {}) {
  const choices = viewerUsers(users);
  const explanation = `<p class="meta">Choose a regular (non-administrator) Jellyfin user for playback. Smart Rules use the watch history and favorites synced for this account.</p>`;
  if (!choices.length) {
    container.innerHTML = `${explanation}<p class="meta">Create a regular (non-admin) user in Jellyfin → Dashboard → Users, then reload this page.</p>`;
    return;
  }
  container.innerHTML = `${explanation}<form class="jf-form" novalidate>
    <label class="field"><span>Playback user</span>
      <select name="userId">${choices.map((user) => `<option value="${h(user.id)}"${user.id === viewerUserId ? " selected" : ""}>${h(user.name)}</option>`).join("")}</select></label>
    <label class="field"><span>Password</span>
      <input name="password" type="password" autocomplete="new-password">
      <small class="meta">Enter this user's Jellyfin password, or leave it empty if they have none.</small></label>
    <div><button type="submit" class="btn primary">Save playback user</button></div>
    <p class="jf-message" role="status" aria-live="polite" data-jf-status></p></form>`;
  const form = container.querySelector("form"), status = container.querySelector("[data-jf-status]");
  const field = (name) => form.querySelector(`[name="${name}"]`);
  form.addEventListener("input", () => onInput?.());
  form.addEventListener("change", () => onInput?.());
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const body = { userId: field("userId").value, password: field("password").value };
    field("password").value = "";
    await run(form, status, {
      progress: "Saving playback user… PrimeTime is restarting its connection", success: "Playback user saved.", onDone,
      request: () => api.setViewer(body),
    });
  });
}

// Settings panel: where the connection comes from, with change and disconnect controls.
export async function renderConnectionPanel(el, isDisposed = () => false) {
  let info;
  try { info = await api.jellyfinConnection(); }
  catch (error) { if (!isDisposed()) el.innerHTML = `<h2>Jellyfin connection</h2><p class="meta">${h(error.message)}</p>`; return; }
  if (isDisposed()) return;
  const reload = () => renderConnectionPanel(el, isDisposed);
  const environment = info.source === "environment", saved = info.source === "saved";
  const sourceLabel = { saved: "Saved in PrimeTime", environment: "Container environment variables" }[info.source] || "Not connected";
  el.innerHTML = `<h2>Jellyfin connection</h2><dl class="facts">
    <dt>Source</dt><dd>${h(sourceLabel)}</dd>
    <dt>Address</dt><dd>${info.url ? h(info.url) : "Not set"}</dd>
    <dt>Library access</dt><dd>${{ saved: "Saved API key (no administrator password is stored)", environment: "API key from JELLYFIN_API_KEY" }[info.source] || "Not set"}</dd>
    <dt>Playback user</dt><dd>${info.viewerName ? h(info.viewerName) : info.viewerUserId ? "Configured" : "Not set"}</dd></dl>
    <p class="meta">${h(playbackRuleSource(info))}</p>
    ${environment ? `<p class="meta">This connection is set by the container's environment variables. For playback, set <code>JELLYFIN_PLAYBACK_TOKEN</code> to a session token for the regular user configured by <code>JELLYFIN_USER_ID</code>. Restart PrimeTime after changing these values.</p>` : `
    <div class="field-row">
      <button type="button" class="btn" data-jf-change>${saved ? "Change connection" : "Connect Jellyfin"}</button>
      ${saved ? `<button type="button" class="btn" data-jf-viewer>${info.viewerUserId ? "Change playback user" : "Choose a playback user"}</button><button type="button" class="btn" data-jf-disconnect>Disconnect</button>` : ""}
    </div>
    ${saved ? `<p class="meta">Disconnecting clears the saved Jellyfin credentials. Connect again to resume sync and playback.</p>` : ""}
    <p class="jf-message" role="status" aria-live="polite" data-jf-panel-status></p>
    <div data-jf-slot></div>`}`;
  if (environment) return;
  const slot = el.querySelector("[data-jf-slot]"), status = el.querySelector("[data-jf-panel-status]");
  let formGeneration = 0;
  const toggle = (marker, render) => {
    formGeneration += 1;
    say(status, "");
    if (slot.dataset.shown === marker) { slot.innerHTML = ""; slot.dataset.shown = ""; return; }
    slot.dataset.shown = marker;
    render();
  };
  el.querySelector("[data-jf-change]").addEventListener("click", () => toggle("connect", () => renderConnectForm(slot, { url: info.url || "", onDone: reload })));
  el.querySelector("[data-jf-viewer]")?.addEventListener("click", () => toggle("viewer", async () => {
    const generation = formGeneration;
    say(status, "Loading Jellyfin users…");
    try {
      const { users } = await api.jellyfinUsers();
      if (isDisposed() || generation !== formGeneration) return;
      say(status, "");
      renderViewerForm(slot, { users, viewerUserId: info.viewerUserId, onDone: reload });
    } catch (error) {
      if (isDisposed() || generation !== formGeneration) return;
      slot.dataset.shown = "";
      say(status, `Couldn't load Jellyfin users. ${error.message} Select the playback user button to retry.`, "error");
    }
  }));
  const disconnect = el.querySelector("[data-jf-disconnect]");
  disconnect?.addEventListener("click", async () => {
    if (!confirm("Disconnect from Jellyfin? Sync and playback pause until you connect again. Your channels and settings are kept.")) return;
    disconnect.disabled = true;
    say(status, "Disconnecting… PrimeTime is restarting its connection");
    try {
      await api.disconnectJellyfin();
      await api.waitForServer();
      toast("Disconnected from Jellyfin");
      await reload();
    } catch (error) {
      say(status, error.message, "error");
      disconnect.disabled = false;
    }
  });
}
