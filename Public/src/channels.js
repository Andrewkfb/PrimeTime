import { entryBody } from "./entries.js";
// Channel list and editor. The editor runs Content → Playback → Schedule → Appearance with a persistent
// save bar. Everything in the editor is a draft until Save channel, including staged logo uploads; the
// only immediate actions are creating a group, duplicating and deleting, and each says so.
import { api } from "./api.js";
import { escapeHTML as h, toast, formatRuntime, formatTime, navigate } from "./main.js";
import { openPicker, openModal, closeModal, KIND_LABELS } from "./picker.js";
import { openRuleEditor } from "./rules.js";
import { defaultProgramming, renderProgramming } from "./programming.js";
import { createScheduleTimeline } from "./schedule-timeline.js";

const ORDER_MODES = [
  ["custom", "Custom", "Plays your entries in the order you arrange them."],
  ["random", "Shuffle", "Shuffles everything, reshuffled every night."],
  ["releaseDate", "Release Date", "Oldest release first."],
  ["show", "Show", "All episodes of a show before cycling to the next show."],
  ["season", "Season", "A full season of a show, then a season of the next show."],
  ["seasonEpisode", "Season/Episode", "Episodes in season and episode order, taking turns between shows."],
  ["miniMarathon", "Mini Marathon", "Blocks of three episodes per show, taking turns."],
];
const PICKER_TABS = [
  ["movie", "Movies"], ["series", "Shows"], ["episode", "Episodes"], ["videoGroup", "Video folders"], ["collections", "Collections"],
];
const COLLECTION_KINDS = ["collection", "pcollection"];
const SECTIONS = [["sec-content", "Content"], ["sec-playback", "Playback"], ["sec-schedule", "Schedule"], ["sec-appearance", "Appearance"]];
// Starting paths for a channel with no content. Each opens the existing picker or rule editor; none is required.
const START_PATHS = [
  ["series", "One show", "Every episode; new episodes join automatically."],
  ["movie", "Selected movies", "Pick the movies this channel plays."],
  ["collections", "A collection", "A PrimeTime or Jellyfin collection, in its own order."],
  ["rule", "Automatic Smart Rule", "Whatever matches, such as a genre or decade."],
];
const EXAMPLE_LENGTH = 6;
const COMPARE_LENGTH = 4;
const LOGO_TYPES = ["image/png", "image/svg+xml", "image/webp", "image/jpeg"];

/// Unsaved drafts by channel ID ("new" for an unsaved new channel). They survive switching channels.
const drafts = new Map();

export function hasUnsavedChannels() {
  return [...drafts.values()].some((d) => d.dirty);
}

function draftBody(d) {
  return {
    name: d.name, number: d.number === "" ? null : Number(d.number), logoURL: d.logoURL || null, favorite: d.favorite,
    orderMode: d.orderMode, groupIDs: d.groupIDs, entries: d.entries.map(entryBody), followCollectionOrder: d.followCollectionOrder,
    programming: d.programming, liveCreator: d.source === "live" ? {
      url: d.liveURL.trim(), platform: livePlatform(d.liveURL), quality: d.liveQuality,
    } : null,
  };
}

/// A draft is unsaved when its body differs from the saved one, or a logo upload/removal is staged.
function isDirty(d) {
  return d.id == null || JSON.stringify(draftBody(d)) !== d.saved || !!d.pendingLogo || !!d.removeUpload;
}

function livePlatform(url) {
  return /^@|^UC|youtube\.com/i.test(url.trim()) || /youtube\.com/i.test(url) ? "youtube" : "twitch";
}

function fromDetail(detail) {
  const c = detail.channel;
  return {
    id: c.id, name: c.name, number: String(c.number), logoURL: detail.customLogoURL || "", favorite: c.favorite,
    orderMode: c.orderMode, groupIDs: [...c.groupIDs], entries: detail.entries.map((e) => ({ ...e })),
    followCollectionOrder: detail.followCollectionOrder !== false,
    programming: detail.programming || defaultProgramming(),
    source: detail.liveCreator ? "live" : "library", liveURL: detail.liveCreator?.url || "",
    liveQuality: detail.liveCreator?.quality || "best", liveStatus: detail.liveStatus || null,
    hasUploadedLogo: detail.hasUploadedLogo, logo: c.logoURL, randomSeed: detail.randomSeed, dirty: false,
    saved: null, pendingLogo: null, pendingLogoURL: null, removeUpload: false,
  };
}

function releaseStagedLogo(d) {
  if (d?.pendingLogoURL) URL.revokeObjectURL(d.pendingLogoURL);
  if (d) { d.pendingLogo = null; d.pendingLogoURL = null; d.removeUpload = false; }
}

const isProgram = (a) => a.airingKind == null || a.airingKind === "program";
const entryKey = (e) => `${e.kind}:${e.refID}`;

export function renderChannels(view, sub, query) {
  let timeline = null;
  const state = {
    channels: [], groups: [], liveEnabled: false, filter: query.get("group") || "all", search: "",
    selected: sub[0] === "new" ? "new" : sub[0] ? Number(sub[0]) : null,
    previewTimer: null, liveTimer: null, disposed: false, confirmDelete: false, confirmDuplicate: false, dragIndex: null,
    previewDate: "", previewRun: 0, exampleRun: 0, compareRun: 0,
    // Each collection's own list, for marking collection blocks in the order example (per page visit).
    collectionInfo: new Map(),
  };

  view.innerHTML = `
    <div class="page-head"><h1>Channels</h1><span class="spacer"></span>
      <button type="button" class="btn primary" id="new-channel">New channel</button></div>
    <div class="channels-layout">
      <aside class="channel-sidebar">
        <input type="search" id="channel-search" placeholder="Search name or number" aria-label="Search channels">
        <select id="channel-filter" aria-label="Filter by group"></select>
        <ul class="channel-list" id="channel-list"></ul>
      </aside>
      <section class="channel-editor" id="editor"><p class="empty">Loading…</p></section>
    </div>`;

  view.querySelector("#new-channel").addEventListener("click", () => navigate(["channels", "new"]));
  view.querySelector("#channel-search").addEventListener("input", (e) => { state.search = e.target.value.trim().toLowerCase(); renderList(); });
  view.querySelector("#channel-filter").addEventListener("change", (e) => { state.filter = e.target.value; renderList(); });

  load();

  async function load() {
    try {
      const [data, live] = await Promise.all([api.channels(), api.liveSettings()]);
      state.liveEnabled = live.enabled;
      if (state.disposed) return;
      state.channels = data.channels;
      state.groups = data.groups;
    } catch (error) {
      document.getElementById("editor").innerHTML = `<p class="empty">${h(error.message)}</p>`;
      return;
    }
    if (state.selected == null && state.channels.length) {
      navigate(["channels", String(state.channels[0].id)]);
      return;
    }
    renderFilter();
    renderList();
    openSelected();
  }

  function renderFilter() {
    const favorites = state.channels.filter((c) => c.favorite).length;
    const options = [["all", `All channels (${state.channels.length})`], ["favorites", `★ Favorites (${favorites})`],
      ...state.groups.map((g) => [String(g.id), `${g.name} (${g.channelCount})`])];
    document.getElementById("channel-filter").innerHTML = options.map(([v, l]) =>
      `<option value="${v}" ${v === state.filter ? "selected" : ""}>${h(l)}</option>`).join("");
  }

  function renderList() {
    const list = document.getElementById("channel-list");
    let channels = state.channels;
    if (state.filter === "favorites") channels = channels.filter((c) => c.favorite);
    else if (state.filter !== "all") channels = channels.filter((c) => c.groupIDs.includes(Number(state.filter)));
    if (state.search) channels = channels.filter((c) => c.name.toLowerCase().includes(state.search) || String(c.number).startsWith(state.search));
    const rows = channels.map((c) => {
      const draft = drafts.get(c.id);
      return `<li><a href="#/channels/${c.id}" class="${c.id === state.selected ? "active" : ""}">
        <img src="${h(c.logoURL)}" alt="" class="logo-sm"><span class="num">${c.number}</span>
        <span class="name">${h(draft?.dirty ? draft.name || c.name : c.name)}</span>
        ${draft?.dirty ? `<span class="unsaved-dot" title="Unsaved changes" aria-label="Unsaved changes">●</span>` : ""}
        ${c.favorite ? `<span class="star" aria-label="Favorite">★</span>` : ""}</a></li>`;
    });
    if (drafts.get("new")) {
      rows.unshift(`<li><a href="#/channels/new" class="${state.selected === "new" ? "active" : ""}"><span class="logo-sm"></span>
        <span class="num">${h(drafts.get("new").number || "—")}</span><span class="name">${h(drafts.get("new").name || "New channel")}</span>
        <span class="unsaved-dot" aria-label="Unsaved">●</span></a></li>`);
    }
    list.innerHTML = rows.join("") || `<li class="meta" style="padding:8px">No channels match.</li>`;
  }

  async function openSelected() {
    const editor = document.getElementById("editor");
    state.confirmDelete = false;
    state.confirmDuplicate = false;
    if (state.selected == null) {
      editor.innerHTML = `<div class="empty"><p>No channels yet.</p><p><button type="button" class="btn primary" id="first">Create your first channel</button></p></div>`;
      editor.querySelector("#first").addEventListener("click", () => navigate(["channels", "new"]));
      return;
    }
    if (state.selected === "new") {
      if (!drafts.has("new")) {
        const highest = Math.max(100, ...state.channels.map((c) => c.number));
        drafts.set("new", { id: null, name: "", number: String(Math.min(999, highest + 1)), logoURL: "", favorite: false,
          orderMode: "custom", groupIDs: state.filter !== "all" && state.filter !== "favorites" ? [Number(state.filter)] : [],
          entries: [], followCollectionOrder: true, programming: defaultProgramming(), source: "library", liveURL: "", liveQuality: "best",
          liveStatus: null, hasUploadedLogo: false, logo: null, dirty: true, saved: null,
          pendingLogo: null, pendingLogoURL: null, removeUpload: false });
      }
      renderEditor();
      return;
    }
    if (!drafts.has(state.selected)) {
      try {
        const detail = await api.channel(state.selected);
        const draft = fromDetail(detail);
        draft.saved = JSON.stringify(draftBody(draft));
        drafts.set(state.selected, draft);
      } catch (error) {
        editor.innerHTML = `<p class="empty">${h(error.message)}</p>`;
        return;
      }
    }
    if (!state.disposed) renderEditor();
  }

  // MARK: Editor

  function current() { return drafts.get(state.selected); }

  function markDirty() {
    const d = current();
    d.dirty = isDirty(d);
    state.confirmDuplicate = false;
    renderStatus();
    renderDuplicate();
    renderLiveStatus();
    renderList();
    schedulePreview();
    timeline?.update();
  }

  function validation(d) {
    if (!d.name.trim()) return "Give the channel a name.";
    const number = Number(d.number);
    if (!Number.isInteger(number) || number < 1 || number > 999) return "Channel numbers run from 1 to 999.";
    const clash = state.channels.find((c) => c.number === number && c.id !== d.id);
    if (clash) return `Channel ${number} is already ${clash.name}.`;
    if (d.source === "live" && !d.liveURL.trim()) return "Enter the creator's Twitch or YouTube URL or @handle.";
    return null;
  }

  /// What Save channel will do, shown beside the button.
  function saveNote(d) {
    const base = d.id == null
      ? "Save channel creates it and builds its schedule."
      : "Saving rebuilds the schedule after the program airing now and its filler break. What's on now keeps playing.";
    const logo = d.pendingLogo ? " The new logo upload is applied on save." : d.removeUpload ? " The uploaded logo is removed on save." : "";
    return base + logo;
  }

  function shownLogo(d) {
    if (d.pendingLogoURL) return d.pendingLogoURL;
    if (d.removeUpload) return d.logoURL || null;
    return d.logo || null;
  }

  function renderEditor() {
    timeline?.dispose(); timeline = null;
    const d = current();
    const editor = document.getElementById("editor");
    const logo = shownLogo(d);
    const live = d.source === "live";
    editor.innerHTML = `
      <div class="editor-main">
        <div class="editor-head">
          <span id="head-logo">${logo ? `<img src="${h(logo)}" alt="" class="logo-lg">` : `<div class="logo-lg placeholder">Logo</div>`}</span>
          <div class="editor-fields">
            <div class="field-row">
              <label class="field number"><span>Number</span><input id="f-number" inputmode="numeric" maxlength="3" value="${h(d.number)}"></label>
              <label class="field grow"><span>Name</span><input id="f-name" maxlength="80" value="${h(d.name)}" placeholder="Channel name"></label>
              <button type="button" class="icon-btn star-toggle ${d.favorite ? "on" : ""}" id="f-favorite" aria-pressed="${d.favorite}" title="Favorite (saved with the channel)">${d.favorite ? "★" : "☆"}</button>
            </div>
          </div>
        </div>

        <div class="ch-savebar" id="savebar" role="region" aria-label="Save channel">
          <nav class="ch-sections" aria-label="Channel editor sections">${SECTIONS.map(([id, label], i) =>
            `<button type="button" class="ch-jump" data-jump="${id}">${i + 1}. ${label}</button>`).join("")}</nav>
          <div class="ch-save-row">
            <div id="status" class="editor-status ch-save-state" aria-live="polite"></div>
            <span class="spacer"></span>
            <button type="button" class="btn primary" id="save">Save channel</button>
            ${d.id ? `<button type="button" class="btn" id="revert">Discard unsaved changes</button>`
              : `<button type="button" class="btn" id="discard">Discard new channel</button>`}
          </div>
          <p class="meta ch-save-note" id="save-note">${h(saveNote(d))}</p>
        </div>

        <section class="ch-section" id="sec-content" aria-labelledby="sec-content-h">
          <div class="panel" ${state.liveEnabled || live ? "" : "hidden"}>
            <h2>Source</h2>
            <div class="field-row">
              <label class="field"><span>Channel source</span><select id="f-source"><option value="library" ${!live ? "selected" : ""}>Library</option><option value="live" ${live ? "selected" : ""}>Live creator</option></select></label>
            </div>
            <div id="live-fields" ${live ? "" : "hidden"}>
              <div class="field-row">
                <label class="field grow"><span>Creator URL or @handle</span><input id="f-live-url" value="${h(d.liveURL)}" placeholder="https://www.twitch.tv/name or @youtubehandle"></label>
                <label class="field"><span>Stream quality</span><select id="f-live-quality"><option value="best" ${d.liveQuality === "best" ? "selected" : ""}>Best</option><option value="1080p" ${d.liveQuality === "1080p" ? "selected" : ""}>1080p</option><option value="720p" ${d.liveQuality === "720p" ? "selected" : ""}>720p</option></select></label>
              </div>
              <p class="meta" id="live-platform">${d.liveURL.trim() ? `Platform: ${livePlatform(d.liveURL) === "youtube" ? "YouTube" : "Twitch"}` : "Paste a creator URL to detect its platform."}</p>
              <p class="meta" id="live-status"></p>
              <p class="meta">The content and schedule below play whenever this creator is offline.</p>
            </div>
          </div>
          <div class="panel">
            <div class="ch-section-head"><h2 id="sec-content-h">${live ? "Fallback content" : "Content"}</h2><span class="spacer"></span>
              <button type="button" class="btn" id="add-rule">Add Smart Rule</button>
              <button type="button" class="btn" id="add-content">Add content</button></div>
            <div id="start-paths"></div>
            <ol class="entry-list" id="entries"></ol>
          </div>
        </section>

        <section class="ch-section panel" id="sec-playback" aria-labelledby="sec-playback-h">
          <h2 id="sec-playback-h">Playback</h2>
          <div class="field-row">
            <label class="field" id="simple-order" ${d.programming.mode === "programmed" ? "hidden" : ""}><span>Order</span><select id="f-order">${ORDER_MODES.map(([v, l]) => `<option value="${v}" ${v === d.orderMode ? "selected" : ""}>${h(l)}</option>`).join("")}</select></label>
            <p class="meta grow" id="order-help">${h(orderHelp(d))}</p>
          </div>
          <div id="follow"></div>
          <div id="order-example" class="ch-order-example" aria-live="polite"><p class="meta">Loading an example…</p></div>
          <details id="order-compare" class="ch-order-compare" ${d.programming.mode === "programmed" ? "hidden" : ""}>
            <summary>Compare orders with this content</summary><div id="order-compare-body"></div></details>
        </section>

        <section class="ch-section" id="sec-schedule" aria-label="Schedule">
          <div id="programming"></div>
          <div id="schedule-timeline"></div>
        </section>

        <section class="ch-section" id="sec-appearance" aria-labelledby="sec-appearance-h">
          <div class="panel">
            <h2 id="sec-appearance-h">Appearance</h2>
            <h3>Logo</h3>
            <p class="meta">Square, 500 × 500, ideally a transparent PNG. Uploads up to 2 MB (PNG, SVG, WebP or JPEG); the Apple TV can't show SVG and uses the generated logo instead. A generated logo is used when none is set. Uploads and removals wait for Save channel.</p>
            <div id="logo-fields"></div>
            <h3>Groups</h3>
            <p class="meta">Groups filter the guide. Ticking a group is saved with the channel.</p>
            <div class="chips" id="groups"></div>
            <div class="field-row" style="margin-top:8px">
              <input id="new-group" placeholder="New group name" maxlength="40" aria-label="New group name">
              <button type="button" class="btn" id="add-group">Create group now</button>
              <a href="#/settings" class="meta">Manage groups in Settings</a>
            </div>
            <p class="meta">Create group now adds the group for every channel right away. This channel joins it when you save.</p>
          </div>
        </section>

        ${d.id ? `<section class="panel ch-immediate" aria-labelledby="ch-immediate-h">
          <h2 id="ch-immediate-h">Channel actions</h2>
          <p class="meta">These happen right away and don't use Save channel.</p>
          <div class="field-row"><span id="duplicate-area"></span><span id="delete-area"></span></div>
        </section>` : ""}
      </div>
      <aside class="upnext panel">
        <h2>Up next</h2>
        <label class="field"><span>Preview date (blank = now)</span><input type="date" id="preview-date" value="${h(state.previewDate)}"></label>
        <div id="upnext"><p class="meta">Loading…</p></div>
        <p class="meta">Without unsaved changes this is the actual schedule; with them it previews the draft.</p>
      </aside>`;

    const bind = (id, event, fn) => editor.querySelector(id)?.addEventListener(event, fn);
    bind("#f-name", "input", (e) => { d.name = e.target.value; markDirty(); });
    bind("#f-number", "input", (e) => { d.number = e.target.value.replace(/\D/g, ""); e.target.value = d.number; markDirty(); });
    bind("#f-favorite", "click", (e) => {
      d.favorite = !d.favorite;
      e.currentTarget.textContent = d.favorite ? "★" : "☆";
      e.currentTarget.classList?.toggle("on", d.favorite);
      e.currentTarget.setAttribute?.("aria-pressed", String(d.favorite));
      markDirty();
    });
    bind("#f-order", "change", (e) => setOrder(e.target.value));
    bind("#f-source", "change", (e) => { d.source = e.target.value; d.liveStatus = null; renderEditor(); markDirty(); });
    bind("#f-live-url", "input", (e) => {
      d.liveURL = e.target.value; d.liveStatus = null;
      editor.querySelector("#live-platform").textContent = d.liveURL.trim()
        ? `Platform: ${livePlatform(d.liveURL) === "youtube" ? "YouTube" : "Twitch"}` : "Paste a creator URL to detect its platform.";
      markDirty();
    });
    bind("#f-live-quality", "change", (e) => { d.liveQuality = e.target.value; markDirty(); });
    bind("#save", "click", save);
    bind("#revert", "click", revert);
    bind("#discard", "click", () => { releaseStagedLogo(drafts.get("new")); drafts.delete("new"); navigate(["channels"]); state.selected = null; load(); });
    bind("#add-content", "click", () => openContentPicker(PICKER_TABS[0][0]));
    bind("#add-rule", "click", () => editRule(null));
    bind("#add-group", "click", addGroup);
    bind("#new-group", "keydown", (e) => { if (e.key === "Enter") addGroup(); });
    bind("#preview-date", "input", (e) => { state.previewDate = e.target.value; timeline?.update({ date: state.previewDate }); document.getElementById("programming").selectProgrammingDate?.(state.previewDate); loadUpNext(); });
    bind("#order-compare", "toggle", (e) => { if (e.target.open) loadCompare(); });
    editor.querySelectorAll("[data-jump]").forEach((b) => b.addEventListener("click", () =>
      document.getElementById(b.dataset.jump)?.scrollIntoView({ block: "start", behavior: "smooth" })));
    renderDelete();
    renderDuplicate();
    renderLogo();
    renderGroups();
    renderEntries();
    renderStatus();
    renderLiveStatus();
    clearInterval(state.liveTimer);
    if (d.id && d.source === "live") state.liveTimer = setInterval(refreshLiveStatus, 30_000);
    mountProgramming();
    timeline = createScheduleTimeline(document.getElementById("schedule-timeline"), {
      getDraft: current,
      onEditSlot: (selection) => document.getElementById("programming").selectProgrammingSlot?.(selection),
      onDateChange: (date) => {
        state.previewDate = date;
        document.getElementById("preview-date").value = date;
        document.getElementById("programming").selectProgrammingDate?.(date);
        loadUpNext();
      },
    });
    if (state.previewDate) timeline.update({ date: state.previewDate, immediate: true });
    loadUpNext();
  }

  function orderHelp(d) {
    return d.programming.mode === "programmed"
      ? "This channel uses a Programmed schedule: each slot in Schedule sets its own order."
      : ORDER_MODES.find(([v]) => v === d.orderMode)?.[2] || "";
  }

  function setOrder(mode) {
    const d = current();
    d.orderMode = mode;
    const select = document.getElementById("f-order");
    if (select) select.value = mode;
    document.getElementById("order-help").textContent = orderHelp(d);
    renderEntries();
    markDirty();
  }

  function renderLiveStatus() {
    const d = current();
    const el = document.getElementById("live-status");
    if (!el) return;
    const s = d.liveStatus;
    if (!d.id || d.dirty) { el.textContent = "Save to check live status."; return; }
    el.textContent = s ? `${s.state === "live" ? "🔴 Live now" : s.state === "offline" ? "Offline" : s.state === "checking" ? "Checking…" : "Status unavailable"}${s.title ? ` · ${s.title}` : ""}${s.checkedAt ? ` · checked ${formatTime(s.checkedAt)}` : ""}${s.message ? ` · ${s.message}` : ""}` : "Checking…";
  }

  async function refreshLiveStatus() {
    const d = current();
    if (!d?.id || d.source !== "live" || d.dirty) return;
    try {
      const result = await api.liveStatus(d.id);
      if (current() === d && !d.dirty) { d.liveStatus = result.status; renderLiveStatus(); }
    } catch { /* the next poll will retry */ }
  }

  function mountProgramming() {
    const d = current();
    const refreshContent = () => {
      document.getElementById("simple-order").hidden = d.programming.mode === "programmed";
      document.getElementById("order-help").textContent = orderHelp(d);
      const compare = document.getElementById("order-compare");
      if (compare) compare.hidden = d.programming.mode === "programmed";
      renderEntries();
    };
    renderProgramming(document.getElementById("programming"), d, markDirty, refreshContent, (date) => {
      state.previewDate = date;
      document.getElementById("preview-date").value = date;
      timeline?.update({ date });
      loadUpNext();
      document.getElementById("preview-date").scrollIntoView({ block: "center" });
    });
  }

  function renderStatus() {
    const d = current();
    const el = document.getElementById("status");
    if (!el) return;
    const problem = validation(d);
    el.innerHTML = problem ? `<span class="badge flagged">${h(problem)}</span>`
      : d.id == null ? `<span class="badge slow">New channel · not saved yet</span>`
      : d.dirty ? `<span class="badge slow">Unsaved changes</span>` : `<span class="meta">All changes saved</span>`;
    document.getElementById("save").disabled = !!problem || !d.dirty;
    const revert = document.getElementById("revert");
    if (revert) revert.disabled = !d.dirty;
    const note = document.getElementById("save-note");
    if (note) note.textContent = saveNote(d);
    document.getElementById("savebar")?.classList?.toggle("dirty", !!d.dirty);
  }

  // Inline two-step confirmations, matching the rest of the admin.
  function renderDelete() {
    const el = document.getElementById("delete-area");
    if (!el) return;
    const d = current();
    el.innerHTML = state.confirmDelete
      ? `<span class="confirm">Delete ${h(d.name)} now? This can't be undone. <button type="button" class="btn danger" id="confirm-delete">Delete</button>
         <button type="button" class="btn" id="cancel-delete">Cancel</button></span>`
      : `<button type="button" class="btn" id="delete">Delete channel…</button>`;
    el.querySelector("#delete")?.addEventListener("click", () => { state.confirmDelete = true; renderDelete(); });
    el.querySelector("#cancel-delete")?.addEventListener("click", () => { state.confirmDelete = false; renderDelete(); });
    el.querySelector("#confirm-delete")?.addEventListener("click", remove);
  }

  function renderDuplicate() {
    const el = document.getElementById("duplicate-area");
    if (!el) return;
    const d = current();
    el.innerHTML = state.confirmDuplicate
      ? `<span class="confirm">Copy the saved version now? Unsaved changes here aren't copied. <button type="button" class="btn" id="confirm-duplicate">Duplicate</button>
         <button type="button" class="btn" id="cancel-duplicate">Cancel</button></span>`
      : `<button type="button" class="btn" id="duplicate" title="Creates a copy of the saved channel right away">Duplicate saved channel</button>`;
    el.querySelector("#duplicate")?.addEventListener("click", () => {
      if (d.dirty) { state.confirmDuplicate = true; renderDuplicate(); } else duplicate();
    });
    el.querySelector("#cancel-duplicate")?.addEventListener("click", () => { state.confirmDuplicate = false; renderDuplicate(); });
    el.querySelector("#confirm-duplicate")?.addEventListener("click", duplicate);
  }

  // MARK: Logo (staged until Save channel)

  function renderLogo() {
    const d = current();
    const el = document.getElementById("logo-fields");
    if (!el) return;
    const uploadWins = (d.hasUploadedLogo && !d.removeUpload) || !!d.pendingLogo;
    const staged = d.pendingLogo ? `<p class="meta"><span class="badge slow">Staged</span> ${h(d.pendingLogo.name || "New logo")} replaces the logo when you save. <button type="button" class="btn small" id="unstage-logo">Undo</button></p>`
      : d.removeUpload ? `<p class="meta"><span class="badge slow">Staged</span> The uploaded logo is removed when you save. <button type="button" class="btn small" id="unstage-logo">Undo</button></p>` : "";
    el.innerHTML = `<div class="field-row">
        <label class="field grow"><span>Logo URL</span><input id="f-logo" value="${h(d.logoURL)}" placeholder="https://…" ${uploadWins ? "disabled" : ""}></label>
        <label class="btn">${d.pendingLogo ? "Choose another…" : "Upload…"}<input type="file" id="f-upload" accept="${LOGO_TYPES.join(",")}" hidden></label>
        ${d.hasUploadedLogo && !d.removeUpload && !d.pendingLogo ? `<button type="button" class="btn" id="remove-logo">Remove upload</button>` : ""}
        ${d.id ? `<button type="button" class="btn" id="logo-suggest">Suggestions…</button>` : ""}
      </div>
      ${staged}
      ${uploadWins ? `<p class="meta">An uploaded logo wins over the URL.</p>` : ""}
      ${d.id ? "" : `<p class="meta">Suggestions use a saved channel's movies and shows. An upload chosen now is applied when the channel is created.</p>`}`;
    el.querySelector("#f-logo")?.addEventListener("input", (e) => { d.logoURL = e.target.value.trim(); markDirty(); renderHeadLogo(); });
    el.querySelector("#f-upload")?.addEventListener("change", stageLogo);
    el.querySelector("#remove-logo")?.addEventListener("click", () => { d.removeUpload = true; afterLogoChange(); });
    el.querySelector("#unstage-logo")?.addEventListener("click", () => { releaseStagedLogo(d); afterLogoChange(); });
    el.querySelector("#logo-suggest")?.addEventListener("click", suggestLogos);
  }

  function renderHeadLogo() {
    const el = document.getElementById("head-logo");
    const logo = shownLogo(current());
    if (el) el.innerHTML = logo ? `<img src="${h(logo)}" alt="" class="logo-lg">` : `<div class="logo-lg placeholder">Logo</div>`;
  }

  function afterLogoChange() {
    renderLogo();
    renderHeadLogo();
    markDirty();
  }

  function stageLogo(event) {
    const file = event.target.files?.[0];
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) { toast("Logos can be up to 2 MB."); return; }
    if (file.type && !LOGO_TYPES.includes(file.type)) { toast("Logos can be PNG, SVG, WebP or JPEG."); return; }
    const d = current();
    releaseStagedLogo(d);
    d.pendingLogo = file;
    d.pendingLogoURL = URL.createObjectURL(file);
    afterLogoChange();
  }

  // MARK: Groups

  function renderGroups() {
    const d = current();
    const el = document.getElementById("groups");
    el.innerHTML = state.groups.length ? state.groups.map((g) =>
      `<label class="chip toggle"><input type="checkbox" value="${g.id}" ${d.groupIDs.includes(g.id) ? "checked" : ""}> ${h(g.name)}</label>`).join("")
      : `<span class="meta">No groups yet. Groups like Movies, Sitcoms or YouTube filter the guide.</span>`;
    el.querySelectorAll("input").forEach((box) => box.addEventListener("change", () => {
      const id = Number(box.value);
      d.groupIDs = box.checked ? [...d.groupIDs, id] : d.groupIDs.filter((g) => g !== id);
      markDirty();
    }));
  }

  async function addGroup() {
    const input = document.getElementById("new-group");
    const name = input.value.trim();
    if (!name) return;
    try {
      const group = await api.createGroup(name);
      if (!state.groups.some((g) => g.id === group.id)) state.groups.push(group);
      state.groups.sort((a, b) => a.name.localeCompare(b.name));
      const d = current();
      if (!d.groupIDs.includes(group.id)) d.groupIDs.push(group.id);
      input.value = "";
      renderGroups();
      renderFilter();
      markDirty();
      toast(`Created group ${group.name}. This channel joins it when you save.`);
    } catch (error) {
      toast(error.message);
    }
  }

  // MARK: Content

  /// Opens the shared picker with `firstTab` selected. A starting path also names an unnamed channel after its first pick.
  function openContentPicker(firstTab, { title, nameFromFirst = false } = {}) {
    const d = current();
    const tabs = [...PICKER_TABS.filter(([k]) => k === firstTab), ...PICKER_TABS.filter(([k]) => k !== firstTab)];
    openPicker({ title: title || `Add to ${d.name || "channel"}`, owner: d, tabs,
      onChange: () => {
        if (nameFromFirst && !d.name.trim() && d.entries.length) {
          d.name = d.entries[0].title.slice(0, 80);
          const input = document.getElementById("f-name");
          if (input) input.value = d.name;
        }
        renderEntries(); mountProgramming(); markDirty();
      } });
  }

  function renderStartPaths() {
    const d = current();
    const el = document.getElementById("start-paths");
    if (!el) return;
    if (d.entries.length) { el.innerHTML = ""; return; }
    el.innerHTML = `<div class="ch-start"><p><b>Start with what this channel plays.</b> <span class="meta">Pick a starting point, or use Add content and Add Smart Rule at any time.</span></p>
      <div class="ch-start-grid">${START_PATHS.map(([key, label, help]) =>
        `<button type="button" class="ch-start-path" data-start="${key}"><b>${h(label)}</b><span class="meta">${h(help)}</span></button>`).join("")}</div></div>`;
    el.querySelectorAll("[data-start]").forEach((b) => b.addEventListener("click", () => {
      const key = b.dataset.start;
      if (key === "rule") { editRule(null); return; }
      const titles = { series: "Choose a show", movie: "Choose movies", collections: "Choose a collection" };
      openContentPicker(key, { title: titles[key], nameFromFirst: key !== "movie" });
    }));
  }

  function renderFollow() {
    const d = current();
    const el = document.getElementById("follow");
    if (!el) return;
    if (!d.entries.some((e) => COLLECTION_KINDS.includes(e.kind))) { el.innerHTML = ""; return; }
    el.innerHTML = `<label class="switch-row"><input type="checkbox" id="f-follow" ${d.followCollectionOrder ? "checked" : ""}>
      <span><b>Follow each collection's own order</b><span class="meta">${d.followCollectionOrder
        ? "On: each collection plays in its own order (its “Plays as” list) and counts as one block in the channel's order."
        : "Off: collection items are mixed into the channel's order like everything else."}</span></span></label>`;
    el.querySelector("#f-follow").addEventListener("change", (e) => { d.followCollectionOrder = e.target.checked; renderFollow(); markDirty(); });
  }

  function editRule(index) {
    const d = current();
    const entry = index == null ? null : d.entries[index];
    openRuleEditor({
      rule: entry?.rule, types: entry?.ruleTypes || ["movie", "show", "episode", "video"],
      title: `Smart Rule for ${d.name || "this channel"}`, saveLabel: "Use this rule",
      onSave: ({ rule, types, summary }) => {
        const updated = { kind: "rule", refID: 0, rule, ruleTypes: types, title: "Smart Rule", subtitle: summary, status: "ok" };
        if (index == null) d.entries.push(updated); else {
          for (const t of [...d.programming.templates, ...(d.programming.overrides || []).map((o) => o.template)]) for (const s of t.slots) {
            if (s.entry && JSON.stringify(entryBody(s.entry)) === JSON.stringify(entryBody(entry))) s.entry = entryBody(updated);
          }
          d.entries[index] = updated;
        }
        renderEntries();
        mountProgramming();
        markDirty();
        toast(index == null ? "Smart Rule added to the draft. Save channel to keep it." : "Smart Rule changed in the draft. Save channel to keep it.");
      },
    });
  }

  function renderEntries() {
    const d = current();
    const el = document.getElementById("entries");
    const custom = d.orderMode === "custom" || d.programming.mode === "programmed";
    renderFollow();
    renderStartPaths();
    if (!d.entries.length) {
      el.innerHTML = `<li class="empty">No content yet. Add movies, shows, episodes, video folders, collections or a Smart Rule.</li>`;
      return;
    }
    el.innerHTML = d.entries.map((e, i) => `
      <li draggable="${custom}" data-index="${i}" class="${custom ? "draggable" : ""}">
        ${custom ? `<span class="grip" aria-hidden="true">⋮⋮</span>` : ""}
        ${e.kind === "rule" ? `<span class="thumb rule-thumb" aria-hidden="true">ƒ</span>`
          : e.imageURL ? `<img src="${h(e.imageURL)}?h=120" alt="" class="thumb ${e.kind === "movie" || e.kind === "series" ? "" : "wide"}" loading="lazy" onerror="this.style.visibility='hidden'">` : `<span class="thumb placeholder"></span>`}
        <span class="t"><b>${h(e.title)}</b><span class="meta">${h(kindLabel(e.kind))}${e.subtitle ? " · " + h(e.subtitle) : ""}${e.playableCount != null ? ` · ${e.playableCount} playable` : ""}</span></span>
        ${e.kind === "rule" ? `<button type="button" class="btn small" data-edit-rule>Edit rule</button>` : ""}
        ${e.status === "missing" ? `<span class="badge missing">Missing</span>` : e.status === "empty" ? `<span class="badge flagged">Nothing playable</span>` : ""}
        ${custom ? `<button type="button" class="icon-btn" data-move="-1" aria-label="Move up" ${i === 0 ? "disabled" : ""}>↑</button>
          <button type="button" class="icon-btn" data-move="1" aria-label="Move down" ${i === d.entries.length - 1 ? "disabled" : ""}>↓</button>` : ""}
        <button type="button" class="icon-btn" data-remove aria-label="Remove">✕</button>
      </li>`).join("");
    if (!custom) el.insertAdjacentHTML?.("beforeend", `<li class="meta note">Switch the order to Custom in Playback to arrange entries by hand.</li>`);
    el.querySelectorAll("li[data-index]").forEach((li) => {
      const index = Number(li.dataset.index);
      li.querySelector("[data-remove]").addEventListener("click", () => {
        if ([...d.programming.templates, ...(d.programming.overrides || []).map((o) => o.template)].some((t) => t.slots.some((s) => s.entry && JSON.stringify(entryBody(s.entry)) === JSON.stringify(entryBody(d.entries[index]))))) {
          toast("A schedule slot uses this entry. Change its source before removing it."); return;
        }
        d.entries.splice(index, 1); renderEntries(); mountProgramming(); markDirty();
      });
      li.querySelector("[data-edit-rule]")?.addEventListener("click", () => editRule(index));
      li.querySelectorAll("[data-move]").forEach((b) => b.addEventListener("click", () => move(index, index + Number(b.dataset.move))));
      li.addEventListener("dragstart", (event) => { state.dragIndex = index; event.dataTransfer.effectAllowed = "move"; li.classList.add("dragging"); });
      li.addEventListener("dragend", () => li.classList.remove("dragging"));
      li.addEventListener("dragover", (event) => { if (state.dragIndex != null) { event.preventDefault(); li.classList.add("drop-target"); } });
      li.addEventListener("dragleave", () => li.classList.remove("drop-target"));
      li.addEventListener("drop", (event) => { event.preventDefault(); li.classList.remove("drop-target"); move(state.dragIndex, index); state.dragIndex = null; });
    });
  }

  function move(from, to) {
    const d = current();
    if (from == null || to < 0 || to >= d.entries.length || from === to) return;
    const [entry] = d.entries.splice(from, 1);
    d.entries.splice(to, 0, entry);
    renderEntries();
    mountProgramming();
    markDirty();
  }

  // MARK: Up next and the order example

  function schedulePreview() {
    clearTimeout(state.previewTimer);
    state.previewTimer = setTimeout(() => {
      loadUpNext();
      if (document.getElementById("order-compare")?.open) loadCompare();
    }, 300);
  }

  function previewBody(d, overrides = {}) {
    return { id: d.id, orderMode: d.orderMode, entries: d.entries.map(entryBody), followCollectionOrder: d.followCollectionOrder,
      programming: d.programming, date: null, ...overrides };
  }

  async function loadUpNext() {
    const d = current();
    const el = document.getElementById("upnext");
    if (!el || !d) return;
    const run = ++state.previewRun;
    const usesDraft = d.dirty || d.id == null;
    // A date preview is a different window, so the order example fetches its own.
    if (state.previewDate) loadOrderExample();
    try {
      const result = usesDraft || state.previewDate
        ? await api.preview(previewBody(d, { date: state.previewDate || null }))
        : await api.upNext(d.id);
      if (state.disposed || current() !== d || run !== state.previewRun) return;
      if (!state.previewDate) renderOrderExample(result, usesDraft);
      const now = Date.now();
      const previewTime = (date) => result.timeZone ? new Date(date).toLocaleTimeString(undefined, { timeZone: result.timeZone, hour: "numeric", minute: "2-digit" }) : formatTime(date);
      el.innerHTML = `${d.dirty ? `<p class="badge slow">Preview of unsaved changes</p>` : ""}
        ${result.timeZone ? `<p class="meta">Times in ${h(result.timeZone)}${state.previewDate ? ` · ${h(state.previewDate)}` : ""}</p>` : ""}

        ${result.airings.filter(a => a.airingKind === "offAir").map(a => `<p class="callout">Off air ${previewTime(a.start)} to ${previewTime(a.end)}</p>`).join("")}
        ${result.airings.length ? `<ol class="upnext-list">${result.airings.map((a) => {
          const live = new Date(a.start).getTime() <= now && new Date(a.end).getTime() > now;
          return `<li class="${live ? "live" : ""}"><span class="time">${live ? "Now" : previewTime(a.start)}</span>
            <span class="t"><b>${h(a.title)}</b>${a.subtitle ? `<span class="meta">${h(a.subtitle)}</span>` : ""}${a.airingKind && a.airingKind !== "program" ? `<span class="badge">${h(({ filler: "Break", fallback: "Between programs", offAir: "Off air" })[a.airingKind] || "Program")}</span>` : ""}${a.outPoint != null && !a.loop ? `<span class="meta">Plays ${formatRuntime(a.outPoint * 10000000)}</span>` : ""}${a.loop ? `<span class="meta">Looped to fill the gap</span>` : ""}</span>
            <span class="meta">${a.airingKind === "live" ? "Live now" : formatRuntime((new Date(a.end) - new Date(a.start)) * 10_000)}</span></li>`;
        }).join("")}</ol>` : `<p class="meta">Nothing to schedule. Add content that can play.</p>`}`;
    } catch (error) {
      if (run === state.previewRun) el.innerHTML = `<p class="meta">${h(error.message)}</p>`;
    }
  }

  async function loadOrderExample() {
    const d = current();
    if (!d || !document.getElementById("order-example")) return;
    try {
      const result = await api.preview(previewBody(d));
      if (state.disposed || current() !== d) return;
      renderOrderExample(result, true);
    } catch (error) {
      const el = document.getElementById("order-example");
      if (el && current() === d) el.innerHTML = `<p class="meta">${h(error.message)}</p>`;
    }
  }

  /// Each collection entry's own play list, from the existing collection APIs. Used only to mark blocks.
  function collectionInfo(entry) {
    const key = entryKey(entry);
    if (!state.collectionInfo.has(key)) {
      const request = entry.kind === "pcollection"
        ? api.collection(entry.refID).then((c) => ({ title: c.summary?.title || entry.title, ids: new Set((c.plays || []).map((p) => p.itemID)),
          series: new Set(), partial: (c.playCount ?? 0) > (c.plays || []).length }))
        : api.jellyfinCollection(entry.refID).then((c) => ({ title: c.title || entry.title,
          ids: new Set(c.items.filter((i) => i.kind !== "series").map((i) => i.refID)),
          series: new Set(c.items.filter((i) => i.kind === "series").map((i) => i.title)), partial: false }));
      state.collectionInfo.set(key, request.catch(() => { state.collectionInfo.delete(key); return null; }));
    }
    return state.collectionInfo.get(key);
  }

  /// Which collection block (if any) an airing belongs to: the first collection entry whose own list holds it.
  function blockFor(airing, collections) {
    return collections.find(({ info }) => info && (info.ids.has(airing.itemID)
      || (airing.kind === "episode" && airing.seriesTitle && info.series.has(airing.seriesTitle)))) || null;
  }

  async function renderOrderExample(result, usesDraft) {
    const d = current();
    const run = ++state.exampleRun;
    const programs = result.airings.filter(isProgram).slice(0, EXAMPLE_LENGTH);
    const collectionEntries = d.entries.filter((e) => COLLECTION_KINDS.includes(e.kind));
    const follow = d.followCollectionOrder && collectionEntries.length > 0;
    const collections = follow
      ? await Promise.all(collectionEntries.map(async (entry) => ({ key: entryKey(entry), info: await collectionInfo(entry) }))) : [];
    const el = document.getElementById("order-example");
    if (!el || state.disposed || current() !== d || run !== state.exampleRun) return;
    if (!programs.length) {
      el.innerHTML = `<h3>What plays next</h3><p class="meta">Nothing to schedule yet. Add content that can play.</p>`;
      return;
    }
    // Group consecutive airings from the same collection into one visible block.
    const groups = [];
    for (const airing of programs) {
      const block = follow ? blockFor(airing, collections) : null;
      const last = groups.at(-1);
      if (block && last?.block?.key === block.key) last.airings.push(airing);
      else groups.push({ block, airings: [airing] });
    }
    const item = (a) => `<li><b>${h(a.title)}</b>${a.subtitle ? ` <span class="meta">${h(a.subtitle)}</span>` : ""}</li>`;
    const notes = [
      usesDraft ? "The next programs a save would schedule, from the server's preview of this draft." : "The next programs actually scheduled.",
      "Filler breaks are left out; times are in Up next.",
      d.programming.mode === "programmed" ? "Each Schedule slot sets its own order." : d.orderMode === "random" ? "Shuffle reshuffles every night, so later days differ." : "",
      follow ? "Collection brackets illustrate membership from each collection's own list. Overlapping sources can differ; these brackets do not identify the scheduled source." : collectionEntries.length ? "Collection items are mixed into the channel's order." : "",
      collections.some((c) => c.info?.partial) ? "Long collections are matched by their first 40 items, so later ones may be unmarked." : "",
    ].filter(Boolean);
    el.innerHTML = `<h3>What plays next</h3>
      <ol class="ch-sequence">${groups.map((g) => g.block
        ? `<li class="ch-block"><span class="ch-block-label">Collection block · ${h(g.block.info.title)} · illustrative</span><ol>${g.airings.map(item).join("")}</ol></li>`
        : g.airings.map(item).join("")).join("")}</ol>
      <p class="meta">${h(notes.join(" "))}</p>`;
  }

  /// Server previews of this draft with each channel order, so the choice shows real titles.
  async function loadCompare() {
    const d = current();
    const out = document.getElementById("order-compare-body");
    if (!out || !d) return;
    const run = ++state.compareRun;
    if (!d.entries.length) { out.innerHTML = `<p class="meta">Add content to compare orders.</p>`; return; }
    out.innerHTML = `<p class="meta">Asking the server for each order…</p>`;
    const results = await Promise.all(ORDER_MODES.map(([mode]) =>
      api.preview(previewBody(d, { orderMode: mode })).then((r) => r.airings.filter(isProgram).slice(0, COMPARE_LENGTH)).catch((error) => error)));
    if (state.disposed || current() !== d || run !== state.compareRun) return;
    out.innerHTML = `<p class="meta">Each row is the server's preview of this draft with that order, from where a save would rebuild. Shuffle changes every night.</p>
      <ul class="ch-compare">${ORDER_MODES.map(([mode, label], i) => {
        const r = results[i];
        const titles = r instanceof Error ? h(r.message) : r.length ? r.map((a) => h(a.subtitle ? `${a.title} · ${a.subtitle}` : a.title)).join(" → ") : "Nothing to schedule";
        return `<li class="${mode === d.orderMode ? "current" : ""}"><b>${h(label)}</b><span class="meta">${titles}</span>
          ${mode === d.orderMode ? `<span class="badge">Current</span>` : `<button type="button" class="btn small" data-use-order="${mode}">Use this order</button>`}</li>`;
      }).join("")}</ul>`;
    out.querySelectorAll("[data-use-order]").forEach((b) => b.addEventListener("click", () => setOrder(b.dataset.useOrder)));
  }

  // MARK: Actions

  async function save() {
    const d = current();
    if (validation(d)) return;
    const button = document.getElementById("save");
    button.disabled = true;
    try {
      const detail = d.id == null ? await api.createChannel(draftBody(d)) : await api.saveChannel(d.id, draftBody(d));
      let fresh = fromDetail(detail);
      // Staged logo changes need the saved channel's ID, so they follow the channel save.
      let logoError = null;
      const logoStaged = !!d.pendingLogo || (d.removeUpload && detail.hasUploadedLogo);
      if (logoStaged) {
        try {
          if (d.pendingLogo) await api.uploadLogo(fresh.id, d.pendingLogo); else await api.removeLogo(fresh.id);
          fresh = fromDetail(await api.channel(fresh.id));
        } catch (error) { logoError = error; }
      }
      fresh.saved = JSON.stringify(draftBody(fresh));
      if (logoError) {
        fresh.pendingLogo = d.pendingLogo; fresh.pendingLogoURL = d.pendingLogoURL; fresh.removeUpload = d.removeUpload;
        fresh.dirty = true;
        toast(`Saved ${fresh.number} ${fresh.name}, but the logo didn't change: ${logoError.message} Save again to retry.`);
      } else {
        releaseStagedLogo(d);
        toast(`Saved ${fresh.number} ${fresh.name}`);
      }
      drafts.delete(d.id ?? "new");
      drafts.set(fresh.id, fresh);
      const data = await api.channels();
      state.channels = data.channels;
      state.groups = data.groups;
      if (d.id == null) { navigate(["channels", String(fresh.id)]); return; }
      renderFilter();
      renderList();
      renderEditor();
      setTimeout(refreshLiveStatus, 2000);
    } catch (error) {
      toast(error.message);
      renderStatus();
    }
  }

  function revert() {
    const d = current();
    if (d.id == null) return;
    releaseStagedLogo(d);
    drafts.delete(d.id);
    openSelected().then(renderList);
  }

  async function duplicate() {
    const d = current();
    state.confirmDuplicate = false;
    try {
      const detail = await api.duplicateChannel(d.id);
      toast(`Created ${detail.channel.number} ${detail.channel.name} from the saved channel`);
      const data = await api.channels();
      state.channels = data.channels;
      navigate(["channels", String(detail.channel.id)]);
    } catch (error) {
      toast(error.message);
      renderDuplicate();
    }
  }

  async function remove() {
    const d = current();
    try {
      await api.deleteChannel(d.id);
      releaseStagedLogo(d);
      drafts.delete(d.id);
      toast(`Deleted ${d.name}`);
      state.selected = null;
      navigate(["channels"]);
      load();
    } catch (error) {
      toast(error.message);
    }
  }

  // fanart.tv logos for the channel's movies and shows (optional; needs FANART_API_KEY on the server).
  async function suggestLogos() {
    const d = current();
    const modal = openModal(`<div class="modal-head"><h2>Logo suggestions</h2><span class="spacer"></span><button type="button" class="btn" data-close>Close</button></div>
      <div id="logo-results"><p class="meta">Asking fanart.tv…</p></div>`);
    modal.querySelector("[data-close]").addEventListener("click", closeModal);
    try {
      const result = await api.logoSuggestions(d.id);
      const out = modal.querySelector("#logo-results");
      if (!result.configured) {
        out.innerHTML = `<p class="meta">Logo suggestions come from fanart.tv. Get a free personal API key at fanart.tv, set <code>FANART_API_KEY</code> on the server and restart PrimeTime.</p>`;
        return;
      }
      if (!result.logos.length) {
        out.innerHTML = `<p class="meta">fanart.tv has no logos for this channel's movies and shows. Suggestions use the saved channel, so save first if you just added content.</p>`;
        return;
      }
      out.innerHTML = `<p class="meta">Logos for what the saved channel plays. They're wide, so they sit inside the square with space around them. Picking one sets the logo URL in your draft.</p>
        <div class="logo-grid">${result.logos.map((l, i) => `<button type="button" class="logo-pick" data-logo="${i}" title="${h(l.source)}">
          <img src="${h(l.url)}" alt="" loading="lazy"><span class="meta">${h(l.source)}</span></button>`).join("")}</div>`;
      out.querySelectorAll("[data-logo]").forEach((b) => b.addEventListener("click", () => {
        const logo = result.logos[Number(b.dataset.logo)];
        if (current() !== d) return;
        d.logoURL = logo.url;
        closeModal();
        renderLogo();
        renderHeadLogo();
        markDirty();
        toast("Logo URL set in the draft. Save channel to use it.");
      }));
    } catch (error) {
      modal.querySelector("#logo-results").innerHTML = `<p class="meta">${h(error.message)}</p>`;
    }
  }

  return () => {
    state.disposed = true;
    timeline?.dispose();
    clearTimeout(state.previewTimer);
    clearInterval(state.liveTimer);
    closeModal();
  };
}

function kindLabel(kind) {
  return KIND_LABELS[kind] || kind;
}
