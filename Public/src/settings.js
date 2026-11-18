// Settings: channel groups, renumbering, the playout panel, server-wide TV settings and appearance.
import { api } from "./api.js";
import { escapeHTML as h, toast, formatDateTime } from "./main.js";
import { renderConnectionPanel } from "./jellyfin-connect.js";
import { renderLogsPanel } from "./logs.js";

const THEME_KEY = "primetime.theme";

function storedTheme() {
  try { return localStorage.getItem(THEME_KEY) || "auto"; } catch { return "auto"; }
}

export function applyTheme(theme) {
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
  else delete document.documentElement.dataset.theme;
  try { theme === "auto" ? localStorage.removeItem(THEME_KEY) : localStorage.setItem(THEME_KEY, theme); } catch {}
}

export function renderSettings(view) {
  const state = { groups: [], disposed: false };
  view.innerHTML = `
    <div class="page-head"><h1>Settings</h1></div>
    <h2>Channels</h2>
    <section class="panel" id="groups-panel"><h2>Channel groups</h2><p class="meta">Loading…</p></section>
    <section class="panel" id="renumber-panel"></section>
    <h2>TV apps</h2>
    <section class="panel" id="appletv-panel"><h2>TV apps</h2><p class="meta">Loading…</p></section>
    <section class="panel" id="live-panel"><h2>Live creator streaming</h2><p class="meta">Loading…</p></section>
    <h2>Library and Jellyfin</h2>
    <section class="panel" id="jellyfin-panel"><h2>Jellyfin connection</h2><p class="meta">Loading…</p></section>
    <section class="panel" id="batches-panel"><h2>Recent metadata batches</h2><p class="meta">Loading…</p></section>
    <section class="panel"><h2>Backup</h2><p>Download your channels, collections, schedules, settings and uploaded artwork. Keep the backup somewhere private; it contains library metadata and paths.</p>
      <a class="btn" href="/api/system/backup" download="primetime-backup.json">Download backup</a>
      <p class="meta">Jellyfin, media and environment credentials are backed up separately. Restoring requires stopping PrimeTime.</p></section>
    <h2>System</h2>
    <section class="panel" id="system-panel"><h2>System Status</h2><p class="meta">Loading…</p></section>
    <section class="panel" id="logs-panel"><h2>Logs</h2><p class="meta">Loading…</p></section>
    <section class="panel" id="playout-panel"><h2>Playout</h2><p class="meta">Loading…</p></section>
    <section class="panel" id="appearance-panel"></section>`;
  loadSystem();
  renderLogsPanel(view.querySelector("#logs-panel"), () => state.disposed);
  loadBatches();
  renderConnectionPanel(view.querySelector("#jellyfin-panel"), () => state.disposed);
  const statusTimer = setInterval(loadSystem, 30000);
  loadGroups();
  loadLive();
  loadAppleTV();
  loadPlayout();
  renderAppearance();

  async function loadLive() {
    const el = view.querySelector("#live-panel");
    try {
      const settings = await api.liveSettings();
      if (state.disposed) return;
      el.innerHTML = `<h2>Live creator streaming</h2>
        <label><input type="checkbox" role="switch" id="live-enabled" aria-describedby="live-note" ${settings.enabled ? "checked" : ""}> Enable Twitch and YouTube live channels</label>
        <p class="meta" id="live-note">Experimental. Off by default. When disabled, channels use their fallback schedules. Saved creator settings are kept. Applies to all TV apps.</p>`;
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
    const el = view.querySelector("#system-panel");
    try {
      const p = await api.systemStatus();
      if (state.disposed) return;
      const run = (r) => r ? `${h(({ ok: "Succeeded", running: "Running", failed: "Failed" })[r.status] || r.status)} · ${formatDateTime(r.finishedAt || r.startedAt)}` : "Not run";
      el.innerHTML = `<h2>System Status</h2><dl class="facts">
        <dt>Full sync</dt><dd>${run(p.fullSync)}</dd><dt>Webhook sync</dt><dd>${run(p.webhookSync)}</dd>
        <dt>Nightly extension</dt><dd>${p.nightly ? formatDateTime(p.nightly) : "Not run"}</dd>
        <dt>Jellyfin</dt><dd>${h(p.jellyfinVersion || "Unavailable")}</dd>
        <dt>Playback credential</dt><dd>${h(p.playbackCredential)}</dd>
        <dt>Streamlink</dt><dd>${h(p.live?.sidecar || "Not configured")}${p.live?.streamlinkVersion ? ` · ${h(p.live.streamlinkVersion)}` : ""}</dd>
        <dt>Twitch token</dt><dd>${h(p.live?.twitchToken || "Not configured")}</dd>
        <dt>YouTube quota</dt><dd>${p.live ? `${p.live.youtubeUsed} / ${p.live.youtubeBudget} units · ${h(p.live.youtubeDay)} (Pacific)` : "Not configured"}</dd>
        <dt>Operation logs</dt><dd>${h(p.logging)}</dd></dl>
        <h3>Schedule remaining</h3><ul class="settings-list">${p.channels.map((c) => `<li>${h(c.name)}<span class="spacer"></span><span class="${c.warning ? "badge flagged" : "meta"}">${(c.seconds / 86400).toFixed(1)} days${c.warning ? " · below 2 days" : ""}</span></li>`).join("") || '<li class="meta">No channels yet.</li>'}</ul>`;
    } catch (error) { if (!state.disposed) el.innerHTML = `<h2>System Status</h2><p>${h(error.message)}</p>`; }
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
    renderRenumber();
  }

  function renderGroups() {
    const el = document.getElementById("groups-panel");
    el.innerHTML = `<h2>Channel groups</h2>
      <p class="meta">Groups filter the guide on TV apps and here. A channel can be in several. Deleting a group keeps its channels.</p>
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

  // MARK: Renumber

  function renderRenumber() {
    const el = document.getElementById("renumber-panel");
    el.innerHTML = `<h2>Renumber</h2>
      <p class="meta">Renumbers a group's channels in their current order. Preview first; conflicts with other channels block the change.</p>
      <div class="field-row">
        <label class="field"><span>Channels</span><select id="rn-group"><option value="">All channels</option>
          ${state.groups.map((g) => `<option value="${g.id}">${h(g.name)}</option>`).join("")}</select></label>
        <label class="field number"><span>Start</span><input id="rn-start" inputmode="numeric" value="101" maxlength="3"></label>
        <label class="field"><span>Step</span><select id="rn-step">${[1, 2, 5, 10].map((s) => `<option>${s}</option>`).join("")}</select></label>
        <button type="button" class="btn" id="rn-preview">Preview</button>
      </div>
      <div id="rn-result"></div>`;
    el.querySelector("#rn-preview").addEventListener("click", () => renumber(false));
  }

  function renumberBody(apply) {
    const group = document.getElementById("rn-group").value;
    return { groupID: group ? Number(group) : null, start: Number(document.getElementById("rn-start").value),
      step: Number(document.getElementById("rn-step").value), apply };
  }

  async function renumber(apply) {
    const out = document.getElementById("rn-result");
    try {
      const result = await api.renumber(renumberBody(apply));
      if (result.applied) { toast("Channels renumbered"); out.innerHTML = ""; loadGroups(); return; }
      const conflicts = result.changes.filter((c) => c.conflict).length;
      out.innerHTML = result.changes.length ? `
        <div class="table-wrap"><table><thead><tr><th>Channel</th><th class="num">From</th><th class="num">To</th><th>Conflict</th></tr></thead><tbody>
          ${result.changes.map((c) => `<tr><td>${h(c.name)}</td><td class="num">${c.from}</td><td class="num">${c.to}</td>
            <td>${c.conflict ? `<span class="badge flagged">${h(c.conflict)}</span>` : ""}</td></tr>`).join("")}</tbody></table></div>
        <div class="field-row" style="margin-top:8px">${conflicts ? `<span class="badge flagged">${conflicts} conflict${conflicts === 1 ? "" : "s"}: choose another start</span>`
          : `<button type="button" class="btn primary" id="rn-apply">Apply</button>`}</div>` : `<p class="meta">No channels to renumber.</p>`;
      out.querySelector("#rn-apply")?.addEventListener("click", () => renumber(true));
    } catch (error) {
      out.innerHTML = `<p class="meta">${h(error.message)}</p>`;
    }
  }

  // MARK: TV apps

  async function loadAppleTV() {
    const el = document.getElementById("appletv-panel");
    let settings, clips;
    try { [settings, clips] = await Promise.all([api.appleTV(), api.transitionClips()]); }
    catch (error) { el.innerHTML = `<h2>TV apps</h2><p class="meta">${h(error.message)}</p>`; return; }
    if (state.disposed) return;
    const select = (id, value, options) => `<select id="${id}">${options.map(([v, l]) => `<option value="${v}" ${String(v) === String(value) ? "selected" : ""}>${h(l)}</option>`).join("")}</select>`;
    el.innerHTML = `<h2>TV apps</h2>
      <p class="meta">These apply to every TV app and can also be changed on any TV app. Only the server address and Reduce Motion stay per device.</p>
      <div class="settings-grid">
        <label><input type="checkbox" id="tv-boot" ${settings.bootToLastChannel ? "checked" : ""}> Boot into the last channel</label><span></span>
        <span>Info banner hides after</span>${select("tv-banner", settings.bannerSeconds, [[3, "3 seconds"], [5, "5 seconds"], [8, "8 seconds"]])}
        <span>Guide window</span>${select("tv-window", settings.guideWindowMinutes, [[120, "2 hours"], [150, "2½ hours"], [180, "3 hours"]])}
        <span>Hold up or down to jump to the top or bottom</span>${select("tv-hold", settings.holdToJumpSeconds, [[2, "2 seconds"], [3, "3 seconds"], [0, "Off"]])}
        <span>Channel-change transition</span>${select("tv-transition", settings.transition, [["static", "Built-in static"], ["clip", "Video clip"], ["none", "None"]])}
        <span>Transition clip (up to 3 seconds)</span>${select("tv-clip", settings.transitionClipItemID ?? "", [["", "Choose a clip…"], ...clips.clips.map(c => [c.id, c.path || c.title])])}
        <label><input type="checkbox" id="tv-wait" ${settings.transitionWaitForReady ? "checked" : ""}> Keep transition until video is ready (up to 4 seconds)</label><span></span>
        <label><input type="checkbox" id="tv-sound" ${settings.transitionSound ? "checked" : ""}> Play transition clip sound</label><span></span>
        <span>Auto Play (on-demand)</span>${select("tv-autoplay", settings.autoPlay, [["next", "Play next item"], ["prompt", "Prompt"], ["off", "Off"]])}
      </div>
      <p class="meta">Choose a short playable video from your Jellyfin Videos library. Each TV app downloads and caches it.</p>
      <button type="button" class="btn primary" id="tv-save">Save TV settings</button>`;
    el.querySelector("#tv-save").addEventListener("click", async () => {
      const body = {
        ...settings,
        bootToLastChannel: el.querySelector("#tv-boot").checked,
        bannerSeconds: Number(el.querySelector("#tv-banner").value),
        guideWindowMinutes: Number(el.querySelector("#tv-window").value),
        holdToJumpSeconds: Number(el.querySelector("#tv-hold").value),
        transition: el.querySelector("#tv-transition").value,
        transitionClipItemID: Number(el.querySelector("#tv-clip").value) || null,
        transitionWaitForReady: el.querySelector("#tv-wait").checked,
        transitionSound: el.querySelector("#tv-sound").checked,
        autoPlay: el.querySelector("#tv-autoplay").value,
      };
      try { settings = await api.saveAppleTV(body); toast("TV settings saved"); } catch (error) { toast(error.message); }
    });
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
        <dt>On save</dt><dd>Rebuilds from the end of the current airing</dd>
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

  return () => { state.disposed = true; clearInterval(statusTimer); };
}
