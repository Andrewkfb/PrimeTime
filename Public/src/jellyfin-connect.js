// Shared Jellyfin connection UI: the connect form, the optional personal-data account, the legacy playback user
// form and the Settings panel.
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

export function personalDataSource(info) {
  if (info?.personalDataState === "pending") return "Favorites and watch history will be available after the selected Jellyfin account finishes syncing.";
  if (info?.personalName) return `Favorites and watch history are synced for ${info.personalName}.`;
  if (info?.personalUserId) return "Favorites and watch history are synced for the selected Jellyfin account.";
  if (info?.source === "environment") return "Set JELLYFIN_PERSONAL_USER_ID to sync favorites and watch history.";
  return "Select a Jellyfin account in Settings → Library and Jellyfin to sync favorites and watch history.";
}

export function renderViewerForm(container, { users, viewerUserId = null, onInput, onDone } = {}) {
  const choices = viewerUsers(users);
  const explanation = `<p class="meta">Choose a regular (non-administrator) Jellyfin user for playback.</p>`;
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

function renderPersonalAccountForm(container, users, info, onDone) {
  const selected = info.personalUserId;
  const unavailable = selected && !users.some((user) => user.id === selected);
  container.innerHTML = `<form class="jf-form" novalidate>
    <label class="field"><span>Account for favorites and watch history</span>
      <select name="userId">
        <option value="">None (library metadata only)</option>
        ${unavailable ? `<option selected disabled value="${h(selected)}">Current account unavailable</option>` : ""}
        ${users.map((user) => `<option value="${h(user.id)}"${user.id === selected ? " selected" : ""}>${h(user.name)}</option>`).join("")}
      </select>
      <small class="meta">The saved API key reads this account’s data. You can choose an administrator.</small></label>
    <div><button type="submit" class="btn primary">Save account</button></div>
    <p class="jf-message" role="status" aria-live="polite" data-jf-status></p></form>`;
  const form = container.querySelector("form"), status = container.querySelector("[data-jf-status]");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const userId = form.querySelector('[name="userId"]').value || null;
    if (unavailable && userId === selected) return say(status, "Choose an available account or None.", "error");
    await run(form, status, {
      progress: "Saving account… PrimeTime is restarting its connection", success: "Account choice saved.", onDone,
      request: () => api.setPersonalAccount(userId),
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
    <dt>Account for favorites and watch history</dt><dd>${info.personalName ? h(info.personalName) : info.personalUserId ? "Configured" : "None"}</dd></dl>
    <p class="meta">${h(personalDataSource(info))}</p>
    ${environment ? `<p class="meta">This connection is set by the container's environment variables. Restart PrimeTime after changing them.</p>
    ${info.legacyPlaybackAvailable !== false && info.viewerUserId ? `<p class="meta">Legacy playback user: ${info.viewerName ? h(info.viewerName) : "configured"} through <code>JELLYFIN_USER_ID</code> and <code>JELLYFIN_PLAYBACK_TOKEN</code>. Older tuner builds read media with it.</p>` : ""}` : `
    <div class="field-row">
      <button type="button" class="btn" data-jf-change>${saved ? "Change connection" : "Connect Jellyfin"}</button>
      ${saved ? `<button type="button" class="btn" data-jf-personal-account>Edit personal data account</button><button type="button" class="btn" data-jf-disconnect>Disconnect</button>` : ""}
    </div>
    ${saved && info.legacyPlaybackAvailable !== false ? `<details class="jf-legacy" data-jf-legacy><summary>Legacy playback user</summary>
      <p class="meta">Older tuner builds read media with a regular Jellyfin user's sign-in. Setup no longer asks for it.</p>
      <dl class="facts"><dt>Legacy playback user</dt><dd>${info.viewerName ? h(info.viewerName) : info.viewerUserId ? "Configured" : "Not set"}</dd></dl>
      <button type="button" class="btn small" data-jf-viewer>${info.viewerUserId ? "Change legacy playback user" : "Choose a legacy playback user"}</button></details>` : ""}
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
  const editAccount = (marker, retryLabel, render) => toggle(marker, async () => {
    const generation = formGeneration;
    say(status, "Loading Jellyfin users…");
    try {
      const { users } = await api.jellyfinUsers();
      if (isDisposed() || generation !== formGeneration) return;
      say(status, "");
      render(users);
    } catch (error) {
      if (isDisposed() || generation !== formGeneration) return;
      slot.dataset.shown = "";
      say(status, `Couldn't load Jellyfin users. ${error.message} Select ${retryLabel} to retry.`, "error");
    }
  });
  el.querySelector("[data-jf-viewer]")?.addEventListener("click", () => editAccount("viewer", "the legacy playback user button",
    (users) => renderViewerForm(slot, { users, viewerUserId: info.viewerUserId, onDone: reload })));
  el.querySelector("[data-jf-personal-account]")?.addEventListener("click", () => editAccount("personal", "Edit personal data account",
    (users) => renderPersonalAccountForm(slot, users, info, reload)));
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
