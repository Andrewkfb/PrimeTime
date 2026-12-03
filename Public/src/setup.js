import { api } from "./api.js";
import { escapeHTML as h } from "./main.js";
import { renderConnectForm } from "./jellyfin-connect.js";

const ENV_NOTE = "Configured by container environment variables.";
const SYNC_POLL_MS = 1500;
export const JELLYFIN_SCAN_WAIT = "Waiting for Jellyfin’s library scan. PrimeTime will retry automatically.";
const SETUP_DISMISSED_KEY = "primetime.setupDismissed";
let dismissed = false;

export function setupDismissed() {
  try { return localStorage.getItem(SETUP_DISMISSED_KEY) === "yes"; }
  catch { return dismissed; }
}

export function setSetupDismissed(value) {
  dismissed = value;
  try {
    if (value) localStorage.setItem(SETUP_DISMISSED_KEY, "yes");
    else localStorage.removeItem(SETUP_DISMISSED_KEY);
  } catch {}
}

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
async function testLibraryConnection() {
  try {
    return await api.testConnection();
  } catch (error) {
    return { ok: false, message: error.message, failure: error.status === 503 ? "unavailable" : "unchecked" };
  }
}

function when(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

// Explicit check, separate from the sync progress requests.
export const SETUP_CHECKS = {
  library: {
    title: "Library access",
    explain: "Asks Jellyfin for its libraries with PrimeTime's API key.",
    async run() {
      const [test, library] = await Promise.all([testLibraryConnection(), api.library().catch(() => null)]);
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
};

export function renderSetup(root, { channelCount: initialChannelCount = null, onSkip } = {}) {
  let disposed = false, syncTimer, editing = false, latest = null, startingSync = false;
  let refreshRun = 0;
  const opened = new Set();                       // disclosures the person opened; kept across refreshes
  const checks = { library: { state: "idle" } };
  let syncError = "";
  async function changed() {
    if (disposed) return;
    editing = false;
    root.dispatchEvent(new Event("jellyfinchanged"));
    await refresh();
  }

  function paintConnectionStatus(connection, jellyfin) {
    const slot = root.querySelector?.('[data-slot="connection-status"]');
    if (!slot) return;
    const unconfigured = jellyfin?.source === "none";
    const message = connection.ok ? "Jellyfin is reachable."
      : unconfigured ? "Jellyfin is not connected yet."
      : connection.failure === "unavailable" || connection.failure === "unchecked"
        ? "Could not check the connection. Try again."
        : connection.message || "Could not check the connection.";
    const retry = !unconfigured && !["credentials", "userRequired"].includes(connection.failure);
    slot.innerHTML = `<p class="setup-state ${connection.ok ? "ok" : unconfigured ? "" : "bad"}" role="status">${h(message)}</p>
      ${retry ? `<button type="button" class="btn small" data-setup-retry>${connection.ok ? "Continue setup" : "Retry connection"}</button>` : ""}`;
    const button = slot.querySelector?.("[data-setup-retry]");
    button?.addEventListener("click", async () => {
      button.disabled = true;
      if (connection.ok) editing = false;
      await refresh();
      button.disabled = false;
    });
  }

  function syncBody(sync) {
    const running = sync.state === "running";
    let state = "";
    if (running) {
      const step = sync.step ? `: ${h(sync.step)}` : "";
      const count = sync.stepCount ? ` (step ${Math.min((sync.stepIndex || 0) + 1, sync.stepCount)} of ${sync.stepCount})` : "";
      state = `<p class="setup-state" role="status">Syncing${count}${step}…${sync.detail ? ` <span class="meta">${h(sync.detail)}</span>` : ""}</p>`;
    } else if (syncError) {
      state = `<p class="setup-state bad" role="status">Couldn't start the sync: ${h(syncError)}</p>`;
    } else if (sync.waitingForScan) {
      state = `<p class="setup-state" role="status">${JELLYFIN_SCAN_WAIT}</p>`;
    } else if (sync.state === "failed") {
      state = `<p class="setup-state bad" role="status">The last sync failed${sync.error ? `: ${h(sync.error)}` : "."}</p>`;
    } else if (sync.lastSuccessAt) {
      state = `<p class="setup-state ok">Last synced ${h(when(sync.lastSuccessAt))}.</p>`;
    }
    const label = running ? "Syncing…" : sync.waitingForScan ? "Check again" : sync.state === "failed" || syncError ? "Try again" : sync.lastSuccessAt ? "Sync again" : "Sync library";
    return `${state}<button type="button" class="btn primary" data-setup-sync ${running ? "disabled" : ""}>${label}</button>`;
  }

  function bindSync(container) {
    container?.querySelector?.("[data-setup-sync]")?.addEventListener("click", startSync);
  }

  function paintSync(sync) {
    const slot = root.querySelector?.('[data-slot="sync"]');
    if (!slot) return;
    slot.innerHTML = syncBody(sync);
    bindSync(slot);
  }

  async function startSync() {
    if (disposed || startingSync) return;
    startingSync = true;
    syncError = "";
    paintSync({ ...(latest?.sync || {}), state: "running", step: "", detail: "" });
    try {
      await api.startSync();
    } catch (error) {
      // 409: a sync is already running; follow that one instead.
      if (error.status !== 409) syncError = error.message || "Something went wrong.";
    }
    startingSync = false;
    if (disposed) return;
    if (syncError) { paintSync({ ...(latest?.sync || {}), state: "idle" }); return; }
    // The Library page reloads its overview on this event and follows the running sync too.
    root.dispatchEvent(new Event("jellyfinchanged"));
    followSync();
  }

  function followSync(delay = SYNC_POLL_MS) {
    clearTimeout(syncTimer);
    syncTimer = setTimeout(async () => {
      if (disposed) return;
      let sync;
      try { sync = await api.syncStatus(); } catch { if (!disposed) followSync(delay); return; }
      if (disposed) return;
      const previous = latest?.sync;
      if (latest) latest.sync = sync;
      if (sync.state === "running" || sync.waitingForScan) {
        if (sync.state === "running" || previous?.state !== sync.state || previous?.waitingForScan !== sync.waitingForScan) {
          paintSync(sync);
        }
        followSync(sync.waitingForScan && sync.state !== "running" ? 5000 : SYNC_POLL_MS);
        return;
      }
      await refresh();
    }, delay);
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
    try { result = await SETUP_CHECKS[key].run(); }
    catch (error) { result = { ok: false, text: error.message || "The check didn't finish." }; }
    if (disposed) return;
    checks[key] = { state: "done", ok: result.ok, text: result.text, at: new Date().toISOString() };
    paintCheck(key);
  }

  const heading = `<div class="setup-heading"><h2 id="channel-setup-heading">Set up your first channel</h2>
    ${onSkip ? '<button type="button" class="btn small" data-skip-setup>Skip for now</button>' : ""}</div>`;

  function bindSkip() {
    if (onSkip) root.querySelector("[data-skip-setup]")?.addEventListener("click", onSkip);
  }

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
    const run = ++refreshRun;
    clearTimeout(syncTimer);
    try {
      const [library, channelCount, jellyfin] = await Promise.all([
        api.library(),
        initialChannelCount ?? api.channels().then((data) => data.channels.length),
        api.jellyfinConnection().catch(() => null),
      ]);
      if (disposed || run !== refreshRun) return;
      const sync = library.sync || {};
      const running = sync.state === "running";
      const checking = running || sync.waitingForScan;
      const counts = library.counts;
      const empty = counts?.playable === 0;
      const synced = !!sync.lastSuccessAt && library.configured !== false && !empty;
      const hasChannel = channelCount > 0;
      const complete = synced && hasChannel;
      const connection = (synced || checking) && !editing ? null : await testLibraryConnection();
      if (disposed || run !== refreshRun) return;
      const canSync = synced || checking || connection?.ok;
      // Without a readable connection status, show the read-only guidance rather than forms.
      const editable = !!jellyfin && jellyfin.source !== "environment";
      latest = { sync };
      // Never replace a form the person is typing in. A running sync is still followed in its own step.
      if (editing && root.querySelector?.("form")) {
        if (connection) paintConnectionStatus(connection, jellyfin);
        if (!complete && checking) followSync(running ? SYNC_POLL_MS : 5000);
        return;
      }

      const connectionHelp = editable
        ? '<p>Connect Jellyfin to start the sync.</p><div data-slot="connect"></div>'
        : jellyfin
          ? `<p class="meta">${ENV_NOTE} Check <code>JELLYFIN_URL</code> and <code>JELLYFIN_API_KEY</code>. If Jellyfin requires a user for catalog access, set <code>JELLYFIN_USER_ID</code>. Restart PrimeTime after changing the variables.</p>`
          : '<p class="meta">Connection settings could not be loaded. Retry the connection check or open Settings → Library and Jellyfin.</p>';
      const syncIntro = "<p>PrimeTime reads your Jellyfin libraries so you can build channels. Videos stay in Jellyfin. A large library can take a few minutes.</p>";
      const hasMedia = [counts?.movies, counts?.episodes, counts?.videos].some(count => count > 0);
      const emptyHelp = sync.lastSuccessAt && empty && !checking
        ? `<p class="setup-state bad" role="status">${hasMedia
          ? 'The synced library has no media PrimeTime can schedule. Review <a href="#/library/flagged">Playback issues</a>, then sync again after fixing the media in Jellyfin.'
          : "The synced library has no movies, episodes or videos. Check that Jellyfin has scanned your media, then sync again."}</p>` : "";
      const syncControls = canSync ? '<div data-slot="sync"></div>'
        : '<div data-slot="connection-status"></div>' + connectionHelp;
      const steps = [
        { id: "sync", title: "Sync your Jellyfin library", done: synced, body: syncIntro + emptyHelp + syncControls,
          summary: synced ? `Last synced ${h(when(sync.lastSuccessAt))}${sync.state === "failed" ? " · latest sync failed" : ""}` : "",
          doneBody: syncControls },
        { id: "channel", title: "Create your first channel", done: hasChannel,
          body: !synced ? '<p>Sync your library first so you have content to add.</p>'
            : '<p>Start with a show or a few movies. Preview what will air, then save the channel.</p><a class="btn primary" href="#/channels/new?setup=channel">Create a channel</a>',
          summary: plural(channelCount, "channel") },
      ];
      const current = steps.find((step) => !step.done);
      const list = `<ol class="setup-list">${steps.map((step) => stepHTML(step, step.done ? "done" : step === current ? "current" : "later")).join("")}</ol>`;

      root.dataset.complete = String(complete);
      root.hidden = false;
      if (complete) {
        const reviewOpen = opened.has("review");
        root.innerHTML = `<div class="setup-summary"><h2 id="channel-setup-heading">Channel setup complete</h2>
          <p class="meta">Last synced ${h(when(sync.lastSuccessAt))} · ${plural(channelCount, "channel")}</p>
          <a class="btn small" href="#/settings?section=integrations-panel">Watch in Jellyfin</a>
          <details data-disclosure="review"${reviewOpen ? " open" : ""}><summary>Review channel setup</summary>${list}${checksHTML()}</details></div>`;
      } else {
        root.innerHTML = `${heading}${list}${canSync ? checksHTML() : ""}`;
        bindSkip();
      }

      const onInput = () => { editing = true; };
      if (connection) paintConnectionStatus(connection, jellyfin);
      const connectSlot = root.querySelector?.('[data-slot="connect"]');
      if (connectSlot) renderConnectForm(connectSlot, { url: jellyfin.url || "", onInput, onDone: changed });
      for (const slot of root.querySelectorAll?.('[data-slot="sync"]') || []) { slot.innerHTML = syncBody(sync); bindSync(slot); }
      for (const key of Object.keys(checks)) for (const slot of root.querySelectorAll?.(`[data-check="${key}"]`) || []) bindCheck(slot, key);
      const disclosures = ["review", ...steps.flatMap((step) => [`done-${step.id}`, `later-${step.id}`])];
      for (const key of disclosures) {
        const details = root.querySelector?.(`details[data-disclosure="${key}"]`);
        details?.addEventListener("toggle", () => { if (details.open) opened.add(key); else opened.delete(key); });
      }
      root.dispatchEvent(new Event("setupstate"));
      if (!complete && checking) followSync(running ? SYNC_POLL_MS : 5000);
    } catch (error) {
      if (disposed || run !== refreshRun) return;
      root.hidden = false;
      if (!editing) {
        root.innerHTML = `${heading}<p role="status">Setup status is unavailable. ${h(error.message)}</p>
          <button type="button" class="btn small" data-retry-setup>Retry setup</button>`;
        bindSkip();
        root.querySelector("[data-retry-setup]").addEventListener("click", refresh);
      } else {
        paintConnectionStatus({ ok: false, failure: "unchecked" }, null);
      }
    }
  }
  if (onSkip) {
    root.innerHTML = `${heading}<p class="meta" role="status">Checking setup…</p>`;
    bindSkip();
  }
  refresh();
  return () => { disposed = true; clearTimeout(syncTimer); };
}
