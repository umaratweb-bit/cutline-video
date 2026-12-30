/* Cutline inspector: SVG stage overlay, annotation drawing, overlay dragging. */
(function () {
  'use strict';

  const CL = window.CL;

  const Annotate = (window.Annotate = (function () {
    const state = {
      svg: null,
      cb: null,
      tool: 'select',
      draft: null,       // {tool, start, current, points, pointerId}
      overlayDrag: null, // {id, start, origBox, currentBox, pointerId}
    };

    function init(svg, cb) {
      state.svg = svg;
      state.cb = cb;
      svg.setAttribute('data-tool', 'select');
      svg.addEventListener('pointerdown', onPointerDown);
      svg.addEventListener('pointermove', onPointerMove);
      svg.addEventListener('pointerup', onPointerUp);
      svg.addEventListener('pointercancel', onPointerCancel);
      svg.addEventListener('pointerleave', function () {
        if (!state.draft && !state.overlayDrag) cb.onHover && cb.onHover(null);
      });
    }

    function setTool(tool) {
      cancelDraft();
      state.tool = tool;
      if (state.svg) state.svg.setAttribute('data-tool', tool);
    }

    function getTool() {
      return state.tool;
    }

    function cancelDraft() {
      if (state.draft) {
        state.draft = null;
        render();
      }
    }

    function cancelAll() {
      state.draft = null;
      state.overlayDrag = null;
      if (state.svg) state.svg.classList.remove('is-dragging');
      render();
    }

    function dims() {
      const snap = state.cb.getSnapshot();
      if (!snap) return null;
      const c = snap.project.canvas;
      return { w: c.width, h: c.height, snap: snap };
    }

    function round1(v) {
      return Math.round(v * 10) / 10;
    }

    function fmtPt(p) {
      return round1(p[0]) + ',' + round1(p[1]);
    }

    function arrowHead(from, to) {
      const x1 = from[0], y1 = from[1], x2 = to[0], y2 = to[1];
      const dx = x2 - x1, dy = y2 - y1;
      const len = Math.hypot(dx, dy);
      if (len < 0.5) return { lineTo: to, points: '' };
      const ang = Math.atan2(dy, dx);
      const head = Math.min(36, Math.max(14, len * 0.22));
      const spread = 0.46;
      const p1 = [x2 - head * Math.cos(ang - spread), y2 - head * Math.sin(ang - spread)];
      const p2 = [x2 - head * Math.cos(ang + spread), y2 - head * Math.sin(ang + spread)];
      const lineTo = [x2 - head * 0.55 * Math.cos(ang), y2 - head * 0.55 * Math.sin(ang)];
      return { lineTo: lineTo, points: fmtPt(to) + ' ' + fmtPt(p1) + ' ' + fmtPt(p2) };
    }

    function shapeSvg(shape, cls, attrs) {
      if (!shape) return '';
      const extra = attrs || '';
      const c = 'class="mark-shape ' + cls + '" ' + extra;
      if (shape.kind === 'rect') {
        return '<rect ' + c + ' x="' + shape.x + '" y="' + shape.y + '" width="' + shape.w + '" height="' + shape.h + '" rx="6"/>';
      }
      if (shape.kind === 'ellipse') {
        let cx, cy, rx, ry;
        if (shape.cx !== undefined) {
          cx = Number(shape.cx); cy = Number(shape.cy); rx = Number(shape.rx); ry = Number(shape.ry);
        } else {
          cx = Number(shape.x) + Number(shape.w) / 2;
          cy = Number(shape.y) + Number(shape.h) / 2;
          rx = Number(shape.w) / 2;
          ry = Number(shape.h) / 2;
        }
        return '<ellipse ' + c + ' cx="' + round1(cx) + '" cy="' + round1(cy) + '" rx="' + round1(rx) + '" ry="' + round1(ry) + '"/>';
      }
      if (shape.kind === 'arrow') {
        const from = shape.from || shape.start;
        const to = shape.to || shape.end;
        if (!from || !to) return '';
        const head = arrowHead(from, to);
        return (
          '<line ' + c + ' x1="' + from[0] + '" y1="' + from[1] + '" x2="' + round1(head.lineTo[0]) +
          '" y2="' + round1(head.lineTo[1]) + '"/>' +
          '<polygon class="mark-arrowhead ' + cls + '" points="' + head.points + '" ' + extra + '/>'
        );
      }
      if (shape.kind === 'freehand') {
        const pts = shape.points || [];
        if (pts.length < 2) return '';
        return '<polyline ' + c + ' points="' + pts.map(fmtPt).join(' ') + '"/>';
      }
      return '';
    }

    function shapeAnchor(shape) {
      if (shape.kind === 'rect') return [shape.x, shape.y];
      if (shape.kind === 'ellipse') {
        if (shape.cx !== undefined) return [shape.cx - shape.rx, shape.cy - shape.ry];
        return [shape.x, shape.y];
      }
      if (shape.kind === 'arrow') {
        const from = shape.from || shape.start;
        return from;
      }
      const pts = shape.points || [];
      if (!pts.length) return [0, 0];
      let minX = pts[0][0], minY = pts[0][1];
      for (const p of pts) {
        if (p[0] < minX) minX = p[0];
        if (p[1] < minY) minY = p[1];
      }
      return [minX, minY];
    }

    function labelSvg(x, y, text, cls, anchor) {
      const lx = CL.clamp(x, 4, 100000);
      const ly = Math.max(22, y - 8);
      const ta = anchor ? ' text-anchor="' + anchor + '"' : '';
      return (
        '<text class="mark-label ' + (cls || '') + '" x="' + round1(lx) + '" y="' + round1(ly) + '"' + ta + '>' +
        CL.escapeHtml(text) + '</text>'
      );
    }

    function draftShape() {
      if (!state.draft) return null;
      const d = state.draft;
      if (d.tool === 'rect' || d.tool === 'ellipse') {
        const x = Math.min(d.start.x, d.current.x);
        const y = Math.min(d.start.y, d.current.y);
        const w = Math.abs(d.current.x - d.start.x);
        const h = Math.abs(d.current.y - d.start.y);
        if (w < 2 && h < 2) return null;
        return { kind: d.tool, x: round1(x), y: round1(y), w: round1(w), h: round1(h) };
      }
      if (d.tool === 'arrow') {
        if (!d.current) return null;
        return {
          kind: 'arrow',
          from: [round1(d.start.x), round1(d.start.y)],
          to: [round1(d.current.x), round1(d.current.y)],
        };
      }
      if (d.tool === 'freehand') {
        if (!d.points || d.points.length < 2) return null;
        return { kind: 'freehand', points: d.points.map(function (p) { return [round1(p[0]), round1(p[1])]; }) };
      }
      return null;
    }

    function render() {
      const svg = state.svg;
      if (!svg || !state.cb) return;
      const snap = state.cb.getSnapshot();
      if (!snap) return;
      const W = snap.project.canvas.width;
      const H = snap.project.canvas.height;
      const time = state.cb.getTime();
      svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);
      const parts = [];
      const ctx = state.cb.getContext();

      // Safe area guide
      if (state.cb.showGuides && state.cb.showGuides()) {
        const safe = (snap.project && snap.project.safe_area) || { top: 0, right: 0, bottom: 0, left: 0 };
        parts.push(
          '<g class="mark-guides"><rect x="' + safe.left + '" y="' + safe.top + '" width="' +
          Math.max(0, W - safe.left - safe.right) + '" height="' + Math.max(0, H - safe.top - safe.bottom) +
          '" class="mark-guide-rect"/><text class="mark-label" x="' + (safe.left + 8) + '" y="' + (safe.top + 22) +
          '">safe area</text></g>'
        );
      }

      // Issue markers
      const issues = (snap.issues && snap.issues.issues) || [];
      if (state.cb.showBoxes && state.cb.showBoxes()) {
        let issueSvg = '';
        for (const issue of issues) {
          if (!issue.box || issue.time_ms == null) continue;
          const start = issue.time_ms;
          const end = issue.end_ms == null ? issue.time_ms : issue.end_ms;
          if (!(time >= start - 120 && time <= Math.max(end, start) + 160)) continue;
          const b = issue.box;
          issueSvg +=
            '<rect class="mark-issue-box" x="' + (b.x - 4) + '" y="' + (b.y - 4) + '" width="' + (b.w + 8) +
            '" height="' + (b.h + 8) + '" rx="4"/>' +
            labelSvg(b.x, b.y, issue.severity === 'error' ? '✕ ' + issue.code : '! ' + issue.code, 'is-issue');
        }
        if (issueSvg) parts.push('<g class="mark-issues">' + issueSvg + '</g>');

        // Caption boxes from server context
        const caps = (ctx && ctx.active && ctx.active.captions) || [];
        let capSvg = '';
        for (const cap of caps) {
          if (!cap.box) continue;
          const b = cap.box;
          capSvg +=
            '<g class="mark-caption-group"><rect class="mark-caption-box" x="' + b.x + '" y="' + b.y +
            '" width="' + b.w + '" height="' + b.h + '" rx="8"/>' +
            labelSvg(b.x + 2, b.y, cap.id + ' caption', 'is-muted') + '</g>';
        }
        if (capSvg) parts.push('<g class="mark-captions">' + capSvg + '</g>');
      }

      // Active overlay boxes (draggable)
      const overlays = (snap.state && snap.state.overlays) || [];
      const selectedOverlay = state.cb.getSelectedOverlay ? state.cb.getSelectedOverlay() : null;
      let ovSvg = '';
      for (const ov of overlays) {
        if (!(ov.start_ms <= time && time < ov.end_ms)) continue;
        const b = ov.box;
        const cls = 'mark-overlay-group' + (ov.id === selectedOverlay ? ' is-selected' : '');
        const nearRight = b.x + b.w > W * 0.62;
        ovSvg +=
          '<g class="' + cls + '" data-ov-id="' + CL.escapeAttr(ov.id) + '">' +
          '<rect class="mark-overlay-rect" x="' + b.x + '" y="' + b.y + '" width="' + b.w + '" height="' + b.h + '" rx="8"/>' +
          labelSvg(nearRight ? b.x + b.w - 4 : b.x + 4, b.y, ov.id + ' · drag to move', 'is-overlay-label', nearRight ? 'end' : null) +
          '</g>';
      }
      if (ovSvg) parts.push('<g class="mark-overlays">' + ovSvg + '</g>');

      // Saved annotations near the current time
      if (!state.cb.showAnnotations || state.cb.showAnnotations()) {
        const anns = (snap.annotations && snap.annotations.annotations) || [];
        const selectedAnn = state.cb.getSelectedAnnotation ? state.cb.getSelectedAnnotation() : null;
        let annSvg = '';
        for (const ann of anns) {
          if (Math.abs(ann.time_ms - time) > 100) continue;
          const cls = 'mark-annotation ' + (ann.status === 'resolved' ? 'is-resolved' : 'is-open') +
            (ann.id === selectedAnn ? ' is-selected' : '');
          const anchor = shapeAnchor(ann.shape);
          annSvg +=
            '<g class="mark-ann-group ' + cls + '" data-ann-id="' + CL.escapeAttr(ann.id) + '">' +
            shapeSvg(ann.shape, cls, 'data-ann-id="' + CL.escapeAttr(ann.id) + '"') +
            labelSvg(anchor[0], anchor[1], ann.id + (ann.status === 'resolved' ? ' ✓' : ''), 'is-ann-label') +
            '</g>';
        }
        if (annSvg) parts.push('<g class="mark-annotations">' + annSvg + '</g>');
      }

      // Pending (unsaved) annotation
      const pending = state.cb.getPending ? state.cb.getPending() : null;
      if (pending && pending.shape) {
        const anchor = shapeAnchor(pending.shape);
        parts.push(
          '<g class="mark-pending">' +
          shapeSvg(pending.shape, 'is-pending', '') +
          labelSvg(anchor[0], anchor[1], 'unsaved note · ' + CL.fmtTimeExact(pending.time_ms != null ? pending.time_ms : pending.requested_ms), 'is-pending-label') +
          '</g>'
        );
      }

      // In-progress draft
      const draft = draftShape();
      if (draft) {
        parts.push('<g class="mark-draft">' + shapeSvg(draft, 'is-draft', '') + '</g>');
      }

      svg.innerHTML = parts.join('');
    }

    function beginOverlayDrag(evt, ovId) {
      const snap = state.cb.getSnapshot();
      const ov = ((snap.state && snap.state.overlays) || []).find(function (o) { return o.id === ovId; });
      if (!ov) return;
      const d = dims();
      const pt = CL.eventToComp(evt, state.svg, d.w, d.h);
      state.overlayDrag = {
        id: ovId,
        pointerId: evt.pointerId,
        start: pt,
        origBox: { x: ov.box.x, y: ov.box.y, w: ov.box.w, h: ov.box.h },
        currentBox: { x: ov.box.x, y: ov.box.y, w: ov.box.w, h: ov.box.h },
        moved: false,
      };
      state.svg.classList.add('is-dragging');
      try { state.svg.setPointerCapture(evt.pointerId); } catch (err) { /* ignore */ }
    }

    function updateOverlayDragDom() {
      const drag = state.overlayDrag;
      if (!drag) return;
      const b = drag.currentBox;
      const groups = state.svg.querySelectorAll('[data-ov-id]');
      for (const g of groups) {
        if (g.getAttribute('data-ov-id') !== drag.id) continue;
        const rect = g.querySelector('.mark-overlay-rect');
        const label = g.querySelector('.mark-label');
        if (rect) {
          rect.setAttribute('x', String(b.x));
          rect.setAttribute('y', String(b.y));
        }
        if (label) {
          const isEnd = label.getAttribute('text-anchor') === 'end';
          label.setAttribute('x', String(isEnd ? b.x + b.w - 4 : b.x + 4));
          label.setAttribute('y', String(Math.max(22, b.y - 8)));
        }
      }
    }

    function onPointerDown(evt) {
      if (evt.pointerType === 'mouse' && evt.button !== 0) return;
      const d = dims();
      if (!d) return;
      const pt = CL.eventToComp(evt, state.svg, d.w, d.h);
      if (state.tool === 'select') {
        const annEl = evt.target.closest('[data-ann-id]');
        if (annEl) {
          state.cb.onSelectAnnotation && state.cb.onSelectAnnotation(annEl.getAttribute('data-ann-id'));
          evt.preventDefault();
          return;
        }
        const ovEl = evt.target.closest('[data-ov-id]');
        if (ovEl) {
          beginOverlayDrag(evt, ovEl.getAttribute('data-ov-id'));
          evt.preventDefault();
          return;
        }
        state.cb.onStageClick && state.cb.onStageClick(pt);
        return;
      }
      if (state.draft) return;
      state.draft = {
        tool: state.tool,
        pointerId: evt.pointerId,
        start: pt,
        current: pt,
        points: [pt],
      };
      try { state.svg.setPointerCapture(evt.pointerId); } catch (err) { /* ignore */ }
      render();
      evt.preventDefault();
    }

    function onPointerMove(evt) {
      const d = dims();
      if (!d) return;
      const pt = CL.eventToComp(evt, state.svg, d.w, d.h);
      if (state.overlayDrag) {
        const drag = state.overlayDrag;
        const dx = pt.x - drag.start.x;
        const dy = pt.y - drag.start.y;
        const ob = drag.origBox;
        const nx = Math.round(CL.clamp(ob.x + dx, 0, d.w - ob.w));
        const ny = Math.round(CL.clamp(ob.y + dy, 0, d.h - ob.h));
        if (nx !== drag.origBox.x || ny !== drag.origBox.y) drag.moved = true;
        drag.currentBox = { x: nx, y: ny, w: ob.w, h: ob.h };
        updateOverlayDragDom();
        state.cb.onHover && state.cb.onHover(pt, drag.currentBox);
        return;
      }
      if (state.draft) {
        const draft = state.draft;
        draft.current = pt;
        if (draft.tool === 'freehand') {
          const last = draft.points[draft.points.length - 1];
          if (!last || Math.hypot(pt.x - last.x, pt.y - last.y) >= 1.5) {
            if (draft.points.length < 500) draft.points.push(pt);
          }
        }
        render();
        state.cb.onHover && state.cb.onHover(pt);
        return;
      }
      state.cb.onHover && state.cb.onHover(pt);
    }

    function onPointerUp(evt) {
      if (state.overlayDrag) {
        const drag = state.overlayDrag;
        state.overlayDrag = null;
        state.svg.classList.remove('is-dragging');
        try { state.svg.releasePointerCapture(evt.pointerId); } catch (err) { /* ignore */ }
        if (drag.moved) {
          state.cb.onOverlayMoved && state.cb.onOverlayMoved(drag.id, drag.currentBox);
        } else {
          state.cb.onSelectOverlay && state.cb.onSelectOverlay(drag.id);
        }
        return;
      }
      if (!state.draft) return;
      const draft = state.draft;
      state.draft = null;
      try { state.svg.releasePointerCapture(evt.pointerId); } catch (err) { /* ignore */ }
      const shape = draftShapeFrom(draft);
      if (shape) {
        state.cb.onCreateShape && state.cb.onCreateShape(shape);
      } else {
        render();
      }
    }

    function draftShapeFrom(draft) {
      if (draft.tool === 'rect' || draft.tool === 'ellipse') {
        const x1 = Math.min(draft.start.x, draft.current.x);
        const y1 = Math.min(draft.start.y, draft.current.y);
        const w = Math.abs(draft.current.x - draft.start.x);
        const h = Math.abs(draft.current.y - draft.start.y);
        if (w < 4 || h < 4) return null;
        const shape = { kind: draft.tool, x: round1(x1), y: round1(y1), w: round1(w), h: round1(h) };
        return shape;
      }
      if (draft.tool === 'arrow') {
        const dist = Math.hypot(draft.current.x - draft.start.x, draft.current.y - draft.start.y);
        if (dist < 6) return null;
        return {
          kind: 'arrow',
          from: [round1(draft.start.x), round1(draft.start.y)],
          to: [round1(draft.current.x), round1(draft.current.y)],
        };
      }
      if (draft.tool === 'freehand') {
        if (draft.points.length < 2) return null;
        return {
          kind: 'freehand',
          points: draft.points.map(function (p) { return [round1(p[0]), round1(p[1])]; }),
        };
      }
      return null;
    }

    function onPointerCancel() {
      if (state.draft) {
        state.draft = null;
        render();
      }
      if (state.overlayDrag) {
        state.overlayDrag = null;
        state.svg.classList.remove('is-dragging');
        render();
      }
    }

    return {
      init: init,
      render: render,
      setTool: setTool,
      getTool: getTool,
      cancelDraft: cancelDraft,
      cancelAll: cancelAll,
    };
  })());
})();
