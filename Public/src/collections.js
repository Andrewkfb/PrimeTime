// Collections: PrimeTime's own (hand-picked items, live shows and folders, an optional Smart Rule, a sort and
// a playback mode) and Jellyfin's, which are read-only here. Edits stay a draft until Save; the server previews them.
import { api } from "./api.js";
import { escapeHTML as h, toast, navigate } from "./main.js";
import { openPicker, closeModal, KIND_LABELS } from "./picker.js";
import { openRuleEditor } from "./rules.js";
import { openJellyfinTagPicker } from "./jellyfin-tag.js";
import { openCollectionImport } from "./collection-import.js";
import { personalDataSource } from "./jellyfin-connect.js";
import { ruleNeedsRepair } from "./entries.js";

const SORTS = [["custom", "Custom"], ["alpha", "Alphabetical"], ["release", "Date Released"], ["added", "Date Added"], ["updated", "Date Updated"],
  ["favorited", "Date Favorited"], ["rating", "Rating"], ["duration", "Duration"]];
// Retired sorts stay readable on saved collections until someone explicitly chooses a replacement.
const RETIRED_SORTS = { watched: "Date Watched (retired)" };
const RETIRED_SORT_HELP = "Date Watched is no longer available. PrimeTime keeps this collection's last resolved order until you choose another sort and save.";
const sortLabel = (sortBy) => SORTS.find(([v]) => v === sortBy)?.[1] || RETIRED_SORTS[sortBy] || sortBy;
const SORT_HELP = {
  custom: ["Hand-added items play in the order you arrange them. Smart Rule matches follow, A to Z.", "The custom order, played back to front."],
  alpha: ["A to Z by title, ignoring “The”, “A” and “An”.", "Z to A by title."],
  release: ["Oldest to newest by original release or first air date.", "Newest to oldest by release date."],
  added: ["Most recently added to the library first.", "Earliest added first."],
  updated: ["Newest episodes and videos first.", "Oldest first."],
  favorited: ["Most recently favorited first. Items that aren't favorites go last.", "Items that aren't favorites first, then the oldest favorites."],
  rating: ["Highest rated first.", "Lowest rated first."],
  duration: ["Shortest first.", "Longest first."],
};
const FILTERS = [["all", "All"], ["movie", "Movies"], ["tv", "TV"], ["video", "Videos"], ["mixed", "Mixed"], ["smart", "Smart"], ["order", "Play in order"]];
const TYPE_LABEL = { movie: "Movies", tv: "TV", video: "Videos", mixed: "Mixed", empty: "Empty" };
const PICKER_TABS = [["movie", "Movies"], ["series", "Shows"], ["episode", "Episodes"], ["videoGroup", "Video folders"], ["video", "Videos"]];
const RULE_TYPE_LABEL = { movie: "Movies", show: "Shows", episode: "Episodes", video: "Videos" };

/// Unsaved drafts by collection ID ("new" for an unsaved new one). They survive switching collections.
const drafts = new Map();

export function hasUnsavedCollections() {
  return [...drafts.values()].some((d) => d.dirty);
}

function emptyDraft() {
  return { title: "New collection", sortName: null, entries: [], rule: null, ruleTypes: ["movie", "show"], sortBy: "custom", direction: "forward",
    playback: "browse", imageURL: null };
}

function body(draft) {
  return { ...draft, entries: draft.entries.map(({ kind, refID }) => ({ kind, refID })) };
}

function plural(n, word, many = word + "s") { return `${n} ${n === 1 ? word : many}`; }

function formatLong(seconds) {
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return minutes % 60 ? `${hours} h ${minutes % 60} min` : `${hours} h`;
}

function clock(seconds) {
  const minutes = Math.round(seconds / 60);
  return `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}`;
}

/// 16:9 art: the image if there is one, otherwise colors and an initial generated from the title.
function artHTML(title, imageURL, countText, cls = "") {
  let hash = 0;
  for (const c of title || "?") hash = (hash * 31 + c.charCodeAt(0)) >>> 0;
  const hue = hash % 360;
  const letter = (title || "?").replace(/^(the|a|an)\s+/i, "").replace(/[^A-Za-z0-9]/g, "").charAt(0).toUpperCase() || "?";
  return `<span class="co-art ${cls}" style="--hue:${hue}">
    <span class="co-letter" aria-hidden="true">${h(letter)}</span><span class="co-kicker">Collection</span>
    <span class="co-title">${h(title || "Untitled collection")}</span>${countText ? `<span class="co-count">${h(countText)}</span>` : ""}
    ${imageURL ? `<img src="${h(imageURL)}" alt="" onerror="this.remove()">` : ""}</span>`;
}

export function renderCollections(view, sub) {
  const state = {
    list: [], jellyfin: [], q: "", type: "all", confirmDelete: false, disposed: false, previewTimer: null, previewSeq: 0, dragIndex: null,
    selected: sub[0] === "new" ? "new" : sub[0] === "jellyfin" ? { jellyfin: Number(sub[1]) } : sub[0] ? Number(sub[0]) : null,
  };
  let personalData;

  view.innerHTML = `
    <div class="page-head"><h1>Collections <span class="meta" id="co-count"></span></h1><span class="spacer"></span>
      <button type="button" class="btn" id="co-import-jellyfin" disabled>Import from Jellyfin</button>
      <button type="button" class="btn primary" id="co-new">New collection</button></div>
    <div class="channels-layout co-layout">
      <aside class="channel-sidebar">
        <input type="search" id="co-search" placeholder="Search collections" aria-label="Search collections">
        <div class="segmented wrap" role="group" aria-label="Filter by type" id="co-filter"></div>
        <ul class="channel-list co-list" id="co-list"></ul>
      </aside>
      <section class="co-editor" id="co-editor"><p class="empty">Loading…</p></section>
    </div>`;
  view.querySelector("#co-new").addEventListener("click", () => navigate(["collections", "new"]));
  view.querySelector("#co-import-jellyfin").addEventListener("click", () => showImport());
  view.querySelector("#co-search").addEventListener("input", (e) => { state.q = e.target.value.trim().toLowerCase(); renderList(); });
  renderFilter();
  load();

  async function load() {
    try {
      const data = await api.collections();
      if (state.disposed) return;
      state.list = data.collections;
      state.jellyfin = data.jellyfin;
      view.querySelector("#co-import-jellyfin").disabled = false;
    } catch (error) {
      document.getElementById("co-editor").innerHTML = `<p class="empty">${h(error.message)}</p>`;
      return;
    }
    if (state.selected == null) {
      if (state.list.length) { navigate(["collections", String(state.list[0].id)]); return; }
      if (state.jellyfin.length) { navigate(["collections", "jellyfin", String(state.jellyfin[0].id)]); return; }
    }
    renderList();
    openSelected();
  }

  // MARK: List

  function renderFilter() {
    const el = document.getElementById("co-filter");
    el.innerHTML = FILTERS.map(([v, l]) => `<button type="button" data-type="${v}" aria-pressed="${state.type === v}">${l}</button>`).join("");
    el.querySelectorAll("[data-type]").forEach((b) => b.addEventListener("click", () => { state.type = b.dataset.type; renderFilter(); renderList(); }));
  }

  function passes(c) {
    if (state.q && !c.title.toLowerCase().includes(state.q) && !(c.sortName || "").toLowerCase().includes(state.q)) return false;
    if (state.type === "all") return true;
    if (state.type === "smart") return c.smart;
    if (state.type === "order") return c.playback === "order";
    return c.type === state.type;
  }

  function renderList() {
    const list = document.getElementById("co-list");
    document.getElementById("co-count").textContent = String(state.list.length + state.jellyfin.length);
    const mine = state.list.map((c) => {
      const d = drafts.get(c.id);
      return d?.dirty ? { ...c, title: d.draft.title || c.title, dirty: true } : c;
    }).filter(passes);
    const theirs = state.type === "all" || state.type === "movie"
      ? state.jellyfin.filter((c) => !state.q || c.title.toLowerCase().includes(state.q)) : [];
    const item = (c) => `<li><a href="#/collections/${c.id}" class="co-row ${c.id === state.selected ? "active" : ""}">
        ${artHTML(c.title, c.imageURL, "", "thumb-art")}<span class="co-row-text"><span class="name">${h(c.title)}${c.dirty ? ` <span class="unsaved-dot" aria-label="Unsaved changes">●</span>` : ""}</span>
        <span class="meta">${h(TYPE_LABEL[c.type])} · ${h(c.countText)}${c.smart ? " · Smart" : ""}${c.playback === "order" ? " · In order" : ""}</span></span></a></li>`;
    const newDraft = drafts.get("new");
    list.innerHTML = `<li class="co-section">PrimeTime collections <span>${mine.length}</span></li>
      ${newDraft ? `<li><a href="#/collections/new" class="co-row ${state.selected === "new" ? "active" : ""}">${artHTML(newDraft.draft.title, null, "", "thumb-art")}
        <span class="co-row-text"><span class="name">${h(newDraft.draft.title || "New collection")} <span class="unsaved-dot">●</span></span><span class="meta">Not saved yet</span></span></a></li>` : ""}
      ${mine.map(item).join("") || `<li class="meta co-empty">${state.q || state.type !== "all" ? "No PrimeTime collections match." : "None yet. Make one with New collection."}</li>`}
      <li class="co-section">From Jellyfin <span>${theirs.length}</span></li>
      ${theirs.map((c) => `<li><a href="#/collections/jellyfin/${c.id}" class="co-row ${state.selected?.jellyfin === c.id ? "active" : ""}">
        ${artHTML(c.title, null, "", "thumb-art jellyfin")}<span class="co-row-text"><span class="name">${h(c.title)}</span>
        <span class="meta">${plural(c.count, "item")} · Read-only</span></span></a></li>`).join("")
        || `<li class="meta co-empty">${state.type !== "all" && state.type !== "movie" ? "Jellyfin collections hold movies only." : "No Jellyfin collections match."}</li>`}`;
  }

  // MARK: Opening

  async function openSelected() {
    const el = document.getElementById("co-editor");
    if (state.selected == null) {
      el.innerHTML = `<div class="empty"><p>No collections yet.</p><p>Collections are shelves, play-in-order lists or rule-based sets you can put on channels.</p>
        <p><button type="button" class="btn primary" id="co-first">Make your first collection</button></p></div>`;
      el.querySelector("#co-first").addEventListener("click", () => navigate(["collections", "new"]));
      return;
    }
    if (state.selected?.jellyfin) { openJellyfin(state.selected.jellyfin); return; }
    if (state.selected === "new") {
      if (!drafts.has("new")) drafts.set("new", { id: null, draft: emptyDraft(), detail: null, saved: null, dirty: true, hasImage: false });
      renderList();
      renderEditor();
      schedulePreview(0);
      return;
    }
    if (!drafts.has(state.selected)) {
      try {
        const detail = await api.collection(state.selected);
        drafts.set(state.selected, fromDetail(detail));
      } catch (error) {
        el.innerHTML = `<p class="empty">${h(error.message)}</p>`;
        return;
      }
    }
    if (!state.disposed) renderEditor();
  }

  function fromDetail(detail) {
    const draft = { ...detail.draft, entries: detail.draft.entries.map((e) => ({ ...e })) };
    return { id: detail.id, draft, detail, saved: JSON.stringify(body(draft)), dirty: false, hasImage: detail.hasUploadedImage };
  }

  function current() { return drafts.get(state.selected); }

  function changed(rerender = true) {
    const c = current();
    c.dirty = c.id == null || JSON.stringify(body(c.draft)) !== c.saved;
    renderList();
    if (rerender) renderEditor();
    else renderHead();
    const publish = document.getElementById("co-publish");
    if (publish) publish.disabled = c.dirty || !c.draft.rule;
    schedulePreview();
  }

  function schedulePreview(delay = 300) {
    clearTimeout(state.previewTimer);
    state.previewTimer = setTimeout(async () => {
      const c = current();
      if (!c) return;
      const seq = ++state.previewSeq;
      try {
        const detail = await api.previewCollection(c.id, body(c.draft));
        if (seq !== state.previewSeq || current() !== c || state.disposed) return;
        c.detail = detail;
        renderEditor({ keepFocus: true });
      } catch (error) {
        toast(error.message);
      }
    }, delay);
  }

  // MARK: Editor

  function renderEditor({ keepFocus = false } = {}) {
    const c = current();
    const el = document.getElementById("co-editor");
    if (!c) return;
    const focusID = keepFocus ? document.activeElement?.id : null;
    const caret = keepFocus && document.activeElement?.selectionStart != null ? document.activeElement.selectionStart : null;
    const d = c.draft, det = c.detail;
    const custom = d.sortBy === "custom", canDrag = custom && d.direction === "forward";
    el.innerHTML = `
      <div class="panel co-head" id="co-head"></div>
      ${c.id ? `<section class="panel"><h2>Jellyfin publishing</h2>
        <p class="meta">Publish this saved Smart collection as a separate Jellyfin copy. Movie and show entries are supported; other entries are reported as omitted. Enabled copies refresh after library sync and collection saves. Jellyfin controls its display order.</p>
        <p id="co-publication-status" class="meta">Loading publishing status…</p>
        <button class="btn" id="co-publish" ${c.dirty || !d.rule ? "disabled" : ""}>Enable / refresh publishing</button>
        <button class="btn" id="co-stop-publish">Stop publishing</button>
        <p class="meta">Save changes before publishing. Stopping publishing or deleting this collection retains the Jellyfin copy.</p></section>` : ""}
      <div class="co-grid">
        <div class="co-main">
          <section class="panel"><div class="field-row"><h2 class="grow">Collection</h2>
            ${c.id == null && !d.rule ? '<button type="button" class="btn small" id="co-rule-tag">Start from a Jellyfin tag</button>' : ""}</div>
            <label class="field"><span>Name</span><input id="co-name" maxlength="80" value="${h(d.title)}"></label>
            <label class="field"><span>Sort Name</span><input id="co-sortname" maxlength="80" value="${h(d.sortName || "")}" placeholder="Same as the name"></label>
            <p class="meta">Only used to sort the list of collections.</p>
            <div class="field"><span>Image</span>
              <div class="co-image">${artHTML(d.title, c.hasImage ? det?.summary.imageURL : d.imageURL, det?.summary.countText || "", "preview-art")}
                <div class="co-image-controls">
                  <input id="co-imageurl" type="url" placeholder="Image URL, or leave blank for a generated image" value="${h(d.imageURL || "")}" ${c.hasImage ? "disabled" : ""}>
                  <div class="field-row">
                    ${c.id ? `<label class="btn small">Upload image<input type="file" id="co-upload" accept="image/png,image/jpeg,image/webp" hidden></label>` : `<span class="meta">Save to upload an image.</span>`}
                    ${c.hasImage ? `<button type="button" class="btn small" id="co-remove-image">Use generated image</button>` : ""}
                  </div>
                  <p class="meta">16:9 fanart, 1920 × 1080 reads best. Uploads up to 4 MB (PNG, JPEG or WebP).</p>
                </div></div></div>
          </section>
          <section class="panel" id="co-plays"></section>
        </div>
        <div class="co-side">
          <section class="panel"><h2>Sort</h2>
            <div class="field-row">
              <label class="field grow"><span>Sort by</span><select id="co-sortby">${sortOptions(c).map(([v, l]) => `<option value="${v}" ${v === d.sortBy ? "selected" : ""}>${h(l)}</option>`).join("")}</select></label>
              <div class="segmented" role="group" aria-label="Order">
                <button type="button" data-dir="forward" aria-pressed="${d.direction === "forward"}">Forward</button>
                <button type="button" data-dir="reverse" aria-pressed="${d.direction === "reverse"}">Reverse</button></div>
            </div>
            ${RETIRED_SORTS[d.sortBy] ? `<p class="badge flagged" id="co-sort-retired">${h(det?.sortError || RETIRED_SORT_HELP)}</p>`
              : `<p class="meta">${h(SORT_HELP[d.sortBy]?.[d.direction === "reverse" ? 1 : 0] || "")}</p>`}
            ${!RETIRED_SORTS[d.sortBy] && det?.sortError ? `<p class="badge flagged" id="co-sort-error">${h(det.sortError)}</p>` : ""}
            ${d.sortBy === "favorited" ? `<p class="meta" id="co-sort-account">${h(personalDataSource(null))}</p>` : ""}
          </section>
          <section class="panel"><h2>Channel order</h2>
            <div class="segmented" role="group" aria-label="Channel order">
              <button type="button" data-playback="order" aria-pressed="${d.playback === "order"}">Play in order</button>
              <button type="button" data-playback="browse" aria-pressed="${d.playback === "browse"}">Any order</button></div>
            <p class="meta">${d.playback === "order" ? "A channel created from this collection starts in this collection's order."
              : "A channel created from a sorted movie collection starts in Random order. Other collections start in their own order."}</p>
          </section>
          <section class="panel"><h2>Smart Rule ${d.rule && det ? `<span class="badge ok">${plural(det.ruleMatches, "match", "matches")}</span>` : ""}</h2>
            ${d.rule ? `<div class="co-rule"><code>${h(det?.ruleError ? d.rule.expr || summaryFromRows(d.rule) : ruleText(d, det))}</code>
                ${det?.ruleError ? `<p class="badge flagged" id="co-rule-error">${h(det.ruleError)}</p>`
                  : ruleNeedsRepair(d.rule) ? `<p class="badge flagged" id="co-rule-error">Uses a retired Watched or Unwatched condition. PrimeTime keeps the last resolved matches until you edit the rule and save.</p>` : ""}
                <p class="meta">Looks at ${d.ruleTypes.map((t) => RULE_TYPE_LABEL[t]).join(", ") || "nothing"}. ${det ? (det.items.some((i) => i.hand)
                  ? `Adds ${plural(det.ruleMatches, "more item")} to what you picked by hand.` : `Matches ${plural(det.ruleMatches, "item")}.`) : ""} Matches update after each library sync.</p>
                <div class="field-row"><button type="button" class="btn small" id="co-rule-edit">Edit rule</button><button type="button" class="btn small" id="co-rule-remove">Remove</button></div></div>`
              : `<p class="meta">Fill this collection automatically, for example every favorited comedy or every episode with “Christmas” in the title. Rule matches join anything you pick by hand.</p>
                <button type="button" class="btn small" id="co-rule-add">Add Smart Rule</button>`}
          </section>
          <section class="panel"><h2>Used by channels</h2>
            ${det?.usedBy.length ? `<p>${det.usedBy.map((u) => `<a href="#/channels/${u.id}" class="chip">${u.number} ${h(u.name)}</a>`).join(" ")}</p>`
              : `<p class="meta">Not on any channel yet. Add it from a channel's content picker, or make a channel from it here.</p>`}
            <button type="button" class="btn small" id="co-make-channel">Create channel from this collection</button>
          </section>
        </div>
        <section class="panel co-content"><div class="field-row"><h2 class="grow">Content <span class="meta">${det ? det.items.length : ""}</span></h2>
            <button type="button" class="btn primary small" id="co-add">Add content</button></div>
          <p class="meta">${custom ? (canDrag ? `Drag hand-added items to set the order, or use the arrow buttons. Whole shows and video folders stay live.${d.rule ? " Smart Rule matches follow, A to Z." : ""}`
            : "Order is Reverse, so the custom order plays back to front. Switch Order to Forward to rearrange.")
            : `Sorted by ${h(sortLabel(d.sortBy))}${d.direction === "reverse" ? ", reversed" : ""}. Switch Sort to Custom to arrange items by hand.`}</p>
          <ul class="co-tiles" id="co-tiles"></ul>
        </section>
      </div>`;
    if (c.id) {
      const out = el.querySelector("#co-publication-status");
      const show = (status) => { if (out.isConnected) out.textContent = `${status.enabled ? "Enabled. " : "Stopped. "}${status.message}${status.lastPublished ? ` Last published: ${status.lastPublished}` : ""}`; };
      let started = false;
      api.publication(c.id).then((status) => { if (!started) show(status); }).catch((error) => { if (out.isConnected) out.textContent = error.message; });
      for (const [selector, enabled] of [["#co-publish", true], ["#co-stop-publish", false]]) {
        el.querySelector(selector).addEventListener("click", async () => {
          if (enabled && (c.dirty || !c.draft.rule)) return;
          started = true;
          const buttons = el.querySelectorAll("#co-publish, #co-stop-publish");
          buttons.forEach((b) => { b.disabled = true; });
          out.textContent = enabled ? "Publishing…" : "Stopping…";
          try { show(await api.publishCollection(c.id, enabled)); }
          catch (error) { out.textContent = error.message; }
          finally { buttons.forEach((b) => { b.disabled = b.id === "co-publish" && (c.dirty || !c.draft.rule); }); }
        });
      }
    }
    const accountNote = el.querySelector("#co-sort-account");
    if (accountNote) {
      personalData ||= api.jellyfinConnection().catch(() => null);
      personalData.then((info) => { accountNote.textContent = personalDataSource(info); });
    }
    renderHead();
    renderPlays();
    renderTiles(canDrag);
    bindEditor();
    if (focusID) {
      const target = document.getElementById(focusID);
      target?.focus();
      if (caret != null && target?.setSelectionRange) target.setSelectionRange(caret, caret);
    }
  }

  /// Supported sorts, plus a retired sort while the draft or the saved collection still uses it, so the saved
  /// order is shown as is and can be restored before Save. Choosing a supported sort is the explicit repair.
  function sortOptions(c) {
    let savedSort = null;
    try { savedSort = c.saved ? JSON.parse(c.saved).sortBy : null; } catch { /* unsaved draft */ }
    const retired = [...new Set([c.draft.sortBy, savedSort])].filter((v) => RETIRED_SORTS[v]);
    return [...SORTS, ...retired.map((v) => [v, RETIRED_SORTS[v]])];
  }

  function ruleText(d, det) {
    if (d.rule.expr && d.rule.expr.trim()) return d.rule.expr.trim();
    return det?.ruleSummary || summaryFromRows(d.rule);
  }

  function summaryFromRows(rule) {
    return (rule.rows || []).map((r) => `${r.field} ${r.op} ${Array.isArray(r.value) ? r.value.join(", ") : r.value}`).join(rule.match === "any" ? " or " : " · ");
  }

  function renderHead() {
    const c = current();
    const el = document.getElementById("co-head");
    if (!c || !el) return;
    const d = c.draft, det = c.detail;
    const type = det?.summary.type || "empty";
    el.innerHTML = `<div class="co-head-row">
        ${artHTML(d.title, c.hasImage ? det?.summary.imageURL : d.imageURL, "", "head-art")}
        <div class="grow"><div class="co-kick">PrimeTime collection · ${h(TYPE_LABEL[type])}${d.playback === "order" ? " · Plays in order" : ""}</div>
          <h2 class="co-name">${h(d.title || "Untitled collection")}</h2>
          <div class="meta">${[det?.summary.countText, det?.playSeconds ? formatLong(det.playSeconds) : null,
            sortLabel(d.sortBy) + (d.direction === "reverse" ? ", reversed" : ""),
            d.rule && det ? plural(det.ruleMatches, "rule match", "rule matches") : null].filter(Boolean).map(h).join(" · ")}
            ${c.dirty ? ` <span class="badge slow">${c.id == null ? "Not saved yet" : "Unsaved changes"}</span>` : ""}</div></div>
        <div class="actions">
          ${c.dirty && c.id != null ? `<button type="button" class="btn" id="co-revert">Revert</button>` : ""}
          ${c.id != null ? `<button type="button" class="btn" id="co-duplicate">Duplicate</button><button type="button" class="btn" id="co-delete">Delete</button>`
            : `<button type="button" class="btn" id="co-discard">Discard</button>`}
          <button type="button" class="btn primary" id="co-save" ${c.dirty && d.title.trim() ? "" : "disabled"}>Save</button></div></div>
      ${state.confirmDelete && c.id != null ? `<div class="callout bad co-confirm"><span>Delete <b>${h(d.title)}</b>?
          ${det?.usedBy.length ? `It's removed from ${plural(det.usedBy.length, "channel")} (${det.usedBy.map((u) => u.number).join(", ")}). ` : ""}Library items aren't touched.</span>
          <span class="spacer"></span><button type="button" class="btn" id="co-cancel-delete">Cancel</button><button type="button" class="btn danger" id="co-confirm-delete">Delete collection</button></div>` : ""}`;
    const bind = (id, fn) => el.querySelector(id)?.addEventListener("click", fn);
    bind("#co-save", save);
    bind("#co-revert", () => { drafts.delete(c.id); openSelected(); renderList(); toast("Reverted to the saved version"); });
    bind("#co-discard", () => { drafts.delete("new"); state.selected = null; navigate(["collections"]); load(); });
    bind("#co-duplicate", duplicate);
    bind("#co-delete", () => { state.confirmDelete = true; renderHead(); el.querySelector("#co-cancel-delete")?.focus(); });
    bind("#co-cancel-delete", () => { state.confirmDelete = false; renderHead(); });
    bind("#co-confirm-delete", remove);
  }

  function renderPlays() {
    const c = current();
    const el = document.getElementById("co-plays");
    const det = c.detail;
    if (!det) { el.innerHTML = `<h2>Plays as</h2><p class="meta">Loading…</p>`; return; }
    const notes = [];
    if (det.playCount > det.plays.length) notes.push(`Showing the first ${det.plays.length} of ${plural(det.playCount, "item")}.`);
    if (det.live.length) notes.push(`${det.live.join(", ").replace(/, ([^,]*)$/, " and $1")} ${det.live.length === 1 ? "is a live entry" : "are live entries"}: new episodes and videos join automatically.`);
    if (c.draft.rule) notes.push(`${plural(det.fromRule, "item")} ${det.fromRule === 1 ? "comes" : "come"} from the Smart Rule.`);
    if (det.skipped) notes.push(`${plural(det.skipped, "item")} skipped: not playable.`);
    el.innerHTML = `<div class="field-row"><h2 class="grow">Plays as</h2><span class="meta">${plural(det.playCount, "item")} · ${formatLong(det.playSeconds)}</span></div>
      <p class="meta">The collection's own order. A channel uses it when its “Follow each collection's own order” switch is on (the default).</p>
      ${det.plays.length ? `<ol class="upnext-list">${det.plays.map((p) => `<li><span class="time">${clock(p.offset)}</span>
        <span class="t"><b>${h(p.title)}</b>${p.subtitle ? `<span class="meta">${h(p.subtitle)}</span>` : ""}</span><span class="meta">${clock(p.seconds)}</span></li>`).join("")}</ol>`
        : `<p class="empty">Nothing to play yet. Add content or a Smart Rule.</p>`}
      ${notes.length ? `<p class="meta">ⓘ ${h(notes.join(" "))}</p>` : ""}`;
  }

  function renderTiles(canDrag) {
    const c = current();
    const el = document.getElementById("co-tiles");
    const det = c.detail;
    const items = det?.items || [];
    const handIndex = (item) => c.draft.entries.findIndex((e) => e.kind === item.kind && e.refID === item.refID);
    el.innerHTML = items.map((item, i) => {
      const index = item.hand ? handIndex(item) : -1;
      const drag = canDrag && item.hand && index >= 0;
      return `<li class="co-tile ${item.status !== "ok" ? "excluded" : ""}" ${drag ? `draggable="true" data-hand="${index}"` : ""}>
        <div class="art ${item.kind === "movie" || item.kind === "series" ? "" : "wide-art"}">
          ${item.imageURL ? `<img src="${h(item.imageURL)}?h=240" alt="" loading="lazy" onerror="this.remove()">` : ""}
          <span class="type-badge">${h(KIND_LABELS[item.kind] || item.kind)}</span>
          ${!item.hand ? `<span class="rule-badge" title="Added by the Smart Rule">Rule</span>` : ""}
          ${item.hand ? `<button type="button" class="tile-remove" data-remove="${index}" aria-label="Remove ${h(item.title)}">✕</button>` : ""}</div>
        <div class="title" title="${h(item.title)}">${h(item.title)}</div>
        <div class="sub">${h(item.subtitle || "")}</div>
        ${item.live ? `<div class="sub"><span class="badge ok">Live</span> new ones join automatically</div>` : ""}
        ${item.status === "missing" ? `<span class="badge missing">Missing</span>` : item.status === "empty" ? `<span class="badge flagged">Nothing playable</span>` : ""}
        ${drag ? `<div class="tile-move"><button type="button" class="icon-btn" data-move="${index}:-1" aria-label="Move earlier" ${index === 0 ? "disabled" : ""}>←</button>
          <span class="meta">${i + 1}</span><button type="button" class="icon-btn" data-move="${index}:1" aria-label="Move later" ${index === c.draft.entries.length - 1 ? "disabled" : ""}>→</button></div>` : ""}
      </li>`;
    }).join("") + `<li><button type="button" class="add-tile" id="co-add-tile">+ Add content</button></li>`;
    el.querySelectorAll("[data-remove]").forEach((b) => b.addEventListener("click", () => {
      const [entry] = c.draft.entries.splice(Number(b.dataset.remove), 1);
      if (entry) { removeLocal(entry); changed(); toast(`Removed ${b.getAttribute("aria-label").replace(/^Remove /, "")}`); }
    }));
    el.querySelectorAll("[data-move]").forEach((b) => b.addEventListener("click", () => {
      const [from, step] = b.dataset.move.split(":").map(Number);
      move(from, from + step);
    }));
    el.querySelector("#co-add-tile").addEventListener("click", addContent);
    el.querySelectorAll("[draggable]").forEach((li) => {
      const index = Number(li.dataset.hand);
      li.addEventListener("dragstart", (e) => { state.dragIndex = index; e.dataTransfer.effectAllowed = "move"; li.classList.add("dragging"); });
      li.addEventListener("dragend", () => li.classList.remove("dragging"));
      li.addEventListener("dragover", (e) => { if (state.dragIndex != null) { e.preventDefault(); li.classList.add("drop-target"); } });
      li.addEventListener("dragleave", () => li.classList.remove("drop-target"));
      li.addEventListener("drop", (e) => { e.preventDefault(); li.classList.remove("drop-target"); move(state.dragIndex, index); state.dragIndex = null; });
    });
  }

  /// Until the preview returns, drop a removed item from the shown tiles so the grid responds at once.
  function removeLocal(entry) {
    const det = current().detail;
    if (det) det.items = det.items.filter((i) => !(i.hand && i.kind === entry.kind && i.refID === entry.refID));
  }

  function move(from, to) {
    const entries = current().draft.entries;
    if (from == null || to < 0 || to >= entries.length || from === to) return;
    const [entry] = entries.splice(from, 1);
    entries.splice(to, 0, entry);
    changed();
  }

  function bindEditor() {
    const c = current();
    const d = c.draft;
    const el = document.getElementById("co-editor");
    const on = (id, event, fn) => el.querySelector(id)?.addEventListener(event, fn);
    on("#co-name", "input", (e) => { d.title = e.target.value; changed(false); });
    on("#co-sortname", "input", (e) => { d.sortName = e.target.value || null; changed(false); });
    on("#co-imageurl", "change", (e) => { d.imageURL = e.target.value.trim() || null; changed(); });
    on("#co-sortby", "change", (e) => { d.sortBy = e.target.value; changed(); });
    el.querySelectorAll("[data-dir]").forEach((b) => b.addEventListener("click", () => { d.direction = b.dataset.dir; changed(); }));
    el.querySelectorAll("[data-playback]").forEach((b) => b.addEventListener("click", () => { d.playback = b.dataset.playback; changed(); }));
    on("#co-add", "click", addContent);
    on("#co-rule-add", "click", editRule);
    on("#co-rule-tag", "click", startFromTag);
    on("#co-rule-edit", "click", editRule);
    on("#co-rule-remove", "click", () => { d.rule = null; changed(); toast("Smart Rule removed. Save to keep the change."); });
    on("#co-make-channel", "click", makeChannel);
    on("#co-upload", "change", upload);
    on("#co-remove-image", "click", removeImage);
  }

  function addContent() {
    const c = current();
    openPicker({ title: `Add to ${c.draft.title || "collection"}`, owner: c.draft, tabs: PICKER_TABS, onChange: () => changed() });
  }

  function editRule() {
    const c = current();
    openRuleEditor({
      rule: c.draft.rule, types: c.draft.ruleTypes, title: `Smart Rule for ${c.draft.title || "this collection"}`,
      onSave: (selection) => applyRule(c, selection),
    });
  }

  function startFromTag() {
    const c = current();
    openJellyfinTagPicker((selection) => {
      if (c.id == null && !c.draft.rule) applyRule(c, selection);
    });
  }

  function applyRule(c, { rule, types }) {
    if (state.disposed || current() !== c) return;
    const added = !c.draft.rule;
    c.draft.rule = rule;
    c.draft.ruleTypes = types;
    changed();
    toast(added ? "Smart Rule added. Save to keep it." : "Smart Rule updated. Save to keep it.");
  }

  // MARK: Actions

  async function save() {
    const c = current();
    if (!c.draft.title.trim()) { toast("Give the collection a name first."); document.getElementById("co-name")?.focus(); return; }
    try {
      const detail = c.id == null ? await api.createCollection(body(c.draft)) : await api.saveCollection(c.id, body(c.draft));
      drafts.delete(c.id ?? "new");
      drafts.set(detail.id, fromDetail(detail));
      const used = detail.usedBy.length;
      toast(`Saved ${detail.draft.title}${used ? ` · ${plural(used, "channel")} updated` : ""}`);
      const data = await api.collections();
      state.list = data.collections;
      if (c.id == null) { navigate(["collections", String(detail.id)]); return; }
      renderList();
      renderEditor();
    } catch (error) {
      toast(error.message);
    }
  }

  async function duplicate() {
    const c = current();
    try {
      const detail = await api.duplicateCollection(c.id);
      toast(`Duplicated as ${detail.draft.title}${c.dirty ? " (the saved version)" : ""}`);
      state.list = (await api.collections()).collections;
      navigate(["collections", String(detail.id)]);
    } catch (error) {
      toast(error.message);
    }
  }

  async function remove() {
    const c = current();
    try {
      const result = await api.deleteCollection(c.id);
      drafts.delete(c.id);
      state.confirmDelete = false;
      toast(`Deleted ${c.draft.title}${result.channels.length ? ` · removed from ${plural(result.channels.length, "channel")}` : ""}`);
      state.selected = null;
      navigate(["collections"]);
      load();
    } catch (error) {
      toast(error.message);
    }
  }

  async function makeChannel() {
    const c = current();
    if (c.dirty) {
      await save();
      if (current()?.dirty) return;
    }
    try {
      const detail = await api.channelFromCollection(current().id, "pcollection");
      toast(`Created ${detail.channel.number} ${detail.channel.name}`);
      navigate(["channels", String(detail.channel.id)]);
    } catch (error) {
      toast(error.message);
    }
  }

  async function upload(event) {
    const file = event.target.files[0];
    if (!file) return;
    if (file.size > 4 * 1024 * 1024) { toast("That image is over 4 MB. Try a smaller JPEG."); return; }
    const c = current();
    try {
      const detail = await api.uploadCollectionImage(c.id, file);
      c.hasImage = true;
      c.detail = detail;
      renderEditor();
      renderListFromServer();
      toast("Image uploaded");
    } catch (error) {
      toast(error.message);
    }
  }

  async function removeImage() {
    const c = current();
    try {
      c.detail = await api.removeCollectionImage(c.id);
      c.hasImage = false;
      renderEditor();
      renderListFromServer();
    } catch (error) {
      toast(error.message);
    }
  }

  async function renderListFromServer() {
    try {
      state.list = (await api.collections()).collections;
      renderList();
    } catch { /* the list refreshes on the next load */ }
  }

  // MARK: Jellyfin collections

  function showImport(select) {
    openCollectionImport(state.jellyfin, { select, refresh: async () => {
      if (state.disposed) return;
      try {
        const { collections, jellyfin } = await api.collections();
        if (state.disposed) return;
        state.list = collections;
        state.jellyfin = jellyfin;
        renderList();
      } catch { /* The dialog retains the import results and links. */ }
    } });
  }

  async function openJellyfin(id) {
    const el = document.getElementById("co-editor");
    el.innerHTML = `<p class="empty">Loading…</p>`;
    let detail;
    try {
      detail = await api.jellyfinCollection(id);
    } catch (error) {
      el.innerHTML = `<p class="empty">${h(error.message)}</p>`;
      return;
    }
    if (state.disposed) return;
    el.innerHTML = `
      <div class="panel co-head"><div class="co-head-row">${artHTML(detail.title, null, "", "head-art jellyfin")}
        <div class="grow"><div class="co-kick">Jellyfin collection</div><h2 class="co-name">${h(detail.title)}</h2>
          <div class="meta">${plural(detail.items.length, "item")} · <span class="chip">Managed in Jellyfin</span></div></div>
        <div class="actions">${detail.webURL ? `<a class="btn" href="${h(detail.webURL)}" target="_blank" rel="noopener">Open in Jellyfin</a>` : ""}
          <button type="button" class="btn" id="jf-copy">Import from Jellyfin</button>
          <button type="button" class="btn primary" id="jf-channel">Create channel</button></div></div>
        <p class="meta">Read-only here. Change its items, name or artwork in Jellyfin, then sync the library. To sort it, add a Smart Rule, mix in other content or play it in order, make a PrimeTime copy.</p></div>
      <section class="panel"><h2>Used by channels</h2>${detail.usedBy.length ? `<p>${detail.usedBy.map((u) => `<a href="#/channels/${u.id}" class="chip">${u.number} ${h(u.name)}</a>`).join(" ")}</p>`
        : `<p class="meta">Not on any channel yet.</p>`}</section>
      <section class="panel"><h2>Items <span class="meta">in Jellyfin's order</span></h2><ul class="co-tiles">${detail.items.map((item) => `
        <li class="co-tile"><div class="art ${item.kind === "movie" || item.kind === "series" ? "" : "wide-art"}">${item.imageURL ? `<img src="${h(item.imageURL)}?h=240" alt="" loading="lazy" onerror="this.remove()">` : ""}
          <span class="type-badge">${h(KIND_LABELS[item.kind] || item.kind)}</span></div>
          <div class="title">${h(item.title)}</div><div class="sub">${h(item.subtitle || "")}</div></li>`).join("")}</ul></section>`;
    el.querySelector("#jf-copy").addEventListener("click", () => showImport(id));
    el.querySelector("#jf-channel").addEventListener("click", async () => {
      try {
        const channel = await api.channelFromCollection(id, "collection");
        toast(`Created ${channel.channel.number} ${channel.channel.name}`);
        navigate(["channels", String(channel.channel.id)]);
      } catch (error) {
        toast(error.message);
      }
    });
  }

  return () => {
    state.disposed = true;
    clearTimeout(state.previewTimer);
    closeModal();
  };
}
