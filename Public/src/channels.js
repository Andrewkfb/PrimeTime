import { entryBody } from "./entries.js";
// Channel list and editor: drafts with Save/Revert, content picker, drag-to-reorder, groups,
// favorites, logos and the Up next preview.
import { api } from "./api.js";
import { escapeHTML as h, toast, formatRuntime, formatTime, navigate } from "./main.js";
import { openPicker, openModal, closeModal, KIND_LABELS } from "./picker.js";
import { openRuleEditor } from "./rules.js";
import { defaultProgramming, renderProgramming } from "./programming.js";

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

/// What the server stores for an entry (rule entries carry their rule).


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
    saved: null,
  };
}

export function renderChannels(view, sub, query) {
  const state = {
    channels: [], groups: [], liveEnabled: false, filter: query.get("group") || "all", search: "",
    selected: sub[0] === "new" ? "new" : sub[0] ? Number(sub[0]) : null,
    previewTimer: null, liveTimer: null, disposed: false, confirmDelete: false, dragIndex: null, previewDate: "", previewRun: 0,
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
          liveStatus: null, hasUploadedLogo: false, logo: null, dirty: true, saved: null });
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
    d.dirty = d.id == null || JSON.stringify(draftBody(d)) !== d.saved;
    renderStatus();
    renderLiveStatus();
    renderList();
    schedulePreview();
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

  function renderEditor() {
    const d = current();
    const editor = document.getElementById("editor");
    const logo = d.logo || null;
    editor.innerHTML = `
      <div class="editor-main">
        <div class="editor-head">
          ${logo ? `<img src="${h(logo)}" alt="" class="logo-lg">` : `<div class="logo-lg placeholder">Logo</div>`}
          <div class="editor-fields">
            <div class="field-row">
              <label class="field number"><span>Number</span><input id="f-number" inputmode="numeric" maxlength="3" value="${h(d.number)}"></label>
              <label class="field grow"><span>Name</span><input id="f-name" maxlength="80" value="${h(d.name)}" placeholder="Channel name"></label>
              <button type="button" class="icon-btn star-toggle ${d.favorite ? "on" : ""}" id="f-favorite" aria-pressed="${d.favorite}" title="Favorite">${d.favorite ? "★" : "☆"}</button>
            </div>
            <div id="status" class="editor-status"></div>
          </div>
        </div>
        <div class="editor-actions">
          <button type="button" class="btn primary" id="save">Save</button>
          <button type="button" class="btn" id="revert">Revert</button>
          <span class="spacer"></span>
          ${d.id ? `<button type="button" class="btn" id="duplicate">Duplicate</button><span id="delete-area"></span>` : `<button type="button" class="btn" id="discard">Discard</button>`}
        </div>

        <section class="panel" ${state.liveEnabled || d.source === "live" ? "" : "hidden"}>
          <h2>Source</h2>
          <div class="field-row">
            <label class="field"><span>Channel source</span><select id="f-source"><option value="library" ${d.source === "library" ? "selected" : ""}>Library</option><option value="live" ${d.source === "live" ? "selected" : ""}>Live creator</option></select></label>
          </div>
          <div id="live-fields" ${d.source === "live" ? "" : "hidden"}>
            <div class="field-row">
              <label class="field grow"><span>Creator URL or @handle</span><input id="f-live-url" value="${h(d.liveURL)}" placeholder="https://www.twitch.tv/name or @youtubehandle"></label>
              <label class="field"><span>Stream quality</span><select id="f-live-quality"><option value="best" ${d.liveQuality === "best" ? "selected" : ""}>Best</option><option value="1080p" ${d.liveQuality === "1080p" ? "selected" : ""}>1080p</option><option value="720p" ${d.liveQuality === "720p" ? "selected" : ""}>720p</option></select></label>
            </div>
            <p class="meta" id="live-platform">${d.liveURL.trim() ? `Platform: ${livePlatform(d.liveURL) === "youtube" ? "YouTube" : "Twitch"}` : "Paste a creator URL to detect its platform."}</p>
            <p class="meta" id="live-status"></p>
            <p class="meta">The schedule below plays whenever this creator is offline.</p>
          </div>
        </section>

        <section class="panel">
          <h2>${d.source === "live" ? "Fallback content" : "Content"}</h2>
          <div class="field-row">
            <label class="field" id="simple-order" ${d.programming.mode === "programmed" ? "hidden" : ""}><span>Order</span><select id="f-order">${ORDER_MODES.map(([v, l]) => `<option value="${v}" ${v === d.orderMode ? "selected" : ""}>${h(l)}</option>`).join("")}</select></label>
            <p class="meta grow" id="order-help">${d.programming.mode === "programmed" ? "Slot sources come from this content. Each slot has its own order." : h(ORDER_MODES.find(([v]) => v === d.orderMode)?.[2] || "")}</p>
            <button type="button" class="btn" id="add-rule">Add Smart Rule</button>
            <button type="button" class="btn" id="add-content">Add content</button>
          </div>
          <div id="follow"></div>
          <ol class="entry-list" id="entries"></ol>
        </section>

        <div id="programming"></div>

        <section class="panel">
          <h2>Groups</h2>
          <div class="chips" id="groups"></div>
          <div class="field-row" style="margin-top:8px">
            <input id="new-group" placeholder="New group name" maxlength="40" aria-label="New group name">
            <button type="button" class="btn" id="add-group">Add group</button>
            <a href="#/settings" class="meta">Manage groups in Settings</a>
          </div>
        </section>

        <section class="panel">
          <h2>Logo</h2>
          <p class="meta">Square, 500 × 500, ideally a transparent PNG. Uploads up to 2 MB (PNG, SVG, WebP or JPEG); the Apple TV can't show SVG and uses the generated logo instead. A generated logo is used when none is set.</p>
          <div class="field-row">
            <label class="field grow"><span>Logo URL</span><input id="f-logo" value="${h(d.logoURL)}" placeholder="https://…" ${d.hasUploadedLogo ? "disabled" : ""}></label>
            ${d.id ? `<label class="btn">Upload…<input type="file" id="f-upload" accept="image/png,image/svg+xml,image/webp,image/jpeg" hidden></label>` : ""}
            ${d.hasUploadedLogo ? `<button type="button" class="btn" id="remove-logo">Remove upload</button>` : ""}
            ${d.id ? `<button type="button" class="btn" id="logo-suggest">Suggestions…</button>` : ""}
          </div>
          ${d.id ? "" : `<p class="meta">Save the channel to upload a logo file.</p>`}
        </section>
      </div>
      <aside class="upnext panel">
        <h2>Up next</h2>
        <label class="field"><span>Preview date (blank = now)</span><input type="date" id="preview-date" value="${h(state.previewDate)}"></label>
        <div id="upnext"><p class="meta">Loading…</p></div>
        <p class="meta">Saving rebuilds after the current program and its filler break. What's on now keeps playing.</p>
      </aside>`;

    const bind = (id, event, fn) => editor.querySelector(id)?.addEventListener(event, fn);
    bind("#f-name", "input", (e) => { d.name = e.target.value; markDirty(); });
    bind("#f-number", "input", (e) => { d.number = e.target.value.replace(/\D/g, ""); e.target.value = d.number; markDirty(); });
    bind("#f-favorite", "click", (e) => {
      d.favorite = !d.favorite;
      e.currentTarget.textContent = d.favorite ? "★" : "☆";
      e.currentTarget.classList.toggle("on", d.favorite);
      e.currentTarget.setAttribute("aria-pressed", String(d.favorite));
      markDirty();
    });
    bind("#f-order", "change", (e) => {
      d.orderMode = e.target.value;
      editor.querySelector("#order-help").textContent = ORDER_MODES.find(([v]) => v === d.orderMode)?.[2] || "";
      renderEntries();
      markDirty();
    });
    bind("#f-logo", "input", (e) => { d.logoURL = e.target.value.trim(); markDirty(); });
    bind("#f-source", "change", (e) => { d.source = e.target.value; d.liveStatus = null; renderEditor(); markDirty(); });
    bind("#f-live-url", "input", (e) => {
      d.liveURL = e.target.value; d.liveStatus = null;
      editor.querySelector("#live-platform").textContent = d.liveURL.trim()
        ? `Platform: ${livePlatform(d.liveURL) === "youtube" ? "YouTube" : "Twitch"}` : "Paste a creator URL to detect its platform.";
      markDirty();
    });
    bind("#f-live-quality", "change", (e) => { d.liveQuality = e.target.value; markDirty(); });
    bind("#f-upload", "change", uploadLogo);
    bind("#remove-logo", "click", removeLogo);
    bind("#save", "click", save);
    bind("#revert", "click", revert);
    bind("#discard", "click", () => { drafts.delete("new"); navigate(["channels"]); state.selected = null; load(); });
    bind("#duplicate", "click", duplicate);
    bind("#add-content", "click", () => openPicker({ title: `Add to ${d.name || "channel"}`, owner: d, tabs: PICKER_TABS,
      onChange: () => { renderEntries(); mountProgramming(); markDirty(); } }));
    bind("#add-rule", "click", () => editRule(null));
    bind("#logo-suggest", "click", suggestLogos);
    bind("#add-group", "click", addGroup);
    bind("#new-group", "keydown", (e) => { if (e.key === "Enter") addGroup(); });
    bind("#preview-date", "input", (e) => { state.previewDate = e.target.value; loadUpNext(); });
    renderDelete();
    renderGroups();
    renderEntries();
    renderStatus();
    renderLiveStatus();
    clearInterval(state.liveTimer);
    if (d.id && d.source === "live") state.liveTimer = setInterval(refreshLiveStatus, 30_000);
    mountProgramming();
    loadUpNext();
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
      document.getElementById("order-help").textContent = d.programming.mode === "programmed" ? "Slot sources come from this content. Each slot has its own order." : ORDER_MODES.find(([v]) => v === d.orderMode)?.[2] || "";
      renderEntries();
    };
    renderProgramming(document.getElementById("programming"), d, markDirty, refreshContent, (date) => {
      state.previewDate = date;
      document.getElementById("preview-date").value = date;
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
      : d.dirty ? `<span class="badge slow">Unsaved changes</span>` : `<span class="meta">All changes saved</span>`;
    document.getElementById("save").disabled = !!problem || !d.dirty;
    document.getElementById("revert").disabled = !d.dirty || d.id == null;
  }

  function renderDelete() {
    const el = document.getElementById("delete-area");
    if (!el) return;
    const d = current();
    el.innerHTML = state.confirmDelete
      ? `<span class="confirm">Delete ${h(d.name)}? <button type="button" class="btn danger" id="confirm-delete">Delete</button>
         <button type="button" class="btn" id="cancel-delete">Cancel</button></span>`
      : `<button type="button" class="btn" id="delete">Delete</button>`;
    el.querySelector("#delete")?.addEventListener("click", () => { state.confirmDelete = true; renderDelete(); });
    el.querySelector("#cancel-delete")?.addEventListener("click", () => { state.confirmDelete = false; renderDelete(); });
    el.querySelector("#confirm-delete")?.addEventListener("click", remove);
  }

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
    } catch (error) {
      toast(error.message);
    }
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
      title: `Smart Rule for ${d.name || "this channel"}`,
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
        toast(index == null ? "Smart Rule added. Save the channel to keep it." : "Smart Rule updated. Save the channel to keep it.");
      },
    });
  }

  function renderEntries() {
    const d = current();
    const el = document.getElementById("entries");
    const custom = d.orderMode === "custom" || d.programming.mode === "programmed";
    renderFollow();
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
    if (!custom) el.insertAdjacentHTML("beforeend", `<li class="meta note">Switch the order to Custom to arrange entries by hand.</li>`);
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

  // MARK: Up next

  function schedulePreview() {
    clearTimeout(state.previewTimer);
    state.previewTimer = setTimeout(loadUpNext, 300);
  }

  async function loadUpNext() {
    const d = current();
    const el = document.getElementById("upnext");
    if (!el || !d) return;
    const run = ++state.previewRun;
    try {
      const result = d.dirty || d.id == null || state.previewDate
        ? await api.preview({ id: d.id, orderMode: d.orderMode, entries: d.entries.map(entryBody), followCollectionOrder: d.followCollectionOrder, programming: d.programming, date: state.previewDate || null })
        : await api.upNext(d.id);
      if (state.disposed || current() !== d || run !== state.previewRun) return;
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

  // MARK: Actions

  async function save() {
    const d = current();
    if (validation(d)) return;
    const button = document.getElementById("save");
    button.disabled = true;
    try {
      const detail = d.id == null ? await api.createChannel(draftBody(d)) : await api.saveChannel(d.id, draftBody(d));
      const fresh = fromDetail(detail);
      fresh.saved = JSON.stringify(draftBody(fresh));
      drafts.delete(d.id ?? "new");
      drafts.set(fresh.id, fresh);
      toast(`Saved ${fresh.number} ${fresh.name}`);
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
    drafts.delete(d.id);
    openSelected().then(renderList);
  }

  async function duplicate() {
    const d = current();
    if (d.dirty && !confirm("Duplicate the saved channel? Unsaved changes aren't copied.")) return;
    try {
      const detail = await api.duplicateChannel(d.id);
      toast(`Created ${detail.channel.number} ${detail.channel.name}`);
      const data = await api.channels();
      state.channels = data.channels;
      navigate(["channels", String(detail.channel.id)]);
    } catch (error) {
      toast(error.message);
    }
  }

  async function remove() {
    const d = current();
    try {
      await api.deleteChannel(d.id);
      drafts.delete(d.id);
      toast(`Deleted ${d.name}`);
      state.selected = null;
      navigate(["channels"]);
      load();
    } catch (error) {
      toast(error.message);
    }
  }

  async function uploadLogo(event) {
    const file = event.target.files[0];
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) { toast("Logos can be up to 2 MB."); return; }
    try {
      const summary = await api.uploadLogo(current().id, file);
      const d = current();
      d.hasUploadedLogo = true;
      d.logo = summary.logoURL;
      updateChannel(summary);
      renderEditor();
    } catch (error) {
      toast(error.message);
    }
  }

  async function removeLogo() {
    try {
      const summary = await api.removeLogo(current().id);
      const d = current();
      d.hasUploadedLogo = false;
      d.logo = summary.logoURL;
      updateChannel(summary);
      renderEditor();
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
        out.innerHTML = `<p class="meta">fanart.tv has no logos for this channel's movies and shows. Save the channel first if you just added content.</p>`;
        return;
      }
      out.innerHTML = `<p class="meta">Logos for what the channel plays. They're wide, so they sit inside the square with space around them.</p>
        <div class="logo-grid">${result.logos.map((l, i) => `<button type="button" class="logo-pick" data-logo="${i}" title="${h(l.source)}">
          <img src="${h(l.url)}" alt="" loading="lazy"><span class="meta">${h(l.source)}</span></button>`).join("")}</div>`;
      out.querySelectorAll("[data-logo]").forEach((b) => b.addEventListener("click", () => {
        const logo = result.logos[Number(b.dataset.logo)];
        if (current() !== d) return;
        d.logoURL = logo.url;
        closeModal();
        renderEditor();
        markDirty();
        toast("Logo URL set. Save the channel to use it.");
      }));
    } catch (error) {
      modal.querySelector("#logo-results").innerHTML = `<p class="meta">${h(error.message)}</p>`;
    }
  }

  function updateChannel(summary) {
    state.channels = state.channels.map((c) => (c.id === summary.id ? summary : c));
    renderList();
  }

  return () => {
    state.disposed = true;
    clearTimeout(state.previewTimer);
    clearInterval(state.liveTimer);
    closeModal();
  };
}

function kindLabel(kind) {
  return KIND_LABELS[kind] || kind;
}

