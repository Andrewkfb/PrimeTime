import { entryBody } from "./entries.js";
import { api } from "./api.js";
import { escapeHTML as h, toast } from "./main.js";
import { closeModal, openModal, openPicker } from "./picker.js";
import { longDate, parseDateKey, renderDayPlanCalendar, resolveDay, summarizeMonth, weekdayOf } from "./day-plan-calendar.js";

export const defaultProgramming = () => ({ mode: "simple", randomStart: false, keepPartsTogether: true, shuffleSlots: false, templates: [], overrides: [],
  filler: { folder: null, amount: "clips", clips: 1, minutes: 2, placement: "after", order: "shuffle", padding: "off", trim: true, fallbackItemID: null } });
// getRandomValues also works on the plain-HTTP LAN admin page.
const newID = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
const newSlot = () => ({ id: newID(), entry: null, season: null, order: "custom", startMinute: null, skipIfLate: false,
  amount: "untilNext", count: 1, minutes: 60, tail: "next", trim: false, discardAttempts: 0, rotation: "mix", guide: "each", title: "", filler: "channel", fillerFolder: null });
const matches = [["everyDay", "Every day"], ["weekdays", "Weekdays"], ["weekends", "Weekends"], ["chosen", "Chosen days"], ["yearly", "Yearly date range"]];
const orders = [["inOrder", "In order · release date"], ["seasonEpisode", "Season / episode"], ["shuffle", "Shuffle · no repeats"], ["random", "Random pick (may repeat)"], ["shuffleShows", "Shuffle shows · episodes stay in order"], ["custom", "Custom · source order"], ["show", "Show · all episodes, then next show"], ["season", "Season · take turns by season"], ["miniMarathon", "Mini marathon · 3 episodes per show"]];
const amounts = [["one", "1 item"], ["episodeParts", "1 episode with all its parts"], ["count", "A number of items"], ["all", "Everything in the source"], ["duration", "A duration"], ["untilNext", "Until the next timed slot"]];

const sameEntry = (a, b) => JSON.stringify(a ? entryBody(a) : null) === JSON.stringify(b ? entryBody(b) : null);
const options = (choices, value) => choices.map(([v, label]) => `<option value="${h(v)}" ${String(v) === String(value) ? "selected" : ""}>${h(label)}</option>`).join("");
const select = (key, label, choices, value) => `<label class="field"><span>${label}</span><select data-field="${key}">${options(choices, value)}</select></label>`;
const number = (key, label, value, min, max) => `<label class="field"><span>${label}</span><input type="number" data-field="${key}" value="${value}" min="${min}" max="${max}"></label>`;
const check = (key, label, value) => `<label class="switch-row"><input type="checkbox" data-field="${key}" ${value ? "checked" : ""}><span>${label}</span></label>`;
const timeText = (minute) => minute == null ? "After the previous slot" : `At ${String(Math.floor(minute / 60)).padStart(2, "0")}:${String(minute % 60).padStart(2, "0")}`;
const templateForSlot = (template, date) => ({ template, templateID: date ? `@date/${date}` : template.id, date });

export function blockingSlot(programming, entry) {
  const plans = [...programming.templates.map((template) => templateForSlot(template)),
    ...(programming.overrides || []).map(({ template, date }) => templateForSlot(template, date))];
  for (const { template, templateID, date } of plans) {
    const index = template.slots.findIndex((slot) => slot.entry && sameEntry(slot.entry, entry));
    if (index < 0) continue;
    const slot = template.slots[index];
    const title = slot.title?.trim() || entry.title || "Selected source";
    return { templateID, slotID: slot.id, label: `${template.name}${date ? ` (${date})` : ""} · Slot ${index + 1} · ${title}` };
  }
  return null;
}

export function slotSentence(slot, entries) {
  const source = slot.entry ? entries.find((e) => sameEntry(e, slot.entry))?.title || "the selected source" : "all channel content";
  const amount = slot.amount === "count" ? `${slot.count} items` : slot.amount === "duration" ? `${slot.minutes} minutes` : amounts.find(([v]) => v === slot.amount)?.[1].toLowerCase();
  return `${timeText(slot.startMinute)}, play ${amount} from ${source}${slot.season != null ? `, season ${slot.season}` : ""}, ${orders.find(([v]) => v === slot.order)?.[1].toLowerCase()}.${slot.startMinute != null && slot.skipIfLate ? " Skip it today if the previous slot runs late." : ""}${slot.guide === "block" ? ` Guide: ${slot.title || "untitled block"}.` : ""}`;
}

export function renderProgramming(root, draft, changed, contentChanged, previewDate = () => {}, references = api) {
  draft.programming ||= defaultProgramming();
  const p = draft.programming;
  p.overrides ||= [];
  let selected = 0, folders = [], clips = [], fillerOpen = false, clipQuery = "", searchTimer;
  let calendarDate, displayedCalendarDate, calendarOpen = false, expandedSlotID, inspectStoredPlans = false;
  let dateInput = "", editingDate = null, beforeEdit = null, beforeEditIndex = 0, serverToday = "", serverZone = "";
  const mount = Symbol(); root.programmingMount = mount;
  const active = () => root.isConnected && root.programmingMount === mount;
  const clipOptions = () => [["", "Off air"], ...clips.map((c) => [c.id, `Loop ${c.title} (${c.seconds}s)`]), ...(p.filler.fallbackItemID && !clips.some((c) => c.id === p.filler.fallbackItemID) ? [[p.filler.fallbackItemID, `Selected clip ${p.filler.fallbackItemID}`]] : [])];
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
  const monthDay = (key, value) => {
    const [month, day] = value.split("-").map(Number);
    const months = Array.from({ length: 12 }, (_, i) => [i + 1, new Date(2000, i, 1).toLocaleString(undefined, { month: "long" })]);
    const days = new Date(2000, month, 0).getDate();
    return `<label class="field"><span>${key === "dateStart" ? "From" : "Through"}</span><select data-month="${key}">${options(months, month)}</select></label><label class="field"><span>Day</span><select data-month-day="${key}">${options(Array.from({ length: days }, (_, i) => [i + 1, i + 1]), day)}</select></label>`;
  };
  function recurrenceFields(template) {
    if (template.match === "chosen") return `<div class="chips">${["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map((name, i) => `<label class="chip"><input type="checkbox" data-match-day="${i + 1}" ${template.days.includes(i + 1) ? "checked" : ""}> ${name}</label>`).join("")}</div>`;
    if (template.match === "yearly") return `<div class="field-row">${monthDay("dateStart", template.dateStart)}${monthDay("dateEnd", template.dateEnd)}<p class="meta">Inclusive, every year. A range can wrap past New Year.</p></div>`;
    return "";
  }
  function bindRecurrence(container, template, update) {
    container.querySelector('[data-field="match"]')?.addEventListener("change", (e) => {
      const oldLabel = matches.find(([value]) => value === template.match)?.[1];
      template.match = e.target.value;
      if (template.name === oldLabel) template.name = matches.find(([value]) => value === template.match)[1];
      update('[data-field="match"]');
    });
    container.querySelectorAll("[data-match-day]").forEach((input) => input.addEventListener("change", () => {
      const day = Number(input.dataset.matchDay);
      template.days = input.checked ? [...template.days, day] : template.days.filter((value) => value !== day);
      update(`[data-match-day="${day}"]`);
    }));
    for (const key of ["dateStart", "dateEnd"]) {
      const month = container.querySelector(`[data-month="${key}"]`), day = container.querySelector(`[data-month-day="${key}"]`);
      const setDate = (selector) => {
        const maximum = new Date(2000, Number(month.value), 0).getDate();
        template[key] = String(month.value).padStart(2, "0") + "-" + String(Math.min(Number(day.value), maximum)).padStart(2, "0");
        update(selector);
      };
      month?.addEventListener("change", () => setDate(`[data-month="${key}"]`));
      day?.addEventListener("change", () => setDate(`[data-month-day="${key}"]`));
    }
  }
  function focus(selector, scroll = false) {
    const target = root.querySelector(selector);
    if (scroll) target?.scrollIntoView?.({ block: "center" });
    target?.focus?.({ preventScroll: true });
  }
  function selectPlan(index, date = null) {
    if (selected !== index || editingDate !== date) expandedSlotID = undefined;
    selected = index;
    editingDate = date;
  }
  function newTemplate(match, days = []) {
    const slot = newSlot();
    slot.startMinute = 0;
    return { id: newID(), name: matches.find(([value]) => value === match)[1], match, days, dateStart: "12-01", dateEnd: "12-24", slots: [slot] };
  }
  function proposePlan(template, date = null, sourceIndex = selected) {
    const modal = openModal(`<div class="modal-head"><h2>${date ? "Create special day" : "Review day plan"}</h2>
      <span class="spacer"></span><button type="button" class="btn" data-close-plan>Cancel</button></div>
      <div id="plan-recurrence"></div><p id="plan-coverage" class="callout" aria-live="polite"></p>
      <button type="button" class="btn primary" id="apply-plan">Add to channel draft</button>`,
      { returnFocus: () => root.querySelector("#template-name") });
    const apply = modal.querySelector("#apply-plan");
    function renderProposal(refocus) {
      const recurrence = modal.querySelector("#plan-recurrence");
      recurrence.innerHTML = date ? `<p>Copy slots from ${h(template.name)} for ${h(longDate(date))}.</p>`
        : `${select("match", "Applies on", matches, template.match)}${recurrenceFields(template)}`;
      bindRecurrence(recurrence, template, renderProposal);
      apply.disabled = !date && template.match === "chosen" && !template.days.length;
      const detail = modal.querySelector("#plan-coverage");
      if (date) {
        const previous = resolveDay(p, date).winner?.name;
        detail.textContent = previous ? `Replaces ${previous} on this date only.` : "Adds programming to this date only. It is currently off air.";
      } else {
        const key = calendarDate || displayedCalendarDate || serverToday;
        const day = parseDateKey(key);
        const prefix = "The new plan goes first among recurring plans. Special days keep priority.";
        if (day) {
          const next = { ...p, templates: [template, ...p.templates] };
          const covered = summarizeMonth(next, day.year, day.month).days.filter(({ winner }) => winner?.id === template.id);
          const displaced = new Set(covered.map(({ date: key }) => resolveDay(p, key).winner?.name).filter(Boolean));
          const month = new Intl.DateTimeFormat(undefined, { month: "long", year: "numeric", timeZone: "UTC" }).format(new Date(`${key.slice(0, 7)}-01T00:00:00Z`));
          detail.textContent = `${prefix} It covers ${covered.length} ${covered.length === 1 ? "day" : "days"} in ${month}.${displaced.size ? ` It takes dates from ${[...displaced].join(", ")} that month.` : ""}`;
        } else detail.textContent = prefix;
      }
      if (refocus) recurrence.querySelector(refocus)?.focus();
    }
    modal.querySelector("[data-close-plan]").addEventListener("click", closeModal);
    apply.addEventListener("click", () => {
      if (apply.disabled) return;
      if (date) {
        beforeEditIndex = -1; beforeEdit = null;
        p.overrides.push({ date, template });
        selectPlan(sourceIndex, date); dateInput = date;
      } else {
        p.templates.unshift(template);
        expandedSlotID = undefined;
        selectPlan(0);
      }
      closeModal();
      notify();
    });
    renderProposal();
  }
  function seed() {
    if (p.templates.length) return;
    const template = newTemplate("everyDay");
    template.slots[0].order = draft.orderMode === "random" ? "shuffle" : draft.orderMode === "releaseDate" ? "inOrder" : draft.orderMode === "custom" ? "custom" : ["show", "season", "miniMarathon"].includes(draft.orderMode) ? draft.orderMode : "seasonEpisode";
    p.templates.push(template);
  }
  function render() {
    root.querySelectorAll("details[data-options-id]").forEach((details) => {
      if (details.open) open.add(details.dataset.optionsId); else open.delete(details.dataset.optionsId);
    });
    fillerOpen = root.querySelector("#filler-settings")?.open ?? fillerOpen;
    const override = p.overrides.find((o) => o.date === editingDate);
    const t = override?.template || p.templates[selected];
    const showPlans = t && (p.mode === "programmed" || inspectStoredPlans);
    const activeSlot = expandedSlotID === undefined ? t?.slots[0]?.id : expandedSlotID;
    root.innerHTML = `<section class="panel"><h2>Schedule</h2>
      <div class="field-row">${select("mode", "Mode", [["simple", "Simple"], ["programmed", "Programmed"]], p.mode)}
        <p class="meta grow">${p.mode === "simple" ? "Play the channel's content continuously in one order." : "A special day wins on its date; otherwise the first matching day plan wins. A day with no match is off air. Times use the server's local timezone."}</p></div>
      <div id="channel-options">${check("randomStart", "Start at a random point when the schedule rebuilds", p.randomStart)}
        ${check("keepPartsTogether", "Keep multi-part episodes together", p.keepPartsTogether)}
        ${p.mode === "programmed" ? check("shuffleSlots", "Shuffle the slot order each day · ignore set times", p.shuffleSlots) : ""}</div>
      ${showPlans ? `<div class="field-row schedule-tools">
        <button type="button" class="btn" id="open-calendar" aria-controls="programming-calendar" aria-expanded="${calendarOpen}">Calendar</button>
        <button type="button" class="btn" id="preview-programming">Preview schedule</button>
      </div>
      ${p.mode === "simple" ? '<p class="meta">Editing stored Programmed plans. The channel still uses Simple scheduling.</p>' : ""}
      <div id="programming-calendar" ${calendarOpen ? "" : "hidden"}><div id="day-plan-calendar"></div></div>
      <div class="template-tabs">${p.templates.map((template, i) => `<button type="button" class="btn ${!override && i === selected ? "primary" : ""}" data-template="${i}">${i + 1}. ${h(template.name)}</button>`).join("")}
        <button type="button" class="btn" id="new-template" ${p.templates.length >= 8 || override ? "disabled" : ""}>Add day plan</button>
        <button type="button" class="btn" id="add-template" ${p.templates.length >= 8 || override ? "disabled" : ""}>Copy day plan</button></div>
      <div class="template-editor" id="dated-overrides"><h3>Special days</h3>
        <p class="meta">Replace one day's slots. Dates and times use ${h(serverZone || "the server's local timezone")}. Save the channel to apply changes. Past overrides stay listed as expired and never repeat.</p>
        <div class="field-row"><label class="field"><span>Date</span><input id="override-date" type="date" value="${h(dateInput)}"></label>
          <label class="field grow"><span>Copy slots from</span><select id="override-source">${options(p.templates.map((v, i) => [i, v.name]), selected)}</select></label>
          <button class="btn" type="button" id="add-override">Create / edit date</button></div>
        ${p.overrides.length ? `<ul class="slot-list">${[...p.overrides].sort((a, b) => a.date.localeCompare(b.date)).map((o) => `<li class="field-row"><b>${h(o.date)}</b><span class="grow">${h(o.template.name)}</span><span class="badge ${serverToday && o.date < serverToday ? "slow" : ""}">${serverToday && o.date < serverToday ? "Expired" : "Special day"}</span>
          <button type="button" class="btn small" data-edit-date="${h(o.date)}">Edit</button><button type="button" class="btn small" data-preview-date="${h(o.date)}">Preview</button><button type="button" class="btn small" data-remove-date="${h(o.date)}">Remove</button></li>`).join("")}</ul>` : `<p class="meta">No special days.</p>`}
      </div>
      <div class="template-editor">
        ${override ? `<h3>Override · ${h(override.date)}</h3><p class="meta">Only this date changes. The current airing finishes before a same-day edit takes effect; recurring slots keep their own progress.</p><div class="field-row"><button type="button" class="btn" id="keep-override">Done editing this day · save channel to apply</button><button type="button" class="btn" id="cancel-override">Cancel date edits</button><button type="button" class="btn" id="preview-override">Preview this date</button></div>` : ""}
        <div class="field-row"><label class="field grow"><span>${override ? "Special day" : "Day plan"} name</span><input id="template-name" value="${h(t.name)}" maxlength="80"></label>
          ${override ? "" : `${select("match", "Applies on", matches, t.match)}
          <button type="button" class="btn" id="template-up" ${p.templates.length < 2 ? "hidden" : ""} ${selected === 0 ? "disabled" : ""}>↑ Earlier in list</button>
          <button type="button" class="btn" id="template-down" ${p.templates.length < 2 ? "hidden" : ""} ${selected === p.templates.length - 1 ? "disabled" : ""}>↓ Later in list</button>
          <button type="button" class="btn" id="delete-template" ${p.templates.length === 1 ? "disabled" : ""}>Delete day plan</button>`}</div>
        ${override ? "" : recurrenceFields(t)}
        ${!p.shuffleSlots && t.slots[0]?.startMinute > 0 ? `<p class="callout">Off air 12:00 AM to ${new Date(2000, 0, 1, 0, t.slots[0].startMinute).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}. Set the first slot to midnight to fill this time.</p>` : ""}
        <ol class="slot-list">${t.slots.map((slot, i) => `<li><div class="schedule-slot" data-slot="${i}">
          <button type="button" class="slot-summary" data-slot-toggle="${i}" aria-expanded="${slot.id === activeSlot}"><b>${slot.title?.trim() ? h(slot.title.trim()) : `Slot ${i + 1}`}</b><span>${h(slotSentence(slot, draft.entries))}</span></button>
          ${slot.id === activeSlot ? `<div class="slot-fields">${slotFields(slot)}
          <div class="field-row"><button type="button" class="btn" data-library="${i}">Choose from the library…</button><span class="spacer"></span>
          <button type="button" class="btn" data-up="${i}" ${i === 0 ? "disabled" : ""}>↑</button><button type="button" class="btn" data-down="${i}" ${i === t.slots.length - 1 ? "disabled" : ""}>↓</button>
          <button type="button" class="btn" data-delete="${i}" ${t.slots.length === 1 ? "disabled" : ""}>Delete slot</button></div></div>` : ""}</div></li>`).join("")}</ol>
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
    root.querySelector('[data-field="mode"]').addEventListener("change", (e) => {
      p.mode = e.target.value;
      inspectStoredPlans = false;
      if (p.mode === "programmed") seed();
      changed(); contentChanged(); render();
    });
    bind(root.querySelector("#channel-options"), p);
    bind(root.querySelector("#filler-fields"), p.filler);
    root.querySelector("#fallback-search").addEventListener("input", (e) => {
      clipQuery = e.target.value; clearTimeout(searchTimer);
      const query = clipQuery;
      searchTimer = setTimeout(async () => {
        if (!active()) return;
        try {
          const result = await references.fillerClips("", query);
          if (!active() || query !== clipQuery) return;
          clips = result.clips;
          root.querySelector('[data-field="fallbackItemID"]').innerHTML = options(clipOptions(), p.filler.fallbackItemID || "");
        } catch (error) { if (active()) toast(error.message); }
      }, 250);
    });
    root.querySelector("#filler-settings").addEventListener("toggle", (e) => { if (e.target.isConnected) fillerOpen = e.target.open; });
    root.selectProgrammingSlot = ({ templateID, slotID }) => {
      const dated = p.overrides.find((o) => `@date/${o.date}` === templateID);
      const index = p.templates.findIndex((plan) => plan.id === templateID);
      const plan = dated?.template || p.templates[index];
      const slotIndex = plan?.slots.findIndex((slot) => slot.id === slotID) ?? -1;
      if (slotIndex < 0) return false;
      if (p.mode === "simple") inspectStoredPlans = true;
      if (dated) selectOverride(dated);
      else selectPlan(index);
      expandedSlotID = slotID;
      render();
      focus(`[data-slot-toggle="${slotIndex}"]`, true);
      return true;
    };
    root.selectProgrammingDate = (date) => {
      calendarDate = date || undefined;
      if (date) dateInput = date;
      render();
    };
    root.querySelector("#open-calendar")?.addEventListener("click", (e) => {
      calendarOpen = !calendarOpen;
      root.querySelector("#programming-calendar").hidden = !calendarOpen;
      e.currentTarget.setAttribute("aria-expanded", String(calendarOpen));
    });
    root.querySelector("#preview-programming")?.addEventListener("click", () => previewDate(editingDate || calendarDate || ""));
    const calendarRoot = root.querySelector("#day-plan-calendar");
    if (calendarRoot) displayedCalendarDate = renderDayPlanCalendar(calendarRoot, {
      programming: p, today: serverToday, timeZone: serverZone, key: draft.id ?? "new",
      selectedDate: calendarDate,
      onSelectDate: (date) => {
        calendarDate = date;
        dateInput = date;
        root.querySelector("#override-date").value = date;
      },
      onPreviewDate: previewDate,
      onEditPlan: (plan) => {
        if (plan.kind === "override") {
          const existing = p.overrides.find((o) => o.date === plan.date);
          if (!existing) return;
          selectOverride(existing);
        } else selectPlan(p.templates.findIndex((t) => t.id === plan.id));
        render();
        focus("#template-name", true);
      },
    })?.selectedDate;
    if (!showPlans) return;
    root.querySelectorAll("[data-template]").forEach((b) => b.addEventListener("click", () => {
      selectPlan(Number(b.dataset.template)); render(); focus(`[data-template="${selected}"]`);
    }));
    function selectOverride(existing) {
      if (editingDate === existing.date) return;
      beforeEditIndex = p.overrides.indexOf(existing);
      beforeEdit = structuredClone(existing);
      selectPlan(selected, existing.date);
      dateInput = existing.date;
    }
    function editDate(date, sourceIndex = selected) {
      const existing = p.overrides.find((o) => o.date === date);
      if (existing) { selectOverride(existing); render(); focus("#template-name"); }
      else proposePlan(structuredClone(p.templates[sourceIndex]), date, sourceIndex);
    }
    root.querySelector("#override-date").addEventListener("input", (e) => { dateInput = e.target.value; });
    root.querySelector("#add-override").addEventListener("click", () => {
      const input = root.querySelector("#override-date");
      if (!parseDateKey(input.value)) { toast("Choose a valid date for the override."); return; }
      if (p.overrides.length >= 366 && !p.overrides.some((o) => o.date === input.value)) { toast("Remove an expired override before adding another date."); return; }
      editDate(input.value, Number(root.querySelector("#override-source").value));
    });
    root.querySelectorAll("[data-edit-date]").forEach((b) => b.addEventListener("click", () => editDate(b.dataset.editDate)));
    root.querySelectorAll("[data-preview-date]").forEach((b) => b.addEventListener("click", () => previewDate(b.dataset.previewDate)));
    root.querySelectorAll("[data-remove-date]").forEach((b) => b.addEventListener("click", () => {
      p.overrides = p.overrides.filter((o) => o.date !== b.dataset.removeDate);
      if (editingDate === b.dataset.removeDate) selectPlan(selected);
      notify();
    }));
    root.querySelector("#keep-override")?.addEventListener("click", () => { selectPlan(selected); notify(); });
    root.querySelector("#cancel-override")?.addEventListener("click", () => {
      p.overrides = p.overrides.filter((o) => o.date !== editingDate);
      if (beforeEdit) p.overrides.splice(beforeEditIndex, 0, beforeEdit);
      selectPlan(selected); beforeEdit = null; notify();
    });
    root.querySelector("#preview-override")?.addEventListener("click", () => previewDate(editingDate));
    root.querySelector("#template-name").addEventListener("input", (e) => { t.name = e.target.value; changed(); });
    root.querySelector("#template-name").addEventListener("change", render);
    if (!override) bindRecurrence(root, t, (selector) => { notify(); focus(selector); });
    root.querySelector("#new-template").addEventListener("click", () => {
      const weekday = weekdayOf(calendarDate || displayedCalendarDate || serverToday);
      proposePlan(weekday ? newTemplate("chosen", [weekday]) : newTemplate("everyDay"));
    });
    root.querySelector("#add-template").addEventListener("click", () => {
      const copy = structuredClone(t);
      copy.id = newID();
      copy.slots.forEach((slot) => { slot.id = newID(); });
      proposePlan(copy);
    });
    root.querySelector("#delete-template")?.addEventListener("click", () => {
      p.templates.splice(selected, 1);
      expandedSlotID = undefined;
      selectPlan(Math.max(0, selected - 1));
      notify();
    });
    for (const [id, direction] of [["template-up", -1], ["template-down", 1]]) root.querySelector(`#${id}`)?.addEventListener("click", () => {
      const target = selected + direction;
      [p.templates[selected], p.templates[target]] = [p.templates[target], p.templates[selected]];
      selected = target;
      notify();
    });
    root.querySelector("#add-slot").addEventListener("click", () => {
      const slot = newSlot();
      t.slots.push(slot);
      expandedSlotID = slot.id;
      notify();
      focus(`[data-slot-toggle="${t.slots.length - 1}"]`);
    });
    root.querySelectorAll("[data-slot]").forEach((details) => {
      const index = Number(details.dataset.slot), slot = t.slots[index];
      details.querySelector("[data-slot-toggle]").addEventListener("click", () => {
        expandedSlotID = slot.id === activeSlot ? null : slot.id;
        render();
        focus(`[data-slot-toggle="${index}"]`);
      });
      if (slot.id !== activeSlot) return;
      details.querySelector("[data-options-id]").addEventListener("toggle", (e) => { if (!e.target.isConnected) return; if (e.target.open) open.add(slot.id); else open.delete(slot.id); });
      bind(details, slot);
      details.querySelector('[data-source]').addEventListener("change", (e) => { slot.entry = e.target.value === "" ? null : entryBody(draft.entries[Number(e.target.value)]); slot.season = null; notify(); });
      details.querySelector('[data-season]')?.addEventListener("input", (e) => { slot.season = e.target.value === "" ? null : Number(e.target.value); changed(); });
      details.querySelector('[data-start]').addEventListener("change", (e) => { slot.startMinute = e.target.value === "follow" ? null : 0; notify(); });
      details.querySelector('[data-time]')?.addEventListener("input", (e) => { const [hour, minute] = e.target.value.split(":").map(Number); slot.startMinute = Number.isFinite(hour + minute) ? hour * 60 + minute : 0; changed(); });
      details.querySelector('[data-library]').addEventListener("click", () => {
        const owner = { entries: [] };
        openPicker({ title: "Choose a slot source · added to channel content", owner, single: true,
          returnFocus: () => root.querySelector(`[data-library="${index}"]`), tabs: [["movie", "Movies"], ["series", "Shows"], ["episode", "Episodes"], ["videoGroup", "Video folders"], ["collections", "Collections"]], onChange: () => {
          const added = owner.entries.at(-1); if (!added) return;
          if (!draft.entries.some((e) => sameEntry(e, added))) draft.entries.push(added);
          slot.entry = entryBody(added); slot.season = null; changed(); contentChanged(); render();
        } });
      });
      for (const [attr, direction] of [["up", -1], ["down", 1]]) details.querySelector(`[data-${attr}]`).addEventListener("click", () => {
        const target = index + direction;
        [t.slots[index], t.slots[target]] = [t.slots[target], t.slots[index]];
        expandedSlotID = slot.id;
        notify();
        focus(`[data-slot-toggle="${target}"]`);
      });
      details.querySelector('[data-delete]').addEventListener("click", () => {
        t.slots.splice(index, 1);
        const target = Math.min(index, t.slots.length - 1);
        expandedSlotID = t.slots[target]?.id;
        notify();
        focus(`[data-slot-toggle="${target}"]`);
      });
    });
  }
  function slotFields(slot) {
    const commonOrders = orders.filter(([v]) => ["custom", "inOrder", "seasonEpisode", "shuffle", "random", slot.order].includes(v));
    const sourceIndex = draft.entries.findIndex((e) => sameEntry(e, slot.entry));
    return `<div class="field-row"><label class="field grow"><span>What</span><select data-source>${options([["", "All channel content"], ...draft.entries.map((e, i) => [i, e.title])], slot.entry ? sourceIndex : "")}</select></label>
      ${select("order", "Order", commonOrders, slot.order)}</div>
      <div class="field-row"><label class="field"><span>When</span><select data-start>${options([["follow", "Right after the previous slot"], ["timed", "At a set time"]], slot.startMinute == null ? "follow" : "timed")}</select></label>
      ${slot.startMinute != null ? `<label class="field"><span>Time</span><input type="time" data-time value="${timeText(slot.startMinute).slice(3)}"></label>` : ""}</div>
      <div class="field-row">${select("amount", "How much", amounts, slot.amount)}${slot.amount === "count" ? number("count", "Items", slot.count, 1, 50) : slot.amount === "duration" ? number("minutes", "Minutes", slot.minutes, 15, 720) : ""}</div>
      <details data-options-id="${h(slot.id)}" ${open.has(slot.id) ? "open" : ""}><summary>More options</summary><div class="slot-fields">${select("order", "All order options", orders, slot.order)}
      ${slot.entry?.kind === "series" ? `<label class="field"><span>Season (blank = all)</span><input type="number" min="0" data-season value="${slot.season ?? ""}"></label>` : ""}${slot.startMinute != null ? check("skipIfLate", "Skip it today if the previous slot runs late", slot.skipIfLate) : ""}
      ${["duration", "untilNext"].includes(slot.amount) ? `<div class="field-row">${select("tail", "If time is left over", [["next", "Move on"], ["filler", "Play filler"], ["offAir", "Off air"]], slot.tail)}${number("discardAttempts", "Skip up to this many items to find one that fits", slot.discardAttempts, 0, 10)}</div>${check("trim", "Trim the last program to fit", slot.trim)}` : ""}
      <div class="field-row">${select("rotation", "Shows and folders", [["mix", "Mix them together"], ["ordered", "One per run · take turns in order"], ["shuffled", "One per run · take turns shuffled"]], slot.rotation)}
      ${select("guide", "Guide", [["each", "Show each item"], ["block", "One block with a title"], ["hidden", "Hide as filler"]], slot.guide)}</div>
      ${slot.guide === "block" ? `<label class="field"><span>Guide title</span><input data-field="title" value="${h(slot.title)}" maxlength="120"></label>` : ""}
      <div class="field-row">${select("filler", "Filler for this slot", [["channel", "Use channel filler"], ["folder", "Use a different folder"], ["none", "None"]], slot.filler)}${slot.filler === "folder" ? select("fillerFolder", "Folder", folderOptions(slot.fillerFolder), slot.fillerFolder || "") : ""}</div></div></details>`;
  }
  render();
  Promise.all([references.fillerFolders(), references.fillerClips()]).then(([a, b]) => {
    if (!active()) return;
    folders = a.folders;
    if (!clipQuery) clips = b.clips;
    render();
  }).catch((e) => { if (active()) toast(e.message); });
  references.playout().then((info) => {
    if (!active()) return;
    serverZone = info.timeZone;
    const parts = new Intl.DateTimeFormat("en", { timeZone: serverZone, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(new Date());
    const part = (type) => parts.find((p) => p.type === type)?.value;
    serverToday = info.today || `${part("year")}-${part("month")}-${part("day")}`;
    if (!dateInput) dateInput = serverToday;
    render();
  }).catch(() => {});
}
