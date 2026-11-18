// Settings → Integrations: the existing XMLTV guide export, and the optional Jellyfin Live TV adapter's
// setup steps (docker/jellyfin-live-tv/README.md). The page cannot detect the adapter, so it shows
// instructions only, never a status. Neither URL carries credentials: the XMLTV guide holds no stream
// or playback URLs, and the adapter's discovery and playlist hold no media credentials.
import { escapeHTML as h, toast } from "./main.js";

const LOCAL_HOSTS = /^(localhost|127\.|\[?::1\]?$|0\.0\.0\.0$)/i;

export function guideURL(origin) { return `${origin}/api/guide.xml?days=7`; }

export function integrationsHTML({ origin, hostname }) {
  const local = LOCAL_HOSTS.test(hostname || "");
  const guide = guideURL(origin);
  const host = hostname && !local ? hostname : "NAS-LAN-IP";
  const tuner = `http://${host}:8091`;
  const compose = "docker compose -f docker-compose.yml -f docker-compose.live-tv.yml \\\n  --profile jellyfin-live-tv up -d --build jellyfin-live-tv";
  const copyField = (label, value, name) => `<label class="field integration-url"><span>${h(label)}</span>
      <span class="integration-copy"><input readonly value="${h(value)}" data-copy-source="${name}" aria-label="${h(label)}" spellcheck="false">
      <button type="button" class="btn small" data-copy="${name}">Copy</button></span></label>`;
  return `<h2>Integrations</h2>
    <h3>XMLTV guide <span class="badge ok">Available</span></h3>
    <p>PrimeTime already publishes its guide as XMLTV for Jellyfin Live TV, Channels-style players and other EPG tools. It holds listings only: no streams and no passwords or keys.</p>
    ${copyField("XMLTV guide address", guide, "xmltv")}
    ${local ? `<p class="badge flagged">This page is open on ${h(hostname)}. Other devices can't use that address: open Settings from the server's network address, or replace it by hand.</p>` : ""}
    <p class="meta">Covers 7 days (1–7 allowed; 3 without <code>days</code>). Channel IDs are <code>primetime.&lt;channel ID&gt;</code> and stay the same when channels are renumbered. <a href="${h(guide)}" target="_blank" rel="noopener">Open the guide file</a></p>
    <h3>Jellyfin Live TV <span class="badge">Optional add-on</span></h3>
    <p>To watch PrimeTime channels inside Jellyfin's own Live TV section, run the separate PrimeTime Live TV adapter next to PrimeTime. It is <b>not part of this server</b> and this page can't tell whether it is installed or running. PrimeTime's Apple TV, Android TV and Fire TV apps don't need it.</p>
    <details class="integration-steps"><summary>Set up the Live TV adapter</summary>
      <ol>
        <li>Set up PrimeTime first: connect Jellyfin, enable TV playback, sync and create channels. The adapter only plays what TV apps can play.</li>
        <li>On the server, from the PrimeTime <code>docker</code> folder with your usual Compose environment loaded, start the adapter:
          <pre><code>${h(compose)}</code></pre>
          Never give the adapter <code>JELLYFIN_API_KEY</code> or any admin credential.</li>
        <li>In Jellyfin, open <b>Dashboard → Live TV → Tuner Devices → Add</b>, choose <b>HDHomeRun</b> and enter the adapter's address by hand (automatic detection isn't supported). Leave hardware transcoding off.
          ${copyField("Adapter tuner address (default port, not checked)", tuner, "tuner")}</li>
        <li>Under <b>TV Guide Data Providers</b>, add <b>XMLTV</b> with the guide address above. Assign it to the PrimeTime tuner, refresh guide data and check the channel mappings.</li>
        <li>Open <b>Home → Live TV</b> in Jellyfin and play a channel across a program change.</li>
      </ol>
      <p class="meta">Alternative: an <b>M3U Tuner</b> with <code>${h(tuner)}/channels.m3u</code> and the same guide. HDHomeRun is preferred. The adapter encodes in software (720p H.264, stereo) only while someone watches, one stream at a time by default (<code>LIVETV_TUNERS</code>, up to 4). Anyone who can reach port 8091 can watch. Stop it with the same Compose files and <code>stop jellyfin-live-tv</code>, then remove its tuner in Jellyfin. Full details: <code>docker/jellyfin-live-tv/README.md</code> in the PrimeTime source.</p>
    </details>`;
}

export function renderIntegrations(el, location) {
  el.innerHTML = integrationsHTML({ origin: location.origin, hostname: location.hostname });
  el.querySelectorAll("[data-copy]").forEach((button) => button.addEventListener("click", async () => {
    const input = el.querySelector(`[data-copy-source="${button.dataset.copy}"]`);
    try { await navigator.clipboard.writeText(input.value); toast("Copied"); }
    catch { input.select?.(); toast("Select the address and copy it"); }
  }));
}
