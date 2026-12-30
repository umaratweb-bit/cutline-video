/* Cutline inspector application: state, transport, panels, annotations, layers. */
(function () {
  'use strict';

  const CL = window.CL;
  const esc = CL.escapeHtml;
  const $ = function (sel) { return document.querySelector(sel); };
  const $$ = function (sel) { return Array.prototype.slice.call(document.querySelectorAll(sel)); };

  const app = {
    snap: null,
    timeMs: 0,
    playing: false,
    playFrom: 0,
    playWall: 0,
    raf: null,
    lastTickBucket: -1,
    ctx: null,
    ctxToken: 0,
    ctxTimer: null,
    selected: { ann: null, cue: null, overlay: null },
    pending: null,
    tab: 'context',
    showBoxes: true,
    showAnnotations: true,
    showGuides: false,
    zoom: 1,
    fitZoom: 1,
    frameReady: false,
    engineUi: null,
    pieceUrl: '',
    stillTimer: null,
    stillToken: 0,
    clickPoint: null,
    collision: null,
    drafts: { cue: null, overlay: null, newOverlay: null },
    skipCapture: { cue: false, overlay: false, newOverlay: false },
    lastHoverText: '',
  };

  function engine() {
    return app.snap && app.snap.project ? app.snap.project.engine : null;
  }

  function state() {
    return app.snap ? app.snap.state : null;
  }

  function canvasInfo() {
    return app.snap.project.canvas;
  }

  function durationMs() {
    return app.snap ? Math.max(1, app.snap.project.canvas.duration_ms) : 1;
  }

  function fps() {
    return app.snap ? app.snap.project.canvas.fps : 30;
  }

  /* ------------------------------------------------------------------ API */

  async function api(method, path, body) {
    let resp;
    try {
      resp = await fetch(path, {
        method: method,
        headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
        body: body !== undefined ? JSON.stringify(body) : undefined,
        cache: 'no-store',
      });
    } catch (err) {
      const netErr = new Error('Cannot reach the Cutline inspector server: ' + err.message);
      netErr.status = 0;
      netErr.code = 'network_error';
      throw netErr;
    }
    let payload = null;
    try {
      payload = await resp.json();
    } catch (err) {
      const parseErr = new Error('Server returned a non-JSON response (HTTP ' + resp.status + ')');
      parseErr.status = resp.status;
      parseErr.code = 'bad_response';
      throw parseErr;
    }
    if (!resp.ok || !payload || payload.ok !== true) {
      const info = (payload && payload.error) || {};
      const reqErr = new Error(info.message || ('Request failed (HTTP ' + resp.status + ')'));
      reqErr.status = resp.status;
      reqErr.code = info.code || 'error';
      reqErr.details = info.details || null;
      throw reqErr;
    }
    return payload;
  }

  /* --------------------------------------------------------------- toasts */

  function toast(message, kind) {
    const host = $('#toasts');
    if (!host) return;
    const el = document.createElement('div');
    el.className = 'toast' + (kind ? ' ' + kind : '');
    el.textContent = String(message);
    host.appendChild(el);
    while (host.children.length > 4) host.removeChild(host.firstChild);
    setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, kind === 'error' ? 7000 : 4200);
  }

  /* ------------------------------------------------------------ header/time */

  function updateHeader() {
    const p = app.snap.project;
    $('#project-name').textContent = p.name || 'untitled';
    document.title = 'cutline — ' + (p.name || 'untitled');
    $('#engine-badge').textContent = p.engine;
    $('#canvas-spec').textContent =
      p.canvas.width + '×' + p.canvas.height + ' · ' + p.canvas.fps + ' fps · ' + CL.fmtTime(p.canvas.duration_ms);
  }

  function updateTimeDisplay() {
    $('#time-display').textContent = CL.fmtTime(app.timeMs);
    const frame = CL.msToFrame(app.timeMs, fps());
    $('#time-detail').textContent = Math.round(app.timeMs) + ' ms · frame ' + frame;
  }

  function updatePlayButton() {
    const btn = $('#btn-play');
    if (!btn) return;
    btn.textContent = app.playing ? '❚❚ Pause' : '▶ Play';
    if (engine() === 'remotion') {
      btn.title = 'Remotion preview shows stills; scrub or step the time';
    } else {
      btn.title = 'Play / pause (Space)';
    }
  }

  function updateBadges() {
    const anns = (app.snap.annotations && app.snap.annotations.annotations) || [];
    const openCount = anns.filter(function (a) { return a.status !== 'resolved'; }).length;
    const notesBadge = $('#notes-count');
    notesBadge.textContent = String(anns.length);
    notesBadge.title = openCount + ' open / ' + anns.length + ' total';
    const summary = (app.snap.issues && app.snap.issues.summary) || { error: 0, warning: 0, info: 0, total: 0 };
    const badge = $('#issues-badge');
    if (summary.error > 0 || summary.warning > 0) {
      const parts = [];
      if (summary.error) parts.push(summary.error + 'E');
      if (summary.warning) parts.push(summary.warning + 'W');
      badge.textContent = parts.join(' ');
      badge.title = summary.error + ' errors, ' + summary.warning + ' warnings, ' + summary.info + ' info';
    } else {
      badge.textContent = summary.total ? String(summary.total) : '0';
      badge.title = 'No errors or warnings' + (summary.total ? ' (' + summary.total + ' info)' : '');
    }
    badge.classList.toggle('has-errors', summary.error > 0);
    badge.classList.toggle('has-warnings', summary.error === 0 && summary.warning > 0);
    const hasApplied = ((app.snap.revisions || []).some(function (r) { return r.status === 'applied'; }));
    $('#btn-undo').disabled = !hasApplied;
    $('#btn-undo').title = hasApplied ? 'Undo the latest applied revision' : 'Nothing to undo';
  }

  /* ----------------------------------------------------------------- stage */

  function fitStage() {
    if (!app.snap) return;
    const scroll = $('#stage-scroll');
    const frame = $('#stage-frame');
    const scaleEl = $('#stage-scale');
    const W = canvasInfo().width;
    const H = canvasInfo().height;
    const pad = 16;
    const border = 2;
    const availW = Math.max(80, scroll.clientWidth - pad * 2 - border);
    const availH = Math.max(60, scroll.clientHeight - pad * 2 - border);
    app.fitZoom = Math.min(availW / W, availH / H);
    const scale = app.fitZoom * app.zoom;
    const fw = W * scale;
    const fh = H * scale;
    scaleEl.style.width = W + 'px';
    scaleEl.style.height = H + 'px';
    scaleEl.style.transform = 'scale(' + scale + ')';
    frame.style.width = (fw + border) + 'px';
    frame.style.height = (fh + border) + 'px';
    const fitsH = (fh + border) <= scroll.clientHeight;
    frame.style.marginTop = fitsH ? Math.max(0, Math.round((scroll.clientHeight - fh - border) / 2 - pad)) + 'px' : '0px';
    frame.style.marginLeft = fw + border <= scroll.clientWidth ? 'auto' : '0';
    frame.style.marginRight = fw + border <= scroll.clientWidth ? 'auto' : '0';
    $('#zoom-label').textContent = Math.round(scale * 100) + '%';
  }

  function setZoom(factor) {
    app.zoom = CL.clamp(app.zoom * factor, 0.5, 5);
    fitStage();
  }

  function showStageMessage(text, isError) {
    const el = $('#stage-message');
    if (!el) return;
    el.innerHTML = '<div class="msg-box">' + esc(text) + '</div>';
    el.classList.toggle('is-error', !!isError);
    el.hidden = false;
  }

  function hideStageMessage() {
    const el = $('#stage-message');
    if (!el) return;
    el.hidden = true;
    el.innerHTML = '';
    el.classList.remove('is-error');
  }

  function getWin() {
    try { return $('#piece-frame').contentWindow; } catch (err) { return null; }
  }

  function getMedia(win) {
    const w = win || getWin();
    if (!w) return [];
    try { return Array.prototype.slice.call(w.document.querySelectorAll('audio,video')); } catch (err) { return []; }
  }

  function getTimeline(win) {
    if (!win) return null;
    try {
      const tls = win.__timelines;
      if (!tls) return null;
      if (tls.main) return tls.main;
      const keys = Object.keys(tls);
      return keys.length ? tls[keys[0]] : null;
    } catch (err) { return null; }
  }

  function applyFrame(ms, opts) {
    if (!app.snap || engine() !== 'hyperframes' || !app.frameReady) return;
    const win = getWin();
    if (!win) return;
    const t = ms / 1000;
    const tl = getTimeline(win);
    if (tl && typeof tl.seek === 'function') {
      try { if (typeof tl.pause === 'function') tl.pause(); } catch (err) { /* ignore */ }
      try { tl.seek(t, false); } catch (err) { /* ignore */ }
    }
    try {
      if (win.__cutline && typeof win.__cutline.render === 'function') win.__cutline.render(t);
    } catch (err) { /* ignore */ }
    if (!opts || opts.syncMedia !== false) {
      for (const el of getMedia(win)) {
        try { el.pause(); } catch (err) { /* ignore */ }
        try {
          if (el.readyState >= 1) el.currentTime = t;
          else {
            const onMeta = function () {
              try { el.currentTime = app.timeMs / 1000; } catch (err2) { /* ignore */ }
            };
            el.addEventListener('loadedmetadata', onMeta, { once: true });
          }
        } catch (err) { /* ignore */ }
      }
    }
  }

  function pieceFrameLoad() {
    if (!app.snap || engine() !== 'hyperframes') return;
    app.frameReady = true;
    hideStageMessage();
    applyFrame(app.timeMs);
  }

  function reloadPreview() {
    if (!app.snap) return;
    const iframe = $('#piece-frame');
    const still = $('#remotion-still');
    if (engine() === 'hyperframes') {
      if (app.engineUi !== 'hyperframes') {
        app.engineUi = 'hyperframes';
        iframe.hidden = false;
        still.hidden = true;
      }
      app.frameReady = false;
      showStageMessage('Loading piece…', false);
      iframe.src = app.pieceUrl + '?v=' + Date.now();
    } else {
      if (app.engineUi !== 'remotion') {
        app.engineUi = 'remotion';
        iframe.hidden = true;
        iframe.removeAttribute('src');
        still.hidden = false;
        still.removeAttribute('src');
      }
      hideStageMessage();
      scheduleStill(0);
    }
  }

  function scheduleStill(delay) {
    if (!app.snap || engine() !== 'remotion') return;
    if (app.stillTimer) clearTimeout(app.stillTimer);
    app.stillTimer = setTimeout(requestStill, delay === undefined ? 260 : delay);
  }

  async function requestStill() {
    if (!app.snap || engine() !== 'remotion') return;
    const token = ++app.stillToken;
    const ms = Math.round(app.timeMs);
    if (!app.stillShown) showStageMessage('Rendering Remotion still at ' + CL.fmtTime(ms) + '…', false);
    try {
      const res = await api('POST', '/api/still', { time_ms: ms });
      if (token !== app.stillToken) return;
      const img = $('#remotion-still');
      img.src = res.data.data_url;
      img.hidden = false;
      app.stillShown = true;
      hideStageMessage();
    } catch (err) {
      if (token !== app.stillToken) return;
      showStageMessage('Remotion still failed:\n' + err.message, true);
    }
  }

  /* -------------------------------------------------------------- transport */

  function seek(ms, opts) {
    opts = opts || {};
    const clamped = Math.max(0, Math.min(durationMs(), Math.round(Number(ms) || 0)));
    if (app.playing && !opts.keepPlaying) stopPlayback(false);
    app.timeMs = clamped;
    app.clickPoint = null;
    updateTimeDisplay();
    applyFrame(clamped);
    Timeline.setTime(clamped);
    Annotate.render();
    scheduleContext(opts.immediate ? 0 : 45);
    if (engine() === 'remotion') scheduleStill();
  }

  function stepMs(delta) {
    seek(app.timeMs + delta);
  }

  function stepFrame(dir) {
    const frame = CL.msToFrame(app.timeMs, fps()) + dir;
    seek(CL.frameToMs(Math.max(0, frame), fps()));
  }

  function startPlay() {
    if (!app.snap) return;
    if (engine() !== 'hyperframes') {
      toast('Remotion preview shows stills; scrub or step the timeline instead.', '');
      return;
    }
    if (app.playing) return;
    if (app.pending) {
      toast('Save or cancel the pending note before playing.', 'error');
      return;
    }
    if (app.timeMs >= durationMs() - 5) seek(0);
    app.playing = true;
    app.playFrom = app.timeMs;
    app.playWall = performance.now();
    updatePlayButton();
    for (const el of getMedia()) {
      try {
        el.currentTime = app.playFrom / 1000;
        const p = el.play();
        if (p && typeof p.catch === 'function') p.catch(function () { /* autoplay or decode issue */ });
      } catch (err) { /* ignore */ }
    }
    const tick = function () {
      if (!app.playing) return;
      // Wall clock is the transport; audio elements were started at playFrom.
      const ms = app.playFrom + (performance.now() - app.playWall);
      if (ms >= durationMs()) {
        app.timeMs = durationMs();
        stopPlayback(true);
        return;
      }
      app.timeMs = Math.max(0, ms);
      updateTimeDisplay();
      applyFrame(app.timeMs, { syncMedia: false });
      Timeline.setTime(app.timeMs);
      const bucket = Math.floor(app.timeMs / 100);
      if (bucket !== app.lastTickBucket) {
        app.lastTickBucket = bucket;
        Annotate.render();
      }
      scheduleContext(90);
      app.raf = requestAnimationFrame(tick);
    };
    app.raf = requestAnimationFrame(tick);
  }

  function stopPlayback(atEnd) {
    const wasPlaying = app.playing;
    app.playing = false;
    if (app.raf) cancelAnimationFrame(app.raf);
    app.raf = null;
    for (const el of getMedia()) {
      try { el.pause(); } catch (err) { /* ignore */ }
    }
    updatePlayButton();
    if (!wasPlaying && !atEnd) return;
    if (atEnd) {
      updateTimeDisplay();
      applyFrame(app.timeMs);
      Timeline.setTime(app.timeMs);
    } else {
      applyFrame(app.timeMs);
    }
    refreshContextNow();
    Annotate.render();
  }

  function togglePlay() {
    if (app.playing) stopPlayback(false);
    else startPlay();
  }

  /* --------------------------------------------------------------- context */

  function scheduleContext(delay) {
    if (app.ctxTimer) clearTimeout(app.ctxTimer);
    app.ctxTimer = setTimeout(function () { app.ctxTimer = null; refreshContextNow(); }, delay === undefined ? 50 : delay);
  }

  async function refreshContextNow() {
    if (!app.snap) return;
    const token = ++app.ctxToken;
    const ms = Math.round(app.timeMs);
    let q = 'time_ms=' + ms;
    if (app.clickPoint) {
      q += '&x=' + app.clickPoint.x.toFixed(1) + '&y=' + app.clickPoint.y.toFixed(1);
    }
    try {
      const res = await api('GET', '/api/context?' + q);
      if (token !== app.ctxToken) return;
      app.ctx = res.data;
      app.ctxError = null;
    } catch (err) {
      if (token !== app.ctxToken) return;
      app.ctx = null;
      app.ctxError = err.message;
    }
    renderContext();
    Annotate.render();
  }

  function refButton(ref) {
    if (!ref) return '';
    const file = ref.file || '';
    const line = ref.line;
    const label = ref.label || ref.selector || '';
    if (!file || !line) {
      return '<div class="ref-btn is-static" title="No source line for this reference">' +
        esc(file ? file + ':' + (line || '?') : '(unknown file)') + ' · ' + esc(label) + '</div>';
    }
    return '<button type="button" class="ref-btn" data-ref-file="' + esc(file) + '" data-ref-line="' + esc(line) +
      '" title="Open source at line ' + esc(line) + '"><span class="ref-loc">' + esc(file) + ':' + esc(line) +
      '</span> ' + esc(label) + '</button>';
  }

  function renderContext() {
    const el = $('#tab-context');
    if (!el) return;
    if (app.ctxError) {
      el.innerHTML = '<div class="card"><h3>Context unavailable</h3><div class="error-text">' + esc(app.ctxError) + '</div></div>';
      return;
    }
    const c = app.ctx;
    if (!c) {
      el.innerHTML = '<div class="empty-state">Loading context…</div>';
      return;
    }
    const active = c.active || {};
    const words = (active.words || []).map(function (w) {
      return '<span class="word-chip" title="' + esc(CL.secondsStr(w.start_ms, 3)) + 's – ' + esc(CL.secondsStr(w.end_ms, 3)) + 's">' + esc(w.text) + '</span>';
    }).join(' ');
    const prevNext = [];
    if (c.prev_word) prevNext.push('before: <b>' + esc(c.prev_word.text) + '</b> @ ' + esc(CL.fmtTime(c.prev_word.start_ms)));
    if (c.next_word) prevNext.push('next: <b>' + esc(c.next_word.text) + '</b> @ ' + esc(CL.fmtTime(c.next_word.start_ms)));
    const scenes = (active.scenes || []).map(function (s) {
      return '<div class="kv"><span class="k">scene</span><span class="v">' + esc(s.label || s.id || 'scene') +
        ' <span class="muted">(' + esc(s.id || '') + ' · ' + CL.fmtTime(s.start_ms) + '–' + CL.fmtTime(s.end_ms) + ')</span></span></div>';
    }).join('');
    const captions = (active.captions || []).map(function (cap) {
      return '<div class="row-item" data-cue-jump="' + esc(cap.id) + '" title="Open in Layers">' +
        '<div class="row-main"><div class="row-title">' + esc(cap.text) + '</div>' +
        '<div class="row-meta">' + esc(cap.id) + ' · ' + CL.fmtTime(cap.start_ms) + '–' + CL.fmtTime(cap.end_ms) +
        ' · box ' + cap.box.x + ',' + cap.box.y + ' ' + cap.box.w + '×' + cap.box.h + '</div></div></div>';
    }).join('');
    const overlays = (active.overlays || []).map(function (ov) {
      return '<div class="row-item" data-overlay-jump="' + esc(ov.id) + '" title="Open in Layers">' +
        '<div class="row-main"><div class="row-title">' + esc(ov.text) + '</div>' +
        '<div class="row-meta">' + esc(ov.id) + ' · ' + esc(ov.style || '') + ' · ' + CL.fmtTime(ov.start_ms) + '–' + CL.fmtTime(ov.end_ms) +
        ' · box ' + ov.box.x + ',' + ov.box.y + ' ' + ov.box.w + '×' + ov.box.h + '</div></div></div>';
    }).join('');
    const events = (c.events || []).map(function (ev) {
      const start = ev.start_ms != null ? ev.start_ms : 0;
      const end = ev.duration_ms != null ? start + ev.duration_ms : null;
      return '<div class="kv"><span class="k">event</span><span class="v mono">.' + esc(ev.method) + '(' + esc(ev.selector) +
        ')' + (ev.line ? ' <span class="muted">:' + esc(ev.line) + '</span>' : '') +
        '<br><span class="muted">' + CL.fmtTime(start) + (end != null ? '→' + CL.fmtTime(end) : '') + '</span></span></div>';
    }).join('');
    const refs = (c.refs || []).map(refButton).join('');
    let pointHtml = '<span class="muted">Click the stage in Select mode to hit-test captions and overlays at a point.</span>';
    if (c.point) {
      const hits = (c.point.hits || []).map(function (h) {
        return '<span class="pill ' + (h.kind === 'overlay' ? 'info' : 'warning') + '">' + esc(h.kind) + ' ' + esc(h.id) + '</span> ' + esc(h.label || '');
      }).join('<br>');
      pointHtml = '<div class="kv"><span class="k">point</span><span class="v mono">' + c.point.x + ', ' + c.point.y + ' px</span></div>' +
        (hits ? '<div style="margin-top:4px">' + hits + '</div>' : '<div class="muted small">No managed box under this point.</div>');
    }
    el.innerHTML =
      '<div class="card"><h3>At <span class="h-right mono">' + esc(c.display) + ' · ' + esc(c.seconds_str) + 's · frame ' + c.frame + '</span></h3>' +
        '<div class="kv"><span class="k">time</span><span class="v mono">' + c.at_ms + ' ms</span></div>' +
        '<div class="kv"><span class="k">canvas</span><span class="v mono">' + c.canvas.width + '×' + c.canvas.height + ' @ ' + c.fps + ' fps</span></div>' +
        scenes +
      '</div>' +
      '<div class="card"><h3>Active words</h3>' +
        (words ? '<div>' + words + '</div>' : '<div class="empty-state">No word at this instant.</div>') +
        (prevNext.length ? '<div class="hint">' + prevNext.join(' · ') + '</div>' : '') +
      '</div>' +
      '<div class="card"><h3>Captions <span class="h-right">' + (active.captions || []).length + ' active</span></h3>' +
        (captions || '<div class="empty-state">No caption on screen.</div>') + '</div>' +
      '<div class="card"><h3>Overlays <span class="h-right">' + (active.overlays || []).length + ' active</span></h3>' +
        (overlays || '<div class="empty-state">No overlay on screen.</div>') + '</div>' +
      '<div class="card"><h3>Point</h3>' + pointHtml + '</div>' +
      '<div class="card"><h3>Code &amp; motion</h3>' +
        (events || '<div class="empty-state">No GSAP events active at this time.</div>') +
        (refs ? '<div style="margin-top:6px">' + refs + '</div>' : '') +
      '</div>';
  }

  /* ----------------------------------------------------------------- notes */

  function shapeSummary(shape) {
    if (!shape) return '—';
    if (shape.kind === 'rect') return 'rect x=' + shape.x + ' y=' + shape.y + ' w=' + shape.w + ' h=' + shape.h;
    if (shape.kind === 'ellipse') return 'ellipse cx=' + shape.cx + ' cy=' + shape.cy + ' rx=' + shape.rx + ' ry=' + shape.ry;
    if (shape.kind === 'arrow') {
      return 'arrow (' + shape.from[0] + ',' + shape.from[1] + ') → (' + shape.to[0] + ',' + shape.to[1] + ')';
    }
    const pts = shape.points || [];
    return 'freehand ' + pts.length + ' pts' + (pts.length ? ' from (' + pts[0][0] + ',' + pts[0][1] + ')' : '');
  }

  function contextSummary(ctx) {
    if (!ctx) return '';
    const parts = [];
    const scenes = (ctx.scenes || []).map(function (s) { return s.label || s.id; }).filter(Boolean);
    if (scenes.length) parts.push('scene ' + scenes.join(', '));
    const caps = (ctx.captions || []).map(function (c) { return c.id; });
    if (caps.length) parts.push('caption ' + caps.join(', '));
    const ovs = (ctx.overlays || []).map(function (o) { return o.id; });
    if (ovs.length) parts.push('overlay ' + ovs.join(', '));
    if (ctx.frame != null) parts.push('frame ' + ctx.frame);
    return parts.join(' · ');
  }

  function renderNotes() {
    const el = $('#tab-notes');
    if (!el) return;
    // Keep any typed pending text across re-renders.
    const ta = $('#pending-note');
    if (ta && app.pending) app.pending.note = ta.value;
    const anns = ((app.snap.annotations && app.snap.annotations.annotations) || []).slice();
    anns.sort(function (a, b) { return a.time_ms - b.time_ms || (a.id < b.id ? -1 : 1); });
    const openCount = anns.filter(function (a) { return a.status !== 'resolved'; }).length;

    let html = '';
    if (app.pending) {
      const p = app.pending;
      const pms = p.time_ms != null ? p.time_ms : p.requested_ms;
      html += '<div class="card pending-card">' +
        '<h3>New note — unsaved <span class="h-right mono">' + esc(CL.fmtTimeExact(pms)) + '</span></h3>' +
        '<div class="kv"><span class="k">mark</span><span class="v mono">' + esc(shapeSummary(p.shape)) + '</span></div>' +
        '<div class="kv"><span class="k">saved at</span><span class="v mono">' + pms + ' ms · frame ' + CL.msToFrame(pms, fps()) +
          ' <span class="muted">(exact milliseconds)</span></span></div>' +
        '<div class="field" style="margin-top:8px"><span>Note</span>' +
          '<textarea id="pending-note" data-pending-note maxlength="2000" placeholder="What is wrong here? e.g. caption overlaps the chart label; overlay should sit above the card…">' +
          esc(p.note || '') + '</textarea></div>' +
        '<div class="actions">' +
          '<button type="button" class="btn primary" data-note-action="save-pending">Save note <kbd>Ctrl+Enter</kbd></button>' +
          '<button type="button" class="btn" data-note-action="cancel-pending">Cancel</button>' +
        '</div>' +
        '<div class="hint">Context (scene, caption, overlay, code refs) is captured at save. The stage and timeline stay at this time while the note is pending.</div>' +
      '</div>';
    }

    html += '<div class="card"><h3>Review notes <span class="h-right">' + anns.length + ' total · ' + openCount + ' open</span></h3>' +
      '<div class="actions">' +
        '<button type="button" class="btn small-btn" data-note-action="export-md" ' + (anns.length ? '' : 'disabled') + '>Download .md</button>' +
        '<button type="button" class="btn small-btn" data-note-action="export-json" ' + (anns.length ? '' : 'disabled') + '>Download .json</button>' +
        '<button type="button" class="btn small-btn" data-note-action="copy-md" ' + (anns.length ? '' : 'disabled') + '>Copy Markdown</button>' +
      '</div>' +
      '<div class="hint">Pick Rect, Ellipse, Arrow, or Freehand on the stage, drag to mark, then save here. Times stay at exact milliseconds; coordinates stay in composition pixels.</div>' +
    '</div>';

    if (!anns.length) {
      html += '<div class="empty-state">No notes yet. Draw on the stage to add the first one.</div>';
    } else {
      html += anns.map(function (ann) {
        const selected = app.selected.ann === ann.id;
        const resolved = ann.status === 'resolved';
        return '<div class="row-item' + (selected ? ' is-selected' : '') + '" data-ann-id="' + esc(ann.id) + '">' +
          '<div class="row-main">' +
            '<div class="row-title"><span class="pill ' + (resolved ? 'ok' : 'warning') + '">' + esc(ann.status) + '</span> ' +
              '<span class="mono">' + esc(ann.id) + '</span> · ' + esc(CL.fmtTime(ann.time_ms)) + ' <span class="muted">(' + ann.time_ms + ' ms)</span></div>' +
            '<div class="row-meta mono">' + esc(shapeSummary(ann.shape)) + '</div>' +
            '<div class="row-note">' + (ann.note ? esc(ann.note) : '<span class="muted">(no prose note)</span>') + '</div>' +
            '<div class="row-meta">' + esc(contextSummary(ann.context)) + '</div>' +
            '<div class="actions">' +
              '<button type="button" class="btn small-btn" data-note-action="jump" data-id="' + esc(ann.id) + '">Go to time</button>' +
              '<button type="button" class="btn small-btn" data-note-action="' + (resolved ? 'reopen' : 'resolve') + '" data-id="' + esc(ann.id) + '">' +
                (resolved ? 'Reopen' : 'Resolve') + '</button>' +
              '<button type="button" class="btn small-btn danger" data-note-action="delete" data-id="' + esc(ann.id) + '">Delete</button>' +
            '</div>' +
          '</div>' +
          '<div class="row-time">' + esc(CL.fmtTime(ann.time_ms)) + '</div>' +
        '</div>';
      }).join('');
    }
    el.innerHTML = html;
  }

  async function savePendingNote() {
    if (!app.pending) return;
    const ta = $('#pending-note');
    const note = ta ? ta.value : (app.pending.note || '');
    const pending = app.pending;
    const btn = document.querySelector('[data-note-action="save-pending"]');
    if (btn) btn.disabled = true;
    try {
      const res = await api('POST', '/api/annotations', {
        time_ms: pending.requested_ms,
        shape: pending.shape,
        note: note,
      });
      const saved = res.data.annotation;
      app.pending = null;
      app.selected.ann = saved ? saved.id : null;
      const savedMs = saved ? saved.time_ms : (pending.time_ms != null ? pending.time_ms : pending.requested_ms);
      toast('Saved note ' + (saved ? saved.id : '') + ' at ' + CL.fmtTimeExact(savedMs) + ' (' + savedMs + ' ms)', 'ok');
      await refreshAll({ reloadPreview: false });
      // The stage is already at the exact annotated millisecond.
    } catch (err) {
      if (btn) btn.disabled = false;
      toast(err.message, 'error');
    }
  }

  function cancelPending() {
    app.pending = null;
    setTool('select');
    renderNotes();
    Annotate.render();
    updateStageNote();
  }

  async function noteAction(action, id) {
    if (action === 'save-pending') return savePendingNote();
    if (action === 'cancel-pending') return cancelPending();
    if (action === 'export-md' || action === 'export-json' || action === 'copy-md') {
      return exportNotes(action === 'export-json' ? 'json' : 'md', action === 'copy-md');
    }
    const ann = ((app.snap.annotations && app.snap.annotations.annotations) || []).find(function (a) { return a.id === id; });
    if (!ann) return;
    if (action === 'jump') {
      app.selected.ann = id;
      renderNotes();
      seek(ann.time_ms);
      return;
    }
    if (action === 'resolve' || action === 'reopen') {
      try {
        await api('PATCH', '/api/annotations/' + encodeURIComponent(id), { status: action === 'resolve' ? 'resolved' : 'open' });
        toast((action === 'resolve' ? 'Resolved ' : 'Reopened ') + id, 'ok');
        await refreshAll({ reloadPreview: false });
      } catch (err) { toast(err.message, 'error'); }
      return;
    }
    if (action === 'delete') {
      if (!window.confirm('Delete note ' + id + '? This is recorded as an undoable revision.')) return;
      try {
        await api('DELETE', '/api/annotations/' + encodeURIComponent(id));
        if (app.selected.ann === id) app.selected.ann = null;
        toast('Deleted ' + id, 'ok');
        await refreshAll({ reloadPreview: false });
      } catch (err) { toast(err.message, 'error'); }
    }
  }

  async function exportNotes(format, copy) {
    try {
      const res = await api('GET', '/api/notes/export?format=' + encodeURIComponent(format));
      const info = res.data;
      if (copy) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(info.content);
          toast('Markdown copied to clipboard', 'ok');
        } else {
          toast('Clipboard is unavailable; use Download instead.', 'error');
        }
        return;
      }
      const blob = new Blob([info.content], { type: format === 'json' ? 'application/json' : 'text/markdown' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = info.filename || ('review-notes.' + format);
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
      toast('Downloaded ' + a.download, 'ok');
    } catch (err) {
      toast(err.message, 'error');
    }
  }

  function updateStageNote() {
    const el = $('#stage-note');
    if (!el) return;
    if (app.pending) {
      const pms = app.pending.time_ms != null ? app.pending.time_ms : app.pending.requested_ms;
      el.textContent = '● unsaved note @ ' + CL.fmtTimeExact(pms) + ' (' + pms + ' ms)';
    } else {
      el.textContent = '';
    }
  }

  /* ---------------------------------------------------------------- layers */

  function fmtSec(ms) {
    return String(Math.round(ms) / 1000);
  }

  function styleOptions(selected, includeNone) {
    const styles = Object.keys((state() && state().overlay_styles) || {});
    let html = includeNone ? '<option value="">(keep slot / auto)</option>' : '';
    styles.forEach(function (name) {
      html += '<option value="' + esc(name) + '"' + (name === selected ? ' selected' : '') + '>' + esc(name) + '</option>';
    });
    return html;
  }

  function nudgeButtons() {
    return '<div class="nudge-row">' +
      '<button type="button" class="btn small-btn" data-layer-action="nudge" data-dx="-8" data-dy="0" title="Nudge 8 px left">← 8</button>' +
      '<button type="button" class="btn small-btn" data-layer-action="nudge" data-dx="0" data-dy="-8" title="Nudge 8 px up">↑ 8</button>' +
      '<button type="button" class="btn small-btn" data-layer-action="nudge" data-dx="0" data-dy="8" title="Nudge 8 px down">↓ 8</button>' +
      '<button type="button" class="btn small-btn" data-layer-action="nudge" data-dx="8" data-dy="0" title="Nudge 8 px right">→ 8</button>' +
    '</div>';
  }

  function collisionCard() {
    const c = app.collision;
    if (!c) return '';
    const hits = (c.collisions || []).map(function (h) {
      return '<div class="collision-item"><span class="pill error">' + esc(h.kind) + '</span> ' + esc(h.label || h.id) +
        '<div class="muted small">' + esc(h.message || '') + '</div></div>';
    }).join('');
    return '<div class="card collision-card" id="collision-card">' +
      '<h3>Collision blocked <span class="h-right">' + esc(c.kind === 'new-overlay' ? 'new overlay' : c.id || '') + '</span></h3>' +
      '<div class="error-text" style="margin-top:0">' + esc(c.message || 'This placement overlaps another managed element.') + '</div>' +
      (hits ? '<div style="margin-top:6px">' + hits + '</div>' : '') +
      '<div class="actions">' +
        '<button type="button" class="btn danger" data-layer-action="force-save">Keep overlap anyway</button>' +
        '<button type="button" class="btn" data-layer-action="cancel-collision">Back</button>' +
      '</div>' +
      '<div class="hint">Keeping the overlap is recorded in state and will be flagged by Run check.</div>' +
    '</div>';
  }

  function renderLayers() {
    const el = $('#tab-layers');
    if (!el) return;
    // Capture in-progress form edits so re-renders never drop them.
    captureLayerDrafts();

    const st = state();
    const cues = (st.captions.cues || []).slice().sort(function (a, b) { return a.start_ms - b.start_ms; });
    const overlays = (st.overlays || []).slice().sort(function (a, b) { return a.start_ms - b.start_ms || (a.id < b.id ? -1 : 1); });

    let html = collisionCard();

    // ---- Captions ----
    html += '<div class="card"><h3>Captions <span class="h-right">' + cues.length + ' cues' +
      (st.captions.enabled === false ? ' · disabled' : '') + '</span></h3>';
    const selCue = cues.find(function (c) { return c.id === app.selected.cue; });
    if (selCue) {
      const d = (app.drafts.cue && app.drafts.cue.id === selCue.id) ? app.drafts.cue : {
        id: selCue.id, text: selCue.text, start: fmtSec(selCue.start_ms), end: fmtSec(selCue.end_ms),
      };
      html += '<div class="editor" data-editor="cue" data-id="' + esc(selCue.id) + '">' +
        '<div class="editor-head"><span class="mono">' + esc(selCue.id) + '</span> <span class="muted small">' + selCue.start_ms + '–' + selCue.end_ms + ' ms</span></div>' +
        '<div class="field"><span>Text</span><textarea id="cue-text" data-draft="cue" data-field="text" maxlength="300">' + esc(d.text) + '</textarea></div>' +
        '<div class="field-row">' +
          '<label class="field"><span>Start (s)</span><input type="text" id="cue-start" data-draft="cue" data-field="start" value="' + esc(d.start) + '" /></label>' +
          '<label class="field"><span>End (s)</span><input type="text" id="cue-end" data-draft="cue" data-field="end" value="' + esc(d.end) + '" /></label>' +
        '</div>' +
        '<div class="error-text" id="cue-error" hidden></div>' +
        '<div class="actions">' +
          '<button type="button" class="btn primary" data-layer-action="save-cue">Save caption</button>' +
          '<button type="button" class="btn" data-layer-action="goto-cue">Go to start</button>' +
          '<button type="button" class="btn danger" data-layer-action="delete-cue">Remove</button>' +
          '<button type="button" class="btn ghost" data-layer-action="close-cue">Close</button>' +
        '</div>' +
      '</div>';
    }
    if (!cues.length) {
      html += '<div class="empty-state">No caption cues. Build them with <code>cutline captions build</code>.</div>';
    } else {
      html += '<div class="list-scroll" style="max-height:210px">' + cues.map(function (c) {
        return '<div class="row-item' + (app.selected.cue === c.id ? ' is-selected' : '') + '" data-cue-id="' + esc(c.id) + '">' +
          '<div class="row-main"><div class="row-title">' + esc(c.text) + '</div>' +
          '<div class="row-meta">' + esc(c.id) + ' · ' + CL.fmtTime(c.start_ms) + '–' + CL.fmtTime(c.end_ms) +
          ' · ' + (c.end_ms - c.start_ms) + ' ms</div></div>' +
          '<div class="row-time">' + esc(CL.fmtTime(c.start_ms)) + '</div></div>';
      }).join('') + '</div>';
    }
    html += '</div>';

    // ---- Overlays ----
    html += '<div class="card"><h3>Overlays <span class="h-right">' + overlays.length + ' overlays</span></h3>';
    const selOv = overlays.find(function (o) { return o.id === app.selected.overlay; });
    if (selOv) {
      const b = selOv.box;
      const d = (app.drafts.overlay && app.drafts.overlay.id === selOv.id) ? app.drafts.overlay : {
        id: selOv.id, text: selOv.text, style: selOv.style, start: fmtSec(selOv.start_ms), end: fmtSec(selOv.end_ms),
        x: String(b.x), y: String(b.y), w: String(b.w), h: String(b.h),
      };
      html += '<div class="editor" data-editor="overlay" data-id="' + esc(selOv.id) + '">' +
        '<div class="editor-head"><span class="mono">' + esc(selOv.id) + '</span> ' +
          '<span class="muted small">' + esc(selOv.slot ? 'slot ' + selOv.slot : 'custom box') + '</span></div>' +
        '<div class="field"><span>Text</span><textarea id="overlay-text" data-draft="overlay" data-field="text" maxlength="300">' + esc(d.text) + '</textarea></div>' +
        '<div class="field-row">' +
          '<label class="field"><span>Style</span><select id="overlay-style" data-draft="overlay" data-field="style">' + styleOptions(d.style, false) + '</select></label>' +
          '<label class="field"><span>Slot</span><select id="overlay-slot" data-layer-action="set-slot"><option value="">custom box</option>' +
            '<option value="top-left">top-left</option><option value="top-center">top-center</option><option value="top-right">top-right</option>' +
            '<option value="bottom-left">bottom-left</option><option value="bottom-center">bottom-center</option><option value="bottom-right">bottom-right</option>' +
          '</select></label>' +
        '</div>' +
        '<div class="field-row">' +
          '<label class="field"><span>Start (s)</span><input type="text" id="overlay-start" data-draft="overlay" data-field="start" value="' + esc(d.start) + '" /></label>' +
          '<label class="field"><span>End (s)</span><input type="text" id="overlay-end" data-draft="overlay" data-field="end" value="' + esc(d.end) + '" /></label>' +
        '</div>' +
        '<div class="field-row four">' +
          '<label class="field"><span>X</span><input type="number" step="1" id="overlay-x" data-draft="overlay" data-field="x" value="' + esc(d.x) + '" /></label>' +
          '<label class="field"><span>Y</span><input type="number" step="1" id="overlay-y" data-draft="overlay" data-field="y" value="' + esc(d.y) + '" /></label>' +
          '<label class="field"><span>W</span><input type="number" step="1" id="overlay-w" data-draft="overlay" data-field="w" value="' + esc(d.w) + '" /></label>' +
          '<label class="field"><span>H</span><input type="number" step="1" id="overlay-h" data-draft="overlay" data-field="h" value="' + esc(d.h) + '" /></label>' +
        '</div>' +
        nudgeButtons() +
        '<div class="hint">Box is in composition pixels. Drag the dashed blue box on the stage, or edit / nudge here.</div>' +
        '<div class="error-text" id="overlay-error" hidden></div>' +
        '<div class="actions">' +
          '<button type="button" class="btn primary" data-layer-action="save-overlay">Save overlay</button>' +
          '<button type="button" class="btn" data-layer-action="goto-overlay">Go to start</button>' +
          '<button type="button" class="btn danger" data-layer-action="delete-overlay">Remove</button>' +
          '<button type="button" class="btn ghost" data-layer-action="close-overlay">Close</button>' +
        '</div>' +
      '</div>';
    }
    if (!overlays.length) {
      html += '<div class="empty-state">No overlays yet. Add one below or with <code>cutline overlay add</code>.</div>';
    } else {
      html += '<div class="list-scroll" style="max-height:200px">' + overlays.map(function (o) {
        return '<div class="row-item' + (app.selected.overlay === o.id ? ' is-selected' : '') + '" data-overlay-id="' + esc(o.id) + '">' +
          '<div class="row-main"><div class="row-title">' + esc(o.text) + '</div>' +
          '<div class="row-meta">' + esc(o.id) + ' · ' + esc(o.style) + ' · ' + CL.fmtTime(o.start_ms) + '–' + CL.fmtTime(o.end_ms) +
          ' · box ' + o.box.x + ',' + o.box.y + ' ' + o.box.w + '×' + o.box.h + '</div></div>' +
          '<div class="row-time">' + esc(CL.fmtTime(o.start_ms)) + '</div></div>';
      }).join('') + '</div>';
    }

    // Add overlay form
    const nd = app.drafts.newOverlay || { text: '', style: Object.keys(st.overlay_styles)[0] || 'popup', slot: 'top-right', start: '', end: '' };
    html += '<details class="add-overlay" id="add-overlay-details"' + (nd._open ? ' open' : '') + '>' +
      '<summary>+ Add overlay</summary>' +
      '<div class="field"><span>Text</span><input type="text" id="new-overlay-text" data-draft="newOverlay" data-field="text" value="' + esc(nd.text || '') + '" placeholder="Short pop-up label" /></div>' +
      '<div class="field-row">' +
        '<label class="field"><span>Style</span><select id="new-overlay-style" data-draft="newOverlay" data-field="style">' + styleOptions(nd.style, false) + '</select></label>' +
        '<label class="field"><span>Slot</span><select id="new-overlay-slot" data-draft="newOverlay" data-field="slot">' +
          ['top-left', 'top-center', 'top-right', 'bottom-left', 'bottom-center', 'bottom-right'].map(function (s) {
            return '<option value="' + s + '"' + (s === nd.slot ? ' selected' : '') + '>' + s + '</option>';
          }).join('') +
        '</select></label>' +
      '</div>' +
      '<div class="field-row">' +
        '<label class="field"><span>Start (s)</span><input type="text" id="new-overlay-start" data-draft="newOverlay" data-field="start" value="' + esc(nd.start || '') + '" placeholder="e.g. 12.4" /></label>' +
        '<label class="field"><span>End (s)</span><input type="text" id="new-overlay-end" data-draft="newOverlay" data-field="end" value="' + esc(nd.end || '') + '" placeholder="e.g. 15.0" /></label>' +
      '</div>' +
      '<div class="error-text" id="new-overlay-error" hidden></div>' +
      '<div class="actions"><button type="button" class="btn primary" data-layer-action="add-overlay">Add overlay</button></div>' +
      '<div class="hint">Slots are checked against captions and other overlays for collisions. Use the CLI <code>overlay add --from-word</code> for word-anchored pop-ups.</div>' +
    '</details>';

    html += '</div>';
    el.innerHTML = html;
    // Sync the slot select with the actual slot (it is not a draft field).
    if (selOv) {
      const slotSel = $('#overlay-slot');
      if (slotSel) slotSel.value = selOv.slot || '';
    }
  }

  function captureLayerDrafts() {
    const cueText = $('#cue-text');
    const cueEditor = document.querySelector('.editor[data-editor="cue"]');
    if (cueText && cueEditor && !app.skipCapture.cue) {
      app.drafts.cue = {
        id: cueEditor.getAttribute('data-id'),
        text: cueText.value,
        start: ($('#cue-start') || {}).value || '',
        end: ($('#cue-end') || {}).value || '',
      };
    }
    app.skipCapture.cue = false;
    const ovText = $('#overlay-text');
    const ovEditor = document.querySelector('.editor[data-editor="overlay"]');
    if (ovText && ovEditor && !app.skipCapture.overlay) {
      app.drafts.overlay = {
        id: ovEditor.getAttribute('data-id'),
        text: ovText.value,
        style: ($('#overlay-style') || {}).value || 'popup',
        start: ($('#overlay-start') || {}).value || '',
        end: ($('#overlay-end') || {}).value || '',
        x: ($('#overlay-x') || {}).value || '',
        y: ($('#overlay-y') || {}).value || '',
        w: ($('#overlay-w') || {}).value || '',
        h: ($('#overlay-h') || {}).value || '',
      };
    }
    app.skipCapture.overlay = false;
    const newText = $('#new-overlay-text');
    if (newText && !app.skipCapture.newOverlay) {
      const details = $('#add-overlay-details');
      app.drafts.newOverlay = {
        text: newText.value,
        style: ($('#new-overlay-style') || {}).value || 'popup',
        slot: ($('#new-overlay-slot') || {}).value || 'top-right',
        start: ($('#new-overlay-start') || {}).value || '',
        end: ($('#new-overlay-end') || {}).value || '',
        _open: !!(details && details.open),
      };
    }
    app.skipCapture.newOverlay = false;
  }

  function skipDraftCapture(kind) {
    app.skipCapture[kind] = true;
  }

  function captureDraftField(kind) {
    // Called on input/change; whichever editor exists is captured wholesale.
    if (kind === 'cue') {
      app.drafts.cue = {
        id: app.selected.cue,
        text: ($('#cue-text') || {}).value || '',
        start: ($('#cue-start') || {}).value || '',
        end: ($('#cue-end') || {}).value || '',
      };
    } else if (kind === 'overlay') {
      app.drafts.overlay = {
        id: app.selected.overlay,
        text: ($('#overlay-text') || {}).value || '',
        style: ($('#overlay-style') || {}).value || 'popup',
        start: ($('#overlay-start') || {}).value || '',
        end: ($('#overlay-end') || {}).value || '',
        x: ($('#overlay-x') || {}).value || '',
        y: ($('#overlay-y') || {}).value || '',
        w: ($('#overlay-w') || {}).value || '',
        h: ($('#overlay-h') || {}).value || '',
      };
    } else if (kind === 'newOverlay') {
      app.drafts.newOverlay = {
        text: ($('#new-overlay-text') || {}).value || '',
        style: ($('#new-overlay-style') || {}).value || 'popup',
        slot: ($('#new-overlay-slot') || {}).value || 'top-right',
        start: ($('#new-overlay-start') || {}).value || '',
        end: ($('#new-overlay-end') || {}).value || '',
        _open: true,
      };
    }
  }

  function showInlineError(id, message) {
    const el = document.getElementById(id);
    if (!el) { toast(message, 'error'); return; }
    el.textContent = message;
    el.hidden = !message;
  }

  function readSecondsField(id, label) {
    const el = document.getElementById(id);
    const ms = CL.parseSeconds(el ? el.value : '');
    if (ms === null) return { error: label + ' must be a time in seconds (e.g. 12.4) or MM:SS.s.' };
    return { ms: ms };
  }

  function selectCue(id) {
    if (app.selected.cue !== id) {
      captureLayerDrafts();
      app.selected.cue = id;
    }
    renderLayers();
    Annotate.render();
  }

  function selectOverlay(id) {
    if (app.selected.overlay !== id) {
      captureLayerDrafts();
      app.selected.overlay = id;
    }
    renderLayers();
    Annotate.render();
  }

  async function saveCue() {
    const id = app.selected.cue;
    if (!id) return;
    captureDraftField('cue');
    const cue = state().captions.cues.find(function (c) { return c.id === id; });
    if (!cue) return;
    const text = (($('#cue-text') || {}).value || '').trim();
    if (!text) { showInlineError('cue-error', 'Caption text cannot be empty.'); return; }
    const s = readSecondsField('cue-start', 'Start');
    const e = readSecondsField('cue-end', 'End');
    if (s.error || e.error) { showInlineError('cue-error', s.error || e.error); return; }
    if (e.ms <= s.ms) { showInlineError('cue-error', 'End must be after start.'); return; }
    showInlineError('cue-error', '');
    try {
      await api('PATCH', '/api/captions/' + encodeURIComponent(id), { text: text, start_ms: s.ms, end_ms: e.ms });
      delete app.drafts.cue;
      skipDraftCapture('cue');
      toast('Caption ' + id + ' saved', 'ok');
      await refreshAll({ reloadPreview: true });
    } catch (err) {
      showInlineError('cue-error', err.message);
      toast(err.message, 'error');
    }
  }

  async function deleteCue() {
    const id = app.selected.cue;
    if (!id) return;
    if (!window.confirm('Remove caption ' + id + '? This is undoable.')) return;
    try {
      await api('DELETE', '/api/captions/' + encodeURIComponent(id));
      delete app.drafts.cue;
      skipDraftCapture('cue');
      app.selected.cue = null;
      toast('Removed caption ' + id, 'ok');
      await refreshAll({ reloadPreview: true });
    } catch (err) { showInlineError('cue-error', err.message); toast(err.message, 'error'); }
  }

  function buildOverlayPayload(base, opts) {
    opts = opts || {};
    const text = (($('#overlay-text') || {}).value || '').trim();
    if (!text) return { error: 'Overlay text cannot be empty.' };
    const style = ($('#overlay-style') || {}).value || base.style;
    const s = readSecondsField('overlay-start', 'Start');
    const e = readSecondsField('overlay-end', 'End');
    if (s.error || e.error) return { error: s.error || e.error };
    if (e.ms <= s.ms) return { error: 'End must be after start.' };
    const body = { text: text, style: style, start_ms: s.ms, end_ms: e.ms };
    const nums = {};
    let boxInvalid = null;
    ['x', 'y', 'w', 'h'].forEach(function (k) {
      const raw = ($('#overlay-' + k) || {}).value;
      const v = Number(raw);
      if (raw === '' || !Number.isFinite(v) || Math.round(v) !== v) boxInvalid = k.toUpperCase() + ' must be an integer number of pixels.';
      nums[k] = v;
    });
    if (boxInvalid && !opts.boxOverride) return { error: boxInvalid };
    const orig = base.box;
    const boxChanged = !!(opts.boxOverride) ||
      nums.x !== orig.x || nums.y !== orig.y || nums.w !== orig.w || nums.h !== orig.h;
    if (opts.boxOverride) {
      body.box = opts.boxOverride;
    } else if (boxChanged) {
      const box = { x: Math.round(nums.x), y: Math.round(nums.y), w: Math.round(nums.w), h: Math.round(nums.h) };
      if (box.w <= 0 || box.h <= 0) return { error: 'Box width and height must be positive.' };
      if (box.x < 0 || box.y < 0) return { error: 'Box x and y cannot be negative.' };
      body.box = box;
    }
    if (opts.slot) body.slot = opts.slot;
    return { body: body };
  }

  async function saveOverlay(opts) {
    opts = opts || {};
    const id = app.selected.overlay;
    if (!id) return;
    const ov = state().overlays.find(function (o) { return o.id === id; });
    if (!ov) return;
    captureDraftField('overlay');
    if (opts.slot) {
      // Slot change: only send the slot so the server snaps the box into it.
      const payload = { slot: opts.slot };
      try {
        await api('PATCH', '/api/overlays/' + encodeURIComponent(id), payload);
        delete app.drafts.overlay;
        skipDraftCapture('overlay');
        app.collision = null;
        toast(id + ' snapped to ' + opts.slot, 'ok');
        await refreshAll({ reloadPreview: true });
      } catch (err) {
        if (err.status === 409 && err.details && err.details.collisions) {
          app.collision = { kind: 'overlay', id: id, payload: payload, collisions: err.details.collisions, message: err.message };
          renderLayers();
        } else { showInlineError('overlay-error', err.message); toast(err.message, 'error'); }
      }
      return;
    }
    const built = buildOverlayPayload(ov, opts);
    if (built.error) { showInlineError('overlay-error', built.error); return; }
    showInlineError('overlay-error', '');
    try {
      await api('PATCH', '/api/overlays/' + encodeURIComponent(id), built.body);
      delete app.drafts.overlay;
      skipDraftCapture('overlay');
      app.collision = null;
      toast('Overlay ' + id + ' saved', 'ok');
      await refreshAll({ reloadPreview: true });
    } catch (err) {
      if (err.status === 409 && err.details && err.details.collisions) {
        app.collision = { kind: 'overlay', id: id, payload: built.body, collisions: err.details.collisions, message: err.message };
        renderLayers();
      } else {
        showInlineError('overlay-error', err.message);
        toast(err.message, 'error');
      }
    }
  }

  async function deleteOverlay() {
    const id = app.selected.overlay;
    if (!id) return;
    if (!window.confirm('Remove overlay ' + id + '? This is undoable.')) return;
    try {
      await api('DELETE', '/api/overlays/' + encodeURIComponent(id));
      delete app.drafts.overlay;
      skipDraftCapture('overlay');
      app.selected.overlay = null;
      app.collision = null;
      toast('Removed overlay ' + id, 'ok');
      await refreshAll({ reloadPreview: true });
    } catch (err) { showInlineError('overlay-error', err.message); toast(err.message, 'error'); }
  }

  async function addOverlay() {
    captureDraftField('newOverlay');
    const text = (($('#new-overlay-text') || {}).value || '').trim();
    if (!text) { showInlineError('new-overlay-error', 'Overlay text cannot be empty.'); return; }
    const s = readSecondsField('new-overlay-start', 'Start');
    const e = readSecondsField('new-overlay-end', 'End');
    if (s.error || e.error) { showInlineError('new-overlay-error', s.error || e.error); return; }
    if (e.ms <= s.ms) { showInlineError('new-overlay-error', 'End must be after start.'); return; }
    const payload = {
      text: text,
      style: ($('#new-overlay-style') || {}).value || 'popup',
      slot: ($('#new-overlay-slot') || {}).value || 'top-right',
      start_ms: s.ms,
      end_ms: e.ms,
    };
    showInlineError('new-overlay-error', '');
    try {
      const res = await api('POST', '/api/overlays', payload);
      const newId = res.data && res.data.overlay ? res.data.overlay.id : null;
      app.drafts.newOverlay = null;
      skipDraftCapture('newOverlay');
      app.collision = null;
      app.selected.overlay = newId;
      toast('Added overlay ' + (newId || ''), 'ok');
      await refreshAll({ reloadPreview: true });
    } catch (err) {
      if (err.status === 409 && err.details && err.details.collisions) {
        app.collision = { kind: 'new-overlay', id: null, payload: payload, collisions: err.details.collisions, message: err.message };
        renderLayers();
      } else {
        showInlineError('new-overlay-error', err.message);
        toast(err.message, 'error');
      }
    }
  }

  async function forceSaveCollision() {
    const c = app.collision;
    if (!c) return;
    try {
      if (c.kind === 'new-overlay') {
        const res = await api('POST', '/api/overlays', Object.assign({}, c.payload, { force: true }));
        app.drafts.newOverlay = null;
        skipDraftCapture('newOverlay');
        app.collision = null;
        app.selected.overlay = res.data && res.data.overlay ? res.data.overlay.id : null;
        toast('Overlay added with overlap (flagged by check)', '');
      } else {
        await api('PATCH', '/api/overlays/' + encodeURIComponent(c.id), Object.assign({}, c.payload, { force: true }));
        delete app.drafts.overlay;
        skipDraftCapture('overlay');
        app.collision = null;
        toast('Overlap kept for ' + c.id + ' (flagged by check)', '');
      }
      await refreshAll({ reloadPreview: true });
    } catch (err) {
      toast(err.message, 'error');
    }
  }

  function nudgeOverlay(dx, dy) {
    const id = app.selected.overlay;
    if (!id) return;
    const ov = state().overlays.find(function (o) { return o.id === id; });
    if (!ov) return;
    captureDraftField('overlay');
    const d = app.drafts.overlay;
    const x = Math.round(Number(d.x));
    const y = Math.round(Number(d.y));
    const w = Math.round(Number(d.w));
    const h = Math.round(Number(d.h));
    if (![x, y, w, h].every(Number.isFinite) || w <= 0 || h <= 0) {
      showInlineError('overlay-error', 'Box x, y, w, h must be integers with positive width and height.');
      return;
    }
    const W = canvasInfo().width, H = canvasInfo().height;
    const nx = CL.clamp(x + dx, 0, W - w);
    const ny = CL.clamp(y + dy, 0, H - h);
    // Update the visible inputs so the draft matches what is saved.
    if ($('#overlay-x')) $('#overlay-x').value = String(nx);
    if ($('#overlay-y')) $('#overlay-y').value = String(ny);
    d.x = String(nx); d.y = String(ny);
    saveOverlay({ boxOverride: { x: nx, y: ny, w: w, h: h } });
  }

  async function layerAction(action, el) {
    if (action === 'save-cue') return saveCue();
    if (action === 'delete-cue') return deleteCue();
    if (action === 'close-cue') { app.selected.cue = null; app.drafts.cue = null; renderLayers(); Annotate.render(); return; }
    if (action === 'goto-cue') {
      const cue = state().captions.cues.find(function (c) { return c.id === app.selected.cue; });
      if (cue) seek(cue.start_ms);
      return;
    }
    if (action === 'save-overlay') return saveOverlay();
    if (action === 'delete-overlay') return deleteOverlay();
    if (action === 'close-overlay') { app.selected.overlay = null; app.drafts.overlay = null; app.collision = null; renderLayers(); Annotate.render(); return; }
    if (action === 'goto-overlay') {
      const ov = state().overlays.find(function (o) { return o.id === app.selected.overlay; });
      if (ov) seek(ov.start_ms);
      return;
    }
    if (action === 'nudge') {
      nudgeOverlay(Number(el.getAttribute('data-dx')), Number(el.getAttribute('data-dy')));
      return;
    }
    if (action === 'add-overlay') return addOverlay();
    if (action === 'force-save') return forceSaveCollision();
    if (action === 'cancel-collision') { app.collision = null; renderLayers(); return; }
  }

  /* ---------------------------------------------------------------- issues */

  function severityLabel(sev) {
    return sev === 'error' ? 'ERROR' : sev === 'warning' ? 'WARN' : 'INFO';
  }

  function issueRefs(issue) {
    const refs = (issue.refs || []).filter(function (r) { return r && r.file && r.line; });
    return refs.map(refButton).join('');
  }

  function renderIssues() {
    const el = $('#tab-issues');
    if (!el) return;
    const report = app.snap.issues || {};
    const issues = report.issues || [];
    const summary = report.summary || { error: 0, warning: 0, info: 0, total: issues.length };
    const meta = report.engine_check || { requested: false, ran: false };
    const retention = report.retention || app.snap.retention || null;
    let html = '<div class="card"><h3>Checks <span class="h-right mono">' + esc(report.checked_at || 'never run') + '</span></h3>' +
      '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">' +
        '<span class="pill ' + (summary.error ? 'error' : 'ok') + '">' + summary.error + ' errors</span>' +
        '<span class="pill ' + (summary.warning ? 'warning' : 'ok') + '">' + summary.warning + ' warnings</span>' +
        '<span class="pill info">' + summary.info + ' info</span>' +
      '</div>' +
      '<div class="actions">' +
        '<button type="button" class="btn primary" data-issue-action="run-check">Run check</button>' +
        '<button type="button" class="btn" data-issue-action="run-visual-check" title="Capture stills around every cut and check flash frames, transitions, text overlap, and clipping (slow, 20-60 s)">Visual check</button>' +
        '<button type="button" class="btn" data-issue-action="run-retention-check" title="Run retention cadence, contrast, safe-margin and layout checks on stills">Retention check</button>' +
        '<button type="button" class="btn" data-issue-action="run-engine-check" title="Also run the HyperFrames CLI check (slow, 30-90 s)">Run + engine check</button>' +
      '</div>' +
      (meta.requested ? '<div class="hint">Engine check: ' + (meta.ran ? (meta.ok ? 'passed' : 'reported findings') : 'did not run') +
        (meta.detail ? ' — ' + esc(String(meta.detail)) : '') + '</div>' : '') +
      (report.visual ? '<div class="hint">Visual check: ' + (report.visual.frames_captured || 0) + ' stills' +
        (report.visual.mode === 'window' ? ' around ' + esc(String(report.visual.at_ms)) + ' ms' : ' across ' + esc(String(report.visual.cuts || 0)) + ' cut(s)') +
        ' — ' + (((report.visual.summary || {}).total) || 0) + ' visual issue(s).</div>' : '') +
      (retention ? '<div class="hint">Retention report: ' + (retention.ok ? 'PASS' : 'FAIL') +
        ' — ' + (((retention.summary || {}).total) || 0) + ' issue(s)' +
        (retention.frames_checked != null ? ' · ' + esc(String(retention.frames_checked)) + ' stills' : '') +
        (retention.generated_at ? ' · ' + esc(String(retention.generated_at)) : '') + '</div>' : '') +
      '<div class="hint">Checks cover caption wrapping and safe area, overlay collisions, word-anchor/cut/caption sync, managed markers, and (with Visual check) real still-frame checks for blank flashes, abrupt or broken transitions, overlapping text, and clipped elements. Cutline never renders video.</div>' +
    '</div>';
    if (report.revision != null) {
      html += '<div class="hint" style="margin:-4px 0 8px 2px">Report for state revision ' + esc(String(report.revision)) + '</div>';
    }
    if (!issues.length) {
      html += '<div class="empty-state">No issues recorded. Run check to refresh.</div>';
    } else {
      html += issues.map(function (issue) {
        const sev = issue.severity || 'info';
        const time = issue.time_ms != null
          ? '<span class="issue-time" title="Jump to ' + issue.time_ms + ' ms">' + esc(CL.fmtTimeExact(issue.time_ms)) + ' · ' + issue.time_ms + ' ms</span>'
          : '<span class="issue-time muted">timeline</span>';
        const r = issueRefs(issue);
        return '<div class="issue sev-' + esc(sev) + '" data-issue-time="' + (issue.time_ms != null ? issue.time_ms : '') + '">' +
          '<div class="issue-head"><span class="pill ' + esc(sev) + '">' + severityLabel(sev) + '</span>' +
            '<span class="issue-code">' + esc(issue.code) + '</span>' + time + '</div>' +
          '<div class="issue-msg">' + esc(issue.message) + '</div>' +
          (issue.fix ? '<div class="issue-fix">Fix: ' + esc(issue.fix) + '</div>' : '') +
          (issue.items && issue.items.length ? '<div class="issue-fix mono">items: ' + esc(issue.items.join(', ')) + '</div>' : '') +
          (r ? '<div style="margin-top:4px">' + r + '</div>' : '') +
        '</div>';
      }).join('');
    }
    el.innerHTML = html;
  }

  async function runRetentionCheck() {
    const buttons = $$('#tab-issues [data-issue-action]');
    buttons.forEach(function (b) { b.disabled = true; });
    try {
      const res = await api('POST', '/api/retention', {});
      app.snap.retention = res.data;
      renderIssues();
      updateBadges();
      const s = res.data.summary || {};
      toast('Retention check finished: ' + (s.error || 0) + ' errors, ' + (s.warning || 0) + ' warnings' +
        (res.data.frames_checked != null ? ' · ' + res.data.frames_checked + ' stills' : ''), s.error ? 'error' : 'ok');
    } catch (err) {
      toast(err.message, 'error');
      renderIssues();
    }
  }

  async function runCheck(engineCheck, visual) {
    const buttons = $$('#tab-issues [data-issue-action]');
    buttons.forEach(function (b) { b.disabled = true; });
    const label = visual ? 'Capturing stills + running visual check…' : engineCheck ? 'Running check + engine check…' : 'Running check…';
    const card = $('#tab-issues .card .actions');
    if (card) card.setAttribute('data-running', label);
    try {
      const res = await api('POST', '/api/check', { engine_check: !!engineCheck, strict: false, visual: !!visual });
      app.snap.issues = res.data;
      renderIssues();
      updateBadges();
      Annotate.render();
      const s = res.data.summary;
      const extra = res.data.visual ? ' · ' + res.data.visual.frames_captured + ' stills' : '';
      toast('Check finished: ' + s.error + ' errors, ' + s.warning + ' warnings, ' + s.info + ' info' + extra, s.error ? 'error' : 'ok');
    } catch (err) {
      toast(err.message, 'error');
      renderIssues();
    }
  }

  /* ------------------------------------------------------------- dialogs */

  async function openSource(file, line) {
    const dlg = $('#source-dialog');
    $('#source-title').textContent = file + ':' + (line || 1);
    $('#source-content').innerHTML = '<span class="muted">Loading…</span>';
    if (!dlg.open) dlg.showModal();
    try {
      const res = await api('GET', '/api/source?file=' + encodeURIComponent(file) + '&line=' + encodeURIComponent(line || 1) + '&context=14');
      const info = res.data;
      $('#source-title').textContent = info.file + ':' + info.line + '  (lines ' + info.start_line + '–' + info.end_line + ')';
      $('#source-content').innerHTML = info.lines.map(function (ln) {
        return '<span class="ln' + (ln.n === info.line ? ' is-target' : '') + '" data-line="' + ln.n + '">' +
          '<span class="no">' + ln.n + '</span>' + esc(ln.text) + '</span>';
      }).join('');
      const target = $('#source-content .ln.is-target');
      if (target && target.scrollIntoView) target.scrollIntoView({ block: 'center' });
    } catch (err) {
      $('#source-content').innerHTML = '<span class="error-text">' + esc(err.message) + '</span>';
    }
  }

  function closeDialogs() {
    $$('dialog[open]').forEach(function (d) { d.close(); });
  }

  /* ---------------------------------------------------------------- tools */

  const TOOL_HINTS = {
    select: 'Select: drag overlay boxes, click notes. Pick a tool to mark the frame.',
    rect: 'Rect: drag on the stage to outline a defect, then write the note.',
    ellipse: 'Ellipse: drag out a circle or ellipse around the defect.',
    arrow: 'Arrow: drag from the problem toward what it points at.',
    freehand: 'Freehand: draw around the problem freehand.',
  };

  function setTool(tool) {
    if (!TOOL_HINTS[tool]) tool = 'select';
    Annotate.setTool(tool);
    $$('#stage-toolbar .tool-btn').forEach(function (b) {
      b.classList.toggle('is-active', b.getAttribute('data-tool') === tool);
    });
    const hint = $('#tool-hint');
    if (hint) {
      hint.textContent = app.pending && tool === 'select'
        ? 'Unsaved note at ' + CL.fmtTimeExact(app.pending.time_ms != null ? app.pending.time_ms : app.pending.requested_ms) + ' — type a note in the Notes tab and Save (Ctrl+Enter).'
        : TOOL_HINTS[tool];
    }
  }

  function updateHover(pt, box) {
    const el = $('#hover-readout');
    if (!el) return;
    let text;
    if (!pt) {
      text = 'pointer: —';
    } else {
      const frame = CL.msToFrame(app.timeMs, fps());
      text = 'pointer: ' + Math.round(pt.x) + ', ' + Math.round(pt.y) + ' px · frame ' + frame;
      if (box) text += ' · box ' + box.x + ',' + box.y + ' ' + box.w + '×' + box.h;
    }
    if (text !== app.lastHoverText) {
      app.lastHoverText = text;
      el.textContent = text;
    }
  }

  /* ------------------------------------------------------ annotate callbacks */

  const annotateCb = {
    getSnapshot: function () { return app.snap; },
    getTime: function () { return app.timeMs; },
    getContext: function () { return app.ctx; },
    getPending: function () { return app.pending; },
    getSelectedOverlay: function () { return app.selected.overlay; },
    getSelectedAnnotation: function () { return app.selected.ann; },
    showBoxes: function () { return app.showBoxes; },
    showAnnotations: function () { return app.showAnnotations; },
    showGuides: function () { return app.showGuides; },

    onCreateShape: function (shape) {
      if (app.pending) {
        toast('Save or cancel the pending note first.', 'error');
        setTool('select');
        return;
      }
      const requested = Math.max(0, Math.min(durationMs(), Math.round(app.timeMs)));
      app.pending = { shape: shape, requested_ms: requested, quantized_ms: requested, time_ms: requested, note: '' };
      app.selected.ann = null;
      setTool('select');
      updateStageNote();
      // Keep the playhead at the exact annotated millisecond so the mark and frame agree.
      app.collision = null;
      seek(requested, { immediate: true });
      setTab('notes');
      renderNotes();
      Annotate.render();
      updateStageNote();
      const ta = $('#pending-note');
      if (ta) ta.focus();
    },

    onHover: function (pt, box) { updateHover(pt, box); },

    onSelectAnnotation: function (id) {
      app.selected.ann = id;
      setTab('notes');
      renderNotes();
      Annotate.render();
    },

    onSelectOverlay: function (id) {
      app.selected.overlay = id;
      app.collision = null;
      setTab('layers');
      renderLayers();
      Annotate.render();
    },

    onStageClick: function (pt) {
      if (app.selected.ann || app.selected.overlay) {
        app.selected.ann = null;
        app.selected.overlay = null;
        renderLayers();
        renderNotes();
      }
      app.clickPoint = pt;
      updateHover(pt, null);
      refreshContextNow();
      Annotate.render();
    },

    onOverlayMoved: async function (id, box) {
      const payload = { box: { x: box.x, y: box.y, w: box.w, h: box.h } };
      try {
        await api('PATCH', '/api/overlays/' + encodeURIComponent(id), payload);
        app.collision = null;
        delete app.drafts.overlay;
        skipDraftCapture('overlay');
        toast(id + ' moved to ' + box.x + ',' + box.y, 'ok');
        await refreshAll({ reloadPreview: true });
      } catch (err) {
        if (err.status === 409 && err.details && err.details.collisions) {
          app.selected.overlay = id;
          app.collision = { kind: 'overlay', id: id, payload: payload, collisions: err.details.collisions, message: err.message };
          setTab('layers');
          renderLayers();
          Annotate.render();
          toast('Move blocked: ' + err.message, 'error');
        } else {
          toast(err.message, 'error');
          Annotate.render();
        }
      }
    },
  };

  /* ---------------------------------------------------------------- refresh */

  function pruneSelection() {
    const st = state();
    if (app.selected.cue && !st.captions.cues.some(function (c) { return c.id === app.selected.cue; })) {
      app.selected.cue = null;
      app.drafts.cue = null;
    }
    if (app.selected.overlay && !st.overlays.some(function (o) { return o.id === app.selected.overlay; })) {
      app.selected.overlay = null;
      app.drafts.overlay = null;
    }
    const anns = (app.snap.annotations && app.snap.annotations.annotations) || [];
    if (app.selected.ann && !anns.some(function (a) { return a.id === app.selected.ann; })) {
      app.selected.ann = null;
    }
  }

  async function refreshAll(opts) {
    opts = opts || {};
    const res = await api('GET', '/api/project');
    app.snap = res.data;
    app.pieceUrl = '/piece/' + String(app.snap.project.entry).split('/').map(encodeURIComponent).join('/');
    pruneSelection();
    updateHeader();
    updateTimeDisplay();
    updatePlayButton();
    updateBadges();
    fitStage();
    Timeline.render();
    renderContext();
    renderNotes();
    renderLayers();
    renderIssues();
    updateStageNote();
    Annotate.render();
    if (opts.reloadPreview) reloadPreview();
    else if (engine() === 'remotion') scheduleStill();
    if (opts.reloadPreview) scheduleContext(180);
    refreshContextNow();
  }

  async function doUndo() {
    try {
      const res = await api('POST', '/api/undo', {});
      const d = res.data;
      toast('Undid ' + d.undone + ' (' + (d.action || 'change') + ')', 'ok');
      app.pending = null;
      app.collision = null;
      app.drafts = { cue: null, overlay: null, newOverlay: null };
      app.skipCapture = { cue: true, overlay: true, newOverlay: true };
      await refreshAll({ reloadPreview: true });
    } catch (err) {
      if (err.status === 409 && err.details && err.details.conflicts) {
        const ok = window.confirm(
          'Undo refused because files changed after this revision:\n' + err.details.conflicts.join(', ') +
          '\n\nForce undo and lose those outside changes?'
        );
        if (!ok) return;
        try {
          const res = await api('POST', '/api/undo', { force: true });
          toast('Force-undid ' + res.data.undone, 'ok');
          await refreshAll({ reloadPreview: true });
        } catch (err2) { toast(err2.message, 'error'); }
      } else {
        toast(err.message, 'error');
      }
    }
  }

  async function doApply() {
    const btn = $('#btn-apply');
    btn.disabled = true;
    try {
      const res = await api('POST', '/api/apply', {});
      const files = res.data.files || [];
      toast('Managed layer applied' + (files.length ? ' (' + files.join(', ') + ')' : ' (already up to date)'), 'ok');
      await refreshAll({ reloadPreview: true });
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      btn.disabled = false;
    }
  }

  /* ------------------------------------------------------------------- tabs */

  function setTab(name) {
    app.tab = name;
    $$('#sidebar .tab').forEach(function (t) {
      t.classList.toggle('is-active', t.getAttribute('data-tab') === name);
    });
    $$('#sidebar .tab-panel').forEach(function (p) {
      p.classList.toggle('is-active', p.id === 'tab-' + name);
    });
    if (name === 'context') renderContext();
    if (name === 'notes') renderNotes();
    if (name === 'layers') renderLayers();
    if (name === 'issues') renderIssues();
  }

  /* ------------------------------------------------------------- bindings */

  function bindStaticEvents() {
    // Top bar
    $('#btn-play').addEventListener('click', togglePlay);
    $('#btn-step-back').addEventListener('click', function () { stepMs(-100); });
    $('#btn-step-fwd').addEventListener('click', function () { stepMs(100); });
    $('#btn-undo').addEventListener('click', doUndo);
    $('#btn-check').addEventListener('click', function () { setTab('issues'); runCheck(false); });
    if ($('#btn-visual-check')) $('#btn-visual-check').addEventListener('click', function () { setTab('issues'); runCheck(false, true); });
    $('#btn-apply').addEventListener('click', doApply);
    $('#btn-help').addEventListener('click', function () { $('#help-dialog').showModal(); });
    $('#help-close').addEventListener('click', function () { $('#help-dialog').close(); });
    $('#source-close').addEventListener('click', function () { $('#source-dialog').close(); });

    // Stage toolbar
    $$('#stage-toolbar .tool-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        if (app.pending && btn.getAttribute('data-tool') !== 'select') {
          toast('Save or cancel the pending note first.', 'error');
          return;
        }
        setTool(btn.getAttribute('data-tool'));
      });
    });
    $('#chk-boxes').addEventListener('change', function (e) {
      app.showBoxes = e.target.checked;
      Annotate.render();
    });
    $('#chk-marks').addEventListener('change', function (e) {
      app.showAnnotations = e.target.checked;
      Annotate.render();
    });
    $('#chk-guides').addEventListener('change', function (e) {
      app.showGuides = e.target.checked;
      Annotate.render();
    });
    $('#btn-zoom-out').addEventListener('click', function () { setZoom(1 / 1.15); });
    $('#btn-zoom-in').addEventListener('click', function () { setZoom(1.15); });
    $('#btn-zoom-fit').addEventListener('click', function () { app.zoom = 1; fitStage(); });

    // Timeline zoom
    $('#tl-zoom-out').addEventListener('click', function () { Timeline.zoomBy(1 / 1.5); });
    $('#tl-zoom-in').addEventListener('click', function () { Timeline.zoomBy(1.5); });

    // Tabs
    $$('#sidebar .tab').forEach(function (tab) {
      tab.addEventListener('click', function () { setTab(tab.getAttribute('data-tab')); });
    });

    // Context panel
    $('#tab-context').addEventListener('click', function (evt) {
      const ref = evt.target.closest('[data-ref-file]');
      if (ref) {
        openSource(ref.getAttribute('data-ref-file'), Number(ref.getAttribute('data-ref-line')) || 1);
        return;
      }
      const cueJump = evt.target.closest('[data-cue-jump]');
      if (cueJump) {
        const id = cueJump.getAttribute('data-cue-jump');
        app.selected.cue = id;
        setTab('layers');
        renderLayers();
        Annotate.render();
        return;
      }
      const ovJump = evt.target.closest('[data-overlay-jump]');
      if (ovJump) {
        app.selected.overlay = ovJump.getAttribute('data-overlay-jump');
        setTab('layers');
        renderLayers();
        Annotate.render();
      }
    });

    // Notes panel
    $('#tab-notes').addEventListener('click', function (evt) {
      const actionEl = evt.target.closest('[data-note-action]');
      if (actionEl) {
        evt.stopPropagation();
        noteAction(actionEl.getAttribute('data-note-action'), actionEl.getAttribute('data-id'));
        return;
      }
      const row = evt.target.closest('.row-item[data-ann-id]');
      if (row) {
        const id = row.getAttribute('data-ann-id');
        app.selected.ann = app.selected.ann === id ? null : id;
        renderNotes();
        Annotate.render();
      }
    });
    $('#tab-notes').addEventListener('input', function (evt) {
      if (evt.target && evt.target.id === 'pending-note' && app.pending) {
        app.pending.note = evt.target.value;
      }
    });

    // Layers panel
    $('#tab-layers').addEventListener('click', function (evt) {
      const actionEl = evt.target.closest('[data-layer-action]');
      if (actionEl) {
        const action = actionEl.getAttribute('data-layer-action');
        if (action === 'set-slot') return; // handled on change
        evt.stopPropagation();
        layerAction(action, actionEl);
        return;
      }
      const cueRow = evt.target.closest('[data-cue-id]');
      if (cueRow) {
        selectCue(cueRow.getAttribute('data-cue-id'));
        return;
      }
      const ovRow = evt.target.closest('[data-overlay-id]');
      if (ovRow) {
        selectOverlay(ovRow.getAttribute('data-overlay-id'));
      }
    });
    function onLayerField(evt) {
      const t = evt.target;
      if (!t) return;
      if (t.id === 'overlay-slot') {
        if (t.value && app.selected.overlay) saveOverlay({ slot: t.value });
        return;
      }
      if (t.getAttribute && t.getAttribute('data-draft')) {
        captureDraftField(t.getAttribute('data-draft'));
        const err = t.getAttribute('data-draft') === 'cue' ? $('#cue-error') : t.getAttribute('data-draft') === 'overlay' ? $('#overlay-error') : $('#new-overlay-error');
        if (err) err.hidden = true;
      }
    }
    $('#tab-layers').addEventListener('input', onLayerField);
    $('#tab-layers').addEventListener('change', onLayerField);

    // Issues panel
    $('#tab-issues').addEventListener('click', function (evt) {
      const actionEl = evt.target.closest('[data-issue-action]');
      if (actionEl) {
        const action = actionEl.getAttribute('data-issue-action');
        if (action === 'run-retention-check') { runRetentionCheck(); return; }
        runCheck(action === 'run-engine-check', action === 'run-visual-check');
        return;
      }
      const ref = evt.target.closest('[data-ref-file]');
      if (ref) {
        evt.stopPropagation();
        openSource(ref.getAttribute('data-ref-file'), Number(ref.getAttribute('data-ref-line')) || 1);
        return;
      }
      const issue = evt.target.closest('.issue');
      if (issue) {
        const raw = issue.getAttribute('data-issue-time');
        if (raw !== '' && raw != null) {
          const ms = Number(raw);
          if (Number.isFinite(ms)) seek(ms, { immediate: true });
        }
      }
    });

    // Backdrop click closes dialogs
    ['#source-dialog', '#help-dialog'].forEach(function (sel) {
      const dlg = $(sel);
      dlg.addEventListener('click', function (evt) {
        if (evt.target === dlg) dlg.close();
      });
    });

    // Keyboard
    document.addEventListener('keydown', function (evt) {
      const target = evt.target || {};
      const tag = String(target.tagName || '').toLowerCase();
      const typing = tag === 'input' || tag === 'textarea' || tag === 'select' || target.isContentEditable;
      const dialogOpen = !!document.querySelector('dialog[open]');
      if (typing) {
        if ((evt.ctrlKey || evt.metaKey) && evt.key === 'Enter' && target.id === 'pending-note' && app.pending) {
          evt.preventDefault();
          savePendingNote();
        }
        return;
      }
      if (dialogOpen) return;
      if (evt.ctrlKey || evt.metaKey) {
        if (evt.key.toLowerCase() === 'z') {
          // Ctrl/Cmd+Z maps to the inspector's safe, hash-checked undo.
          evt.preventDefault();
          doUndo();
        }
        return;
      }
      if (evt.key === ' ') {
        evt.preventDefault();
        togglePlay();
        return;
      }
      if (evt.key === 'ArrowLeft') {
        evt.preventDefault();
        if (evt.altKey) stepFrame(-1);
        else stepMs(evt.shiftKey ? -1000 : -100);
        return;
      }
      if (evt.key === 'ArrowRight') {
        evt.preventDefault();
        if (evt.altKey) stepFrame(1);
        else stepMs(evt.shiftKey ? 1000 : 100);
        return;
      }
      if (evt.key === 'Home') { evt.preventDefault(); seek(0); return; }
      if (evt.key === 'End') { evt.preventDefault(); seek(durationMs()); return; }
      if (evt.key === 'Escape') {
        if (app.pending) { cancelPending(); return; }
        if (Annotate.getTool() !== 'select') { setTool('select'); return; }
        return;
      }
      if (evt.key === '?') { $('#help-dialog').showModal(); return; }
      const key = evt.key.toLowerCase();
      const tools = { v: 'select', r: 'rect', e: 'ellipse', a: 'arrow', f: 'freehand' };
      if (tools[key]) {
        if (app.pending && tools[key] !== 'select') {
          toast('Save or cancel the pending note first.', 'error');
          return;
        }
        setTool(tools[key]);
      }
    });

    // Resize
    if (window.ResizeObserver) {
      const ro = new ResizeObserver(function () { fitStage(); });
      ro.observe($('#stage-scroll'));
    } else {
      window.addEventListener('resize', fitStage);
    }
  }

  function initTimeline() {
    Timeline.init({
      getSnapshot: function () { return app.snap; },
      getTimeMs: function () { return app.timeMs; },
      getSelectedCaption: function () { return app.selected.cue; },
      getSelectedOverlay: function () { return app.selected.overlay; },
      getSelectedAnnotation: function () { return app.selected.ann; },
      onSeek: function (ms) {
        if (app.pending) {
          // Scrubbing while a note is pending is allowed; playback is not.
          if (app.playing) stopPlayback(false);
        }
        seek(ms);
      },
      onSelect: function (kind, id, startMs) {
        if (kind === 'scene') {
          seek(startMs, { immediate: true });
          return;
        }
        if (kind === 'caption') {
          app.selected.cue = id;
          setTab('layers');
          renderLayers();
          seek(startMs);
          Annotate.render();
          return;
        }
        if (kind === 'overlay') {
          app.selected.overlay = id;
          setTab('layers');
          renderLayers();
          seek(startMs);
          Annotate.render();
          return;
        }
        if (kind === 'annotation') {
          const ann = ((app.snap.annotations && app.snap.annotations.annotations) || []).find(function (a) { return a.id === id; });
          app.selected.ann = id;
          setTab('notes');
          renderNotes();
          if (ann) seek(ann.time_ms, { immediate: true });
          Annotate.render();
        }
      },
    });
  }

  async function init() {
    bindStaticEvents();
    initTimeline();
    Annotate.init($('#overlay-svg'), annotateCb);
    $('#piece-frame').addEventListener('load', pieceFrameLoad);
    setTool('select');
    try {
      await refreshAll({ reloadPreview: true });
    } catch (err) {
      showStageMessage('Failed to load project:\n' + err.message, true);
      toast(err.message, 'error');
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
