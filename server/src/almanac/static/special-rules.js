/* Almanac special display: when "back to the normal page" holds. Plain functions, used by
   weather.js in the page and by the tests under node.

   Each alert the server sends in page.special.alerts has ``keys``: its own id plus the ids of the
   earlier versions it updates. Going back to the normal page remembers every key on screen. The
   special display comes back only for an alert none of whose keys is remembered (a NEW alert),
   not for an update of one already seen. Keys of alerts that have ended are forgotten. */
(function (root) {
  'use strict';

  function keysOf(a) { return (a.keys && a.keys.length) ? a.keys : [a.id]; }

  // -> {show: bool, dismissed: remembered keys still in force}
  function decide(alerts, dismissed) {
    var now = {};
    alerts.forEach(function (a) { keysOf(a).forEach(function (k) { now[k] = true; }); });
    var kept = (dismissed || []).filter(function (k) { return now[k]; });
    var fresh = alerts.filter(function (a) {
      return !keysOf(a).some(function (k) { return kept.indexOf(k) >= 0; });
    });
    return { show: fresh.length > 0, dismissed: kept };
  }

  // the keys to remember when someone goes back to the normal page
  function dismiss(alerts) {
    var out = [];
    alerts.forEach(function (a) { keysOf(a).forEach(function (k) { if (out.indexOf(k) < 0) out.push(k); }); });
    return out;
  }

  // the alerts still in force at ``now`` (epoch seconds); one without an end time stays
  function inForce(alerts, now) {
    return alerts.filter(function (a) { return !a.ends || a.ends > now; });
  }

  var api = { decide: decide, dismiss: dismiss, inForce: inForce };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.SpecialRules = api;
})(this);
