// Day plan calendar: pure date matching compared with the server contract
// (ChannelProgramming.template(on:), DayTemplate.matches and ScheduleTests fixtures), plus render/event
// regressions in the tiny DOM fixture. No browser layout, accessibility or focus claims.
import assert from 'node:assert/strict';
import test from 'node:test';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { Element, load, plain } from './fixture.mjs';

// The shared fixture leaves dataset empty; this file needs data-* attributes, as browsers provide.
Object.defineProperty(Element.prototype, 'dataset', {
  configurable: true,
  get() {
    return Object.fromEntries(Object.entries(this.attrs).filter(([k]) => k.startsWith('data-'))
      .map(([k, v]) => [k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase()), v]));
  },
  set() {},
});

const cal = load(['day-plan-calendar.js'], {}, `({ parseDateKey, addDays, weekdayOf, daysInMonth, addOneYear, todayInZone,
  planMatches, resolveDay, neverWinsProof, summarizeMonth, matchReason, longDate, renderDayPlanCalendar })`);

const plan = (id, match, extra = {}) => ({ id, name: id[0].toUpperCase() + id.slice(1), match, days: [], dateStart: '12-01', dateEnd: '12-24', slots: [{ id: 'slot' }], ...extra });
const special = (date, name = 'Marathon') => ({ date, template: plan('copy', 'weekends', { name }) });

test('date keys follow the server validDate rules, including leap days', () => {
  for (const good of ['2026-10-25', '2028-02-29', '2026-11-01', '2000-02-29', '0001-01-01', '9999-12-31']) assert.ok(cal.parseDateKey(good), good);
  for (const bad of ['2026-2-01', '2026-02-29', '2026-11-31', '2026-00-01', '0000-01-01', '2026-10-25T00:00:00Z', '1900-02-29', '', null]) assert.equal(cal.parseDateKey(bad), null, String(bad));
  assert.equal(cal.daysInMonth(2028, 2), 29);
  assert.equal(cal.daysInMonth(2026, 2), 28);
  assert.equal(cal.daysInMonth(2100, 2), 28);
  assert.equal(cal.daysInMonth(2000, 2), 29);
  assert.equal(cal.addDays('2028-02-28', 1), '2028-02-29');
  assert.equal(cal.addDays('2026-12-31', 1), '2027-01-01');
  assert.equal(cal.addDays('0050-03-01', -1), '0050-02-28'); // years below 100 are not shifted to 19xx
  // Foundation: adding a year to Feb 29 lands on Feb 28 (server preview limit).
  assert.equal(cal.addOneYear('2028-02-29'), '2029-02-28');
  assert.equal(cal.addOneYear('2026-11-17'), '2027-11-17');
});

test('weekdays use Sunday = 1 and do not depend on the browser timezone', () => {
  assert.equal(cal.weekdayOf('2026-10-18'), 1); // Sunday
  assert.equal(cal.weekdayOf('2026-10-19'), 2); // Monday (ScheduleTests dayTemplatePriority date)
  assert.equal(cal.weekdayOf('2026-10-24'), 7); // Saturday
  assert.equal(cal.weekdayOf('2028-02-29'), 3); // Tuesday
  const module = fileURLToPath(new URL('../../Public/src/day-plan-calendar.js', import.meta.url));
  const script = `import(${JSON.stringify(module)}).then(m => console.log(JSON.stringify(['2026-03-08','2026-11-01','2026-10-19','2028-02-29','2026-12-31'].map(k => [m.weekdayOf(k), m.addDays(k, 1)]))))`;
  const outputs = ['UTC', 'Pacific/Kiritimati', 'Pacific/Pago_Pago', 'America/New_York', 'Australia/Lord_Howe'].map(TZ =>
    execFileSync(process.execPath, ['--input-type=module', '-e', script], { env: { ...process.env, TZ }, encoding: 'utf8' }).trim());
  assert.ok(outputs.every(o => o === outputs[0]), outputs.join('\n'));
  assert.equal(outputs[0], JSON.stringify([[1, '2026-03-09'], [1, '2026-11-02'], [2, '2026-10-20'], [3, '2028-03-01'], [5, '2027-01-01']]));
});

test('server today comes from the server zone, not the browser', () => {
  // ScheduleTests: at 00:30 UTC New York is still on the previous calendar day (DST end).
  assert.equal(cal.todayInZone('America/New_York', new Date('2026-11-02T00:30:00Z')), '2026-11-01');
  assert.equal(cal.todayInZone('Pacific/Kiritimati', new Date('2026-11-01T10:30:00Z')), '2026-11-02');
  assert.equal(cal.todayInZone('Not/AZone'), null);
  assert.equal(cal.todayInZone(''), null);
});

test('planMatches mirrors DayTemplate.matches', () => {
  // ScheduleTests.programmedDefaultsValidationAndYearlyRanges
  const wrap = plan('holiday', 'yearly', { dateStart: '12-20', dateEnd: '01-05' });
  assert.ok(cal.planMatches(wrap, '2027-01-03'));
  assert.ok(!cal.planMatches(wrap, '2027-02-03'));
  assert.ok(cal.planMatches(wrap, '2026-12-20') && cal.planMatches(wrap, '2027-01-05'), 'inclusive ends');
  assert.ok(!cal.planMatches(wrap, '2026-12-19') && !cal.planMatches(wrap, '2027-01-06'));
  const plain = plan('dec', 'yearly'); // server defaults 12-01…12-24
  assert.ok(cal.planMatches(plain, '2026-12-01') && cal.planMatches(plain, '2026-12-24') && !cal.planMatches(plain, '2026-12-25'));
  const leap = plan('leap', 'yearly', { dateStart: '02-29', dateEnd: '02-29' });
  assert.ok(cal.planMatches(leap, '2028-02-29'));
  assert.ok(!cal.planMatches(leap, '2027-02-28') && !cal.planMatches(leap, '2027-03-01'));
  const feb = plan('feb', 'yearly', { dateStart: '02-28', dateEnd: '03-01' });
  assert.ok(['2028-02-28', '2028-02-29', '2028-03-01', '2027-02-28', '2027-03-01'].every(k => cal.planMatches(feb, k)));
  assert.ok(cal.planMatches(plan('w', 'weekdays'), '2026-10-19') && !cal.planMatches(plan('w', 'weekdays'), '2026-10-24'));
  assert.ok(cal.planMatches(plan('e', 'weekends'), '2026-10-18') && cal.planMatches(plan('e', 'weekends'), '2026-10-24') && !cal.planMatches(plan('e', 'weekends'), '2026-10-23'));
  assert.ok(cal.planMatches(plan('c', 'chosen', { days: [2] }), '2026-10-19'));
  assert.ok(!cal.planMatches(plan('c', 'chosen', { days: [2] }), '2026-10-20'));
  assert.ok(!cal.planMatches(plan('c', 'chosen', { days: [] }), '2026-10-19'));
  assert.ok(cal.planMatches({ id: 'bare' }, '2026-10-19'), 'missing match is the server default everyDay');
  assert.ok(!cal.planMatches(plan('x', 'monthly'), '2026-10-19'));
});

test('resolveDay: dated override first, then the first matching plan, else off air', () => {
  // ScheduleTests.dayTemplatePriorityChosenDaysAndNoMatch (2026-10-19 is a Monday)
  const weekend = plan('weekend', 'weekends'), weekday = plan('weekday', 'weekdays'), all = plan('all', 'everyDay');
  assert.equal(cal.resolveDay({ templates: [weekend, weekday, all] }, '2026-10-19').winner.id, 'weekday');
  const chosen = { ...weekend, match: 'chosen', days: [2] };
  const r = cal.resolveDay({ templates: [chosen, weekday] }, '2026-10-19');
  assert.equal(r.winner.id, 'weekend');
  assert.deepEqual(plain(r.matches), [0, 1]);
  assert.equal(cal.resolveDay({ templates: [plan('none', 'weekends')] }, '2026-10-19').winner, null);
  // ScheduleTests.datedOverrideWinsOnce…: the copied weekend rule is ignored on the override date only.
  const p = { templates: [plan('daily', 'everyDay')], overrides: [special('2026-10-20')] };
  assert.deepEqual(plain(cal.resolveDay(p, '2026-10-20').winner), { kind: 'override', date: '2026-10-20', name: 'Marathon' });
  assert.equal(cal.resolveDay(p, '2026-10-21').winner.id, 'daily');
  assert.equal(cal.resolveDay(p, '2026-10-24').winner.id, 'daily', 'copied weekend match never applies elsewhere');
  // Override wins even when no recurring plan matches; duplicates (invalid drafts) use the first like the server.
  const dup = { templates: [], overrides: [special('2026-10-20', 'First'), special('2026-10-20', 'Second')] };
  const d = cal.resolveDay(dup, '2026-10-20');
  assert.equal(d.winner.name, 'First');
  assert.equal(d.duplicateOverrides, 1);
});

test('never-wins proofs are only claimed when weekday coverage proves them', () => {
  const t = [plan('weekday', 'weekdays'), plan('weekend', 'weekends'), plan('holiday', 'yearly'), plan('sat', 'chosen', { days: [7] }), plan('every', 'everyDay')];
  assert.equal(cal.neverWinsProof(t, 0), null);
  assert.equal(cal.neverWinsProof(t, 1), null);
  assert.equal(plain(cal.neverWinsProof(t, 2)).reason, 'shadowed');
  assert.deepEqual(plain(cal.neverWinsProof(t, 2)).by.map(x => x.id), ['weekday', 'weekend']);
  assert.equal(cal.neverWinsProof(t, 3).reason, 'shadowed');
  assert.equal(cal.neverWinsProof(t, 4).reason, 'shadowed');
  // A yearly plan before Every day can still win; a yearly plan before a later yearly plan is not "proven".
  const y = [plan('holiday', 'yearly'), plan('every', 'everyDay'), plan('dec', 'yearly', { dateStart: '12-05', dateEnd: '12-06' })];
  assert.equal(cal.neverWinsProof(y, 1), null);
  assert.equal(cal.neverWinsProof(y, 2).reason, 'shadowed');
  assert.equal(cal.neverWinsProof([plan('a', 'yearly'), plan('b', 'yearly', { dateStart: '12-02', dateEnd: '12-03' })], 1), null);
  assert.equal(cal.neverWinsProof([plan('c', 'chosen', { days: [] })], 0).reason, 'noDays');
});

test('summarizeMonth counts wins within the displayed month only', () => {
  const p = { mode: 'programmed', templates: [plan('holiday', 'yearly', { dateStart: '12-20', dateEnd: '01-05' }), plan('weekday', 'weekdays')], overrides: [special('2026-11-26', 'Thanksgiving')] };
  const nov = cal.summarizeMonth(p, 2026, 11);
  assert.equal(nov.days.length, 30);
  assert.equal(nov.plans[0].wins, 0);
  assert.equal(nov.plans[0].proof, null, 'not globally unreachable: it wins in December');
  assert.equal(nov.plans[1].wins, 20, '21 weekdays minus the Thanksgiving special day');
  assert.equal(nov.plans[1].matchedButLost, 1);
  assert.equal(nov.offAir, 9, 'weekends match no plan');
  assert.equal(nov.specialDays, 1);
  const dec = cal.summarizeMonth(p, 2026, 12);
  assert.equal(dec.plans[0].wins, 12);
  const feb = cal.summarizeMonth({ templates: [plan('leap', 'yearly', { dateStart: '02-29', dateEnd: '02-29' })] }, 2028, 2);
  assert.equal(feb.days.length, 29);
  assert.equal(feb.plans[0].wins, 1);
  assert.equal(cal.summarizeMonth({ templates: [plan('leap', 'yearly', { dateStart: '02-29', dateEnd: '02-29' })] }, 2027, 2).plans[0].wins, 0);
});

test('explanations name the rule and the weekday', () => {
  assert.equal(cal.longDate('2028-02-29'), 'Tuesday, February 29, 2028');
  assert.match(cal.matchReason(plan('w', 'weekdays'), '2026-10-24'), /Saturday is not a weekday/);
  assert.match(cal.matchReason(plan('h', 'yearly', { dateStart: '12-20', dateEnd: '01-05' }), '2027-01-03'), /Dec 20 – Jan 5 \(inclusive, wraps past New Year\): Jan 3 is inside/);
  assert.match(cal.matchReason(plan('c', 'chosen', { days: [7, 1] }), '2026-10-19'), /\(Sun, Sat\): does not include Monday/);
});

// ---------------------------------------------------------------- rendering

const programming = () => ({
  mode: 'programmed',
  templates: [plan('weekday', 'weekdays', { name: 'School <days>' }), plan('holiday', 'yearly', { dateStart: '12-20', dateEnd: '01-05' }), plan('every', 'everyDay')],
  overrides: [special('2026-11-10', 'Old marathon'), special('2026-11-26', 'Thanksgiving')],
});

function mount(extra = {}) {
  const root = new Element();
  const calls = { select: [], edit: [], preview: [] };
  const opts = (more = {}) => ({
    programming: programming(), today: '2026-11-17', timeZone: 'America/New_York',
    onSelectDate: d => calls.select.push(d), onEditPlan: t => calls.edit.push(plain(t)), onPreviewDate: d => calls.preview.push(d),
    ...extra, ...more,
  });
  cal.renderDayPlanCalendar(root, opts());
  return { root, calls, opts };
}

test('renders the month in the server timezone with winners, special days and escaping', () => {
  const { root } = mount();
  assert.match(root.text, /November 2026/);
  assert.match(root.text, /Server dates in America\/New_York/);
  assert.equal(root.querySelectorAll('[data-day]').length, 30);
  assert.ok(!root.all.includes('School <days>'), 'plan names are escaped');
  const day = k => root.querySelector(`[data-day="${k}"]`);
  assert.match(day('2026-11-17').attrs.class, /dpc-p0/);
  assert.match(day('2026-11-17').attrs.class, /dpc-today/);
  assert.match(day('2026-11-15').attrs.class, /dpc-p2/, 'Sunday falls through to Every day');
  assert.match(day('2026-11-26').attrs.class, /dpc-special/);
  assert.match(day('2026-11-10').attrs.class, /dpc-special/);
  assert.match(day('2026-11-10').attrs.class, /dpc-past/);
  assert.equal(day('2026-11-17').attrs['aria-pressed'], 'true');
  assert.equal(day('2026-11-17').attrs.tabindex, '0');
  // Nov 1 2026 is a Sunday: no leading blank.
  assert.equal(root.querySelector('span[class="dpc-blank"]'), null);
  // Yearly plan never wins in November but is not globally unreachable.
  assert.match(root.text, /2\. Holiday Yearly date range No wins this month/);
  assert.doesNotMatch(root.text, /Holiday Yearly date range Never wins/);
});

test('selected date explains precedence and offers edit and preview actions', async () => {
  const { root, calls } = mount();
  assert.match(root.text, /Tuesday, November 17, 2026 Today/);
  assert.match(root.text, /School &#60;days&#62; wins: it is the first day plan/);
  assert.match(root.text, /Special day : none for this date/);
  assert.match(root.text, /3\. Every : Every day: matches every date\. Matches, but School &#60;days&#62; comes first/);
  await root.querySelector('[data-dpc-edit]').fire('click');
  assert.deepEqual(calls.edit, [{ kind: 'template', id: 'weekday', index: 0 }]);
  await root.querySelector('[data-dpc-preview]').fire('click');
  assert.deepEqual(calls.preview, ['2026-11-17']);

  await root.querySelector('[data-day="2026-11-26"]').fire('click');
  assert.deepEqual(calls.select, ['2026-11-26']);
  assert.match(root.text, /Special day Thanksgiving wins/);
  assert.match(root.text, /Matches, but the special day wins/);
  await root.querySelector('[data-dpc-edit]').fire('click');
  assert.deepEqual(calls.edit.at(-1), { kind: 'override', date: '2026-11-26' });

  await root.querySelector('[data-day="2026-11-10"]').fire('click');
  assert.match(root.text, /Past/);
  assert.match(root.text, /Expired/);
  assert.match(root.text, /applied only on this date and never repeats/);
});

test('days with no match are highlighted and have no edit action', async () => {
  const p = programming(); p.templates = [plan('weekday', 'weekdays')];
  const { root, calls } = mount({ programming: p });
  assert.match(root.querySelector('[data-day="2026-11-21"]').attrs.class, /dpc-none/);
  assert.match(root.text, /9 days this month match no day plan and will be off air/);
  await root.querySelector('[data-day="2026-11-21"]').fire('click');
  assert.match(root.text, /No day plan matches\. This date is off air\./);
  assert.equal(root.querySelector('[data-dpc-edit]'), null);
  await root.querySelector('[data-dpc-preview]').fire('click');
  assert.deepEqual(calls.preview, ['2026-11-21']);
});

test('month navigation, wrap-around ranges and keyboard movement', async () => {
  const { root } = mount();
  await root.querySelector('[data-dpc-nav="1"]').fire('click');
  assert.match(root.text, /December 2026/);
  assert.match(root.querySelector('[data-day="2026-12-21"]').attrs.class, /dpc-p0/, 'weekday plan is first');
  assert.match(root.querySelector('[data-day="2026-12-20"]').attrs.class, /dpc-p1/, 'Holiday precedes Every day on a Sunday in range');
  assert.match(root.querySelector('[data-day="2026-12-19"]').attrs.class, /dpc-p2/, 'Saturday before the range is Every day');
  assert.match(root.text, /Selected Tuesday, November 17, 2026 is in another month/);
  // Dec 1 2026 is a Tuesday: two leading blanks.
  assert.equal(root.querySelector('span[class="dpc-blank"]').attrs.style, 'grid-column: span 2');
  await root.querySelector('[data-dpc-nav="-1"]').fire('click');
  await root.querySelector('[data-dpc-nav="-1"]').fire('click');
  assert.match(root.text, /October 2026/);
  await root.querySelector('[data-dpc-today]').fire('click');
  assert.match(root.text, /November 2026/);
  await root.querySelector('[data-day="2026-11-30"]').fire('keydown', { key: 'ArrowRight' });
  assert.match(root.text, /December 2026/);
  assert.equal(root.querySelector('[data-day="2026-12-01"]').attrs['aria-pressed'], 'true');
  await root.querySelector('[data-day="2026-12-01"]').fire('keydown', { key: 'PageUp' });
  assert.equal(root.querySelector('[data-day="2026-11-01"]').attrs['aria-pressed'], 'true');
});

test('leap day and year rollover render correctly', async () => {
  const { root } = mount({ today: '2028-02-28', programming: { mode: 'programmed', templates: [plan('leap', 'yearly', { dateStart: '02-29', dateEnd: '02-29' })], overrides: [] } });
  assert.match(root.text, /February 2028/);
  assert.equal(root.querySelectorAll('[data-day]').length, 29);
  assert.match(root.querySelector('[data-day="2028-02-29"]').attrs.class, /dpc-p0/);
  assert.match(root.querySelector('[data-day="2028-02-28"]').attrs.class, /dpc-none/);
  for (let i = 0; i < 11; i++) await root.querySelector('[data-dpc-nav="1"]').fire('click');
  assert.match(root.text, /January 2029/);
});

test('preview is disabled beyond the server one-year limit', async () => {
  const { root } = mount({ selectedDate: '2027-11-18' });
  assert.match(root.text, /November 2027/);
  assert.ok('disabled' in root.querySelector('[data-dpc-preview]').attrs);
  assert.match(root.text, /up to one year ahead/);
  const ok = mount({ selectedDate: '2027-11-17' }).root;
  assert.ok(!('disabled' in ok.querySelector('[data-dpc-preview]').attrs));
});

test('rerendering reflects the changed draft and keeps selection without mutating programming', async () => {
  const { root, opts } = mount();
  await root.querySelector('[data-day="2026-11-19"]').fire('click');
  const p = programming();
  p.templates.unshift(p.templates.pop()); // parent moves Every day to the top
  const reordered = JSON.stringify(p);
  cal.renderDayPlanCalendar(root, opts({ programming: p }));
  assert.equal(JSON.stringify(p), reordered, 'rendering does not mutate the draft');
  assert.match(root.querySelector('[data-day="2026-11-19"]').attrs.class, /dpc-p0/);
  assert.match(root.text, /Thursday, November 19, 2026/);
  assert.match(root.text, /Every wins/);
  assert.match(root.text, /2\. School &#60;days&#62; Weekdays Never wins Earlier plans \(Every\) match every day it does/);
  assert.match(root.text, /3\. Holiday Yearly date range Never wins Earlier plans \(Every\)/);
  // Browsing does not touch the draft.
  const snapshot = JSON.stringify(p);
  await root.querySelector('[data-dpc-nav="1"]').fire('click');
  await root.querySelector('[data-day="2026-12-02"]').fire('click');
  assert.equal(JSON.stringify(p), snapshot);
});

test('a key keeps selection when the parent recreates the mount element; selectedDate prop is adopted on change', async () => {
  const first = new Element();
  const base = { programming: programming(), today: '2026-11-17', timeZone: 'UTC', key: 'channel-7' };
  cal.renderDayPlanCalendar(first, base);
  await first.querySelector('[data-day="2026-11-20"]').fire('click');
  const second = new Element();
  const out = cal.renderDayPlanCalendar(second, base);
  assert.equal(out.selectedDate, '2026-11-20');
  assert.equal(second.querySelector('[data-day="2026-11-20"]').attrs['aria-pressed'], 'true');
  // Same prop again does not override an internal choice; a new prop value does.
  cal.renderDayPlanCalendar(second, { ...base, selectedDate: '2026-11-02' });
  await second.querySelector('[data-day="2026-11-03"]').fire('click');
  assert.equal(cal.renderDayPlanCalendar(second, { ...base, selectedDate: '2026-11-02' }).selectedDate, '2026-11-03');
  assert.equal(cal.renderDayPlanCalendar(second, { ...base, selectedDate: '2027-01-02' }).month, '2027-01');
});

test('onSelectDate may re-render synchronously without loops', async () => {
  const root = new Element();
  let renders = 0;
  const opts = { programming: programming(), today: '2026-11-17', timeZone: 'UTC', onSelectDate: d => { renders++; cal.renderDayPlanCalendar(root, { ...opts, selectedDate: d }); } };
  cal.renderDayPlanCalendar(root, opts);
  await root.querySelector('[data-day="2026-11-05"]').fire('click');
  assert.equal(renders, 1);
  assert.equal(root.querySelector('[data-day="2026-11-05"]').attrs['aria-pressed'], 'true');
  await root.querySelector('[data-day="2026-11-05"]').fire('click');
  assert.equal(renders, 1, 'reselecting the same date does not notify again');
});

test('unknown server date: no today/past marks; simple mode shows a note', () => {
  const root = new Element();
  cal.renderDayPlanCalendar(root, { programming: programming(), today: '', timeZone: '', selectedDate: '2026-11-17' });
  assert.match(root.text, /Server dates in the server's local timezone\. The server's date is not known yet/);
  assert.ok(!root.all.includes('dpc-today') && !root.all.includes('dpc-past'));
  assert.equal(root.querySelector('[data-dpc-today]'), null);
  const simple = new Element();
  cal.renderDayPlanCalendar(simple, { programming: { mode: 'simple' } });
  assert.match(simple.text, /applies to Programmed schedules/);
});
