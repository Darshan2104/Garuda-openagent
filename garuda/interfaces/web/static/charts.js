/* SVG chart builders: return strings, no dependencies.
 *
 * Two constraints shape all of this. The CSP forbids inline style attributes, so
 * every visual property is either a presentation attribute (x, y, width, fill) or a
 * CSS class — colour lives entirely in app.css, which is what makes theming CSS-only.
 * And a fixed pixel viewBox scales crisply, where preserveAspectRatio="none" would
 * stretch the label text.
 *
 * Sizing is left entirely to the `svg` rule in app.css (width:100%, height:auto).
 * Setting them as *attributes* here does not work: `height="auto"` is not a valid SVG
 * length and the browser logs an error for every chart while still rendering. */

"use strict";

var CHART_W = 640;
var CHART_H = 150;
var PAD_L = 4;
var PAD_B = 20;

function _scale(values) {
  var max = 0;
  for (var i = 0; i < values.length; i++) {
    var v = values[i];
    if (typeof v === "number" && isFinite(v) && v > max) max = v;
  }
  return max || 1;
}

/* An all-zero series must say so rather than drawing bars of height zero.
 * It is not a contrived case: `cost_usd` is null for every run whose model cannot be
 * priced, and a chart of invisible bars reads as a broken chart, not as "no data". */
function _allZero(values) {
  for (var i = 0; i < values.length; i++) {
    var v = values[i];
    if (typeof v === "number" && isFinite(v) && v > 0) return false;
  }
  return true;
}

/* Width and height are viewBox units, not pixels — but the ratio between them is what
 * the browser scales to the container, so a chart's aspect ratio has to match the shape
 * of the card it lives in. A 640x150 box in a quarter-width tile renders text slightly
 * under 10px; the same box across a full-width strip stretches it to 22px. Hence the
 * per-chart dimensions rather than one global pair. */
function _frame(inner, title, width, height, left) {
  width = width || CHART_W;
  height = height || CHART_H;
  return (
    '<figure><figcaption>' + esc(title) + "</figcaption>" +
    '<svg viewBox="0 0 ' + width + " " + height + '" ' +
    'role="img" aria-label="' + esc(title) + '">' +
    inner +
    '<line class="axis" x1="' + (left || 0) + '" y1="' + (height - PAD_B) + '" x2="' + width +
    '" y2="' + (height - PAD_B) + '"></line>' +
    "</svg></figure>"
  );
}

/* Draw `html(width)` into `host` at its own width, one viewBox unit per pixel, and again when
 * that width changes: labels keep their size on a phone instead of scaling with the card. */
function drawFitted(host, html) {
  if (!host) return;
  var drawn = null;
  var draw = function () {
    var style = window.getComputedStyle(host);
    var width = Math.floor(host.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight));
    // Not a number: the host left the page after its last resize.
    if (!(width > 0) || width === drawn) return;
    drawn = width;
    host.innerHTML = html(width);
  };
  if (typeof window === "undefined" || !window.getComputedStyle) { host.innerHTML = html(CHART_W); return; }
  draw();
  if (window.ResizeObserver) {
    var observer = new ResizeObserver(function () {
      if (!host.isConnected) { observer.disconnect(); return; }
      requestAnimationFrame(draw);
    });
    observer.observe(host);
  }
}

/* Vertical bars, newest last, one slot per item, over a labelled scale. `tick` names an item
 * under the axis; as many are drawn as fit, always the first and the last. `gap: true` marks
 * an item whose value was not recorded: a tick on the axis, never a bar of height zero. */
function bars(series, opts) {
  opts = opts || {};
  var values = series.map(function (d) { return d.value; });
  if (!series.length || _allZero(values)) return _empty(opts.title, opts.emptyNote);
  var chartW = opts.width || CHART_W;
  var scale = rcNiceTicks(Math.max(3, _scale(values)));  // whole-number steps
  var base = CHART_H - PAD_B;
  var usable = base - 12;
  var left = RC_PAD_L;
  var slot = (chartW - left - PAD_L) / series.length;
  var width = Math.max(1, Math.min(slot - 2, 28));
  var out = "";
  scale.ticks.forEach(function (value) {
    var y = base - (value / scale.top) * usable;
    if (value) out += '<line class="axis" x1="' + left + '" y1="' + y.toFixed(1) + '" x2="' + chartW + '" y2="' + y.toFixed(1) + '"></line>';
    out += '<text class="axis-text" x="' + (left - 6) + '" y="' + (y + 3).toFixed(1) + '" text-anchor="end">' +
      esc(rcCompact(value, scale.top)) + "</text>";
  });
  // About 60px a label, counted back from the newest, which is the one people look for.
  var every = Math.max(1, Math.ceil(60 / slot));
  var lastIndex = series.length - 1;
  for (var i = 0; i < series.length; i++) {
    var d = series[i];
    var value = typeof d.value === "number" && isFinite(d.value) ? d.value : 0;
    var h = Math.max(value > 0 ? 1 : 0, (value / scale.top) * usable);
    var middle = left + slot * i + slot / 2;
    var title = "<title>" + esc(d.label || "") + "</title>";
    if (value > 0) {
      out += '<rect class="bar' + (d.cls ? " " + d.cls : "") + '" x="' + (middle - width / 2).toFixed(1) + '" y="' + (base - h).toFixed(1) +
        '" width="' + width.toFixed(1) + '" height="' + h.toFixed(1) + '" rx="1">' + title + "</rect>";
    } else if (d.gap) {
      out += '<line class="gap-tick" x1="' + middle.toFixed(1) + '" y1="' + (base - 5) + '" x2="' + middle.toFixed(1) +
        '" y2="' + (base + 5) + '">' + title + "</line>";
    }
    var fromEnd = lastIndex - i;
    if (d.tick && (i === 0 || (fromEnd % every === 0 && (i >= every || i === lastIndex)))) {
      out += '<text class="axis-text" x="' + middle.toFixed(1) + '" y="' + (base + 15) + '" text-anchor="middle">' + esc(d.tick) + "</text>";
    }
  }
  return _frame(out, opts.title, chartW, CHART_H, left);
}

/* Context pressure per turn: a fraction of capacity, 0..1, with compaction markers.
 *
 * The one rule that shapes this: a turn with no budget snapshot renders a GAP, never an
 * interpolated point. `note_context_budget` is best-effort — its exception is swallowed —
 * so a missing snapshot means "not recorded", and drawing a line through it would invent
 * a measurement precisely where the harness admits it has none. Missing turns get an
 * axis tick instead, so the absence is visible rather than smoothed away.
 *
 * Scale is pinned to 0..1 rather than fitted to the data, so two runs are comparable by
 * eye and a run that never got near its window looks like one. */
var PRESSURE_W = 1180;
var PRESSURE_H = 240;
var PRESSURE_PAD_L = 34;   // room for the percentage labels

function pressure(series, opts) {
  opts = opts || {};
  var known = series.filter(function (d) {
    return typeof d.value === "number" && isFinite(d.value);
  });
  if (!series.length || !known.length) return _empty(opts.title, opts.emptyNote);

  var base = PRESSURE_H - PAD_B;
  var usable = base - 14;
  var span = PRESSURE_W - PRESSURE_PAD_L - 8;
  var step = series.length > 1 ? span / (series.length - 1) : 0;
  var xOf = function (i) {
    return series.length > 1 ? PRESSURE_PAD_L + step * i : PRESSURE_PAD_L + span / 2;
  };
  var yOf = function (v) { return base - Math.max(0, Math.min(1, v)) * usable; };

  // A percentage of the window means nothing without a scale to read it against.
  var out = "";
  [0.25, 0.5, 0.75, 1].forEach(function (level) {
    var y = yOf(level);
    out +=
      '<line class="grid" x1="' + PRESSURE_PAD_L + '" y1="' + y.toFixed(1) +
      '" x2="' + PRESSURE_W + '" y2="' + y.toFixed(1) + '"></line>' +
      '<text class="axis-text" x="' + (PRESSURE_PAD_L - 6) + '" y="' + (y + 3).toFixed(1) +
      '" text-anchor="end">' + Math.round(level * 100) + "%</text>";
  });

  if (typeof opts.threshold === "number") {
    var ty = yOf(opts.threshold).toFixed(1);
    out +=
      '<line class="threshold" x1="' + PRESSURE_PAD_L + '" y1="' + ty + '" x2="' + PRESSURE_W +
      '" y2="' + ty + '"></line>' +
      '<text class="axis-text threshold-text" x="' + (PRESSURE_W - 4) + '" y="' +
      (yOf(opts.threshold) - 5).toFixed(1) + '" text-anchor="end">compacts at ' +
      Math.round(opts.threshold * 100) + "%</text>";
  }

  // One polyline per contiguous stretch of recorded turns. A stretch of length 1 draws
  // no line, only its dot — which is the correct picture of an isolated measurement.
  var run = [];
  var flush = function () {
    if (run.length > 1) out += '<polyline class="line" points="' + run.join(" ") + '"></polyline>';
    run = [];
  };
  for (var i = 0; i < series.length; i++) {
    var d = series[i];
    var value = typeof d.value === "number" && isFinite(d.value) ? d.value : null;
    if (value === null) { flush(); continue; }
    run.push(xOf(i).toFixed(1) + "," + yOf(value).toFixed(1));
  }
  flush();

  for (var j = 0; j < series.length; j++) {
    var point = series[j];
    var x = xOf(j);
    var recorded = typeof point.value === "number" && isFinite(point.value);
    var tip = esc(point.label || "");
    if (point.marks) {
      out +=
        '<line class="mark' + (point.overflow ? " mark-err" : "") + '" x1="' + x.toFixed(1) +
        '" y1="4" x2="' + x.toFixed(1) + '" y2="' + base + '"><title>' + tip + "</title></line>";
    }
    if (recorded) {
      out +=
        '<circle class="dot' + (point.overflow ? " dot-err" : "") + '" cx="' + x.toFixed(1) +
        '" cy="' + yOf(point.value).toFixed(1) + '" r="4"><title>' + tip + "</title></circle>";
    } else {
      // The gap marker: on the axis, not on the line, so it cannot be misread as a value.
      out +=
        '<line class="gap-tick" x1="' + x.toFixed(1) + '" y1="' + (base - 5) + '" x2="' +
        x.toFixed(1) + '" y2="' + (base + 5) + '"><title>' + tip + "</title></line>";
    }
    if (point.tick) {
      // The first and last labels anchor inward: centred on the end of the span they
      // overflow the viewBox and the browser clips them mid-word.
      var anchor = j === 0 ? "start" : j === series.length - 1 ? "end" : "middle";
      out +=
        '<text class="axis-text" x="' + x.toFixed(1) + '" y="' + (base + 15) +
        '" text-anchor="' + anchor + '">' + esc(point.tick) + "</text>";
    }
  }
  return _frame(out, opts.title, PRESSURE_W, PRESSURE_H);
}

function _empty(title, note) {
  return (
    '<figure><figcaption>' + esc(title) + "</figcaption>" +
    '<div class="stat-sub">' + esc(note || "Not enough data yet.") + "</div></figure>"
  );
}
