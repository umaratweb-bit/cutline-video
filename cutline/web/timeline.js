/* Cutline inspector: timeline rendering and scrubbing. */
(function () {
  'use strict';

  const CL = window.CL;

  const Timeline = (window.Timeline = (function () {
    const state = {
      zoom: 1,
      opts: null,
      els: null,
      scrubbing: false,
      lastDuration: 1,
    };

    function init(opts) {
      state.opts = opts;
      state.els = {
        scroll: document.getElementById('tl-scroll'),
        inner: document.getElementById('tl-inner'),
        ruler: document.getElementById('tl-ruler'),
        scenes: document.getElementById('track-scenes'),
        captions: document.getElementById('track-captions'),
        overlays: document.getElementById('track-overlays'),
        annotations: document.getElementById('track-annotations'),
        playhead: document.getElementById('tl-playhead'),
        zoomLabel: document.getElementById('tl-zoom-label'),
      };
      bind();
      if (window.ResizeObserver) {
        const ro = new ResizeObserver(function () {
          render();
          setTime(state.opts.getTimeMs());
        });
        ro.observe(state.els.scroll);
      } else {
        window.addEventListener('resize', function () {
          render();
          setTime(state.opts.getTimeMs());
        });
      }
    }

    function snapshot() {
      return state.opts && state.opts.getSnapshot ? state.opts.getSnapshot() : null;
    }

    function durationMs() {
      const snap = snapshot();
      return snap && snap.project && snap.project.canvas ? Math.max(1, snap.project.canvas.duration_ms) : 1;
    }

    function pxPerMs() {
      const els = state.els;
      const view = Math.max(240, els.scroll.clientWidth - 2);
      const fit = view / Math.max(1, durationMs());
      return fit * state.zoom;
    }

    function seekFromClientX(clientX) {
      const inner = state.els.inner;
      const rect = inner.getBoundingClientRect();
      if (!rect.width) return;
      const frac = CL.clamp((clientX - rect.left) / rect.width, 0, 1);
      state.opts.onSeek(frac * durationMs(), { scrub: true });
    }

    function bind() {
      const els = state.els;
      els.inner.addEventListener('pointerdown', function (evt) {
        if (evt.button !== 0 && evt.pointerType === 'mouse') return;
        const block = evt.target.closest('[data-tl-kind]');
        if (block) {
          // Let the click handler select blocks; do not start a scrub.
          return;
        }
        state.scrubbing = true;
        try {
          els.inner.setPointerCapture(evt.pointerId);
        } catch (err) { /* ignore */ }
        els.inner.classList.add('is-scrubbing');
        seekFromClientX(evt.clientX);
        evt.preventDefault();
      });
      els.inner.addEventListener('pointermove', function (evt) {
        if (!state.scrubbing) return;
        seekFromClientX(evt.clientX);
      });
      function endScrub(evt) {
        if (!state.scrubbing) return;
        state.scrubbing = false;
        els.inner.classList.remove('is-scrubbing');
        try {
          els.inner.releasePointerCapture(evt.pointerId);
        } catch (err) { /* ignore */ }
      }
      els.inner.addEventListener('pointerup', endScrub);
      els.inner.addEventListener('pointercancel', endScrub);
      els.inner.addEventListener('click', function (evt) {
        const block = evt.target.closest('[data-tl-kind]');
        if (!block) return;
        const kind = block.getAttribute('data-tl-kind');
        const id = block.getAttribute('data-tl-id');
        const start = Number(block.getAttribute('data-start-ms') || 0);
        state.opts.onSelect(kind, id, start);
      });
    }

    function blockHtml(cls, kind, id, start, end, label, title, extraStyle) {
      const p = pxPerMs();
      const left = Math.max(0, start * p);
      const width = Math.max(3, (end - start) * p);
      const style = 'left:' + left.toFixed(2) + 'px;width:' + width.toFixed(2) + 'px;' + (extraStyle || '');
      return (
        '<button type="button" class="tl-block ' + cls + '" data-tl-kind="' + kind + '" data-tl-id="' +
        CL.escapeAttr(id) + '" data-start-ms="' + start + '" style="' + style + '" title="' +
        CL.escapeAttr(title) + '">' + (label ? '<span class="tl-block-text">' + CL.escapeHtml(label) + '</span>' : '') +
        '</button>'
      );
    }

    function render() {
      const els = state.els;
      if (!els) return;
      const snap = snapshot();
      if (!snap) return;
      const duration = durationMs();
      state.lastDuration = duration;
      const p = pxPerMs();
      const pps = p * 1000;
      els.inner.style.width = Math.max(els.scroll.clientWidth, duration * p).toFixed(1) + 'px';
      if (els.zoomLabel) els.zoomLabel.textContent = state.zoom + '×';

      // Ruler
      const stepSec = CL.tickStepSeconds(pps, 88);
      const stepMs = stepSec * 1000;
      let ruler = '';
      for (let t = 0; t <= duration + 0.5; t += stepMs) {
        const left = t * p;
        let label;
        if (stepSec >= 1) {
          const totalSec = Math.round(t / 1000);
          const m = Math.floor(totalSec / 60);
          const s = totalSec % 60;
          label = m + ':' + String(s).padStart(2, '0');
        } else {
          label = (t / 1000).toFixed(1) + 's';
        }
        ruler += '<div class="tl-tick" style="left:' + left.toFixed(2) + 'px"><span>' + label + '</span></div>';
      }
      els.ruler.innerHTML = ruler;

      // Scenes
      const scenes = (snap.index && snap.index.scenes) || [];
      els.scenes.innerHTML = scenes.length
        ? scenes.map(function (s) {
            return blockHtml(
              'tl-scene', 'scene', s.id || s.label || 'scene', s.start_ms, s.end_ms,
              s.label || s.id || 'scene', (s.label || s.id) + ' · ' + CL.fmtTime(s.start_ms) + '–' + CL.fmtTime(s.end_ms)
            );
          }).join('')
        : '<span class="tl-empty">no scenes</span>';

      // Captions
      const cues = (snap.state && snap.state.captions && snap.state.captions.cues) || [];
      const captionsEnabled = !snap.state || !snap.state.captions || snap.state.captions.enabled !== false;
      els.captions.innerHTML = cues.length
        ? cues.map(function (c) {
            return blockHtml(
              'tl-caption' + (captionsEnabled ? '' : ' is-disabled'), 'caption', c.id, c.start_ms, c.end_ms,
              c.text, c.id + ' · ' + CL.fmtTime(c.start_ms) + '–' + CL.fmtTime(c.end_ms) + ' · ' + c.text
            );
          }).join('')
        : '<span class="tl-empty">no captions — run cutline captions build</span>';

      // Overlays
      const overlays = (snap.state && snap.state.overlays) || [];
      els.overlays.innerHTML = overlays.length
        ? overlays.map(function (o) {
            return blockHtml(
              'tl-overlay', 'overlay', o.id, o.start_ms, o.end_ms,
              o.id + ' ' + o.text, o.id + ' · ' + CL.fmtTime(o.start_ms) + '–' + CL.fmtTime(o.end_ms) + ' · ' + o.text
            );
          }).join('')
        : '<span class="tl-empty">no overlays</span>';

      // Annotation markers
      const anns = (snap.annotations && snap.annotations.annotations) || [];
      els.annotations.innerHTML = anns.length
        ? anns.map(function (a, idx) {
            const left = a.time_ms * p;
            const top = 3 + ((idx % 3) * 6);
            const cls = 'tl-marker ' + (a.status === 'resolved' ? 'is-resolved' : 'is-open') +
              (state.opts.getSelectedAnnotation && state.opts.getSelectedAnnotation() === a.id ? ' is-selected' : '');
            const title = a.id + ' @ ' + CL.fmtTime(a.time_ms) + ' · ' + (a.note || '(no note)');
            return (
              '<button type="button" class="' + cls + '" data-tl-kind="annotation" data-tl-id="' +
              CL.escapeAttr(a.id) + '" style="left:' + left.toFixed(2) + 'px;top:' + top + 'px" title="' +
              CL.escapeAttr(title) + '" aria-label="' + CL.escapeAttr(title) + '"></button>'
            );
          }).join('')
        : '<span class="tl-empty">no notes — draw on the stage to add one</span>';

      setActiveClasses();
      setTime(state.opts.getTimeMs());
    }

    function setActiveClasses() {
      const snap = snapshot();
      if (!snap) return;
      const t = state.opts.getTimeMs();
      const els = state.els;
      els.captions.querySelectorAll('[data-tl-kind]').forEach(function (el) {
        const id = el.getAttribute('data-tl-id');
        const cue = ((snap.state && snap.state.captions && snap.state.captions.cues) || []).find(function (c) { return c.id === id; });
        el.classList.toggle('is-active', !!cue && cue.start_ms <= t && t < cue.end_ms);
        el.classList.toggle('is-selected', state.opts.getSelectedCaption && state.opts.getSelectedCaption() === id);
      });
      els.overlays.querySelectorAll('[data-tl-kind]').forEach(function (el) {
        const id = el.getAttribute('data-tl-id');
        const ov = ((snap.state && snap.state.overlays) || []).find(function (o) { return o.id === id; });
        el.classList.toggle('is-active', !!ov && ov.start_ms <= t && t < ov.end_ms);
        el.classList.toggle('is-selected', state.opts.getSelectedOverlay && state.opts.getSelectedOverlay() === id);
      });
      els.annotations.querySelectorAll('[data-tl-kind]').forEach(function (el) {
        const id = el.getAttribute('data-tl-id');
        el.classList.toggle('is-selected', !!state.opts.getSelectedAnnotation && state.opts.getSelectedAnnotation() === id);
      });
    }

    function setTime(ms) {
      const els = state.els;
      if (!els) return;
      const p = pxPerMs();
      els.playhead.style.left = (ms * p).toFixed(2) + 'px';
      setActiveClasses();
    }

    function setZoom(zoom) {
      state.zoom = CL.clamp(zoom, 1, 8);
      render();
    }

    function zoomBy(factor) {
      setZoom(state.zoom * factor);
    }

    return { init: init, render: render, setTime: setTime, setZoom: setZoom, zoomBy: zoomBy, state: state };
  })());
})();
