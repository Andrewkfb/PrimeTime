// Compact month calendar for Programmed channels: which day plan wins each server-local date.
//
// Matching mirrors the server exactly (Sources/PrimeTimeServer/Programming/ChannelProgramming.swift):
// - `ChannelProgramming.template(on:)`: the first dated override whose `date` equals the server-local
//   YYYY-MM-DD wins; otherwise the first recurring template (in array order) whose `matches` is true.
// - `DayTemplate.matches`: everyDay; weekdays = Mon–Fri (2...6); weekends = Sun/Sat (1, 7); chosen =
//   `days` contains the Sunday = 1 weekday; yearly = zero-padded "MM-DD" string comparison, inclusive,
//   wrapping past New Year when dateStart > dateEnd.
// - An override applies to its exact date only, including dates that have passed (shown as Expired).
// Only pure date matching is duplicated here. Slot times, cursors and airings stay on the server; use
// `onPreviewDate` for those. Date arithmetic uses date-only UTC values, so the browser's own timezone
// never changes which server-local date a cell represents.
//
// Integration: renderDayPlanCalendar(root, { programming, today, timeZone, selectedDate, key,
//   onSelectDate, onEditPlan, onPreviewDate }). Call it again whenever the draft changes; it never
// mutates `programming`. See the function comment for details.

const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const ALL_DAYS = [1, 2, 3, 4, 5, 6, 7];
const MATCH_LABELS = { everyDay: "Every day", weekdays: "Weekdays", weekends: "Weekends", chosen: "Chosen days", yearly: "Yearly date range" };

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const pad = (n, width = 2) => String(n).padStart(width, "0");

// ---------------------------------------------------------------- pure date helpers

/** Date-only UTC value; setUTCFullYear avoids Date.UTC's 1900 offset for years below 100. */
function utcDate(year, month, day) {
  const d = new Date(0);
  d.setUTCFullYear(year, month - 1, day);
  return d;
}

const keyOf = (d) => `${pad(d.getUTCFullYear(), 4)}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;

/** Parses YYYY-MM-DD with the server's `validDate` rules (1–9999, real calendar day). */
export function parseDateKey(value) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value ?? ""));
  if (!m) return null;
  const [year, month, day] = [Number(m[1]), Number(m[2]), Number(m[3])];
  if (year < 1 || month < 1 || month > 12 || day < 1 || day > 31) return null;
  return keyOf(utcDate(year, month, day)) === value ? { year, month, day } : null;
}

export function addDays(key, count) {
  const p = parseDateKey(key);
  if (!p) return null;
  return keyOf(utcDate(p.year, p.month, p.day + count));
}

/** Calendar weekday with the server's convention: Sunday = 1 … Saturday = 7. */
export function weekdayOf(key) {
  const p = parseDateKey(key);
  return p ? utcDate(p.year, p.month, p.day).getUTCDay() + 1 : null;
}

export function daysInMonth(year, month) {
  return utcDate(year, month + 1, 0).getUTCDate();
}

/** Foundation `date(byAdding: .year, value: 1)`: Feb 29 becomes Feb 28 in a common year. */
export function addOneYear(key) {
  const p = parseDateKey(key);
  if (!p) return null;
  return `${pad(p.year + 1, 4)}-${pad(p.month)}-${pad(Math.min(p.day, daysInMonth(p.year + 1, p.month)))}`;
}

/** Today's YYYY-MM-DD in an IANA timezone, or null when the zone is unknown. */
export function todayInZone(timeZone, now = new Date()) {
  if (!timeZone) return null;
  try {
    const parts = new Intl.DateTimeFormat("en", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(now);
    const part = (type) => parts.find((x) => x.type === type)?.value;
    const key = `${pad(part("year"), 4)}-${part("month")}-${part("day")}`;
    return parseDateKey(key) ? key : null;
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------- pure matching helpers

/** `DayTemplate.matches` for a server-local date key. Missing fields use the server struct defaults. */
export function planMatches(template, key) {
  const p = parseDateKey(key);
  if (!p || !template) return false;
  const weekday = weekdayOf(key);
  switch (template.match ?? "everyDay") {
    case "everyDay": return true;
    case "weekdays": return weekday >= 2 && weekday <= 6;
    case "weekends": return weekday === 1 || weekday === 7;
    case "chosen": return (template.days ?? []).includes(weekday);
    case "yearly": {
      const md = `${pad(p.month)}-${pad(p.day)}`;
      const start = template.dateStart ?? "12-01", end = template.dateEnd ?? "12-24";
      return start <= end ? md >= start && md <= end : md >= start || md <= end;
    }
    default: return false;
  }
}

/**
 * `ChannelProgramming.template(on:)` with an explanation. Returns
 * { date, weekday, override, overrideIndex, duplicateOverrides, matches: [templateIndex…],
 *   winner: { kind: "override", date, name } | { kind: "template", id, index, name } | null }.
 */
export function resolveDay(programming, key) {
  const templates = programming?.templates ?? [], overrides = programming?.overrides ?? [];
  const overrideIndex = overrides.findIndex((o) => o?.date === key);
  const override = overrideIndex >= 0 ? overrides[overrideIndex] : null;
  const matches = templates.flatMap((t, i) => (planMatches(t, key) ? [i] : []));
  let winner = null;
  if (override) winner = { kind: "override", date: key, name: override.template?.name || "Special day" };
  else if (matches.length) {
    const t = templates[matches[0]];
    winner = { kind: "template", id: t.id, index: matches[0], name: t.name || `Day plan ${matches[0] + 1}` };
  }
  return {
    date: key, weekday: weekdayOf(key), override, overrideIndex, matches, winner,
    duplicateOverrides: override ? overrides.filter((o) => o?.date === key).length - 1 : 0,
  };
}

/** Days the weekday-based match covers; null for yearly (it depends on the date, not the weekday). */
function weekdaySet(template) {
  switch (template?.match ?? "everyDay") {
    case "everyDay": return ALL_DAYS;
    case "weekdays": return [2, 3, 4, 5, 6];
    case "weekends": return [1, 7];
    case "chosen": return ALL_DAYS.filter((d) => (template.days ?? []).includes(d));
    default: return null;
  }
}

/**
 * Proof that a recurring plan can never win on any date, or null when no proof is found.
 * Only weekday coverage is used: earlier Every day / Weekdays / Weekends / Chosen plans whose weekdays
 * include every weekday this plan matches. A valid yearly date falls on every weekday over the years,
 * so a yearly plan is proven unreachable only when earlier plans cover all seven weekdays.
 * Dated overrides never make a recurring plan win, so they do not affect the proof.
 */
export function neverWinsProof(templates, index) {
  const t = templates[index];
  if (!t) return null;
  const own = weekdaySet(t);
  if (own && own.length === 0) return { reason: "noDays", by: [] };
  const needed = own ?? (t.match === "yearly" ? ALL_DAYS : null);
  if (!needed) return null;
  const covered = new Set(), by = [];
  for (const earlier of templates.slice(0, index)) {
    const set = weekdaySet(earlier);
    if (!set) continue;
    if (set.some((d) => needed.includes(d) && !covered.has(d))) by.push(earlier);
    set.forEach((d) => covered.add(d));
  }
  return needed.every((d) => covered.has(d)) ? { reason: "shadowed", by } : null;
}

/**
 * Month summary: every day resolved, plus per-plan counts for this displayed month only.
 * plans[i] = { wins, matchedButLost, proof }; specialDays = override dates in the month.
 */
export function summarizeMonth(programming, year, month) {
  const templates = programming?.templates ?? [];
  const days = [];
  for (let d = 1; d <= daysInMonth(year, month); d++) days.push(resolveDay(programming, `${pad(year, 4)}-${pad(month)}-${pad(d)}`));
  const plans = templates.map((_, i) => ({
    wins: days.filter((r) => r.winner?.kind === "template" && r.winner.index === i).length,
    matchedButLost: days.filter((r) => r.matches.includes(i) && !(r.winner?.kind === "template" && r.winner.index === i)).length,
    proof: neverWinsProof(templates, i),
  }));
  return { year, month, days, plans, offAir: days.filter((r) => !r.winner).length, specialDays: days.filter((r) => r.override).length };
}

// ---------------------------------------------------------------- text

const monthDayText = (md) => {
  const m = /^(\d{2})-(\d{2})$/.exec(md ?? "");
  return m && MONTHS[Number(m[1]) - 1] ? `${MONTHS[Number(m[1]) - 1].slice(0, 3)} ${Number(m[2])}` : String(md ?? "");
};

export function longDate(key) {
  const p = parseDateKey(key);
  return p ? `${WEEKDAYS[weekdayOf(key) - 1]}, ${MONTHS[p.month - 1]} ${p.day}, ${p.year}` : String(key ?? "");
}

/** How a plan's rule applies to a date, e.g. "Weekdays (Mon–Fri): Saturday is not a weekday." */
export function matchReason(template, key) {
  const p = parseDateKey(key), dayName = WEEKDAYS[weekdayOf(key) - 1], hit = planMatches(template, key);
  switch (template?.match ?? "everyDay") {
    case "everyDay": return "Every day: matches every date.";
    case "weekdays": return `Weekdays (Mon–Fri): ${dayName} ${hit ? "is" : "is not"} a weekday.`;
    case "weekends": return `Weekends (Sat–Sun): ${dayName} ${hit ? "is" : "is not"} a weekend day.`;
    case "chosen": {
      const chosen = ALL_DAYS.filter((d) => (template.days ?? []).includes(d)).map((d) => WEEKDAYS[d - 1].slice(0, 3));
      return `Chosen days (${chosen.join(", ") || "none"}): ${hit ? "includes" : "does not include"} ${dayName}.`;
    }
    case "yearly": {
      const start = template.dateStart ?? "12-01", end = template.dateEnd ?? "12-24";
      const wraps = start > end ? ", wraps past New Year" : "";
      return `Yearly ${monthDayText(start)} – ${monthDayText(end)} (inclusive${wraps}): ${MONTHS[p.month - 1].slice(0, 3)} ${p.day} is ${hit ? "inside" : "outside"} the range.`;
    }
    default: return "Unknown rule: never matches.";
  }
}

// ---------------------------------------------------------------- rendering

// Retained per mount element, or per `key` when the parent recreates the mount element on each render.
const rootState = new WeakMap();
const keyedState = new Map();

function stateFor(root, key) {
  let state = (key != null && keyedState.get(String(key))) || rootState.get(root);
  if (!state) state = { selected: null, view: null, propSelected: undefined };
  rootState.set(root, state);
  if (key != null) {
    keyedState.delete(String(key));
    keyedState.set(String(key), state);
    while (keyedState.size > 20) keyedState.delete(keyedState.keys().next().value);
  }
  return state;
}

/**
 * Renders the calendar into `root` (replacing its contents) and binds its controls.
 *
 * options:
 * - programming: the channel's current programming draft ({ mode, templates, overrides }). Read only.
 * - today: the server's local date "YYYY-MM-DD" (`api.playout().today`). Marks today/past/expired.
 * - timeZone: the server's IANA zone (`api.playout().timeZone`). Shown, and used for today when `today` is absent.
 * - selectedDate: optional "YYYY-MM-DD"; adopted whenever it changes between calls. Otherwise selection is internal.
 * - key: optional stable id (for example the channel id) that keeps selection/month when `root` is a new element.
 * - onSelectDate(date): a date was chosen in the calendar.
 * - onEditPlan(target): { kind: "template", id, index } or { kind: "override", date }.
 * - onPreviewDate(date): preview the server schedule for this date (disabled beyond one year ahead).
 *
 * Returns { selectedDate, month: "YYYY-MM" }.
 */
export function renderDayPlanCalendar(root, options = {}) {
  const { programming = {}, timeZone = "", selectedDate, key } = options;
  const today = parseDateKey(options.today) ? options.today : todayInZone(timeZone);
  const state = stateFor(root, key);
  state.root = root; state.options = options; state.today = today;

  if (selectedDate !== state.propSelected) {
    state.propSelected = selectedDate;
    if (parseDateKey(selectedDate)) { state.selected = selectedDate; state.view = null; }
  }
  if (!parseDateKey(state.selected)) {
    // Without a server date, start on the browser's date; only the initially displayed month depends on it.
    const now = new Date();
    state.selected = today || keyOf(utcDate(now.getFullYear(), now.getMonth() + 1, now.getDate()));
  }
  if (!state.view) { const p = parseDateKey(state.selected); state.view = { year: p.year, month: p.month }; }

  draw(state);
  return { selectedDate: state.selected, month: `${pad(state.view.year, 4)}-${pad(state.view.month)}` };
}

function draw(state) {
  const { root, options, today } = state;
  const programming = options.programming ?? {};
  const zone = options.timeZone ? esc(options.timeZone) : "the server's local timezone";
  if ((programming.mode ?? "simple") !== "programmed") {
    root.innerHTML = `<div class="dpc"><p class="meta">The day plan calendar applies to Programmed schedules.</p></div>`;
    return;
  }
  const { year, month } = state.view;
  const summary = summarizeMonth(programming, year, month);
  const templates = programming.templates ?? [];
  const leading = weekdayOf(`${pad(year, 4)}-${pad(month)}-01`) - 1;
  const selectedInView = summary.days.some((d) => d.date === state.selected);
  const focusable = selectedInView ? state.selected : summary.days[0].date;

  const cell = (r) => {
    const p = parseDateKey(r.date), w = r.winner;
    const cls = ["dpc-day", w ? (w.kind === "override" ? "dpc-special" : `dpc-p${w.index % 8}`) : "dpc-none"];
    if (r.date === today) cls.push("dpc-today");
    if (today && r.date < today) cls.push("dpc-past");
    if (r.date === state.selected) cls.push("dpc-selected");
    const label = w ? (w.kind === "override" ? `Special: ${w.name}` : w.name) : "Off air";
    const aria = `${longDate(r.date)}: ${w ? (w.kind === "override" ? `special day, ${w.name}` : w.name) : "no day plan matches, off air"}${r.date === today ? ", today" : ""}`;
    return `<button type="button" class="${cls.join(" ")}" data-day="${r.date}" tabindex="${r.date === focusable ? "0" : "-1"}" aria-pressed="${r.date === state.selected}" aria-label="${esc(aria)}"><span class="dpc-num">${p.day}</span><span class="dpc-plan">${esc(label)}</span></button>`;
  };

  const planRow = (t, i) => {
    const s = summary.plans[i];
    let status;
    if (s.proof?.reason === "noDays") status = `<span class="badge slow">Never wins</span> No days are chosen.`;
    else if (s.proof) status = `<span class="badge slow">Never wins</span> Earlier plans (${esc(s.proof.by.map((x) => x.name || "untitled").join(", "))}) match every day it does.`;
    else if (s.wins) status = `Wins ${s.wins} day${s.wins === 1 ? "" : "s"} this month.`;
    else status = `<span class="badge slow">No wins this month</span>${s.matchedButLost ? ` Matches ${s.matchedButLost} day${s.matchedButLost === 1 ? "" : "s"}, but another plan or special day comes first.` : " Does not match any day this month."}`;
    return `<li class="dpc-plan-row"><span class="dpc-swatch dpc-p${i % 8}" aria-hidden="true"></span><span class="grow"><b>${i + 1}. ${esc(t.name || `Day plan ${i + 1}`)}</b> <span class="meta">${esc(MATCH_LABELS[t.match ?? "everyDay"] ?? "Unknown rule")}</span><br><span class="dpc-status">${status}</span></span></li>`;
  };

  root.innerHTML = `<section class="dpc" aria-label="Day plan calendar">
    <div class="dpc-head">
      <button type="button" class="btn small" data-dpc-nav="-1" aria-label="Previous month">‹</button>
      <h4 class="dpc-title" aria-live="polite">${MONTHS[month - 1]} ${year}</h4>
      <button type="button" class="btn small" data-dpc-nav="1" aria-label="Next month">›</button>
      ${today ? `<button type="button" class="btn small" data-dpc-today>Today</button>` : ""}
    </div>
    <p class="meta dpc-zone">Server dates in ${zone}.${today ? "" : " The server's date is not known yet, so today and past dates are not marked."} ${summary.offAir ? `<b class="dpc-warn">${summary.offAir} day${summary.offAir === 1 ? "" : "s"} this month match no day plan and will be off air.</b>` : ""}</p>
    <div class="dpc-grid" role="group" aria-label="${MONTHS[month - 1]} ${year}">
      ${WEEKDAYS.map((d) => `<span class="dpc-wd" aria-hidden="true">${d.slice(0, 3)}</span>`).join("")}
      ${leading ? `<span class="dpc-blank" style="grid-column: span ${leading}"></span>` : ""}
      ${summary.days.map(cell).join("")}
    </div>
    ${selectedInView ? detail(state, programming) : `<p class="meta dpc-detail">Selected ${esc(longDate(state.selected))} is in another month.</p>`}
    <h4 class="dpc-subhead">Day plans in ${MONTHS[month - 1]} ${year}</h4>
    <ol class="dpc-plans">${templates.map(planRow).join("")}${summary.specialDays ? `<li class="dpc-plan-row"><span class="dpc-swatch dpc-special" aria-hidden="true"></span><span class="grow"><b>Special days</b><br><span class="dpc-status">${summary.specialDays} this month; each wins only on its date.</span></span></li>` : ""}</ol>
  </section>`;
  bind(state);
}

function detail(state, programming) {
  const { today } = state, key = state.selected;
  const r = resolveDay(programming, key), templates = programming.templates ?? [];
  const past = today && key < today;
  const w = r.winner;
  let headline;
  if (w?.kind === "override") headline = `Special day <b>${esc(w.name)}</b> wins: a special day takes priority over every day plan on its date.`;
  else if (w) headline = `<b>${esc(w.name)}</b> wins: it is the first day plan in the list that matches.`;
  else headline = `<b class="dpc-warn">No day plan matches. This date is off air.</b>`;

  const rows = [];
  rows.push(`<li class="${r.override ? "dpc-win" : "dpc-miss"}"><b>Special day</b>: ${r.override
    ? `${esc(r.override.template?.name || "Special day")} ${past ? `<span class="badge slow">Expired</span> ` : ""}— wins.${r.duplicateOverrides ? ` ${r.duplicateOverrides} more special day${r.duplicateOverrides === 1 ? "" : "s"} for this date ${r.duplicateOverrides === 1 ? "is" : "are"} ignored; the server uses the first.` : ""}`
    : "none for this date."}</li>`);
  templates.forEach((t, i) => {
    const hit = r.matches.includes(i);
    let outcome;
    if (!hit) outcome = "Doesn't match.";
    else if (w?.kind === "override") outcome = "Matches, but the special day wins.";
    else if (w?.index === i) outcome = "Matches — wins.";
    else outcome = `Matches, but ${esc(w.name)} comes first.`;
    rows.push(`<li class="${hit && w?.kind === "template" && w.index === i ? "dpc-win" : hit ? "dpc-lost" : "dpc-miss"}"><b>${i + 1}. ${esc(t.name || `Day plan ${i + 1}`)}</b>: ${esc(matchReason(t, key))} ${outcome}</li>`);
  });

  const latest = today ? addOneYear(today) : null;
  const tooFar = latest && key > latest;
  const notes = [];
  if (past) notes.push(r.override ? "This special day has passed. It applied only on this date and never repeats." : "This date has passed. It is shown with the current draft's plans; what actually aired is not reconstructed here.");
  if (past) notes.push("A preview of a past date is a fresh forecast, not a playback record.");
  if (tooFar) notes.push("Preview is available up to one year ahead.");

  const edit = w ? `<button type="button" class="btn small" data-dpc-edit>Edit ${esc(w.kind === "override" ? "special day" : w.name)}</button>` : "";
  const preview = `<button type="button" class="btn small" data-dpc-preview${tooFar ? " disabled" : ""}>Preview this date</button>`;
  return `<div class="dpc-detail" aria-live="polite">
    <h4>${esc(longDate(key))}${key === today ? ` <span class="badge ok">Today</span>` : past ? ` <span class="badge unchecked">Past</span>` : ""}</h4>
    <p>${headline}</p>
    <p class="meta">Precedence: a special day for the date, then day plans from the top of the list.</p>
    <ol class="dpc-precedence">${rows.join("")}</ol>
    ${notes.map((n) => `<p class="meta">${n}</p>`).join("")}
    <div class="field-row">${edit}${preview}</div>
  </div>`;
}

function bind(state) {
  const { root } = state;
  const all = (sel) => root.querySelectorAll(sel);
  all("[data-day]").forEach((b) => {
    b.addEventListener("click", () => select(state, b.dataset.day));
    b.addEventListener("keydown", (e) => {
      const steps = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };
      let next = null;
      if (e.key in steps) next = addDays(b.dataset.day, steps[e.key]);
      else if (e.key === "PageUp" || e.key === "PageDown") next = shiftMonth(b.dataset.day, e.key === "PageUp" ? -1 : 1);
      if (!next) return;
      e.preventDefault?.();
      select(state, next);
    });
  });
  all("[data-dpc-nav]").forEach((b) => b.addEventListener("click", () => {
    const delta = Number(b.dataset.dpcNav);
    let { year, month } = state.view;
    month += delta;
    if (month < 1) { month = 12; year -= 1; } else if (month > 12) { month = 1; year += 1; }
    if (year < 1 || year > 9999) return;
    state.view = { year, month };
    draw(state);
    refocus(state, `[data-dpc-nav="${delta}"]`);
  }));
  root.querySelector("[data-dpc-today]")?.addEventListener("click", () => select(state, state.today, "[data-dpc-today]"));
  root.querySelector("[data-dpc-edit]")?.addEventListener("click", () => {
    const w = resolveDay(state.options.programming, state.selected).winner;
    if (!w) return;
    state.options.onEditPlan?.(w.kind === "override" ? { kind: "override", date: w.date } : { kind: "template", id: w.id, index: w.index });
  });
  root.querySelector("[data-dpc-preview]")?.addEventListener("click", () => state.options.onPreviewDate?.(state.selected));
}

function shiftMonth(key, delta) {
  const p = parseDateKey(key);
  let year = p.year, month = p.month + delta;
  if (month < 1) { month = 12; year -= 1; } else if (month > 12) { month = 1; year += 1; }
  if (year < 1 || year > 9999) return null;
  return `${pad(year, 4)}-${pad(month)}-${pad(Math.min(p.day, daysInMonth(year, month)))}`;
}

function select(state, key, focusSelector) {
  const p = parseDateKey(key);
  if (!p) return;
  const changed = state.selected !== key;
  state.selected = key;
  state.view = { year: p.year, month: p.month };
  draw(state);
  if (changed) state.options.onSelectDate?.(key);
  // One focus move per user action, inside whichever root is current (the parent may have re-rendered).
  refocus(state, focusSelector || `[data-day="${key}"]`);
}

function refocus(state, selector) {
  const target = state.root?.querySelector?.(selector);
  if (target && target.isConnected !== false && typeof target.focus === "function") target.focus();
}
