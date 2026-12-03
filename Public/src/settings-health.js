// Settings → health summary: turns /api/system/status (plus whether experimental live streaming is on)
// into a short list of problems, each with one direct fix. Pure apart from escaping, so it is testable
// without a browser. Shows no credentials: the status API never returns any.
import { escapeHTML as h, formatDateTime } from "./main.js";

// In-page Settings destinations a health action may jump to.
export const SETTINGS_TARGETS = ["settings-channels", "settings-tv", "settings-integrations", "settings-library", "settings-system",
  "groups-panel", "appletv-panel", "live-panel", "integrations-panel", "jellyfin-panel", "batches-panel", "backup-panel",
  "system-panel", "logs-panel", "playout-panel"];

const MAX_CHANNELS = 3;
const settingsLink = (target, label) => ({ label, href: `#/settings?section=${target}`, jump: target });
const pageLink = (href, label) => ({ label, href });
const days = (seconds) => (seconds / 86400).toFixed(1);
const time = (run) => run ? Date.parse(run.finishedAt || run.startedAt || "") : NaN;

/// Returns problems before warnings.
export function healthItems(status, { liveEnabled = false } = {}) {
  const items = [];
  const credential = status.playbackCredential;
  const connection = (label) => settingsLink("jellyfin-panel", label);
  if (credential === "not configured") {
    items.push({ level: "problem", title: "Jellyfin is not connected",
      detail: "Connect Jellyfin to sync your library and create channels.", action: connection("Connect Jellyfin") });
  } else if (credential === "missing") {
    items.push({ level: "warning", title: "Playback user setup is incomplete",
      detail: "Choose a regular Jellyfin user when you're ready to set up viewing. You can build channels first.",
      action: connection("Choose a playback user") });
  } else if (credential !== "verified non-admin") {
    items.push({ level: "problem", title: "The playback user couldn't be verified",
      detail: "Check that Jellyfin is running and the selected user is a regular user. You can select a new playback user in Settings.",
      action: connection("Check the playback user") });
  }
  if (credential !== "not configured" && !status.jellyfinVersion) {
    items.push({ level: "warning", title: "Jellyfin didn't respond",
      detail: "PrimeTime couldn't reach Jellyfin just now. Check that Jellyfin is running and its address is right.",
      action: connection("Check the Jellyfin connection") });
  }

  const full = status.fullSync;
  if (!full) {
    items.push({ level: "warning", title: "Your library hasn't been synced",
      detail: "Channels need a synced library.", action: pageLink("#/library", "Sync on the Library page") });
  } else if (full.status === "deferred") {
    items.push({ level: "warning", title: "Library sync is waiting for Jellyfin",
      detail: "PrimeTime keeps the last synced library and retries after Jellyfin's scan.",
      action: pageLink("#/library", "View library sync") });
  } else if (full.status === "failed") {
    items.push({ level: "problem", title: "The last library sync failed",
      detail: `${formatDateTime(full.finishedAt || full.startedAt) || "Recently"}. Channels keep the last synced library until a sync succeeds.`,
      action: pageLink("#/library", "Retry on the Library page") });
  }
  const hook = status.webhookSync;
  if (hook?.status === "failed" && !(time(full) > time(hook))) {
    items.push({ level: "warning", title: "The last automatic update from Jellyfin failed",
      detail: "Recent changes in Jellyfin may be missing until the next sync. The nightly sync catches up.",
      action: pageLink("#/library", "Sync now on the Library page") });
  }

  const low = (status.channels || []).filter((c) => c.warning);
  for (const c of low.slice(0, MAX_CHANNELS)) {
    items.push({ level: "warning", title: c.seconds > 0 ? `${c.name} has only ${days(c.seconds)} days scheduled` : `${c.name} has nothing scheduled`,
      detail: "Add or fix this channel's content so its schedule can be extended.",
      action: pageLink(`#/channels/${encodeURIComponent(c.id)}`, `Open ${c.name}`) });
  }
  if (low.length > MAX_CHANNELS) {
    const more = low.length - MAX_CHANNELS;
    items.push({ level: "warning", title: `${more} more ${more === 1 ? "channel has" : "channels have"} less than 2 days scheduled`,
      detail: "Each is listed under Schedule remaining.", action: settingsLink("system-panel", "See schedule remaining") });
  }

  if (status.logging !== "ok") {
    items.push({ level: "warning", title: "Operation logs can't be written",
      detail: "PrimeTime keeps working, but new events won't be recorded. Check that the config folder is writable.",
      action: settingsLink("logs-panel", "Open logs") });
  }
  // Experimental live services only matter when live streaming is on.
  if (liveEnabled && status.live?.sidecar === "unavailable") {
    items.push({ level: "warning", title: "The live stream resolver isn't reachable",
      detail: "Live creator channels show their fallback schedule until the Streamlink sidecar container is running.",
      action: settingsLink("live-panel", "Open live streaming") });
  }
  return items.sort((a, b) => (a.level === b.level ? 0 : a.level === "problem" ? -1 : 1));
}

export function healthHTML(items) {
  if (!items.length) return `<h2>Health</h2><p class="health-ok">✓ Everything looks good. The playback user is verified, the library is synced, and every channel has at least 2 days scheduled.</p>`;
  const problems = items.filter((i) => i.level === "problem").length;
  const summary = problems ? `${problems} ${problems === 1 ? "problem needs" : "problems need"} attention` : `${items.length} ${items.length === 1 ? "thing" : "things"} to check`;
  return `<h2>Health</h2><p class="meta">${h(summary)}</p>
    <ul class="health-list">${items.map((i) => `<li class="health-item ${i.level}">
      <span class="health-level">${i.level === "problem" ? "Problem" : "Check"}</span>
      <div><b>${h(i.title)}</b><p class="meta">${h(i.detail)}</p>
        <a class="btn small" href="${h(i.action.href)}"${i.action.jump ? ` data-settings-jump="${h(i.action.jump)}"` : ""}>${h(i.action.label)}</a></div></li>`).join("")}</ul>`;
}
