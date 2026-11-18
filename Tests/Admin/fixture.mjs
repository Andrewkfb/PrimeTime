// Tiny DOM fixture and module loader shared by the Jellyfin connection tests. It supports only the selectors
// and properties the admin modules use, and makes no browser layout, accessibility or focus claims.
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

export class Element {
  constructor(tag = 'root', attrs = {}, parent = null) {
    this.tag = tag; this.attrs = attrs; this.parent = parent; this.children = []; this.listeners = {};
    this.dataset = {}; this.className = attrs.class || ''; this.hidden = 'hidden' in attrs; this.disabled = false;
    this.value = attrs.value || ''; this.html = ''; this.own = false;
  }
  set innerHTML(html) {
    this.html = html; this.own = true; this.children = [];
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
      select.value = (options.find(o => 'selected' in o.attrs) || options[0])?.attrs.value || '';
    }
  }
  get innerHTML() { return this.html; }
  querySelectorAll(selector) {
    const m = selector.match(/^(\w+)?(?:\[([^=\]]+)(?:="([^"]*)")?\])?$/);
    if (!m) throw new Error(`Unsupported fixture selector: ${selector}`);
    const matches = el => (!m[1] || el.tag === m[1]) && (!m[2] || m[2] in el.attrs && (m[3] === undefined || el.attrs[m[2]] === m[3]));
    return this.children.flatMap(c => [...(matches(c) ? [c] : []), ...c.querySelectorAll(selector)]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  dispatchEvent(event) { this.fire(event.type, event); }
  // Awaits every listener so tests can observe the whole asynchronous submit.
  async fire(name, event = {}) {
    for (const cb of this.listeners[name] || []) await cb({ target: this, currentTarget: this, preventDefault() {}, ...event });
  }
  // Markup of this element plus whatever was rendered into descendants separately (for example a form into a slot).
  get all() { return this.html + this.children.map(c => (c.own ? c.html : '') + c.all).join(''); }
  // Text as shown (tags removed), including separately rendered descendants.
  get text() { return this.all.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim(); }
}

// Loads Public/src modules into one vm context with their import lines removed.
export function load(names, globals, expression) {
  const source = names.map(name => readFileSync(new URL(`../../Public/src/${name}`, import.meta.url), 'utf8')
    .replace(/^import .*;\n/gm, '').replaceAll('export ', '')).join('\n');
  return runInNewContext(`${source}\n${expression}`, { h: s => String(s ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`), ...globals });
}

// Objects made inside the vm have another realm's prototypes; compare them as plain JSON.
export const plain = value => JSON.parse(JSON.stringify(value));

export const tick = () => new Promise(resolve => setImmediate(resolve));
