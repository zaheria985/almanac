/* Almanac weather page: draws /api/v1/page and /api/v1/page/chart into the page.
   Refreshes about once a minute without reloading. No outside scripts. */
(function () {
  'use strict';
  var DEG = '°', DASH = '—', MID = ' · ';
  var TZ = 'UTC';  // replaced by the server's zone (page.tz) before anything is shown
  // fail: null, 'down' (no good answer to the last request) or 'signin' (a sign-in in front of the app said 401)
  var state = { page: null, fetchedAt: 0, askedAt: 0, asks: 0, fail: null, range: '24h', chart: null, strikes: null };
  var LIMIT_MS = 20000;  // a request without an answer by then has failed
  var OLD_MS = 150000;   // two refreshes missed: the page is old even if no request failed (device asleep)

  function $(id) { return document.getElementById(id); }
  function has(v) { return v !== null && v !== undefined && !(typeof v === 'number' && isNaN(v)); }
  function esc(s) { return String(s).replace(/[&<>"']/g, function (c) { return '&#' + c.charCodeAt(0) + ';'; }); }
  function fx(v, d) { return has(v) ? Number(v).toFixed(d) : DASH; }
  function deg(v) { return has(v) ? Math.round(v) + DEG : DASH; }
  function tb(t) { return t <= 32 ? '#5b8fd6' : t <= 50 ? '#3fb6a8' : t <= 75 ? '#6bbf59' : t <= 90 ? '#e3a33a' : '#d6453d'; }
  function parts(ts, opts) {
    var o = { timeZone: TZ }; for (var k in opts) o[k] = opts[k];
    return new Intl.DateTimeFormat('en-US', o).formatToParts(new Date(ts * 1000))
      .reduce(function (a, p) { a[p.type] = p.value; return a; }, {});
  }
  function clock(ts) { var p = parts(ts, { hour: 'numeric', minute: '2-digit' }); return p.hour + ':' + p.minute + ' ' + p.dayPeriod; }
  function clockBig(ts) { var p = parts(ts, { hour: 'numeric', minute: '2-digit' }); return p.hour + ':' + p.minute + ' <small>' + p.dayPeriod + '</small>'; }
  function shortHour(ts) { var p = parts(ts, { hour: 'numeric' }); return p.hour + (p.dayPeriod === 'AM' ? 'a' : 'p'); }
  function weekday(ts) { return parts(ts, { weekday: 'short' }).weekday; }
  function monthDay(ts) { var p = parts(ts, { month: 'short', day: 'numeric' }); return p.month + ' ' + p.day; }
  function monthName(ts) { return parts(ts, { month: 'short' }).month; }
  function dayTs(iso) { return Date.parse(iso + 'T12:00:00Z') / 1000; }
  function dayLabel(iso) { var d = new Date(iso + 'T12:00:00Z'); return d.toLocaleString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' }); }
  function setHTML(id, html) { var e = $(id); if (e) e.innerHTML = html; }

  /* ---- current conditions band ---- */
  function lowHighBar(t, lo, hi) {
    if (!has(lo) || !has(hi)) { return '<div style="font-size:15px;color:#9aa0a6;text-align:center;padding:12px 0">low and high today: ' + DASH + '</div>'; }
    var a = lo, z = hi; if (z - a < 2) { a -= 1; z += 1; }
    function pc(x) { return Math.max(0, Math.min(100, (x - a) / (z - a) * 100)); }
    var segs = '';
    [[-999, 32, '#5b8fd6'], [32, 50, '#3fb6a8'], [50, 75, '#6bbf59'], [75, 90, '#e3a33a'], [90, 999, '#d6453d']].forEach(function (s) {
      var s0 = Math.max(a, s[0]), s1 = Math.min(z, s[1]);
      if (s1 > s0) segs += '<div style="position:absolute;top:0;bottom:0;left:' + pc(s0).toFixed(2) + '%;width:' + (pc(s1) - pc(s0)).toFixed(2) + '%;background:' + s[2] + '"></div>';
    });
    var mark = has(t) ? '<div style="position:absolute;top:2px;left:calc(' + pc(t).toFixed(2) + '% - 13px);width:18px;height:18px;border:4px solid #e8e8e8;border-radius:50%;background:#1f1f1f"></div>' : '';
    var frz = '', flab = '';
    if (a < 32 && z > 32) {
      var p = pc(32);
      frz = '<div style="position:absolute;top:0;height:30px;left:calc(' + p.toFixed(2) + '% - 1px);border-left:2px dashed #e8e8e8"></div>';
      flab = '<span style="position:absolute;top:0;left:' + p.toFixed(2) + '%;transform:translateX(-10%);font-size:15px;color:#b9d2f5;white-space:nowrap">32 freezing</span>';
    }
    function num(v, al) { return '<div style="font-size:26px;font-weight:700;line-height:1;color:' + tb(v) + ';text-align:' + al + '">' + Math.round(v) + DEG + '</div>'; }
    function cap(s) { return '<div style="font-size:15px;color:#9aa0a6;text-align:center;line-height:1.2">' + s + '</div>'; }
    return '<div style="display:grid;grid-template-columns:auto 1fr auto;column-gap:12px;row-gap:4px;align-items:center;width:100%">' + num(lo, 'left') +
      '<div style="position:relative;height:30px"><div style="position:absolute;left:0;right:0;top:8px;height:14px;border-radius:7px;overflow:hidden;background:#333">' + segs + '</div>' + frz + mark + '</div>' +
      num(hi, 'right') + cap('low today') + '<div style="position:relative;height:18px">' + flab + '</div>' + cap('high') + '</div>';
  }

  function arrowIcon(dirFrom, cls, size) {
    return '<span class="mdi mdi-navigation ' + cls + '" style="display:inline-block;transform:rotate(' + ((dirFrom + 180) % 360) + 'deg);font-size:' + size + 'px"></span>';
  }

  function renderBand(P) {
    var c = P.current;
    setHTML('h-temp', (has(c.temp) ? Number(c.temp).toFixed(1) : DASH) + '<span>' + DEG + 'F</span>');
    $('h-temp').parentNode.style.color = has(c.temp) ? tb(c.temp) : '#9aa0a6';
    setHTML('h-place', P.place ? esc(P.place) + MID : '');
    var at = P.stale.why === 'outdoor' || P.stale.why === 'temperature' ? P.stale.last_ok_ts : P.reading_ts;
    setHTML('h-time', at ? clock(at) : DASH);
    setHTML('tbar', lowHighBar(c.temp, c.today_low, c.today_high));
    setHTML('t-feels', deg(c.feels_like));
    setHTML('t-dew', deg(c.dewpoint));
    setHTML('t-sun', deg(c.globe_temp));
    var ph = c.per_hour, ic = $('t-ph-ic');
    setHTML('t-ph', has(ph) ? (ph > 0 ? '+' : ph < 0 ? '−' : '') + Math.abs(ph).toFixed(1) + DEG : DASH);
    ic.className = 'mdi ' + (!has(ph) || Math.abs(ph) < 0.05 ? 'mdi-trending-neutral' : ph > 0 ? 'mdi-trending-up' : 'mdi-trending-down');
    ic.style.color = has(ph) && ph < 0 ? '#5b8fd6' : '#6bbf59';
    // wind
    setHTML('w-spd', has(c.wind_speed) ? Math.round(c.wind_speed) : DASH);
    if (has(c.wind_speed) && c.wind_speed <= 0) setHTML('w-dir', 'calm');
    else if (c.wind_dir_name) setHTML('w-dir', arrowIcon(c.wind_dir, 'wind', 18) + ' from <b>' + c.wind_dir_name + '</b>');
    else setHTML('w-dir', '');
    setHTML('w-gust', has(c.wind_gust) ? Math.round(c.wind_gust) + ' mph' : DASH);
    // air
    setHTML('a-hum', has(c.humidity) ? Math.round(c.humidity) : DASH);
    var pt = c.pressure_trend, ptxt = 'pressure <b>' + fx(c.pressure, 2) + '</b>';
    if (pt) {
      var icn = pt.arrow === 'up' ? 'mdi-arrow-top-right' : pt.arrow === 'down' ? 'mdi-arrow-bottom-right' : 'mdi-arrow-right';
      ptxt += ' <span class="mdi ' + icn + ' air" style="font-size:16px"></span> ' + pt.word;
    }
    setHTML('a-press', ptxt);
    // sun
    setHTML('s-rise', c.sunrise_ts ? clockBig(c.sunrise_ts) : DASH);
    setHTML('s-set', c.sunset_ts ? clockBig(c.sunset_ts) : DASH);
    var uv = 'UV <b>' + (has(c.uv) ? Math.round(c.uv) : DASH) + '</b>' + (c.uv_word ? ' ' + c.uv_word : '');
    if (has(c.sunshine_h)) uv += MID + '<b>' + Number(c.sunshine_h).toFixed(1) + ' h</b> sunshine';
    setHTML('s-uv', uv);
    // rain: a dash when no rain reading came; raining only when the rain rate is above zero (never the gateway's flag)
    var rn = $('r-now');
    if (!has(c.raining)) { rn.textContent = DASH; rn.style.color = '#cbd5e1'; }
    else if (c.raining) { rn.textContent = 'Raining'; rn.style.color = '#7DD3FC'; }
    else { rn.textContent = 'Not raining'; rn.style.color = '#cbd5e1'; }
    setHTML('r-today', has(P.rain.today) ? Number(P.rain.today).toFixed(2) + ' in' + (c.raining ? MID + fx(c.rain_rate, 2) + ' in/h' : '') : DASH);
  }

  /* ---- wind rose ---- */
  function renderRose(W, cur) {
    setHTML('wc-now', has(W.now) ? Math.round(W.now) : DASH);
    setHTML('wc-gust', has(W.gust_now) ? Math.round(W.gust_now) : DASH);
    setHTML('wc-1h', has(W.max_1h) ? Math.round(W.max_1h) : DASH);
    setHTML('wc-day', has(W.max_today) ? Math.round(W.max_today) : DASH);
    setHTML('w-avg', W.avg_dir_24h_name
      ? '24h average from <span class="mdi mdi-navigation" style="color:#3fb6a8;display:inline-block;transform:rotate(' + ((W.avg_dir_24h + 180) % 360) + 'deg);font-size:20px"></span><b>' + W.avg_dir_24h_name + '</b>'
      : '24h average from <b>' + DASH + '</b>');
    var run = 'wind run today ' + (has(W.run_today_mi) ? W.run_today_mi.toFixed(1) + ' mi' : DASH);
    if (W.covered_h < 23) run += MID + W.covered_h.toFixed(W.covered_h < 10 ? 1 : 0) + ' h of data';
    setHTML('w-run', run);

    var C = ['#5b8fd6', '#3fb6a8', '#e3c84a', '#e8843a'], cx = 220, cy = 220, r0 = 14, R = 165;
    var sectors = W.rose && W.rose.sectors, top = 0;
    if (sectors) sectors.forEach(function (f) { var s = f.reduce(function (a, b) { return a + b; }, 0); if (s > top) top = s; });
    var step = top <= 8 ? 2 : top <= 20 ? 5 : top <= 40 ? 10 : 20;
    var max = Math.max(step * 2, Math.ceil(top * 1.08 / step) * step);
    function pt(r, a) { var t = a * Math.PI / 180; return [(cx + r * Math.sin(t)).toFixed(1), (cy - r * Math.cos(t)).toFixed(1)]; }
    function sector(r1, r2, a1, a2) { var p1 = pt(r1, a1), p2 = pt(r2, a1), p3 = pt(r2, a2), p4 = pt(r1, a2); return 'M' + p1 + ' L' + p2 + ' A' + r2 + ' ' + r2 + ' 0 0 1 ' + p3 + ' L' + p4 + ' A' + r1 + ' ' + r1 + ' 0 0 0 ' + p1 + ' Z'; }
    var s = '<circle cx="' + cx + '" cy="' + cy + '" r="' + (R + 4) + '" fill="rgba(0,0,0,.18)" stroke="rgba(255,255,255,.22)" stroke-width=".8"/>';
    var rings = [];
    for (var v = step; v < max; v += step) rings.push(v);
    rings.forEach(function (v) { var rr = r0 + (R - r0) * v / max; s += '<circle cx="' + cx + '" cy="' + cy + '" r="' + rr.toFixed(1) + '" fill="none" stroke="rgba(255,255,255,.12)" stroke-width=".7" stroke-dasharray="3 4"/>'; });
    for (var i = 0; i < 16; i += 4) { var p1 = pt(r0, i * 22.5), p2 = pt(R + 4, i * 22.5); s += '<line x1="' + p1[0] + '" y1="' + p1[1] + '" x2="' + p2[0] + '" y2="' + p2[1] + '" stroke="rgba(255,255,255,.10)" stroke-width=".7"/>'; }
    if (sectors) sectors.forEach(function (f, i) {
      var a = i * 22.5, w = 9.4, acc = 0;
      f.forEach(function (v, k) { if (!v) return; var r1 = r0 + (R - r0) * acc / max; acc += v; var r2 = r0 + (R - r0) * acc / max; s += '<path d="' + sector(r1, r2, a - w, a + w) + '" fill="' + C[k] + '" stroke="rgba(20,20,22,.5)" stroke-width=".6"/>'; });
    });
    var lab = rings[Math.floor((rings.length - 1) / 2)] || step;
    var lp = pt(r0 + (R - r0) * lab / max, 112.5);
    s += '<text x="' + (+lp[0] + 3) + '" y="' + (+lp[1] + 4) + '" fill="rgba(255,255,255,.5)" font-size="13" font-weight="500">' + lab + '%</text>';
    [['N', 0], ['E', 90], ['S', 180], ['W', 270]].forEach(function (c) { var p = pt(R + 22, c[1]); s += '<text x="' + p[0] + '" y="' + (+p[1] + 7) + '" text-anchor="middle" fill="rgba(255,255,255,.85)" font-size="19" font-weight="800">' + c[0] + '</text>'; });
    if (has(cur.wind_dir) && cur.wind_speed > 0) {
      var m = pt(R + 11, cur.wind_dir);
      s += '<g transform="translate(' + m[0] + ',' + m[1] + ') rotate(' + ((cur.wind_dir + 180) % 360) + ')"><path d="M0 -8 L6 6 L-6 6 Z" fill="#ef4444"/></g>';
    }
    s += '<circle cx="' + cx + '" cy="' + cy + '" r="' + (r0 - 2) + '" fill="#2a2a2c" stroke="rgba(255,255,255,.3)" stroke-width=".8"/>';
    if (!sectors) s += '<text x="' + cx + '" y="' + (cy + 44) + '" text-anchor="middle" fill="#9aa0a6" font-size="15">no wind readings in the last 24 h</text>';
    $('rose').innerHTML = s;
  }

  /* ---- rain ---- */
  // rain counted at the first reading after a gap: it did not all fall just then
  function gapRain(v) { return Number(v).toFixed(2) + ' in of the rain fell during a gap in the readings'; }
  function renderRain(Rn) {
    function chip(id, k, v) { setHTML(id, k + ' ' + (has(v) ? Number(v).toFixed(2) : DASH)); }
    chip('rn-hour', 'Hour', Rn.hour); chip('rn-today', 'Today', Rn.today); chip('rn-event', 'Event', Rn.event);
    chip('rn-week', 'Wk', Rn.week); chip('rn-month', 'Mo', Rn.month); chip('rn-year', 'Yr', Rn.year);
    var note = $('rn-gap'), gap = Rn.hour_catchup > 0;
    if (!note && gap) { note = document.createElement('div'); note.id = 'rn-gap'; note.className = 'fcnote live'; $('rbars').parentNode.insertBefore(note, $('rbars')); }
    if (note) { note.hidden = !gap; note.textContent = gap ? 'last hour: ' + gapRain(Rn.hour_catchup) : ''; }
    var d = Rn.bars, L = 6, Rr = 434, B = 104, Tp = 34, n = d.length, bw = (Rr - L) / n;
    var mx = 0; d.forEach(function (b) { if (has(b.rain) && b.rain > mx) mx = b.rain; });
    if (mx < 0.1) mx = 0.1;
    var s = '<text x="' + L + '" y="14" font-size="15" fill="#9aa0a6">Daily rain, last 14 days (in)</text>';
    var runStart = -1;
    function noData(i0, i1) {
      var x0 = L + i0 * bw + bw * .2, x1 = L + i1 * bw + bw * .8;
      s += '<line x1="' + x0.toFixed(1) + '" x2="' + x1.toFixed(1) + '" y1="' + (B - 1) + '" y2="' + (B - 1) + '" stroke="rgba(255,255,255,.25)" stroke-dasharray="3 3"/>';
      s += '<text x="' + ((x0 + x1) / 2).toFixed(1) + '" y="' + (B - 8) + '" text-anchor="middle" fill="#7a7f87" font-size="13" font-weight="600">no data</text>';
    }
    d.forEach(function (b, i) {
      var x = L + i * bw + bw * .2;
      if (!has(b.rain)) { if (runStart < 0) runStart = i; }
      else {
        if (runStart >= 0) { noData(runStart, i - 1); runStart = -1; }
        var h = b.rain > 0 ? Math.max(3, (B - Tp) * b.rain / mx) : 0;
        if (h) s += '<rect x="' + x.toFixed(1) + '" y="' + (B - h).toFixed(1) + '" width="' + (bw * .6).toFixed(1) + '" height="' + h.toFixed(1) + '" rx="2" fill="#60a5fa"/><text x="' + (x + bw * .3).toFixed(1) + '" y="' + (B - h - 3).toFixed(1) + '" text-anchor="middle" fill="#93C5FD" font-size="13" font-weight="700">' + (b.rain < 0.01 ? b.rain.toFixed(3) : b.rain.toFixed(2)).replace(/^0/, '') + '</text>';
        else s += '<rect x="' + x.toFixed(1) + '" y="' + (B - 1.5) + '" width="' + (bw * .6).toFixed(1) + '" height="1.5" fill="rgba(255,255,255,.18)"/>';
      }
      var lb = i === n - 1 ? 'Today' : (i % 4 === 0 && i < n - 2) ? dayLabel(b.day) : '';
      if (lb) s += '<text x="' + (x + bw * .3).toFixed(1) + '" y="' + (B + 18) + '" text-anchor="middle" font-size="13" font-weight="600" fill="#9aa0a6">' + lb + '</text>';
    });
    if (runStart >= 0) noData(runStart, n - 1);
    $('rbars').innerHTML = s;
  }

  /* ---- past weather ---- */
  function renderPast(Pw) {
    var y = Pw.yesterday;
    if (!has(y.high) && !has(y.low) && !has(y.rain) && !has(y.gust)) setHTML('p-yday', DASH);
    else setHTML('p-yday', 'high <b>' + deg(y.high) + '</b>' + MID + 'low <b>' + deg(y.low) + '</b>' + MID + 'rain <b>' + fx(y.rain, 2) + '</b>' + MID + 'gust <b>' + (has(y.gust) ? Math.round(y.gust) : DASH) + '</b>' + (y.gust_dir_name ? ' ' + y.gust_dir_name : '') +
      (y.part ? MID + '<span style="color:#FCD34D">' + esc(y.part) + '</span>' : '') +
      (y.rain_catchup > 0 ? MID + '<span style="color:#FCD34D">' + gapRain(y.rain_catchup) + '</span>' : ''));
    var m = Pw.month;
    setHTML('p-month', 'rain <b style="color:#7DD3FC">' + (has(m.rain) ? Number(m.rain).toFixed(2) + ' in' : DASH) + '</b>' + MID + '<b>' + (has(m.frost_nights) ? m.frost_nights : DASH) + '</b> frost night' + (m.frost_nights === 1 ? '' : 's') + (has(m.frost_f) ? ' (' + deg(m.frost_f) + ' or below)' : ''));
    // vs normal: today's AREA HISTORY normals, and yesterday's station high and low against theirs
    var n = Pw.normal;
    if (!n) setHTML('p-normal', '<span class="quiet">area history not loaded yet</span>');
    else {
      var dlt = function (v, nv) { if (!has(v) || !has(nv)) return DASH; var d = Math.round(v - nv); return (d > 0 ? '+' : d < 0 ? '−' : '') + Math.abs(d) + DEG; };
      setHTML('p-normal', 'today <b>' + deg(n.high) + '</b> / <b>' + deg(n.low) + '</b>' + (has(y.high) || has(y.low) ? MID + 'yesterday <b>' + dlt(y.high, n.yesterday_high) + '</b> / <b>' + dlt(y.low, n.yesterday_low) + '</b>' : ''));
    }
  }

  /* ---- temperature + humidity chart ---- */
  function smooth(pts) {
    var d = 'M' + pts[0][0].toFixed(1) + ' ' + pts[0][1].toFixed(1);
    for (var i = 0; i < pts.length - 1; i++) {
      var p0 = pts[i - 1] || pts[i], p1 = pts[i], p2 = pts[i + 1], p3 = pts[i + 2] || p2;
      d += ' C' + (p1[0] + (p2[0] - p0[0]) / 6).toFixed(1) + ' ' + (p1[1] + (p2[1] - p0[1]) / 6).toFixed(1) + ' ' + (p2[0] - (p3[0] - p1[0]) / 6).toFixed(1) + ' ' + (p2[1] - (p3[1] - p1[1]) / 6).toFixed(1) + ' ' + p2[0].toFixed(1) + ' ' + p2[1].toFixed(1);
    }
    return d;
  }
  function runs(points, idx) {
    // a gap is wider than the two neighbouring points stand for (plus a little slack)
    var out = [], cur = [], last = null;
    points.forEach(function (p) {
      if (!has(p[idx])) { if (cur.length) out.push(cur); cur = []; last = null; return; }
      if (last !== null) {
        var gap = p[0] - last[0] - (p[3] + last[3]) / 2;  // time between the two points' spans
        // imported hours next to station readings: joined across a gap under 3 hours; any
        // other gap wider than the points' own spans is a real outage and stays a break
        var limit = p[3] !== last[3] ? 3 * 3600 : 0.125 * (p[3] + last[3]) + 150;
        if (gap > limit) { if (cur.length) out.push(cur); cur = []; }
      }
      cur.push(p); last = p;
    });
    if (cur.length) out.push(cur);
    return out;
  }
  function spanText(sec) {
    if (sec < 2 * 3600) return Math.max(1, Math.round(sec / 60)) + ' min';
    if (sec < 2 * 86400) return Math.round(sec / 3600) + ' h';
    return Math.round(sec / 86400) + ' days';
  }
  function renderChart(Ch) {
    var L = 34, R = 404, Tp = 24, B = 310, x0 = Ch.start, x1 = Ch.end;
    var st = 'font-size="13" font-weight="600" fill="#9aa0a6"';
    var temps = Ch.points.filter(function (p) { return has(p[1]); }).map(function (p) { return p[1]; });
    var lo = Math.min.apply(null, temps.concat([32])), hi = Math.max.apply(null, temps.concat([32]));
    if (has(Ch.low.value)) lo = Math.min(lo, Ch.low.value);
    if (has(Ch.high.value)) hi = Math.max(hi, Ch.high.value);
    var t0 = Math.floor((lo - 2) / 10) * 10, t1 = Math.ceil((hi + 2) / 10) * 10;
    if (t1 - t0 < 20) t1 = t0 + 20;
    function x(t) { return L + (R - L) * (t - x0) / (x1 - x0); }
    function y(v) { return B - (B - Tp) * (v - t0) / (t1 - t0); }
    function yh(v) { return B - (B - Tp) * v / 100; }
    var s = '<defs><linearGradient id="tband" gradientUnits="userSpaceOnUse" x1="0" y1="' + y(t1) + '" x2="0" y2="' + y(t0) + '">';
    var bands = [[90, '#d6453d'], [75, '#e3a33a'], [50, '#6bbf59'], [32, '#3fb6a8'], [-999, '#5b8fd6']];
    var stops = [], prev = null;
    bands.forEach(function (b, i) {
      var top = i === 0 ? 999 : bands[i - 1][0];
      var a = Math.min(t1, top), z = Math.max(t0, b[0]);
      if (a <= z) return;
      stops.push([(t1 - a) / (t1 - t0), b[1]], [(t1 - z) / (t1 - t0), b[1]]);
    });
    stops.forEach(function (p) { s += '<stop offset="' + Math.max(0, Math.min(1, p[0])).toFixed(4) + '" stop-color="' + p[1] + '"/>'; });
    // the lines are clipped to the plot, so an interval that began before the window still
    // starts them at the left edge
    s += '</linearGradient><clipPath id="tclip"><rect x="' + L + '" y="0" width="' + (R - L) + '" height="' + B + '"/></clipPath></defs>';
    var stepT = (t1 - t0) > 60 ? 20 : 10;
    for (var v = t0; v <= t1; v += stepT) s += '<line x1="' + L + '" x2="' + R + '" y1="' + y(v) + '" y2="' + y(v) + '" stroke="rgba(255,255,255,.06)" stroke-dasharray="4 4"/><text x="' + (L - 6) + '" y="' + (y(v) + 4) + '" text-anchor="end" ' + st + '>' + v + DEG + '</text>';
    [0, 50, 100].forEach(function (v) { s += '<text x="439" y="' + (yh(v) + 4) + '" text-anchor="end" font-size="13" font-weight="600" fill="rgba(125,180,240,.85)">' + v + '%</text>'; });  // right-aligned: "100%" stays inside the chart
    s += '<g clip-path="url(#tclip)">';
    runs(Ch.points, 2).forEach(function (r) {
      var hp = r.map(function (p) { return [x(p[0]), yh(p[2])]; });
      if (hp.length < 2) return;
      s += '<path d="' + smooth(hp) + ' L' + hp[hp.length - 1][0].toFixed(1) + ' ' + B + ' L' + hp[0][0].toFixed(1) + ' ' + B + ' Z" fill="rgba(91,143,214,.12)"/><path d="' + smooth(hp) + '" fill="none" stroke="rgba(91,143,214,.55)" stroke-width="1.3"/>';
    });
    s += '</g>';
    // the freezing line: drawn only when 32 lies inside the plotted range (its label is placed
    // with the others below, so it never sits on top of anything)
    var y32 = y(32), frzIn = 32 >= t0 && 32 <= t1;
    if (frzIn) s += '<line x1="' + L + '" x2="' + R + '" y1="' + y32 + '" y2="' + y32 + '" stroke="rgba(185,210,245,.7)" stroke-dasharray="3 3"/>';
    s += '<g clip-path="url(#tclip)">';
    var lineRuns = runs(Ch.points, 1);
    lineRuns.forEach(function (r) {
      var tp = r.map(function (p) { return [x(p[0]), y(p[1])]; });
      if (tp.length === 1) s += '<circle cx="' + tp[0][0].toFixed(1) + '" cy="' + tp[0][1].toFixed(1) + '" r="2" fill="' + tb(r[0][1]) + '"/>';
      else s += '<path d="' + smooth(tp) + '" fill="none" stroke="url(#tband)" stroke-width="3" stroke-linecap="round"/>';
    });
    s += '</g>';
    // a marker's place on the drawn line at time ts (the plotted point itself when ts is one)
    function onLine(ts) {
      var best = null;
      lineRuns.forEach(function (r) {
        for (var i = 0; i < r.length; i++) {
          var p = r[i], q = r[i + 1];
          if (p[0] === ts) { best = [x(ts), y(p[1])]; return; }
          if (q && p[0] < ts && ts < q[0]) { var f = (ts - p[0]) / (q[0] - p[0]); best = [x(ts), y(p[1] + f * (q[1] - p[1]))]; return; }
        }
      });
      if (best) return best;
      var near = null;  // outside every run: the nearest plotted point
      Ch.points.forEach(function (p) { if (has(p[1]) && p[0] >= x0 && p[0] <= x1 && (!near || Math.abs(p[0] - ts) < Math.abs(near[0] - ts))) near = p; });
      return near ? [x(near[0]), y(near[1])] : null;
    }
    function when(ts) { return Ch.range === '24h' ? shortHour(ts) : Ch.range === '1y' ? monthDay(ts) : weekday(ts) + ' ' + shortHour(ts); }
    var marks = [], items = [], obstacles = [];
    [['low', Ch.low, '#93C5FD', 'below'], ['high', Ch.high, '#bbf7d0', 'above']].forEach(function (m) {
      if (!has(m[1].value) || !has(m[1].ts)) return;
      var at = onLine(m[1].ts); if (!at) return;
      marks.push({ at: at, v: m[1].value });
      obstacles.push({ x1: at[0] - 5, x2: at[0] + 5, y1: at[1] - 5, y2: at[1] + 5, weight: 50 });
      items.push({ text: m[0] + ' ' + Math.round(m[1].value) + DEG + ' ' + when(m[1].ts), color: m[2], weight: 800, cands: ChartLabels.aroundPoint(at[0], at[1], m[3]) });
    });
    if (frzIn) {
      obstacles.push({ x1: L, x2: R, y1: y32 - 1, y2: y32 + 1, weight: 2 });  // labels may cross it, but rather not
      items.push({ text: '32 freezing', color: '#b9d2f5', weight: 600, freeze: true, cands: ChartLabels.alongLine(y32, L, R) });
    }
    var nowAt = null;
    if (Ch.range === '24h' && Ch.points.length) {
      var lastp = Ch.points[Ch.points.length - 1];
      var c = state.page && state.page.current;
      var nowT = c && has(c.temp) ? c.temp : lastp[1];
      if (has(nowT)) { nowAt = y(nowT); obstacles.push({ x1: R - 6, x2: R + 6, y1: nowAt - 6, y2: nowAt + 6, weight: 50 }); }
    }
    var noteShown = !Ch.data_points || Ch.data_from - x0 > (x1 - x0) * 0.05;  // the yellow line above the plot
    var placed = ChartLabels.placeLabels(items, { x1: L + 2, x2: R - 2, y1: noteShown ? Tp + 2 : Tp - 12, y2: B - 2 }, obstacles) || [];
    marks.forEach(function (m) { s += '<circle cx="' + m.at[0].toFixed(1) + '" cy="' + m.at[1].toFixed(1) + '" r="4" fill="' + tb(m.v) + '"/>'; });
    items.forEach(function (it, i) {
      var p = placed[i]; if (!p) return;  // no free spot inside the plot: left out, never drawn over
      s += '<text x="' + p.x.toFixed(1) + '" y="' + p.y.toFixed(1) + '" text-anchor="' + p.anchor + '" font-size="13" font-weight="' + it.weight + '" fill="' + it.color + '">' + it.text + '</text>';
    });
    if (nowAt !== null) s += '<circle cx="' + R + '" cy="' + nowAt.toFixed(1) + '" r="4.5" fill="' + tb(nowT) + '" stroke="#fff" stroke-width="1.5"/>';
    // time axis
    var ticks = [];
    if (Ch.range === '24h') { for (var k = 0; k < 5; k++) ticks.push([x0 + k * 5 * 3600, shortHour(x0 + k * 5 * 3600)]); ticks.push([x1, 'now']); }
    else {
      var dayStarts = [];
      for (var t = x0 - (x0 % 3600); t <= x1; t += 3600) { var hp2 = parts(t, { hour: 'numeric', hourCycle: 'h23' }); if (hp2.hour === '0' || hp2.hour === '00') dayStarts.push(t); }
      if (Ch.range === '7d') dayStarts.forEach(function (t) { ticks.push([t + 43200, weekday(t + 43200)]); });
      else if (Ch.range === '30d') dayStarts.forEach(function (t, i) { if ((dayStarts.length - 1 - i) % 7 === 0) ticks.push([t, monthDay(t)]); });
      else dayStarts.forEach(function (t) { var p = parts(t, { day: 'numeric', month: 'numeric' }); if (p.day === '1' && +p.month % 2 === 1) ticks.push([t, monthName(t)]); });
    }
    ticks.forEach(function (a) { if (a[0] < x0 || a[0] > x1) return; s += '<text x="' + x(a[0]).toFixed(1) + '" y="' + (B + 20) + '" text-anchor="middle" ' + st + '>' + a[1] + '</text>'; });
    // how much data there is (never stretched to fill the range)
    var span = x1 - x0, note = '';
    if (!Ch.data_points) note = 'no station data in this range yet';
    else if (Ch.data_from - x0 > span * 0.05) note = 'station data: last ' + spanText(x1 - Ch.data_from) + ' of ' + { '24h': '24 h', '7d': '7 days', '30d': '30 days', '1y': '365 days' }[Ch.range];
    if (note) s += '<text x="' + ((L + R) / 2) + '" y="' + (Tp - 8) + '" text-anchor="middle" font-size="13" font-weight="600" fill="#FCD34D">' + note + '</text>';
    $('tchart').innerHTML = s;
  }

  /* ---- forecast step: ticker, warnings, tonight, hourly, outlook, air, moon ---- */
  var stops = [[10, '#7E57C2'], [32, '#42A5F5'], [50, '#26C6DA'], [65, '#66BB6A'], [75, '#C0CA33'], [85, '#FFA726'], [95, '#EF5350'], [105, '#D32F2F']];
  function hex(c) { return [parseInt(c.slice(1, 3), 16), parseInt(c.slice(3, 5), 16), parseInt(c.slice(5, 7), 16)]; }
  function tcol(t) {
    if (t <= stops[0][0]) return stops[0][1];
    for (var i = 1; i < stops.length; i++) {
      if (t <= stops[i][0]) { var a = hex(stops[i - 1][1]), b = hex(stops[i][1]), f = (t - stops[i - 1][0]) / (stops[i][0] - stops[i - 1][0]); return 'rgb(' + Math.round(a[0] + (b[0] - a[0]) * f) + ',' + Math.round(a[1] + (b[1] - a[1]) * f) + ',' + Math.round(a[2] + (b[2] - a[2]) * f) + ')'; }
    }
    return stops[stops.length - 1][1];
  }
  var IC = { 'weather-sunny': '#FFD54F', 'weather-partly-cloudy': '#FFE082', 'weather-cloudy': '#B0BEC5', 'weather-rainy': '#4FC3F7', 'weather-partly-rainy': '#4FC3F7',
    'weather-night': '#B39DDB', 'weather-night-partly-cloudy': '#B39DDB', 'weather-lightning-rainy': '#FCD34D', 'weather-snowy': '#E0F2FE', 'weather-snowy-rainy': '#BAE6FD', 'weather-fog': '#B0BEC5' };
  function icn(name, size) { return '<span class="mdi mdi-' + name + ' ic" style="color:' + (IC[name] || '#B0BEC5') + (size ? ';font-size:' + size + 'px' : '') + '"></span>'; }
  function hourWord(h) { return h === 0 ? '12 AM' : h === 12 ? '12 PM' : h < 12 ? h + ' AM' : (h - 12) + ' PM'; }
  function ago(sec) { return sec < 5400 ? Math.max(1, Math.round(sec / 60)) + ' min' : Math.round(sec / 3600) + ' h'; }
  function dayClock(ts) { return weekday(ts) + ' ' + clock(ts); }
  // ' from Fri 6:00 AM' for an alert that is out but starts later
  function fromWord(al, now) { return al.onset && al.onset > now ? ' from ' + dayClock(al.onset) : ''; }
  function whenTs(ts, now) { return clock(ts) + (now - ts > 72000 ? ' ' + monthDay(ts) : ''); }

  // a forecast's freshness: '' when fresh; a note when old (numbers greyed); null when unavailable
  function fcNote(st, now, what) {
    if (!st || st.state === 'unavailable') {
      return '<div class="fcnote gone">' + what + ' unavailable' + (st && st.last_ok_ts ? ' since ' + whenTs(st.last_ok_ts, now) : '') + '</div>';
    }
    if (st.state === 'old') return '<div class="fcnote">' + what + ' from ' + whenTs(st.last_ok_ts, now) + ', ' + ago(st.age_s) + ' old</div>';
    return '';
  }

  function renderTicker(P) {
    // Each line shows once. Only when the lines are wider than the ticker does it scroll, in Home
    // Assistant's style (0.55 s per character, at least 24 s), with a second copy following the
    // first so the loop has no jump.
    var T = P.ticker, box = $('ticker'), track = $('ticker-track');
    box.classList.toggle('storm', !!T.storm);
    var sep = '  •  ';
    var key = (T.storm ? 's' : 'n') + T.lines.join('|');
    if (track.getAttribute('data-k') === key) return;  // unchanged: keep scrolling smoothly
    track.setAttribute('data-k', key);
    function run(text, hidden) { return '<span class="run"' + (hidden ? ' aria-hidden="true"' : '') + '>' + esc(text).replace(/ {2}/g, '&nbsp;&nbsp;') + '</span>'; }
    track.classList.remove('move');
    track.innerHTML = run(T.lines.join(sep));
    if (track.scrollWidth <= box.clientWidth - 12) return;
    var unit = T.lines.join(sep) + sep;
    track.innerHTML = run(unit) + run(unit, true);
    track.style.setProperty('--dur', Math.max(24, Math.round(unit.length * 0.55)) + 's');
    track.classList.add('move');
  }

  var LEVEL = { notice: '#1E40AF', warning: '#1D4ED8', severe: '#B91C1C' };
  // the night is not known whole, but its known hours already call for a frost level or a blanket
  function nightLeast(N) { return !!N.frost_at_least || N.blankets_at_least.some(function (g) { return g.garment; }); }
  function renderWarnings(P) {
    var N = P.tonight, unk = N && N.known === false;
    var y = '<span class="wl">YOUR YARD</span>';
    if (P.yard_warnings.length) {
      P.yard_warnings.forEach(function (w) {
        y += '<span class="chip" style="background:' + (LEVEL[w.level] || LEVEL.notice) + '"><span class="mdi mdi-' + w.icon + '" style="color:#fff"></span><span class="x" style="color:#fff">' + esc(w.text) + '</span></span>';
      });
    } else if (!unk) {
      y += '<span class="chip"><span class="mdi mdi-check-circle-outline" style="color:#86EFAC"></span><span class="x">No yard warnings</span></span>';
    }
    if (unk) {
      y += '<span class="chip"><span class="mdi mdi-help-circle-outline" style="color:#FCD34D"></span><span class="x">' + (nightLeast(N) ? 'Rest of the night' : N.blankets_at_least.length ? 'Frost and blankets' : 'Frost') + ' not known: ' + esc(N.unknown_reason) + '</span></span>';
    }
    setHTML('w-yard', y);
    var A = P.alerts, a = '<span class="wl">AREA &middot; NATIONAL WEATHER SERVICE</span>';
    A.active.forEach(function (al, i) {
      a += '<button class="chip" data-alert="' + i + '" style="background:#B91C1C"><span class="mdi mdi-alert" style="color:#fff"></span><span class="x" style="color:#fff">' + esc(al.event) + fromWord(al, P.now) + (al.ends ? ' until ' + esc(weekday(al.ends) + ' ' + clock(al.ends)) : '') + '</span></button>';
    });
    // an alert that ended while Almanac did not answer: whether another is out is not known
    if (A.state.state !== 'ok' || (A.dropped && isOld())) {
      a += '<span class="chip"><span class="mdi mdi-help-circle-outline" style="color:#FCD34D"></span><span class="x">Alerts unavailable' + (A.state.last_ok_ts ? ' since ' + whenTs(A.state.last_ok_ts, P.now) : '') + '</span></span>';
    } else if (!A.active.length) {
      a += '<span class="chip"><span class="mdi mdi-check-circle-outline" style="color:#86EFAC"></span><span class="x">No active alerts</span></span>';
    }
    var S = P.special;  // a warning sent back with "back to the normal page": a way to return to it
    if (S && S.alerts.length && !document.body.classList.contains('sp-on')) {
      a += '<button class="chip" data-sp-open="1" style="background:#7F1D1D;border:1px solid #EF4444"><span class="mdi mdi-weather-lightning" style="color:#fff"></span><span class="x" style="color:#fff">Show the storm display</span></button>';
    }
    setHTML('w-area', a);
    var open = $('alert-text');
    if (open && !A.active.some(function (al) { return String(al.id) === open.getAttribute('data-id'); })) open.remove();
  }
  function showAlert(i) {
    var al = state.page && state.page.alerts.active[i]; if (!al) return;
    var e = $('alert-text');
    if (!e) { e = document.createElement('div'); e.id = 'alert-text'; e.className = 'card'; e.style.marginBottom = '8px'; $('w-area').parentNode.insertAdjacentElement('afterend', e); }
    else if (e.getAttribute('data-id') === String(al.id)) { e.remove(); return; }
    e.setAttribute('data-id', String(al.id));
    e.innerHTML = '<div class="ctitle"><span class="t">' + esc(al.event.toUpperCase()) + '</span><span class="tag ar">National Weather Service</span></div>' +
      (al.headline ? '<div style="font-size:16px;font-weight:700;padding:2px 4px 6px">' + esc(al.headline) + '</div>' : '') +
      (al.description ? '<div style="font-size:15px;white-space:pre-wrap;padding:0 4px 6px">' + esc(al.description) + '</div>' : '') +
      (al.instruction ? '<div style="font-size:15px;white-space:pre-wrap;padding:0 4px;color:#FCD34D">' + esc(al.instruction) + '</div>' : '');
  }

  function renderCondition(P) {
    var ca = P.forecast.current_area;
    setHTML('h-cond', ca ? esc(ca.short) + '<span class="tag ar">Area</span>' : '');
  }

  function renderTonight(P) {
    var N = P.tonight, F = P.forecast, nw = P.night_window;
    var note = fcNote(F.state, P.now, 'forecast');
    if (!N) { setHTML('tonight', note || '<span class="quiet nb">' + DASH + '</span>'); return; }
    var win = hourWord(nw.start_hour).replace(':00', '') + '–' + hourWord(nw.end_hour);
    function shown(k) { return N.shown && has(N.shown[k]) ? N.shown[k] + DEG : DASH; }  // rounded by the app, one rule for card and notice (predict.shown)
    function tile(icon, k, label, dim) {
      var v = N[k];
      var col = dim ? '#9aa0a6' : has(v) ? tb(v) : '#9aa0a6';
      return '<div class="tile"' + (dim ? ' style="background:rgba(255,255,255,.035)"' : '') + '><span class="mdi mdi-' + icon + '" style="color:' + col + '"></span><div class="v" style="color:' + col + '">' + shown(k) + '</div><div class="l">' + label + '</div></div>';
    }
    var unk = N.known === false;  // some hours of the night have neither a reading nor a forecast
    var s = (F.state.state === 'unavailable' ? note : '') + '<div class="' + (F.state.state === 'old' ? 'oldfc' : '') + '">' + (F.state.state === 'old' ? note : '');
    var Y = N.yard_wind || {}, both = has(N.feels_yard);
    // the badge claims a yard prediction only for what is one: the low is the plain area
    // forecast until a yard correction is learned, while the yard-wind figures are the yard's
    var tag = $('tonight-tag');
    if (tag) {
      var yardLow = !N.low_is_area, yardWind = has(N.feels_yard) && !!Y.source;
      tag.textContent = unk ? 'Your yard' : yardLow ? 'Your yard (predicted)' : yardWind ? 'Area low · yard wind' : 'Area forecast';
      tag.className = 'tag ' + (unk || yardLow || yardWind ? 'yd' : 'ar');
    }
    var feelsTile = tile('thermometer-lines', 'coldest_feels', 'Coldest feels<br>' + win);
    if (both) {  // both figures for good, learned or not, yard first, neither picked
      var cy = tb(N.feels_yard), ca = has(N.feels_area) ? tb(N.feels_area) : '#9aa0a6';
      feelsTile = '<div class="tile"><span class="mdi mdi-thermometer-lines" style="color:' + cy + '"></span><div class="v v2"><span style="color:' + cy + '">' + shown('feels_yard') + '</span> <span><span style="color:#9aa0a6;font-weight:400">/ </span><span style="color:' + ca + '">' + shown('feels_area') + '</span></span></div><div class="l">Coldest feels<br>yard / area wind</div></div>';
    }
    s += '<div class="tiles" style="grid-template-columns:repeat(3,minmax(0,1fr));margin-top:0">' +
      tile('thermometer-low', 'yard_low', 'Low') + feelsTile +
      tile('map-outline', 'area_low', 'Area low', true) + '</div>';
    var ywWhy = '';
    if (Y.source === 'ratio_so_far') ywWhy = 'yard wind = forecast wind × ' + Number(Y.ratio).toFixed(2) + ', from ' + Y.paired_hours + ' paired hour' + (Y.paired_hours === 1 ? '' : 's') + ' so far';
    else if (Y.source === 'station') ywWhy = 'yard wind = the station\'s measured wind ' + (Y.measured_span === 'night' ? 'tonight' : 'in the last hour') + ', ' + fx(Y.measured_wind, 1) + ' mph';
    if (unk) {
      s += '<div style="text-align:center;padding-top:6px;font-size:15px;color:#b4b9bf">' + (has(N.known_low) ? 'hours known so far: low ' + shown('known_low') + (has(N.known_feels) ? ' · feels ' + shown('known_feels') : '') : win) + '</div>';
    } else if (Y.known) {
      s += '<div class="quiet" style="text-align:center;padding-top:6px">' + win + ' · yard wind is ' + Math.round(Y.ratio * 100) + '% of the forecast</div>';
    } else {
      s += '<div style="text-align:center;padding-top:6px;font-size:15px;color:#b4b9bf">' + (both ? win + ' · ' : '') + 'still learning your yard\'s wind (' + (Y.nights || 0) + ' of ' + (Y.need || 14) + ' nights)' + (ywWhy && both ? '<br><span class="quiet">' + ywWhy + '</span>' : '') + '</div>';
    }
    var fbg = { none: 'rgba(255,255,255,.07)', possible: 'rgba(91,143,214,.18)', likely: 'rgba(91,143,214,.30)', hard_freeze: 'rgba(91,143,214,.45)' }[N.frost || N.frost_at_least] || 'rgba(255,255,255,.07)';
    // not known: say so with the reason; what the known hours already call for shows as "At least"
    function unkVal(least) { return '<span class="v" style="color:#FCD34D">' + (least ? 'At least ' + esc(least) : 'Not known: ' + esc(N.unknown_reason)) + '</span>'; }
    s += '<div style="display:flex;flex-direction:column;gap:6px;margin-top:8px">';
    s += '<div class="pill wear" style="background:' + fbg + '"><span class="k"><span class="mdi mdi-snowflake-alert" style="color:#b9d2f5"></span>Frost risk</span>' + (unk ? unkVal(N.frost_at_least_word && N.frost_at_least_word.toLowerCase()) : '<span class="v" style="color:' + (N.frost === 'none' ? '#e8e8e8' : '#b9d2f5') + '">' + (N.correction_lighter && N.frost_yard_low !== N.frost ? '<span style="color:' + (N.frost_yard_low === 'none' ? '#e8e8e8' : '#b9d2f5') + '">' + esc(N.frost_yard_low_word) + ' by yard low</span><br>' + esc(N.frost_word) + ' by area low' : esc(N.frost_word || DASH)) + '</span>') + '</div>';
    function gcol(g) { return /^no /i.test(g) ? '#9aa0a6' : '#FCD34D'; }
    (unk ? N.blankets_at_least : N.blankets).forEach(function (g, i) {
      var v = unk ? unkVal(g.garment) : '<span class="v" style="color:' + gcol(g.garment) + '">' + esc(g.garment) + '</span>';
      var gy = both && N.blankets_yard ? N.blankets_yard[i] : null, ga = both && N.blankets_area ? N.blankets_area[i] : null;
      var says = [];
      if (gy && ga && gy.garment !== ga.garment) says = [[gy.garment, 'yard wind'], [ga.garment, 'area wind']];  // the two winds disagree: show both outcomes
      // a learned correction makes the yard warmer than the area forecast, and the blanket lighter: the area low's outcome too
      var gl = !unk && N.blankets_area_low ? N.blankets_area_low[i] : null, one = (ga || (N.blankets_area || [])[i] || {}).garment;
      if (gl && !says.length && gl.garment !== one) says = [[one, 'yard low']];
      if (gl && says.length && !says.some(function (x) { return x[0] === gl.garment; })) says.push([gl.garment, 'area low']);
      if (says.length) v = '<span class="v">' + says.map(function (x) { return '<span style="color:' + gcol(x[0]) + '">' + esc(x[0]) + ' by ' + x[1] + '</span>'; }).join('<br>') + '</span>';
      s += '<div class="pill wear"><span class="k"><span class="mdi mdi-horse-variant" style="color:#FCD34D"></span>' + esc(g.horses) + '</span>' + v + '</div>';
    });
    s += '</div>';
    if (unk && nightLeast(N)) s += '<div class="fcnote" style="padding:6px 6px 0">rest of the night not known: ' + esc(N.unknown_reason) + '</div>';
    if (N.in_progress && N.measured_readings) s += '<div class="quiet" style="text-align:center;padding-top:6px">night under way: the station\'s lowest so far counts</div>';
    setHTML('tonight', s + '</div>');
  }

  function pcell(p) { return '<div class="pc" style="color:' + (p >= 50 ? '#7DD3FC' : 'rgba(255,255,255,.55)') + '">' + (p > 0 ? p + '%' : DASH) + '</div>'; }
  function renderHourly(P) {
    var F = P.forecast, H = F.hourly, note = fcNote(F.state, P.now, 'forecast');
    if (!H.length) { setHTML('hourly', note || '<span class="quiet nb">' + DASH + '</span>'); return; }
    var mn = 999, mx = -999;
    H.forEach(function (r) { if (has(r.temp)) { mn = Math.min(mn, r.temp); mx = Math.max(mx, r.temp); } });
    mn -= 2; mx += 2;
    var out = '';
    H.forEach(function (r) {
      var pos = has(r.temp) ? (r.temp - mn) / (mx - mn) * 100 : null, p = r.pop || 0;
      out += '<div class="frow" title="' + esc(r.short) + '"><div class="tm">' + esc(r.label) + '</div>' + icn(r.icon) + '<div class="tv">' + deg(r.temp) + '</div><div class="bar"><div style="position:absolute;left:0;top:0;bottom:0;width:' + p + '%;border-radius:6px;background:linear-gradient(90deg,rgba(56,189,248,.6),rgba(56,189,248,.2))"></div>' +
        (pos === null ? '' : '<div style="position:absolute;top:-3px;left:calc(' + pos.toFixed(1) + '% - 9px);width:18px;height:18px;border-radius:50%;background:' + tcol(r.temp) + ';box-shadow:0 0 6px rgba(0,0,0,.45)"></div>') + '</div>' + pcell(p) + '</div>';
    });
    setHTML('hourly', note + '<div class="' + (F.state.state === 'old' ? 'oldfc' : '') + '">' + out + '</div>');
  }

  function renderDaily(P) {
    var F = P.forecast, D = F.daily, note = fcNote(F.daily_state, P.now, 'forecast');
    if (!D.length) { setHTML('daily', note || '<span class="quiet nb">' + DASH + '</span>'); return; }
    var mn = 999, mx = -999, anyYard = false;
    function yardLow(r) { return r.yard_adjusted && has(r.yard_low) ? r.yard_low : null; }  // only a low with a learned yard correction is a yard figure
    D.forEach(function (r) { [r.low, r.high, yardLow(r)].forEach(function (v) { if (has(v)) { mn = Math.min(mn, v); mx = Math.max(mx, v); } }); if (has(yardLow(r))) anyYard = true; });
    mn -= 2; mx += 2;
    var out = '';
    D.forEach(function (r) {
      var lo = has(r.low) ? r.low : r.high, hi = has(r.high) ? r.high : r.low;
      var l = (lo - mn) / (mx - mn) * 100, rr = 100 - (hi - mn) / (mx - mn) * 100;
      var yl = yardLow(r);
      var low = '<div class="lo' + (anyYard ? ' wide' : '') + '">' + deg(r.low) + (has(yl) ? ' <span class="yard">→ ' + deg(yl) + '</span>' : '') + '</div>';
      out += '<div class="frow drow" title="' + esc(r.short) + '"><div class="tm">' + esc(r.label) + '</div>' + icn(r.icon) + low + '<div class="bar">' +
        (has(lo) ? '<div style="position:absolute;top:1px;bottom:1px;left:' + l.toFixed(1) + '%;right:' + rr.toFixed(1) + '%;border-radius:5px;background:linear-gradient(90deg,' + tcol(lo) + ',' + tcol(hi) + ')"></div>' : '') +
        '</div><div class="tv">' + deg(r.high) + '</div>' + pcell(r.pop || 0) + '</div>';
    });
    if (anyYard) out += '<div style="text-align:right;padding:4px 8px 0;font-size:15px;color:#93C5FD">→ your yard low (predicted)</div>';
    setHTML('daily', note + '<div class="' + (F.daily_state.state === 'old' ? 'oldfc' : '') + '">' + out + '</div>');
  }

  function aqiBand(v) {
    return v <= 50 ? ['#6bbf59', 'Good'] : v <= 100 ? ['#e3c84a', 'Moderate'] : v <= 150 ? ['#e8843a', 'Unhealthy for sensitive groups'] :
      v <= 200 ? ['#d6453d', 'Unhealthy'] : v <= 300 ? ['#9b59b6', 'Very unhealthy'] : ['#7e0023', 'Hazardous'];
  }
  function renderAir(P) {
    var A = P.air, s = '';
    if (A.now && has(A.now.aqi)) {
      var b = aqiBand(A.now.aqi);
      s += '<div class="aqrow' + (A.state.state === 'old' ? ' oldfc' : '') + '" style="border-top:none"><span class="ak">Air quality</span><span class="av"><i class="dot" style="background:' + b[0] + '"></i><b>AQI ' + Math.round(A.now.aqi) + '</b> ' + b[1] +
        (has(A.now.pm2_5) ? ' <span class="aq">&middot; PM2.5 ' + Math.round(A.now.pm2_5) + '</span>' : '') + '</span></div>';
      if (A.state.state === 'old') s += '<div class="fcnote">air quality from ' + whenTs(A.state.last_ok_ts, P.now) + '</div>';
    } else {
      s += '<div class="aqrow" style="border-top:none"><span class="ak">Air quality</span><span class="av" style="color:#9aa0a6">' + (A.state.last_ok_ts ? 'unavailable since ' + whenTs(A.state.last_ok_ts, P.now) : DASH) + '</span></div>';
    }
    s += renderPollen(P);
    s += '<div style="text-align:right;font-size:15px;color:#9aa0a6;padding:4px 4px 0">air: Open-Meteo model estimate' + MID + 'pollen: Kleenex forecast</div>';
    setHTML('aq', s);
  }

  // Pollen (Kleenex): overall level on the four-band scale, tree / grass / weed bars, tomorrow.
  // Levels are the source's words; the marker sits in the middle of its band (no index number).
  var PCOL = { 'low': '#6bbf59', 'moderate': '#e3c84a', 'high': '#e8843a', 'very-high': '#d6453d' };
  var PMID = { 'low': 12.5, 'moderate': 37.5, 'high': 62.5, 'very-high': 87.5 };
  function renderPollen(P) {
    var Q = P.pollen, s = '', t = Q && Q.today, st = Q && Q.state;
    if (!Q || !Q.configured) return '<div class="aqrow"><span class="ak">Pollen</span><span class="av" style="color:#9aa0a6">' + DASH + '</span></div>';
    var failing = st && st.failing_since, since = st && (st.last_ok_ts || st.failing_since);
    var gone = '<div class="aqrow"><span class="ak">Pollen</span><span class="av" style="color:#9aa0a6">' +
      (failing || (st && st.state === 'unavailable' && since) ? 'pollen unavailable since ' + whenTs(since, P.now) : 'no pollen data') + '</span></div>';
    // Late in the day the source may have no slide for today: show the first coming day it has, labelled.
    var ahead = !t && Q.ahead;
    if (ahead) t = Q.ahead;
    if (!t) return gone;
    var old = st.state === 'old' || failing;
    s += '<div class="' + (old ? 'oldfc' : '') + '">';
    s += '<div class="aqrow"><span class="ak">Pollen' + (ahead ? ' <span style="color:#9aa0a6">' + esc(t.label) + '</span>' : '') + '</span><span class="av" style="flex:1;justify-content:flex-end"><b>' + (t.overall || DASH) + '</b>' +
      (t.overall_key ? '<span class="pscale"><i style="left:' + PMID[t.overall_key] + '%"></i></span>' : '') + '</span></div>';
    [['tree', 'Tree'], ['grass', 'Grass'], ['weed', 'Weed']].forEach(function (k) {
      var v = t[k[0]], zero = !v.ppm;
      s += '<div class="aqrow sub" title="' + (has(v.ppm) ? v.ppm + ' ppm' : '') + '"><span class="ak">' + k[1] + '</span><span class="pbar"><i style="width:' + v.bar + '%;background:' + (PCOL[v.key] || '#6bbf59') + '"></i></span>' +
        '<span class="lv' + (zero ? ' dim' : '') + '">' + (v.level || DASH) + '</span></div>';
    });
    if (!ahead) s += '<div style="text-align:right;font-size:15px;color:#9aa0a6;padding:4px 4px 0">tomorrow: ' + (Q.tomorrow && Q.tomorrow.overall ? Q.tomorrow.overall : DASH) + '</div>';
    s += '</div>';
    if (failing) s += '<div class="fcnote gone">pollen unavailable since ' + whenTs(since, P.now) + '</div>';
    else if (st.state === 'old') s += '<div class="fcnote">pollen from ' + whenTs(st.last_ok_ts, P.now) + ', ' + ago(st.age_s) + ' old</div>';
    return s;
  }

  function renderMoon(P) {
    var m = P.moon;
    setHTML('moon', m ? '<span class="mdi mdi-' + m.icon + '" style="color:#c9b8f0;font-size:18px"></span> ' + Math.round(m.illumination * 100) + '% ' + esc(m.name) : DASH);
  }

  // Lightning (WH57): strikes today, the last strike (distance, when), strikes in the last hour.
  function plural(n, one) { return n + ' ' + one + (n === 1 ? '' : 's'); }
  function strikeWhen(ts, now) {
    var key = function (t) { var p = parts(t, { year: 'numeric', month: 'numeric', day: 'numeric' }); return p.year + '-' + p.month + '-' + p.day; };
    var w = key(ts) === key(now) ? clock(ts) : (now - ts < 6 * 86400 ? weekday(ts) : monthDay(ts)) + ' ' + clock(ts);
    var age = now - ts;
    return age >= 0 && age < 7200 ? w + MID + Math.max(1, Math.round(age / 60)) + ' min ago' : w;
  }
  function renderLightning(P) {
    var L = P.lightning;
    if (!L || !L.reporting) { setHTML('lightning', '<span class="quiet nb">Lightning sensor not reporting</span>'); return; }
    var n = Math.round(L.today || 0), s;
    if (n > 0) s = '<div class="lt-lead"><span class="mdi mdi-weather-lightning"></span><b>' + n + '</b>' + (n === 1 ? 'strike' : 'strikes') + ' today</div>';
    else s = '<div class="lt-lead calm"><span class="mdi mdi-weather-lightning"></span>' + (has(L.last_ts) ? 'No strikes today' : 'No strikes detected') + '</div>';
    if (has(L.last_ts)) {
      var bits = [];
      if (has(L.distance)) bits.push('<b>' + Number(L.distance).toFixed(1) + ' mi</b> away');
      bits.push(strikeWhen(L.last_ts, P.now));
      s += '<div class="aqrow"><span class="ak">Last strike</span><span class="av">' + '<span>' + bits.join(MID + '</span> <span>') + '</span></span></div>';
    }
    if (has(L.last_hour) && (n > 0 || L.last_hour > 0)) s += '<div class="aqrow"><span class="ak">Last hour</span><span class="av">' + (L.last_hour ? '<b>' + plural(L.last_hour, 'strike') + '</b>' : 'no strikes') + '</span></div>';
    s += strikeMapHTML(state.strikes);
    setHTML('lightning', s);
  }

  // Strike map (network strikes from Blitzortung through Home Assistant, /api/v1/strikes): drawn
  // inside the card only while a strike of the last hour is within near_mi; otherwise a hint line.
  // Feed unavailable: nothing at all (the card is as before). ?strikes=test draws invented strikes.
  var STRIKE_TEST = /(^|[?&])strikes=test(&|$)/.test(location.search);
  function strikeCol(age) { return age <= 300 ? '#FEF9C3' : (age <= 1200 ? '#FB923C' : '#A33A32'); }
  function strikeMapHTML(D) {
    if (!D || !D.available) return '';
    if (!D.show_map) return '<div class="lt-hint">Map appears when strikes are within ' + Math.round(D.near_mi) + ' mi</div>';
    var box = $('lightning'), W = Math.max(260, Math.round((box && box.clientWidth) || 360));
    var H = Math.round(Math.min(380, Math.max(320, W * 0.95)));
    var k = (H / 2 - 10) / 43, cx = W / 2, cy = H / 2 + 6, n = 0;
    function X(m) { return cx + m * k; } function Y(m) { return cy - m * k; }
    function f(v) { return Math.round(v * 10) / 10; }
    var o = '<svg class="lt-svg" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="Map of lightning strikes near home" xmlns="http://www.w3.org/2000/svg">';
    o += '<rect width="' + W + '" height="' + H + '" fill="#0c1117"/>';
    [[10, '10 mi'], [25, '25 mi']].forEach(function (r) {
      var R = r[0] * k, a = Math.PI / 6;  // ring labels east-north-east, clear of the town labels
      o += '<circle cx="' + f(cx) + '" cy="' + f(cy) + '" r="' + f(R) + '" fill="none" stroke="rgba(255,255,255,.22)" stroke-width="1"/>';
      o += '<text x="' + f(cx + R * Math.cos(a) + 4) + '" y="' + f(cy - R * Math.sin(a) - 4) + '" class="lt-t">' + r[1] + '</text>';
    });
    o += '<text x="' + (W - 14) + '" y="20" text-anchor="middle" class="lt-t" font-weight="700">N</text><path d="M' + (W - 14) + ' 25 l-4 8 h8 z" fill="rgba(255,255,255,.4)"/>';
    (D.strikes || []).forEach(function (p) {
      var x = X(p.east_mi), y = Y(p.north_mi), fresh = p.age_s <= 300, r = fresh ? 5 : 4;
      if (x < 4 || x > W - 4 || y < 4 || y > H - 4) return;
      n++;
      if (fresh) o += '<circle cx="' + f(x) + '" cy="' + f(y) + '" r="8" fill="rgba(254,249,195,.16)"/>';
      o += '<path d="M' + f(x - r) + ' ' + f(y) + ' h' + 2 * r + ' M' + f(x) + ' ' + f(y - r) + ' v' + 2 * r + '" stroke="' + strikeCol(p.age_s) + '" stroke-width="2.2" stroke-linecap="round"/>';
    });
    // Town labels: west of home to the left of the dot, east to the right; if that leaves the map
    // or hits a label already placed (or Home), try the other side, then above, then below.
    var boxes = [[cx - 18, cy + 18, cx + 18, cy + 33]];  // the Home label
    function hits(b) { return b[0] < 4 || b[2] > W - 4 || b[1] < 4 || b[3] > H - 4 || boxes.some(function (q) { return b[0] < q[2] && b[2] > q[0] && b[1] < q[3] && b[3] > q[1]; }); }
    (D.towns || []).forEach(function (t) {
      var x = X(t.east_mi), y = Y(t.north_mi);
      if (x < 4 || x > W - 4 || y < 4 || y > H - 4) return;
      var w = t.name.length * 7.6, tries = [['end', x - 6, y + 5], ['start', x + 6, y + 5], ['middle', x, y - 8], ['middle', x, y + 20]];
      if (t.east_mi >= 0) tries = [tries[1], tries[0], tries[2], tries[3]];
      var pick = null;
      tries.some(function (c) {
        var l = c[0] === 'end' ? c[1] - w : (c[0] === 'middle' ? c[1] - w / 2 : c[1]), b = [l, c[2] - 14, l + w, c[2] + 4];
        if (hits(b)) return false;
        pick = c; boxes.push(b); return true;
      });
      o += '<circle cx="' + f(x) + '" cy="' + f(y) + '" r="2" fill="rgba(255,255,255,.35)"/>';
      if (pick) o += '<text x="' + f(pick[1]) + '" y="' + f(pick[2]) + '" text-anchor="' + pick[0] + '" class="lt-town">' + esc(t.name) + '</text>';
    });
    o += '<circle cx="' + f(cx) + '" cy="' + f(cy) + '" r="12" fill="#0c1117" stroke="rgba(255,255,255,.7)" stroke-width="1.5"/>';
    o += '<path d="M' + f(cx - 6) + ' ' + f(cy + 5) + ' v-6 l6 -5 l6 5 v6 z" fill="#e8e8e8"/>';
    o += '<text x="' + f(cx) + '" y="' + f(cy + 30) + '" text-anchor="middle" class="lt-home">Home</text></svg>';
    return '<div class="lt-map">' + o +
      '<div class="lt-count">' + (D.test ? 'Test: ' : '') + plural(n, 'strike') + ' on map</div>' +
      '<div class="lt-legend"><span><i style="background:#FEF9C3"></i>last 5 min</span><span><i style="background:#FB923C"></i>5-20 min</span><span><i style="background:#A33A32"></i>20-60 min</span></div>' +
      '<div class="lt-credit">Strike positions: Blitzortung.org and contributors<br>Distance: your station</div></div>';
  }
  function loadStrikes() {
    return get('/api/v1/strikes' + (STRIKE_TEST ? '?test=1' : '')).then(function (D) { state.strikes = D; }, function () { state.strikes = null; })
      .then(function () { if (state.page) renderLightning(state.page); });
  }
  var strikeResize = 0;
  window.addEventListener('resize', function () {
    clearTimeout(strikeResize);
    strikeResize = setTimeout(function () { if (state.page && state.strikes && state.strikes.show_map) renderLightning(state.page); }, 200);
  });

  function renderForecast(P) {
    renderTicker(P); renderWarnings(P); renderCondition(P); renderTonight(P); renderHourly(P); renderDaily(P); renderAir(P); renderMoon(P);
  }

  /* ---- radar and streams (set once) ---- */
  function renderOnce(P) {
    if (P.radar_url && !$('radar').querySelector('iframe')) {
      var f = document.createElement('iframe');
      f.src = P.radar_url; f.title = 'Radar'; f.loading = 'lazy';
      f.setAttribute('referrerpolicy', 'no-referrer');
      $('radar').insertBefore(f, $('radar').firstChild);
      var n = $('radar-note'); if (n) n.remove();
    }
    var streams = P.streams || [];
    if (!streams.length) { $('streams').style.display = 'none'; $('sp-streams').style.display = 'none'; }
    else if (!$('streams').childElementCount) {
      $('streams').innerHTML = streams.map(function (s) {
        var badge = s.always ? '<span class="badge pin">&#9679; 24/7<span class="long"> &mdash; TAP TO OPEN</span></span>' : '<span class="badge off">TAP TO OPEN</span>';
        return '<a class="card stream" href="' + esc(s.url) + '" target="_blank" rel="noopener"><span class="mdi mdi-youtube"></span><span class="nm">' + esc(s.name) + '</span>' + badge + '</a>';
      }).join('');
    }
    $('f-start').textContent = dayLabel(P.station_start) + ', ' + P.station_start.slice(0, 4);
  }

  /* ---- special (storm) display ---- */
  // Shown instead of the normal layout while page.special has an alert not yet sent back with
  // "back to the normal page" (static/special-rules.js). ?storm=test shows the labelled sample.
  // Silent: no sound, nothing sent anywhere, no other page is changed.
  var TEST = /(^|[?&])storm=test(&|$)/.test(location.search);
  var DKEY = 'almanac.special.dismissed';
  var memDismissed = [];
  function readDismissed() {
    if (TEST) return memDismissed;
    try { var v = JSON.parse(localStorage.getItem(DKEY) || '[]'); return Array.isArray(v) ? v : []; } catch (e) { return memDismissed; }
  }
  function writeDismissed(list) {
    memDismissed = list;
    if (TEST) return;
    try { localStorage.setItem(DKEY, JSON.stringify(list)); } catch (e) { /* storage blocked: kept until reload */ }
  }
  function untilWord(ts, now) {
    var sameDay = parts(ts, { day: 'numeric' }).day === parts(now, { day: 'numeric' }).day && ts - now < 86400;
    return 'until ' + (sameDay ? '' : weekday(ts) + ' ') + clock(ts);
  }
  function spTicker(P, al) {
    var c = P.current, lines = [];
    if (P.special.test) lines.push('TEST - NOT A REAL ALERT');
    al.forEach(function (a) { lines.push((a.event + fromWord(a, P.now)).toUpperCase() + (a.ends ? ' ' + untilWord(a.ends, P.now).toUpperCase() : '')); });
    if (!P.stale.stale || P.stale.why === 'temperature') {
      if (has(c.wind_gust) && c.wind_gust > 0) lines.push('GUSTS ' + Math.round(c.wind_gust) + ' MPH' + (c.wind_dir_name ? ' FROM ' + c.wind_dir_name : ''));
      if (has(c.rain_rate) && c.rain_rate > 0) lines.push('RAIN ' + Number(c.rain_rate).toFixed(2) + ' IN/H');
      if (c.pressure_trend && c.pressure_trend.word && c.pressure_trend.word !== 'steady') lines.push('PRESSURE ' + String(c.pressure_trend.word).toUpperCase());
    }
    P.yard_warnings.forEach(function (w) { lines.push(w.ticker || 'YOUR YARD: ' + String(w.text).toUpperCase()); });
    var box = $('sp-ticker'), track = $('sp-track'), sep = '  •  ', key = lines.join('|');
    if (track.getAttribute('data-k') === key && box.offsetWidth) return;
    track.setAttribute('data-k', key);
    function run(text, hidden) { return '<span class="run"' + (hidden ? ' aria-hidden="true"' : '') + '>' + esc(text).replace(/ {2}/g, '&nbsp;&nbsp;') + '</span>'; }
    track.classList.remove('move');
    track.innerHTML = run(lines.join(sep));
    if (track.scrollWidth <= box.clientWidth - 12) return;
    var unit = lines.join(sep) + sep;
    track.innerHTML = run(unit) + run(unit, true);
    track.style.setProperty('--dur', Math.max(24, Math.round(unit.length * 0.55)) + 's');
    track.classList.add('move');
  }
  function spBanner(P, al) {
    var a = al[0], test = !!a.test;
    var s = '<span class="mdi mdi-' + esc(a.icon) + ' big"></span><div class="grow">' +
      '<div style="display:flex;align-items:baseline;gap:16px;flex-wrap:wrap"><span class="ev">' + esc(String(a.event).toUpperCase()) + '</span>' +
      (a.ends || fromWord(a, P.now) ? '<span class="until">' + esc((fromWord(a, P.now) + (a.ends ? ' ' + untilWord(a.ends, P.now) : '')).trim()) + '</span>' : '') + '</div>' +
      (a.line ? '<div class="ins">' + esc(a.line) + '</div>' : '') +
      (a.area ? '<div class="wh">' + esc(a.area) + '</div>' : '');
    if (al.length > 1) {
      s += '<div class="also">' + al.slice(1).map(function (b, i) {
        return '<button class="sp-btn" type="button" data-full="' + (i + 1) + '"><span class="mdi mdi-alert"></span>also ' + esc(b.event) + fromWord(b, P.now) + (b.ends ? ' ' + esc(untilWord(b.ends, P.now)) : '') + '</button>';
      }).join('') + '</div>';
    }
    s += '</div><div class="side">' + (test ? '<span class="tag test">TEST &mdash; not a real alert</span>' : '<span class="tag rd">Area &middot; National Weather Service</span>') +
      '<button class="sp-btn" type="button" data-full="0"><span class="mdi mdi-chevron-down"></span>Full alert text</button>' +
      '<button class="sp-btn" type="button" data-back="1"><span class="mdi mdi-arrow-left"></span>back to normal page</button></div>';
    setHTML('sp-banner', s);
  }
  var fullOpen = null;
  function spFull(i) {
    var P = state.page, al = P && P.special.alerts, e = $('sp-full');
    if (i === null || !al || !al[i] || (fullOpen === i && arguments[1] !== 'keep')) { fullOpen = null; e.hidden = true; e.innerHTML = ''; return; }
    var a = al[i]; fullOpen = i;
    e.innerHTML = '<div class="ctitle"><span class="t">' + esc(String(a.event).toUpperCase()) + '</span>' + (a.test ? '<span class="tag test">TEST &mdash; not a real alert</span>' : '<span class="tag ar">National Weather Service</span>') + '</div>' +
      (a.headline ? '<div class="hd">' + esc(a.headline) + '</div>' : '') +
      (a.description ? '<div class="tx">' + esc(a.description) + '</div>' : '') +
      (a.instruction ? '<div class="in">' + esc(a.instruction) + '</div>' : '') +
      (a.area ? '<div class="ar">' + esc(a.area) + '</div>' : '') +
      '<div style="text-align:center;padding-top:10px"><button class="sp-btn" type="button" data-full="close" style="border-color:rgba(255,255,255,.25)"><span class="mdi mdi-chevron-up"></span>Close the full text</button></div>';
    e.hidden = false;
  }
  function spNow(P) {
    var c = P.current, stale = P.stale.stale && P.stale.why !== 'temperature';  // the other values are from now
    var t = $('sp-temp');
    t.innerHTML = has(c.temp) && !stale ? Math.round(c.temp) + '<span>' + DEG + 'F</span>' : DASH;
    t.style.color = has(c.temp) && !stale ? tb(c.temp) : '#9aa0a6';
    var w;
    if (!has(c.wind_speed) || stale) w = '<div class="v">' + DASH + '</div>';
    else {
      w = '<div class="v">' + Math.round(c.wind_speed) + ' <small>mph</small> ' +
        (c.wind_speed > 0 && c.wind_dir_name ? '<span class="mdi mdi-navigation" style="display:inline-block;transform:rotate(' + ((c.wind_dir + 180) % 360) + 'deg);font-size:26px;color:#2dd4bf"></span>' + ' <span class="dir">from ' + c.wind_dir_name + '</span>' : '<span class="dir">calm</span>') + '</div>';
    }
    w += '<div class="g">gust <b>' + (has(c.wind_gust) && !stale ? Math.round(c.wind_gust) : DASH) + '</b> mph</div>';
    setHTML('sp-wind', w);
    setHTML('sp-rain', has(c.rain_rate) && !stale ? Number(c.rain_rate).toFixed(2) + ' in/h' : DASH);
    var pt = c.pressure_trend, ps = has(c.pressure) ? Number(c.pressure).toFixed(2) : DASH;
    if (pt && has(c.pressure)) {
      var col = pt.arrow === 'down' ? '#F87171' : pt.arrow === 'up' ? '#86EFAC' : '#cfd3d8';
      var ar = pt.arrow === 'down' ? '&#8600;' : pt.arrow === 'up' ? '&#8599;' : '&#8594;';
      ps += ' <span style="color:' + col + ';font-size:1rem">' + ar + ' ' + esc(pt.word) + '</span>';
    }
    setHTML('sp-press', ps);
    var where = (P.place ? esc(P.place) + MID : '') + (P.reading_ts ? 'reading at ' + clock(P.reading_ts) : '');
    if (P.stale.why) where = '<span style="color:#FCD34D">' + silentText(P) + '</span>';
    setHTML('sp-place', where);
  }
  function spYard(P) {
    var e = $('sp-yard');
    if (!P.yard_warnings.length) { e.hidden = true; e.innerHTML = ''; return; }
    var y = '<span class="wl">YOUR YARD</span>';
    P.yard_warnings.forEach(function (w) {
      y += '<span class="chip" style="background:' + (LEVEL[w.level] || LEVEL.notice) + '"><span class="mdi mdi-' + w.icon + '" style="color:#fff"></span><span class="x" style="color:#fff">' + esc(w.text) + '</span></span>';
    });
    e.innerHTML = y; e.hidden = false;
  }
  // Tonight's frost risk and blanket lines: the Tonight card draws them, this card takes the lines
  // it drew, so the two can never say different things.
  function spTonight(P) {
    renderTonight(P);
    var night = $('tonight'), tag = $('tonight-tag'), e = $('sp-tonight');
    function all(sel) { return Array.prototype.map.call(night.querySelectorAll(sel), function (x) { return x.outerHTML; }).join(''); }
    if (!e) {
      e = document.createElement('div'); e.id = 'sp-tonight'; e.className = 'card';
      $('sp-yard').parentNode.insertBefore(e, $('sp-yard'));
    }
    e.innerHTML = '<div class="ctitle"><span class="t">TONIGHT</span><span class="' + tag.className + '">' + esc(tag.textContent) + '</span></div>' +
      '<div class="sp-lines' + (night.querySelector('.oldfc') ? ' oldfc' : '') + '">' + (all('.pill') + all('.fcnote') || '<span class="quiet nb">' + DASH + '</span>') + '</div>';
  }
  function spMini(P) {
    var H = P.last_hour || [], L = 40, R = 464, T = 14, B = 180, o = '';
    var gs = H.map(function (h) { return h.gust; }).filter(has), rs = H.map(function (h) { return h.rain_rate; }).filter(has);
    var gmax = gs.length ? Math.max.apply(null, gs) : 0, rmax = rs.length ? Math.max.apply(null, rs) : 0;
    var gTop = Math.max(10, Math.ceil(gmax / 10) * 10), rTop = Math.max(0.1, Math.ceil(rmax * 10) / 10);
    function y(v) { return B - (v / gTop) * (B - T); }
    function yr(v) { return B - (v / rTop) * (B - T); }
    function rl(v) { var s = v >= 1 || v === 0 ? String(+v.toFixed(2)) : v.toFixed(2).replace(/^0/, ''); return s; }
    [0, gTop / 2, gTop].forEach(function (v) { o += '<line x1="' + L + '" x2="' + R + '" y1="' + y(v) + '" y2="' + y(v) + '" stroke="rgba(255,255,255,.1)"/><text x="' + (L - 6) + '" y="' + (y(v) + 5) + '" text-anchor="end" font-size="15" fill="#9aa0a6">' + (+v.toFixed(1)) + '</text>'; });
    [0, rTop / 2, rTop].forEach(function (v) { o += '<text x="' + (R + 16) + '" y="' + (yr(v) + 5) + '" font-size="15" fill="#7DD3FC">' + rl(v) + '</text>'; });
    function x(i) { return R - (11 - i + 0.5) * (R - L) / 12; }  // a 5-minute step's middle
    H.forEach(function (h, i) {
      if (has(h.rain_rate) && h.rain_rate > 0) o += '<rect x="' + (x(i) - 9).toFixed(1) + '" y="' + yr(h.rain_rate).toFixed(1) + '" width="18" height="' + (B - yr(h.rain_rate)).toFixed(1) + '" rx="3" fill="rgba(125,211,252,.55)"/>';
    });
    var seg = [], segs = [];
    H.forEach(function (h, i) { if (has(h.gust)) seg.push(x(i).toFixed(1) + ',' + y(h.gust).toFixed(1)); else if (seg.length) { segs.push(seg); seg = []; } });
    if (seg.length) segs.push(seg);
    segs.forEach(function (s) {
      o += s.length > 1 ? '<polyline fill="none" stroke="#2dd4bf" stroke-width="3" stroke-linejoin="round" points="' + s.join(' ') + '"/>' : '';
    });
    var lastI = -1, peakI = -1;
    H.forEach(function (h, i) { if (has(h.gust)) { lastI = i; if (peakI < 0 || h.gust > H[peakI].gust) peakI = i; } });
    if (lastI >= 0) o += '<circle cx="' + x(lastI).toFixed(1) + '" cy="' + y(H[lastI].gust).toFixed(1) + '" r="5" fill="#2dd4bf"/>';
    if (peakI >= 0 && H[peakI].gust > 0) o += '<text x="' + x(peakI).toFixed(1) + '" y="' + (y(H[peakI].gust) - 10).toFixed(1) + '" text-anchor="middle" font-size="15" font-weight="700" fill="#e8843a">' + Math.round(H[peakI].gust) + '</text>';
    if (!gs.length && !rs.length) o += '<text x="' + ((L + R) / 2) + '" y="' + ((T + B) / 2) + '" text-anchor="middle" font-size="15" fill="#9aa0a6">no station readings in the last hour</text>';
    ['-60', '-45', '-30', '-15', 'now'].forEach(function (t, i) { o += '<text x="' + (L + i * (R - L) / 4) + '" y="' + (B + 28) + '" text-anchor="middle" font-size="15" fill="#9aa0a6">' + t + '</text>'; });
    $('sp-mini').innerHTML = o;
  }
  function spSix(P) {
    var F = P.forecast, rows = (F.hourly || []).slice(0, 6);
    if (!rows.length) { setHTML('sp-six', fcNote(F.state, P.now, 'forecast') || '<span class="quiet nb">' + DASH + '</span>'); return; }
    var s = '<div class="' + (F.state.state === 'old' ? 'oldfc' : '') + '">';
    rows.forEach(function (h) {
      var pop = has(h.pop) ? Math.round(h.pop) : 0;
      var wd = has(h.gust) ? 'gust ' + Math.round(h.gust) : has(h.wind) ? 'wind ' + Math.round(h.wind) : DASH;
      if ((has(h.gust) || has(h.wind)) && h.wind_dir) wd += ' ' + esc(h.wind_dir);
      s += '<div class="hrow"><div class="tm">' + esc(h.label) + '</div><span class="mdi mdi-' + esc(h.icon) + ' ic" style="color:#cfd3d8" title="' + esc(h.short) + '"></span>' +
        '<div class="tv">' + deg(h.temp) + '</div><div class="bar"><i style="width:' + pop + '%"></i></div><div class="pc">' + pop + '%</div><div class="wd">' + wd + '</div></div>';
    });
    s += '</div>' + fcNote(F.state, P.now, 'forecast');
    setHTML('sp-six', s);
  }
  function spOnce(P) {
    if (P.radar_marker_url && !$('sp-radar').querySelector('iframe')) {
      var f = document.createElement('iframe');
      f.src = P.radar_marker_url; f.title = 'Radar during the warning';
      f.setAttribute('referrerpolicy', 'no-referrer');
      $('sp-radar').insertBefore(f, $('sp-radar').firstChild);
      var n = $('sp-radar-note'); if (n) n.remove();
    }
    if (!$('sp-streams').childElementCount && $('streams').childElementCount) $('sp-streams').innerHTML = $('streams').innerHTML;
  }
  function spDrop() {  // leaving the special display: stop the second radar
    var f = $('sp-radar').querySelector('iframe'); if (f) f.remove();
    fullOpen = null; $('sp-full').hidden = true;
  }
  function renderSpecial(P) {
    var S = P.special || { alerts: [] }, d = SpecialRules.decide(S.alerts, readDismissed());
    writeDismissed(d.dismissed);
    var on = d.show;
    var was = document.body.classList.contains('sp-on');
    document.body.classList.toggle('sp-on', on);
    $('special').hidden = !on;
    if (!on) { if (was) spDrop(); return; }
    if (!was) window.scrollTo(0, 0);
    $('sp-test').hidden = !S.test;
    spOnce(P); spTicker(P, S.alerts); spBanner(P, S.alerts); spNow(P); spTonight(P); spYard(P); spMini(P); spSix(P);
    if (fullOpen !== null) spFull(fullOpen < S.alerts.length ? fullOpen : null, 'keep');
  }
  $('special').addEventListener('click', function (ev) {
    var b = ev.target.closest('[data-full]');
    if (b) { var v = b.getAttribute('data-full'); spFull(v === 'close' ? null : +v); return; }
    if (ev.target.closest('[data-back]')) { spBack(); return; }
    if (ev.target.closest('#sp-ticker')) spFull(fullOpen === null ? 0 : null);
  });
  $('sp-back').remove();  // the way back is in the banner, on the first screen, not below the cards
  function spBack() {
    var P = state.page; if (!P) return;
    writeDismissed(SpecialRules.dismiss(P.special.alerts));
    renderSpecial(P); renderWarnings(P);
  }
  function spReopen() {
    writeDismissed([]);
    if (state.page) { renderSpecial(state.page); renderWarnings(state.page); }
  }

  /* ---- is what the page shows still current? ---- */
  function isOld() { return !!state.fail || Date.now() - state.fetchedAt > OLD_MS; }
  function oldText() {
    var since = dayClock(state.page.now).replace(/ /g, '\u00a0');  // the last good answer, by Almanac's own clock
    if (state.fail === 'signin') return 'last update ' + since + MID + '<a href="" data-signin="1">Sign in again</a>';
    if (state.fail) return 'Almanac not answering since ' + since;
    return 'last update ' + since + ', checking now';
  }
  // a warning past its end time is not in force any more, whether or not Almanac answers
  function dropEnded() {
    var P = state.page, A = P.alerts, S = P.special, T = P.ticker;
    var now = P.now + Math.max(0, Date.now() - state.fetchedAt) / 1000;
    var active = SpecialRules.inForce(A.active, now), shown = SpecialRules.inForce(S.alerts, now);
    if (active.length === A.active.length && shown.length === S.alerts.length) return;
    var ends = T.ends || [];  // the ticker's first lines are the alerts, in this order
    T.lines = T.lines.filter(function (line, i) { return !ends[i] || ends[i] > now; });
    T.ends = ends.filter(function (e) { return !e || e > now; });
    if (!T.lines.length) T.lines = [DASH];
    T.storm = active.length > 0;
    A.active = active; A.dropped = true; S.alerts = shown;
    renderTicker(P); renderSpecial(P); renderWarnings(P);
  }
  var SILENT = { station: 'station not heard', outdoor: 'outdoor sensors not heard', temperature: 'no outdoor temperature', saving: 'Almanac cannot save readings' };
  function silentText(P) {
    var t = P.stale.since;
    return SILENT[P.stale.why] + (t ? ' since ' + clock(t) + (P.now - t > 86400 ? ' ' + monthDay(t) : '') : ' yet');
  }
  function renderUpdated() {
    var P = state.page, e = $('h-upd');
    if (!P) {
      if (state.fail === 'signin') e.innerHTML = '<a href="" data-signin="1">Sign in again</a>';
      else if (state.fail) e.textContent = 'Almanac is not answering';
      return;
    }
    var st = P.stale, old = isOld(), icon = '<span class="mdi mdi-alert-circle-outline"></span> ';
    document.body.classList.toggle('old', old);
    document.body.classList.toggle('stale', !!st.stale);
    dropEnded();
    if (old) { e.className = 'u stale'; e.innerHTML = icon + oldText(); }
    else if (st.why) { e.className = 'u stale'; e.innerHTML = icon + silentText(P); }
    else {
      var age = (st.age_s || 0) + Math.round((Date.now() - state.fetchedAt) / 1000);
      e.className = 'u';
      e.textContent = 'updated ' + (age < 90 ? age + ' s' : Math.round(age / 60) + ' min') + ' ago';
    }
    var line = $('sp-old');  // the same line on the storm display, above the banner
    if (!line && old) {
      line = document.createElement('div'); line.id = 'sp-old'; line.className = 'fcnote';
      $('special').insertBefore(line, $('sp-banner'));
    }
    if (line) { line.hidden = !old; line.innerHTML = old ? icon + oldText() : ''; }
  }

  function get(url) {
    var ac = new AbortController(), timer = setTimeout(function () { ac.abort(); }, LIMIT_MS);
    return fetch(url, { cache: 'no-store', signal: ac.signal }).then(function (r) {
      if (!r.ok) { var err = new Error(url + ' ' + r.status); err.status = r.status; throw err; }
      return r.json();
    }).then(function (v) { clearTimeout(timer); return v; }, function (err) { clearTimeout(timer); throw err; });
  }

  function chartNote(text) {
    var e = $('c-note'), svg = $('tchart');
    svg.classList.toggle('oldfc', !!text);
    if (!e && text) { e = document.createElement('div'); e.id = 'c-note'; e.className = 'fcnote'; svg.parentNode.insertBefore(e, svg); }
    if (e) { e.hidden = !text; e.textContent = text; }
  }
  // a chart request that fails marks the chart only: the rest of the page came by itself
  function loadChart() {
    var r = state.range;
    return get('/api/v1/page/chart?range=' + r).then(function (Ch) {
      if (Ch.range !== state.range) return;
      state.chart = Ch; renderChart(Ch); chartNote('');
    }).catch(function (err) {
      if (r !== state.range) return;
      if (state.chart && state.chart.range === r) chartNote('chart from ' + dayClock(state.chart.end));
      else { $('tchart').innerHTML = ''; chartNote('chart did not load'); }
      console.warn(err);
    });
  }

  function load() {
    var ask = ++state.asks;
    state.askedAt = Date.now();
    loadStrikes();
    return get('/api/v1/page' + (TEST ? '?storm=test' : '')).then(function (P) {
      if (ask !== state.asks) return;
      TZ = P.tz || TZ;
      state.page = P; state.fetchedAt = Date.now(); state.fail = null;
      renderOnce(P); renderBand(P); renderRose(P.wind, P.current); renderRain(P.rain); renderPast(P.past); renderLightning(P); renderForecast(P); renderSpecial(P);
      setHTML('c-sunl', 'sunlight now ' + (has(P.current.solar_radiation) ? Math.round(P.current.solar_radiation) + ' W/m²' : DASH));
      renderUpdated();
      loadChart();
    }).catch(function (err) {
      if (ask !== state.asks) return;
      state.fail = err.status === 401 ? 'signin' : 'down';
      renderUpdated();
      console.warn(err);
    });
  }
  // back from sleep, or shown again: old numbers grey at once, then a fresh request
  function wake() {
    if (document.visibilityState === 'hidden') return;
    renderUpdated();
    if (Date.now() - state.askedAt > (state.fail ? 5000 : 60000)) load();
  }

  $('ranges').addEventListener('click', function (ev) {
    var b = ev.target.closest('button[data-r]'); if (!b) return;
    state.range = b.getAttribute('data-r');
    Array.prototype.forEach.call(this.querySelectorAll('button'), function (x) { x.classList.toggle('on', x === b); });
    loadChart();
  });
  $('w-area').parentNode.addEventListener('click', function (ev) {
    var b = ev.target.closest('[data-alert]'); if (b) showAlert(+b.getAttribute('data-alert'));
    if (ev.target.closest('[data-sp-open]')) spReopen();
  });
  $('ticker').addEventListener('click', function () { if (state.page && state.page.alerts.active.length) showAlert(0); });
  document.addEventListener('click', function (ev) {  // a reload lets a sign-in in front of the app start again
    if (ev.target.closest('[data-signin]')) { ev.preventDefault(); location.reload(); }
  });
  // tapping a reading opens its own history (the innermost one: the pressure line inside the air box)
  function openReading(ev) {
    var e = ev.target.closest('[data-read]');
    if (!e || ev.target.closest('a,button') || (ev.type === 'keydown' && ev.key !== 'Enter')) return;
    location.href = '/past#readings/' + e.getAttribute('data-read');
  }
  document.addEventListener('click', openReading);
  document.addEventListener('keydown', openReading);
  document.addEventListener('visibilitychange', wake);
  ['pageshow', 'online', 'focus'].forEach(function (t) { window.addEventListener(t, wake); });
  load();
  setInterval(load, 60000);
  setInterval(renderUpdated, 5000);
})();
