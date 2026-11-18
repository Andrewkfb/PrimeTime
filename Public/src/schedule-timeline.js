// Visualize the server's forecast; never simulate scheduling or random selection in the browser.
import { api } from "./api.js";
import { entryBody } from "./entries.js";
import { escapeHTML as h } from "./main.js";

const kinds = { program: "Program", filler: "Filler", fallback: "Fallback clip", offAir: "Off air" };
const seconds = value => new Date(value).getTime() / 1000;
const duration = value => {
  const minutes = Math.round(value / 60);
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} hr${minutes % 60 ? ` ${minutes % 60} min` : ""}`;
};

// Real elapsed time preserves repeated/missing hours on DST days.
export function timelineGeometry(data) {
  const start = seconds(data.dayStart), end = seconds(data.dayEnd), span = end - start;
  const left = time => Math.max(0, Math.min(100, (time - start) / span * 100));
  const blocks = data.blocks.map((block, index) => {
    const from = Math.max(start, seconds(block.start)), through = Math.min(end, seconds(block.end));
    return { ...block, index, left: left(from), width: Math.max(0, left(through) - left(from)) };
  }).filter(block => block.width > 0);
  return { span, blocks, position: time => left(seconds(time)) };
}

export function timelineHTML(data, { dirty = false, live = false } = {}) {
  const geometry = timelineGeometry(data);
  const time = value => new Date(value).toLocaleTimeString(undefined, {
    timeZone: data.timeZone, hour: "numeric", minute: "2-digit", timeZoneName: "short",
  });
  const ticks = [];
  for (let t = seconds(data.dayStart); t < seconds(data.dayEnd); t += 2 * 3600) {
    ticks.push(`<span style="left:${geometry.position(new Date(t * 1000))}%">${h(time(t * 1000))}</span>`);
  }
  const badges = block => [kinds[block.kind] || "Program", block.trimmed ? "Cut to fit" : "",
    block.loop ? "Loops" : "", block.preserved ? "Kept when saving" : ""].filter(Boolean).join(" · ");
  return `<div class="timeline-heading"><h3>Day timeline</h3><span class="meta">${h(data.date)} · ${h(data.timeZone)} · ${duration(geometry.span)} day</span></div>
    <p class="meta">${dirty ? "Forecast of unsaved changes." : "Forecast using this channel's settings."} Select a program or a slot time to edit its slot. Striped areas have not been previewed.</p>
    ${data.historical ? '<p class="callout">This past date is reconstructed using today’s library and settings; it is not a recording of what aired.</p>' : ""}
    ${live ? '<p class="callout">This is the library fallback schedule. A live creator stream can take precedence.</p>' : ""}
    <div class="timeline-scroll" tabindex="0" aria-label="Day schedule; scroll horizontally to see all times">
      <div class="timeline-canvas"><div class="timeline-ruler">${ticks.join("")}</div>
        <div class="timeline-slots">${data.slots.filter(slot => slot.plannedStart).map(slot => `<button type="button" data-timeline-slot="${h(slot.id)}" data-timeline-template="${h(slot.templateID)}" style="left:${geometry.position(slot.plannedStart)}%" aria-label="Edit slot ${slot.number}, requested start ${h(time(slot.plannedStart))}">${slot.number}<span>${h(time(slot.plannedStart))}</span></button>`).join("")}</div>
        <div class="timeline-track">
          ${geometry.blocks.map(block => `<button type="button" class="timeline-block timeline-${["program", "filler", "fallback", "offAir"].includes(block.kind) ? block.kind : "program"}${block.trimmed ? " timeline-trimmed" : ""}${block.preserved ? " timeline-preserved" : ""}" style="left:${block.left}%;width:${block.width}%" data-timeline-block="${block.index}" aria-label="${h(`${block.title}, ${time(block.start)} to ${time(block.end)}, ${badges(block)}`)}"><b>${h(block.kind === "offAir" ? "Off air" : block.title)}</b><small>${h(time(block.start))}</small></button>`).join("")}
        </div></div></div>
    <p class="timeline-legend"><span>Programs</span><span>Filler / fallback</span><span>Off air</span><span>Cut to fit ◩</span><span>Numbered markers = requested slot starts</span></p>
    <div class="timeline-selection" data-timeline-selection><p class="meta">Select a block for its full title and times.</p></div>
    ${data.truncated ? '<p class="callout">This day contains more than 2,000 blocks. Only the first 2,000 are shown; the remaining striped area is not off air.</p>' : ""}
    ${!geometry.blocks.length ? '<p class="meta">No forecast blocks are available for this date.</p>' : ""}
    <details class="timeline-list"><summary>Program and slot times</summary>
      <ol>${geometry.blocks.map(block => `<li><button type="button" class="btn small" data-timeline-block="${block.index}">${h(time(block.start))}–${h(time(block.end))} · ${h(block.kind === "offAir" ? "Off air" : block.title)}</button> <span class="meta">${h(badges(block))}</span></li>`).join("")}</ol>
      ${data.slots.length ? `<p class="meta">Requested times follow the server’s daylight-saving rules. Slots without a requested time follow the previous slot; shuffling slots ignores requested times.</p><ul>${data.slots.map(slot => `<li><button type="button" class="btn small" data-timeline-slot="${h(slot.id)}" data-timeline-template="${h(slot.templateID)}">Slot ${slot.number}</button> ${slot.plannedStart ? `Requested ${h(time(slot.plannedStart))}` : "After previous slot"} · ${slot.actualStart ? `First forecast block ${h(time(slot.actualStart))}` : "No blocks in this forecast"}</li>`).join("")}</ul>` : ""}
    </details>`;
}

export function createScheduleTimeline(root, { getDraft, onEditSlot, onDateChange }) {
  let timer, run = 0, disposed = false, date = "", data = null, fingerprint = null;
  root.innerHTML = `<section class="panel schedule-timeline"><div class="field-row"><h2 class="grow">Schedule at a glance</h2>
    <label class="field"><span>Preview day (blank = today)</span><input type="date" data-timeline-date></label>
    <button type="button" class="btn" data-timeline-refresh>Refresh timeline</button></div><div data-timeline-body><p class="meta">Loading forecast…</p></div></section>`;
  const dateInput = root.querySelector("[data-timeline-date]"), body = root.querySelector("[data-timeline-body]");
  const active = id => !disposed && root.isConnected && run === id;
  function bind() {
    const edit = (templateID, slotID) => onEditSlot?.({ templateID, slotID, date: data.date });
    body.querySelectorAll("[data-timeline-slot]").forEach(button => button.addEventListener("click", () => edit(button.dataset.timelineTemplate, button.dataset.timelineSlot)));
    body.querySelectorAll("[data-timeline-block]").forEach(button => button.addEventListener("click", () => {
      const block = data.blocks[Number(button.dataset.timelineBlock)];
      const time = value => new Date(value).toLocaleString(undefined, { timeZone: data.timeZone, dateStyle: "medium", timeStyle: "short" });
      const out = body.querySelector("[data-timeline-selection]");
      out.innerHTML = `<b>${h(block.kind === "offAir" ? "Off air" : block.title)}</b>${block.subtitle ? `<p>${h(block.subtitle)}</p>` : ""}
        <p>${h(time(block.start))}–${h(time(block.end))} · ${h(data.timeZone)}</p>
        <p class="meta">${h(kinds[block.kind] || "Program")}${block.trimmed ? " · Cut to fit the available time" : ""}${block.loop ? " · Loops to fill the gap" : ""}${block.preserved ? " · This airing is kept when you save" : ""}</p>
        ${block.slotID && !block.preserved ? '<button type="button" class="btn" data-timeline-edit>Edit this slot</button>' : ""}`;
      out.querySelector("[data-timeline-edit]")?.addEventListener("click", () => edit(block.templateID, block.slotID));
      if (block.slotID && !block.preserved) edit(block.templateID, block.slotID);
    }));
  }
  async function load(id) {
    if (!active(id)) return;
    const draft = getDraft();
    try {
      const result = await api.timeline({ id: draft.id, orderMode: draft.orderMode, entries: draft.entries.map(entryBody),
        followCollectionOrder: draft.followCollectionOrder, programming: draft.programming, date: date || null });
      if (!active(id)) return;
      data = result;
      body.innerHTML = timelineHTML(result, { dirty: draft.dirty, live: draft.source === "live" });
      bind();
    } catch (error) {
      if (active(id)) body.innerHTML = `<p role="status">Couldn’t preview this day: ${h(error.message)}</p><p class="meta">Check the schedule settings, then use Refresh timeline to try again.</p>`;
    }
  }
  function update(options = {}) {
    if (Object.hasOwn(options, "date")) { date = options.date || ""; dateInput.value = date; }
    const draft = getDraft();
    const next = JSON.stringify([draft.id, draft.orderMode, draft.entries.map(entryBody), draft.followCollectionOrder, draft.programming, date]);
    if (!options.immediate && next === fingerprint) {
      if (data) { body.innerHTML = timelineHTML(data, { dirty: draft.dirty, live: draft.source === "live" }); bind(); }
      return;
    }
    fingerprint = next;
    data = null;
    clearTimeout(timer); const id = ++run;
    // Stale results must never look like a current forecast, including after a failed request.
    body.innerHTML = '<p class="meta" role="status">Updating forecast…</p>';
    timer = setTimeout(() => load(id), options.immediate ? 0 : 350);
  }
  dateInput.addEventListener("change", () => { update({ date: dateInput.value }); onDateChange?.(dateInput.value); });
  root.querySelector("[data-timeline-refresh]").addEventListener("click", () => update({ immediate: true }));
  update({ immediate: true });
  return { update, dispose() { disposed = true; ++run; clearTimeout(timer); } };
}
