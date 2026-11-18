import { api } from "./api.js";
import { escapeHTML as h } from "./main.js";
import { renderConnectForm, renderViewerForm } from "./jellyfin-connect.js";

// Library-page checklist. Jellyfin credentials are entered here (and saved by the server) unless the
// container's environment variables provide them, in which case the steps are read-only guidance.
//
// The next step to do is expanded; finished steps are one-line summaries and later steps are collapsed
// until opened. Once everything is done, the checklist becomes a one-line summary with a "Review setup"
// disclosure. Root attributes other modules read: dataset.complete and the setupstate/jellyfinchanged events.
const ENV_NOTE = "Configured by container environment variables.";
const SYNC_POLL_MS = 1500;
const REFRESH_MS = 30000;

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
function when(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

// Honest checks over existing read-only endpoints. Neither plays a video or changes anything.
export const SETUP_CHECKS = {
  library: {
    title: "Library access",
    explain: "Asks Jellyfin for its libraries with PrimeTime's API key and confirms the TV viewing user can be found.",
    async run() {
      const [test, library] = await Promise.all([api.testConnection(), api.library().catch(() => null)]);
      if (!test.ok) return { ok: false, text: test.message || "Jellyfin didn't answer." };
      const names = (test.libraries || []).map((l) => l.name);
      const counts = library?.counts;
      const cached = !library?.sync?.lastSuccessAt ? " PrimeTime hasn't synced them yet."
        : counts ? ` The last sync found ${plural(counts.movies, "movie")}, ${plural(counts.series, "show")} and ${plural(counts.videos, "video")}.` : "";
      return names.length
        ? { ok: true, text: `Jellyfin answered and lists ${plural(names.length, "library", "libraries")}: ${names.join(", ")}.${cached}` }
        : { ok: false, text: "Jellyfin answered but lists no libraries. Add a library in Jellyfin → Dashboard → Libraries." };
    },
  },
  playback: {
    title: "TV playback readiness",
    explain: "Reads the TV viewing user's sign-in status, which PrimeTime rechecks with Jellyfin every minute. It doesn't play a video: play a channel on a TV to confirm that.",
    async run({ editable }) {
      const [system, library] = await Promise.all([api.systemStatus(), api.library().catch(() => null)]);
      const credential = system.playbackCredential;
      if (credential === "verified non-admin") {
        const flagged = library?.counts?.flagged || 0;
        return { ok: true, text: `TV sign-in verified for a regular (non-administrator) Jellyfin user.${flagged ? ` ${plural(flagged, "file")} can't play on channels; see Playback issues.` : ""}` };
      }
      if (credential === "missing") return { ok: false, text: editable ? "No TV viewing user is set yet." : "JELLYFIN_PLAYBACK_TOKEN is not set." };
      if (credential === "not configured") return { ok: false, text: "Jellyfin is not connected." };
      return { ok: false, text: `PrimeTime couldn't verify the TV sign-in yet (${credential}). It rechecks every minute, so try again shortly. If it keeps failing, ${editable ? "choose the TV viewing user again" : "check JELLYFIN_PLAYBACK_TOKEN and JELLYFIN_USER_ID"}.` };
    },
  },
};

export function renderSetup(root) {
  let disposed = false, timer, syncTimer, editing = false, latest = null;
  const opened = new Set();                       // disclosures the person opened; kept across refreshes
  const checks = { library: { state: "idle" }, playback: { state: "idle" } };
  let syncError = "";
  const schedule = () => { clearTimeout(timer); timer = setTimeout(refresh, REFRESH_MS); };
  async function changed() {
    editing = false;
    root.dispatchEvent(new Event("jellyfinchanged"));
    await refresh();
  }

  // MARK: Sync step

  function syncBody(sync, connected) {
    if (!connected) return '<p class="meta">Connect Jellyfin first.</p>';
    const running = sync.state === "running";
    const intro = "<p>PrimeTime reads your Jellyfin libraries so you can build channels. Videos stay in Jellyfin. A large library can take a few minutes.</p>";
    let state = "";
    if (running) {
      const step = sync.step ? `: ${h(sync.step)}` : "";
      const count = sync.stepCount ? ` (step ${Math.min((sync.stepIndex || 0) + 1, sync.stepCount)} of ${sync.stepCount})` : "";
      state = `<p class="setup-state" role="status">Syncing${count}${step}…${sync.detail ? ` <span class="meta">${h(sync.detail)}</span>` : ""}</p>`;
    } else if (syncError) {
      state = `<p class="setup-state bad" role="status">Couldn't start the sync: ${h(syncError)}</p>`;
    } else if (sync.state === "failed") {
      state = `<p class="setup-state bad" role="status">The last sync failed${sync.error ? `: ${h(sync.error)}` : "."}</p>`;
    } else if (sync.lastSuccessAt) {
      state = `<p class="setup-state ok">Last synced ${h(when(sync.lastSuccessAt))}.</p>`;
    }
    const label = running ? "Syncing…" : sync.state === "failed" || syncError ? "Try again" : sync.lastSuccessAt ? "Sync again" : "Sync now";
    return `${intro}${state}<div><button type="button" class="btn primary" data-setup-sync ${running ? "disabled" : ""}>${label}</button></div>`;
  }

  function bindSync(container) {
    container?.querySelector?.("[data-setup-sync]")?.addEventListener("click", startSync);
  }

  function paintSync(sync) {
    const slot = root.querySelector?.('[data-slot="sync"]');
    if (!slot) return;
    slot.innerHTML = syncBody(sync, true);
    bindSync(slot);
  }

  async function startSync() {
    syncError = "";
    paintSync({ ...(latest?.sync || {}), state: "running", step: "", detail: "" });
    try {
      await api.startSync();
    } catch (error) {
      // 409: a sync is already running; follow that one instead.
      if (error.status !== 409) syncError = error.message || "Something went wrong.";
    }
    if (disposed) return;
    if (syncError) { paintSync({ ...(latest?.sync || {}), state: "idle" }); return; }
    // The Library page reloads its overview on this event and follows the running sync too.
    root.dispatchEvent(new Event("jellyfinchanged"));
    followSync();
  }

  function followSync() {
    clearTimeout(syncTimer);
    syncTimer = setTimeout(async () => {
      if (disposed) return;
      let sync;
      try { sync = await api.syncStatus(); } catch { followSync(); return; }
      if (disposed) return;
      if (latest) latest.sync = sync;
      if (sync.state === "running") { paintSync(sync); followSync(); return; }
      await refresh();
    }, SYNC_POLL_MS);
  }

  // MARK: Checks

  function checkInner(key) {
    const check = SETUP_CHECKS[key], state = checks[key];
    const result = state.state === "running" ? '<p class="setup-state" role="status">Checking…</p>'
      : state.state === "done" ? `<p class="setup-state ${state.ok ? "ok" : "bad"}" role="status">${state.ok ? "✓" : "✕"} ${h(state.text)} <span class="meta">Checked ${h(when(state.at))}.</span></p>`
      : "";
    const label = state.state === "running" ? "Checking…" : state.state === "done" ? "Check again" : "Check";
    return `<div><b>${h(check.title)}</b><p class="meta">${h(check.explain)}</p>${result}</div>
      <div><button type="button" class="btn small" data-run-check="${key}" ${state.state === "running" ? "disabled" : ""}>${label}</button></div>`;
  }

  function checksHTML() {
    return `<div class="setup-checks" data-setup-checks><h3>Checks</h3>${Object.keys(checks).map((key) =>
      `<div class="setup-check" data-check="${key}">${checkInner(key)}</div>`).join("")}</div>`;
  }

  // Repaints one check in place so nothing else on the panel (such as a half-typed form) is re-rendered.
  function paintCheck(key) {
    const slot = root.querySelector?.(`[data-check="${key}"]`);
    if (!slot) return;
    slot.innerHTML = checkInner(key);
    bindCheck(slot, key);
  }

  function bindCheck(container, key) {
    container.querySelector?.(`[data-run-check="${key}"]`)?.addEventListener("click", () => runCheck(key));
  }

  async function runCheck(key) {
    if (checks[key].state === "running") return;
    checks[key] = { state: "running" };
    paintCheck(key);
    let result;
    try { result = await SETUP_CHECKS[key].run({ editable: latest?.editable ?? false }); }
    catch (error) { result = { ok: false, text: error.message || "The check didn't finish." }; }
    if (disposed) return;
    checks[key] = { state: "done", ok: result.ok, text: result.text, at: new Date().toISOString() };
    paintCheck(key);
  }

  // MARK: Rendering

  // done → one-line summary; current → expanded; later → collapsed disclosure the person may open.
  function stepHTML(step, phase) {
    if (phase === "done") {
      const key = `done-${step.id}`;
      const more = step.doneBody
        ? `<details data-disclosure="${key}"${opened.has(key) ? " open" : ""}><summary><b>✓ ${h(step.title)}</b>${step.summary ? ` <span class="meta">· ${step.summary}</span>` : ""}</summary><div class="setup-body">${step.doneBody}</div></details>`
        : `<b>✓ ${h(step.title)}</b>${step.summary ? ` <span class="meta">· ${step.summary}</span>` : ""}`;
      return `<li class="setup-step" data-step="${step.id}" data-phase="done">${more}</li>`;
    }
    if (phase === "current") {
      return `<li class="setup-step" data-step="${step.id}" data-phase="current" aria-current="step"><b>→ ${h(step.title)}</b>
        <span class="meta">Next step</span><div class="setup-body">${step.body}</div></li>`;
    }
    const key = `later-${step.id}`;
    return `<li class="setup-step" data-step="${step.id}" data-phase="later"><details data-disclosure="${key}"${opened.has(key) ? " open" : ""}>
      <summary><b>○ ${h(step.title)}</b> <span class="meta">· Later</span></summary><div class="setup-body">${step.body}</div></details></li>`;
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
      const sync = library.sync || {};
      const synced = !!sync.lastSuccessAt;
      const channelCount = channels.channels.length;
      const hasChannel = channelCount > 0;
      const complete = connected && playback && synced && hasChannel && setup.tvConnected;
      // Without a readable connection status, show the read-only guidance rather than forms.
      const editable = !!jellyfin && jellyfin.source !== "environment";
      let users = null;
      if (editable && connected && !playback) users = await api.jellyfinUsers().catch((error) => ({ error: error.message }));
      if (disposed) return;
      latest = { sync, editable };
      // Never replace a form the person is typing in. A running sync is still followed in its own step.
      if (editing && root.querySelector?.("form")) { if (sync.state === "running") followSync(); schedule(); return; }

      const envStep1 = `<p class="meta">${ENV_NOTE}</p><p>Set <code>JELLYFIN_URL</code> and <code>JELLYFIN_API_KEY</code>; set <code>JELLYFIN_USER_ID</code> when there are several users. Restart PrimeTime. ${h(connection.message || "")}</p>`;
      const envStep2 = `<p class="meta">${ENV_NOTE}</p><p>Set <code>JELLYFIN_PLAYBACK_TOKEN</code> to a session token for the same non-admin <code>JELLYFIN_USER_ID</code>, then restart. Current state: ${h(system.playbackCredential)}.</p>`;
      const adminIntro = `<p class="meta">A Jellyfin <b>administrator</b> signs in once so PrimeTime can create its own API key for reading your library. The password is used once and not stored. TVs never use this account.</p>`;
      const viewerIntro = `<p class="meta">TVs play videos as a separate <b>regular (non-administrator)</b> Jellyfin user, and PrimeTime reads that user's watch history and favorites.</p>`;
      const step1 = editable
        ? adminIntro + (jellyfin.source === "saved" && connection.message ? `<p class="meta">${h(connection.message)}</p>` : "") + '<div data-slot="connect"></div>'
        : envStep1;
      const step2 = !editable ? envStep2
        : !connected ? `${viewerIntro}<p class="meta">Connect Jellyfin first.</p>`
        : '<div data-slot="viewer"></div>';
      const changeHint = editable ? '<p class="meta">To change it, open Settings → Library and Jellyfin → Jellyfin connection.</p>'
        : `<p class="meta">${ENV_NOTE} To change it, edit the container's variables and restart it.</p>`;
      const tvBody = `<p>Open PrimeTime on Apple TV, Fire TV or Google TV and enter <code>${h(location.origin)}</code>.</p>
        <p class="meta">This step is done when a TV app connects to PrimeTime successfully. It confirms the app reached PrimeTime, not that a video played.</p>`;
      const viewerName = jellyfin?.viewerName ? h(jellyfin.viewerName) : "";

      const steps = [
        { id: "connect", title: "Connect Jellyfin (administrator)", done: connected, body: step1,
          summary: jellyfin?.url ? `${h(jellyfin.url)}${jellyfin.source === "environment" ? " · from environment variables" : ""}` : "Connected",
          doneBody: `<p class="meta">PrimeTime reads your library with its own API key, created when an administrator signed in. No password is stored.</p>${changeHint}` },
        { id: "viewer", title: "Choose the TV viewing user", done: playback, body: step2,
          summary: viewerName ? `${viewerName} · TVs play as this user; their watch history is read` : "Verified regular (non-administrator) user",
          doneBody: `<p class="meta">TVs sign in as this regular Jellyfin user to play videos, and PrimeTime reads this user's watch history and favorites.</p>${changeHint}` },
        { id: "sync", title: "Sync your library", done: synced && sync.state !== "running", body: '<div data-slot="sync"></div>',
          summary: synced ? `Last synced ${h(when(sync.lastSuccessAt))}${sync.state === "failed" ? " · latest sync failed" : ""}` : "",
          doneBody: '<div data-slot="sync"></div>' },
        { id: "channel", title: "Create your first channel", done: hasChannel,
          body: '<p><a href="#/channels/new">Create a channel</a>, add content, then save.</p>',
          summary: plural(channelCount, "channel") },
        { id: "tv", title: "Connect a TV app", done: !!setup.tvConnected, body: tvBody,
          summary: "A TV app has connected (this doesn't confirm playback)", doneBody: tvBody },
      ];
      const current = steps.find((step) => !step.done);
      const list = `<ol class="setup-list">${steps.map((step) => stepHTML(step, step.done ? "done" : step === current ? "current" : "later")).join("")}</ol>`;
      const optional = '<p class="meta">Optional: enable automatic updates with the Jellyfin webhook instructions below. Set <code>FANART_API_KEY</code> and restart for channel logo suggestions.</p>';

      root.dataset.complete = String(complete);
      root.hidden = false;
      if (complete) {
        const reviewOpen = opened.has("review");
        root.innerHTML = `<div class="setup-summary"><h2>Setup</h2>
          <p><b>✓ Ready to watch.</b> <span class="meta">Jellyfin connected${viewerName ? ` · TV viewing user ${viewerName}` : ""} · Last synced ${h(when(sync.lastSuccessAt))} · ${plural(channelCount, "channel")} · A TV app has connected</span></p>
          <details data-disclosure="review"${reviewOpen ? " open" : ""}><summary>Review setup</summary>${list}${checksHTML()}${optional}</details></div>`;
      } else {
        root.innerHTML = `<h2>Get ready to watch</h2>${list}${connected ? checksHTML() : ""}${optional}`;
      }

      const onInput = () => { editing = true; };
      const connectSlot = root.querySelector?.('[data-slot="connect"]');
      if (connectSlot) renderConnectForm(connectSlot, { url: jellyfin.url || "", onInput, onDone: changed });
      const viewerSlot = root.querySelector?.('[data-slot="viewer"]');
      if (viewerSlot && users?.error) viewerSlot.innerHTML = `${viewerIntro}<p class="meta">Couldn't load Jellyfin users: ${h(users.error)}</p>`;
      else if (viewerSlot) renderViewerForm(viewerSlot, { users: users?.users, viewerUserId: jellyfin.viewerUserId, onInput, onDone: changed });
      for (const slot of root.querySelectorAll?.('[data-slot="sync"]') || []) { slot.innerHTML = syncBody(sync, connected); bindSync(slot); }
      for (const key of Object.keys(checks)) for (const slot of root.querySelectorAll?.(`[data-check="${key}"]`) || []) bindCheck(slot, key);
      const disclosures = ["review", ...steps.flatMap((step) => [`done-${step.id}`, `later-${step.id}`])];
      for (const key of disclosures) {
        const details = root.querySelector?.(`details[data-disclosure="${key}"]`);
        details?.addEventListener("toggle", () => { if (details.open) opened.add(key); else opened.delete(key); });
      }
      root.dispatchEvent(new Event("setupstate"));
      if (sync.state === "running") followSync();
      if (!complete) schedule();
    } catch (error) {
      if (disposed) return;
      root.hidden = false;
      root.innerHTML = `<h2>Get ready to watch</h2><p>Setup status is unavailable: ${h(error.message)}</p>`;
      schedule();
    }
  }
  refresh();
  return () => { disposed = true; clearTimeout(timer); clearTimeout(syncTimer); };
}
