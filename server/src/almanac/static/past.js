/* Past weather page (approved mockup almanac-past-weather-v1): eight tabs, each loading its own
   read-only JSON from /api/v1/past/<tab>. Every figure is tagged YOUR STATION or AREA HISTORY;
   a missing value is a dash. No outside scripts or fonts; nothing is sent anywhere. */
(function () {
  'use strict';
  var DEG = '°', DASH = '—', MINUS = '−', MID = ' · ', NDASH = '–';
  var TZ = 'UTC';  // replaced by the server's zone (header.tz) before anything is shown
  var H = null; // header
  var cache = {};
  var state = { tab: 'today', day: null, range: '7d', calMode: 'high', month: null, mday: null };

  function $(id) { return document.getElementById(id); }
  function has(v) { return v !== null && v !== undefined && !(typeof v === 'number' && isNaN(v)); }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  function num(v) { var n = Math.round(v); return (n < 0 ? MINUS + Math.abs(n) : String(n)); }
  function deg(v) { return has(v) ? num(v) + DEG : DASH; }
  function fx(v, d) { return has(v) ? Number(v).toFixed(d) : DASH; }
  function setHTML(id, h) { var e = $(id); if (e) e.innerHTML = h; }
  function get(url) { return fetch(url, { cache: 'no-store' }).then(function (r) { if (!r.ok) throw new Error(url + ' ' + r.status); return r.json(); }); }
  function sc(v, a, b, A, B) { return A + (v - a) / (b - a) * (B - A); }
  function T(x, y, s, o) { o = o || {}; return '<text x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" font-size="' + (o.fs || 15) + '" fill="' + (o.c || '#9aa0a6') + '"' + (o.a ? ' text-anchor="' + o.a + '"' : '') + (o.w ? ' font-weight="' + o.w + '"' : '') + '>' + s + '</text>'; }
  function line(pts, c, w, dash) { return '<polyline fill="none" stroke="' + c + '" stroke-width="' + (w || 2) + '"' + (dash ? ' stroke-dasharray="' + dash + '"' : '') + ' stroke-linejoin="round" stroke-linecap="round" points="' + pts.map(function (p) { return p[0].toFixed(1) + ',' + p[1].toFixed(1); }).join(' ') + '"/>'; }
  function segs(pts, c, w, dash) { // pts may hold nulls: draw each unbroken run (gaps stay gaps)
    var out = '', run = [];
    pts.concat([null]).forEach(function (p) { if (p) run.push(p); else { if (run.length > 1) out += line(run, c, w, dash); else if (run.length === 1) out += '<circle cx="' + run[0][0].toFixed(1) + '" cy="' + run[0][1].toFixed(1) + '" r="' + ((w || 2) / 2 + .5) + '" fill="' + c + '"/>'; run = []; } });
    return out;
  }
  function hline(L, R, y) { return '<line x1="' + L + '" x2="' + R + '" y1="' + y.toFixed(1) + '" y2="' + y.toFixed(1) + '" stroke="rgba(255,255,255,.07)"/>'; }
  function mk(id, h, fn) { var el = $(id); if (!el || !el.offsetParent) return; var W = el.clientWidth || 600; el.innerHTML = '<svg width="' + W + '" height="' + h + '" viewBox="0 0 ' + W + ' ' + h + '">' + fn(W, h) + '</svg>'; thin(el.firstChild, W); }
  // a row of three or more labels on one line (an axis): drop any label that would touch the one
  // before it or run past the chart's edge, so a narrow screen shows fewer labels, never a pile
  function thin(svg, W) {
    if (!svg || !svg.getBBox) return;
    var rows = {};
    [].forEach.call(svg.querySelectorAll('text'), function (t) { var y = t.getAttribute('y'); (rows[y] = rows[y] || []).push(t); });
    Object.keys(rows).forEach(function (y) {
      var g = rows[y]; if (g.length < 3) return;
      var last = null;
      g.map(function (t) { return [t, t.getBBox()]; }).sort(function (a, b) { return a[1].x - b[1].x; }).forEach(function (p) {
        var b = p[1];
        if ((last && b.x < last.x + last.width + 6) || b.x < 0 || b.x + b.width > W) p[0].remove(); else last = b;
      });
    });
  }
  function tband(t) { return t <= 32 ? '#5b8fd6' : t <= 50 ? '#3fb6a8' : t <= 75 ? '#6bbf59' : t <= 90 ? '#e3a33a' : '#d6453d'; }
  var STOPS = [[10, [59, 91, 219]], [32, [91, 143, 214]], [50, [63, 182, 168]], [65, [107, 191, 89]], [80, [227, 200, 74]], [90, [232, 132, 58]], [100, [214, 69, 61]]];
  function heat(t) { if (t <= STOPS[0][0]) return 'rgb(' + STOPS[0][1] + ')'; for (var i = 1; i < STOPS.length; i++) { if (t <= STOPS[i][0]) { var a = STOPS[i - 1], b = STOPS[i], k = (t - a[0]) / (b[0] - a[0]); return 'rgb(' + [0, 1, 2].map(function (j) { return Math.round(a[1][j] + k * (b[1][j] - a[1][j])); }).join(',') + ')'; } } return 'rgb(' + STOPS[STOPS.length - 1][1] + ')'; }
  function rainColor(v) { if (!has(v)) return null; if (v < 0.01) return 'rgba(255,255,255,.07)'; var k = Math.min(1, Math.log(1 + v * 4) / Math.log(1 + 3 * 4)); return 'rgb(' + Math.round(70 - 40 * k) + ',' + Math.round(110 + 60 * k) + ',' + Math.round(170 + 80 * k) + ')'; }

  /* ---- dates and times in the station's zone ---- */
  function fmt(opts) { return new Intl.DateTimeFormat('en-US', Object.assign({ timeZone: TZ }, opts)); }
  function parts(ts) { var o = {}; fmt({ year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', hourCycle: 'h23', minute: 'numeric' }).formatToParts(new Date(ts * 1000)).forEach(function (p) { o[p.type] = p.value; }); return { y: +o.year, m: +o.month, d: +o.day, h: +o.hour % 24, mi: +o.minute }; }
  function clock(ts) { return fmt({ hour: 'numeric', minute: '2-digit' }).format(new Date(ts * 1000)); }
  function hourShort(h) { return h === 0 ? '12a' : h === 12 ? '12p' : (h > 12 ? (h - 12) + 'p' : h + 'a'); }
  function hourLong(h) { return h === 0 ? '12 AM' : h === 12 ? '12 PM' : (h > 12 ? (h - 12) + ' PM' : h + ' AM'); }
  var MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  var WD = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  function dParts(s) { return { y: +s.slice(0, 4), m: +s.slice(5, 7), d: +s.slice(8, 10) }; }
  function md(s) { var p = dParts(s); return MON[p.m - 1] + ' ' + p.d; }
  function mdy(s) { var p = dParts(s); return MON[p.m - 1] + ' ' + p.d + ', ' + p.y; }
  function wmdy(s) { var p = dParts(s); var w = new Date(Date.UTC(p.y, p.m - 1, p.d)).getUTCDay(); return WD[w] + ', ' + MON[p.m - 1] + ' ' + p.d + ', ' + p.y; }
  function dayShort(iso) { return wmd(iso).split(',')[0] + ' ' + Number(iso.slice(8, 10)); }
  function wmd(s) { var p = dParts(s); var w = new Date(Date.UTC(p.y, p.m - 1, p.d)).getUTCDay(); return WD[w] + ', ' + MON[p.m - 1] + ' ' + p.d; }
  function addDays(s, n) { var p = dParts(s); var t = new Date(Date.UTC(p.y, p.m - 1, p.d + n)); return t.toISOString().slice(0, 10); }
  function range(a, b) { var A = dParts(a), B = dParts(b); if (A.y === B.y && A.m === B.m) return MON[A.m - 1] + ' ' + A.d + NDASH + B.d + ', ' + B.y; if (A.y === B.y) return md(a) + ' ' + NDASH + ' ' + md(b) + ', ' + B.y; return mdy(a) + ' ' + NDASH + ' ' + mdy(b); }
  function ago(ts) { if (!has(ts)) return DASH; var s = Math.max(0, Math.round(Date.now() / 1000 - ts)); if (s < 5) return 'now'; if (s < 90) return s + ' s ago'; if (s < 5400) return Math.round(s / 60) + ' min ago'; if (s < 172800) return Math.round(s / 3600) + ' h ago'; return Math.round(s / 86400) + ' days ago'; }

  function sinceTxt() { return H ? mdy(H.station.since) : DASH; }
  function areaYears() { var a = H && H.area.primary; return a && a.rows ? a.first.slice(0, 4) + NDASH + a.last.slice(0, 4) : DASH; }
  function primName() { return H ? H.area.primary.name : 'area station'; }
  function noArea() { return '<div class="empty">No area history yet. Set ALMANAC_AREA_PRIMARY to a nearby NOAA climate station, then load it once with <b>python -m almanac.cli area-history load</b>.</div>'; }

  /* ---- header ---- */
  function renderHeader() {
    var st = H.station, ar = H.area;
    var sd = st.days + ' day' + (st.days === 1 ? '' : 's') + ' of station record';
    var ad = ar.years ? ar.years + ' years of area history' : 'no area history loaded yet';
    setHTML('h-count', sd + MID + ad);
    var tags = '<span class="tag st">Your station since ' + esc(mdy(st.since)) + '</span>';
    if (ar.primary.rows) tags += '<span class="tag hi">Area history ' + areaYears() + MID + esc(ar.primary.name.split(' ')[0]) + MID + 'daily high, low, rain</span>';
    setHTML('h-tags', tags);
    setHTML('h-place', H.place ? esc(H.place) : '');
  }

  /* ---- tab 1: today in context ---- */
  function renderToday(D) {
    var hs = D.hours, n = hs.length - 1;
    var yt = $('ctx-yard');  // no yard line until the yard correction is learned: no yard tag either
    if (yt) yt.style.display = hs.some(function (h) { return has(h.yard); }) ? '' : 'none';
    var vals = [];
    hs.forEach(function (h) { ['temp', 'yard', 'p10', 'p90', 'normal'].forEach(function (k) { if (has(h[k])) vals.push(h[k]); }); });
    if (!vals.length) { setHTML('c36', '<div class="empty">No forecast and no area history to show yet.</div>'); setHTML('c36-cap', ''); return; }
    var lo = Math.floor((Math.min.apply(null, vals) - 3) / 10) * 10, hi = Math.ceil((Math.max.apply(null, vals) + 3) / 10) * 10;
    mk('c36', 400, function (W, Hh) {
      var narrow = W < 600, L = narrow ? 44 : 50, R = W - (narrow ? 84 : 150), Tp = 22, B = Hh - 48, o = '';
      var X = function (i) { return sc(i, 0, n, L, R); }, Y = function (v) { return sc(v, lo, hi, B, Tp); };
      for (var v = lo; v <= hi; v += 10) o += hline(L, R, Y(v)) + T(L - 8, Y(v) + 5, num(v) + DEG, { a: 'end' });
      if (32 > lo && 32 < hi) o += '<line x1="' + L + '" x2="' + R + '" y1="' + Y(32) + '" y2="' + Y(32) + '" stroke="rgba(147,197,253,.4)" stroke-dasharray="3 4"/>' + T(L + 8, Y(32) - 6, '32 freezing', { c: '#93C5FD' });
      var up = [], dn = [];
      hs.forEach(function (h, i) { if (has(h.p10) && has(h.p90)) { up.push([X(i), Y(h.p90)]); dn.push([X(i), Y(h.p10)]); } });
      if (up.length > 1) o += '<polygon fill="rgba(255,255,255,.10)" points="' + up.concat(dn.slice().reverse()).map(function (p) { return p[0].toFixed(1) + ',' + p[1].toFixed(1); }).join(' ') + '"/>';
      o += segs(hs.map(function (h, i) { return has(h.normal) ? [X(i), Y(h.normal)] : null; }), 'rgba(255,255,255,.55)', 2, '7 6');
      // day dividers and names
      var p0 = parts(hs[0].ts), firstMid = -1;
      hs.forEach(function (h, i) { if (firstMid < 0 && i > 0 && parts(h.ts).h === 0) firstMid = i; });
      if (firstMid < 0 || X(firstMid) - L > (narrow ? 90 : 150)) o += T(L + 8, Tp + 14, (narrow ? dayShort : wmd)(p0.y + '-' + String(p0.m).padStart(2, '0') + '-' + String(p0.d).padStart(2, '0')), { c: '#cfd3d8' });
      hs.forEach(function (h, i) { var p = parts(h.ts); if (i > 0 && p.h === 0) { var x = X(i); o += '<line x1="' + x + '" x2="' + x + '" y1="' + Tp + '" y2="' + B + '" stroke="rgba(255,255,255,.2)"/>' + T(x + 8, Tp + 14, (narrow ? dayShort : wmd)(p.y + '-' + String(p.m).padStart(2, '0') + '-' + String(p.d).padStart(2, '0')), { c: '#cfd3d8' }); } });
      o += segs(hs.map(function (h, i) { return has(h.temp) ? [X(i), Y(h.temp)] : null; }), '#e8e8e8', 3);
      o += segs(hs.map(function (h, i) { return has(h.yard) ? [X(i), Y(h.yard)] : null; }), '#7DD3FC', 3.5);
      // markers: forecast highs (per daytime stretch), the forecast low and the yard low each night
      var days = {};
      hs.forEach(function (h, i) { if (!has(h.temp)) return; var p = parts(h.ts); if (p.h < 9 || p.h > 18) return; var k = p.d; if (!days[k] || h.temp > hs[days[k]].temp) days[k] = i; });
      Object.keys(days).forEach(function (k) { var i = days[k]; if (i === 0 || i === n) return; o += '<circle cx="' + X(i) + '" cy="' + Y(hs[i].temp) + '" r="4" fill="#e8e8e8"/>' + T(X(i), Y(hs[i].temp) - 12, num(hs[i].temp) + DEG, { c: '#fff', w: 800, a: 'middle' }); });
      var runs = [], run = null;
      hs.forEach(function (h, i) { if (has(h.yard)) { if (!run) { run = []; runs.push(run); } run.push(i); } else run = null; });
      runs.forEach(function (r) {
        if (r[r.length - 1] === n && r.length < 10) return; // a night cut off at the right edge
        var yi = r.reduce(function (a, i) { return hs[i].yard < hs[a].yard ? i : a; }, r[0]);
        var fi = r.reduce(function (a, i) { return hs[i].temp < hs[a].temp ? i : a; }, r[0]);
        o += '<circle cx="' + X(fi) + '" cy="' + Y(hs[fi].temp) + '" r="4" fill="#e8e8e8"/>' + T(X(fi) - 8, Y(hs[fi].temp) - 12, 'area ' + num(hs[fi].temp) + DEG, { c: '#e8e8e8', w: 700, a: 'end' });
        o += '<circle cx="' + X(yi) + '" cy="' + Y(hs[yi].yard) + '" r="5" fill="#7DD3FC"/>' + T(X(yi), Y(hs[yi].yard) + 24, 'your yard ' + num(hs[yi].yard) + DEG, { c: '#7DD3FC', w: 800, a: 'middle' });
      });
      // right-edge labels, kept apart
      var last = hs[n], labs = [];
      if (has(last.p90)) labs.push([Y(last.p90), narrow ? 'high end' : 'usual high end', '#9aa0a6', 400]);
      if (has(last.temp)) labs.push([Y(last.temp), 'forecast', '#e8e8e8', 700]);
      if (has(last.normal)) labs.push([Y(last.normal), 'normal', 'rgba(255,255,255,.7)', 400]);
      if (has(last.p10)) labs.push([Y(last.p10), narrow ? 'low end' : 'usual low end', '#9aa0a6', 400]);
      labs.sort(function (a, b) { return a[0] - b[0]; });
      for (var j = 1; j < labs.length; j++) if (labs[j][0] - labs[j - 1][0] < 20) labs[j][0] = labs[j - 1][0] + 20;
      labs.forEach(function (l) { o += T(R + 8, l[0] + 5, l[1], { c: l[2], w: l[3] }); });
      for (var k = 0; k <= n; k += (narrow ? 9 : 3)) o += T(X(k), B + 22, hourShort(parts(hs[k].ts).h), { a: 'middle' });
      return o;
    });
    var cap = D.area_years ? 'grey band is history, not a prediction: the usual range (10th' + NDASH + '90th percentile) for these dates, ' + D.area_years[0] + NDASH + D.area_years[1] + ', from ' + esc(D.station) + '’s daily highs and lows spread over the day' : 'no area history loaded yet, so no band or normal';
    if (D.forecast.state === 'unavailable') cap += MID + 'forecast unavailable';
    else if (D.forecast.state === 'old') cap += MID + 'forecast ' + Math.round(D.forecast.age_s / 3600) + ' h old';
    setHTML('c36-cap', cap);
  }

  /* ---- tab 2: any day ---- */
  function row(icon, color, k, v, first) { return '<div class="row' + (first ? ' first' : '') + '"><span class="k">' + (icon ? '<span class="mdi mdi-' + icon + '" style="color:' + color + '"></span>' : '') + k + '</span><span class="v">' + v + '</span></div>'; }
  function renderDay(D) {
    setHTML('d-label', esc(wmdy(D.date)));
    $('d-input').value = D.date;
    var s = D.station, h = '';
    if (s) {
      h += '<div class="ctitle"><span class="t">THAT DAY</span><span class="tag st">Your station</span></div>';
      h += row('thermometer-chevron-up', '#e3a33a', 'High', '<b>' + deg(s.high) + '</b>' + (has(s.high_ts) ? ' <span class="q">at ' + clock(s.high_ts) + '</span>' : ''), true);
      h += row('thermometer-chevron-down', '#5b8fd6', 'Low', '<b>' + deg(s.low) + '</b>' + (has(s.low_ts) ? ' <span class="q">at ' + clock(s.low_ts) + (s.frost ? MID + 'frost' : '') + '</span>' : ''));
      h += row('water', '#7DD3FC', 'Rain', '<b>' + (has(s.rain) ? fx(s.rain, 2) + ' in' : DASH) + '</b>');
      h += row('weather-windy', '#2dd4bf', 'Peak gust', has(s.gust) ? '<b>' + Math.round(s.gust) + ' mph</b>' + (s.gust_dir_name ? ' from ' + s.gust_dir_name : '') + (has(s.gust_ts) ? ' <span class="q">at ' + clock(s.gust_ts) + '</span>' : '') : '<b>' + DASH + '</b>');
      h += row('water-percent', '#60a5fa', 'Avg humidity', '<b>' + (has(s.humidity) ? Math.round(s.humidity) + '%' : DASH) + '</b>');
      h += row('white-balance-sunny', '#f5b335', 'Sunshine', '<b>' + (has(s.sunshine) ? fx(s.sunshine, 1) + ' h' : DASH) + '</b>');
      var note = [];
      if (s.source === 'ha_hourly' || s.source === 'mixed') note.push('hourly figures imported from Home Assistant');
      if (has(s.coverage) && s.coverage < 0.995) note.push('readings cover ' + Math.round(s.coverage * 100) + '% of the day');
      if (note.length) h += '<div class="q" style="font-size:15px;padding:6px 4px 0">' + note.join(MID) + '</div>';
      h += '<div id="cday" class="chartbox" style="margin-top:6px"></div>';
    } else if (D.before_station) {
      var a = D.area_day, c = D.crosscheck_day;
      h += '<div class="ctitle"><span class="t">THAT DAY</span><span class="tag hi">Area history</span></div>';
      h += '<div class="q" style="font-size:15px;padding:0 4px 8px;text-align:center">Your station started ' + esc(sinceTxt()) + '. This date comes only from area history, as NOAA files it (the observer reads the gauges each morning).</div>';
      if (a) {
        h += row('', '', '<b style="color:#d8c7a0">' + esc(a.station) + '</b>', '', true);
        h += row('thermometer-chevron-up', '#e3a33a', 'High', '<b>' + deg(a.tmax) + '</b>');
        h += row('thermometer-chevron-down', '#5b8fd6', 'Low', '<b>' + deg(a.tmin) + '</b>' + (has(a.tmin) && a.tmin <= H.frost ? ' <span class="q">frost</span>' : ''));
        h += row('water', '#7DD3FC', 'Rain', '<b>' + (has(a.prcp) ? fx(a.prcp, 2) + ' in' : DASH) + '</b>');
        h += row('snowflake', '#93C5FD', 'Snowfall', '<b>' + (has(a.snow) ? fx(a.snow, 1) + ' in' : DASH) + '</b>');
      } else h += '<div class="empty">No area record for this date (a gap in the area history).</div>';
      if (c) h += row('', '', '<span class="q">' + esc(c.station) + '</span>', deg(c.tmax) + ' / ' + deg(c.tmin) + MID + (has(c.prcp) ? fx(c.prcp, 2) + ' in' : DASH) + ' <span class="q">(cross-check)</span>');
      h += '<div class="q" style="font-size:15px;padding:8px 4px 0">Wind, gust, humidity and sunshine exist only from your station.</div>';
    } else {
      h += '<div class="ctitle"><span class="t">THAT DAY</span><span class="tag st">Your station</span></div>';
      h += '<div class="empty">No outdoor readings at your station that day (a gap; nothing is filled in).</div>';
    }
    setHTML('d-that', h);
    if (s && s.curve && s.curve.length > 1) drawDayCurve(s, D.date);
    var hi = D.history, r = '';
    r += '<div class="ctitle"><span class="t">THIS DATE IN HISTORY' + MID + md(D.date).toUpperCase() + '</span><span class="tag hi">Area history</span></div>';
    if (!H.area.primary.rows) { setHTML('d-hist', r + noArea()); return; }
    r += row('', '', 'Normal high', '<b>' + deg(hi.normal_high) + '</b>', true);
    r += row('', '', 'Normal low', '<b>' + deg(hi.normal_low) + '</b>');
    var share = has(hi.rain_share) && hi.rain_share > 0 ? MID + 'rain on 1 day in ' + Math.max(1, Math.round(1 / hi.rain_share)) : '';
    r += row('', '', 'Avg rain', '<b>' + (has(hi.rain) ? fx(hi.rain, 2) + ' in' : DASH) + '</b> <span class="q">' + share + '</span>');
    r += row('', '', 'Record high', hi.record_high ? '<b>' + deg(hi.record_high.value) + '</b> <span class="q">in ' + hi.record_high.day.slice(0, 4) + '</span>' : '<b>' + DASH + '</b>');
    r += row('', '', 'Record low', hi.record_low ? '<b>' + deg(hi.record_low.value) + '</b> <span class="q">in ' + hi.record_low.day.slice(0, 4) + '</span>' : '<b>' + DASH + '</b>');
    if (!D.before_station && D.area_day) r += row('', '', 'That day', deg(D.area_day.tmax) + ' / ' + deg(D.area_day.tmin) + MID + (has(D.area_day.prcp) ? fx(D.area_day.prcp, 2) + ' in' : DASH) + ' <span class="q">at ' + esc(hi.station) + '</span>');
    r += '<div style="font-size:15px;color:#9aa0a6;padding:12px 4px 4px">The last 5 years on ' + md(D.date) + '</div>';
    r += '<table><tr><th>Year</th><th>High</th><th>Low</th><th>Rain</th><th></th></tr>';
    hi.years.forEach(function (y) { r += '<tr><td>' + y.year + '</td><td>' + deg(y.high) + '</td><td>' + deg(y.low) + '</td><td>' + fx(y.rain, 2) + '</td><td class="k">' + esc(y.note || '') + '</td></tr>'; });
    r += '</table><div class="q" style="font-size:15px;padding:8px 4px 0">' + esc(hi.station) + ', normals ' + H.area.normals[0] + NDASH + H.area.normals[1] + ', records ' + areaYears() + '</div>';
    setHTML('d-hist', r);
  }
  function drawDayCurve(s, day) {
    var pts = s.curve, p0 = dParts(day);
    var start = Date.UTC(p0.y, p0.m - 1, p0.d) / 1000; // shift to local midnight via first point's local hour
    var vs = pts.map(function (p) { return p[1]; });
    var lo = Math.floor((Math.min.apply(null, vs) - 3) / 10) * 10, hi = Math.ceil((Math.max.apply(null, vs) + 3) / 10) * 10;
    if (hi - lo < 30) hi = lo + 30;
    function hourOf(ts) { var p = parts(ts); var dd = (Date.UTC(p.y, p.m - 1, p.d) / 1000 - start) / 86400; return dd * 24 + p.h + p.mi / 60; }
    mk('cday', 150, function (W, Hh) {
      var L = 40, R = W - 14, Tp = 26, B = Hh - 28, o = '';
      var X = function (h) { return sc(h, 0, 24, L, R); }, Y = function (v) { return sc(v, lo, hi, B, Tp); };
      for (var v = lo + 10; v < hi; v += 10) o += hline(L, R, Y(v)) + T(L - 6, Y(v) + 5, num(v) + DEG, { a: 'end' });
      var line_ = [], prev = null;
      pts.forEach(function (p) { var h = hourOf(p[0]); if (prev !== null && p[0] - prev > 4000) line_.push(null); line_.push([X(h), Y(p[1])]); prev = p[0]; });
      o += segs(line_, '#3fb6a8', 3);
      if (has(s.high) && has(s.high_ts)) { var hx = X(hourOf(s.high_ts)), hy = Y(Math.min(hi, s.high)); o += '<circle cx="' + hx + '" cy="' + hy + '" r="4" fill="#e3a33a"/>' + T(hx, hy - 10, num(s.high) + DEG + ' ' + clock(s.high_ts).replace(' PM', 'p').replace(' AM', 'a'), { c: '#e3a33a', a: 'middle', w: 700 }); }
      if (has(s.low) && has(s.low_ts)) { var lx = X(hourOf(s.low_ts)), ly = Y(Math.max(lo, s.low)); o += '<circle cx="' + lx + '" cy="' + ly + '" r="4" fill="#5b8fd6"/>' + T(lx + 10, ly + 5, num(s.low) + DEG + ' ' + clock(s.low_ts).replace(' PM', 'p').replace(' AM', 'a'), { c: '#93C5FD', w: 700, a: lx > R - 90 ? 'end' : 'start' }); }
      ['12a', '6a', '12p', '6p', '12a'].forEach(function (t, i) { o += T(X(i * 6), B + 22, t, { a: 'middle' }); });
      return o;
    });
  }

  /* ---- tab 3: records ---- */
  function cell(big, dt, extra) { return '<span class="big">' + big + '</span>' + (extra || '') + (dt ? '<span class="dt">' + dt + '</span>' : ''); }
  function na(t) { return '<span class="na">' + t + '</span>'; }
  function renderRecords(D) {
    var s = D.station, a = D.area, h = '';
    h += '<div class="ctitle"><span class="t">RECORDS</span></div><div class="tscroll"><table class="rec">';
    h += '<tr><th style="width:26%"></th><th style="width:37%"><span class="tag st">Your station (since ' + esc(mdy(D.since)) + ')</span></th><th><span class="tag hi">Area (' + (H.area.years || 0) + ' years, ' + areaYears() + ')</span></th></tr>';
    var none = s.days ? null : na('no station days yet');
    function R(icon, color, k, sv, av) { h += '<tr><td class="k"><span class="mdi mdi-' + icon + '" style="color:' + color + '"></span>' + k + '</td><td>' + (none || sv) + '</td><td>' + (a.rows ? av : na('no area history loaded yet')) + '</td></tr>'; }
    function cx(rec, f) { return has(rec.cross) ? MID + esc(a.cross_station) + ' ' + f(rec.cross) : ''; }
    R('thermometer-chevron-up', '#e3a33a', 'Record high', s.high ? cell(deg(s.high.value), mdy(s.high.day)) : na(DASH), a.high ? cell(deg(a.high.value), mdy(a.high.day) + cx(a.high, deg)) : na(DASH));
    R('thermometer-chevron-down', '#5b8fd6', 'Record low', s.low ? cell(deg(s.low.value), mdy(s.low.day)) : na(DASH), a.low ? cell(deg(a.low.value), mdy(a.low.day) + cx(a.low, deg)) : na(DASH));
    R('weather-windy', '#2dd4bf', 'Peak gust', s.gust ? cell(Math.round(s.gust.value) + ' mph', mdy(s.gust.day), s.gust.dir_name ? ' from ' + s.gust.dir_name : '') : na(DASH), na('not in area history (wind is station-only)'));
    R('weather-pouring', '#7DD3FC', 'Wettest day', s.wettest ? cell(fx(s.wettest.value, 2) + ' in', mdy(s.wettest.day)) : na(DASH), a.wettest ? cell(fx(a.wettest.value, 2) + ' in', mdy(a.wettest.day) + cx(a.wettest, function (v) { return fx(v, 2) + ' in'; })) : na(DASH));
    R('weather-sunny-alert', '#f5b335', 'Longest dry spell', s.dry_spell ? cell(s.dry_spell.days + ' day' + (s.dry_spell.days === 1 ? '' : 's'), (s.dry_spell.days > 1 ? range(s.dry_spell.start, s.dry_spell.end) : mdy(s.dry_spell.start)) + (s.dry_spell.going ? MID + 'still going' : '')) : na(DASH), a.dry_spell ? cell(a.dry_spell.days + ' days', range(a.dry_spell.start, a.dry_spell.end)) : na(DASH));
    var ff = s.first_fall_frost ? cell(md(s.first_fall_frost), s.first_fall_frost.slice(0, 4) + (s.started_after_area_frost ? ' (station started after the area’s first frost, ' + md(s.started_after_area_frost) + ')' : '')) : na('not yet recorded');
    R('snowflake', '#93C5FD', 'First fall frost', ff, a.first_fall ? cell(md(a.first_fall.earliest), 'earliest, ' + a.first_fall.earliest.slice(0, 4) + MID + 'average ' + md('2001-' + a.first_fall.average)) : na(DASH));
    R('flower-outline', '#6bbf59', 'Last spring frost', s.last_spring_frost ? cell(md(s.last_spring_frost), s.last_spring_frost.slice(0, 4)) : na('not yet recorded'), a.last_spring ? cell(md(a.last_spring.latest), 'latest, ' + a.last_spring.latest.slice(0, 4) + MID + 'average ' + md('2001-' + a.last_spring.average)) : na(DASH));
    R('thermometer-low', '#5b8fd6', 'Coldest feels-like', s.feels ? cell(deg(s.feels.value), mdy(s.feels.day) + ', ' + clock(s.feels.ts)) : na(DASH), na('not in area history (needs wind + humidity)'));
    h += '</table></div>';
    h += '<div class="q" style="font-size:15px;padding:8px 4px 0">Your station: ' + s.days + ' day' + (s.days === 1 ? '' : 's') + ' with outdoor readings, so its records are only days old. Area: ' + esc(a.station || primName()) + '. Frost = a low of ' + num(D.frost) + DEG + ' or below.</div>';
    setHTML('r-card', h);
  }

  /* ---- tab 4: trends ---- */
  function renderTrends(D) {
    [].forEach.call(document.querySelectorAll('#t-seg button'), function (b) { b.classList.toggle('on', b.getAttribute('data-r') === D.range); });
    var sd = D.station_days, sdTxt = sd + ' day' + (sd === 1 ? '' : 's');
    var label = { '24h': '24h', '7d': '7d', '30d': '30d', 'ytd': 'YTD', '5y': '5y' }[D.range];
    if (D.kind === 'hours') {
      var s0 = parts(D.start), s1 = parts(D.end);
      var a = s0.y + '-' + String(s0.m).padStart(2, '0') + '-' + String(s0.d).padStart(2, '0'), b = s1.y + '-' + String(s1.m).padStart(2, '0') + '-' + String(s1.d).padStart(2, '0');
      setHTML('t-note', label + ' shown: ' + (a === b ? md(a) : range(a, b)) + '. Your station has ' + sdTxt + ' with outdoor readings; 30d, YTD and 5y switch to <span class="tag hi">Area history</span> for the days before ' + md(D.since) + ' (high, low and rain only; no wind).');
      drawHourTemp(D); drawDayRain(D.days.map(function (d) { return { day: d.day, rain: d.rain, source: 'station' }; })); drawHourWind(D);
    } else {
      var areaDays = D.days.filter(function (d) { return d.source === 'area'; }).length;
      setHTML('t-note', label + ' shown: ' + range(D.start, D.end) + '. ' + (areaDays ? 'Days before ' + md(D.since) + ' are <span class="tag hi">Area history</span> (' + esc(D.area_station) + ': high, low and rain only; no wind). ' : '') + 'Your station: ' + sdTxt + ' with outdoor readings.');
      drawDayTemp(D); drawDayRain(D.days); drawDayWind(D);
    }
    var t = D.table, rows = t.filter(function (r) { return parts(r.ts).h % 2 === 0; });
    setHTML('t-tablehead', 'Hourly table' + MID + wmd(D.table_day) + ' <span class="q">(every 2 hours shown' + (t.some(function (r) { return r.kind === 'ha_hourly'; }) ? '; hours imported from Home Assistant are its hourly figures' : '') + ')</span>');
    var h = '<tr><th>Hour</th><th>Obs</th><th>Avg</th><th>High</th><th>Low</th><th>Rain</th><th>Avg wind</th><th>Peak gust</th></tr>';
    if (!rows.length) h += '<tr><td colspan="8" class="k">No station readings that day.</td></tr>';
    rows.forEach(function (r) {
      var p = parts(r.ts);
      h += '<tr><td>' + hourLong(p.h) + '</td><td class="k">' + (r.kind === 'ha_hourly' ? 'hourly' : r.obs) + '</td><td>' + deg(r.avg) + '</td><td>' + deg(r.high) + '</td><td>' + deg(r.low) + '</td><td class="k">' + fx(r.rain, 2) + '</td><td>' + (has(r.wind) ? fx(r.wind, 1) + ' mph' : DASH) + '</td><td>' + (has(r.gust) ? Math.round(r.gust) + ' mph' + (r.gust_dir_name ? ' ' + r.gust_dir_name : '') : DASH) + '</td></tr>';
    });
    setHTML('htab', h);
  }
  function tempRange(vals) { var lo = Math.floor((Math.min.apply(null, vals) - 2) / 10) * 10, hi = Math.ceil((Math.max.apply(null, vals) + 2) / 10) * 10; if (hi - lo < 30) hi = lo + 30; return [lo, hi]; }
  function dayTicks(start, end, X, B, o) { // a label at each local noon, a faint line at each midnight
    var t = start - start % 3600, out = o, lastDay = null, step = (end - start) > 3 * 86400 ? 1 : 0;
    for (; t <= end; t += 3600) { var p = parts(t); if (p.h === 0 && t > start) out += '<line x1="' + X(t).toFixed(1) + '" x2="' + X(t).toFixed(1) + '" y1="16" y2="' + B + '" stroke="rgba(255,255,255,.06)"/>'; if (step && p.h === 12 && lastDay !== p.d) { lastDay = p.d; out += T(X(t), B + 24, MON[p.m - 1] + ' ' + p.d, { a: 'middle' }); } if (!step && p.h % 3 === 0) out += T(X(t), B + 24, hourShort(p.h), { a: 'middle' }); }
    return out;
  }
  function drawHourTemp(D) {
    var pts = D.points.filter(function (p) { return has(p.temp); });
    if (!pts.length) { setHTML('ctemp', '<div class="empty">No temperature readings in this range.</div>'); return; }
    var rg = tempRange(pts.map(function (p) { return p.temp; }));
    mk('ctemp', 260, function (W, Hh) {
      var L = 50, R = W - 20, Tp = 16, B = Hh - 34, o = '';
      var X = function (t) { return sc(t, D.start, D.end, L, R); }, Y = function (v) { return sc(v, rg[0], rg[1], B, Tp); };
      [[-100, 32, 'rgba(91,143,214,.10)'], [32, 50, 'rgba(63,182,168,.08)'], [50, 75, 'rgba(107,191,89,.07)'], [75, 200, 'rgba(227,163,58,.07)']].forEach(function (b) { var a = Math.max(b[0], rg[0]), c = Math.min(b[1], rg[1]); if (c > a) o += '<rect x="' + L + '" y="' + Y(c) + '" width="' + (R - L) + '" height="' + (Y(a) - Y(c)) + '" fill="' + b[2] + '"/>'; });
      for (var v = rg[0] + 10; v < rg[1]; v += 10) o += hline(L, R, Y(v)) + T(L - 8, Y(v) + 5, num(v) + DEG, { a: 'end' });
      o = dayTicks(D.start, D.end, X, B, o);
      for (var i = 1; i < D.points.length; i++) { var a = D.points[i - 1], b = D.points[i]; if (!has(a.temp) || !has(b.temp) || b.ts - a.ts > D.step * 2.5) continue; o += '<line x1="' + X(a.ts).toFixed(1) + '" y1="' + Y(a.temp).toFixed(1) + '" x2="' + X(b.ts).toFixed(1) + '" y2="' + Y(b.temp).toFixed(1) + '" stroke="' + tband((a.temp + b.temp) / 2) + '" stroke-width="3" stroke-linecap="round"/>'; }
      var hi = pts.reduce(function (m, p) { return p.temp > m.temp ? p : m; }), lo = pts.reduce(function (m, p) { return p.temp < m.temp ? p : m; });
      o += T(Math.min(R - 70, Math.max(L + 70, X(hi.ts))), Y(hi.temp) - 8, num(hi.temp) + DEG + ' station high', { c: '#fff', a: 'middle', w: 700 });
      o += T(Math.min(R - 70, Math.max(L + 70, X(lo.ts))), Math.min(B - 4, Y(lo.temp) + 20), num(lo.temp) + DEG + ' station low', { c: '#93C5FD', a: 'middle', w: 700 });
      return o;
    });
  }
  function drawHourWind(D) {
    var pts = D.points.filter(function (p) { return has(p.wind) || has(p.gust); });
    if (!pts.length) { setHTML('cwind', '<div class="empty">No wind readings in this range.</div>'); return; }
    // gusts: the peak in each hour (24h) or every third hour (7d), as in the mockup
    var per = D.range === '24h' ? 3600 : 3 * 3600, gb = {};
    pts.forEach(function (p) { if (!has(p.gust)) return; var k = Math.floor(p.ts / per); if (!gb[k] || p.gust > gb[k].gust) gb[k] = p; });
    var gusts = Object.keys(gb).map(function (k) { return gb[k]; });
    var top = Math.max.apply(null, pts.map(function (p) { return has(p.gust) ? p.gust : p.wind; }).concat([10]));
    var ymax = Math.ceil((top + 2) / 10) * 10;
    mk('cwind', 200, function (W, Hh) {
      var L = 50, R = W - 20, Tp = 28, B = Hh - 34, o = '';
      var X = function (t) { return sc(t, D.start, D.end, L, R); }, Y = function (v) { return sc(v, 0, ymax, B, Tp); };
      for (var v = 0; v <= ymax; v += 10) o += hline(L, R, Y(v)) + T(L - 8, Y(v) + 5, v, { a: 'end' });
      o = dayTicks(D.start, D.end, X, B, o);
      var lp = [], prev = null;
      D.points.forEach(function (p) { if (!has(p.wind)) { lp.push(null); return; } if (prev && p.ts - prev > D.step * 2.5) lp.push(null); lp.push([X(p.ts), Y(p.wind)]); prev = p.ts; });
      o += segs(lp, '#2dd4bf', 2.5);
      gusts.forEach(function (p) { o += '<circle cx="' + X(p.ts).toFixed(1) + '" cy="' + Y(p.gust).toFixed(1) + '" r="2.6" fill="#e8843a"/>'; });
      var g = pts.filter(function (p) { return has(p.gust); }).reduce(function (m, p) { return !m || p.gust > m.gust ? p : m; }, null);
      if (g) { var gx = X(g.ts); o += T(gx > R - 180 ? gx - 10 : gx + 10, Y(g.gust) + 5, Math.round(g.gust) + ' mph' + (g.gust_dir_name ? ' from ' + g.gust_dir_name : ''), { c: '#e8843a', w: 700, a: gx > R - 180 ? 'end' : 'start' }); }
      var x0 = Math.max(L - 30, R - 300), g2 = W < 420 ? 140 : 160;  // legend: inside the chart on a phone
      o += '<line x1="' + x0 + '" x2="' + (x0 + 16) + '" y1="' + (Tp - 14) + '" y2="' + (Tp - 14) + '" stroke="#2dd4bf" stroke-width="3"/>' + T(x0 + 22, Tp - 9, 'avg wind (mph)', { c: '#cfd3d8' }) + '<circle cx="' + (x0 + g2) + '" cy="' + (Tp - 14) + '" r="4" fill="#e8843a"/>' + T(x0 + g2 + 10, Tp - 9, 'gusts (mph)', { c: '#cfd3d8' });
      return o;
    });
  }
  function drawDayRain(days) {
    var vals = days.map(function (d) { return d.rain; }).filter(has);
    var top = Math.max.apply(null, vals.concat([0.05]));
    var ymax = top <= 0.05 ? 0.05 : top <= 0.25 ? 0.25 : top <= 1 ? 1 : Math.ceil(top);
    mk('crain', 130, function (W, Hh) {
      var L = 50, R = W - 20, Tp = 24, B = Hh - 30, o = '', n = days.length;
      var X = function (i) { return sc(i, 0, Math.max(1, n), L, R); }, Y = function (v) { return sc(v, 0, ymax, B, Tp); };
      [0, ymax].forEach(function (v) { o += '<line x1="' + L + '" x2="' + R + '" y1="' + Y(v) + '" y2="' + Y(v) + '" stroke="rgba(255,255,255,.09)"/>' + T(L - 8, Y(v) + 5, v.toFixed(2), { a: 'end' }); });
      var bw = Math.max(1, Math.min(32, (R - L) / Math.max(1, n) * 0.6)), every = Math.ceil(n / 12);
      days.forEach(function (d, k) {
        var x = X(k + .5), c = d.source === 'area' ? 'rgba(216,199,160,.6)' : '#60a5fa';
        if (has(d.rain) && d.rain >= 0.005) { o += '<rect x="' + (x - bw / 2).toFixed(1) + '" y="' + Y(Math.min(ymax, d.rain)).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + (B - Y(Math.min(ymax, d.rain))).toFixed(1) + '" rx="' + (bw > 6 ? 3 : 0) + '" fill="' + c + '"/>'; if (n <= 31 && (R - L) / n >= 36) o += T(x, Y(Math.min(ymax, d.rain)) - 6, fx(d.rain, 2), { c: '#7DD3FC', a: 'middle', w: 700 }); }
        else if (has(d.rain) && n <= 62) o += '<line x1="' + (x - Math.min(12, bw / 2 + 2)) + '" x2="' + (x + Math.min(12, bw / 2 + 2)) + '" y1="' + (B - 1) + '" y2="' + (B - 1) + '" stroke="rgba(255,255,255,.25)" stroke-width="2"/>';
        if (n <= 14 || k % every === 0) o += T(x, B + 22, n > 400 ? MON[dParts(d.day).m - 1] + ' ' + String(dParts(d.day).y).slice(2) : md(d.day), { a: 'middle' });
      });
      if (!vals.length) o += T((L + R) / 2, (Tp + B) / 2, 'no rain readings in this range', { a: 'middle' });
      return o;
    });
  }
  function stationStartX(D, X) { var i = -1; D.days.forEach(function (d, k) { if (i < 0 && d.source === 'station') i = k; }); return i < 0 ? null : X(i); }
  function drawDayTemp(D) {
    var ds = D.days, n = ds.length, vals = [];
    ds.forEach(function (d) { if (has(d.high)) vals.push(d.high); if (has(d.low)) vals.push(d.low); });
    if (!vals.length) { setHTML('ctemp', '<div class="empty">No temperatures in this range.</div>'); return; }
    var rg = tempRange(vals);
    mk('ctemp', 260, function (W, Hh) {
      var L = 50, R = W - 20, Tp = 16, B = Hh - 34, o = '';
      var X = function (i) { return sc(i + .5, 0, n, L, R); }, Y = function (v) { return sc(v, rg[0], rg[1], B, Tp); };
      for (var v = rg[0] + 10; v < rg[1]; v += 10) o += hline(L, R, Y(v)) + T(L - 8, Y(v) + 5, num(v) + DEG, { a: 'end' });
      ['area', 'station'].forEach(function (src) {
        var hiC = src === 'area' ? 'rgba(216,199,160,.75)' : '#e3a33a', loC = src === 'area' ? 'rgba(147,170,200,.7)' : '#5b8fd6', w = src === 'area' ? 1.6 : 2.6;
        o += segs(ds.map(function (d, i) { return d.source === src && has(d.high) ? [X(i), Y(d.high)] : null; }), hiC, w);
        o += segs(ds.map(function (d, i) { return d.source === src && has(d.low) ? [X(i), Y(d.low)] : null; }), loC, w);
      });
      var sx = stationStartX(D, X);
      var narrow = W < 520;  // a phone: the legend takes two rows and the station label goes below it
      if (sx !== null && sx > L + 4) o += '<line x1="' + sx + '" x2="' + sx + '" y1="' + Tp + '" y2="' + B + '" stroke="rgba(134,239,172,.5)" stroke-dasharray="4 4"/>' + T(Math.max(sx - 6, L + 200), Tp + (narrow ? 50 : 32), 'your station starts ' + md(D.since), { c: '#86EFAC', a: 'end', w: 700 });
      var every = Math.ceil(n / 12);
      ds.forEach(function (d, k) { if (k % every === 0) o += T(X(k), B + 24, n > 400 ? MON[dParts(d.day).m - 1] + ' ' + String(dParts(d.day).y).slice(2) : md(d.day), { a: 'middle' }); });
      o += T(L + 8, Tp + 14, 'daily high', { c: '#e3a33a', w: 700 }) + T(L + 100, Tp + 14, 'daily low', { c: '#5b8fd6', w: 700 }) + T(narrow ? L + 8 : L + 186, Tp + (narrow ? 32 : 14), 'faint: area history', { c: '#d8c7a0' });
      return o;
    });
  }
  function drawDayWind(D) {
    var ds = D.days.filter(function (d) { return d.source === 'station' && (has(d.wind) || has(d.gust)); });
    if (ds.length < 2) { setHTML('cwind', '<div class="empty">Wind is station-only: ' + (ds.length ? 'one day' : 'no days') + ' of daily wind so far. Use 24h or 7d for the hourly chart.</div>'); return; }
    var n = D.days.length, idx = {};
    D.days.forEach(function (d, i) { idx[d.day] = i; });
    var ymax = Math.ceil((Math.max.apply(null, ds.map(function (d) { return has(d.gust) ? d.gust : d.wind; })) + 2) / 10) * 10;
    mk('cwind', 200, function (W, Hh) {
      var L = 50, R = W - 20, Tp = W < 420 ? 38 : 28, B = Hh - 34, o = '';  // a phone: the legend sits over the y labels, so the plot starts lower
      var X = function (i) { return sc(i + .5, 0, n, L, R); }, Y = function (v) { return sc(v, 0, ymax, B, Tp); };
      for (var v = 0; v <= ymax; v += 10) o += hline(L, R, Y(v)) + T(L - 8, Y(v) + 5, v, { a: 'end' });
      o += segs(D.days.map(function (d, i) { return d.source === 'station' && has(d.wind) ? [X(i), Y(d.wind)] : null; }), '#2dd4bf', 2.5);
      ds.forEach(function (d) { if (has(d.gust)) o += '<circle cx="' + X(idx[d.day]).toFixed(1) + '" cy="' + Y(d.gust).toFixed(1) + '" r="3.2" fill="#e8843a"/>'; });
      var x0 = Math.max(8, R - 330), g2 = W < 420 ? 162 : 180;
      o += '<line x1="' + x0 + '" x2="' + (x0 + 16) + '" y1="14" y2="14" stroke="#2dd4bf" stroke-width="3"/>' + T(x0 + 22, 19, 'day avg wind (mph)', { c: '#cfd3d8' }) + '<circle cx="' + (x0 + g2) + '" cy="14" r="4" fill="#e8843a"/>' + T(x0 + g2 + 10, 19, 'peak gust (mph)', { c: '#cfd3d8' });
      return o;
    });
  }

  /* ---- tab 5: calendar ---- */
  function renderCalendar(D) {
    var mode = state.calMode;
    [].forEach.call(document.querySelectorAll('#cal-seg button'), function (b) { b.classList.toggle('on', b.getAttribute('data-m') === mode); });
    setHTML('cal-title', mode === 'high' ? 'CALENDAR' + MID + 'DAILY HIGH' : 'CALENDAR' + MID + 'DAILY RAIN');
    if (!D.years.length) { setHTML('ccal', noArea()); setHTML('ckey', ''); return; }
    var col = function (v) { return mode === 'high' ? (has(v) ? heat(v) : null) : rainColor(v); };
    var ny = D.years.length, rh = 16;
    mk('ccal', ny * rh + 64, function (W) {
      var L = 118, R = W - 8, Tp = 26, o = '', cw = (R - L) / 366;
      var mdays = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
      mdays.forEach(function (d, i) { o += T(L + d * cw + 2, Tp - 8, MON[i]); });
      D.years.forEach(function (y, k) {
        var yy = Tp + k * rh, arr = y[mode] || [];
        o += T(L - 10, yy + 12.5, y.year, { a: 'end', c: 'rgba(255,255,255,.55)' });
        for (var d = 0; d < arr.length; d++) { var c = col(arr[d]); if (c) o += '<rect x="' + (L + d * cw).toFixed(2) + '" y="' + yy + '" width="' + (cw + .4).toFixed(2) + '" height="' + (rh - 2) + '" fill="' + c + '" opacity=".62"/>'; }
      });
      var sy = Tp + ny * rh + 10, st = D.station, arr = st[mode], first = -1;
      o += '<rect x="' + (L - 2) + '" y="' + (sy - 3) + '" width="' + (R - L + 4) + '" height="' + (rh + 6) + '" rx="4" fill="none" stroke="rgba(134,239,172,.5)"/>';
      o += T(L - 10, sy + 13, st.year, { a: 'end', c: '#86EFAC', w: 800 });
      for (var d = 0; d < arr.length; d++) { var c = col(arr[d]); if (c) { if (first < 0) first = d; o += '<rect x="' + (L + d * cw).toFixed(2) + '" y="' + sy + '" width="' + (cw + .4).toFixed(2) + '" height="' + rh + '" fill="' + c + '"/>'; } }
      var sp = dParts(st.since), sdoy = Math.round((Date.UTC(sp.y, sp.m - 1, sp.d) - Date.UTC(sp.y, 0, 1)) / 86400000);
      o += T(L + Math.max(sdoy - 8, 240) * cw, sy + 13, 'your station starts ' + md(st.since) + (first < 0 ? ' (no days with readings yet)' : ''), { a: 'end', c: '#86EFAC', w: 700 });
      return o;
    });
    var kbox = $('ckey'), knarrow = !!kbox && kbox.clientWidth < 700;  // a phone: the note goes on two rows under the key
    mk('ckey', knarrow ? 88 : 44, function (W, Hh) {
      var o = '', w = knarrow ? W - 110 - 24 : Math.min(360, W - 330), x0 = knarrow ? 110 : Math.max(110, W / 2 - 260);
      if (knarrow) Hh = 44;
      o += T(x0 - 12, 24, mode === 'high' ? 'daily high' : 'daily rain', { a: 'end', c: '#cfd3d8' });
      for (var i = 0; i < w; i++) o += '<rect x="' + (x0 + i) + '" y="10" width="1.2" height="16" fill="' + (mode === 'high' ? heat(10 + i / w * 95) : rainColor(0.01 + i / w * 3)) + '"/>';
      var ticks = mode === 'high' ? [[10, '10' + DEG], [32, '32' + DEG], [50, '50' + DEG], [70, '70' + DEG], [90, '90' + DEG], [105, '105' + DEG]] : [[0.01, '0.01"'], [1, '1"'], [2, '2"'], [3, '3"+']];
      ticks.forEach(function (p) { var x = mode === 'high' ? x0 + (p[0] - 10) / 95 * w : x0 + (p[0] - 0.01) / 3 * w; o += T(x, Hh - 2, p[1], { a: 'middle' }); });
      if (knarrow) o += T(8, 66, 'faint rows: area history', { c: '#d8c7a0' }) + T(8, 86, '(' + esc(D.area_station) + ')', { c: '#d8c7a0' });
      else o += T(x0 + w + 20, 24, 'faint rows: area history (' + esc(D.area_station) + ')', { c: '#d8c7a0' });
      return o;
    });
  }

  /* ---- tab 6: rain by year ---- */
  function renderRain(D) {
    if (!D.years.length) { setHTML('ccum', noArea()); setHTML('ccum-cap', ''); return; }
    var top = Math.max.apply(null, D.years.map(function (y) { return y.total; }).concat(D.normal.length ? [D.normal[D.normal.length - 1]] : []));
    var ymax = Math.ceil(top / 20) * 20;
    var cur = D.years.filter(function (y) { return y.year === D.this_year; })[0];
    var box = $('ccum'), narrow = !!box && box.clientWidth < 600;  // a phone: the line labels go under the chart
    mk('ccum', narrow ? 430 + 4 * 22 + 14 : 430, function (W, Hh) {
      var L = 46, R = narrow ? W - 14 : W - 210, Tp = 16, B = 430 - 34, o = '';
      var X = function (d) { return sc(d, 0, 365, L, R); }, Y = function (v) { return sc(v, 0, ymax, B, Tp); };
      for (var v = 0; v <= ymax; v += 20) o += hline(L, R, Y(v)) + T(L - 8, Y(v) + 5, v + '"', { a: 'end' });
      MON.forEach(function (m, i) { o += T(X(i * 30.4 + 15), B + 24, m, { a: 'middle' }); });
      var ends = [];
      function pl(y) { return y.cum.map(function (c, i) { return [X(i), Y(c)]; }); }
      D.years.forEach(function (y) { if (y.year === D.this_year || y.year === D.wettest || y.year === D.driest) return; if (y.cum.length > 1) o += line(pl(y), 'rgba(255,255,255,.13)', 1.2); });
      D.years.forEach(function (y) {
        if (y.year === D.wettest) { o += line(pl(y), 'rgba(125,211,252,.75)', 2); ends.push([Y(y.total), y.year + ' wettest' + MID + fx(y.total, 1) + '"', '#7DD3FC', 400]); }
        if (y.year === D.driest) { o += line(pl(y), 'rgba(227,163,58,.8)', 2); ends.push([Y(y.total), y.year + ' driest' + MID + fx(y.total, 1) + '"', '#e3a33a', 400]); }
      });
      if (D.normal.length) { o += line(D.normal.map(function (c, i) { return [X(i), Y(c)]; }), 'rgba(255,255,255,.8)', 2, '7 6'); ends.push([Y(D.normal[D.normal.length - 1]), 'normal' + MID + fx(D.normal[D.normal.length - 1], 1) + '"', 'rgba(255,255,255,.85)', 400]); }
      if (cur && cur.cum.length) { var lp = pl(cur), e = lp[lp.length - 1]; o += line(lp, '#60a5fa', 4) + '<circle cx="' + e[0] + '" cy="' + e[1] + '" r="5" fill="#60a5fa"/>'; ends.push([e[1], cur.year + ' so far' + MID + fx(cur.total, 1) + '"', '#93C5FD', 800]); }
      ends.sort(function (a, b) { return a[0] - b[0]; });
      if (narrow) ends.forEach(function (e, i) { o += T(L, 430 + 14 + i * 22, e[1], { c: e[2], w: e[3] }); });
      else {
        for (var i = 1; i < ends.length; i++) if (ends[i][0] - ends[i - 1][0] < 22) ends[i][0] = ends[i - 1][0] + 22;
        ends.forEach(function (e) { o += T(R + 10, e[0] + 5, e[1], { c: e[2], w: e[3] }); });
      }
      return o;
    });
    var cap = 'each faint line is one year since ' + D.years[0].year + '; this year (area gauge, ' + esc(D.area_station) + (D.last_area_day ? ', to ' + md(D.last_area_day) : '') + ') is bold; normal ' + D.normals[0] + NDASH + D.normals[1];
    var skipped = D.years.filter(function (y) { return !y.complete && y.year !== D.this_year; }).length;
    if (skipped) cap += MID + skipped + ' year' + (skipped === 1 ? '' : 's') + ' with more than 5% of days missing not ranked';
    if (D.station.days) cap += '. Your station: ' + fx(D.station.rain, 2) + ' in since ' + md(D.station.since) + ' (' + D.station.days + ' day' + (D.station.days === 1 ? '' : 's') + ')';
    setHTML('ccum-cap', cap);
  }

  /* ---- tab 7: normals ---- */
  function renderNormals(D) {
    var ms = D.months;
    if (!ms.length) { setHTML('cnorm', noArea()); setHTML('n-rows', ''); setHTML('s-card', ''); return; }
    var maxRain = Math.max.apply(null, ms.map(function (m) { return m.rain || 0; }));
    var rtop = Math.max(5, Math.ceil(maxRain / 5) * 5) * 2; // bars use the lower half of the chart
    mk('cnorm', 300, function (W, Hh) {
      var nar = W < 520, L = 44, R = W - 44, Tp = nar ? 34 : 16, B = Hh - 34, o = '';  // a phone: the bars note gets its own row on top
      var X = function (i) { return sc(i, 0, 12, L, R); }, Y = function (v) { return sc(v, 20, 100, B, Tp); }, Yp = function (v) { return sc(v, 0, rtop, B, Tp); };
      [20, 40, 60, 80, 100].forEach(function (v) { o += hline(L, R, Y(v)) + T(L - 8, Y(v) + 5, v + DEG, { a: 'end' }); });
      [0, rtop / 2].forEach(function (v) { o += T(R + 8, Yp(v) + 5, v + '"', { c: '#7DD3FC' }); });
      ms.forEach(function (m, i) { if (!has(m.rain)) return; var x = X(i + .5); o += '<rect x="' + (x - 11) + '" y="' + Yp(m.rain) + '" width="22" height="' + (B - Yp(m.rain)) + '" rx="3" fill="rgba(96,165,250,.45)"/>'; });
      var hp = ms.map(function (m, i) { return [X(i + .5), Y(m.high)]; }), lp = ms.map(function (m, i) { return [X(i + .5), Y(m.low)]; });
      o += '<polygon fill="rgba(255,255,255,.09)" points="' + hp.concat(lp.slice().reverse()).map(function (p) { return p[0].toFixed(1) + ',' + p[1].toFixed(1); }).join(' ') + '"/>';
      o += line(hp, '#e3a33a', 3) + line(lp, '#5b8fd6', 3);
      var hm = ms.reduce(function (a, m, i) { return m.high > ms[a].high ? i : a; }, 0), lm = ms.reduce(function (a, m, i) { return m.low > ms[a].low ? i : a; }, 0);
      o += T(X(hm + .5), Y(ms[hm].high) - 10, 'normal high ' + num(ms[hm].high) + DEG, { c: '#e3a33a', a: 'middle', w: 700 }) + T(X(lm + .5), Y(ms[lm].low) + 26, 'normal low ' + num(ms[lm].low) + DEG, { c: '#93C5FD', w: 700, a: 'middle' });
      var tx = X((D.today_doy - 1) / 365 * 12);
      o += '<line x1="' + tx + '" x2="' + tx + '" y1="' + Tp + '" y2="' + B + '" stroke="#fff" stroke-dasharray="3 3" opacity=".6"/>';
      ['J', 'F', 'M', 'A', 'M', 'J', 'J', 'A', 'S', 'O', 'N', 'D'].forEach(function (m, i) { o += T(X(i + .5), B + 22, m, { a: 'middle' }); });
      o += T(L + 4, nar ? 16 : Tp + 12, 'bars: avg rain per month', { c: '#7DD3FC' });
      return o;
    });
    setHTML('cnorm-cap', esc(D.area_station) + MID + 'normals ' + D.normals[0] + NDASH + D.normals[1] + MID + 'dashed line: today');
    var ms_ = $('n-month'), ds_ = $('n-day');
    if (!ms_.options.length) MONTHS.forEach(function (m, i) { var o = document.createElement('option'); o.value = i + 1; o.textContent = m; ms_.appendChild(o); });
    ms_.value = D.month;
    var dim = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][D.month - 1];
    if (ds_.options.length !== dim) { ds_.innerHTML = ''; for (var d = 1; d <= dim; d++) { var o = document.createElement('option'); o.value = d; o.textContent = d; ds_.appendChild(o); } }
    ds_.value = D.day;
    var x = D.detail, r = '';
    r += row('', '', 'Normal high', '<b>' + deg(x.normal_high) + '</b>', true);
    r += row('', '', 'Normal low', '<b>' + deg(x.normal_low) + '</b>');
    r += row('', '', 'Avg rain', '<b>' + (has(x.rain) ? fx(x.rain, 2) + ' in' : DASH) + '</b>' + (has(x.rain_share) && x.rain_share > 0 ? ' <span class="q">' + MID + 'rain on 1 day in ' + Math.max(1, Math.round(1 / x.rain_share)) + '</span>' : ''));
    r += row('', '', 'Record high', x.record_high ? '<b>' + deg(x.record_high.value) + '</b> <span class="q">' + mdy(x.record_high.day) + '</span>' : '<b>' + DASH + '</b>');
    r += row('', '', 'Record low', x.record_low ? '<b>' + deg(x.record_low.value) + '</b> <span class="q">' + mdy(x.record_low.day) + '</span>' : '<b>' + DASH + '</b>');
    r += '<div class="q" style="font-size:15px;padding:8px 4px 0">Your station has ' + D.station_days + ' day' + (D.station_days === 1 ? '' : 's') + ' of readings; its own normals need years, so these are the area’s.</div>';
    setHTML('n-rows', r);
    renderSeasons(D.seasons);
  }
  function cmp(label, v, max, color, shown) { var w = max > 0 && has(v) ? Math.min(100, v / max * 100) : 0; return '<div class="cmp"><span class="l">' + label + '</span><span class="bw"><i style="width:' + w.toFixed(0) + '%;background:' + color + '"></i></span><span class="n">' + (has(shown) ? shown : DASH) + '</span></div>'; }
  function renderSeasons(S) {
    var su = md(S.station_start), au = S.area_until ? md(S.area_until) : null;
    var h = '<div class="ctitle"><span class="t">SEASONS SO FAR</span>' + (au ? '<span class="tag hi">Area history until ' + esc(au) + '</span>' : '') + '<span class="tag st">Your station from ' + esc(su) + '</span></div><div class="g3">';
    var f = S.frost, fmax = Math.max(f.total, f.normal || 0);
    h += '<div class="stat"><div class="lab2"><span class="mdi mdi-snowflake" style="color:#93C5FD"></span> Frost nights this season (' + num(S.frost_f) + DEG + ' or below)</div><div class="num">' + f.total + ' <small>since ' + md(S.season_start) + '</small></div>';
    h += cmp('this season', f.total, fmax, '#93C5FD', f.total) + cmp('normal by now', f.normal, fmax, 'rgba(255,255,255,.35)', f.normal);
    h += '<div class="split">' + (au ? f.area + ' from area history (' + md(S.season_start) + NDASH + au + (f.area_days ? ', ' + f.area_days + ' days with a low' : '') + ') + ' : '') + f.station + ' from your station</div></div>';
    var c = S.chill;
    h += '<div class="stat"><div class="lab2"><span class="mdi mdi-thermometer-low" style="color:#5b8fd6"></span> Chill hours (32' + NDASH + '45' + DEG + ')</div><div class="num">' + (has(c.station) ? Math.round(c.station).toLocaleString('en-US') : DASH) + ' <small>since ' + su + '</small></div>';
    h += cmp('your station', c.station, c.station || 1, '#5b8fd6', has(c.station) ? Math.round(c.station) : null) + cmp('normal by now', null, 1, 'rgba(255,255,255,.35)', null);
    h += '<div class="split">only your station counts hours; area history has daily highs and lows only, so there is no normal and nothing before ' + su + '</div></div>';
    var g = S.gdd, gmax = Math.max(g.total, g.normal || 0);
    h += '<div class="stat"><div class="lab2"><span class="mdi mdi-sprout" style="color:#6bbf59"></span> Growing degree days (base 50' + DEG + ')</div><div class="num">' + g.total.toLocaleString('en-US') + ' <small>in ' + g.year + '</small></div>';
    h += cmp(String(g.year), g.total, gmax, '#6bbf59', g.total.toLocaleString('en-US')) + cmp('normal', g.normal, gmax, 'rgba(255,255,255,.35)', has(g.normal) ? Math.round(g.normal).toLocaleString('en-US') : null);
    h += '<div class="split">' + (au ? g.area.toLocaleString('en-US') + ' from area history (Jan 1' + NDASH + au + ') + ' : '') + g.station.toLocaleString('en-US') + ' from your station</div></div>';
    h += '</div>';
    setHTML('s-card', h);
  }

  /* ---- tab 8: station ---- */
  var lastStation = null;
  function batteryCell(s) {
    if (s.mains) return '<span class="q">mains</span>';
    var parts_ = s.volts.filter(function (v) { return has(v.now); }).map(function (v) { return (v.name === 'wh90_cap_voltage' ? 'cap ' : '') + fx(v.now, 2) + ' V'; });
    var code = s.code;
    var word = '';
    if (has(code) && code !== '') {
      var c = +code;
      if (s.name.indexOf('Channel') === 0) word = c === 0 ? 'good' : 'low';
      else word = c >= 2 ? 'level ' + c + ' of 5' : 'low (' + c + ' of 5)';
    }
    var low = word.indexOf('low') === 0;
    var txt = parts_.concat(word ? [word] : []).map(function (x) { return '<span class="nw">' + x + '</span>'; }).join(MID) || DASH;  // wraps between parts on a phone
    return '<span class="' + (low ? 'warn' : 'ok') + '">' + txt + '</span>';
  }
  function renderStation(D) {
    lastStation = D;
    var h = '<div class="ctitle"><span class="t">SENSORS</span><span class="tag st">Your station</span></div>';
    h += '<div class="tscroll"><table class="sens"><tr><th>Sensor</th><th>Heard</th><th>Battery</th></tr>';
    D.sensors.forEach(function (s) { h += '<tr><td style="white-space:normal">' + esc(s.name) + '</td><td data-ago="' + (s.heard || '') + '">' + ago(s.heard) + '</td><td>' + batteryCell(s) + '</td></tr>'; });
    h += '</table></div>';
    var vs = [];
    D.sensors.forEach(function (s) { s.volts.forEach(function (v) { if (v.count) vs.push(({ wh90_cap_voltage: 'WS90 capacitor ', wh90_voltage: 'WS90 battery ', wn38_voltage: 'WN38 ', bucket_voltage: 'WH40 ' }[v.name] || '') + fx(v.min, 2) + (v.max !== v.min ? NDASH + fx(v.max, 2) : '') + ' V'); }); });
    if (vs.length) h += '<div class="q" style="font-size:15px;padding:8px 4px 0">Voltages stored, last 7 days: ' + vs.join(MID) + '</div>';
    h += '<div style="font-size:15px;color:#cfd3d8;padding:14px 4px 6px">Outdoor readings complete, last ' + D.days.length + ' day' + (D.days.length === 1 ? '' : 's') + '</div><div id="comp" class="chartbox"></div>';
    var g = D.gaps;
    var gt = !g.length ? 'no gaps of 10 minutes or more' : (D.gap_count === 1 ? 'one gap: ' : D.gap_count + ' gaps' + (D.gap_count > g.length ? ', latest ' + g.length : '') + ': ') + g.map(function (x) { var a = parts(x.start); var s = MON[a.m - 1] + ' ' + a.d + ', ' + clock(x.start); return x.end ? s + NDASH + clock(x.end) + ' (' + x.minutes + ' min)' : s + ' to now (' + x.minutes + ' min, no readings)'; }).join('; ');
    h += '<div class="q" style="font-size:15px;padding:6px 4px 0">' + gt + '</div>';
    var rj = D.rejected;
    h += '<div style="font-size:15px;color:#cfd3d8;padding:14px 4px 6px">Rejected readings, last 7 days</div>';
    if (!rj.length) h += '<div class="q" style="font-size:15px;padding:0 4px">none of ' + D.readings_week.toLocaleString('en-US') + ' readings checked</div>';
    else { h += '<table><tr><th>Value</th><th>Check</th><th>Count</th></tr>'; rj.forEach(function (r) { h += '<tr><td>' + esc(r.value) + '</td><td>' + esc(r.kind) + '</td><td>' + r.count + '</td></tr>'; }); h += '</table><div class="q" style="font-size:15px;padding:4px">of ' + D.readings_week.toLocaleString('en-US') + ' readings checked; a rejected value is kept with its reason and left out of averages and records</div>'; }
    setHTML('st-sensors', h);
    mk('comp', Math.max(30, D.days.length * 27 + 8), function (W) {
      var o = '', L = 70, R = W - 74;
      D.days.forEach(function (p, i) { var y = 8 + i * 27, pc = p.complete * 100, c = pc < 99 ? '#e3c84a' : '#6bbf59'; o += T(L - 10, y + 12, md(p.day), { a: 'end' }) + '<rect x="' + L + '" y="' + y + '" width="' + (R - L) + '" height="14" rx="7" fill="rgba(255,255,255,.08)"/><rect x="' + L + '" y="' + y + '" width="' + ((R - L) * p.complete).toFixed(1) + '" height="14" rx="7" fill="' + c + '"/>' + T(R + 8, y + 12, (pc >= 99.95 ? '100' : pc.toFixed(1)) + '%' + (p.partial_day ? '*' : ''), { c: pc < 99 ? '#e3c84a' : '#cfd3d8' }); });
      return o;
    });
    var s = '<div class="ctitle"><span class="t">FORECAST SCORECARD' + MID + 'LAST 7 NIGHTS</span></div>';
    s += '<table class="sc"><tr><th>Morning</th><th>Actual low</th><th>Yard said</th><th>Area said</th></tr>';
    function diff(p, a) { if (!has(p) || !has(a)) return ''; var d = Math.round(p - a); return ' <span class="' + (Math.abs(d) <= 2 ? 'ok' : 'warn') + '">' + (d > 0 ? '+' + d : d < 0 ? MINUS + Math.abs(d) : '0') + '</span>'; }
    if (!D.scores.length) s += '<tr><td colspan="4" class="k" style="white-space:normal">No nights scored yet. A night is scored the morning after, once the station has covered it.</td></tr>';
    D.scores.forEach(function (r) { s += '<tr><td>' + md(r.morning) + '</td><td>' + deg(r.actual) + '</td><td>' + deg(r.yard) + diff(r.yard, r.actual) + '</td><td>' + deg(r.area) + diff(r.area, r.actual) + '</td></tr>'; });
    s += '</table>';
    s += '<div class="row" style="margin-top:6px;border-top:1px solid rgba(255,255,255,.14)"><span class="k">Average miss</span><span class="v"><span class="tag yd">Yard</span> <b>' + (has(D.yard_miss) ? fx(D.yard_miss, 1) + DEG : DASH) + '</b> &nbsp; <span class="tag ar">Area</span> <b>' + (has(D.area_miss) ? fx(D.area_miss, 1) + DEG : DASH) + '</b></span></div>';
    s += '<div class="q" style="font-size:15px;padding:4px">' + (D.scored < 14 ? 'Only ' + D.scored + ' night' + (D.scored === 1 ? '' : 's') + ' so far ' + '—' + ' too few to trust yet.' : D.scored + ' nights scored.') + '</div>';
    setHTML('st-score', s);
    var a = D.area, p = a.primary, c = a.crosscheck;
    var w = '<div class="ctitle"><span class="t">WHERE THE DATA COMES FROM</span></div>';
    w += row('', '', '<span class="tag st">Your station</span>', 'backyard station, every minute, since ' + esc(mdy(D.since)) + (H.station.first_day && H.station.first_day > D.since ? ' (outdoor readings from ' + md(H.station.first_day) + ')' : ''), true);
    w += row('', '', '<span class="tag hi">Area history</span>', p.rows ? 'daily high, low, rain and snowfall ' + p.first.slice(0, 4) + NDASH + p.last.slice(0, 4) + ' from ' + esc(p.name) + ' (' + p.id + '), NOAA public daily climate records; ' + p.rows.toLocaleString('en-US') + ' days, ' + p.missing_days + ' days missing, latest ' + md(p.last) : 'not set up or not loaded yet');
    if (c.rows) w += row('', '', '<span class="tag hi">Cross-check</span>', esc(c.name) + ' (' + c.id + '): ' + c.rows.toLocaleString('en-US') + ' days, ' + c.missing_days + ' missing' + (a.pair_days ? '; on ' + a.pair_days.toLocaleString('en-US') + ' shared days ' + esc(p.name.split(' ')[0]) + '’s highs average ' + signed(a.high_diff) + ' and lows ' + signed(a.low_diff) + ' against it' : ''));
    w += row('', '', '<span class="tag ar">Area</span>', 'forecast and warnings: National Weather Service; air quality: Open-Meteo; pollen: Kleenex; radar: Windy');
    w += row('', '', '<span class="tag yd">Your yard</span>', D.yard_learned ? 'area forecast corrected by how your yard has differed from it' : 'night low: the area forecast as it is, until enough scored nights show how your yard differs from it; yard wind: from your station');
    w += '<div class="q" style="font-size:15px;padding:8px 4px 0">Wind, gust, humidity, UV and feels-like exist only from your station.</div>';
    setHTML('st-sources', w);
  }
  function signed(v) { if (!has(v)) return DASH; var r = Math.round(v * 10) / 10; return (r > 0 ? '+' : r < 0 ? MINUS : '') + Math.abs(r).toFixed(1) + DEG; }

  /* ---- loading and tabs ---- */
  var TABS = ['today', 'day', 'records', 'trends', 'calendar', 'rain', 'normals', 'station'];
  function url(tab) {
    if (tab === 'today') return '/api/v1/past/context';
    if (tab === 'day') return '/api/v1/past/day' + (state.day ? '?date=' + state.day : '');
    if (tab === 'records') return '/api/v1/past/records';
    if (tab === 'trends') return '/api/v1/past/trends?range=' + state.range;
    if (tab === 'calendar') return '/api/v1/past/calendar';
    if (tab === 'rain') return '/api/v1/past/rain-years';
    if (tab === 'normals') return '/api/v1/past/normals' + (state.month ? '?month=' + state.month + '&day=' + state.mday : '');
    return '/api/v1/past/station';
  }
  var RENDER = { today: renderToday, day: renderDay, records: renderRecords, trends: renderTrends, calendar: renderCalendar, rain: renderRain, normals: renderNormals, station: renderStation };
  function show(tab, fresh) {
    state.tab = tab;
    [].forEach.call(document.querySelectorAll('.tab'), function (a) { a.classList.toggle('on', a.getAttribute('data-tab') === tab); });
    [].forEach.call(document.querySelectorAll('section[data-v]'), function (s) { s.classList.toggle('on', s.getAttribute('data-v') === tab); });
    var on = document.querySelector('.tab.on');
    if (on && on.scrollIntoView && document.querySelector('.tabs').scrollWidth > window.innerWidth) on.scrollIntoView({ block: 'nearest', inline: 'center' });
    var u = url(tab);
    if (!fresh && cache[u]) { RENDER[tab](cache[u]); return Promise.resolve(); }
    return get(u).then(function (D) { cache[u] = D; if (state.tab === tab) RENDER[tab](D); }).catch(function (e) {
      var sec = document.querySelector('section[data-v="' + tab + '"] .card');
      if (sec) sec.insertAdjacentHTML('afterbegin', '<div class="empty warn">Could not load this view (' + esc(e.message) + ').</div>');
    });
  }
  function fromHash() { var t = (location.hash || '#today').slice(1); return TABS.indexOf(t) >= 0 ? t : 'today'; }

  $('d-prev').addEventListener('click', function () { state.day = addDays(state.day || H.today, -1); show('day'); });
  $('d-next').addEventListener('click', function () { state.day = addDays(state.day || H.today, 1); show('day'); });
  $('d-input').addEventListener('change', function (e) { if (e.target.value) { state.day = e.target.value; show('day'); } });
  $('d-input').addEventListener('click', function (e) { if (e.target.showPicker) { try { e.target.showPicker(); } catch (x) { /* older browsers open it themselves */ } } });
  $('t-seg').addEventListener('click', function (e) { var r = e.target.getAttribute('data-r'); if (r) { state.range = r; show('trends'); } });
  $('cal-seg').addEventListener('click', function (e) { var m = e.target.getAttribute('data-m'); if (m) { state.calMode = m; show('calendar'); } });
  $('n-month').addEventListener('change', function (e) { state.month = +e.target.value; var dim = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][state.month - 1]; state.mday = Math.min(+$('n-day').value || 1, dim); show('normals'); });
  $('n-day').addEventListener('change', function (e) { state.month = +$('n-month').value; state.mday = +e.target.value; show('normals'); });
  window.addEventListener('hashchange', function () { show(fromHash()); });
  var rz = null;
  window.addEventListener('resize', function () { clearTimeout(rz); rz = setTimeout(function () { show(state.tab); }, 150); });
  setInterval(function () { [].forEach.call(document.querySelectorAll('[data-ago]'), function (e) { var t = +e.getAttribute('data-ago'); if (t) e.textContent = ago(t); }); }, 5000);
  setInterval(function () { if (state.tab === 'station' || state.tab === 'today') show(state.tab, true); }, 60000);

  get('/api/v1/past/header').then(function (h) {
    H = h; TZ = h.tz || TZ; renderHeader();
    state.day = addDays(h.today, -1);
    show(fromHash());
  }).catch(function (e) { setHTML('h-count', 'Could not load (' + esc(e.message) + ')'); });
})();
