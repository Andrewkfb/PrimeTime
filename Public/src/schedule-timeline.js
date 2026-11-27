// Visualize the server's forecast; never simulate scheduling or random selection in the browser.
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

export function timelineHTML(data, { live = false } = {}) {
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
    <p class="meta">Select a program or requested start to edit its slot. Striped areas have no forecast.</p>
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
    ${data.slots.length ? `<details class="timeline-list"><summary>Requested slot times</summary>
      <p class="meta">Slots without a requested time follow the previous slot. Shuffling slots ignores requested times.</p>
      <ul>${data.slots.map(slot => `<li><button type="button" class="btn small" data-timeline-slot="${h(slot.id)}" data-timeline-template="${h(slot.templateID)}">Slot ${slot.number}</button> ${slot.plannedStart ? `Requested ${h(time(slot.plannedStart))}` : "After previous slot"} · ${slot.actualStart ? `First forecast block ${h(time(slot.actualStart))}` : "No blocks in this forecast"}</li>`).join("")}</ul></details>` : ""}`;
}

export function createSchedulePreview(root, { trigger, getDraft, getRequest, renderList, onEditSlot, onDateChange, initialDate = "" }) {
  let date = initialDate, mode = "list", disposed = false, timer, run = 0, paint = 0;
  let fingerprint, result;
  const responses = new Map();
  root.innerHTML = `
    <div class="ch-preview-header"><h2 id="schedule-preview-title">Preview</h2><span class="spacer"></span>
      <button type="button" class="btn" data-preview-close autofocus>Close</button></div>
    <div class="ch-preview-controls">
      <div class="segmented" role="group" aria-label="Preview view">
        <button type="button" data-preview-list aria-pressed="true">List</button>
        <button type="button" data-preview-timeline aria-pressed="false">Timeline</button>
      </div>
      <label class="field"><span>Preview date (optional)</span><input type="date" data-preview-date value="${h(date)}"></label>
      <button type="button" class="btn" data-preview-refresh>Refresh</button>
    </div>
    <p class="meta ch-preview-meta" data-preview-context role="status"></p>
    <div data-preview-body></div>`;
  const input = root.querySelector("[data-preview-date]");
  const body = root.querySelector("[data-preview-body]");
  const context = root.querySelector("[data-preview-context]");
  const listButton = root.querySelector("[data-preview-list]");
  const timelineButton = root.querySelector("[data-preview-timeline]");

  function open(nextDate) {
    const opening = !root.open;
    if (opening) root.showModal();
    if (typeof nextDate === "string") setDate(nextDate);
    update({ repaint: opening, refresh: opening && !date && mode === "list" && result?.scope === "saved-upcoming" });
  }

  function setDate(nextDate) {
    if (nextDate === date) return;
    date = nextDate;
    input.value = date;
    onDateChange?.(date);
  }

  function choose(nextMode) {
    if (mode === nextMode) return;
    mode = nextMode;
    listButton.setAttribute("aria-pressed", String(mode === "list"));
    timelineButton.setAttribute("aria-pressed", String(mode === "timeline"));
    update({ repaint: true });
  }

  function selectSlot(templateID, slotID, day) {
    root.close();
    onEditSlot?.({ templateID, slotID, date: day });
  }

  function bindTimeline(data) {
    const edit = (templateID, slotID) => selectSlot(templateID, slotID, data.date);
    body.querySelectorAll("[data-timeline-slot]").forEach(button => button.addEventListener("click", () => edit(button.dataset.timelineTemplate, button.dataset.timelineSlot)));
    body.querySelectorAll("[data-timeline-block]").forEach(button => button.addEventListener("click", () => {
      const block = data.blocks[Number(button.dataset.timelineBlock)];
      if (block.slotID && !block.preserved) { edit(block.templateID, block.slotID); return; }
      const time = value => new Date(value).toLocaleString(undefined, { timeZone: data.timeZone, dateStyle: "medium", timeStyle: "short" });
      body.querySelector("[data-timeline-selection]").innerHTML =
        `<b>${h(block.kind === "offAir" ? "Off air" : block.title)}</b>${block.subtitle ? `<p>${h(block.subtitle)}</p>` : ""}
        <p>${h(time(block.start))}–${h(time(block.end))} · ${h(data.timeZone)}</p>
        <p class="meta">${h(kinds[block.kind] || "Program")}${block.trimmed ? " · Cut to fit the available time" : ""}${block.loop ? " · Loops to fill the gap" : ""}${block.preserved ? " · This airing is kept when you save" : ""}</p>`;
    }));
  }

  async function render({ data, scope, source, fallback }) {
    const revision = ++paint;
    if (!root.open || disposed) return;
    const windowLabel = scope === "day" ? data.date : "Up next";
    const sourceLabel = source === "saved" ? "Saved" : "Draft";
    const forecast = scope !== "saved-upcoming";
    context.textContent = [sourceLabel, forecast ? "Forecast" : "Scheduled", windowLabel, data.timeZone].filter(Boolean).join(" · ");
    if (mode === "timeline") {
      body.innerHTML = timelineHTML(data, { live: fallback });
      bindTimeline(data);
      return;
    }
    const html = await renderList(data, { day: scope === "day", forecast, fallback });
    if (disposed || !root.open || revision !== paint) return;
    body.innerHTML = html;
    body.querySelectorAll("[data-preview-slot]").forEach(button => button.addEventListener("click", () =>
      selectSlot(button.dataset.previewTemplate, button.dataset.previewSlot, data.date)));
  }

  function update({ immediate = true, refresh = false, repaint = false } = {}) {
    if (disposed || !root.open) return;
    const draft = getDraft();
    const request = getRequest(draft, date, mode);
    if (!refresh && request.key === fingerprint) {
      if (repaint && result) render(result);
      return;
    }
    fingerprint = request.key;
    result = null;
    clearTimeout(timer);
    const id = ++run;
    ++paint;
    context.textContent = "";
    const cached = responses.get(request.scope);
    if (!refresh && cached?.key === fingerprint) {
      result = cached;
      render(result);
      return;
    }
    responses.delete(request.scope);
    body.innerHTML = '<p class="meta" role="status">Loading schedule…</p>';
    timer = setTimeout(async () => {
      try {
        const data = await request.load();
        if (disposed || run !== id) return;
        result = { ...request, data };
        responses.set(request.scope, result);
        render(result);
      } catch (error) {
        if (disposed || run !== id) return;
        body.innerHTML = `<p role="status">Couldn’t load the preview. ${h(error.message)}</p>`;
      }
    }, immediate ? 0 : 300);
  }

  trigger.addEventListener("click", () => open());
  root.addEventListener("close", () => {
    if (!disposed && document.activeElement === document.body) trigger.focus();
  });
  root.querySelector("[data-preview-close]").addEventListener("click", () => root.close());
  root.querySelector("[data-preview-refresh]").addEventListener("click", () => update({ refresh: true }));
  listButton.addEventListener("click", () => choose("list"));
  timelineButton.addEventListener("click", () => choose("timeline"));
  input.addEventListener("change", () => { setDate(input.value); update(); });
  return { open, update, dispose() { disposed = true; ++run; clearTimeout(timer); if (root.open) root.close(); } };
}
