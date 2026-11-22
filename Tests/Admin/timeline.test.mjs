import assert from 'node:assert/strict';
import test from 'node:test';
import { Element, load, tick } from './fixture.mjs';

function module() {
  const tasks = new Map(); let serial = 0;
  const result = load(['schedule-timeline.js'], {
    setTimeout: fn => { const id = ++serial; tasks.set(id, fn); return id; },
    clearTimeout: id => tasks.delete(id),
  }, '({timelineGeometry,timelineHTML,createSchedulePreview})');
  return { ...result, flush: async () => { const work = [...tasks.values()]; tasks.clear(); await Promise.all(work.map(fn => fn())); await tick(); } };
}
const day = () => ({
  date: '2026-11-01', timeZone: 'America/New_York', dayStart: '2026-11-01T04:00:00Z', dayEnd: '2026-11-02T05:00:00Z',
  coveredFrom: '2026-11-01T06:00:00Z', coveredThrough: '2026-11-02T05:00:00Z', historical: false, truncated: false,
  blocks: [
    { start: '2026-11-01T03:00:00Z', end: '2026-11-01T06:00:00Z', title: 'Current', kind: 'program', preserved: true },
    { start: '2026-11-01T06:00:00Z', end: '2026-11-01T07:00:00Z', title: '<A movie>', kind: 'program', templateID: 'day', slotID: 'one', trimmed: true },
    { start: '2026-11-01T07:00:00Z', end: '2026-11-01T08:00:00Z', title: 'Ad', kind: 'filler' },
    { start: '2026-11-01T08:00:00Z', end: '2026-11-02T06:00:00Z', title: 'Off Air', kind: 'offAir' },
  ],
  slots: [{ id: 'one', templateID: 'day', number: 1, plannedStart: '2026-11-01T05:00:00Z', actualStart: '2026-11-01T06:00:00Z' }],
});
const draft = () => ({ id: 4, orderMode: 'custom', entries: [{ kind: 'movie', refID: 7, title: 'Movie' }], programming: {mode:'programmed'}, dirty: true });
const dataset = el => { el.dataset = Object.fromEntries(Object.entries(el.attrs).filter(([k]) => k.startsWith('data-')).map(([k,v]) => [k.slice(5).replace(/-([a-z])/g, (_,c) => c.toUpperCase()),v])); return el; };

function mount(loadDay, options = {}) {
  const m = module(), root = new Element('dialog'), current = draft();
  root.showModal = () => { root.open = true; };
  root.close = () => { root.open = false; };
  const controller = m.createSchedulePreview(root, {
    trigger: new Element('button'), getDraft: () => current,
    getRequest: (draft, date) => ({ scope: 'day', source: 'draft', key: JSON.stringify([draft.orderMode, date]),
      load: () => loadDay(date) }),
    renderList: () => '<p>List</p>', ...options,
  });
  for (const selector of ['[data-preview-list]', '[data-preview-timeline]']) {
    const button = root.querySelector(selector);
    button.setAttribute = (key, value) => { button.attrs[key] = value; };
  }
  controller.open();
  return { ...m, root, current, controller, timeline: () => root.querySelector('[data-preview-timeline]').fire('click') };
}

test('timeline widths use elapsed time on a 25-hour day and clip cross-midnight blocks', () => {
  const geometry = module().timelineGeometry(day());
  assert.equal(geometry.span, 25 * 3600);
  assert.equal(geometry.blocks[0].left, 0);
  assert.equal(geometry.blocks[0].width, 8);
  assert.equal(geometry.blocks[1].width, 4);
  assert.equal(geometry.blocks.at(-1).left + geometry.blocks.at(-1).width, 100);
  const spring = day(); spring.dayStart = '2026-03-08T05:00:00Z'; spring.dayEnd = '2026-03-09T04:00:00Z'; spring.blocks = [];
  assert.equal(module().timelineGeometry(spring).span, 23 * 3600);
});

test('forecast distinguishes cuts, filler, current airing, partial coverage, historical reconstruction and live fallback', () => {
  const data = day(); data.truncated = true; data.historical = true;
  const html = module().timelineHTML(data, { live: true });
  for (const text of ['Cut to fit', 'Kept when saving', 'timeline-filler', 'timeline-offAir', 'Requested', 'First forecast block', 'Striped areas have no forecast', 'not off air', 'not a recording', 'fallback schedule']) assert.ok(html.includes(text), text);
  assert.ok(html.includes('&#60;A movie&#62;'));
  assert.ok(!html.includes('<A movie>'));
});

test('block selection and requested-time markers navigate to the correct slot; preserved blocks do not', async () => {
  const edits = [];
  const m = mount(async () => day(), { onEditSlot: edit => edits.push(edit) });
  const { root } = m;
  await m.timeline();
  await m.flush();
  const blocks = root.querySelectorAll('[data-timeline-block]'); blocks.forEach(dataset);
  await blocks[0].fire('click'); assert.equal(edits.length, 0);
  await blocks[1].fire('click');
  assert.deepEqual(JSON.parse(JSON.stringify(edits[0])), {templateID:'day',slotID:'one',date:'2026-11-01'});
  assert.equal(root.open, false);
  m.controller.open();
  const marker = dataset(root.querySelector('[data-timeline-slot]')); await marker.fire('click');
  assert.equal(edits.length, 2);
});

test('editing invalidates in-flight results; failures remove stale forecasts and dispose rejects late responses', async () => {
  const pending = [];
  const m = mount(() => new Promise((resolve,reject) => pending.push({resolve,reject})));
  const { root, current, controller } = m;
  await m.timeline();
  const first = m.flush(); await tick();
  current.orderMode = 'random'; controller.update(); const second = m.flush(); await tick();
  pending[1].reject(new Error('Invalid slot')); await second;
  assert.ok(root.text.includes('Invalid slot'));
  pending[0].resolve(day()); await first;
  assert.ok(root.text.includes('Invalid slot'));
  assert.ok(!root.all.includes('data-timeline-block'));
  current.dirty = false;
  controller.update();
  await m.flush();
  assert.equal(pending.length, 2, 'a cosmetic edit must not retry a failed forecast');
  controller.update({refresh:true}); const third = m.flush(); await tick(); controller.dispose();
  pending[2].resolve(day()); await third;
  assert.ok(!root.all.includes('data-timeline-block'));
});

test('updating the one preview date invalidates an older queued forecast', async () => {
  const requests = [], changes = [];
  const m = mount(async date => { requests.push(date); return day(); }, { onDateChange: date => changes.push(date) });
  const date = m.root.querySelector('[data-preview-date]'); date.value = '2026-11-02'; await date.fire('change');
  await m.flush();
  assert.deepEqual(changes, ['2026-11-02']);
  assert.equal(requests.length, 1);
  assert.equal(requests[0], '2026-11-02');
});
