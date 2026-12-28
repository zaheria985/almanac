/* Loading for the past-weather page: what is on screen, how old it is, and whether the last try
   failed; and which hours the hourly table shows. Plain functions, used by past.js in the page and
   by the tests under node. */
(function (root) {
  'use strict';
  var LIVE = 55, KEEP = 600;  // seconds before a tab is fetched again: LIVE_TABS, the others
  var LIVE_TABS = ['readings', 'today', 'station'];

  // o: url(tab), get(url) -> promise, draw(tab, data), say(asOf, error), now() in seconds
  function make(o) {
    var cache = {}, drawn = {}, tab = null, failed = null;
    function old(t) { var c = cache[o.url(t)]; return !c || o.now() - c.at >= (LIVE_TABS.indexOf(t) >= 0 ? LIVE : KEEP); }
    function say() { o.say(tab in drawn ? drawn[tab] : null, failed); }
    function draw(t, c) { drawn[t] = c.at; o.draw(t, c.data); }
    function load(t) {
      var u = o.url(t);
      // a late answer to an earlier pick (another tab, date or range) is kept but not drawn
      function wanted() { return t === tab && o.url(t) === u; }
      return o.get(u).then(function (data) {
        var c = cache[u] = { data: data, at: o.now() };
        if (wanted()) { failed = null; draw(t, c); say(); }
      }).catch(function (e) { if (wanted()) { failed = e; say(); } });
    }
    return {
      show: function (t) {
        tab = t; failed = null;
        var c = cache[o.url(t)];
        if (c) draw(t, c);
        say();
        return old(t) ? load(t) : Promise.resolve();
      },
      // every minute: fetch again what is old or did not load
      tick: function () { return tab && (failed || old(tab)) ? load(tab) : Promise.resolve(); }
    };
  }

  // every second hour, and any hour between them that had rain, so no rain is left out
  function tableRows(rows, hourOf) {
    return rows.filter(function (r) { return hourOf(r) % 2 === 0 || r.rain >= 0.005; });
  }

  var api = { make: make, tableRows: tableRows };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.PastLoad = api;
})(this);
