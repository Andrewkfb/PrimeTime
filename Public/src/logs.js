// Settings → Logs: recent operation events from /config/logs, with a filter, refresh and full download.
import { api } from "./api.js";
import { escapeHTML as h, formatDateTime } from "./main.js";

const LOG_EVENTS = { startup: "Server start", sync: "Library sync", webhook: "Webhook sync", nightly: "Nightly extension",
  live: "Live status", playback: "Playback problem", batch: "Metadata batch" };
const LOG_OUTCOMES = { started: "Started", succeeded: "Succeeded", failed: "Failed", deferred: "Deferred", live: "Live", offline: "Offline", unavailable: "Unavailable" };
const PROBLEM_OUTCOMES = new Set(["failed", "unavailable"]);

export async function renderLogsPanel(el, isDisposed = () => false) {
  let page = null, filter = "all";

  async function refresh() {
    try { page = await api.operationLogs(); }
    catch (error) { if (!isDisposed()) el.innerHTML = `<h2>Logs</h2><p>${h(error.message)}</p>`; return; }
    if (!isDisposed()) render();
  }

  function render() {
    const events = [...new Set(page.entries.map((e) => e.event))];
    if (filter !== "all" && filter !== "problems" && !events.includes(filter)) filter = "all";
    const shown = page.entries.filter((e) => filter === "all" || (filter === "problems" ? PROBLEM_OUTCOMES.has(e.outcome) : e.event === filter));
    const detail = (e) => e.subject ? h(e.subject) : e.id != null ? `${e.event === "live" ? "Channel" : "Item"} ${e.id}` : "";
    const badge = (o) => PROBLEM_OUTCOMES.has(o) ? "flagged" : o === "started" ? "unchecked" : "ok";
    const options = [["all", "All events"], ["problems", "Problems only"], ...events.map((e) => [e, LOG_EVENTS[e] || e])];
    el.innerHTML = `<h2>Logs</h2>
      <p class="meta">Recent server events, newest first: syncs, nightly extension, live status changes, playback problems, metadata batches and restarts. Logs record only event names and IDs, never credentials or provider errors.</p>
      <div class="field-row">
        <label class="field"><span>Show</span><select data-log-filter>${options.map(([v, l]) => `<option value="${h(v)}" ${v === filter ? "selected" : ""}>${h(l)}</option>`).join("")}</select></label>
        <button type="button" class="btn" data-log-refresh>Refresh</button>
        <a class="btn" href="/api/system/logs/download" download="primetime-operations.jsonl">Download logs</a>
      </div>
      ${!page.available ? '<p class="meta">Logging is not available on this server.</p>'
        : shown.length ? `<div class="table-wrap log-table"><table><thead><tr><th>Time</th><th>Event</th><th>Outcome</th><th>Detail</th></tr></thead><tbody>
          ${shown.map((e) => `<tr><td>${formatDateTime(e.time)}</td><td>${h(LOG_EVENTS[e.event] || e.event)}</td>
            <td><span class="badge ${badge(e.outcome)}">${h(LOG_OUTCOMES[e.outcome] || e.outcome)}</span></td><td>${detail(e)}</td></tr>`).join("")}</tbody></table></div>
          <p class="meta">Showing ${shown.length} of the latest ${page.entries.length} events. Download logs for the full retained history.</p>`
        : `<p class="meta">${page.entries.length ? "No matching events." : "No events yet."}</p>`}`;
    el.querySelector("[data-log-filter]").addEventListener("change", (event) => { filter = event.target.value; render(); });
    el.querySelector("[data-log-refresh]").addEventListener("click", refresh);
  }

  await refresh();
}
