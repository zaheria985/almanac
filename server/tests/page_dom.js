// A small stand-in for the browser: runs static/weather.js under node with a pretend page, clock
// and server, so the tests can say what the page shows. Not a real layout; the ids come from
// index.html and an element holds only its text, classes and attributes.
const fs = require('fs'), path = require('path'), vm = require('vm');
const STATIC = path.join(__dirname, '..', 'src', 'almanac', 'static');

function strip(html) {
  return String(html).replace(/<[^>]*>/g, ' ').replace(/&middot;/g, '·').replace(/&#(\d+);/g, (_, n) => String.fromCharCode(n))
    .replace(/&nbsp;/g, ' ').replace(/\s+/g, ' ').trim();
}

function start(page, chart) {
  const ids = {}, timers = [], listeners = {};
  let clock = page.now * 1000, n = 0;
  const on = (type, f) => { (listeners[type] = listeners[type] || []).push(f); };

  class El {
    constructor(id) { this.id = id || ''; this.html = ''; this.hidden = false; this.attrs = {}; this.set = new Set(); this.style = { setProperty() {} }; this.scrollWidth = 0; this.clientWidth = 400; this.offsetWidth = 400; }
    get classList() {
      const s = this.set;
      return { add: c => s.add(c), remove: c => s.delete(c), contains: c => s.has(c), toggle: (c, v) => { v = v === undefined ? !s.has(c) : !!v; if (v) s.add(c); else s.delete(c); return v; } };
    }
    get className() { return [...this.set].join(' '); } set className(v) { this.set = new Set(String(v).split(/\s+/).filter(Boolean)); }
    get innerHTML() { return this.html; } set innerHTML(v) { this.html = String(v); }
    get textContent() { return strip(this.html); } set textContent(v) { this.html = String(v).replace(/[&<>]/g, c => '&#' + c.charCodeAt(0) + ';'); }
    get parentNode() { return this.parent || (this.parent = new El()); }
    get nextSibling() { return null; } get firstChild() { return null; } get childElementCount() { return this.html ? 1 : 0; }
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; } setAttribute(k, v) { this.attrs[k] = String(v); }
    addEventListener() {} querySelector(s) { return this.querySelectorAll(s)[0] || null; } closest() { return null; }
    // '.name' only: the outermost divs with that class, as text
    querySelectorAll(sel) {
      if (sel[0] !== '.') return [];
      const found = [], tag = /<div\b([^>]*)>|<\/div>/g; let m, depth = 0, from = -1, at = 0;
      while ((m = tag.exec(this.html))) {
        if (m[0] === '</div>') { depth--; if (from >= 0 && depth === at) { found.push({ outerHTML: this.html.slice(from, tag.lastIndex) }); from = -1; } continue; }
        if (from < 0 && new RegExp('class="[^"]*\\b' + sel.slice(1) + '\\b').test(m[1])) { from = m.index; at = depth; }
        depth++;
      }
      return found;
    }
    insertBefore(e) { if (e.id) ids[e.id] = e; return e; } appendChild(e) { return this.insertBefore(e); }
    insertAdjacentElement(_, e) { return this.insertBefore(e); }
    remove() { delete ids[this.id]; }
  }
  for (const m of fs.readFileSync(path.join(STATIC, 'index.html'), 'utf8').matchAll(/\bid="([^"]+)"/g)) ids[m[1]] = new El(m[1]);
  ids.special.hidden = true;

  class FakeDate extends Date { constructor(...a) { if (a.length) super(...a); else super(clock); } static now() { return clock; } }
  const store = {}, body = new El();
  const T = {
    page, chart, mode: 'ok', chartMode: 'ok', reloads: 0, body,
    text: id => (ids[id] && !ids[id].hidden ? strip(ids[id].html) : null),
    el: id => ids[id] || null,
    lines: id => (ids[id] ? ids[id].querySelectorAll('.pill').map(e => strip(e.outerHTML)) : []),
    fire: type => (listeners[type] || []).forEach(f => f({ type, target: new El(), preventDefault() {} })),
    settle: async () => { for (let i = 0; i < 6; i++) await new Promise(r => setImmediate(r)); },
    // the clock runs and the timers fire
    async tick(ms) {
      const end = clock + ms;
      for (;;) {
        const t = timers.filter(x => x.at <= end).sort((a, b) => a.at - b.at)[0];
        if (!t) break;
        clock = Math.max(clock, t.at);
        if (t.every) t.at += t.every; else timers.splice(timers.indexOf(t), 1);
        t.f(); await T.settle();
      }
      clock = end;
    },
    // the clock moves but nothing runs: the device slept
    sleep(ms) { clock += ms; timers.forEach(t => { t.at += ms; }); },
  };
  const timer = (f, ms, every) => { timers.push({ id: ++n, f, at: clock + (ms || 0), every }); return n; };
  const clear = id => { const i = timers.findIndex(t => t.id === id); if (i >= 0) timers.splice(i, 1); };
  function fetch(url, o) {
    const isPage = /\/api\/v1\/page(\?|$)/.test(url), isChart = url.includes('/page/chart');
    const mode = isPage ? T.mode : isChart ? T.chartMode : 'gone';
    if (mode === 'hang') return new Promise((_, no) => { if (o && o.signal) o.signal.addEventListener('abort', () => no(new Error('aborted'))); });
    if (mode === 'gone') return Promise.reject(new TypeError('Failed to fetch'));
    if (mode !== 'ok') return Promise.resolve({ ok: false, status: +mode, json: async () => ({}) });
    const now = Math.floor(clock / 1000);
    return Promise.resolve({ ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(isPage ? { ...T.page, now } : T.chart)) });
  }
  const win = {
    document: { getElementById: id => ids[id] || null, createElement: () => new El(), body, addEventListener: on, visibilityState: 'visible', hidden: false },
    addEventListener: on, scrollTo() {}, fetch, AbortController, console: { warn() {}, error() {}, log() {} },
    location: { search: '', reload() { T.reloads++; } },
    localStorage: { getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = v; } },
    setTimeout: (f, ms) => timer(f, ms), setInterval: (f, ms) => timer(f, ms, ms), clearTimeout: clear, clearInterval: clear, Date: FakeDate, Intl,
  };
  win.window = win;
  vm.createContext(win);
  for (const f of ['chart-labels.js', 'special-rules.js', 'weather.js']) vm.runInContext(fs.readFileSync(path.join(STATIC, f), 'utf8'), win, { filename: f });
  return T;
}
module.exports = { start };
