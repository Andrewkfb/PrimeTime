// The shared modal, and the content picker the channel and collection editors use.
import { api } from "./api.js";
import { escapeHTML as h } from "./main.js";

let onCloseModal = null;

/// Opens the shared modal with `html`; `onClose` runs when it closes (Escape, the backdrop, or closeModal()).
export function openModal(html, { wide = false, onClose = null } = {}) {
  const modal = document.getElementById("modal");
  const backdrop = document.getElementById("modal-backdrop");
  if (!modal.hidden) closeModal();
  modal.innerHTML = html;
  modal.classList.toggle("wide", wide);
  modal.hidden = false;
  backdrop.hidden = false;
  backdrop.onclick = closeModal;
  onCloseModal = onClose;
  return modal;
}

export function closeModal() {
  const modal = document.getElementById("modal");
  if (modal.hidden) return;
  modal.hidden = true;
  document.getElementById("modal-backdrop").hidden = true;
  const callback = onCloseModal;
  onCloseModal = null;
  callback?.();
}

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !document.getElementById("modal").hidden) {
    event.stopPropagation();
    closeModal();
  }
}, true);

export const KIND_LABELS = {
  movie: "Movie", series: "Show", episode: "Episode", video: "Video", videoGroup: "Video group",
  collection: "Jellyfin collection", pcollection: "Collection", rule: "Smart Rule",
};

/// Adds library content to `owner.entries` ({kind, refID, title, subtitle, imageURL, status}).
/// `tabs`: [[kind or "collections", label]]; "collections" lists PrimeTime collections, then Jellyfin ones.
export function openPicker({ title = "Add content", owner, tabs, onChange, suggestions = ["Thanksgiving", "Christmas", "Pilot"] }) {
  let tab = tabs[0][0];
  let query = "";
  let timer = null;
  let added = 0;
  const key = (kind, id) => `${kind}:${id}`;
  const have = () => new Set(owner.entries.map((e) => key(e.kind, e.refID)));

  const modal = openModal(`
    <div class="modal-head"><h2>${h(title)}</h2><span class="spacer"></span><button type="button" class="btn primary" id="picker-done">Done</button></div>
    <nav class="tabs" id="picker-tabs"></nav>
    <input type="search" id="picker-search" placeholder="Search" aria-label="Search the library">
    <div id="picker-suggest" class="chips"></div>
    <div id="picker-results" class="picker-results"></div>
    <p class="meta" id="picker-status">Click Add to put an item here.</p>`);
  modal.querySelector("#picker-done").addEventListener("click", closeModal);
  const search = modal.querySelector("#picker-search");
  search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { query = search.value.trim(); load(); }, 200); });
  renderTabs();
  load();
  search.focus();

  function renderTabs() {
    modal.querySelector("#picker-tabs").innerHTML = tabs.map(([k, l]) =>
      `<a href="javascript:void 0" data-tab="${k}" class="${k === tab ? "active" : ""}">${h(l)}</a>`).join("");
    modal.querySelectorAll("[data-tab]").forEach((a) => a.addEventListener("click", () => { tab = a.dataset.tab; renderTabs(); load(); }));
    modal.querySelector("#picker-suggest").innerHTML = tab === "episode"
      ? suggestions.map((s) => `<button type="button" class="chip" data-suggest="${h(s)}">${h(s)}</button>`).join("") : "";
    modal.querySelectorAll("[data-suggest]").forEach((b) => b.addEventListener("click", () => {
      search.value = b.dataset.suggest;
      query = b.dataset.suggest;
      load();
    }));
    search.placeholder = tab === "episode" ? "Search episodes (2+ characters)" : tab === "video" ? "Search videos (2+ characters)"
      : tab === "videoGroup" ? "Search groups and individual videos" : "Search";
  }

  async function results() {
    if (tab === "collections") {
      const [mine, theirs] = await Promise.all([api.search({ kind: "pcollection", q: query }), api.search({ kind: "collection", q: query })]);
      return [{ section: "PrimeTime collections" }, ...mine.results, { section: "From Jellyfin" }, ...theirs.results];
    }
    let list = (await api.search({ kind: tab, q: query })).results;
    // Individual videos are found by search alongside their groups (the channel picker has no Videos tab).
    if (tab === "videoGroup" && query.length >= 2 && !tabs.some(([k]) => k === "video")) {
      list = list.concat((await api.search({ kind: "video", q: query })).results);
    }
    if (tab === "series" || tab === "videoGroup") list.unshift({ section: `Adds the whole ${tab === "series" ? "show" : "folder"}; new ${tab === "series" ? "episodes" : "videos"} join automatically` });
    return list;
  }

  async function load() {
    const out = modal.querySelector("#picker-results");
    if ((tab === "episode" || tab === "video") && query.length < 2) {
      out.innerHTML = `<p class="meta">Type at least two characters${tab === "episode" ? ", or try a suggestion" : ""}.</p>`;
      return;
    }
    try {
      const list = await results();
      const owned = have();
      const items = list.filter((r) => !r.section);
      out.innerHTML = items.length ? list.map((r) => r.section ? `<div class="pick-section">${h(r.section)}</div>` : `
        <div class="pick">
          ${r.imageURL ? `<img src="${h(r.imageURL)}?h=120" alt="" class="thumb ${r.kind === "movie" || r.kind === "series" ? "" : "wide"}" loading="lazy" onerror="this.style.visibility='hidden'">` : `<span class="thumb placeholder"></span>`}
          <span class="t"><b>${h(r.title)}</b><span class="meta">${r.kind === "video" && tab !== "video" ? "Video · " : ""}${h(r.subtitle || "")}</span></span>
          <button type="button" class="btn small" data-add="${r.kind}:${r.refID}" ${owned.has(key(r.kind, r.refID)) ? "disabled" : ""}>${owned.has(key(r.kind, r.refID)) ? "Added" : "Add"}</button>
        </div>`).join("") : `<p class="meta">Nothing found.</p>`;
      out.querySelectorAll("[data-add]").forEach((button) => button.addEventListener("click", () => {
        const [kind, refID] = button.dataset.add.split(":");
        const result = items.find((r) => r.kind === kind && r.refID === Number(refID));
        owner.entries.push({ kind, refID: Number(refID), title: result.title, subtitle: result.subtitle, imageURL: result.imageURL, status: "ok" });
        button.disabled = true;
        button.textContent = "Added";
        added += 1;
        modal.querySelector("#picker-status").textContent = `Added ${added} ${added === 1 ? "item" : "items"}. Save to keep ${added === 1 ? "it" : "them"}.`;
        onChange();
      }));
    } catch (error) {
      out.innerHTML = `<p class="meta">${h(error.message)}</p>`;
    }
  }
}
