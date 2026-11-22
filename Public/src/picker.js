// The shared modal, and the content picker the channel and collection editors use.
import { api } from "./api.js";
import { escapeHTML as h } from "./main.js";

let activeModal = null;

/// Opens the shared modal with `html`; `onClose` runs when it closes (Escape, the backdrop, or closeModal()).
export function openModal(html, { wide = false, onClose = null, returnFocus = null } = {}) {
  const modal = document.getElementById("modal");
  const backdrop = document.getElementById("modal-backdrop");
  const opener = activeModal?.opener || document.activeElement;
  if (!modal.hidden) closeModal();
  modal.innerHTML = html;
  modal.classList.toggle("wide", wide);
  modal.setAttribute("tabindex", "-1");
  modal.setAttribute("aria-label", modal.querySelector("h2")?.textContent || "Dialog");
  modal.hidden = false;
  backdrop.hidden = false;
  backdrop.onclick = closeModal;
  activeModal = { opener, onClose, returnFocus };
  modal.focus();
  return modal;
}

export function closeModal() {
  const modal = document.getElementById("modal");
  if (modal.hidden) return;
  modal.hidden = true;
  document.getElementById("modal-backdrop").hidden = true;
  const state = activeModal;
  activeModal = null;
  state?.onClose?.();
  // A confirmed selection may replace its opener as part of rendering the updated draft.
  Promise.resolve().then(() => {
    if (!state || activeModal) return;
    const { opener, returnFocus } = state;
    const fallback = returnFocus?.() || (opener?.id && document.getElementById(opener.id));
    const target = opener?.isConnected && opener.getClientRects().length ? opener : fallback || document.getElementById("view");
    target?.focus({ preventScroll: true });
  });
}

function modalTabStops(modal) {
  return [...modal.querySelectorAll("a[href], button, input, select, textarea, summary, [tabindex]")].filter((el) =>
    el.tabIndex >= 0 && !el.matches(":disabled") && el.getClientRects().length);
}

document.addEventListener("keydown", (event) => {
  if (!activeModal) return;
  if (event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    closeModal();
  }
  if (event.key !== "Tab") return;
  const modal = document.getElementById("modal");
  const stops = modalTabStops(modal);
  const first = stops[0], last = stops.at(-1), focused = document.activeElement;
  if (!first || !stops.includes(focused) || (event.shiftKey ? focused === first : focused === last)) {
    event.preventDefault();
    (event.shiftKey ? last || modal : first || modal).focus();
  }
}, true);

document.addEventListener("focusin", (event) => {
  if (!activeModal) return;
  const modal = document.getElementById("modal");
  if (!modal.contains(event.target)) (modalTabStops(modal)[0] || modal).focus();
}, true);

export const KIND_LABELS = {
  movie: "Movie", series: "Show", episode: "Episode", video: "Video", videoGroup: "Video group",
  collection: "Jellyfin collection", pcollection: "Collection", rule: "Smart Rule",
};

/// Adds library content to `owner.entries` ({kind, refID, title, subtitle, imageURL, status}).
/// `tabs`: [[kind or "collections", label]]; "collections" lists PrimeTime collections, then Jellyfin ones.
export function openPicker({ title = "Add content", owner, tabs, onChange, single = false, returnFocus, suggestions = ["Thanksgiving", "Christmas", "Pilot"] }) {
  const pageSize = 60;
  const includesVideos = tabs.some(([kind]) => kind === "video");
  const selected = new Map();
  const key = ({ kind, refID }) => `${kind}:${refID}`;
  const owned = () => new Set(owner.entries.map(key));
  let tab = tabs[0][0];
  let query = "";
  let offset = 0;
  let timer;
  let generation = 0;
  let visible = [];

  const modal = openModal(`
    <div class="modal-head"><h2>${h(title)}</h2><span class="spacer"></span><button type="button" class="btn" id="picker-cancel">Cancel</button></div>
    <nav class="tabs picker-tabs" aria-label="Content types">
      ${tabs.map(([kind, label]) => `<button type="button" data-tab="${h(kind)}">${h(label)}</button>`).join("")}
    </nav>
    <input type="search" id="picker-search" placeholder="Search" aria-label="Search the library" autocomplete="off">
    <div id="picker-suggest" class="chips"></div>
    <div class="picker-controls">
      <p class="meta" id="picker-count" aria-live="polite"></p><span class="spacer"></span>
      <button type="button" class="btn small" id="picker-prev">Previous</button>
      <button type="button" class="btn small" id="picker-next">Next</button>
    </div>
    <div class="picker-results" id="picker-results"></div>
    <div class="picker-controls picker-confirm">
      ${single ? "" : `<button type="button" class="btn small" id="picker-all">Add all shown</button>
      <button type="button" class="btn small" id="picker-clear">Clear selection</button>`}
      <p class="meta" id="picker-status" aria-live="polite"></p><span class="spacer"></span>
      <button type="button" class="btn primary" id="picker-confirm">${single ? "Choose source" : "Add selected"}</button>
    </div>`, { returnFocus, onClose: () => { generation += 1; clearTimeout(timer); } });
  const search = modal.querySelector("#picker-search");
  const results = modal.querySelector("#picker-results");
  const count = modal.querySelector("#picker-count");
  const previous = modal.querySelector("#picker-prev");
  const next = modal.querySelector("#picker-next");
  const all = modal.querySelector("#picker-all");
  const clear = modal.querySelector("#picker-clear");
  const status = modal.querySelector("#picker-status");
  const confirm = modal.querySelector("#picker-confirm");
  const tabButtons = modal.querySelectorAll("[data-tab]");
  modal.querySelector("#picker-cancel").addEventListener("click", closeModal);
  tabButtons.forEach((button) => button.addEventListener("click", () => {
    if (tab === button.dataset.tab) return;
    tab = button.dataset.tab;
    offset = 0;
    renderTabs();
    load();
  }));
  search.addEventListener("input", () => {
    query = search.value.trim();
    offset = 0;
    load(200);
  });
  previous.addEventListener("click", () => { offset = Math.max(0, offset - pageSize); load(); });
  next.addEventListener("click", () => { offset += pageSize; load(); });
  all?.addEventListener("click", () => {
    const existing = owned();
    for (const item of visible) {
      if (!existing.has(key(item))) selected.set(key(item), item);
    }
    updateSelection();
  });
  clear?.addEventListener("click", () => { selected.clear(); updateSelection(); });
  confirm.addEventListener("click", () => {
    const existing = owned();
    const additions = [...selected.values()].filter((item) => !existing.has(key(item)));
    owner.entries.push(...additions.map((item) => ({ ...item, status: "ok" })));
    closeModal();
    if (additions.length) onChange();
  });
  renderTabs();
  load();
  search.focus();

  function renderTabs() {
    tabButtons.forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.tab === tab)));
    modal.querySelector("#picker-suggest").innerHTML = tab === "episode"
      ? suggestions.map((s) => `<button type="button" class="chip" data-suggest="${h(s)}">${h(s)}</button>`).join("") : "";
    modal.querySelectorAll("[data-suggest]").forEach((b) => b.addEventListener("click", () => {
      search.value = b.dataset.suggest;
      query = b.dataset.suggest;
      offset = 0;
      load();
    }));
    search.placeholder = tab === "episode" ? "Search episodes (2+ characters)" : tab === "video" ? "Search videos (2+ characters)"
      : tab === "videoGroup" ? "Search groups and individual videos" : "Search";
  }

  function updateSelection() {
    const existing = owned();
    const available = visible.some((item) => !existing.has(key(item)) && !selected.has(key(item)));
    results.querySelectorAll("[data-pick]").forEach((input) => { input.checked = selected.has(input.dataset.pick); });
    if (all) all.disabled = !available;
    if (clear) clear.disabled = selected.size === 0;
    confirm.disabled = selected.size === 0;
    status.textContent = single
      ? [...selected.values()][0]?.title || "Select one slot source."
      : `${selected.size} selected`;
  }

  function renderPage() {
    const existing = owned();
    let previousKind = null;
    results.innerHTML = visible.map((item) => {
      const firstOfKind = item.kind !== previousKind;
      previousKind = item.kind;
      let section = "";
      if (firstOfKind && tab === "collections") section = item.kind === "pcollection" ? "PrimeTime collections" : "From Jellyfin";
      if (firstOfKind && item.kind === "series") section = "Adds the whole show. New episodes join automatically.";
      if (firstOfKind && item.kind === "videoGroup") section = "Adds the whole folder. New videos join automatically.";
      const added = existing.has(key(item));
      return `${section ? `<div class="pick-section">${h(section)}</div>` : ""}
        <label class="pick">
          ${item.imageURL ? `<img src="${h(item.imageURL)}?h=120" alt="" class="thumb ${item.kind === "movie" || item.kind === "series" ? "" : "wide"}" loading="lazy" onerror="this.style.visibility='hidden'">` : `<span class="thumb placeholder"></span>`}
          <span class="t"><b>${h(item.title)}</b><span class="meta">${item.kind === "video" && tab !== "video" ? "Video · " : ""}${h(item.subtitle || "")}</span></span>
          ${added ? '<span class="meta">Added</span>' : `<input type="${single ? "radio" : "checkbox"}" name="picker-source" data-pick="${h(key(item))}" aria-label="${h(item.title)}">`}
        </label>`;
    }).join("") || '<p class="meta">No matches.</p>';
    const items = new Map(visible.map((item) => [key(item), item]));
    results.querySelectorAll("[data-pick]").forEach((input) => input.addEventListener("change", () => {
      if (single) selected.clear();
      if (input.checked) selected.set(input.dataset.pick, items.get(input.dataset.pick));
      else selected.delete(input.dataset.pick);
      updateSelection();
    }));
    results.scrollTop = 0;
    updateSelection();
  }

  function load(delay = 0) {
    const version = ++generation;
    clearTimeout(timer);
    visible = [];
    results.innerHTML = "";
    previous.disabled = true;
    next.disabled = true;
    if ((tab === "episode" || tab === "video") && query.length < 2) {
      count.textContent = `Type at least two characters${tab === "episode" ? " or try a suggestion" : ""}.`;
      updateSelection();
      return;
    }
    count.textContent = "Searching…";
    updateSelection();
    if (delay) timer = setTimeout(() => fetchPage(version), delay);
    else fetchPage(version);
  }

  async function fetchPage(version) {
    try {
      const kind = tab === "videoGroup" && !includesVideos ? "videoSources" : tab;
      const page = await api.search({ kind, q: query, offset, limit: pageSize });
      if (version !== generation) return;
      if (offset > 0 && offset >= page.total) {
        offset = Math.max(0, Math.floor((page.total - 1) / pageSize) * pageSize);
        load();
        return;
      }
      visible = page.results;
      count.textContent = page.total
        ? `Showing ${offset + 1}–${offset + visible.length} of ${page.total} · ${pageSize} per page`
        : "0 matches";
      previous.disabled = offset === 0;
      next.disabled = offset + pageSize >= page.total;
      renderPage();
    } catch (error) {
      if (version !== generation) return;
      count.textContent = error.message;
      previous.disabled = offset === 0;
    }
  }
}
