import { entryBody, ruleNeedsRepair } from "./entries.js";
// Channel list and editor. The editor runs Content → Playback → Schedule → Appearance with a persistent
// save bar. Everything in the editor is a draft until Save channel, including staged logo uploads; the
// only immediate actions are creating a group, duplicating and deleting, and each says so.
import { api } from "./api.js";
import { escapeHTML as h, toast, formatRuntime, formatTime, navigate } from "./main.js";
import { openPicker, openModal, closeModal, KIND_LABELS } from "./picker.js";
import { openRuleEditor } from "./rules.js";
import { openJellyfinTagPicker } from "./jellyfin-tag.js";
import { blockingSlot, defaultProgramming, renderProgramming } from "./programming.js";
import { createSchedulePreview } from "./schedule-timeline.js";
import { renderSetup, setSetupDismissed, setupDismissed } from "./setup.js";
import { renderChannelLineup } from "./channel-lineup.js";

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
// Optional starting paths for a channel with no content.
const START_PATHS = [
  ["series", "One show", "Every episode; new episodes join automatically."],
  ["movie", "Selected movies", "Pick the movies this channel plays."],
  ["collections", "A collection", "A PrimeTime or Jellyfin collection, in its own order."],
  ["rule", "Automatic Smart Rule", "Whatever matches, such as a genre or decade."],
  ["tag", "Start from a Jellyfin tag", "Match movies and shows from your synced library."],
];
const COMPARE_LENGTH = 4;
const LOGO_TYPES = ["image/png", "image/svg+xml", "image/webp", "image/jpeg"];

/// Unsaved drafts by channel ID ("new" for an unsaved new channel). They survive switching channels.
const drafts = new Map();
const rememberedLineup = { search: "", filter: "all", returnTo: null, scroll: 0, scrollLeft: 0 };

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

function newChannelDraft(groupIDs = [], name = "") {
  return {
    id: null, name, number: "", logoURL: "", favorite: false, orderMode: "custom", groupIDs, entries: [],
    followCollectionOrder: true, programming: defaultProgramming(), source: "library", liveURL: "", liveQuality: "best",
    liveStatus: null, hasUploadedLogo: false, logo: null, dirty: true, saved: null,
    pendingLogo: null, pendingLogoURL: null, removeUpload: false,
  };
}

export function stageChannelEntries(entries, { detail, name = "" } = {}) {
  const key = detail?.channel.id ?? "new";
  let draft = drafts.get(key);
  if (!draft?.dirty) {
    draft = detail ? fromDetail(detail) : newChannelDraft([], name.slice(0, 80));
    if (detail) draft.saved = JSON.stringify(draftBody(draft));
  }
  const keys = new Set(draft.entries.map(entryKey));
  let added = 0;
  for (const entry of entries) {
    const id = entryKey(entry);
    if (keys.has(id)) continue;
    keys.add(id);
    draft.entries.push({ ...entry });
    added++;
  }
  draft.dirty = isDirty(draft);
  drafts.set(key, draft);
  return added;
}

function releaseStagedLogo(d) {
  if (d?.pendingLogoURL) URL.revokeObjectURL(d.pendingLogoURL);
  if (d) { d.pendingLogo = null; d.pendingLogoURL = null; d.removeUpload = false; }
}

const isProgram = (a) => a.airingKind == null || a.airingKind === "program";
const entryKey = (e) => `${e.kind}:${e.refID}`;

function editorReference(load) {
  let cached;
  return () => cached ??= load().catch((error) => {
    cached = undefined;
    throw error;
  });
}

export function renderChannels(view, sub, query) {
  let preview = null;
  let stopSetup = null;
  const defaultFillerClips = editorReference(api.fillerClips);
  const programmingReferences = {
    fillerFolders: editorReference(api.fillerFolders),
    fillerClips: (folder = "", query = "") => folder || query ? api.fillerClips(folder, query) : defaultFillerClips(),
    playout: editorReference(api.playout),
  };
  const state = {
    channels: [], groups: [], liveEnabled: false, filter: query.get("group") || "all", search: "",
    selected: sub[0] === "new" ? "new" : sub[0] ? Number(sub[0]) : null,
    liveTimer: null, disposed: false, confirmDelete: false, confirmDuplicate: false, dragIndex: null,
    previewDate: "", compareRun: 0, compareKey: null,
    // Each collection's own list, for marking collection blocks in Preview (per editor visit).
    collectionInfo: new Map(),
  };
  const guidedDraft = state.selected === "new" && query.get("setup") === "channel" && !setupDismissed();
  const showViewingHandoff = Number.isInteger(state.selected) && query.get("watch") === "jellyfin" && !setupDismissed();
  let scheduleCheck = 0;

  view.innerHTML = `
    <div class="page-head"><h1>Channels</h1><span class="spacer"></span>
      ${state.selected != null ? '<a class="btn" href="#/channels" id="back-to-lineup">Back to lineup</a>' : ""}
      <a class="btn" id="watch-in-jellyfin" href="#/settings?section=integrations-panel" hidden>Watch in Jellyfin</a>
      <button type="button" class="btn primary" id="new-channel">New channel</button></div>
    <section class="panel channel-setup" id="first-channel-saved" hidden>
      <h2>Your first channel is saved</h2>
      <p class="meta" id="first-channel-status" role="status">You can set up playback in Jellyfin now or come back later.</p>
      <div class="field-row">
        <a class="btn primary" id="first-channel-watch" href="#/settings?section=integrations-panel">Watch in Jellyfin</a>
        <button type="button" class="btn primary" id="first-channel-content" hidden>Review content</button>
        <a class="btn" href="#/channels">Do this later</a>
      </div>
    </section>
    <section class="panel channel-setup" id="channel-setup" tabindex="-1" aria-labelledby="channel-setup-heading" hidden></section>
    <section id="channel-lineup"${state.selected != null ? " hidden" : ""}><p class="empty">Loading…</p></section>
    <div class="channels-layout" id="channels-layout"${state.selected == null ? " hidden" : ""}>
      <label class="field channel-switcher"><span>Switch channel</span><select id="channel-switcher"></select></label>
      <aside class="channel-sidebar">
        <input type="search" id="channel-search" placeholder="Search name or number" aria-label="Search channels">
        <select id="channel-filter" aria-label="Filter by group"></select>
        <ul class="channel-list" id="channel-list"></ul>
      </aside>
      <section class="channel-editor" id="editor"><p class="empty">Loading…</p></section>
    </div>`;

  function showEmptyLineup(focus = false) {
    const lineup = view.querySelector("#channel-lineup");
    const setup = view.querySelector("#channel-setup");
    const newChannel = view.querySelector("#new-channel");
    const skipped = setupDismissed();
    stopSetup?.();
    stopSetup = null;
    setup.innerHTML = "";
    setup.hidden = skipped;
    lineup.hidden = !skipped;
    newChannel.hidden = !skipped;
    if (skipped) {
      lineup.innerHTML = `<p class="empty">No channels yet. <button type="button" class="btn small" data-resume-setup>Resume setup</button></p>
        ${drafts.has("new") ? '<p><a href="#/channels/new">Resume new channel draft</a></p>' : ""}`;
      lineup.querySelector("[data-resume-setup]").addEventListener("click", () => {
        setSetupDismissed(false);
        showEmptyLineup(true);
      });
      if (focus) newChannel.focus();
      return;
    }
    stopSetup = renderSetup(setup, { channelCount: 0, onSkip: () => {
      setSetupDismissed(true);
      showEmptyLineup(true);
    } });
    if (focus) setup.focus();
  }

  async function checkFirstChannelSchedule() {
    if (!showViewingHandoff) return;
    const notice = view.querySelector("#first-channel-saved");
    if (notice.hidden) return;
    const run = ++scheduleCheck;
    const data = await api.channelLineup().catch(() => null);
    if (state.disposed || run !== scheduleCheck) return;
    const row = data?.channels.find(({ channel }) => channel.id === state.selected);
    const needsMedia = row && !row.hasScheduledMedia && !row.isLive;
    notice.querySelector("#first-channel-status").textContent = needsMedia
      ? "Nothing playable is scheduled yet. Add content or adjust the schedule, then save again."
      : "You can set up playback in Jellyfin now or come back later.";
    notice.querySelector("#first-channel-watch").hidden = !!needsMedia;
    notice.querySelector("#first-channel-content").hidden = !needsMedia;
  }

  view.querySelector("#first-channel-content").addEventListener("click", () => {
    view.querySelector("#sec-content")?.scrollIntoView();
    view.querySelector("#add-content")?.focus({ preventScroll: true });
  });

  view.querySelector("#new-channel").addEventListener("click", () => {
    const group = state.selected == null ? rememberedLineup.filter : state.filter;
    navigate(["channels", "new"], /^\d+$/.test(group) ? new URLSearchParams({ group }) : undefined);
  });
  view.querySelector("#channel-search").addEventListener("input", (e) => { state.search = e.target.value.trim().toLowerCase(); renderList(); });
  view.querySelector("#channel-filter").addEventListener("change", (e) => { state.filter = e.target.value; renderList(); });
  view.querySelector("#channel-switcher").addEventListener("change", (e) => {
    if (e.target.value) navigate(["channels", e.target.value]);
  });

  load();

  async function load() {
    if (state.selected == null) {
      const lineup = view.querySelector("#channel-lineup");
      try {
        const data = await api.channelLineup();
        if (state.disposed) return;
        const resume = query.get("setup") === "resume";
        if (resume) {
          setSetupDismissed(false);
          const remaining = new URLSearchParams(query);
          remaining.delete("setup");
          history.replaceState(null, "", "#/channels" + (remaining.size ? "?" + remaining : ""));
        }
        if (data.channels.length) {
          if (query.has("group")) rememberedLineup.filter = state.filter;
          view.querySelector("#watch-in-jellyfin").hidden = false;
          renderChannelLineup(lineup, data, {
            memory: rememberedLineup, isDisposed: () => state.disposed,
            isDirty: (id) => drafts.get(id)?.dirty,
            resumeDraft: drafts.has("new"),
            onRenumber: updateRenumberedDrafts,
            showRenumber: query.get("action") === "renumber",
          });
        } else {
          showEmptyLineup(resume);
        }
      } catch (error) {
        if (!state.disposed) lineup.innerHTML = `<p class="empty">${h(error.message)}</p>`;
      }
      return;
    }
    try {
      const [data, live, next] = await Promise.all([
        api.channels(), api.liveSettings(),
        state.selected === "new" ? api.nextChannelNumber().catch(() => null) : null,
      ]);
      state.liveEnabled = live.enabled;
      if (state.disposed) return;
      state.nextNumber = next?.number;
      state.numberingFull = !!next && next.number == null;
      state.channels = data.channels;
      state.groups = data.groups;
      view.querySelector("#watch-in-jellyfin").hidden = state.channels.length === 0;
      view.querySelector("#first-channel-saved").hidden = !showViewingHandoff || !state.channels.some(channel => channel.id === state.selected);
      checkFirstChannelSchedule();
    } catch (error) {
      if (!state.disposed) view.querySelector("#editor").innerHTML = `<p class="empty">${h(error.message)}</p>`;
      return;
    }
    if (!["all", "favorites"].includes(state.filter) && !state.groups.some((group) => group.id === Number(state.filter))) state.filter = "all";
    if (rememberedLineup.returnTo != null && typeof window !== "undefined") {
      view.querySelector("#back-to-lineup").focus?.({ preventScroll: true });
      window.scrollTo(0, 0);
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
    const switcher = document.getElementById("channel-switcher");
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
    const options = state.channels.map((channel) => {
      const draft = drafts.get(channel.id);
      const label = draft?.dirty ? `${draft.name || channel.name} · unsaved` : channel.name;
      return [channel.id, `${channel.number} ${label}`];
    });
    if (state.selected === "new" || drafts.has("new")) options.unshift(["new", drafts.get("new")?.name || "New channel draft"]);
    switcher.innerHTML = options.map(([value, label]) =>
      `<option value="${value}"${value === state.selected ? " selected" : ""}>${h(label)}</option>`).join("");
    switcher.disabled = options.length < 2;
  }

  async function openSelected() {
    const editor = document.getElementById("editor");
    state.confirmDelete = false;
    state.confirmDuplicate = false;
    if (state.selected === "new") {
      if (!drafts.has("new")) {
        const groupIDs = state.filter !== "all" && state.filter !== "favorites" ? [Number(state.filter)] : [];
        drafts.set("new", newChannelDraft(groupIDs));
      }
      renderEditor();
      return;
    }
    if (!drafts.get(state.selected)?.dirty) {
      try {
        const detail = await api.channel(state.selected);
        if (state.disposed) return;
        const draft = fromDetail(detail);
        draft.saved = JSON.stringify(draftBody(draft));
        drafts.set(state.selected, draft);
      } catch (error) {
        if (!state.disposed) editor.innerHTML = `<p class="empty">${h(error.message)}</p>`;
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
    if (!d.dirty && !d.saving) d.saveError = null;
    state.confirmDuplicate = false;
    renderStatus();
    renderDuplicate();
    renderLiveStatus();
    renderList();
    preview?.update({ immediate: false });
    invalidateCompare(d);
  }

  function validation(d) {
    if (!d.name.trim()) return "Give the channel a name.";
    if (d.id != null || d.number !== "") {
      const number = Number(d.number);
      if (!Number.isInteger(number) || number < 1 || number > 999) return "Channel numbers run from 1 to 999.";
      const clash = state.channels.find((c) => c.number === number && c.id !== d.id);
      if (clash) return `Channel ${number} is already ${clash.name}.`;
    }
    if (d.source === "live" && !d.liveURL.trim()) return "Enter the creator's Twitch or YouTube URL or @handle.";
    return null;
  }

  /// What Save channel will do, shown beside the button.
  function saveNote(d) {
    const base = d.id == null
      ? "Save channel creates it and builds its schedule."
      : "Name, number, groups, favorite and logo changes keep the current schedule. Programming changes take effect after the current program and its filler break.";
    const logo = d.pendingLogo ? " The new logo upload is applied on save." : d.removeUpload ? " The uploaded logo is removed on save." : "";
    return base + logo;
  }

  function shownLogo(d) {
    if (d.pendingLogoURL) return d.pendingLogoURL;
    if (d.removeUpload) return d.logoURL || null;
    return d.logo || null;
  }

  function renderEditor() {
    preview?.dispose(); preview = null;
    state.compareKey = null;
    ++state.compareRun;
    const d = current();
    const editor = document.getElementById("editor");
    const logo = shownLogo(d);
    const live = d.source === "live";
    editor.innerHTML = `
      ${guidedDraft ? `<div class="panel channel-setup">
        <div class="setup-heading"><h2>Create your first channel</h2>
          <button type="button" class="btn small" data-skip-channel-setup>Skip for now</button></div>
        <p>Pick a show or movies, name the channel, and use Preview to see what plays next. Then choose Save channel.</p>
      </div>` : ""}
      <div class="editor-main">
        <div class="editor-head">
          <span id="head-logo">${logo ? `<img src="${h(logo)}" alt="" class="logo-lg">` : `<div class="logo-lg placeholder">Logo</div>`}</span>
          <div class="editor-fields">
            <div class="field-row">
              <label class="field number"><span>Number</span><input id="f-number" inputmode="numeric" maxlength="3" value="${h(d.number)}"
                ${d.id == null ? `placeholder="${h(state.nextNumber ?? "Auto")}" aria-describedby="f-number-help"` : ""}></label>
              <label class="field grow"><span>Name</span><input id="f-name" maxlength="80" value="${h(d.name)}" placeholder="Channel name"></label>
              <button type="button" class="icon-btn star-toggle ${d.favorite ? "on" : ""}" id="f-favorite" aria-pressed="${d.favorite}" title="Favorite (saved with the channel)">${d.favorite ? "★" : "☆"}</button>
            </div>
            ${d.id == null ? `<p class="meta" id="f-number-help">${state.numberingFull ? "All channel numbers from 1 to 999 are in use. Free a number before saving."
              : "Leave the number blank to assign the next available one on save."}</p>` : ""}
          </div>
        </div>

        <div class="ch-savebar" id="savebar" role="region" aria-label="Save channel">
          <nav class="ch-sections" aria-label="Channel editor sections">${SECTIONS.map(([id, label], i) =>
            `<button type="button" class="ch-jump" data-jump="${id}">${i + 1}. ${label}</button>`).join("")}</nav>
          <div class="ch-save-row">
            <div id="status" class="editor-status ch-save-state" aria-live="polite"></div>
            <span class="spacer"></span>
            <button type="button" class="btn" id="open-preview" aria-haspopup="dialog" aria-controls="schedule-preview">Preview</button>
            <button type="button" class="btn primary" id="save">Save channel</button>
            ${d.id ? `<button type="button" class="btn" id="revert">Discard unsaved changes</button>`
              : `<button type="button" class="btn" id="discard">Discard new channel</button>`}
          </div>
          <p class="ch-save-error" id="save-error" role="alert"${d.saveError ? "" : " hidden"}>${h(d.saveError || "")}</p>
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
          <p class="callout" id="blocked-entry" role="status" hidden></p>
          </div>
        </section>

        <section class="ch-section panel" id="sec-playback" aria-labelledby="sec-playback-h">
          <h2 id="sec-playback-h">Playback</h2>
          <div class="field-row">
            <label class="field" id="simple-order" ${d.programming.mode === "programmed" ? "hidden" : ""}><span>Order</span><select id="f-order">${ORDER_MODES.map(([v, l]) => `<option value="${v}" ${v === d.orderMode ? "selected" : ""}>${h(l)}</option>`).join("")}</select></label>
            <p class="meta grow" id="order-help">${h(orderHelp(d))}</p>
          </div>
          <div id="follow"></div>
          <details id="order-compare" class="ch-order-compare" ${d.programming.mode === "programmed" ? "hidden" : ""}>
            <summary>Compare orders</summary>
            <button type="button" class="btn small" id="refresh-order-compare">Run comparison</button>
            <div id="order-compare-body"></div></details>
        </section>

        <section class="ch-section" id="sec-schedule" aria-label="Schedule">
          <div id="programming"></div>
        </section>

        <section class="ch-section" id="sec-appearance" aria-labelledby="sec-appearance-h">
          <div class="panel">
            <h2 id="sec-appearance-h">Appearance</h2>
            <h3>Logo</h3>
            <p class="meta">Upload a PNG, SVG, WebP or JPEG up to 2 MB. A square 500 × 500 transparent PNG works well in the Jellyfin guide. PrimeTime generates a logo if you leave this blank. Uploads and removals apply when you save the channel.</p>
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
      <dialog class="ch-preview" id="schedule-preview" aria-labelledby="schedule-preview-title"></dialog>`;

    const bind = (id, event, fn) => editor.querySelector(id)?.addEventListener(event, fn);
    bind("[data-skip-channel-setup]", "click", () => {
      setSetupDismissed(true);
      navigate(["channels"]);
    });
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
    bind("#discard", "click", () => { releaseStagedLogo(drafts.get("new")); drafts.delete("new"); navigate(["channels"]); });
    bind("#add-content", "click", () => openContentPicker(PICKER_TABS[0][0]));
    bind("#add-rule", "click", () => editRule(null));
    bind("#add-group", "click", addGroup);
    bind("#new-group", "keydown", (e) => { if (e.key === "Enter") addGroup(); });
    bind("#order-compare", "toggle", (e) => { if (e.target.open && state.compareKey == null) loadCompare(); });
    bind("#refresh-order-compare", "click", loadCompare);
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
    preview = createSchedulePreview(document.getElementById("schedule-preview"), {
      trigger: document.getElementById("open-preview"),
      getDraft: current,
      getRequest: previewRequest,
      renderList: renderPreviewList,
      initialDate: state.previewDate,
      onEditSlot: (selection) => document.getElementById("programming").selectProgrammingSlot?.(selection),
      onDateChange: (date) => {
        state.previewDate = date;
        document.getElementById("programming").selectProgrammingDate?.(date);
      },
    });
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
    const programming = document.getElementById("programming");
    renderProgramming(programming, d, markDirty, refreshContent, (date) => preview?.open(date), programmingReferences);
    if (state.previewDate) programming.selectProgrammingDate?.(state.previewDate);
  }

  function renderStatus() {
    const d = current();
    const el = document.getElementById("status");
    if (!el) return;
    const problem = validation(d);
    el.innerHTML = d.saving ? '<span class="meta">Saving channel…</span>'
      : problem ? `<span class="badge flagged">${h(problem)}</span>`
      : d.id == null ? `<span class="badge slow">New channel · not saved yet</span>`
      : d.dirty ? `<span class="badge slow">Unsaved changes</span>` : `<span class="meta">All changes saved</span>`;
    document.getElementById("save").disabled = !!problem || !d.dirty || !!d.saving;
    const revert = document.getElementById("revert");
    if (revert) revert.disabled = !d.dirty || !!d.saving;
    const discard = document.getElementById("discard");
    if (discard) discard.disabled = !!d.saving;
    const error = document.getElementById("save-error");
    if (error) {
      error.hidden = !d.saveError;
      if (error.textContent !== (d.saveError || "")) error.textContent = d.saveError || "";
    }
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
      returnFocus: () => document.getElementById("add-content"),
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
    const paths = d.id == null ? START_PATHS : START_PATHS.filter(([key]) => key !== "tag");
    const grid = (items) => `<div class="ch-start-grid">${items.map(([key, label, help]) =>
      `<button type="button" class="ch-start-path" data-start="${key}"><b>${h(label)}</b><span class="meta">${h(help)}</span></button>`).join("")}</div>`;
    el.innerHTML = guidedDraft ? `<div class="ch-start">${grid(paths.slice(0, 2))}
      <details><summary>More starting points</summary>${grid(paths.slice(2))}</details></div>`
      : `<div class="ch-start"><p><b>Start with what this channel plays.</b> <span class="meta">Pick a starting point, or use Add content and Add Smart Rule at any time.</span></p>${grid(paths)}</div>`;
    el.querySelectorAll("[data-start]").forEach((b) => b.addEventListener("click", () => {
      const key = b.dataset.start;
      if (key === "rule") { editRule(null); return; }
      if (key === "tag") { startFromTag(); return; }
      const titles = { series: "Choose a show", movie: "Choose movies", collections: "Choose a collection" };
      openContentPicker(key, { title: titles[key], nameFromFirst: key !== "movie" });
    }));
  }

  function startFromTag() {
    const d = current();
    openJellyfinTagPicker((selection) => {
      if (state.disposed || current() !== d || d.entries.length) return;
      if (!d.name.trim()) {
        d.name = Array.from(selection.rule.rows[0].value[0]).slice(0, 80).join("");
        document.getElementById("f-name").value = d.name;
      }
      applyRule(d, null, selection);
    });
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
      onSave: (selection) => applyRule(d, entry, selection),
    });
  }

  function applyRule(d, entry, { rule, types, summary }) {
    if (state.disposed || current() !== d) return;
    const updated = { kind: "rule", refID: 0, rule, ruleTypes: types, title: "Smart Rule", subtitle: summary, status: "ok" };
    if (entry == null) d.entries.push(updated); else {
      const index = d.entries.indexOf(entry);
      if (index < 0) return;
      for (const t of [...d.programming.templates, ...(d.programming.overrides || []).map((o) => o.template)]) for (const s of t.slots) {
        if (s.entry && JSON.stringify(entryBody(s.entry)) === JSON.stringify(entryBody(entry))) s.entry = entryBody(updated);
      }
      d.entries[index] = updated;
    }
    renderEntries();
    mountProgramming();
    markDirty();
    toast(entry == null ? "Smart Rule added to the draft. Save channel to keep it." : "Smart Rule changed in the draft. Save channel to keep it.");
  }

  function renderEntries() {
    const d = current();
    const el = document.getElementById("entries");
    const blocked = document.getElementById("blocked-entry");
    blocked.hidden = true;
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
        ${e.kind === "rule" && (e.ruleError || ruleNeedsRepair(e.rule)) ? `<span class="badge flagged" data-rule-repair title="${h(e.ruleError || "Uses a retired Watched or Unwatched condition. The last resolved matches stay in use until you edit the rule and save.")}">Needs repair</span>` : ""}
        ${e.status === "missing" ? `<span class="badge missing">Missing</span>` : e.status === "empty" ? `<span class="badge flagged">Nothing playable</span>` : ""}
        ${custom ? `<button type="button" class="icon-btn" data-move="-1" aria-label="Move up" ${i === 0 ? "disabled" : ""}>↑</button>
          <button type="button" class="icon-btn" data-move="1" aria-label="Move down" ${i === d.entries.length - 1 ? "disabled" : ""}>↓</button>` : ""}
        <button type="button" class="icon-btn" data-remove aria-label="Remove">✕</button>
      </li>`).join("");
    if (!custom) el.insertAdjacentHTML?.("beforeend", `<li class="meta note">Switch the order to Custom in Playback to arrange entries by hand.</li>`);
    el.querySelectorAll("li[data-index]").forEach((li) => {
      const index = Number(li.dataset.index);
      li.querySelector("[data-remove]").addEventListener("click", () => {
        const slot = blockingSlot(d.programming, d.entries[index]);
        if (slot) {
          blocked.innerHTML = `Change the source in <a href="#programming" data-blocking-slot>${h(slot.label)}</a> before removing this entry.`;
          blocked.hidden = false;
          const link = blocked.querySelector("[data-blocking-slot]");
          link.addEventListener("click", (event) => {
            event.preventDefault();
            document.getElementById("programming").selectProgrammingSlot?.(slot);
          });
          link.focus();
          return;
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

  // MARK: Schedule Preview

  function schedulingKey({ orderMode, entries, followCollectionOrder, programming }) {
    return JSON.stringify([orderMode, entries, followCollectionOrder, programming]);
  }

  function previewBody(d, overrides = {}) {
    return { id: d.id, orderMode: d.orderMode, entries: d.entries.map(entryBody), followCollectionOrder: d.followCollectionOrder,
      programming: d.programming, date: null, ...overrides };
  }

  function previewRequest(d, date, mode) {
    const body = previewBody(d, { date: date || null });
    const saved = d.saved ? JSON.parse(d.saved) : null;
    const schedule = schedulingKey(body);
    const source = saved && schedule === schedulingKey(saved) ? "saved" : "draft";
    const fallback = d.source === "live" || !!saved?.liveCreator;
    const scope = date || mode === "timeline" ? "day" : `${source}-upcoming`;
    const key = JSON.stringify([scope, source, d.id, body.date, schedule]);
    const load = scope === "day" ? () => api.timeline(body)
      : scope === "saved-upcoming" ? () => api.upNext(d.id) : () => api.preview(body);
    return { scope, source, fallback, key, load };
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

  async function renderPreviewList(result, { day, forecast, fallback }) {
    const d = current();
    const limit = day ? 30 : 10;
    const airings = day ? result.blocks.map((b) => ({ ...b, airingKind: b.kind, kind: b.mediaKind })) : result.airings;
    const shown = airings.slice(0, limit);
    const collectionEntries = d.entries.filter((e) => COLLECTION_KINDS.includes(e.kind));
    const follow = d.followCollectionOrder && collectionEntries.length > 0;
    const collections = follow
      ? await Promise.all(collectionEntries.map(async (entry) => ({ key: entryKey(entry), info: await collectionInfo(entry) }))) : [];
    const now = Date.now();
    const time = (date) => formatTime(date, result.timeZone);
    const notes = [
      day && result.historical ? "Past date reconstructed using today's library and settings." : "",
      forecast && fallback ? "This forecast shows the library fallback. A live creator stream can take precedence." : "",
      day && (result.truncated || airings.length > limit) ? "The list shows the first 30 blocks. Open Timeline for more of the day." : "",
      collections.some((c) => c.info?.partial) ? "Collection outlines match the first 40 items of each long collection." : "",
      follow ? "Collection outlines illustrate membership. An airing may belong to more than one source."
        : collectionEntries.length ? "Collection items are mixed into the channel's order." : "",
    ].filter(Boolean);
    if (!shown.length) return `<p class="meta">Nothing to schedule. Add content that can play.</p>
      ${notes.map(note => `<p class="meta">${h(note)}</p>`).join("")}`;

    const groups = [];
    for (const airing of shown) {
      const block = follow && isProgram(airing) ? blockFor(airing, collections) : null;
      const last = groups.at(-1);
      if (block && last?.block?.key === block.key) last.airings.push(airing);
      else groups.push({ block, airings: [airing] });
    }
    const item = (a) => {
      const ends = new Date(a.end).getTime(), starts = new Date(a.start).getTime();
      const onNow = (!forecast || (a.preserved && !fallback)) && starts <= now && ends > now;
      const kind = { live: "Live stream", filler: "Break", fallback: "Fallback clip", offAir: "Off air" }[a.airingKind];
      const slotButton = a.slotID && !a.preserved
        ? `<button type="button" class="btn small" data-preview-slot="${h(a.slotID)}" data-preview-template="${h(a.templateID)}">Edit slot</button>` : "";
      return `<li class="${onNow ? "live" : ""}"><span class="time">${h(time(a.start))}–${h(time(a.end))}</span>
        <span class="t"><b>${h(a.title)}</b>${a.subtitle ? `<span class="meta">${h(a.subtitle)}</span>` : ""}
          ${kind ? `<span class="badge">${h(kind)}</span>` : ""}
          ${a.trimmed || (a.outPoint != null && !a.loop) ? '<span class="meta">Cut to fit</span>' : ""}
          ${a.loop ? '<span class="meta">Loops to fill the gap</span>' : ""}
          ${a.preserved ? '<span class="meta">Kept when saving</span>' : ""}
          ${slotButton}</span>
        <span class="meta">${onNow ? "On now" : formatRuntime((ends - starts) * 10_000)}</span></li>`;
    };
    return `<ol class="upnext-list">${groups.map(group => group.block
      ? `<li class="ch-block"><span class="ch-block-label">Collection · ${h(group.block.info.title)}</span><ol>${group.airings.map(item).join("")}</ol></li>`
      : group.airings.map(item).join("")).join("")}</ol>
      ${notes.map(note => `<p class="meta">${h(note)}</p>`).join("")}`;
  }

  function invalidateCompare(d) {
    if (state.compareKey == null || state.compareKey === schedulingKey(previewBody(d))) return;
    state.compareKey = null;
    ++state.compareRun;
    document.getElementById("order-compare-body").innerHTML = '<p class="meta">Schedule changed. Run comparison to update the results.</p>';
  }

  /// Server previews of this draft with each channel order, so the choice shows real titles.
  async function loadCompare() {
    const d = current();
    const out = document.getElementById("order-compare-body");
    if (!out || !d || d.programming.mode === "programmed") return;
    const run = ++state.compareRun;
    state.compareKey = schedulingKey(previewBody(d));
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
    if (d.saving || validation(d)) return;
    d.saving = true;
    renderStatus();
    let detail;
    try {
      detail = d.id == null ? await api.createChannel(draftBody(d)) : await api.saveChannel(d.id, draftBody(d));
    } catch (error) {
      d.saving = false;
      d.saveError = `Could not save the channel. ${error.message}`;
      if (!state.disposed && current() === d) renderStatus();
      return;
    }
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
      fresh.saveError = `The channel was saved. The logo change failed. ${logoError.message} Save again to retry.`;
    } else {
      releaseStagedLogo(d);
      toast(`Saved ${fresh.number} ${fresh.name}`);
    }
    d.saving = false;
    drafts.delete(d.id ?? "new");
    drafts.set(fresh.id, fresh);
    if (d.id == null) {
      if (!state.disposed) {
        const params = !state.channels.length && !setupDismissed() ? new URLSearchParams({ watch: "jellyfin" }) : undefined;
        navigate(["channels", String(fresh.id)], params);
      }
      return;
    }
    if (state.disposed) return;
    const data = await api.channels().catch(() => null);
    if (state.disposed) return;
    if (data) {
      state.channels = data.channels;
      state.groups = data.groups;
    } else {
      state.channels = state.channels.map((channel) => channel.id === fresh.id ? { ...channel, ...detail.channel } : channel);
    }
    renderFilter();
    renderList();
    renderEditor();
    checkFirstChannelSchedule();
    setTimeout(refreshLiveStatus, 2000);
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
      navigate(["channels"]);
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
    stopSetup?.();
    preview?.dispose();
    clearInterval(state.liveTimer);
    closeModal();
  };
}

function updateRenumberedDrafts(changes) {
  for (const { channelID, to } of changes) {
    const draft = drafts.get(channelID);
    if (!draft?.saved) continue;
    const saved = JSON.parse(draft.saved);
    if (Number(draft.number) === saved.number) draft.number = String(to);
    saved.number = to;
    draft.saved = JSON.stringify(saved);
    draft.dirty = isDirty(draft);
  }
}

function kindLabel(kind) {
  return KIND_LABELS[kind] || kind;
}
