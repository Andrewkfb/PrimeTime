// The Smart Rule editor: rows combined with Match all/any, or an Advanced Mode expression (the Jellyfin
// Auto Collections syntax plus PrimeTime keywords). The server parses, converts and previews; this file only edits.
import { api } from "./api.js";
import { escapeHTML as h, toast } from "./main.js";
import { openModal, closeModal, KIND_LABELS } from "./picker.js";
import { personalDataSource } from "./jellyfin-connect.js";
import { retiredTerms } from "./entries.js";

const TYPES = [["movie", "Movies"], ["show", "Shows"], ["episode", "Episodes"], ["video", "Videos"]];
const KEYWORDS = ["TITLE", "SHOWNAME", "EPISODETITLE", "GENRE", "LABEL", "TAG", "RATING", "SCORE", "CRITICSRATING", "RUNTIME", "YEAR",
  "SEASON", "EPISODE", "ACTOR", "DIRECTOR", "WRITER", "PRODUCER", "STUDIO", "SUMMARY", "FOLDER", "LIBRARY", "RESOLUTION", "CHANNELS",
  "AUDIOCODEC", "LANG", "SUB", "FILENAME", "FAVORITE", "ADDED", "RELEASEDATE", "MOVIE", "SHOW", "VIDEO"];
// Retired conditions can't be chosen for new rows. A saved rule that still uses one opens unchanged and must be
// repaired explicitly: the editor never rewrites, drops or converts the condition on its own.
const RETIRED_FIELDS = { watched: "Watched (retired)" };
const RETIRED_HELP = "Watched and Unwatched conditions are no longer available. Replace or remove them, then save. Until then PrimeTime keeps the last resolved matches.";

let fieldsPromise = null;
const suggestionCache = new Map();

function fields() {
  fieldsPromise ??= api.ruleFields().then((r) => r.fields).catch((error) => { fieldsPromise = null; throw error; });
  return fieldsPromise;
}

function suggestions(field) {
  if (!suggestionCache.has(field)) {
    suggestionCache.set(field, api.ruleSuggestions(field).then((r) => r.values).catch(() => []));
  }
  return suggestionCache.get(field);
}

/// Library values change after a sync; forget them when a rule editor opens.
export function resetRuleSuggestions() { suggestionCache.clear(); }

function defaultValue(kind) {
  return kind === "list" ? [] : kind === "text" ? "" : kind === "bool" ? true : kind === "days" ? 30 : null;
}

/// Opens the editor. `onSave({ rule, types, summary })` runs on Save. `saveLabel` names the button for callers whose
/// save only applies to their own draft (the channel editor says "Use this rule"); the default stays "Save rule".
export async function openRuleEditor({ rule, types, title, onSave, saveLabel = "Save rule" }) {
  resetRuleSuggestions();
  let list;
  try {
    list = await fields();
  } catch (error) {
    toast(error.message);
    return;
  }
  const byKey = Object.fromEntries(list.map((f) => [f.key, f]));
  const selectable = list.filter((f) => !RETIRED_FIELDS[f.key]);
  // A row whose field is retired, or no longer offered by the server, is shown as is until it is replaced.
  const retiredRow = (r) => !!RETIRED_FIELDS[r.field] || !byKey[r.field];
  const newRow = (key = "genre") => {
    const f = byKey[key];
    return { field: f.key, op: f.operators[0][0], value: defaultValue(f.kind) };
  };
  const model = {
    match: rule?.match || "all",
    rows: rule?.rows?.length ? rule.rows.map((r) => ({ ...r, value: Array.isArray(r.value) ? [...r.value] : r.value })) : [newRow()],
    adv: !!(rule?.expr && rule.expr.trim()),
    text: rule?.expr || "",
    types: types?.length ? [...types] : ["movie", "show", "episode", "video"],
    preview: null,
    timer: null,
    seq: 0,
  };

  const modal = openModal(`
    <div class="modal-head"><h2>${h(title || (rule ? "Edit Smart Rule" : "New Smart Rule"))}</h2><span class="spacer"></span>
      <button type="button" class="btn" data-cancel>Cancel</button><button type="button" class="btn primary" data-save>${h(saveLabel)}</button></div>
    <div class="rule-types"><span class="meta">Looks at</span><div class="segmented" role="group" aria-label="Item types" id="rl-types"></div></div>
    <div class="rule-top" id="rl-top"></div>
    <div id="rl-body"></div>
    <p id="rl-retired" class="rule-status bad" role="status" hidden></p>
    <p id="rl-playback-user" class="meta">Checking the Jellyfin account for Favorited conditions…</p>
    <div class="rule-preview"><div class="rule-preview-head"><h3>Preview</h3><span class="meta" id="rl-count" aria-live="polite"></span></div>
      <div id="rl-results"></div></div>`, { wide: true });
  modal.querySelector("[data-cancel]").addEventListener("click", closeModal);
  modal.querySelector("[data-save]").addEventListener("click", save);
  renderTypes();
  renderTop();
  renderBody();
  refresh(0);
  const accountNote = modal.querySelector("#rl-playback-user");
  api.jellyfinConnection().then(
    (info) => { accountNote.textContent = personalDataSource(info); },
    () => { accountNote.textContent = personalDataSource(null); },
  );

  function current() {
    return model.adv ? { match: model.match, rows: model.rows, expr: model.text } : { match: model.match, rows: model.rows.map(cleanRow) };
  }

  function cleanRow(r) { return { field: r.field, op: r.op, value: r.value }; }

  function renderTypes() {
    const el = modal.querySelector("#rl-types");
    el.innerHTML = TYPES.map(([t, l]) => `<button type="button" data-type="${t}" aria-pressed="${model.types.includes(t)}">${l}</button>`).join("");
    el.querySelectorAll("[data-type]").forEach((b) => b.addEventListener("click", () => {
      const t = b.dataset.type;
      model.types = model.types.includes(t) ? model.types.filter((x) => x !== t) : TYPES.map(([x]) => x).filter((x) => x === t || model.types.includes(x));
      renderTypes();
      refresh();
    }));
  }

  function renderTop() {
    const el = modal.querySelector("#rl-top");
    if (model.adv) {
      const p = model.preview;
      const canGoBack = p && !p.error && p.convertible;
      el.innerHTML = `<span class="rule-mode">Advanced Mode</span><span class="spacer"></span>
        <button type="button" class="btn small" id="rl-visual" ${canGoBack ? "" : "disabled"}>Back to visual editor</button>
        ${canGoBack ? "" : `<span class="meta rule-why">${p?.error ? "Fix the expression to go back." : "This expression uses nesting, so it stays in Advanced Mode."}</span>`}`;
      el.querySelector("#rl-visual").addEventListener("click", () => {
        const p = model.preview;
        if (!p || p.error || !p.convertible) return;
        model.match = p.match || "all";
        model.rows = p.rows?.length ? p.rows.map((r) => ({ ...r })) : [newRow()];
        model.adv = false;
        renderTop();
        renderBody();
        refresh();
      });
    } else {
      el.innerHTML = `<span class="meta">Match</span><div class="segmented" role="group" aria-label="Match">
          <button type="button" data-match="all" aria-pressed="${model.match !== "any"}">All conditions</button>
          <button type="button" data-match="any" aria-pressed="${model.match === "any"}">Any condition</button></div>
        <span class="spacer"></span><button type="button" class="btn small" id="rl-advanced">Switch to Advanced Mode</button>`;
      el.querySelectorAll("[data-match]").forEach((b) => b.addEventListener("click", () => {
        model.match = b.dataset.match;
        renderTop();
        renderBody();
        refresh();
      }));
      el.querySelector("#rl-advanced").addEventListener("click", async () => {
        if (model.rows.some(retiredRow)) { toast("Replace or remove the retired condition before switching to Advanced Mode."); return; }
        await refresh(0);
        if (model.preview?.error) { toast("Fix the conditions before switching to Advanced Mode."); return; }
        model.text = model.preview?.expression || "";
        model.adv = true;
        renderTop();
        renderBody();
        refresh(0);
        modal.querySelector("#rl-expr")?.focus();
      });
    }
  }

  function renderBody() {
    const el = modal.querySelector("#rl-body");
    if (model.adv) {
      el.innerHTML = `
        <label class="field"><span>Expression</span>
          <textarea id="rl-expr" class="rule-expr" rows="4" spellcheck="false" autocomplete="off">${h(model.text)}</textarea></label>
        <div id="rl-status" class="rule-status" role="status"></div>
        <details class="help"><summary>Syntax</summary>
          <p>Combine conditions with <code>AND</code>, <code>OR</code>, <code>NOT</code> and parentheses. Values go in double quotes; numbers can
          compare: <code>"&gt;=1980"</code>, <code>"&lt;=30"</code>. Text matches if it contains the value; <code>"=Pilot"</code> is exact and
          <code>"^The"</code> starts with. Dates count days back: <code>ADDED "&lt;=30"</code> is the last 30 days.</p>
          <p class="chips">${KEYWORDS.map((k) => `<code>${k}</code>`).join(" ")}</p>
          <p>Example: <code>GENRE "Comedy" AND YEAR "&gt;=1980" AND NOT LABEL "Kids OK"</code>. It's the Jellyfin Auto Collections syntax,
          so its expressions work here too (TAGLINE, HDR, CUSTOMRATING, PRODUCTIONLOCATION and EPISODEAIRDATE aren't synced).</p></details>`;
      const area = el.querySelector("#rl-expr");
      area.addEventListener("input", () => { model.text = area.value; renderRetired(); refresh(); });
      renderStatus();
      renderRetired();
      return;
    }
    el.innerHTML = `<ol class="rule-rows">${model.rows.map((r, i) => rowHTML(r, i)).join("")}</ol>
      <button type="button" class="btn small" id="rl-add">Add condition</button>`;
    el.querySelector("#rl-add").addEventListener("click", () => {
      const last = model.rows[model.rows.length - 1];
      model.rows.push(newRow(last?.field === "genre" ? "year" : "genre"));
      renderBody();
      el.querySelector(`[data-row="${model.rows.length - 1}"] select`)?.focus();
      refresh();
    });
    model.rows.forEach((r, i) => bindRow(el.querySelector(`[data-row="${i}"]`), r, i));
    renderRetired();
  }

  function renderRetired() {
    const el = modal.querySelector("#rl-retired");
    if (!el) return;
    const retired = model.adv ? retiredTerms(model.text).length > 0 : model.rows.some(retiredRow);
    el.hidden = !retired;
    el.textContent = retired ? RETIRED_HELP : "";
  }

  function fieldOptions(r) {
    return selectable.map((x) => `<option value="${x.key}" ${x.key === r.field ? "selected" : ""}>${h(x.label)}</option>`).join("");
  }

  function rowHTML(r, i) {
    const join = `<span class="rule-join">${i === 0 ? "Where" : model.match === "any" ? "or" : "and"}</span>`;
    if (retiredRow(r)) {
      const label = RETIRED_FIELDS[r.field] || `${byKey[r.field]?.label || r.field} (unavailable)`;
      const value = r.field === "watched" ? (r.op === "isNot" ? "Unwatched" : "Watched") : Array.isArray(r.value) ? r.value.join(", ") : String(r.value ?? "");
      return `<li class="rule-row retired" data-row="${i}" data-retired="${h(r.field)}">${join}
        <select data-role="field" aria-label="Field"><option value="${h(r.field)}" selected disabled>${h(label)}</option>${fieldOptions(r)}</select>
        <span class="meta">${h(value)}</span>
        <span class="badge flagged">Needs repair</span>
        <button type="button" class="icon-btn" data-role="remove" aria-label="Remove condition" ${model.rows.length < 2 ? "disabled" : ""}>✕</button>
      </li>`;
    }
    const f = byKey[r.field];
    return `<li class="rule-row" data-row="${i}">
      ${join}
      <select data-role="field" aria-label="Field">${fieldOptions(r)}</select>
      <select data-role="op" aria-label="Condition">${f.operators.map(([v, l]) => `<option value="${v}" ${v === r.op ? "selected" : ""}>${h(l)}</option>`).join("")}</select>
      <div class="rule-value">${valueHTML(r, f, i)}</div>
      <button type="button" class="icon-btn" data-role="remove" aria-label="Remove condition" ${model.rows.length < 2 ? "disabled" : ""}>✕</button>
    </li>`;
  }

  function valueHTML(r, f, i) {
    const id = `rl-dl-${i}`;
    if (f.kind === "list") {
      return `<div class="rule-chips">${r.value.map((v, j) => `<span class="chip rule-chip">${h(v)}<button type="button" data-unchip="${j}" aria-label="Remove ${h(v)}">✕</button></span>`).join("")}
        <input data-role="chip" list="${id}" placeholder="${r.value.length ? "Add another" : "Type or pick"}" aria-label="${h(f.label)} value" autocomplete="off">
        <datalist id="${id}"></datalist></div>`;
    }
    if (f.kind === "number" || f.kind === "days") {
      return `<span class="rule-num"><input type="number" data-role="num" step="${f.key === "score" || f.key === "criticScore" ? "0.1" : "1"}" value="${r.value ?? ""}" aria-label="${h(f.label)} value">${f.unit ? `<span class="meta">${f.unit}${f.kind === "days" && r.op === "olderThanDays" ? " ago" : ""}</span>` : ""}</span>`;
    }
    if (f.kind === "text") {
      return `<input data-role="text" list="${id}" value="${h(r.value)}" aria-label="${h(f.label)} value" autocomplete="off"><datalist id="${id}"></datalist>`;
    }
    return `<span class="meta">${r.op === "isNot" ? "Not favorited" : "Favorited"}</span>`;
  }

  function bindRow(li, r, i) {
    const f = byKey[r.field];
    li.querySelector('[data-role="field"]').addEventListener("change", (e) => {
      if (!byKey[e.target.value] || RETIRED_FIELDS[e.target.value]) return;
      model.rows[i] = newRow(e.target.value);
      renderBody();
      modal.querySelector(`[data-row="${i}"] [data-role="field"]`)?.focus();
      refresh();
    });
    if (retiredRow(r)) {
      li.querySelector('[data-role="remove"]').addEventListener("click", () => { model.rows.splice(i, 1); renderBody(); refresh(); });
      return;
    }
    li.querySelector('[data-role="op"]').addEventListener("change", (e) => {
      r.op = e.target.value;
      if (f.kind === "bool" || f.kind === "days") renderBody();
      refresh();
    });
    li.querySelector('[data-role="remove"]').addEventListener("click", () => { model.rows.splice(i, 1); renderBody(); refresh(); });
    const datalist = li.querySelector("datalist");
    if (datalist) {
      suggestions(f.key).then((values) => {
        datalist.innerHTML = values.filter((v) => !(Array.isArray(r.value) && r.value.includes(v))).slice(0, 300)
          .map((v) => `<option value="${h(v)}"></option>`).join("");
      });
    }
    const chip = li.querySelector('[data-role="chip"]');
    if (chip) {
      const add = async (text) => {
        let value = text.trim();
        if (!value) return false;
        const known = (await suggestions(f.key)).find((v) => v.toLowerCase() === value.toLowerCase());
        if (known) value = known;
        if (r.value.some((v) => v.toLowerCase() === value.toLowerCase())) return false;
        r.value.push(value);
        renderBody();
        modal.querySelector(`[data-row="${i}"] [data-role="chip"]`)?.focus();
        refresh();
        return true;
      };
      chip.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); add(chip.value); }
        else if (e.key === "Backspace" && !chip.value && r.value.length) { r.value.pop(); renderBody(); modal.querySelector(`[data-row="${i}"] [data-role="chip"]`)?.focus(); refresh(); }
      });
      // Picking from the list inserts the whole value at once.
      chip.addEventListener("input", async (e) => {
        if (e.inputType && e.inputType !== "insertReplacementText") return;
        const values = await suggestions(f.key);
        if (values.some((v) => v.toLowerCase() === chip.value.trim().toLowerCase())) add(chip.value);
      });
      li.querySelectorAll("[data-unchip]").forEach((b) => b.addEventListener("click", () => {
        r.value.splice(Number(b.dataset.unchip), 1);
        renderBody();
        refresh();
      }));
    }
    li.querySelector('[data-role="num"]')?.addEventListener("input", (e) => {
      const n = parseFloat(e.target.value);
      r.value = Number.isFinite(n) ? n : null;
      refresh();
    });
    li.querySelector('[data-role="text"]')?.addEventListener("input", (e) => { r.value = e.target.value; refresh(); });
  }

  function renderStatus() {
    const el = modal.querySelector("#rl-status");
    if (!el) return;
    const p = model.preview;
    if (!p) { el.innerHTML = ""; return; }
    const area = modal.querySelector("#rl-expr");
    if (!model.text.trim()) {
      el.className = "rule-status";
      el.textContent = "Type an expression, for example GENRE \"Comedy\" AND YEAR \">=1980\".";
      return;
    }
    if (p.error) {
      el.className = "rule-status bad";
      el.innerHTML = `⚠ ${h(p.error)} <button type="button" class="btn small" id="rl-goto">Show</button>`;
      area?.setAttribute("aria-invalid", "true");
      el.querySelector("#rl-goto").addEventListener("click", () => {
        area.focus();
        const at = Math.max(0, (p.position || 1) - 1);
        area.setSelectionRange(at, Math.min(area.value.length, at + 1));
      });
    } else {
      el.className = "rule-status ok";
      el.textContent = p.convertible ? "✓ Valid expression" : "✓ Valid expression · uses nesting, so it stays in Advanced Mode";
      area?.removeAttribute("aria-invalid");
    }
  }

  function refresh(delay = 250) {
    clearTimeout(model.timer);
    return new Promise((resolve) => {
      model.timer = setTimeout(async () => {
        const seq = ++model.seq;
        try {
          const preview = await api.rulePreview(current(), model.types, 24);
          if (seq !== model.seq || modal.hidden) return resolve();
          model.preview = preview;
          renderPreview();
          if (model.adv) { renderStatus(); renderTop(); }
        } catch (error) {
          modal.querySelector("#rl-results").innerHTML = `<p class="meta">${h(error.message)}</p>`;
        }
        resolve();
      }, delay);
    });
  }

  function renderPreview() {
    const p = model.preview;
    const count = modal.querySelector("#rl-count");
    const out = modal.querySelector("#rl-results");
    if (p.error) { count.textContent = ""; out.innerHTML = `<p class="empty">Preview paused. Fix the expression to see matches.</p>`; return; }
    if (!model.types.length) { count.textContent = ""; out.innerHTML = `<p class="empty">Pick at least one type. Until then the rule matches nothing.</p>`; return; }
    const kinds = [["movie", "movie"], ["show", "show"], ["episode", "episode"], ["video", "video"]]
      .filter(([k]) => p.byKind[k]).map(([k, w]) => `${p.byKind[k]} ${w}${p.byKind[k] === 1 ? "" : "s"}`);
    count.innerHTML = `<b>${p.count} ${p.count === 1 ? "match" : "matches"}</b>${kinds.length > 1 ? " · " + h(kinds.join(" · ")) : ""}`;
    if (!p.count) {
      out.innerHTML = `<p class="empty">${p.summary === "No conditions yet" ? "Fill in a value to see what matches." : "Nothing matches. Try fewer conditions or include more types."}</p>`;
      return;
    }
    out.innerHTML = `<div class="grid rule-grid">${p.items.map((m) => `
      <div class="card static"><div class="art ${m.kind === "movie" || m.kind === "series" ? "" : "wide-art"}">
        <img src="${h(m.imageURL)}?h=240" alt="" loading="lazy" onerror="this.remove()"><span class="type-badge">${h(KIND_LABELS[m.kind] || m.kind)}</span>
        ${m.playable ? "" : `<span class="badge flagged">Not playable</span>`}</div>
        <div class="title" title="${h(m.title)}">${h(m.title)}</div><div class="sub">${h(m.subtitle || "")}</div></div>`).join("")}</div>
      ${p.count > p.items.length ? `<p class="meta">Showing ${p.items.length} of ${p.count}.</p>` : ""}
      ${p.byKind.show ? `<p class="meta">Matched shows play all of their episodes.</p>` : ""}`;
  }

  async function save() {
    await refresh(0);
    const p = model.preview;
    if (model.adv && !model.text.trim()) { toast("Type an expression, or go back to the visual editor."); return; }
    if (model.adv && p?.error) { toast("Fix the expression before saving."); modal.querySelector("#rl-expr")?.focus(); return; }
    if (model.adv ? retiredTerms(model.text).length : model.rows.some(retiredRow)) {
      toast("Replace or remove the retired Watched or Unwatched condition before saving.");
      return;
    }
    if (!model.types.length) { toast("Pick at least one item type."); return; }
    if (p?.summary === "No conditions yet") { toast("Add at least one complete condition."); return; }
    const rule = model.adv
      ? { match: p?.match || model.match, rows: p?.rows || [], expr: model.text.trim() }
      : { match: model.match, rows: model.rows.map(cleanRow) };
    closeModal();
    onSave({ rule, types: model.types, summary: p?.summary || "" });
  }
}
