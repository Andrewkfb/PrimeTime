// Settings → TV app settings: server-wide settings with an explicit save. Edits are kept as a draft that
// survives leaving Settings (like channel and collection drafts) until saved or discarded, and the page
// warns before closing while one is unsaved.
import { api } from "./api.js";
import { escapeHTML as h, toast } from "./main.js";

const TV_FIELDS = { bootToLastChannel: "bool", bannerSeconds: "number", guideWindowMinutes: "number", holdToJumpSeconds: "number",
  transition: "string", transitionClipItemID: "clip", transitionWaitForReady: "bool", transitionSound: "bool", autoPlay: "string" };

let tvDraft = null; // Edited field values not yet saved; null when nothing is unsaved.

export function hasUnsavedTVSettings() { return tvDraft !== null; }

function readControl(control, kind) {
  if (kind === "bool") return !!control.checked;
  if (kind === "number") return Number(control.value);
  if (kind === "clip") return Number(control.value) || null;
  return String(control.value);
}

const pick = (values) => Object.fromEntries(Object.keys(TV_FIELDS).map((key) => [key, values[key] ?? null]));
const sameSettings = (a, b) => Object.keys(TV_FIELDS).every((key) => (a[key] ?? null) === (b[key] ?? null));

/// Renders the panel into `el`. `onDirtyChange(dirty)` lets the page mark the section as unsaved.
export async function renderTVSettings(el, { isDisposed = () => false, onDirtyChange = () => {} } = {}) {
  let saved, clips;
  try { [saved, clips] = await Promise.all([api.appleTV(), api.transitionClips()]); }
  catch (error) { if (!isDisposed()) el.innerHTML = `<h2>TV app settings</h2><p class="meta">${h(error.message)}</p>`; return; }
  if (isDisposed()) return;
  const restored = tvDraft !== null;
  if (restored && sameSettings({ ...saved, ...tvDraft }, saved)) tvDraft = null;
  let values = { ...saved, ...(tvDraft || {}) }, saving = false, message = "";

  function render() {
    const select = (key, options) => `<select data-tv="${key}" aria-label="${h(options.label)}">${options.list.map(([v, l]) => `<option value="${h(v)}"${String(v) === String(values[key] ?? "") ? " selected" : ""}>${h(l)}</option>`).join("")}</select>`;
    const check = (key, label) => `<label><input type="checkbox" data-tv="${key}"${values[key] ? " checked" : ""}> ${h(label)}</label><span></span>`;
    el.innerHTML = `<h2>TV app settings <span class="badge scope-badge">Server-wide</span></h2>
      <p class="meta">Saved on this PrimeTime server and used by every TV app that connects to it: Apple TV, Android TV and Fire TV. They can also be changed on any TV app. Only the server address and Reduce Motion stay per device.</p>
      <div class="settings-grid">
        ${check("bootToLastChannel", "Boot into the last channel")}
        <span>Info banner hides after</span>${select("bannerSeconds", { label: "Info banner hides after", list: [[3, "3 seconds"], [5, "5 seconds"], [8, "8 seconds"]] })}
        <span>Guide window</span>${select("guideWindowMinutes", { label: "Guide window", list: [[120, "2 hours"], [150, "2½ hours"], [180, "3 hours"]] })}
        <span>Hold up or down to jump to the top or bottom</span>${select("holdToJumpSeconds", { label: "Hold to jump", list: [[2, "2 seconds"], [3, "3 seconds"], [0, "Off"]] })}
        <span>Channel-change transition</span>${select("transition", { label: "Channel-change transition", list: [["static", "Built-in static"], ["clip", "Video clip"], ["none", "None"]] })}
        <span>Transition clip (up to 3 seconds)</span>${select("transitionClipItemID", { label: "Transition clip", list: [["", "Choose a clip…"], ...clips.clips.map((c) => [c.id, c.path || c.title])] })}
        ${check("transitionWaitForReady", "Keep transition until video is ready (up to 4 seconds)")}
        ${check("transitionSound", "Play transition clip sound")}
        <span>Auto Play (on-demand)</span>${select("autoPlay", { label: "Auto Play", list: [["next", "Play next item"], ["prompt", "Prompt"], ["off", "Off"]] })}
      </div>
      <p class="meta">Choose a short playable video from your Jellyfin Videos library. Each TV app downloads and caches it.</p>
      <div class="tv-save-row">
        <button type="button" class="btn primary" data-tv-save${tvDraft && !saving ? "" : " disabled"}>${saving ? "Saving…" : "Save TV settings"}</button>
        <button type="button" class="btn" data-tv-discard${tvDraft && !saving ? "" : " hidden"}>Discard unsaved changes</button>
        <p class="tv-status${tvDraft ? " dirty" : ""}" data-tv-status role="status" aria-live="polite">${h(statusText())}</p>
      </div>`;
    for (const key of Object.keys(TV_FIELDS)) {
      const control = el.querySelector(`[data-tv="${key}"]`);
      control.addEventListener("change", () => edit(key, readControl(control, TV_FIELDS[key])));
    }
    el.querySelector("[data-tv-save]").addEventListener("click", save);
    el.querySelector("[data-tv-discard]").addEventListener("click", discard);
  }

  function statusText() {
    if (message) return message;
    if (!tvDraft) return "All changes saved.";
    return restored ? "Unsaved changes from earlier. TV apps keep the saved settings until you save." : "Unsaved changes. TV apps keep the saved settings until you save.";
  }

  // Updates the draft and only the save controls, so the edited control keeps focus.
  function edit(key, value) {
    values = { ...values, [key]: value };
    message = "";
    const wasDirty = tvDraft !== null;
    tvDraft = sameSettings(values, saved) ? null : pick(values);
    refreshControls();
    if (wasDirty !== (tvDraft !== null)) onDirtyChange(tvDraft !== null);
  }

  function refreshControls() {
    const saveButton = el.querySelector("[data-tv-save]"), discardButton = el.querySelector("[data-tv-discard]"), status = el.querySelector("[data-tv-status]");
    saveButton.disabled = !tvDraft || saving;
    saveButton.textContent = saving ? "Saving…" : "Save TV settings";
    discardButton.hidden = !tvDraft || saving;
    status.className = `tv-status${tvDraft ? " dirty" : ""}`;
    status.textContent = statusText();
  }

  async function save() {
    if (!tvDraft || saving) return;
    saving = true; message = ""; refreshControls();
    try {
      saved = await api.saveAppleTV({ ...saved, ...values });
      if (isDisposed()) { tvDraft = null; return; }
      tvDraft = null; values = { ...saved }; message = "TV settings saved.";
      toast("TV settings saved");
      onDirtyChange(false);
    } catch (error) {
      message = `Not saved: ${error.message}`;
    } finally {
      saving = false;
      if (!isDisposed()) render();
    }
  }

  function discard() {
    tvDraft = null; values = { ...saved }; message = "Unsaved changes discarded.";
    render();
    onDirtyChange(false);
  }

  render();
  onDirtyChange(tvDraft !== null);
}
