import { api } from "./api.js";
import { escapeHTML as h } from "./main.js";
import { openModal, closeModal, KIND_LABELS } from "./picker.js";

// Creates the same Labels condition offered by the Smart Rule editor.
export function openJellyfinTagPicker(onChoose) {
  const types = ["movie", "show"];
  const selected = new Map();
  let closed = false, tagRun = 0, previewRun = 0, tagTimer, previewTimer;
  let choice = null;

  const modal = openModal(`
    <div class="modal-head"><h2>Start from a Jellyfin tag</h2><span class="spacer"></span>
      <button type="button" class="btn" id="jf-tag-cancel">Cancel</button></div>
    <p class="meta">Choose tags from your synced library. This creates an editable Labels rule whose matches update after library sync.</p>
    <input type="search" id="jf-tag-search" placeholder="Search Jellyfin tags" aria-label="Search Jellyfin tags" autocomplete="off">
    <p class="meta" id="jf-tag-status" role="status"></p>
    <button type="button" class="btn small" id="jf-tag-retry" hidden>Retry tag search</button>
    <div class="picker-results" id="jf-tag-options"></div>
    <div class="field-row">
      <label class="field"><span>Match</span><select id="jf-tag-match">
        <option value="any">Any selected tag</option><option value="all">All selected tags</option>
      </select></label>
      <button type="button" class="btn small" id="jf-tag-clear" disabled>Clear selection</button>
    </div>
    <p class="meta" id="jf-tag-selected" role="status"></p>
    <section class="rule-preview" aria-label="Matching movies and shows">
      <h3>Matching movies and shows</h3>
      <p class="meta" id="jf-tag-preview-status" role="status"></p>
      <div id="jf-tag-preview"></div>
      <button type="button" class="btn small" id="jf-tag-preview-retry" hidden>Retry preview</button>
    </section>
    <div class="picker-controls picker-confirm"><span class="spacer"></span>
      <button type="button" class="btn primary" id="jf-tag-use" disabled>Use this rule</button></div>`, {
    onClose: () => { closed = true; clearTimeout(tagTimer); clearTimeout(previewTimer); },
  });
  const search = modal.querySelector("#jf-tag-search");
  const tagStatus = modal.querySelector("#jf-tag-status");
  const retryTags = modal.querySelector("#jf-tag-retry");
  const options = modal.querySelector("#jf-tag-options");
  const match = modal.querySelector("#jf-tag-match");
  const clear = modal.querySelector("#jf-tag-clear");
  const selectedStatus = modal.querySelector("#jf-tag-selected");
  const previewStatus = modal.querySelector("#jf-tag-preview-status");
  const preview = modal.querySelector("#jf-tag-preview");
  const retryPreview = modal.querySelector("#jf-tag-preview-retry");
  const use = modal.querySelector("#jf-tag-use");

  modal.querySelector("#jf-tag-cancel").addEventListener("click", closeModal);
  search.addEventListener("input", () => loadTags(180));
  retryTags.addEventListener("click", () => loadTags());
  match.addEventListener("change", () => updatePreview());
  clear.addEventListener("click", () => {
    selected.clear();
    options.querySelectorAll("[data-pick]").forEach((input) => { input.checked = false; });
    updatePreview();
  });
  retryPreview.addEventListener("click", () => updatePreview());
  use.addEventListener("click", () => {
    if (closed || !choice) return;
    const result = choice;
    closeModal();
    onChoose(result);
  });
  search.focus();
  loadTags();
  updatePreview();

  function loadTags(delay = 0) {
    const run = ++tagRun;
    const query = search.value.trim();
    clearTimeout(tagTimer);
    options.innerHTML = "";
    retryTags.hidden = true;
    tagStatus.textContent = "Looking up synced tags…";
    if (delay) tagTimer = setTimeout(() => fetchTags(run, query), delay);
    else fetchTags(run, query);
  }

  async function fetchTags(run, query) {
    try {
      const { values } = await api.ruleSuggestions("label", query);
      if (closed || run !== tagRun) return;
      tagStatus.textContent = !values.length
        ? query ? "No tags match this search." : "No synced tags yet. Add tags in Jellyfin and sync your library."
        : values.length === 400 ? "Showing up to 400 tags. Search to narrow the list." : "";
      options.innerHTML = values.map((tag, index) => `
        <label class="pick"><input type="checkbox" data-pick="${index}" ${selected.has(tag.toLowerCase()) ? "checked" : ""}>
          <span>${h(tag)}</span></label>`).join("");
      options.querySelectorAll("[data-pick]").forEach((input) => input.addEventListener("change", () => {
        const tag = values[Number(input.dataset.pick)];
        const key = tag.toLowerCase();
        if (input.checked) selected.set(key, tag);
        else selected.delete(key);
        updatePreview();
      }));
    } catch (error) {
      if (closed || run !== tagRun) return;
      tagStatus.textContent = error.message;
      retryTags.hidden = false;
    }
  }

  function updatePreview() {
    const run = ++previewRun;
    clearTimeout(previewTimer);
    choice = null;
    clear.disabled = selected.size === 0;
    use.disabled = true;
    retryPreview.hidden = true;
    preview.innerHTML = "";
    if (!selected.size) {
      selectedStatus.textContent = "";
      previewStatus.textContent = "Select at least one tag to preview matches.";
      return;
    }
    const labels = [...selected.values()];
    selectedStatus.textContent = `${labels.length} selected · ${labels.join(", ")}`;
    previewStatus.textContent = "Checking matches…";
    const rule = { match: "all", rows: [{ field: "label", op: match.value, value: labels }] };
    previewTimer = setTimeout(() => fetchPreview(run, rule), 180);
  }

  async function fetchPreview(run, rule) {
    try {
      const result = await api.rulePreview(rule, types, 12);
      if (closed || run !== previewRun) return;
      if (result.error) throw new Error(result.error);
      const { count, byKind, items, summary } = result;
      const movies = byKind.movie || 0, shows = byKind.show || 0;
      previewStatus.textContent = count
        ? `${movies} ${movies === 1 ? "movie" : "movies"} · ${shows} ${shows === 1 ? "show" : "shows"}${count > items.length ? ` · Showing ${items.length} of ${count}` : ""}`
        : "No matches in the latest sync. This rule can match after a future sync.";
      preview.innerHTML = items.length ? `<ul>${items.map((item) =>
        `<li>${h(item.title)} <span class="meta">${h(KIND_LABELS[item.kind])}${item.playable ? "" : " · Not playable"}</span></li>`).join("")}</ul>` : "";
      choice = { rule, types, summary };
      use.disabled = false;
    } catch (error) {
      if (closed || run !== previewRun) return;
      previewStatus.textContent = error.message;
      retryPreview.hidden = false;
    }
  }
}
