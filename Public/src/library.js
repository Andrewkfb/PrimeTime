// Library page: Jellyfin connection and sync, library grids and tables, item drawer, flagged items.
import { api } from "./api.js";
import { escapeHTML as h, toast, formatRuntime, formatDate, formatDateTime, navigate } from "./main.js";
import { stageChannelEntries } from "./channels.js";
import { JELLYFIN_SCAN_WAIT, renderSetup, setSetupDismissed, setupDismissed } from "./setup.js";
import { openModal, closeModal } from "./picker.js";

const TABS = [
  { id: "movies", label: "Movies", count: (c) => c.movies },
  { id: "shows", label: "TV Shows", count: (c) => c.series },
  { id: "videos", label: "Video folders", count: (c) => c.videoGroups },
  { id: "flagged", label: "Playback issues", count: (c) => c.flagged + c.slow },
];
const SORTS = [["title", "Title"], ["added", "Date added"], ["year", "Year"], ["runtime", "Runtime"], ["rating", "Rating"]];
const STEPS = ["Connecting", "Reading libraries", "Reading collections", "Saving", "Checking files"];
const STATUS_LABEL = { ok: "OK", unchecked: "Not checked", slow: "Slow to start", flagged: "Can't play", missing: "Missing" };
const PAGE = 200;

export function renderLibrary(view, sub, query) {
  const tab = TABS.some((t) => t.id === sub[0]) ? sub[0] : "movies";
  const state = {
    tab,
    q: query.get("q") || "",
    genre: query.get("genre") || "",
    sort: query.get("sort") || "title",
    layout: query.get("view") === "table" ? "table" : "grid",
    entries: [],
    total: 0,
    overview: null,
    pollTimer: null,
    searchTimer: null,
    disposed: false,
    selecting: false,
    picked: new Map(),
  };

  view.innerHTML = `
    <div class="page-head"><h1>Library</h1></div>
    <section class="panel" id="setup-checklist" aria-labelledby="channel-setup-heading" hidden></section>
    <section class="panel connection" id="connection"><p class="meta">Loading…</p></section>
    <div id="callout"></div>
    <nav class="tabs" id="tabs" aria-label="Library sections"></nav>
    <div class="toolbar" id="toolbar"></div>
    <div id="results"></div>
    <div id="batch-bar" class="batch-bar" hidden></div>`;

  const setupPanel = view.querySelector("#setup-checklist");
  setupPanel.addEventListener("setupstate", () => { if (state.overview) renderConnection(); });
  // The Jellyfin connection changed (connected, reconnected or disconnected): reload what this page shows.
  setupPanel.addEventListener("jellyfinchanged", () => loadOverview());
  const stopSetup = setupDismissed() ? null : renderSetup(setupPanel, { onSkip: () => {
    setSetupDismissed(true);
    stopSetup?.();
    setupPanel.innerHTML = "";
    setupPanel.hidden = true;
    if (state.overview) renderConnection();
    view.querySelector("#connection").querySelector("a, summary")?.focus();
  } });
  renderToolbar();
  loadOverview();
  loadEntries(false);

  function setQuery(changes) {
    const params = new URLSearchParams();
    const next = { q: state.q, genre: state.genre, sort: state.sort, view: state.layout, ...changes };
    if (next.q) params.set("q", next.q);
    if (next.genre) params.set("genre", next.genre);
    if (next.sort && next.sort !== "title") params.set("sort", next.sort);
    if (next.view === "table") params.set("view", "table");
    // Replace rather than push so typing doesn't flood history; the hashchange re-renders.
    history.replaceState(null, "", "#/library/" + state.tab + ([...params].length ? "?" + params : ""));
  }

  // MARK: Connection and sync

  async function loadOverview() {
    try {
      state.overview = await api.library();
    } catch (error) {
      document.getElementById("connection").innerHTML = `<p class="meta">Couldn't reach PrimeTime: ${h(error.message)}</p>`;
      return;
    }
    if (state.disposed) return;
    renderConnection();
    renderTabs();
    renderCallout();
    renderGenres();
    if (state.overview.sync.state === "running" || state.overview.sync.waitingForScan) schedulePoll();
  }

  function renderConnection() {
    const { configured, sync, libraries } = state.overview;
    const el = document.getElementById("connection");
    if (!configured) {
      el.innerHTML = `<div><h2>Jellyfin</h2><p class="meta">Connect Jellyfin in <a href="#/settings?section=jellyfin-panel">Settings</a> to sync your library.</p></div>`;
      return;
    }
    const running = sync.state === "running";
    const waiting = sync.waitingForScan && !running;
    const last = sync.lastSuccessAt ? formatDateTime(sync.lastSuccessAt) : "Never";
    const result = waiting ? `<span role="status">${JELLYFIN_SCAN_WAIT}</span>`
      : sync.state === "failed" ? `<span class="badge flagged">Failed</span> ${h(sync.error || "")}`
      : sync.summary ? h(summaryText(sync.summary)) : "";
    const collapsed = view.querySelector("#setup-checklist")?.dataset.complete === "true" && !running && !waiting && sync.state !== "failed";
    el.innerHTML = `<details ${collapsed ? "" : "open"}><summary>Jellyfin · ${sync.lastSuccessAt ? `Last synced ${h(last)}` : "Never synced"}${sync.state === "failed" ? " · Sync failed" : ""}</summary><div class="field-row">
      <div>
        <h2>Jellyfin</h2>
        <dl class="facts">
          <dt>Libraries</dt><dd>${libraries.length ? libraries.map((l) => `${h(l.name)} <span class="meta">(${h(kindLabel(l.kind))})</span>`).join(", ") : "None synced yet"}</dd>
          <dt>Last sync</dt><dd>${h(last)}${sync.trigger && !running ? ` <span class="meta">· ${h(triggerLabel(sync.trigger))}</span>` : ""}</dd>
          ${result ? `<dt>Result</dt><dd>${result}</dd>` : ""}
          <dt>Schedule</dt><dd>Daily at 3:00 AM${state.overview.webhookEnabled ? ", plus changes from the Jellyfin webhook" : ""}</dd>
        </dl>
        ${webhookHelpHTML(state.overview.webhookEnabled)}
        <div id="test-result"></div>
        ${running ? progressHTML(sync) : ""}
      </div>
      <div class="actions">
        <button type="button" class="btn" id="test-connection">Test connection</button>
        <button type="button" class="btn primary" id="sync-now" ${running ? "disabled" : ""}>${running ? "Syncing…" : waiting ? "Check again" : "Sync now"}</button>
      </div></div></details>`;
    el.querySelector("#test-connection").addEventListener("click", testConnection);
    el.querySelector("#sync-now").addEventListener("click", startSync);
  }

  function progressHTML(sync) {
    return `<ol class="steps" aria-label="Sync progress">${STEPS.map((name, i) =>
      `<li class="${i < sync.stepIndex ? "done" : i === sync.stepIndex ? "current" : ""}">${i < sync.stepIndex ? "✓ " : ""}${h(name)}</li>`).join("")}</ol>
      ${sync.detail ? `<div class="progress-detail">${h(sync.detail)}</div>` : ""}`;
  }

  async function testConnection(event) {
    const button = event.currentTarget;
    const out = document.getElementById("test-result");
    button.disabled = true;
    out.innerHTML = `<p class="meta">Testing…</p>`;
    try {
      const result = await api.testConnection();
      out.innerHTML = result.ok
        ? `<p class="meta"><span class="badge ok">✓ Connected</span> ${result.libraries.map((l) => h(l.name)).join(", ")}</p>`
        : `<p class="meta"><span class="badge flagged">Failed</span> ${h(result.message)}</p>`;
    } catch (error) {
      out.innerHTML = `<p class="meta"><span class="badge flagged">Failed</span> ${h(error.message)}</p>`;
    } finally {
      button.disabled = false;
    }
  }

  async function startSync() {
    try {
      await api.startSync();
    } catch (error) {
      toast(error.message);
    }
    state.overview.sync = await api.syncStatus();
    renderConnection();
    schedulePoll();
  }

  function schedulePoll() {
    clearTimeout(state.pollTimer);
    state.pollTimer = setTimeout(async () => {
      if (state.disposed) return;
      try {
        const sync = await api.syncStatus();
        const previous = state.overview.sync;
        const finished = (previous.state === "running" || previous.waitingForScan) && sync.state !== "running" && !sync.waitingForScan;
        state.overview.sync = sync;
        if (finished) {
          toast(sync.state === "failed" ? "Sync failed" : "Library synced");
          await loadOverview();
          loadEntries(false);
          return;
        }
        if (sync.state === "running" || previous.state !== sync.state || previous.waitingForScan !== sync.waitingForScan) {
          renderConnection();
        }
        if (sync.state === "running" || sync.waitingForScan) schedulePoll();
      } catch {
        schedulePoll();
      }
    }, state.overview.sync.waitingForScan && state.overview.sync.state !== "running" ? 5000 : 800);
  }

  function renderCallout() {
    const { counts } = state.overview;
    const el = document.getElementById("callout");
    if (counts.flagged + counts.slow === 0 || state.tab === "flagged") { el.innerHTML = ""; return; }
    const parts = [];
    const noun = (n) => (n === 1 ? "1 item" : `${n} items`);
    if (counts.flagged) parts.push(`${noun(counts.flagged)} can't play on channels`);
    if (counts.slow) parts.push(counts.flagged ? `${counts.slow} more ${counts.slow === 1 ? "is" : "are"} slow to start`
      : `${noun(counts.slow)} ${counts.slow === 1 ? "is" : "are"} slow to start`);
    el.innerHTML = `<div class="callout ${counts.flagged ? "bad" : "warn"}"><span>⚠ ${h(parts.join("; "))}.</span><span class="spacer"></span><a href="#/library/flagged">Review flagged items</a></div>`;
  }

  function renderTabs() {
    const counts = state.overview?.counts;
    document.getElementById("tabs").innerHTML = TABS.map((t) =>
      `<a href="#/library/${t.id}" class="${t.id === state.tab ? "active" : ""}" ${t.id === state.tab ? 'aria-current="page"' : ""}>${h(t.label)}${counts ? `<span class="count">${t.count(counts)}</span>` : ""}</a>`).join("");
  }

  // MARK: Toolbar and results

  function renderToolbar() {
    renderTabs();
    const el = document.getElementById("toolbar");
    const placeholder = state.tab === "videos" ? "Search groups and videos" : state.tab === "shows" ? "Search shows" : "Search titles";
    const showsFilters = state.tab === "movies" || state.tab === "shows";
    el.innerHTML = `
      <input type="search" id="search" placeholder="${placeholder}" value="${h(state.q)}" aria-label="Search">
      ${showsFilters ? `<select id="genre" aria-label="Genre"><option value="">All genres</option></select>
        <select id="sort" aria-label="Sort">${SORTS.map(([v, l]) => `<option value="${v}" ${v === state.sort ? "selected" : ""}>${h(l)}</option>`).join("")}</select>` : ""}
      ${state.tab !== "flagged" ? `<div class="segmented" role="group" aria-label="Layout">
        <button type="button" data-layout="grid" aria-pressed="${state.layout === "grid"}">Grid</button>
        <button type="button" data-layout="table" aria-pressed="${state.layout === "table"}">Table</button></div>` : ""}
      ${showsFilters ? `<button type="button" class="btn" id="select-mode" aria-pressed="${state.selecting}">${state.selecting ? "Done selecting" : "Select"}</button>` : ""}
      ${state.tab === "flagged" ? `<span class="spacer" style="flex:1"></span><button type="button" class="btn" id="recheck">Recheck all</button>` : ""}`;
    el.querySelector("#search").addEventListener("input", (event) => {
      clearTimeout(state.searchTimer);
      state.searchTimer = setTimeout(() => {
        state.q = event.target.value.trim();
        setQuery({});
        loadEntries(false);
      }, 250);
    });
    el.querySelector("#genre")?.addEventListener("change", (event) => { state.genre = event.target.value; setQuery({}); loadEntries(false); });
    el.querySelector("#sort")?.addEventListener("change", (event) => { state.sort = event.target.value; setQuery({}); loadEntries(false); });
    el.querySelectorAll("[data-layout]").forEach((button) => button.addEventListener("click", () => {
      state.layout = button.dataset.layout;
      el.querySelectorAll("[data-layout]").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
      setQuery({});
      renderResults();
    }));
    el.querySelector("#select-mode")?.addEventListener("click", () => {
      state.selecting = !state.selecting;
      if (!state.selecting) state.picked.clear();
      renderToolbar();
      renderResults();
    });
    el.querySelector("#recheck")?.addEventListener("click", async () => {
      try {
        await api.recheck();
        toast("Rechecking flagged files…");
        state.overview.sync = await api.syncStatus();
        renderConnection();
        schedulePoll();
      } catch (error) {
        toast(error.message);
      }
    });
  }

  function renderGenres() {
    const select = document.getElementById("genre");
    if (!select || !state.overview) return;
    select.innerHTML = `<option value="">All genres</option>` + state.overview.genres.map((g) =>
      `<option ${g === state.genre ? "selected" : ""}>${h(g)}</option>`).join("");
  }

  async function loadEntries(append) {
    const params = { tab: state.tab, offset: append ? state.entries.length : 0, limit: PAGE };
    if (state.q) params.q = state.q;
    if (state.genre && (state.tab === "movies" || state.tab === "shows")) params.genre = state.genre;
    if (state.sort) params.sort = state.sort;
    try {
      const page = await api.items(params);
      if (state.disposed) return;
      state.entries = append ? state.entries.concat(page.entries) : page.entries;
      state.total = page.total;
      renderResults();
    } catch (error) {
      document.getElementById("results").innerHTML = `<p class="empty">${h(error.message)}</p>`;
    }
  }

  function renderResults() {
    const el = document.getElementById("results");
    if (!state.entries.length) {
      el.innerHTML = `<p class="empty">${emptyText()}</p>`;
      renderBatchBar();
      return;
    }
    let body;
    if (state.tab === "flagged") body = flaggedHTML();
    else if (state.layout === "table") body = tableHTML();
    else body = `<div class="grid ${state.tab === "videos" ? "wide" : ""}">${state.entries.map(cardHTML).join("")}</div>`;
    const more = state.entries.length < state.total
      ? `<div class="more"><button type="button" class="btn" id="load-more">Show more (${state.total - state.entries.length} left)</button></div>` : "";
    el.innerHTML = body + more;
    el.classList.toggle("selecting", state.selecting);
    el.querySelectorAll("[data-open]").forEach((node) => node.addEventListener("click", (event) => {
      if (event.target.closest("[data-copy]")) return;
      if (state.selecting && (node.dataset.kind === "movie" || node.dataset.kind === "series")) {
        const id = Number(node.dataset.open);
        if (state.picked.has(id)) state.picked.delete(id);
        else state.picked.set(id, state.entries.find((entry) => entry.id === id));
        const picked = state.picked.has(id);
        node.classList.toggle("picked", picked);
        if (node.hasAttribute("aria-pressed")) node.setAttribute("aria-pressed", String(picked));
        const box = node.querySelector("input[type=checkbox]");
        if (box) box.checked = picked;
        renderBatchBar();
        return;
      }
      openDrawer(node.dataset.kind, Number(node.dataset.open));
    }));
    renderBatchBar();
    el.querySelectorAll("[data-copy]").forEach((button) => button.addEventListener("click", () => copy(button.dataset.copy)));
    el.querySelector("#load-more")?.addEventListener("click", () => loadEntries(true));
  }

  function emptyText() {
    if (state.q || state.genre) return "Nothing matches.";
    if (!state.overview?.configured) return "Connect Jellyfin to see your library.";
    if (state.tab === "flagged") return "Nothing flagged. Every file can direct-play and starts quickly.";
    if (!state.overview?.sync.lastSuccessAt) return "Run a sync to load your library.";
    return { movies: "No movies.", shows: "No shows.", videos: "No video folders." }[state.tab];
  }

  function cardHTML(entry) {
    const sub = entry.kind === "videoGroup" ? `${entry.count} ${entry.count === 1 ? "video" : "videos"} · ${formatRuntime(entry.runtimeTicks)}`
      : entry.kind === "series" ? entry.subtitle
      : [entry.year, formatRuntime(entry.runtimeTicks)].filter(Boolean).join(" · ");
    const badge = ["slow", "flagged", "missing"].includes(entry.status) ? `<span class="badge ${entry.status}">${STATUS_LABEL[entry.status]}</span>` : "";
    const picked = state.picked.has(entry.id);
    return `<button type="button" class="card ${picked ? "picked" : ""}" data-open="${entry.id}" data-kind="${entry.kind}" ${state.selecting ? `aria-pressed="${picked}"` : ""}>
      <div class="art">${state.selecting ? `<input type="checkbox" class="pick-box" tabindex="-1" aria-hidden="true" ${picked ? "checked" : ""}>` : ""}${entry.imageURL ? `<img src="${h(entry.imageURL)}?h=${state.tab === "videos" ? 240 : 360}" alt="" loading="lazy">` : h(entry.title)}${badge}</div>
      <div class="title" title="${h(entry.title)}">${h(entry.title)}</div>
      <div class="sub">${h(sub || "")}</div></button>`;
  }

  function tableHTML() {
    if (state.tab === "videos") {
      return `<div class="table-wrap"><table><thead><tr><th>Group</th><th>Library</th><th class="num">Videos</th><th class="num">Runtime</th><th>Latest added</th><th>Status</th></tr></thead><tbody>
        ${state.entries.map((e) => `<tr data-open="${e.id}" data-kind="${e.kind}" class="${state.picked.has(e.id) ? "picked" : ""}"><td class="title-cell">${h(e.title)}</td><td>${h(e.subtitle)}</td>
          <td class="num">${e.count}</td><td class="num">${formatRuntime(e.runtimeTicks)}</td><td>${formatDate(e.dateAdded)}</td><td>${statusBadge(e.status)}</td></tr>`).join("")}
        </tbody></table></div>`;
    }
    const box = (e) => state.selecting ? `<td><input type="checkbox" tabindex="-1" aria-label="Select ${h(e.title)}" ${state.picked.has(e.id) ? "checked" : ""}></td>` : "";
    return `<div class="table-wrap"><table><thead><tr>${state.selecting ? "<th></th>" : ""}<th>Title</th><th>Year</th><th class="num">Runtime</th><th>Rating</th><th>Genres</th>
      <th>Container</th><th>Video</th><th>Audio</th><th>Added</th><th>Status</th></tr></thead><tbody>
      ${state.entries.map((e) => `<tr data-open="${e.id}" data-kind="${e.kind}" class="${state.picked.has(e.id) ? "picked" : ""}">${box(e)}<td class="title-cell">${h(e.title)}${e.kind === "series" ? ` <span class="meta">${h(e.subtitle)}</span>` : ""}</td>
        <td>${e.year ?? ""}</td><td class="num">${formatRuntime(e.runtimeTicks)}</td>
        <td>${[e.officialRating, e.communityRating ? "★ " + e.communityRating.toFixed(1) : ""].filter(Boolean).map(h).join(" · ")}</td>
        <td>${h(e.genres.slice(0, 3).join(", "))}</td><td>${h(e.container || "")}</td><td>${h(e.video || "")}</td><td>${h(e.audio || "")}</td>
        <td>${formatDate(e.dateAdded)}</td><td>${statusBadge(e.status)}</td></tr>`).join("")}
      </tbody></table></div>`;
  }

  function flaggedHTML() {
    return `<div class="flag-list">${state.entries.map((e) => `
      <article class="flag">
        <div class="flag-head">
          <span class="title" data-open="${e.id}" data-kind="${e.kind}" role="button" tabindex="0">${h(e.title)}</span>
          ${e.subtitle && e.kind !== "video" ? `<span class="meta">${h(e.subtitle)}</span>` : ""}
          <span class="spacer"></span>${statusBadge(e.status)}
        </div>
        <p>${h((e.problemSummaries || []).join(". "))}${e.problemSummaries?.length ? "." : ""}
          <span class="meta">${[e.container, e.video, e.audio].filter(Boolean).map(h).join(" · ")}</span></p>
        ${e.path ? `<div class="path">${h(e.path)}</div>` : ""}
        ${e.advice ? `<p>${h(e.advice)}</p>` : ""}
        ${e.fixCommand ? `<div class="command"><code>${h(e.fixCommand)}</code><button type="button" class="btn small" data-copy="${h(e.fixCommand)}">Copy</button></div>` : ""}
        <p class="meta">${e.usedBy?.length ? `On channels: ${e.usedBy.map(h).join(", ")}` : "Not on any channel."}</p>
      </article>`).join("")}</div>`;
  }

  // MARK: Batch actions

  function renderBatchBar() {
    const bar = document.getElementById("batch-bar");
    if (!bar) return;
    bar.hidden = !state.selecting;
    if (!state.selecting) return;
    const n = state.picked.size;
    const disabled = n ? "" : "disabled";
    const channelHelp = state.tab === "shows"
      ? "Channel actions follow the selected shows. New episodes join after Jellyfin sync."
      : "Channel actions add the selected movies as individual entries.";
    bar.innerHTML = `<span role="status"><b>${n}</b> selected</span>
      <button type="button" class="btn small" id="batch-all">Select all shown</button>
      <button type="button" class="btn small" id="batch-clear" ${disabled}>Clear</button>
      <span class="spacer"></span>
      <button type="button" class="btn small" id="batch-new-channel" ${disabled}>New channel from selection</button>
      <button type="button" class="btn small" id="batch-add-channel" ${disabled}>Add to channel</button>
      <button type="button" class="btn primary" id="batch-edit" ${disabled}>Edit metadata…</button>
      <span class="meta">${channelHelp} Metadata edits save to Jellyfin.</span>`;
    bar.querySelector("#batch-all").addEventListener("click", () => {
      state.entries.filter((e) => e.kind === "movie" || e.kind === "series").forEach((e) => state.picked.set(e.id, e));
      renderResults();
    });
    bar.querySelector("#batch-clear").addEventListener("click", () => { state.picked.clear(); renderResults(); });
    bar.querySelector("#batch-new-channel").addEventListener("click", () => {
      const picked = [...state.picked.values()];
      openChannelDraft(picked, { name: picked.length === 1 ? picked[0].title : "" });
    });
    bar.querySelector("#batch-add-channel").addEventListener("click", () => pickDestination([...state.picked.values()]));
    bar.querySelector("#batch-edit").addEventListener("click", () => openBatchEditor([...state.picked.keys()], () => {
      state.picked.clear();
      loadOverview();
      loadEntries(false);
    }));
  }

  return () => {
    state.disposed = true; stopSetup?.();
    clearTimeout(state.pollTimer);
    clearTimeout(state.searchTimer);
    closeModal();
    closeDrawer();
  };
}

// MARK: Drawer

let drawerRequest = 0;

export async function openDrawer(kind, id) {
  const run = ++drawerRequest;
  const drawer = document.getElementById("drawer");
  const backdrop = document.getElementById("drawer-backdrop");
  drawer.hidden = false;
  backdrop.hidden = false;
  drawer.innerHTML = `<p class="meta">Loading…</p>`;
  try {
    const detail = kind === "videoGroup" ? await api.group(id) : await api.item(id);
    if (run !== drawerRequest) return;
    if (kind === "videoGroup") renderGroupDrawer(drawer, detail);
    else renderItemDrawer(drawer, detail);
  } catch (error) {
    if (run !== drawerRequest) return;
    drawer.innerHTML = `<div class="drawer-head"><span class="spacer"></span><button type="button" class="icon-btn" data-close aria-label="Close">✕</button></div><p class="empty">${h(error.message)}</p>`;
  }
  drawer.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", closeDrawer));
  drawer.querySelectorAll("[data-open]").forEach((node) => node.addEventListener("click", () => openDrawer(node.dataset.kind, Number(node.dataset.open))));
  drawer.querySelectorAll("[data-copy]").forEach((button) => button.addEventListener("click", () => copy(button.dataset.copy)));
  drawer.focus();
}

function drawerHead(entry, imageClass, meta) {
  return `<div class="drawer-head">
    ${entry.imageURL ? `<img class="${imageClass}" src="${h(entry.imageURL)}?h=480" alt="">` : ""}
    <div class="spacer"><h1>${h(entry.title)}</h1><div class="meta">${meta}</div><div style="margin-top:6px">${statusBadge(entry.status)}</div></div>
    <button type="button" class="icon-btn" data-close aria-label="Close">✕</button></div>`;
}

function renderItemDrawer(drawer, d) {
  const e = d.entry;
  const episodes = d.seasons?.flatMap((season) => season.episodes) || [];
  const meta = [
    d.seriesTitle && d.seriesID ? `<a href="javascript:void 0" data-open="${d.seriesID}" data-kind="series">${h(d.seriesTitle)}</a>` : "",
    d.seasonNumber != null && d.episodeNumber != null ? `S${d.seasonNumber} E${d.episodeNumber}` : "",
    e.year, e.officialRating, formatRuntime(e.runtimeTicks),
    e.communityRating ? "★ " + e.communityRating.toFixed(1) : "",
    e.kind === "series" ? h(e.subtitle) : "",
  ].filter(Boolean).map((v) => (typeof v === "string" && v.startsWith("<a") ? v : h(v))).join(" · ");
  const directors = d.people.filter((p) => p.type === "Director").map((p) => p.name);
  const cast = d.people.filter((p) => p.type === "Actor").slice(0, 12);
  drawer.innerHTML = `
    ${drawerHead(e, e.kind === "video" || e.kind === "episode" ? "wide-art" : "", meta)}
    ${e.kind === "series" ? '<div data-channel-actions></div>' : ""}
    ${d.possibleSeriesFolderMismatch ? `<div class="callout warn">
      <span><strong>Check this series in Jellyfin.</strong> Its episodes are in separate folders with their own seasons. If the series path is a category folder, set that folder as a library location in Jellyfin, scan the library, then sync PrimeTime again.</span>
    </div>` : ""}
    ${d.overview ? `<p>${h(d.overview)}</p>` : ""}
    ${e.genres.length ? `<div class="chips">${e.genres.map((g) => `<span class="chip">${h(g)}</span>`).join("")}</div>` : ""}
    ${d.problems.length ? `<h3>Problems</h3><ul>${d.problems.map((p) => `<li>${h(p.summary)}</li>`).join("")}</ul>
      ${d.advice ? `<p class="meta">${h(d.advice)}</p>` : ""}
      ${d.fixCommand ? `<div class="command"><code>${h(d.fixCommand)}</code><button type="button" class="btn small" data-copy="${h(d.fixCommand)}">Copy</button></div>` : ""}` : ""}
    ${d.seasons ? seasonsHTML(d.seasons) : ""}
    <h3>Details</h3>
    <dl class="facts">
      ${d.libraryName ? `<dt>Library</dt><dd>${h(d.libraryName)}</dd>` : ""}
      ${d.videoGroupName ? `<dt>Video group</dt><dd><a href="javascript:void 0" data-open="${d.videoGroupID}" data-kind="videoGroup">${h(d.videoGroupName)}</a></dd>` : ""}
      ${d.premiereDate ? `<dt>Released</dt><dd>${formatDate(d.premiereDate)}</dd>` : ""}
      ${e.dateAdded ? `<dt>Added</dt><dd>${formatDate(e.dateAdded)}</dd>` : ""}
      ${/\.(mp4|m4v)$/i.test(d.path || "") ? `<dt>MP4 startup</dt><dd>${d.faststart === true ? "Ready for quick starts" : d.faststart === false ? "Slow to start" : "Not checked"}</dd>` : ""}
      ${d.fileSize ? `<dt>File size</dt><dd>${formatBytes(d.fileSize)}</dd>` : ""}
      ${directors.length ? `<dt>Directors</dt><dd>${h(directors.join(", "))}</dd>` : ""}
      ${e.kind !== "series" ? `<dt>Watched</dt><dd>${d.personalDataAvailable === false ? "Personal data unavailable" : d.played ? "Yes" : "No"}${d.favorite ? " · ★ Favorite" : ""}</dd>` : ""}
      <dt>Path</dt><dd class="path">${h(d.path || "")}</dd>
      <dt>Jellyfin ID</dt><dd class="path">${h(d.providerID)}</dd>
    </dl>
    ${d.streams.length ? `<h3>Streams</h3><div class="table-wrap"><table class="streams"><thead><tr><th>Type</th><th>Codec</th><th>Details</th><th>Language</th></tr></thead><tbody>
      ${d.streams.map((s) => `<tr><td>${h(s.type)}${s.isDefault ? " ·&nbsp;default" : ""}</td><td>${h([s.codec, s.codecTag].filter(Boolean).join(" / "))}</td>
        <td>${h(streamDetails(s))}</td><td>${h(s.language || "")}</td></tr>`).join("")}</tbody></table></div>` : ""}
    ${cast.length ? `<h3>Cast</h3><p>${cast.map((p) => `${h(p.name)}${p.role ? ` <span class="meta">as ${h(p.role)}</span>` : ""}`).join(", ")}</p>` : ""}
    <h3>Channels</h3>${usedByHTML(d.usedBy)}
    ${d.providerURL ? `<p><a class="btn" href="${h(d.providerURL)}" target="_blank" rel="noopener">Open in Jellyfin</a> <span class="meta">to edit metadata</span></p>` : ""}`;
  if (e.kind === "series") renderChannelActions(drawer.querySelector("[data-channel-actions]"), e, episodes);
}

function seasonsHTML(seasons) {
  if (!seasons.length) return `<h3>Episodes</h3><p class="meta">No episodes in Jellyfin.</p>`;
  return seasons.map((s) => `<h3>${h(s.title)}</h3><ul class="episode-list">${s.episodes.map((ep) =>
    `<li data-open="${ep.id}" data-kind="episode"><span class="n">${h(ep.subtitle || "")}</span>
      <span class="t">${h(ep.title)}</span><span class="meta">${formatRuntime(ep.runtimeTicks)}</span>${ep.status !== "ok" && ep.status !== "unchecked" ? statusBadge(ep.status) : ""}</li>`).join("")}</ul>`).join("");
}

function renderGroupDrawer(drawer, d) {
  const e = d.entry;
  drawer.innerHTML = `
    ${drawerHead(e, "wide-art", `${h(d.libraryName)} · ${e.count} ${e.count === 1 ? "video" : "videos"} · ${formatRuntime(e.runtimeTicks)}`)}
    <div data-channel-actions></div>
    <dl class="facts" style="margin-top:12px">
      <dt>Folder</dt><dd class="path">${h(d.path)}</dd>
      ${d.parentID ? `<dt>Parent</dt><dd><button class="btn" data-open="${d.parentID}" data-kind="videoGroup">Parent folder</button></dd>` : ""}
      ${d.folders?.length ? `<dt>Folders</dt><dd>${d.folders.map((f) => `<button class="btn" data-open="${f.id}" data-kind="videoGroup">${h(f.title)}</button>`).join(" ")}</dd>` : ""}
    </dl>
    <h3>Videos in filename order</h3>
    <ol class="video-list">${d.videos.map((v, i) => `<li data-open="${v.id}" data-kind="video"><span class="n">${v.status === "missing" ? "–" : i + 1}</span>
      <span class="t">${h(v.title)}${v.subtitle && v.subtitle.includes("/") ? `<span class="path">${h(v.subtitle)}</span>` : ""}</span>
      <span class="meta">${formatRuntime(v.runtimeTicks)}</span>${v.status !== "ok" && v.status !== "unchecked" ? statusBadge(v.status) : ""}</li>`).join("")}</ol>
    <h3>Channels</h3>${usedByHTML(d.usedBy)}`;
  renderChannelActions(drawer.querySelector("[data-channel-actions]"), e, d.videos);
}

function usedByHTML(list) {
  return list?.length ? `<p>${list.map(h).join(", ")}</p>` : `<p class="meta">Not used by any channel.</p>`;
}

function renderChannelActions(root, source, children) {
  const isShow = source.kind === "series";
  const media = isShow ? "episodes" : "videos";
  const snapshot = children.filter((entry) => entry.status !== "missing");
  root.innerHTML = `<div class="field-row">
    <label class="field"><span>Include in channel</span><select data-channel-content>
      <option value="follow">Follow this ${isShow ? "show" : "folder"}</option>
      <option value="snapshot" ${snapshot.length ? "" : "disabled"}>Current ${media} only</option>
    </select></label>
    <button type="button" class="btn small" data-channel-new>New channel</button>
    <button type="button" class="btn small" data-channel-add>Add to channel</button>
    </div>
    <p class="meta">Follow includes new ${media} after Jellyfin sync. Current ${media} adds individual entries.</p>`;
  const content = root.querySelector("[data-channel-content]");
  const entries = () => content.value === "snapshot" ? snapshot : [source];
  root.querySelector("[data-channel-new]").addEventListener("click", () => openChannelDraft(entries(), { name: source.title }));
  root.querySelector("[data-channel-add]").addEventListener("click", () => pickDestination(entries()));
}

function openChannelDraft(items, { detail, name } = {}) {
  if (!items.length) return;
  const entries = items.map(({ id, kind, title, subtitle, imageURL, status }) => (
    { refID: id, kind, title, subtitle, imageURL, status }
  ));
  const added = stageChannelEntries(entries, { detail, name });
  navigate(["channels", String(detail?.channel.id ?? "new")]);
  toast(added ? `Added ${added} ${added === 1 ? "entry" : "entries"} to the draft. Save channel to keep changes.`
    : "These entries are already in the channel draft.");
}

async function pickDestination(items) {
  if (!items.length) return;
  let active = true;
  const modal = openModal(`<div class="modal-head"><h2>Add to channel</h2><span class="spacer"></span>
    <button type="button" class="btn" data-channel-cancel>Cancel</button></div>
    <div data-channel-destination><p class="meta" role="status">Loading channels…</p></div>`,
  { onClose: () => { active = false; } });
  modal.querySelector("[data-channel-cancel]").addEventListener("click", closeModal);
  const destination = modal.querySelector("[data-channel-destination]");
  try {
    const { channels } = await api.channels();
    if (!active) return;
    if (!channels.length) {
      destination.innerHTML = '<p class="meta">Create a channel first.</p>';
      return;
    }
    destination.innerHTML = `<form>
      <label class="field"><span>Channel</span><select data-channel-choice required>
        <option value="" selected disabled>Choose a channel</option>
        ${channels.map((channel) => `<option value="${channel.id}">${h(channel.number)} ${h(channel.name)}</option>`).join("")}
      </select></label>
      <p class="meta">Review the added entries in the editor before saving.</p>
      <button type="submit" class="btn primary" data-channel-confirm disabled>Open channel draft</button>
      <p class="meta" data-channel-status role="status"></p>
    </form>`;
    const choice = destination.querySelector("[data-channel-choice]");
    const confirm = destination.querySelector("[data-channel-confirm]");
    const status = destination.querySelector("[data-channel-status]");
    choice.addEventListener("change", () => { confirm.disabled = !choice.value; });
    destination.querySelector("form").addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!choice.value || !active || confirm.disabled) return;
      confirm.disabled = true;
      choice.disabled = true;
      status.textContent = "Opening channel…";
      try {
        const detail = await api.channel(Number(choice.value));
        if (!active) return;
        closeModal();
        openChannelDraft(items, { detail });
      } catch (error) {
        if (!active) return;
        status.textContent = error.message;
        choice.disabled = false;
        confirm.disabled = false;
      }
    });
  } catch (error) {
    if (active) destination.innerHTML = `<p class="meta" role="status">${h(error.message)}</p>`;
  }
}

export function closeDrawer() {
  drawerRequest++;
  document.getElementById("drawer").hidden = true;
  document.getElementById("drawer-backdrop").hidden = true;
}

function webhookHelpHTML(enabled) {
  const url = `${location.origin}/api/hooks/jellyfin`;
  const template = '{"NotificationType":"{{NotificationType}}","ItemId":"{{ItemId}}"}';
  return `<details class="help"><summary>${enabled ? "Jellyfin webhook setup" : "Webhook off: set PRIMETIME_WEBHOOK_SECRET to sync changes as they happen"}</summary>
    <ol>
      <li>In Jellyfin, install the <b>Webhook</b> plugin from the plugin catalog and restart Jellyfin.</li>
      <li>In the plugin's settings, add a <b>Generic</b> destination with the URL <code>${h(url)}</code> (use an address Jellyfin can reach).</li>
      <li>Tick <b>Item Added</b>, <b>Item Deleted</b> and <b>User Data Saved</b>, and the item types Movies, Episodes, Series, Seasons and Videos.</li>
      <li>Add a request header <code>X-PrimeTime-Secret</code> whose value is PrimeTime's <code>PRIMETIME_WEBHOOK_SECRET</code>.</li>
      <li>Set the template to <code>${h(template)}</code></li>
    </ol>
    <p class="meta">Changes are batched for 5 seconds. The nightly full sync stays on as a safety net.</p></details>`;
}

function statusBadge(status) {
  return `<span class="badge ${status}">${STATUS_LABEL[status] || status}</span>`;
}

function streamDetails(s) {
  if (s.type === "Video") return [s.width && s.height ? `${s.width}×${s.height}` : "", s.profile, s.bitRate ? `${Math.round(s.bitRate / 1000)} kb/s` : ""].filter(Boolean).join(" · ");
  if (s.type === "Audio") return [s.channelLayout || (s.channels ? `${s.channels} ch` : ""), s.profile, s.bitRate ? `${Math.round(s.bitRate / 1000)} kb/s` : ""].filter(Boolean).join(" · ");
  return s.title || "";
}

function formatBytes(bytes) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes, unit = 0;
  while (value >= 1000 && unit < units.length - 1) { value /= 1000; unit++; }
  return `${value.toFixed(unit ? 1 : 0)} ${units[unit]}`;
}

function kindLabel(kind) {
  return { movies: "Movies", tvshows: "Shows", homevideos: "Home Videos", musicvideos: "Music Videos" }[kind] || "Mixed";
}

function triggerLabel(trigger) {
  return { manual: "Sync now", schedule: "Nightly", startup: "At startup", webhook: "Webhook", recheck: "Recheck" }[trigger] || trigger;
}

function summaryText(s) {
  const parts = [`${s.movies} movies`, `${s.series} shows (${s.episodes} episodes)`, `${s.videos} videos in ${s.videoGroups} groups`];
  if (s.collections) parts.push(`${s.collections} collections`);
  if (s.relinked) parts.push(`${s.relinked} re-linked`);
  if (s.missing) parts.push(`${s.missing} missing`);
  return parts.join(", ");
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    // Plain-HTTP LAN addresses aren't a secure context, so the Clipboard API is unavailable there.
    const area = document.createElement("textarea");
    area.value = text;
    document.body.append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
  toast("Copied");
}

// MARK: Batch Edit dialog

const BATCH_FIELDS = [["genres", "Genres", "genre"], ["tags", "Tags", "label"], ["studios", "Studios", "studio"], ["officialRating", "Content rating", "contentRating"]];

/// Set, add or remove genres, tags and studios, or set or clear the content rating, on many items through Jellyfin.
function openBatchEditor(itemIDs, onDone) {
  const rows = [{ field: "genres", op: "add", values: "" }];
  const modal = openModal(`
    <div class="modal-head"><h2>Edit ${itemIDs.length} ${itemIDs.length === 1 ? "item" : "items"}</h2><span class="spacer"></span>
      <button type="button" class="btn" data-cancel>Cancel</button></div>
    <p class="meta">PrimeTime sends the change to Jellyfin, which saves it (and writes NFO files if its saver is on). Locked fields in Jellyfin only stop
      metadata refreshes; they don't block this.</p>
    <ol class="batch-rows" id="batch-rows"></ol>
    <div class="field-row"><button type="button" class="btn small" id="batch-add">Add change</button><span class="spacer"></span>
      <button type="button" class="btn" id="batch-preview">Preview</button><button type="button" class="btn primary" id="batch-apply" disabled>Apply</button></div>
    <div id="batch-result"></div>`, { wide: true });
  modal.querySelector("[data-cancel]").addEventListener("click", closeModal);
  modal.querySelector("#batch-add").addEventListener("click", () => { rows.push({ field: "tags", op: "add", values: "" }); renderRows(); invalidate(); });
  modal.querySelector("#batch-preview").addEventListener("click", () => run(false));
  modal.querySelector("#batch-apply").addEventListener("click", () => run(true));
  renderRows();

  function ops(field) {
    return field === "officialRating" ? [["set", "Set to"], ["clear", "Clear"]] : [["add", "Add"], ["remove", "Remove"], ["set", "Replace with"], ["clear", "Clear all"]];
  }

  function renderRows() {
    const el = modal.querySelector("#batch-rows");
    el.innerHTML = rows.map((r, i) => `<li class="batch-row" data-row="${i}">
      <select data-role="field" aria-label="Field">${BATCH_FIELDS.map(([v, l]) => `<option value="${v}" ${v === r.field ? "selected" : ""}>${l}</option>`).join("")}</select>
      <select data-role="op" aria-label="Action">${ops(r.field).map(([v, l]) => `<option value="${v}" ${v === r.op ? "selected" : ""}>${l}</option>`).join("")}</select>
      <input data-role="values" list="batch-dl-${i}" value="${h(r.values)}" ${r.op === "clear" ? "disabled" : ""}
        placeholder="${r.field === "officialRating" ? "e.g. PG-13" : "Comma-separated, e.g. Holiday, Family"}" aria-label="Values" autocomplete="off">
      <datalist id="batch-dl-${i}"></datalist>
      <button type="button" class="icon-btn" data-role="remove" aria-label="Remove change" ${rows.length < 2 ? "disabled" : ""}>✕</button></li>`).join("");
    rows.forEach((r, i) => {
      const li = el.querySelector(`[data-row="${i}"]`);
      li.querySelector('[data-role="field"]').addEventListener("change", (e) => { r.field = e.target.value; r.op = ops(r.field)[0][0]; renderRows(); invalidate(); });
      li.querySelector('[data-role="op"]').addEventListener("change", (e) => { r.op = e.target.value; renderRows(); invalidate(); });
      li.querySelector('[data-role="values"]').addEventListener("input", (e) => { r.values = e.target.value; invalidate(); });
      li.querySelector('[data-role="remove"]').addEventListener("click", () => { rows.splice(i, 1); renderRows(); invalidate(); });
      const key = BATCH_FIELDS.find(([v]) => v === r.field)[2];
      api.ruleSuggestions(key).then((result) => {
        li.querySelector("datalist").innerHTML = result.values.slice(0, 300).map((v) => `<option value="${h(v)}"></option>`).join("");
      }).catch(() => {});
    });
  }

  function edits() {
    return rows.map((r) => ({ field: r.field, op: r.op, values: r.op === "clear" ? [] : r.field === "officialRating" ? [r.values.trim()].filter(Boolean)
      : r.values.split(",").map((v) => v.trim()).filter(Boolean) }));
  }

  function invalidate() {
    modal.querySelector("#batch-apply").disabled = true;
    modal.querySelector("#batch-result").innerHTML = "";
  }

  async function run(apply) {
    const out = modal.querySelector("#batch-result");
    const applyButton = modal.querySelector("#batch-apply");
    applyButton.disabled = true;
    out.innerHTML = `<p class="meta">${apply ? "Saving in Jellyfin…" : "Previewing…"}</p>`;
    try {
      const result = await api.batch(itemIDs, edits(), apply);
      const labels = Object.fromEntries(BATCH_FIELDS.map(([v, l]) => [v, l]));
      const show = (list) => list?.length ? list.map(h).join(", ") : `<span class="meta">none</span>`;
      out.innerHTML = `<p>${apply ? `<b>Saved ${result.changed} ${result.changed === 1 ? "item" : "items"} in Jellyfin.</b>${result.failed ? ` <span class="badge flagged">${result.failed} failed</span>` : ""}`
          : `${result.changed} of ${result.items.length} ${result.items.length === 1 ? "item changes" : "items change"}.`}</p>
        <div class="table-wrap batch-table"><table><thead><tr><th>Item</th>${Object.keys(result.items[0]?.after || {}).map((k) => `<th>${labels[k]}</th>`).join("")}<th></th></tr></thead><tbody>
          ${result.items.map((item) => `<tr class="${item.changed ? "" : "unchanged"}"><td class="title-cell">${h(item.title)}</td>
            ${Object.keys(item.after).map((k) => `<td>${JSON.stringify(item.before[k]) === JSON.stringify(item.after[k]) ? show(item.after[k])
              : `<s class="meta">${show(item.before[k])}</s><br>${show(item.after[k])}`}</td>`).join("")}
            <td>${item.error ? `<span class="badge flagged">${h(item.error)}</span>` : item.changed ? "" : `<span class="meta">No change</span>`}</td></tr>`).join("")}
        </tbody></table></div>`;
      if (apply) {
        toast(`Saved ${result.changed} ${result.changed === 1 ? "item" : "items"} in Jellyfin`);
        out.insertAdjacentHTML("beforeend", '<p class="meta">Revert this batch in Settings → Recent metadata batches.</p>');
        onDone();
      } else {
        applyButton.disabled = result.changed === 0;
      }
    } catch (error) {
      out.innerHTML = `<p class="badge flagged">${h(error.message)}</p>`;
    }
  }
}
