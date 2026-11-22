// Web guide preview: the next 24 hours from the current half hour.
import { api } from "./api.js";
import { escapeHTML as h, formatTime, formatRuntime } from "./main.js";
import { openDrawer } from "./library.js";

const PX_PER_MINUTE = 4;
const HOURS = 24;

export function renderGuide(view, query) {
  const state = { filter: query.get("filter") || "all", data: null, groups: [], disposed: false, timer: null, refreshTimer: null, loadRun: 0 };
  let start = halfHour(new Date());
  let end = new Date(start.getTime() + HOURS * 3600_000);

  view.innerHTML = `
    <div class="page-head"><h1>Guide</h1><span class="meta" id="guide-period">Next 24 hours</span><span class="spacer"></span>
      <select id="guide-filter" aria-label="Filter channels"></select>
      <button type="button" class="btn" id="back-to-now">Back to now</button></div>
    <div class="guide" id="guide"><p class="empty">Loading…</p></div>
    <div class="popover" id="popover" hidden></div>`;
  view.querySelector("#guide-filter").addEventListener("change", (e) => {
    state.filter = e.target.value;
    history.replaceState(null, "", "#/guide" + (state.filter !== "all" ? `?filter=${state.filter}` : ""));
    load();
  });
  view.querySelector("#back-to-now").addEventListener("click", scrollToNow);
  document.addEventListener("click", closePopoverOutside);
  load();
  // Keep the now line moving.
  state.timer = setInterval(placeNowLine, 30_000);
  state.refreshTimer = setInterval(() => load(true), 60_000);

  async function load(preserveScroll = false) {
    const run = ++state.loadRun;
    const nextStart = halfHour(new Date());
    const nextEnd = new Date(nextStart.getTime() + HOURS * 3600_000);
    const params = { from: nextStart.toISOString(), to: nextEnd.toISOString(), includeTimeZone: "1" };
    if (state.filter === "favorites") params.favorites = "1";
    else if (state.filter !== "all") params.group = state.filter;
    try {
      const [guide, channels] = await Promise.all([api.guide(params), api.channels()]);
      if (state.disposed || run !== state.loadRun) return;
      const shiftedMinutes = (nextStart.getTime() - start.getTime()) / 60_000;
      start = nextStart;
      end = nextEnd;
      state.data = guide;
      view.querySelector("#guide-period").textContent = guide.timeZone ? `Next 24 hours · ${guide.timeZone}` : "Next 24 hours";
      state.groups = channels.groups;
      renderFilter(channels);
      renderGrid(preserveScroll, shiftedMinutes);
    } catch (error) {
      if (!state.disposed && run === state.loadRun && !state.data) {
        document.getElementById("guide").innerHTML = `<p class="empty">${h(error.message)}</p>`;
      }
    }
  }

  function renderFilter(channels) {
    const favorites = channels.channels.filter((c) => c.favorite).length;
    const options = [["all", `All (${channels.channels.length})`], ["favorites", `★ Favorites (${favorites})`],
      ...channels.groups.map((g) => [String(g.id), `${g.name} (${g.channelCount})`])];
    document.getElementById("guide-filter").innerHTML = options.map(([v, l]) =>
      `<option value="${v}" ${v === state.filter ? "selected" : ""}>${h(l)}</option>`).join("");
  }

  function renderGrid(preserveScroll = false, shiftedMinutes = 0) {
    const el = document.getElementById("guide");
    const scroll = preserveScroll ? el.querySelector("#guide-scroll") : null;
    const previousScroll = scroll ? { left: scroll.scrollLeft, top: scroll.scrollTop } : null;
    const { channels } = state.data;
    if (!channels.length) {
      el.innerHTML = `<p class="empty">${state.filter === "favorites" ? "No favorite channels yet. Star a channel in its editor."
        : state.filter === "all" ? `No channels yet. <a href="#/channels/new">Create one</a>.` : "No channels in this group."}</p>`;
      return;
    }
    const width = HOURS * 60 * PX_PER_MINUTE;
    const ticks = [];
    const { timeZone } = state.data;
    const dayFormat = new Intl.DateTimeFormat(undefined, { timeZone, weekday: "short", month: "short", day: "numeric" });
    let previousDay;
    for (let t = start.getTime(); t < end.getTime(); t += 1800_000) {
      const date = new Date(t);
      const x = ((t - start.getTime()) / 60_000) * PX_PER_MINUTE;
      const day = dayFormat.format(date);
      const dayLabel = day !== previousDay ? `<span class="day">${h(day)}</span>` : "";
      previousDay = day;
      ticks.push(`<div class="tick" style="left:${x}px">${dayLabel}${h(formatTime(date, timeZone))}</div>`);
    }
    el.innerHTML = `
      <div class="guide-scroll" id="guide-scroll">
        <div class="guide-inner" style="width:calc(${width}px + var(--col))">
          <div class="guide-ruler"><div class="corner"></div><div class="ticks" style="width:${width}px">${ticks.join("")}</div></div>
          ${channels.map((row) => `
            <div class="guide-row">
              <a class="guide-channel" href="#/channels/${row.channel.id}" title="Edit channel">
                <img src="${h(row.channel.logoURL)}" alt="" class="logo-sm"><span class="num">${row.channel.number}</span>
                <span class="name">${h(row.channel.name)}</span>${row.channel.favorite ? `<span class="star">★</span>` : ""}</a>
              <div class="guide-airings" style="width:${width}px">
                ${row.airings.length ? row.airings.map((a) => airingHTML(a)).join("") : `<div class="airing off-air" style="left:0;width:${width}px">Nothing scheduled</div>`}
              </div>
            </div>`).join("")}
          <div class="now-line" id="now-line"></div>
        </div>
      </div>`;
    el.querySelectorAll("[data-airing]").forEach((node) => node.addEventListener("click", (event) => {
      event.stopPropagation();
      showPopover(node, Number(node.dataset.channel), Number(node.dataset.airing));
    }));
    placeNowLine();
    if (previousScroll == null) scrollToNow();
    else {
      const refreshed = el.querySelector("#guide-scroll");
      refreshed.scrollLeft = previousScroll.left - shiftedMinutes * PX_PER_MINUTE;
      refreshed.scrollTop = previousScroll.top;
    }
  }

  function airingHTML(a) {
    const s = Math.max(new Date(a.start).getTime(), start.getTime());
    const e = Math.min(new Date(a.end).getTime(), end.getTime());
    const left = ((s - start.getTime()) / 60_000) * PX_PER_MINUTE;
    const width = Math.max(2, ((e - s) / 60_000) * PX_PER_MINUTE - 2);
    const live = new Date(a.start).getTime() <= Date.now() && new Date(a.end).getTime() > Date.now();
    return `<button type="button" class="airing ${live ? "live" : ""} ${a.airingKind === "live" ? "creator-live" : ""}" style="left:${left}px;width:${width}px" data-airing="${a.id}" data-channel="${a.channelID}"
      title="${h(a.title)}"><b>${h(a.title)}</b><span>${a.airingKind === "live" ? "Live now" : h(formatTime(a.start, state.data.timeZone))}${a.subtitle && a.airingKind !== "live" ? " · " + h(a.subtitle) : ""}</span></button>`;
  }

  function placeNowLine() {
    const line = document.getElementById("now-line");
    if (!line) return;
    const column = document.querySelector(".guide-channel")?.offsetWidth ?? 200;
    const x = column + ((Date.now() - start.getTime()) / 60_000) * PX_PER_MINUTE;
    line.style.left = `${x}px`;
  }

  function scrollToNow() {
    const scroll = document.getElementById("guide-scroll");
    if (!scroll) return;
    const x = ((Date.now() - start.getTime()) / 60_000) * PX_PER_MINUTE;
    scroll.scrollTo({ left: Math.max(0, x - 120), behavior: "smooth" });
  }

  function showPopover(node, channelID, airingID) {
    const row = state.data.channels.find((r) => r.channel.id === channelID);
    const airing = row?.airings.find((a) => a.id === airingID);
    if (!airing) return;
    const popover = document.getElementById("popover");
    const rect = node.getBoundingClientRect();
    popover.innerHTML = `
      <div class="popover-head">${airing.imageURL ? `<img src="${h(airing.imageURL)}?h=160" alt="">` : ""}
        <div><b>${h(airing.title)}</b>${airing.subtitle ? `<div class="meta">${h(airing.subtitle)}</div>` : ""}
        <div class="meta">${row.channel.number} ${h(row.channel.name)} · ${airing.airingKind === "live" ? "Live now" : `${h(formatTime(airing.start, state.data.timeZone))}–${h(formatTime(airing.end, state.data.timeZone))} · ${formatRuntime((new Date(airing.end) - new Date(airing.start)) * 10_000)}`}</div></div></div>
      ${airing.overview ? `<p class="clamp">${h(airing.overview)}</p>` : ""}
      <div class="actions"><a class="btn" href="#/channels/${channelID}">Edit channel</a>
        ${airing.itemID > 0 ? `<button type="button" class="btn" id="item-details">Item details</button>` : ""}</div>`;
    popover.hidden = false;
    const top = Math.min(window.innerHeight - popover.offsetHeight - 12, rect.bottom + 6);
    const left = Math.min(window.innerWidth - popover.offsetWidth - 12, Math.max(12, rect.left));
    popover.style.top = `${Math.max(12, top)}px`;
    popover.style.left = `${left}px`;
    popover.querySelector("#item-details")?.addEventListener("click", () => {
      popover.hidden = true;
      openDrawer(airing.kind, airing.itemID);
    });
  }

  function closePopoverOutside(event) {
    const popover = document.getElementById("popover");
    if (popover && !popover.hidden && !popover.contains(event.target)) popover.hidden = true;
  }

  return () => {
    state.disposed = true;
    clearInterval(state.timer);
    clearInterval(state.refreshTimer);
    document.removeEventListener("click", closePopoverOutside);
  };
}

function halfHour(date) {
  return new Date(Math.floor(date.getTime() / 1800_000) * 1800_000);
}
