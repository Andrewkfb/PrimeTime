// Settings: health summary, section navigation, channel groups, renumbering, server-wide TV settings,
// integrations, the Jellyfin connection, the playout panel and appearance.
import { api } from "./api.js";
import { escapeHTML as h, toast, formatDateTime } from "./main.js";
import { renderConnectionPanel } from "./jellyfin-connect.js";
import { renderLogsPanel } from "./logs.js";
import { healthItems, healthHTML, SETTINGS_TARGETS } from "./settings-health.js";
import { renderIntegrations } from "./settings-integrations.js";
import { renderTVSettings, hasUnsavedTVSettings } from "./settings-tv.js";

/// True while server-wide TV settings have unsaved edits (the page warns before closing).
export function hasUnsavedSettings() { return hasUnsavedTVSettings(); }

const SECTIONS = [["settings-channels", "Channels"], ["settings-integrations", "Integrations"],
  ["settings-library", "Library and Jellyfin"], ["settings-tv", "TV apps"], ["settings-system", "System"]];

const THEME_KEY = "primetime.theme";

function storedTheme() {
  try { return localStorage.getItem(THEME_KEY) || "auto"; } catch { return "auto"; }
}

export function applyTheme(theme) {
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
  else delete document.documentElement.dataset.theme;
  try { theme === "auto" ? localStorage.removeItem(THEME_KEY) : localStorage.setItem(THEME_KEY, theme); } catch {}
}

export function renderSettings(view, query = new URLSearchParams()) {
  const state = { groups: [], disposed: false, health: null };
  const section = (id, title, body) => `<section class="settings-section" id="${id}" aria-labelledby="${id}-title" tabindex="-1">
      <h2 class="settings-section-title" id="${id}-title">${h(title)}</h2>${body}</section>`;
  view.innerHTML = `
    <div class="page-head"><h1>Settings</h1><span class="spacer"></span>
      <button type="button" class="btn small" data-refresh-health>Refresh health</button></div>
    <section class="panel health-panel" id="health-panel" aria-live="polite"><h2>Health</h2><p class="meta">Checking…</p></section>
    <nav class="settings-nav" aria-label="Settings sections">${SECTIONS.map(([id, label]) =>
      `<a href="#/settings?section=${id}" data-settings-jump="${id}">${h(label)}${id === "settings-tv" ? '<span class="unsaved-dot" data-tv-dirty hidden> · Unsaved</span>' : ""}</a>`).join("")}</nav>
    ${section("settings-channels", "Channels", `
    <section class="panel"><h2>Channel setup</h2>
      <a class="btn" href="#/channels?setup=resume">Resume setup</a></section>
    <section class="panel" id="groups-panel"><h2>Channel groups</h2><p class="meta">Loading…</p></section>
    <section class="panel" id="renumber-panel"><h2>Renumber channels</h2>
      <a class="btn" href="#/channels?action=renumber">Renumber in Channels</a></section>
    <section class="panel" id="live-panel"><h2>Live creator streaming</h2><p class="meta">Loading…</p></section>`)}
    ${section("settings-integrations", "Integrations", `
    <section class="panel" id="integrations-panel"></section>`)}
    ${section("settings-library", "Library and Jellyfin", `
    <section class="panel" id="jellyfin-panel"><h2>Jellyfin connection</h2><p class="meta">Loading…</p></section>
    <section class="panel" id="batches-panel"><h2>Recent metadata batches</h2><p class="meta">Loading…</p></section>
    <section class="panel" id="backup-panel"><h2>Backup</h2><p>Download your channels, collections, schedules, settings and uploaded artwork. Keep the backup somewhere private; it contains library metadata and paths.</p>
      <a class="btn" href="/api/system/backup" download="primetime-backup.json">Download backup</a>
      <p class="meta">Jellyfin, media and environment credentials are backed up separately. Restoring requires stopping PrimeTime.</p></section>`)}
    ${section("settings-tv", "Optional TV apps", `
    <details class="panel" id="tv-options"><summary>PrimeTime for Apple TV, Fire TV and Google TV</summary>
      <p>Open the PrimeTime app and enter <code>${h(location.origin)}</code>. For playback, <a href="#/settings?section=jellyfin-panel" data-settings-jump="jellyfin-panel">choose a Jellyfin playback user</a>.</p>
      <button type="button" class="btn small" data-check-tv-connection>Check app connection</button>
      <p class="meta" role="status" data-tv-connection-status></p>
      <section id="appletv-panel"><h2>TV app settings</h2><p class="meta">Loading…</p></section>
    </details>`)}
    ${section("settings-system", "System", `
    <section class="panel" id="system-panel"><h2>System Status</h2><p class="meta">Loading…</p></section>
    <section class="panel" id="logs-panel"><h2>Logs</h2><p class="meta">Loading…</p></section>
    <section class="panel" id="playout-panel"><h2>Playout</h2><p class="meta">Loading…</p></section>
    <section class="panel" id="appearance-panel"></section>`)}`;
  // Section links scroll within the page without re-routing, so forms being typed in are kept.
  view.addEventListener("click", onJump);
  renderIntegrations(view.querySelector("#integrations-panel"), location, {
    isDisposed: () => state.disposed,
    showViewing: ["settings-integrations", "integrations-panel"].includes(query.get("section")),
  });
  loadSystem();
  const refreshHealth = view.querySelector("[data-refresh-health]");
  refreshHealth.addEventListener("click", async () => {
    refreshHealth.disabled = true;
    await loadSystem();
    refreshHealth.disabled = false;
  });
  renderLogsPanel(view.querySelector("#logs-panel"), () => state.disposed);
  loadBatches();
  renderConnectionPanel(view.querySelector("#jellyfin-panel"), () => state.disposed);
  loadGroups();
  loadLive();
  const tvOptions = view.querySelector("#tv-options");
  let tvLoaded = false;
  tvOptions.addEventListener("toggle", loadTVOptions);
  view.querySelector("[data-check-tv-connection]").addEventListener("click", checkTVConnection);
  markTVDirty(hasUnsavedTVSettings());
  loadPlayout();
  renderAppearance();
  if (SETTINGS_TARGETS.includes(query.get("section"))) jumpTo(query.get("section"), false);

  function loadTVOptions() {
    if (!tvOptions.open || tvLoaded) return;
    tvLoaded = true;
    renderTVSettings(view.querySelector("#appletv-panel"), { isDisposed: () => state.disposed, onDirtyChange: markTVDirty });
  }

  async function checkTVConnection(event) {
    const button = event.currentTarget, status = view.querySelector("[data-tv-connection-status]");
    button.disabled = true;
    status.textContent = "Checking…";
    try {
      const { tvConnected } = await api.setup();
      status.textContent = tvConnected ? "A PrimeTime TV app has connected. Tune a channel in the app to check playback."
        : "No PrimeTime TV app has connected yet. Open the app, enter the address above and check again.";
    } catch (error) { status.textContent = error.message; }
    button.disabled = false;
  }

  function markTVDirty(dirty) {
    const marker = view.querySelector("[data-tv-dirty]");
    if (marker) marker.hidden = !dirty;
  }

  function onJump(event) {
    const link = event.target.closest?.("[data-settings-jump]");
    if (!link || !SETTINGS_TARGETS.includes(link.dataset.settingsJump)) return;
    event.preventDefault();
    history.replaceState(null, "", link.getAttribute("href"));
    jumpTo(link.dataset.settingsJump, true);
  }

  function jumpTo(id, smooth) {
    const target = view.querySelector(`#${id}`);
    if (!target) return;
    if (id === "settings-tv" || id === "appletv-panel") { tvOptions.open = true; loadTVOptions(); }
    const motion = smooth && !matchMedia("(prefers-reduced-motion: reduce)").matches ? "smooth" : "auto";
    target.scrollIntoView({ behavior: motion, block: "start" });
    if (!target.hasAttribute("tabindex")) target.setAttribute("tabindex", "-1");
    target.focus({ preventScroll: true });
  }

  async function loadLive() {
    const el = view.querySelector("#live-panel");
    try {
      const settings = await api.liveSettings();
      if (state.disposed) return;
      el.innerHTML = `<h2>Live creator streaming</h2>
        <label><input type="checkbox" role="switch" id="live-enabled" aria-describedby="live-note" ${settings.enabled ? "checked" : ""}> Enable Twitch and YouTube live channels</label>
        <p class="meta" id="live-note">Experimental and off by default. With live streaming off, channels play their fallback schedules. PrimeTime keeps your saved creator settings. This switch saves immediately.</p>`;
      const toggle = el.querySelector("#live-enabled");
      toggle.addEventListener("change", async () => {
        toggle.disabled = true;
        try { await api.saveLiveSettings({ enabled: toggle.checked }); toast("Live streaming settings saved"); loadSystem(); }
        catch (error) { toggle.checked = !toggle.checked; toast(error.message); }
        finally { toggle.disabled = false; }
      });
    } catch (error) { if (!state.disposed) el.innerHTML = `<h2>Live creator streaming</h2><p>${h(error.message)}</p>`; }
  }

  async function loadSystem() {
    const el = view.querySelector("#system-panel"), health = view.querySelector("#health-panel");
    try {
      const [p, live] = await Promise.all([api.systemStatus(), api.liveSettings().catch(() => null)]);
      if (state.disposed) return;
      const liveEnabled = !!live?.enabled;
      // Leave the existing health summary in place when the result hasn't changed.
      const summary = healthHTML(healthItems(p, { liveEnabled }));
      if (state.health !== summary) { state.health = summary; health.innerHTML = summary; }
      const run = (r) => r ? `${h(({ ok: "Succeeded", running: "Running", failed: "Failed" })[r.status] || r.status)} · ${formatDateTime(r.finishedAt || r.startedAt)}` : "Not run";
      const credential = { "verified non-admin": "Verified", missing: "Not set up", "not configured": "Jellyfin not connected" }[p.playbackCredential] || "Couldn't be verified";
      const liveFacts = `<dt>Streamlink</dt><dd>${h(p.live?.sidecar || "Not configured")}${p.live?.streamlinkVersion ? ` · ${h(p.live.streamlinkVersion)}` : ""}</dd>
        <dt>Twitch token</dt><dd>${h(p.live?.twitchToken || "Not configured")}</dd>
        <dt>YouTube quota</dt><dd>${p.live ? `${p.live.youtubeUsed} / ${p.live.youtubeBudget} units · ${h(p.live.youtubeDay)} (Pacific)` : "Not configured"}</dd>`;
      const raw = (r) => r ? h([r.status, r.startedAt, r.finishedAt].filter(Boolean).join(" · ")) : "none";
      el.innerHTML = `<h2>System Status</h2><dl class="facts">
        <dt>Full sync</dt><dd>${run(p.fullSync)}</dd><dt>Webhook sync</dt><dd>${run(p.webhookSync)}</dd>
        <dt>Nightly extension</dt><dd>${p.nightly ? formatDateTime(p.nightly) : "Not run"}</dd>
        <dt>Jellyfin</dt><dd>${h(p.jellyfinVersion || "Unavailable")}</dd>
        <dt>Playback user</dt><dd>${h(credential)}</dd>
        ${liveEnabled ? liveFacts : ""}
        <dt>Operation logs</dt><dd>${p.logging === "ok" ? "Recording" : "Unavailable"}</dd></dl>
        <h3>Schedule remaining</h3><ul class="settings-list">${p.channels.map((c) => `<li>${h(c.name)}<span class="spacer"></span><span class="${c.warning ? "badge flagged" : "meta"}">${(c.seconds / 86400).toFixed(1)} days${c.warning ? " · below 2 days" : ""}</span>${c.warning ? `<a class="btn small" href="#/channels/${encodeURIComponent(c.id)}">Open channel</a>` : ""}</li>`).join("") || '<li class="meta">No channels yet.</li>'}</ul>
        <details><summary>Technical details</summary><dl class="facts">
          <dt>Playback credential</dt><dd>${h(p.playbackCredential)}</dd>
          <dt>Full sync (raw)</dt><dd>${raw(p.fullSync)}</dd><dt>Webhook sync (raw)</dt><dd>${raw(p.webhookSync)}</dd>
          <dt>Nightly (raw)</dt><dd>${h(p.nightly || "none")}</dd><dt>Logging</dt><dd>${h(p.logging)}</dd>
          ${liveEnabled ? "" : `<dt>Live streaming</dt><dd>Off. These experimental services aren't used while it is off.</dd>${liveFacts}`}</dl></details>`;
    } catch (error) {
      if (state.disposed) return;
      el.innerHTML = `<h2>System Status</h2><p>${h(error.message)}</p>`;
      state.health = null;
      health.innerHTML = `<h2>Health</h2><p class="meta">Health is unavailable: ${h(error.message)}</p>`;
    }
  }

  async function loadBatches() {
    const el = view.querySelector("#batches-panel");
    try {
      const { batches } = await api.recentBatches();
      if (state.disposed) return;
      el.innerHTML = `<h2>Recent metadata batches</h2><p class="meta">Revert restores the fields changed by a batch in Jellyfin. Items edited again since that batch are skipped.</p>
        <ul class="settings-list">${batches.map((b) => `<li>${formatDateTime(b.createdAt)} · ${b.remaining} remaining<span class="spacer"></span><button class="btn small" data-revert="${h(b.id)}" ${b.remaining ? "" : "disabled"}>Revert</button></li>`).join("") || '<li class="meta">No recent batches.</li>'}</ul><div id="revert-result"></div>`;
      el.querySelectorAll("[data-revert]").forEach((button) => button.addEventListener("click", async () => {
        if (button.dataset.confirm !== "yes") { button.dataset.confirm = "yes"; button.textContent = "Confirm revert"; return; }
        button.disabled = true;
        try {
          const result = await api.revertBatch(button.dataset.revert);
          if (state.disposed) return;
          toast(`Reverted ${result.changed} items; ${result.failed} skipped or failed`);
          await loadBatches();
          if (!state.disposed) el.querySelector("#revert-result").innerHTML = result.items.filter((i) => i.error).map((i) => `<p>${h(i.title)}: ${h(i.error)}</p>`).join("");
        } catch (error) { toast(error.message); button.disabled = false; }
      }));
    } catch (error) { if (!state.disposed) el.innerHTML = `<h2>Recent metadata batches</h2><p>${h(error.message)}</p>`; }
  }

  // MARK: Groups

  async function loadGroups() {
    try {
      state.groups = (await api.groups()).groups;
    } catch (error) {
      document.getElementById("groups-panel").innerHTML = `<h2>Channel groups</h2><p class="meta">${h(error.message)}</p>`;
      return;
    }
    if (state.disposed) return;
    renderGroups();
  }

  function renderGroups() {
    const el = document.getElementById("groups-panel");
    el.innerHTML = `<h2>Channel groups</h2>
      <p class="meta">Use groups to filter the guide. A channel can belong to several groups. Deleting a group keeps its channels.</p>
      <ul class="settings-list">${state.groups.map((g) => `
        <li data-id="${g.id}"><input value="${h(g.name)}" maxlength="40" aria-label="Group name"><span class="meta">${g.channelCount} ${g.channelCount === 1 ? "channel" : "channels"}</span>
          <span class="spacer"></span><button type="button" class="btn small" data-rename>Rename</button><button type="button" class="btn small" data-delete>Delete</button><button type="button" class="btn small" data-cancel-delete hidden>Cancel</button></li>`).join("")
        || `<li class="meta">No groups yet.</li>`}</ul>
      <div class="field-row"><input id="group-name" placeholder="New group, e.g. Sitcoms" maxlength="40" aria-label="New group name">
        <button type="button" class="btn" id="group-add">Add group</button></div>`;
    el.querySelector("#group-add").addEventListener("click", addGroup);
    el.querySelector("#group-name").addEventListener("keydown", (e) => { if (e.key === "Enter") addGroup(); });
    el.querySelectorAll("li[data-id]").forEach((li) => {
      const id = Number(li.dataset.id);
      li.querySelector("[data-rename]").addEventListener("click", async () => {
        try { await api.renameGroup(id, li.querySelector("input").value); toast("Renamed"); loadGroups(); } catch (error) { toast(error.message); }
      });
      li.querySelector("[data-cancel-delete]").addEventListener("click", () => {
        const button = li.querySelector("[data-delete]");
        delete button.dataset.armed; button.textContent = "Delete"; button.classList.remove("danger");
        li.querySelector("[data-cancel-delete]").hidden = true;
      });
      li.querySelector("[data-delete]").addEventListener("click", async (event) => {
        const button = event.currentTarget;
        if (button.dataset.armed !== "1") { button.dataset.armed = "1"; button.textContent = "Confirm delete"; button.classList.add("danger"); li.querySelector("[data-cancel-delete]").hidden = false; return; }
        try { await api.deleteGroup(id); toast("Group deleted; its channels stay"); loadGroups(); } catch (error) { toast(error.message); }
      });
    });
  }

  async function addGroup() {
    const input = document.getElementById("group-name");
    if (!input.value.trim()) return;
    try { await api.createGroup(input.value); loadGroups(); } catch (error) { toast(error.message); }
  }

  // MARK: Playout

  async function loadPlayout() {
    const el = document.getElementById("playout-panel");
    try {
      const p = await api.playout();
      if (state.disposed) return;
      el.innerHTML = `<h2>Playout</h2><dl class="facts">
        <dt>Horizon</dt><dd>${p.horizonDays} days, extended nightly at 3:00 AM</dd>

        <dt>Time zone</dt><dd>${h(p.timeZone)}</dd>
        <dt>Programming changes</dt><dd>Rebuild after the current program and its filler break</dd>
        <dt>Scheduled</dt><dd>${p.airings} airings on ${p.channels} channels${p.lastAiringEnd ? `, through ${formatDateTime(p.lastAiringEnd)}` : ""}</dd>
        </dl><details><summary>Technical details</summary><dl class="facts"><dt>Database</dt><dd class="path">${h(p.databasePath)}</dd><dt>Schema version</dt><dd>${p.schemaVersion}</dd><dt>Shuffle</dt><dd>SplitMix64, reshuffled each day</dd></dl></details>`;
    } catch (error) {
      el.innerHTML = `<h2>Playout</h2><p class="meta">${h(error.message)}</p>`;
    }
  }

  // MARK: Appearance

  function renderAppearance() {
    const theme = storedTheme();
    const options = [["auto", "Automatic"], ["light", "Light"], ["dark", "Dark"]];
    const el = document.getElementById("appearance-panel");
    el.innerHTML = `<h2>Appearance</h2>
      <div class="segmented" role="group" aria-label="Theme">
        ${options.map(([value, label]) => `<button type="button" data-theme-option="${value}" aria-pressed="${value === theme}">${h(label)}</button>`).join("")}
      </div>
      <p class="meta">Automatic follows your system's light or dark setting.</p>`;
    el.querySelectorAll("[data-theme-option]").forEach((button) => button.addEventListener("click", () => {
      applyTheme(button.dataset.themeOption);
      el.querySelectorAll("[data-theme-option]").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
    }));
  }

  return () => { state.disposed = true; view.removeEventListener("click", onJump); };
}
