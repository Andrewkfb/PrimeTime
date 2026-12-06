// Jellyfin Live TV setup and the independent XMLTV listing export.
import { api } from "./api.js";
import { escapeHTML as h, toast } from "./main.js";

const LOCAL_HOSTS = /^(localhost|127\.|\[?::1\]?$|0\.0\.0\.0$)/i;
const VIEWING_INSTALL = "docker compose -f docker-compose.ghcr.yml up -d";

export function guideURL(origin) { return `${origin}/api/guide.xml?days=7`; }

function suggestedTuner(hostname) {
  return `http://${hostname && !LOCAL_HOSTS.test(hostname) ? hostname : "NAS-LAN-IP"}:8091`;
}

export function integrationsHTML({ origin, hostname, showViewing = false }) {
  const guide = guideURL(origin), tuner = suggestedTuner(hostname);
  const copyField = (label, value, name) => `<label class="field integration-url"><span>${h(label)}</span>
      <span class="integration-copy"><input readonly value="${h(value)}" data-copy-source="${name}" aria-label="${h(label)}" spellcheck="false">
      <button type="button" class="btn small" data-copy="${name}">Copy</button></span></label>`;
  return `<h2>Integrations</h2>
    <h3>XMLTV guide <span class="badge ok">Available</span></h3>
    <p>PrimeTime publishes seven days of channel listings in XMLTV. Channel IDs stay the same when you renumber.</p>
    ${copyField("XMLTV guide address", guide, "xmltv")}
    ${LOCAL_HOSTS.test(hostname || "") ? `<p class="meta">This page is open on ${h(hostname)}. Use PrimeTime's network address for Jellyfin on another device.</p>` : ""}
    <p class="meta"><a href="${h(guide)}" target="_blank" rel="noopener">Open the guide file</a></p>

    <details class="integration-steps"${showViewing ? " open" : ""}><summary><b>Watch in Jellyfin</b></summary>
      <ol>
        <li><b>Check the tuner.</b> The standard Docker install starts PrimeTime's tuner. If you use an older Compose file without it, run:
          <pre><code>${h(VIEWING_INSTALL)}</code></pre>
          <p class="meta">The tuner encodes one 720p H.264 / stereo stream at a time by default. Keep its port on your trusted network.</p>
          <p class="meta" data-tuner-status role="status"></p>
          <p class="meta" data-source-status role="status"></p>
          <button type="button" class="btn small" data-check-viewing>Check setup status</button></li>
        <li><b>Import the tuner.</b> In Jellyfin, open Dashboard → Live TV → Tuner Devices → Add. Choose HDHomeRun, enter the address by hand, leave tuner hardware transcoding off, then check that the PrimeTime channels appear.
          ${copyField("Tuner address", tuner, "tuner")}
          <p class="meta" data-tuner-address-note>The suggested address uses port 8091 on the PrimeTime host. Use the address Jellyfin can reach.</p></li>
        <li><b>Add the guide.</b> In TV Guide Data Providers, choose XMLTV, use the XMLTV address above or PrimeTime's network address if Jellyfin can't reach it, assign the provider to the PrimeTime tuner and refresh guide data.</li>
        <li><b>Check the channel mappings.</b> In Jellyfin Live TV, verify each tuner channel is paired with the matching PrimeTime listing. Check again after renumbering.</li>
        <li><b>Check playback.</b> Open Home → Live TV in Jellyfin and tune a PrimeTime channel. Watch until the next program begins.
          <p><button type="button" class="btn small" data-confirm-playback>I played a channel</button></p>
          <p class="meta" data-playback-confirmed role="status"></p></li>
      </ol>
      <details><summary>Use an M3U tuner instead</summary>
        <p>Choose M3U Tuner and enter the playlist address. Use the same XMLTV guide and check the mappings in Jellyfin.</p>
        ${copyField("M3U playlist address", `${tuner}/channels.m3u`, "m3u")}
      </details>
      <p><a href="#/channels">Do this later</a></p>
    </details>`;
}

export function renderIntegrations(el, location, { isDisposed = () => false, showViewing = false } = {}) {
  el.innerHTML = integrationsHTML({ origin: location.origin, hostname: location.hostname, showViewing });
  const tunerStatus = el.querySelector("[data-tuner-status]");
  const sourceStatus = el.querySelector("[data-source-status]");
  const refresh = el.querySelector("[data-check-viewing]");
  const details = el.querySelector("details");
  const confirmPlayback = el.querySelector("[data-confirm-playback]");
  confirmPlayback.addEventListener("click", () => {
    el.querySelector("[data-playback-confirmed]").textContent = "You confirmed playback in Jellyfin.";
    confirmPlayback.disabled = true;
  });
  let checked = false;
  refresh.addEventListener("click", check);
  details.addEventListener("toggle", () => { if (details.open && !checked) check(); });
  if (showViewing) check();

  el.querySelectorAll("[data-copy]").forEach((button) => button.addEventListener("click", async () => {
    const input = el.querySelector(`[data-copy-source="${button.dataset.copy}"]`);
    try { await navigator.clipboard.writeText(input.value); toast("Copied"); }
    catch { input.select?.(); toast("Select the address and copy it"); }
  }));

  async function check() {
    if (refresh.disabled || isDisposed()) return;
    checked = true;
    refresh.disabled = true;
    tunerStatus.textContent = "Checking tuner…";
    sourceStatus.textContent = "Checking media access…";
    try {
      const status = await api.jellyfinViewing();
      if (isDisposed()) return;
      tunerStatus.textContent = adapterMessage(status);
      sourceStatus.textContent = sourceMessage(status);
      const tuner = status.tunerURL || suggestedTuner(location.hostname);
      el.querySelector('[data-copy-source="tuner"]').value = tuner;
      el.querySelector('[data-copy-source="m3u"]').value = `${tuner}/channels.m3u`;
      el.querySelector("[data-tuner-address-note]").textContent = status.tunerURL
        ? "The tuner advertises this address. Jellyfin must be able to reach it."
        : "The suggested address uses port 8091 on the PrimeTime host. Use the address Jellyfin can reach.";
    } catch {
      if (isDisposed()) return;
      tunerStatus.textContent = "Tuner status is unavailable. Retry the check or use the manual steps below.";
      sourceStatus.textContent = "Media access status is unavailable.";
    } finally {
      if (!isDisposed()) refresh.disabled = false;
    }
  }
}

export function adapterMessage({ adapter, tunerCount, channelCount } = {}) {
  if (adapter === "notConfigured") return "PrimeTime has no tuner address configured for status checks. Use the manual steps below.";
  if (adapter !== "reachable") return "PrimeTime couldn't reach the tuner. Check that it is running, then retry.";
  const capacity = tunerCount == null ? "Configured capacity unavailable."
    : `Configured for ${tunerCount} concurrent ${tunerCount === 1 ? "stream" : "streams"}.`;
  const lineup = channelCount == null ? "Tuner lineup unavailable."
    : channelCount === 0 ? "The tuner lists no channels yet. Save a channel, then check again."
    : `The tuner lists ${channelCount} ${channelCount === 1 ? "channel" : "channels"}.`;
  return `Tuner reachable from PrimeTime. ${capacity} ${lineup}`;
}

// Whether the tuner can read source media from Jellyfin, kept separate from tuner reachability so a source
// failure is distinguishable from a reachable tuner with an empty lineup. Older servers omit sourceAccess and
// sourceMode; their legacy playback-user state is summarized without asking for a password.
const SOURCE_ACCESS = {
  available: "The tuner can read media from Jellyfin.",
  missing: "The tuner has no access to Jellyfin media yet. Check the Jellyfin connection in Settings → Library and Jellyfin.",
  unavailable: "The tuner couldn't read media from Jellyfin just now. Check that Jellyfin is running, then check again.",
  unchecked: "Media access hasn't been checked yet. Tune a channel in Jellyfin to confirm playback.",
};
const SOURCE_MODE = {
  private: "PrimeTime reads media from Jellyfin on the server with its API key.",
  legacy: "This server still reads media with the legacy playback user.",
};
const LEGACY_CREDENTIAL = {
  "verified non-admin": "available", missing: "missing", "unverified or unavailable": "unavailable", "not configured": "missing",
};

export function sourceMessage({ sourceAccess, sourceMode, playbackCredential } = {}) {
  const access = SOURCE_ACCESS[sourceAccess] ? sourceAccess : LEGACY_CREDENTIAL[playbackCredential];
  const mode = SOURCE_MODE[sourceMode] || "";
  if (!access) return mode ? `Media access status is unavailable. ${mode}` : "Media access status is unavailable.";
  return mode ? `${SOURCE_ACCESS[access]} ${mode}` : SOURCE_ACCESS[access];
}
