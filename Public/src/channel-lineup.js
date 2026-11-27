import { api } from "./api.js";
import { escapeHTML as h, toast, navigate } from "./main.js";
import { openModal, closeModal } from "./picker.js";

const LOW_SCHEDULE = 2 * 86_400;

export function renderChannelLineup(el, data, { memory, isDisposed, isDirty, resumeDraft, onRenumber, showRenumber }) {
  el.innerHTML = `
    <div class="field-row lineup-tools">
      <label class="field grow"><span>Search channels</span><input type="search" id="lineup-search" placeholder="Name or number" value="${h(memory.search)}"></label>
      <label class="field"><span>Group</span><select id="lineup-filter"></select></label>
      <button type="button" class="btn" id="lineup-refresh">Refresh lineup</button>
    </div>
    ${resumeDraft ? '<p><a class="btn small" href="#/channels/new">Resume new channel draft</a></p>' : ""}
    <p class="meta" id="lineup-count" role="status"></p>
    <p class="meta" id="lineup-error" role="status" hidden></p>
    <div id="lineup-rows"></div>
    <details class="panel lineup-renumber" id="lineup-renumber"${showRenumber ? " open" : ""}>
      <summary>Renumber channels</summary>
      <div id="lineup-renumber-form"></div>
    </details>`;
  const search = el.querySelector("#lineup-search");
  const filter = el.querySelector("#lineup-filter");
  const rows = el.querySelector("#lineup-rows");
  const refresh = el.querySelector("#lineup-refresh");
  const error = el.querySelector("#lineup-error");
  search.addEventListener("input", () => { memory.search = search.value; renderRows(); });
  filter.addEventListener("change", () => { memory.filter = filter.value; renderRows(); });
  refresh.addEventListener("click", refreshLineup);
  initFilters();
  renderRows();
  renderRenumberForm();
  if (memory.returnTo != null) {
    const prior = rows.querySelector(`[data-open-channel="${memory.returnTo}"]`);
    const viewport = rows.querySelector("[data-lineup-viewport]");
    if (viewport) viewport.scrollLeft = memory.scrollLeft;
    (prior || search).focus?.({ preventScroll: true });
    if (typeof window !== "undefined") window.scrollTo(0, memory.scroll);
    memory.returnTo = null;
  }
  if (showRenumber) el.querySelector("#lineup-renumber").scrollIntoView?.();

  function initFilters() {
    const allowed = ["all", "favorites", ...data.groups.map((group) => String(group.id))];
    if (!allowed.includes(memory.filter)) memory.filter = "all";
    filter.innerHTML = `<option value="all"${memory.filter === "all" ? " selected" : ""}>All channels</option>
      <option value="favorites"${memory.filter === "favorites" ? " selected" : ""}>Favorites</option>
      ${data.groups.map(({ id, name }) => `<option value="${id}"${memory.filter === String(id) ? " selected" : ""}>${h(name)}</option>`).join("")}`;
    filter.value = memory.filter;
  }

  function renderRows() {
    const query = memory.search.trim().toLowerCase();
    const matching = data.channels.filter(({ channel }) => {
      if (memory.filter === "favorites" && !channel.favorite) return false;
      if (!["all", "favorites"].includes(memory.filter) && !channel.groupIDs.includes(Number(memory.filter))) return false;
      return !query || channel.name.toLowerCase().includes(query) || String(channel.number).startsWith(query);
    });
    el.querySelector("#lineup-count").textContent = `${matching.length} of ${data.channels.length} channels`;
    const groupNames = new Map(data.groups.map(({ id, name }) => [id, name]));
    rows.innerHTML = matching.length ? `
      <div class="table-wrap" data-lineup-viewport><table class="lineup-table">
        <thead><tr><th scope="col">Channel</th><th scope="col">Groups</th><th scope="col">Entries</th><th scope="col">Now airing</th><th scope="col">Schedule health</th><th scope="col">Actions</th></tr></thead>
        <tbody>${matching.map((row) => rowHTML(row, groupNames)).join("")}</tbody>
      </table></div>` : '<p class="empty">No channels match.</p>';
    rows.querySelectorAll("[data-open-channel]").forEach((link) =>
      link.addEventListener("click", (event) => {
        if (!event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) rememberPosition(Number(link.dataset.openChannel));
      }));
    rows.querySelectorAll("[data-duplicate-channel]").forEach((button) => button.addEventListener("click", () => {
      const row = matching.find(({ channel }) => channel.id === Number(button.dataset.duplicateChannel));
      if (row) openDuplicate(row.channel);
    }));
  }

  function rowHTML({ channel, currentTitle, isLive, hasScheduledMedia, missingEntries, horizonSeconds }, groupNames) {
    const { id, number, name, logoURL, favorite, groupIDs, entryCount } = channel;
    const health = [];
    if (!entryCount) health.push("No entries");
    if (missingEntries) health.push(`${missingEntries} missing ${missingEntries === 1 ? "entry" : "entries"}`);
    if (!hasScheduledMedia && entryCount) health.push(isLive ? "No fallback scheduled" : "Nothing playable scheduled");
    if (hasScheduledMedia && horizonSeconds < LOW_SCHEDULE) health.push("Schedule running low");
    return `<tr>
      <th scope="row"><a class="lineup-channel" href="#/channels/${id}" data-open-channel="${id}">
        <img class="logo-sm" src="${h(logoURL)}" alt="" loading="lazy"><span class="num">${number}</span><span>${h(name)}</span>
        ${favorite ? '<span class="star" aria-label="Favorite">★</span>' : ""}
        ${isDirty(id) ? '<span class="unsaved-dot" title="Unsaved changes" aria-label="Unsaved changes">●</span>' : ""}
      </a></th>
      <td>${h(groupIDs.map((group) => groupNames.get(group)).filter(Boolean).join(", ") || "—")}</td>
      <td>${entryCount}</td><td>${h(currentTitle || "—")}</td>
      <td>${health.length ? health.map((label) => `<span class="badge flagged">${h(label)}</span>`).join(" ")
        : '<span class="badge ok">Ready</span>'}</td>
      <td><button type="button" class="btn small" data-duplicate-channel="${id}" aria-label="Duplicate ${h(name)}">Duplicate</button></td>
    </tr>`;
  }

  function rememberPosition(id) {
    memory.returnTo = id;
    memory.scrollLeft = rows.querySelector("[data-lineup-viewport]")?.scrollLeft ?? 0;
    if (typeof window !== "undefined") memory.scroll = window.scrollY;
  }

  function openDuplicate(channel) {
    const modal = openModal(`<div class="modal-head"><h2>Duplicate ${h(channel.name)}</h2></div>
      <p>Creates a channel from the saved version and assigns the next available number.</p>
      <p class="meta" data-duplicate-error role="alert" hidden></p>
      <div class="field-row"><button type="button" class="btn" data-cancel-duplicate>Cancel</button>
        <button type="button" class="btn primary" data-confirm-duplicate>Duplicate channel</button></div>`);
    modal.querySelector("[data-cancel-duplicate]").addEventListener("click", closeModal);
    modal.querySelector("[data-confirm-duplicate]").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        const { channel: copy } = await api.duplicateChannel(channel.id);
        if (isDisposed()) return;
        toast(`Created ${copy.number} ${copy.name}`);
        if (modal.hidden || modal.querySelector("[data-confirm-duplicate]") !== button) {
          await refreshLineup();
          return;
        }
        rememberPosition(channel.id);
        closeModal();
        navigate(["channels", String(copy.id)]);
      } catch (failure) {
        const message = modal.querySelector("[data-duplicate-error]");
        if (!message || isDisposed()) return;
        message.textContent = failure.message;
        message.hidden = false;
        button.disabled = false;
      }
    });
  }

  async function refreshLineup() {
    refresh.disabled = true;
    error.hidden = true;
    try {
      const incoming = await api.channelLineup();
      if (isDisposed()) return;
      data = incoming;
      initFilters();
      renderRows();
      renderRenumberForm();
    } catch (failure) {
      if (isDisposed()) return;
      error.textContent = failure.message;
      error.hidden = false;
    } finally { refresh.disabled = false; }
  }

  function renderRenumberForm() {
    const form = el.querySelector("#lineup-renumber-form");
    const selectedGroup = Number(memory.filter);
    form.innerHTML = `<p class="meta">Renumber channels in their current order. Review the proposed moves and any conflicts before applying.</p>
      <div class="field-row">
        <label class="field"><span>Channels</span><select id="rn-group"><option value="">All channels</option>
          ${data.groups.map(({ id, name }) => `<option value="${id}"${id === selectedGroup ? " selected" : ""}>${h(name)}</option>`).join("")}</select></label>
        <label class="field number"><span>Start</span><input id="rn-start" inputmode="numeric" value="101" maxlength="3"></label>
        <label class="field"><span>Step</span><select id="rn-step">${[1, 2, 5, 10].map((step) => `<option value="${step}">${step}</option>`).join("")}</select></label>
        <button type="button" class="btn" id="rn-preview">Preview renumbering</button>
      </div>
      <div id="rn-result" aria-live="polite"></div>`;
    const group = form.querySelector("#rn-group");
    const start = form.querySelector("#rn-start");
    const step = form.querySelector("#rn-step");
    const preview = form.querySelector("#rn-preview");
    const result = form.querySelector("#rn-result");
    let run = 0;
    for (const input of [group, start, step]) input.addEventListener("input", () => {
      ++run;
      preview.disabled = false;
      result.innerHTML = "";
    });
    preview.addEventListener("click", () => requestPlan({
      groupID: group.value ? Number(group.value) : null, start: Number(start.value), step: Number(step.value), apply: false,
    }));

    async function requestPlan(body) {
      const current = ++run;
      const applying = body.apply;
      preview.disabled = true;
      if (applying) for (const input of [group, start, step]) input.disabled = true;
      result.innerHTML = `<p class="meta">${applying ? "Applying changes…" : "Checking numbers…"}</p>`;
      try {
        const plan = await api.renumber(body);
        if (isDisposed() || current !== run) return;
        if (plan.applied) {
          onRenumber(plan.changes);
          await refreshLineup();
          if (!isDisposed()) {
            el.querySelector("#rn-result").innerHTML = '<p class="meta">Channels renumbered. In Jellyfin, refresh guide data and review channel mappings.</p>';
            el.querySelector("#rn-preview").focus?.();
          }
          return;
        }
        const conflict = plan.changes.some((move) => move.conflict);
        result.innerHTML = `${applying ? '<p class="meta">The lineup changed. Review the updated preview before applying.</p>' : ""}
          ${plan.changes.length ? `<div class="table-wrap"><table><thead><tr><th scope="col">Channel</th><th scope="col">From</th><th scope="col">To</th><th scope="col">Conflict</th></tr></thead><tbody>
          ${plan.changes.map(({ name, from, to, conflict }) => `<tr><td>${h(name)}</td><td>${from}</td><td>${to}</td><td>${h(conflict || "—")}</td></tr>`).join("")}
          </tbody></table></div>` : '<p class="meta">No channels to renumber.</p>'}
          ${plan.changes.length && !conflict ? '<button type="button" class="btn primary" id="rn-apply">Apply renumbering</button>' : ""}`;
        result.querySelector("#rn-apply")?.addEventListener("click", () => requestPlan({
          ...body, apply: true, expected: plan.changes.map(({ channelID, from, to }) => ({ channelID, from, to })),
        }));
      } catch (failure) {
        if (!isDisposed() && current === run) result.innerHTML = `<p class="meta">${h(failure.message)}</p>`;
      } finally {
        if (current === run) preview.disabled = false;
        if (applying) for (const input of [group, start, step]) input.disabled = false;
      }
    }
  }
}
