/* Almanac: placing the temperature chart's labels (high, low, "32 freezing") so they never
   overlap each other, the markers or the axis labels. Pure functions, no page access, so the
   server tests can run it under node (tests/test_chart_labels.py). */
(function (root) {
  'use strict';
  var CHAR_W = 7.6;   // a 13 px weight-800 character, rounded up (Roboto is narrower)
  var ASC = 11, DESC = 4;  // text box above and below the baseline, with a little air

  function textWidth(text) { return String(text).length * CHAR_W; }

  // the box of a text at baseline point (x, y) with SVG text-anchor ``anchor``
  function box(x, y, w, anchor) {
    var x1 = anchor === 'middle' ? x - w / 2 : anchor === 'end' ? x - w : x;
    return { x1: x1, x2: x1 + w, y1: y - ASC, y2: y + DESC };
  }

  function overlap(a, b) {
    var w = Math.min(a.x2, b.x2) - Math.max(a.x1, b.x1), h = Math.min(a.y2, b.y2) - Math.max(a.y1, b.y1);
    return w > 0 && h > 0 ? w * h : 0;
  }

  // slide a candidate sideways to stay inside the bounds; null when it cannot fit up and down
  function fit(c, w, bounds) {
    var b = box(c.x, c.y, w, c.anchor);
    if (b.y1 < bounds.y1 || b.y2 > bounds.y2) return null;
    var dx = 0;
    if (b.x1 < bounds.x1) dx = bounds.x1 - b.x1;
    else if (b.x2 > bounds.x2) dx = bounds.x2 - b.x2;
    return { x: c.x + dx, y: c.y, anchor: c.anchor, cost: c.cost + Math.abs(dx) / 40, box: { x1: b.x1 + dx, x2: b.x2 + dx, y1: b.y1, y2: b.y2 } };
  }

  // Candidate spots around a marker at (px, py): preferred side first.
  function aroundPoint(px, py, prefer) {
    var below = [{ x: px, y: py + 19, anchor: 'middle', cost: 0 }, { x: px, y: py + 34, anchor: 'middle', cost: 3 }];
    var above = [{ x: px, y: py - 10, anchor: 'middle', cost: 0 }, { x: px, y: py - 25, anchor: 'middle', cost: 3 }];
    var side = [{ x: px + 9, y: py + 5, anchor: 'start', cost: 1 }, { x: px - 9, y: py + 5, anchor: 'end', cost: 1 }];
    var first = prefer === 'below' ? below : above, second = prefer === 'below' ? above : below;
    second = second.map(function (c) { return { x: c.x, y: c.y, anchor: c.anchor, cost: c.cost + 2 }; });
    return first.concat(side, second);
  }

  // Candidate spots for the freezing line's label at height y, between x = left and right.
  function alongLine(y, left, right) {
    return [
      { x: left + 4, y: y - 5, anchor: 'start', cost: 0 },
      { x: left + 4, y: y + 15, anchor: 'start', cost: 1 },
      { x: right - 4, y: y - 5, anchor: 'end', cost: 2 },
      { x: right - 4, y: y + 15, anchor: 'end', cost: 3 },
      { x: (left + right) / 2, y: y - 5, anchor: 'middle', cost: 4 },
      { x: (left + right) / 2, y: y + 15, anchor: 'middle', cost: 5 }
    ];
  }

  /* items: [{ text, cands: [{x, y, anchor, cost}] }]; bounds: {x1, x2, y1, y2} (the plot area:
     the axis labels sit outside it); obstacles: [{x1, x2, y1, y2, weight}] (markers, lines).
     Tries every combination (a few hundred at most) and keeps the cheapest, where any overlap
     costs far more than a less preferred side. Returns one {x, y, anchor, box} per item, or
     null for an item with no spot inside the bounds. */
  function placeLabels(items, bounds, obstacles) {
    obstacles = obstacles || [];
    var opts = items.map(function (it) {
      var w = textWidth(it.text);
      var list = [];
      it.cands.forEach(function (c) {
        var f = fit(c, w, bounds);
        if (!f) return;
        f.cost += obstacles.reduce(function (a, o) { return a + overlap(f.box, o) * (o.weight || 50); }, 0);
        list.push(f);
      });
      return list.length ? list : [null];
    });
    var best = null, bestCost = Infinity, pick = [];
    (function walk(i, cost) {
      if (cost >= bestCost) return;
      if (i === opts.length) { bestCost = cost; best = pick.slice(); return; }
      opts[i].forEach(function (o) {
        var add = o ? o.cost : 0;
        if (o) for (var j = 0; j < i; j++) if (pick[j]) add += overlap(o.box, pick[j].box) * 1000;
        pick[i] = o;
        walk(i + 1, cost + add);
      });
    })(0, 0);
    return best;
  }

  var api = { placeLabels: placeLabels, aroundPoint: aroundPoint, alongLine: alongLine, textWidth: textWidth, overlap: overlap };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.ChartLabels = api;
})(this);
