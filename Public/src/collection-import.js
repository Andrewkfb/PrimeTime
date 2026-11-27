import { api } from "./api.js";
import { escapeHTML as h } from "./main.js";
import { closeModal, openModal } from "./picker.js";

const IMPORT_STATUS = { imported: "Imported", skipped: "Skipped", failed: "Failed" };

export function openCollectionImport(collections, { select, refresh } = {}) {
  const selected = new Set(collections.some(({ id }) => id === select) ? [select] : []);
  let closed = false;
  let submitting = false;
  const modal = openModal(`
    <div class="modal-head"><h2 id="co-import-title">Import from Jellyfin</h2><span class="spacer"></span>
      <button type="button" class="btn" id="co-import-close">Close</button></div>
    <p class="meta">Each import is an editable snapshot of the available members from your latest library sync, in Jellyfin's order. Changes to the snapshot stay in PrimeTime.</p>
    ${collections.length ? `<div class="picker-results" role="group" aria-label="Jellyfin collections">
      ${collections.map(({ id, title, count, importedCollectionID }) => `
        <label class="pick"><input type="checkbox" data-import-id="${id}" ${selected.has(id) ? "checked" : ""}>
          <span>${h(title)} <span class="meta">· ${count} ${count === 1 ? "item" : "items"}${importedCollectionID ? " · Already imported" : ""}</span></span>
        </label>`).join("")}</div>` : `<p class="empty">No Jellyfin collections have synced yet. Sync your library and try again.</p>`}
    <div class="picker-controls picker-confirm">
      <p class="meta" id="co-import-count" role="status"></p><span class="spacer"></span>
      <button type="button" class="btn primary" id="co-import-submit">Import selected</button>
    </div>
    <div id="co-import-results" aria-live="polite"></div>`, { onClose: () => {
      closed = true;
      modal.removeAttribute("aria-labelledby");
    } });
  modal.setAttribute("aria-labelledby", "co-import-title");
  const submit = modal.querySelector("#co-import-submit");
  const status = modal.querySelector("#co-import-count");
  const output = modal.querySelector("#co-import-results");
  const choices = [...modal.querySelectorAll("[data-import-id]")];
  modal.querySelector("#co-import-close").addEventListener("click", closeModal);
  choices.forEach((choice) => choice.addEventListener("change", () => {
    const id = Number(choice.dataset.importId);
    if (choice.checked) selected.add(id);
    else selected.delete(id);
    updateControls();
  }));
  submit.addEventListener("click", importSelected);
  updateControls();
  (choices[0] || modal.querySelector("#co-import-close")).focus();

  function updateControls() {
    submit.disabled = submitting || !selected.size;
    choices.forEach((choice) => { choice.disabled = submitting; });
    status.textContent = submitting ? "Importing…" : `${selected.size} selected`;
  }

  async function importSelected() {
    if (submitting || !selected.size) return;
    submitting = true;
    updateControls();
    output.innerHTML = "";
    try {
      const { results } = await api.importJellyfinCollections([...selected]);
      if (results.some((result) => result.collectionID)) refresh?.();
      if (closed) return;
      for (const { jellyfinID, status } of results) {
        if (status !== "failed") selected.delete(jellyfinID);
      }
      choices.forEach((choice) => { choice.checked = selected.has(Number(choice.dataset.importId)); });
      const titles = new Map(collections.map(({ id, title }) => [id, title]));
      output.innerHTML = `<ul>${results.map(({ jellyfinID, status, collectionID, message }) => `
        <li><b>${h(titles.get(jellyfinID))}</b> · ${h(IMPORT_STATUS[status])}
          ${message ? `<span class="meta">· ${h(message)}</span>` : ""}
          ${collectionID ? `· <a href="#/collections/${collectionID}">Open snapshot</a>` : ""}</li>`).join("")}</ul>`;
    } catch (error) {
      if (!closed) output.innerHTML = `<p class="meta">${h(error.message)}. You can retry the selected collections.</p>`;
    } finally {
      submitting = false;
      if (!closed) updateControls();
    }
  }
}
