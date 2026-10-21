// Channel list and editor: drafts with Save/Revert, content picker, drag-to-reorder, groups,
// favorites, logos and the Up next preview.
import { api } from "./api.js";
import { escapeHTML as h, toast, formatRuntime, formatTime, navigate } from "./main.js";

const ORDER_MODES = [
  ["custom", "Custom", "Plays your entries in the order you arrange them."],
  ["random", "Random", "Shuffles everything, reshuffled every night."],
  ["releaseDate", "Release Date", "Oldest release first."],
  ["show", "Show", "All episodes of a show before cycling to the next show."],
  ["season", "Season", "A full season of a show, then a season of the next show."],
  ["seasonEpisode", "Season/Episode", "Episodes in season and episode order, taking turns between shows."],
  ["miniMarathon", "Mini Marathon", "Blocks of three episodes per show, taking turns."],
];
const PICKER_TABS = [
  ["movie", "Movies"], ["series", "Shows"], ["episode", "Episodes"], ["videoGroup", "Video groups"], ["collection", "Collections"],
];
const EPISODE_SUGGESTIONS = ["Thanksgiving", "Christmas", "Pilot"];

/// Unsaved drafts by channel ID ("new" for an unsaved new channel). They survive switching channels.
const drafts = new Map();

export function hasUnsavedChannels() {
  return [...drafts.values()].some((d) => d.dirty);
}

function draftBody(d) {
  return {
    name: d.name, number: d.number === "" ? null : Number(d.number), logoURL: d.logoURL || null, favorite: d.favorite,
    orderMode: d.orderMode, groupIDs: d.groupIDs, entries: d.entries.map(({ kind, refID }) => ({ kind, refID })),
  };
}

function fromDetail(detail) {
  const c = detail.channel;
  return {
    id: c.id, name: c.name, number: String(c.number), logoURL: detail.customLogoURL || "", favorite: c.favorite,
    orderMode: c.orderMode, groupIDs: [...c.groupIDs], entries: detail.entries.map((e) => ({ ...e })),
    hasUploadedLogo: detail.hasUploadedLogo, logo: c.logoURL, randomSeed: detail.randomSeed, dirty: false,
    saved: null,
  };
}

export function renderChannels(view, sub, query) {
  const state = {
    channels: [], groups: [], filter: query.get("group") || "all", search: "",
    selected: sub[0] === "new" ? "new" : sub[0] ? Number(sub[0]) : null,
    previewTimer: null, disposed: false, confirmDelete: false, dragIndex: null,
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
      const data = await api.channels();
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
          entries: [], hasUploadedLogo: false, logo: null, dirty: true, saved: null });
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
    renderList();
    schedulePreview();
  }

  function validation(d) {
    if (!d.name.trim()) return "Give the channel a name.";
    const number = Number(d.number);
    if (!Number.isInteger(number) || number < 1 || number > 999) return "Channel numbers run from 1 to 999.";
    const clash = state.channels.find((c) => c.number === number && c.id !== d.id);
    if (clash) return `Channel ${number} is already ${clash.name}.`;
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

        <section class="panel">
          <h2>Content</h2>
          <div class="field-row">
            <label class="field"><span>Order</span><select id="f-order">${ORDER_MODES.map(([v, l]) => `<option value="${v}" ${v === d.orderMode ? "selected" : ""}>${h(l)}</option>`).join("")}</select></label>
            <p class="meta grow" id="order-help">${h(ORDER_MODES.find(([v]) => v === d.orderMode)?.[2] || "")}</p>
            <button type="button" class="btn" id="add-content">Add content</button>
          </div>
          <ol class="entry-list" id="entries"></ol>
        </section>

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
          </div>
          ${d.id ? "" : `<p class="meta">Save the channel to upload a logo file.</p>`}
        </section>
      </div>
      <aside class="upnext panel">
        <h2>Up next</h2>
        <div id="upnext"><p class="meta">Loading…</p></div>
        <p class="meta">Saving rebuilds the schedule from the end of the current program, so what's on now keeps playing.</p>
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
    bind("#f-upload", "change", uploadLogo);
    bind("#remove-logo", "click", removeLogo);
    bind("#save", "click", save);
    bind("#revert", "click", revert);
    bind("#discard", "click", () => { drafts.delete("new"); navigate(["channels"]); state.selected = null; load(); });
    bind("#duplicate", "click", duplicate);
    bind("#add-content", "click", () => openPicker(d, () => { renderEntries(); markDirty(); }));
    bind("#add-group", "click", addGroup);
    bind("#new-group", "keydown", (e) => { if (e.key === "Enter") addGroup(); });
    renderDelete();
    renderGroups();
    renderEntries();
    renderStatus();
    loadUpNext();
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

  function renderEntries() {
    const d = current();
    const el = document.getElementById("entries");
    const custom = d.orderMode === "custom";
    if (!d.entries.length) {
      el.innerHTML = `<li class="empty">No content yet. Add movies, shows, episodes, video groups or collections.</li>`;
      return;
    }
    el.innerHTML = d.entries.map((e, i) => `
      <li draggable="${custom}" data-index="${i}" class="${custom ? "draggable" : ""}">
        ${custom ? `<span class="grip" aria-hidden="true">⋮⋮</span>` : ""}
        ${e.imageURL ? `<img src="${h(e.imageURL)}?h=120" alt="" class="thumb ${e.kind === "videoGroup" || e.kind === "video" || e.kind === "episode" ? "wide" : ""}" loading="lazy">` : `<span class="thumb placeholder"></span>`}
        <span class="t"><b>${h(e.title)}</b><span class="meta">${h(kindLabel(e.kind))}${e.subtitle ? " · " + h(e.subtitle) : ""}</span></span>
        ${e.status === "missing" ? `<span class="badge missing">Missing</span>` : e.status === "empty" ? `<span class="badge flagged">Nothing playable</span>` : ""}
        ${custom ? `<button type="button" class="icon-btn" data-move="-1" aria-label="Move up" ${i === 0 ? "disabled" : ""}>↑</button>
          <button type="button" class="icon-btn" data-move="1" aria-label="Move down" ${i === d.entries.length - 1 ? "disabled" : ""}>↓</button>` : ""}
        <button type="button" class="icon-btn" data-remove aria-label="Remove">✕</button>
      </li>`).join("");
    if (!custom) el.insertAdjacentHTML("beforeend", `<li class="meta note">Switch the order to Custom to arrange entries by hand.</li>`);
    el.querySelectorAll("li[data-index]").forEach((li) => {
      const index = Number(li.dataset.index);
      li.querySelector("[data-remove]").addEventListener("click", () => { d.entries.splice(index, 1); renderEntries(); markDirty(); });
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
    try {
      const result = d.dirty || d.id == null
        ? await api.preview({ id: d.id, orderMode: d.orderMode, entries: d.entries.map(({ kind, refID }) => ({ kind, refID })) })
        : await api.upNext(d.id);
      if (state.disposed || current() !== d) return;
      const now = Date.now();
      el.innerHTML = `${d.dirty ? `<p class="badge slow">Preview of unsaved changes</p>` : ""}
        ${result.randomSeed ? `<p class="meta">Today's shuffle seed <code>${h(result.randomSeed)}</code></p>` : ""}
        ${result.airings.length ? `<ol class="upnext-list">${result.airings.map((a) => {
          const live = new Date(a.start).getTime() <= now && new Date(a.end).getTime() > now;
          return `<li class="${live ? "live" : ""}"><span class="time">${live ? "Now" : formatTime(a.start)}</span>
            <span class="t"><b>${h(a.title)}</b>${a.subtitle ? `<span class="meta">${h(a.subtitle)}</span>` : ""}</span>
            <span class="meta">${formatRuntime((new Date(a.end) - new Date(a.start)) * 10_000)}</span></li>`;
        }).join("")}</ol>` : `<p class="meta">Nothing to schedule. Add content that can play.</p>`}`;
    } catch (error) {
      el.innerHTML = `<p class="meta">${h(error.message)}</p>`;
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

  function updateChannel(summary) {
    state.channels = state.channels.map((c) => (c.id === summary.id ? summary : c));
    renderList();
  }

  return () => {
    state.disposed = true;
    clearTimeout(state.previewTimer);
    closeModal();
  };
}

function kindLabel(kind) {
  return { movie: "Movie", series: "Show", episode: "Episode", video: "Video", videoGroup: "Video group", collection: "Collection" }[kind] || kind;
}

// MARK: Content picker

function closeModal() {
  document.getElementById("modal").hidden = true;
  document.getElementById("modal-backdrop").hidden = true;
}

function openPicker(draft, onChange) {
  const modal = document.getElementById("modal");
  const backdrop = document.getElementById("modal-backdrop");
  let tab = "movie";
  let query = "";
  let timer = null;
  const key = (kind, id) => `${kind}:${id}`;
  const added = () => new Set(draft.entries.map((e) => key(e.kind, e.refID)));

  modal.hidden = false;
  backdrop.hidden = false;
  backdrop.onclick = done;
  modal.innerHTML = `
    <div class="modal-head"><h2>Add content</h2><span class="spacer"></span><button type="button" class="btn primary" id="picker-done">Done</button></div>
    <nav class="tabs" id="picker-tabs"></nav>
    <input type="search" id="picker-search" placeholder="Search" aria-label="Search the library">
    <div id="picker-suggest" class="chips"></div>
    <div id="picker-results" class="picker-results"></div>`;
  modal.querySelector("#picker-done").addEventListener("click", done);
  const search = modal.querySelector("#picker-search");
  search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { query = search.value.trim(); load(); }, 200); });
  modal.addEventListener("keydown", onKey);
  renderTabs();
  load();
  search.focus();

  function onKey(event) { if (event.key === "Escape") { event.stopPropagation(); done(); } }

  function done() {
    modal.removeEventListener("keydown", onKey);
    closeModal();
  }

  function renderTabs() {
    modal.querySelector("#picker-tabs").innerHTML = PICKER_TABS.map(([k, l]) =>
      `<a href="javascript:void 0" data-tab="${k}" class="${k === tab ? "active" : ""}">${h(l)}</a>`).join("");
    modal.querySelectorAll("[data-tab]").forEach((a) => a.addEventListener("click", () => { tab = a.dataset.tab; renderTabs(); load(); }));
    modal.querySelector("#picker-suggest").innerHTML = tab === "episode"
      ? EPISODE_SUGGESTIONS.map((s) => `<button type="button" class="chip" data-suggest="${s}">${s}</button>`).join("") : "";
    modal.querySelectorAll("[data-suggest]").forEach((b) => b.addEventListener("click", () => {
      search.value = b.dataset.suggest;
      query = b.dataset.suggest;
      load();
    }));
    search.placeholder = tab === "episode" ? "Search episodes (2+ characters)" : tab === "videoGroup" ? "Search groups and individual videos" : "Search";
  }

  async function load() {
    const out = modal.querySelector("#picker-results");
    if (tab === "episode" && query.length < 2) {
      out.innerHTML = `<p class="meta">Type at least two characters, or try a suggestion.</p>`;
      return;
    }
    try {
      let results = (await api.search({ kind: tab, q: query })).results;
      // Individual videos are found by search alongside their groups.
      if (tab === "videoGroup" && query.length >= 2) results = results.concat((await api.search({ kind: "video", q: query })).results);
      const have = added();
      out.innerHTML = results.length ? results.map((r) => `
        <div class="pick">
          ${r.imageURL ? `<img src="${h(r.imageURL)}?h=120" alt="" class="thumb ${r.kind === "movie" || r.kind === "series" ? "" : "wide"}" loading="lazy">` : `<span class="thumb placeholder"></span>`}
          <span class="t"><b>${h(r.title)}</b><span class="meta">${r.kind === "video" ? "Video · " : ""}${h(r.subtitle || "")}</span></span>
          <button type="button" class="btn small" data-add="${r.kind}:${r.refID}" ${have.has(key(r.kind, r.refID)) ? "disabled" : ""}>${have.has(key(r.kind, r.refID)) ? "Added" : "Add"}</button>
        </div>`).join("") : `<p class="meta">Nothing found.</p>`;
      out.querySelectorAll("[data-add]").forEach((button) => button.addEventListener("click", () => {
        const [kind, refID] = button.dataset.add.split(":");
        const result = results.find((r) => r.kind === kind && r.refID === Number(refID));
        draft.entries.push({ kind, refID: Number(refID), title: result.title, subtitle: result.subtitle, imageURL: result.imageURL, status: "ok" });
        button.disabled = true;
        button.textContent = "Added";
        onChange();
      }));
    } catch (error) {
      out.innerHTML = `<p class="meta">${h(error.message)}</p>`;
    }
  }
}
