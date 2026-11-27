// Dependency-free render/event regressions. This small DOM fixture tests bindings and data
// preservation; it deliberately makes no browser layout, accessibility or focus claims.
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { webcrypto } from 'node:crypto';
import assert from 'node:assert/strict';
import test from 'node:test';

class Element {
  constructor(tag = 'root', attrs = {}, parent = null) {
    this.tag = tag; this.attrs = attrs; this.parent = parent; this.children = []; this.listeners = {};
    this.dataset = Object.fromEntries(Object.entries(attrs).filter(([k]) => k.startsWith('data-')).map(([k, v]) => [k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase()), v]));
    this.open = 'open' in attrs; this.type = attrs.type || ''; this.value = attrs.value || ''; this.checked = 'checked' in attrs;
    this.isConnected = true;
  }
  set innerHTML(html) {
    this.html = html; this.children = [];
    const stack = [this];
    for (const token of html.matchAll(/<\/?[a-z][^>]*>/gi)) {
      if (token[0].startsWith('</')) { stack.pop(); continue; }
      const tag = token[0].match(/^<(\w+)/)[1];
      const attrs = {};
      for (const a of token[0].slice(tag.length + 1, -1).matchAll(/([^\s=]+)(?:="([^"]*)")?/g)) attrs[a[1]] = a[2] ?? '';
      const parent = stack.at(-1), node = new Element(tag, attrs, parent);
      parent.children.push(node);
      if (!['input', 'img', 'br', 'hr', 'meta', 'link'].includes(tag)) stack.push(node);
    }
    for (const select of this.querySelectorAll('select')) {
      const options = select.querySelectorAll('option');
      select.value = (options.find(o => 'selected' in o.attrs) || options[0])?.value || '';
    }
  }
  get innerHTML() { return this.html; }
  querySelectorAll(selector) {
    const matches = (el) => {
      if (selector.startsWith('#')) return el.attrs.id === selector.slice(1);
      const m = selector.match(/^(\w+)?(?:\[([^=\]]+)(?:="([^"]*)")?\])?$/);
      assert.ok(m, `Unsupported fixture selector: ${selector}`);
      return (!m[1] || el.tag === m[1]) && (!m[2] || m[2] in el.attrs && (m[3] === undefined || el.attrs[m[2]] === m[3]));
    };
    return this.children.flatMap(c => [...(matches(c) ? [c] : []), ...c.querySelectorAll(selector)]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  focus() {}
  fire(name) { for (const cb of this.listeners[name] || []) cb({ target: this, currentTarget: this }); }
}
function programming(calendar = () => {}, modal) {
  let source = readFileSync(new URL('../../Public/src/programming.js', import.meta.url), 'utf8');
  source = source.replace(/^import .*;\n/gm, '').replaceAll('export ', '');
  const calendarSource = readFileSync(new URL('../../Public/src/day-plan-calendar.js', import.meta.url), 'utf8').replaceAll('export ', '');
  const dates = runInNewContext(calendarSource + '\n({longDate, parseDateKey, resolveDay, summarizeMonth, weekdayOf})');
  return runInNewContext(source + '\n({defaultProgramming, renderProgramming, blockingSlot})', {
    ...dates,
    crypto: webcrypto, structuredClone, setTimeout, clearTimeout, Intl, Date,
    renderDayPlanCalendar: calendar,
    h: s => String(s ?? ''), toast: assert.fail, openPicker: assert.fail,
    openModal: html => { assert.ok(modal); modal.innerHTML = html; return modal; },
    closeModal: () => { modal.innerHTML = ''; },
    entryBody: e => ({ kind: e.kind, refID: e.refID }),
    api: { fillerFolders: async () => ({ folders: [] }), fillerClips: async () => ({ clips: [] }), playout: async () => ({ timeZone: 'UTC' }) },
  });
}
const saved = () => ({
  mode: 'programmed', randomStart: false, keepPartsTogether: true, shuffleSlots: false,
  templates: [{ id: 'day', name: 'Existing', match: 'yearly', days: [], dateStart: '02-29', dateEnd: '12-24', slots: [{
    id: 'slot', entry: { kind: 'series', refID: 7 }, season: 2, order: 'show', startMinute: 360, skipIfLate: true,
    amount: 'untilNext', count: 2, minutes: 60, tail: 'filler', trim: true, discardAttempts: 4, rotation: 'ordered',
    guide: 'block', title: 'Series block', filler: 'none', fillerFolder: null,
  }] }], overrides: [],
  filler: { folder: null, amount: 'clips', clips: 1, minutes: 2, placement: 'after', order: 'shuffle', padding: 'off', trim: true, fallbackItemID: null },
});
const draft = p => ({ programming: p, orderMode: 'random', entries: [{ kind: 'series', refID: 7, title: 'A show' }] });

test('opening existing programming preserves every persisted value, including advanced options', async () => {
  const root = new Element(), p = saved(), before = JSON.stringify(p);
  programming().renderProgramming(root, draft(p), () => {}, () => {});
  await new Promise(resolve => setImmediate(resolve)); // asynchronous picker/status redraws
  assert.equal(JSON.stringify(p), before);
  assert.equal(root.querySelector('[data-options-id]').open, false);
  assert.equal(root.querySelector('#filler-settings').open, false);
  assert.match(root.innerHTML, /Off air 12:00 AM to/);
  assert.match(root.innerHTML, /Add day plan/);
  assert.match(root.innerHTML, /Random pick \(may repeat\)/);
  assert.equal(root.querySelector('#template-up').attrs.hidden, '');
  assert.equal(root.querySelector('[data-month="dateStart"]').value, '2');
  assert.equal(root.querySelector('[data-month-day="dateStart"]').value, '29');
});

test('switching a new channel to Programmed seeds midnight and preserves shuffle raw value', () => {
  const editor = programming(), root = new Element(), d = draft(editor.defaultProgramming());
  editor.renderProgramming(root, d, () => {}, () => {});
  const mode = root.querySelector('[data-field="mode"]'); mode.value = 'programmed'; mode.fire('change');
  assert.equal(d.programming.templates[0].slots[0].startMinute, 0);
  assert.equal(d.programming.templates[0].slots[0].order, 'shuffle');
  assert.doesNotMatch(root.innerHTML, /Off air 12:00 AM to/);
});

test('month/day controls clamp an impossible date only after an explicit edit', () => {
  const editor = programming(), root = new Element(), p = saved();
  editor.renderProgramming(root, draft(p), () => {}, () => {});
  const month = root.querySelector('[data-month="dateEnd"]'); month.value = '4'; month.fire('change');
  const day = root.querySelector('[data-month-day="dateEnd"]'); day.value = '30'; day.fire('change');
  assert.equal(p.templates[0].dateEnd, '04-30');
  assert.equal(p.templates[0].dateStart, '02-29');
});

test('Videos table renders with matching header/cell counts and no checkbox TDZ', () => {
  const source = readFileSync(new URL('../../Public/src/library.js', import.meta.url), 'utf8');
  const table = source.slice(source.indexOf('  function tableHTML()'), source.indexOf('  function flaggedHTML()'));
  const html = runInNewContext(table + '\ntableHTML()', {
    state: { tab: 'videos', selecting: false, picked: new Set(), entries: [{ id: 1, kind: 'videoGroup', title: 'Course', count: 4 }] },
    h: s => String(s ?? ''), formatRuntime: () => '1h', formatDate: () => '', statusBadge: () => 'OK',
  });
  assert.match(html, /Course/);
  assert.equal([...html.matchAll(/<th[ >]/g)].length, 6);
  assert.equal([...html.matchAll(/<td[ >]/g)].length, 6);
});

test('calendar plan actions select the winning plan and date preview without changing programming', async () => {
  const calls = [], previews = [], root = new Element(), p = saved();
  const second = structuredClone(p.templates[0]); second.id = 'weekend'; second.name = 'Weekend';
  second.slots[0].id = 'weekend-slot'; p.templates.push(second);
  const before = JSON.stringify(p);
  programming((el, options) => calls.push(options)).renderProgramming(root, draft(p), () => {}, () => {}, date => previews.push(date));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.at(-1).programming, p);
  calls.at(-1).onEditPlan({kind:'template',id:'weekend',index:1});
  assert.equal(root.querySelector('#template-name').value, 'Weekend');
  calls.at(-1).onPreviewDate('2027-01-02');
  assert.deepEqual(previews, ['2027-01-02']);
  assert.equal(JSON.stringify(p), before);
});

test('timeline opens recurring and special-day slots without mutating the draft or losing date cancel baseline', () => {
  const root = new Element(), p = saved();
  p.overrides = [{date:'2027-01-02',template:structuredClone(p.templates[0])}];
  const before = JSON.stringify(p);
  programming().renderProgramming(root, draft(p), () => {}, () => {});
  assert.equal(root.selectProgrammingSlot({templateID:'day',slotID:'slot'}), true);
  assert.equal(root.selectProgrammingSlot({templateID:'@date/2027-01-02',slotID:'slot'}), true);
  assert.ok(root.querySelector('#cancel-override'));
  assert.equal(JSON.stringify(p), before);
  assert.equal(root.selectProgrammingSlot({templateID:'removed',slotID:'slot'}), false);
  root.querySelector('#cancel-override').fire('click');
  assert.equal(JSON.stringify(p), before);
});

test('Programmed schedules open one slot, and blocked entries navigate to a named saved slot', () => {
  const root = new Element(), p = saved(), d = draft(p), editor = programming();
  p.templates[0].slots.push({ ...structuredClone(p.templates[0].slots[0]), id: 'second', entry: null, title: 'Second block' });
  editor.renderProgramming(root, d, () => {}, () => {});
  assert.equal(root.querySelectorAll('[data-source]').length, 1);
  assert.equal(root.querySelector('[data-slot-toggle="0"]').attrs['aria-expanded'], 'true');
  root.querySelector('[data-slot-toggle="1"]').fire('click');
  assert.equal(root.querySelectorAll('[data-source]').length, 1);
  assert.equal(root.querySelector('[data-slot-toggle="0"]').attrs['aria-expanded'], 'false');
  assert.equal(root.querySelector('[data-slot-toggle="1"]').attrs['aria-expanded'], 'true');
  const slot = editor.blockingSlot(p, d.entries[0]);
  assert.match(slot.label, /Existing · Slot 1 · Series block/);
  assert.equal(root.selectProgrammingSlot(slot), true);
  assert.equal(root.querySelector('[data-slot-toggle="0"]').attrs['aria-expanded'], 'true');
  assert.equal(root.querySelector('[data-slot-toggle="1"]').attrs['aria-expanded'], 'false');
  p.mode = 'simple';
  editor.renderProgramming(root, d, () => {}, () => {});
  assert.equal(root.selectProgrammingSlot(slot), true);
  assert.equal(p.mode, 'simple');
  assert.match(root.innerHTML, /Editing stored Programmed plans/);
});

test('the proposed recurrence and selected-date override show coverage before changing the draft', () => {
  const root = new Element(), modal = new Element(), p = saved();
  const editor = programming(() => ({ selectedDate: '2026-11-23' }), modal);
  p.templates[0].match = 'everyDay';
  let edits = 0;
  editor.renderProgramming(root, draft(p), () => { edits++; }, () => {});
  root.querySelector('#new-template').fire('click');
  assert.equal(p.templates.length, 1);
  assert.equal(edits, 0);
  assert.match(modal.querySelector('#plan-coverage').textContent, /covers 5 days in November 2026.*takes dates from Existing/);
  const recurrence = modal.querySelector('[data-field="match"]');
  recurrence.value = 'weekends';
  recurrence.fire('change');
  assert.match(modal.querySelector('#plan-coverage').textContent, /covers 9 days in November 2026/);
  modal.querySelector('#apply-plan').fire('click');
  assert.equal(edits, 1);
  assert.equal(p.templates[0].match, 'weekends');
  root.selectProgrammingDate('2026-11-22');
  root.querySelector('#add-override').fire('click');
  assert.equal(p.overrides.length, 0);
  assert.match(modal.querySelector('#plan-coverage').textContent, /Replaces Weekends on this date only/);
  modal.querySelector('#apply-plan').fire('click');
  assert.equal(p.overrides[0].date, '2026-11-22');
  assert.equal(edits, 2);
  root.querySelector('#cancel-override').fire('click');
  assert.equal(p.overrides.length, 0);
});
