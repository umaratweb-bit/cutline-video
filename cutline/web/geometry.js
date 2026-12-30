/* Cutline inspector: shared geometry, time, and formatting helpers. */
(function () {
  'use strict';

  const CL = (window.CL = window.CL || {});

  CL.clamp = function (value, lo, hi) {
    return Math.max(lo, Math.min(hi, value));
  };

  CL.roundTo = function (value, step) {
    return Math.round(value / step) * step;
  };

  /* Match cutline/timecode.py quantize_ms: round half up to the step. */
  CL.quantizeMs = function (ms, step) {
    step = step || 100;
    return Math.floor(ms / step + 0.5) * step;
  };

  CL.msToFrame = function (ms, fps) {
    return Math.round((ms * fps) / 1000);
  };

  CL.frameToMs = function (frame, fps) {
    return Math.round((frame * 1000) / fps);
  };

  /* Seconds to milliseconds, matching cutline/timecode.py (round half up). */
  CL.parseSeconds = function (text) {
    const raw = String(text == null ? '' : text).trim();
    if (!raw) return null;
    if (/^\d+(\.\d+)?$/.test(raw)) {
      return Math.floor(parseFloat(raw) * 1000 + 0.5);
    }
    // mm:ss(.s) or hh:mm:ss(.s)
    const parts = raw.split(':');
    if (parts.length < 2 || parts.length > 3) return null;
    let total = 0;
    for (let i = 0; i < parts.length; i++) {
      const part = parts[i];
      if (!/^\d+(\.\d+)?$/.test(part)) return null;
      total = total * 60 + parseFloat(part);
    }
    return Math.floor(total * 1000 + 0.5);
  };

  CL.secondsStr = function (ms, digits) {
    if (digits === undefined) digits = 3;
    const value = ms / 1000;
    let s = value.toFixed(digits);
    if (s.indexOf('.') !== -1) s = s.replace(/0+$/, '').replace(/\.$/, '');
    return s;
  };

  CL.secondsFixed1 = function (ms) {
    return (ms / 1000).toFixed(1);
  };

  /* 0:02.3 style display (tenths truncated like a player clock). */
  CL.fmtTime = function (ms) {
    const clamped = Math.max(0, Number(ms) || 0);
    const tenths = Math.floor(clamped / 100 + 1e-9);
    const mins = Math.floor(tenths / 600);
    const rem = tenths - mins * 600;
    const secs = Math.floor(rem / 10);
    const t = rem % 10;
    return String(mins).padStart(2, '0') + ':' + String(secs).padStart(2, '0') + '.' + t;
  };

  /* Full-precision mm:ss.mmm display for exact readouts. */
  CL.fmtTimeExact = function (ms) {
    const clamped = Math.max(0, Math.round(Number(ms) || 0));
    const mins = Math.floor(clamped / 60000);
    const secs = Math.floor((clamped % 60000) / 1000);
    const millis = clamped % 1000;
    return mins + ':' + String(secs).padStart(2, '0') + '.' + String(millis).padStart(3, '0');
  };

  CL.escapeHtml = function (value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  };

  CL.escapeAttr = CL.escapeHtml;

  CL.pointInBox = function (x, y, box) {
    return !!box && x >= box.x && x <= box.x + box.w && y >= box.y && y <= box.y + box.h;
  };

  CL.boxesIntersect = function (a, b) {
    return !!a && !!b && a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
  };

  /* Map a pointer event to composition pixels using the SVG's displayed rect.
     Works at any CSS scale/zoom because the SVG stays in composition units. */
  CL.eventToComp = function (evt, svg, width, height) {
    const rect = svg.getBoundingClientRect();
    const sx = rect.width ? width / rect.width : 1;
    const sy = rect.height ? height / rect.height : 1;
    const x = (evt.clientX - rect.left) * sx;
    const y = (evt.clientY - rect.top) * sy;
    return { x: CL.clamp(x, 0, width), y: CL.clamp(y, 0, height) };
  };

  CL.easeOut = function (t) {
    return 1 - Math.pow(1 - t, 3);
  };

  /* Readable tick step in seconds for a given pixels-per-second. */
  CL.tickStepSeconds = function (pxPerSecond, minPx) {
    const steps = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600];
    const target = minPx || 86;
    for (let i = 0; i < steps.length; i++) {
      if (steps[i] * pxPerSecond >= target) return steps[i];
    }
    return steps[steps.length - 1];
  };
})();
