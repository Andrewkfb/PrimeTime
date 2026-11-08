import { api } from "./api.js";
import { escapeHTML as h, toast } from "./main.js";
import { openPicker } from "./picker.js";

export const defaultProgramming = () => ({ mode: "simple", randomStart: false, keepPartsTogether: true, shuffleSlots: false, templates: [], overrides: [],
  filler: { folder: null, amount: "clips", clips: 1, minutes: 2, placement: "after", order: "shuffle", padding: "off", trim: true, fallbackItemID: null } });
// getRandomValues also works on the plain-HTTP LAN admin page.
const newID = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
const newSlot = () => ({ id: newID(), entry: null, season: null, order: "custom", startMinute: null, skipIfLate: false,
  amount: "untilNext", count: 1, minutes: 60, tail: "next", trim: false, discardAttempts: 0, rotation: "mix", guide: "each", title: "", filler: "channel", fillerFolder: null });
const matches = [["everyDay", "Every day"], ["weekdays", "Weekdays"], ["weekends", "Weekends"], ["chosen", "Chosen days"], ["yearly", "Yearly date range"]];
const orders = [["inOrder", "In order · release date"], ["seasonEpisode", "Season / episode"], ["shuffle", "Shuffle · no repeats"], ["random", "Random · repeats allowed"], ["shuffleShows", "Shuffle shows · episodes stay in order"], ["custom", "Custom · source order"], ["show", "Show · all episodes, then next show"], ["season", "Season · take turns by season"], ["miniMarathon", "Mini marathon · 3 episodes per show"]];
const amounts = [["one", "1 item"], ["episodeParts", "1 episode with all its parts"], ["count", "A number of items"], ["all", "Everything in the source"], ["duration", "A duration"], ["untilNext", "Until the next timed slot"]];
const entryBody = (e) => e.kind === "rule" ? { kind: e.kind, refID: 0, rule: e.rule, ruleTypes: e.ruleTypes } : { kind: e.kind, refID: e.refID };
const sameEntry = (a, b) => JSON.stringify(a ? entryBody(a) : null) === JSON.stringify(b ? entryBody(b) : null);
const options = (choices, value) => choices.map(([v, label]) => `<option value="${h(v)}" ${String(v) === String(value) ? "selected" : ""}>${h(label)}</option>`).join("");
const select = (key, label, choices, value) => `<label class="field"><span>${label}</span><select data-field="${key}">${options(choices, value)}</select></label>`;
const number = (key, label, value, min, max) => `<label class="field"><span>${label}</span><input type="number" data-field="${key}" value="${value}" min="${min}" max="${max}"></label>`;
const check = (key, label, value) => `<label class="switch-row"><input type="checkbox" data-field="${key}" ${value ? "checked" : ""}><span>${label}</span></label>`;
const timeText = (minute) => minute == null ? "After the previous slot" : `At ${String(Math.floor(minute / 60)).padStart(2, "0")}:${String(minute % 60).padStart(2, "0")}`;

export function slotSentence(slot, entries) {
  const source = slot.entry ? entries.find((e) => sameEntry(e, slot.entry))?.title || "the selected source" : "all channel content";
  const amount = slot.amount === "count" ? `${slot.count} items` : slot.amount === "duration" ? `${slot.minutes} minutes` : amounts.find(([v]) => v === slot.amount)?.[1].toLowerCase();
  return `${timeText(slot.startMinute)}, play ${amount} from ${source}${slot.season != null ? `, season ${slot.season}` : ""}, ${orders.find(([v]) => v === slot.order)?.[1].toLowerCase()}.${slot.startMinute != null && slot.skipIfLate ? " Skip it today if the previous slot runs late." : ""}${slot.guide === "block" ? ` Guide: ${slot.title || "untitled block"}.` : ""}`;
}

export function renderProgramming(root, draft, changed, contentChanged, previewDate = () => {}) {
  draft.programming ||= defaultProgramming();
  const p = draft.programming;
  p.overrides ||= [];
  let selected = 0, folders = [], clips = [], fillerOpen = false, clipQuery = "", searchTimer;
  let dateInput = "", editingDate = null, beforeEdit = null, beforeEditIndex = 0, serverToday = "", serverZone = "";
  const mount = Symbol(); root.programmingMount = mount;
  const active = () => root.isConnected && root.programmingMount === mount;
  const clipOptions = () => [["", "Off-air slate"], ...clips.map((c) => [c.id, `Loop ${c.title} (${c.seconds}s)`]), ...(p.filler.fallbackItemID && !clips.some((c) => c.id === p.filler.fallbackItemID) ? [[p.filler.fallbackItemID, `Selected clip ${p.filler.fallbackItemID}`]] : [])];
  const open = new Set();
  const folderOptions = (value) => [["", "None"], ...[...new Set([...folders, value].filter(Boolean))].map((path) => [path, path])];
  function notify() { changed(); render(); }
  function set(obj, key, input) {
    obj[key] = input.type === "checkbox" ? input.checked : input.type === "number" ? Number(input.value) : input.value;
    if (["folder", "fillerFolder", "fallbackItemID"].includes(key) && !input.value) obj[key] = null;
    if (key === "fallbackItemID" && input.value) obj[key] = Number(input.value);
  }
  function bind(container, obj) {
    container.querySelectorAll("[data-field]").forEach((input) => {
      const update = () => { set(obj, input.dataset.field, input); changed(); };
      input.addEventListener("input", update);
      input.addEventListener("change", () => { update(); render(); });
    });
  }
  function seed() {
    if (p.templates.length) return;
    const slot = newSlot(); slot.startMinute = 360;
    slot.order = draft.orderMode === "random" ? "shuffle" : draft.orderMode === "releaseDate" ? "inOrder" : draft.orderMode === "custom" ? "custom" : ["show", "season", "miniMarathon"].includes(draft.orderMode) ? draft.orderMode : "seasonEpisode";
    p.templates.push({ id: newID(), name: "Every day", match: "everyDay", days: [], dateStart: "12-01", dateEnd: "12-24", slots: [slot] });
  }
  function render() {
    root.querySelectorAll("details[data-slot-id]").forEach((details) => {
      if (details.open) open.add(details.dataset.slotId); else open.delete(details.dataset.slotId);
    });
    fillerOpen = root.querySelector("#filler-settings")?.open ?? fillerOpen;
    const override = p.overrides.find((o) => o.date === editingDate);
    const t = override?.template || p.templates[selected];
    root.innerHTML = `<section class="panel"><h2>Schedule</h2>
      <div class="field-row">${select("mode", "Mode", [["simple", "Simple"], ["programmed", "Programmed"]], p.mode)}
        <p class="meta grow">${p.mode === "simple" ? "Play the channel's content continuously in one order." : "A dated override wins on its date; otherwise the first matching day template wins. A day with no match is off air. Times use the server's local timezone."}</p></div>
      <div id="channel-options">${check("randomStart", "Start at a random point when the schedule rebuilds", p.randomStart)}
        ${check("keepPartsTogether", "Keep multi-part episodes together", p.keepPartsTogether)}
        ${p.mode === "programmed" ? check("shuffleSlots", "Shuffle the slot order each day · ignore set times", p.shuffleSlots) : ""}</div>
      ${p.mode === "programmed" && t ? `<div class="template-tabs">${p.templates.map((template, i) => `<button type="button" class="btn ${!override && i === selected ? "primary" : ""}" data-template="${i}">${i + 1}. ${h(template.name)}</button>`).join("")}
        <button type="button" class="btn" id="add-template" ${p.templates.length >= 8 || override ? "disabled" : ""}>Copy as new template</button></div>
      <div class="template-editor" id="dated-overrides"><h3>Dated overrides</h3>
        <p class="meta">Replace one day's slots. Dates and times use ${h(serverZone || "the server's local timezone")}. Save the channel to apply changes. Past overrides stay listed as expired and never repeat.</p>
        <div class="field-row"><label class="field"><span>Date</span><input id="override-date" type="date" value="${h(dateInput)}"></label>
          <label class="field grow"><span>Copy slots from</span><select id="override-source">${options(p.templates.map((v, i) => [i, v.name]), selected)}</select></label>
          <button class="btn" type="button" id="add-override">Create / edit date</button></div>
        ${p.overrides.length ? `<ul class="slot-list">${[...p.overrides].sort((a, b) => a.date.localeCompare(b.date)).map((o) => `<li class="field-row"><b>${h(o.date)}</b><span class="grow">${h(o.template.name)}</span><span class="badge ${serverToday && o.date < serverToday ? "slow" : ""}">${serverToday && o.date < serverToday ? "Expired" : "Dated override"}</span>
          <button type="button" class="btn small" data-edit-date="${h(o.date)}">Edit</button><button type="button" class="btn small" data-preview-date="${h(o.date)}">Preview</button><button type="button" class="btn small" data-remove-date="${h(o.date)}">Remove</button></li>`).join("")}</ul>` : `<p class="meta">No dated overrides.</p>`}
      </div>
      <div class="template-editor">
        ${override ? `<h3>Override · ${h(override.date)}</h3><p class="meta">Only this date changes. The current airing finishes before a same-day edit takes effect; recurring slots keep their own progress.</p><div class="field-row"><button type="button" class="btn" id="keep-override">Keep in channel draft</button><button type="button" class="btn" id="cancel-override">Cancel date edits</button><button type="button" class="btn" id="preview-override">Preview this date</button></div>` : ""}
        <div class="field-row"><label class="field grow"><span>${override ? "Override" : "Template"} name</span><input id="template-name" value="${h(t.name)}" maxlength="80"></label>
          ${override ? "" : `${select("match", "Applies on", matches, t.match)}
          <button type="button" class="btn" id="template-up" ${selected === 0 ? "disabled" : ""}>↑ Priority</button>
          <button type="button" class="btn" id="template-down" ${selected === p.templates.length - 1 ? "disabled" : ""}>↓ Priority</button>
          <button type="button" class="btn" id="delete-template" ${p.templates.length === 1 ? "disabled" : ""}>Delete template</button>`}</div>
        ${!override && t.match === "chosen" ? `<div class="chips">${["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map((name, i) => `<label class="chip"><input type="checkbox" data-day="${i + 1}" ${t.days.includes(i + 1) ? "checked" : ""}> ${name}</label>`).join("")}</div>` : ""}
        ${!override && t.match === "yearly" ? `<div class="field-row"><label class="field"><span>From (MM-DD)</span><input id="date-start" value="${h(t.dateStart)}" pattern="[0-9]{2}-[0-9]{2}"></label><label class="field"><span>Through (MM-DD)</span><input id="date-end" value="${h(t.dateEnd)}" pattern="[0-9]{2}-[0-9]{2}"></label><p class="meta">Inclusive, every year. A range can wrap past New Year.</p></div>` : ""}
        <ol class="slot-list">${t.slots.map((slot, i) => `<li><details data-slot="${i}" data-slot-id="${h(slot.id)}" ${open.has(slot.id) ? "open" : ""}>
          <summary>${h(slotSentence(slot, draft.entries))}</summary><div class="slot-fields">${slotFields(slot)}
          <div class="field-row"><button type="button" class="btn" data-library="${i}">Choose from the library…</button><span class="spacer"></span>
          <button type="button" class="btn" data-up="${i}" ${i === 0 ? "disabled" : ""}>↑</button><button type="button" class="btn" data-down="${i}" ${i === t.slots.length - 1 ? "disabled" : ""}>↓</button>
          <button type="button" class="btn" data-delete="${i}" ${t.slots.length === 1 ? "disabled" : ""}>Delete slot</button></div></div></details></li>`).join("")}</ol>
        <button type="button" class="btn" id="add-slot" ${t.slots.length >= 100 ? "disabled" : ""}>Add slot</button>
      </div>` : ""}
      <details id="filler-settings" ${fillerOpen ? "open" : ""}><summary>Filler and clean start times${p.filler.folder ? ` · ${h(p.filler.folder.split("/").pop())}` : ""}</summary>
        <div class="slot-fields" id="filler-fields"><div class="field-row">${select("folder", "Filler folder", folderOptions(p.filler.folder), p.filler.folder || "")}
        ${select("amount", "Each break plays", [["clips", "A number of clips"], ["minutes", "Up to a number of minutes"]], p.filler.amount)}
        ${p.filler.amount === "clips" ? number("clips", "Clips", p.filler.clips, 1, 20) : number("minutes", "Minutes", p.filler.minutes, 1, 15)}</div>
        <div class="field-row">${select("placement", "Where", [["before", "Before programs"], ["after", "After programs"], ["both", "Before and after"]], p.filler.placement)}
        ${select("order", "Clip order", [["shuffle", "Shuffle"], ["ordered", "In order"]], p.filler.order)}
        ${select("padding", "Pad program starts to", [["off", "Off"], ["halfHour", ":00 and :30"], ["hour", ":00 only"], ["quarterHour", "Every 15 minutes"]], p.filler.padding)}</div>
        ${check("trim", "Trim the last filler clip to fit the gap", p.filler.trim)}
        <label class="field"><span>Find a fallback clip</span><input type="search" id="fallback-search" value="${h(clipQuery)}" placeholder="Search the whole library"></label>
        ${select("fallbackItemID", "When filler runs out", clipOptions(), p.filler.fallbackItemID || "")}
        <p class="meta">Filler stays out of the guide. Its time is included in the program's guide block. A fallback clip loops and is cut at the end of the gap.</p></div></details>
      </section>`;
    root.querySelector('[data-field="mode"]').addEventListener("change", (e) => { p.mode = e.target.value; if (p.mode === "programmed") seed(); changed(); contentChanged(); render(); });
    bind(root.querySelector("#channel-options"), p);
    bind(root.querySelector("#filler-fields"), p.filler);
    root.querySelector("#fallback-search").addEventListener("input", (e) => {
      clipQuery = e.target.value; clearTimeout(searchTimer);
      const query = clipQuery;
      searchTimer = setTimeout(async () => {
        if (!active()) return;
        try {
          const result = await api.fillerClips("", query);
          if (!active() || query !== clipQuery) return;
          clips = result.clips;
          root.querySelector('[data-field="fallbackItemID"]').innerHTML = options(clipOptions(), p.filler.fallbackItemID || "");
        } catch (error) { if (active()) toast(error.message); }
      }, 250);
    });
    root.querySelector("#filler-settings").addEventListener("toggle", (e) => { if (e.target.isConnected) fillerOpen = e.target.open; });
    if (p.mode !== "programmed" || !t) return;
    root.querySelectorAll("[data-template]").forEach((b) => b.addEventListener("click", () => { selected = Number(b.dataset.template); editingDate = null; render(); }));
    function editDate(date) {
      if (editingDate === date) return;
      const existing = p.overrides.find((o) => o.date === date);
      beforeEditIndex = p.overrides.findIndex((o) => o.date === date);
      beforeEdit = existing ? structuredClone(existing) : null;
      if (!existing) p.overrides.push({ date, template: structuredClone(p.templates[selected]) });
      editingDate = date; dateInput = date; notify();
    }
    root.querySelector("#override-date").addEventListener("input", (e) => { dateInput = e.target.value; });
    root.querySelector("#add-override").addEventListener("click", () => {
      const input = root.querySelector("#override-date");
      if (!input.value || !input.validity.valid) { toast("Choose a valid date for the override."); return; }
      if (p.overrides.length >= 366 && !p.overrides.some((o) => o.date === input.value)) { toast("Remove an expired override before adding another date."); return; }
      selected = Number(root.querySelector("#override-source").value); editDate(input.value);
    });
    root.querySelectorAll("[data-edit-date]").forEach((b) => b.addEventListener("click", () => editDate(b.dataset.editDate)));
    root.querySelectorAll("[data-preview-date]").forEach((b) => b.addEventListener("click", () => previewDate(b.dataset.previewDate)));
    root.querySelectorAll("[data-remove-date]").forEach((b) => b.addEventListener("click", () => {
      p.overrides = p.overrides.filter((o) => o.date !== b.dataset.removeDate);
      if (editingDate === b.dataset.removeDate) editingDate = null;
      notify();
    }));
    root.querySelector("#keep-override")?.addEventListener("click", () => { editingDate = null; notify(); });
    root.querySelector("#cancel-override")?.addEventListener("click", () => {
      p.overrides = p.overrides.filter((o) => o.date !== editingDate);
      if (beforeEdit) p.overrides.splice(beforeEditIndex, 0, beforeEdit);
      editingDate = null; beforeEdit = null; notify();
    });
    root.querySelector("#preview-override")?.addEventListener("click", () => previewDate(editingDate));
    root.querySelector("#template-name").addEventListener("input", (e) => { t.name = e.target.value; changed(); });
    root.querySelector("#template-name").addEventListener("change", render);
    root.querySelector('[data-field="match"]')?.addEventListener("change", (e) => {
      const old = matches.find(([v]) => v === t.match)?.[1]; t.match = e.target.value;
      if (t.name === old) t.name = matches.find(([v]) => v === t.match)[1]; notify();
    });
    root.querySelectorAll("[data-day]").forEach((input) => input.addEventListener("change", () => { const day = Number(input.dataset.day); t.days = input.checked ? [...t.days, day] : t.days.filter((v) => v !== day); notify(); }));
    for (const [id, key] of [["date-start", "dateStart"], ["date-end", "dateEnd"]]) root.querySelector(`#${id}`)?.addEventListener("input", (e) => { t[key] = e.target.value; changed(); });
    root.querySelector("#add-template").addEventListener("click", () => { const copy = structuredClone(t); copy.id = newID(); copy.slots.forEach((s) => s.id = newID()); p.templates.unshift(copy); selected = 0; notify(); });
    root.querySelector("#delete-template")?.addEventListener("click", () => { p.templates.splice(selected, 1); selected = Math.max(0, selected - 1); notify(); });
    for (const [id, direction] of [["template-up", -1], ["template-down", 1]]) root.querySelector(`#${id}`)?.addEventListener("click", () => { const target = selected + direction; [p.templates[selected], p.templates[target]] = [p.templates[target], p.templates[selected]]; selected = target; notify(); });
    root.querySelector("#add-slot").addEventListener("click", () => { const slot = newSlot(); t.slots.push(slot); open.add(slot.id); notify(); });
    root.querySelectorAll("[data-slot]").forEach((details) => {
      const index = Number(details.dataset.slot), slot = t.slots[index];
      details.addEventListener("toggle", () => { if (!details.isConnected) return; if (details.open) open.add(slot.id); else open.delete(slot.id); });
      bind(details, slot);
      details.querySelector('[data-source]').addEventListener("change", (e) => { slot.entry = e.target.value === "" ? null : entryBody(draft.entries[Number(e.target.value)]); slot.season = null; notify(); });
      details.querySelector('[data-season]')?.addEventListener("input", (e) => { slot.season = e.target.value === "" ? null : Number(e.target.value); changed(); });
      details.querySelector('[data-start]').addEventListener("change", (e) => { slot.startMinute = e.target.value === "follow" ? null : 360; notify(); });
      details.querySelector('[data-time]')?.addEventListener("input", (e) => { const [hour, minute] = e.target.value.split(":").map(Number); slot.startMinute = Number.isFinite(hour + minute) ? hour * 60 + minute : 360; changed(); });
      details.querySelector('[data-library]').addEventListener("click", () => {
        const owner = { entries: [] };
        openPicker({ title: "Choose a slot source · added to channel content", owner, tabs: [["movie", "Movies"], ["series", "Shows"], ["episode", "Episodes"], ["videoGroup", "Video groups"], ["collections", "Collections"]], onChange: () => {
          const added = owner.entries.at(-1); if (!added) return;
          if (!draft.entries.some((e) => sameEntry(e, added))) draft.entries.push(added);
          slot.entry = entryBody(added); slot.season = null; changed(); contentChanged(); render();
        } });
      });
      for (const [attr, direction] of [["up", -1], ["down", 1]]) details.querySelector(`[data-${attr}]`).addEventListener("click", () => { const target = index + direction; [t.slots[index], t.slots[target]] = [t.slots[target], t.slots[index]]; notify(); });
      details.querySelector('[data-delete]').addEventListener("click", () => { t.slots.splice(index, 1); notify(); });
    });
  }
  function slotFields(slot) {
    const sourceIndex = draft.entries.findIndex((e) => sameEntry(e, slot.entry));
    return `<div class="field-row"><label class="field grow"><span>Source</span><select data-source>${options([["", "All channel content"], ...draft.entries.map((e, i) => [i, e.title])], slot.entry ? sourceIndex : "")}</select></label>
      ${slot.entry?.kind === "series" ? `<label class="field"><span>Season (blank = all)</span><input type="number" min="0" data-season value="${slot.season ?? ""}"></label>` : ""}${select("order", "Order", orders, slot.order)}</div>
      <div class="field-row"><label class="field"><span>Starts</span><select data-start>${options([["follow", "Right after the previous slot"], ["timed", "At a set time"]], slot.startMinute == null ? "follow" : "timed")}</select></label>
      ${slot.startMinute != null ? `<label class="field"><span>Time</span><input type="time" data-time value="${timeText(slot.startMinute).slice(3)}"></label>${check("skipIfLate", "Skip it today if the previous slot runs late", slot.skipIfLate)}` : ""}</div>
      <div class="field-row">${select("amount", "Plays", amounts, slot.amount)}${slot.amount === "count" ? number("count", "Items", slot.count, 1, 50) : slot.amount === "duration" ? number("minutes", "Minutes", slot.minutes, 15, 720) : ""}</div>
      ${["duration", "untilNext"].includes(slot.amount) ? `<div class="field-row">${select("tail", "If time is left over", [["next", "Move on"], ["filler", "Play filler"], ["offAir", "Off-air slate"]], slot.tail)}${number("discardAttempts", "Try next items for a fit", slot.discardAttempts, 0, 10)}</div>${check("trim", "Trim the last program to fit", slot.trim)}` : ""}
      <div class="field-row">${select("rotation", "Shows and folders", [["mix", "Mix them together"], ["ordered", "One per run · take turns in order"], ["shuffled", "One per run · take turns shuffled"]], slot.rotation)}
      ${select("guide", "Guide", [["each", "Show each item"], ["block", "One block with a title"], ["hidden", "Hide as filler"]], slot.guide)}</div>
      ${slot.guide === "block" ? `<label class="field"><span>Guide title</span><input data-field="title" value="${h(slot.title)}" maxlength="120"></label>` : ""}
      <div class="field-row">${select("filler", "Filler for this slot", [["channel", "Use channel filler"], ["folder", "Use a different folder"], ["none", "None"]], slot.filler)}${slot.filler === "folder" ? select("fillerFolder", "Folder", folderOptions(slot.fillerFolder), slot.fillerFolder || "") : ""}</div>`;
  }
  render();
  Promise.all([api.fillerFolders(), api.fillerClips()]).then(([a, b]) => { folders = a.folders; clips = b.clips; if (active()) render(); }).catch((e) => { if (active()) toast(e.message); });
  api.playout().then((info) => {
    if (!active()) return;
    serverZone = info.timeZone;
    const parts = new Intl.DateTimeFormat("en", { timeZone: serverZone, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(new Date());
    const part = (type) => parts.find((p) => p.type === type)?.value;
    serverToday = info.today || `${part("year")}-${part("month")}-${part("day")}`;
    if (!dateInput) dateInput = serverToday;
    render();
  }).catch(() => {});
}
