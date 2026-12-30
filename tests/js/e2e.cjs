/* Cutline inspector browser E2E test.
 *
 * Runs against a live inspector (CUTLINE_URL) serving a fresh fixture built
 * by tests/test_browser.py. Verifies seek/playback, exact composition-pixel
 * annotation coordinates, exact millisecond timestamps, ellipse cancel,
 * caption editing with preview reload, overlay drag collision -> force ->
 * undo, check, integer time_ms context requests, point hit-testing at fit
 * and zoomed stage scale, help dialog, and a clean console.
 */
'use strict';

const assert = require('assert');
const http = require('http');

function loadPuppeteer() {
  const candidates = [
    process.env.CUTLINE_PUPPETEER,
    'puppeteer-core',
    './node_modules/puppeteer-core',
    './node_modules/hyperframes/node_modules/puppeteer-core',
  ].filter(Boolean);
  for (const name of candidates) {
    try { return require(name); } catch (_) { /* try the next one */ }
  }
  throw new Error('puppeteer-core not found. Run `npm install --no-save puppeteer-core` or set CUTLINE_PUPPETEER.');
}
const puppeteer = loadPuppeteer();

const BASE = process.env.CUTLINE_URL;
const CHROME = process.env.CUTLINE_CHROMIUM || '/usr/bin/chromium';
if (!BASE) {
  console.error('CUTLINE_URL is required');
  process.exit(2);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function getJson(path) {
  return new Promise((resolve, reject) => {
    http.get(BASE + path, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => {
        try {
          const data = JSON.parse(Buffer.concat(chunks).toString('utf8'));
          if (!data.ok) return reject(new Error('API not ok: ' + path + ' ' + JSON.stringify(data.error)));
          resolve(data.data);
        } catch (err) { reject(err); }
      });
    }).on('error', reject);
  });
}

async function waitFor(fn, label, timeout = 8000) {
  const start = Date.now();
  let last;
  while (Date.now() - start < timeout) {
    try {
      last = await fn();
      if (last) return last;
    } catch (err) { last = err; }
    await sleep(60);
  }
  throw new Error('Timed out waiting for ' + label + (last instanceof Error ? ': ' + last.message : ''));
}

let stepNo = 0;
function pass(msg) {
  stepNo += 1;
  console.log('  ok ' + stepNo + ' - ' + msg);
}

async function timelineMeta(page) {
  return page.evaluate(() => {
    const r = document.querySelector('#tl-inner').getBoundingClientRect();
    return { x: r.left, y: r.top, w: r.width, h: r.height };
  });
}

async function clickTimelineFraction(page, frac) {
  const tl = await timelineMeta(page);
  await page.mouse.click(tl.x + tl.w * frac, tl.y + tl.h - 8);
  await sleep(350);
}

async function timeDetail(page) {
  return page.evaluate(() => ({
    detail: document.querySelector('#time-detail').textContent,
    display: document.querySelector('#time-display').textContent,
  }));
}

async function svgBox(page) {
  return page.evaluate(() => {
    const r = document.querySelector('#overlay-svg').getBoundingClientRect();
    return { x: r.left, y: r.top, w: r.width, h: r.height };
  });
}

function compPoint(box, w, h, cx, cy) {
  return { x: box.x + (cx / w) * box.w, y: box.y + (cy / h) * box.h };
}

async function drag(page, from, to, steps = 10) {
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move(to.x, to.y, { steps });
  await page.mouse.up();
}

(async () => {
  const snap = await getJson('/api/project');
  const canvas = snap.project.canvas;
  const W = canvas.width, H = canvas.height, FPS = canvas.fps, DUR = canvas.duration_ms;
  assert.strictEqual(W, 960);
  assert.strictEqual(H, 540);
  assert.strictEqual(FPS, 30);
  assert.strictEqual(DUR, 8000);
  const initialOverlay = snap.state.overlays[0];
  assert(initialOverlay, 'fixture has an overlay');
  assert.strictEqual(initialOverlay.id, 'ov-1');
  assert.strictEqual(initialOverlay.slot, 'top-right');
  assert.strictEqual(initialOverlay.drive.mode, 'word');
  const initialCue = snap.state.captions.cues[0];
  const overlayMidMs = (initialOverlay.start_ms + initialOverlay.end_ms) / 2;
  const dragMs = 2600;
  assert(initialOverlay.start_ms < dragMs && initialOverlay.end_ms > dragMs, 'overlay active at drag time');
  assert(initialCue.start_ms < dragMs && initialCue.end_ms > dragMs, 'caption active at drag time');

  const browser = await puppeteer.launch({
    executablePath: CHROME,
    headless: 'new',
    args: ['--no-sandbox', '--disable-gpu', '--window-size=1500,1000', '--autoplay-policy=no-user-gesture-required'],
    defaultViewport: { width: 1500, height: 1000 },
  });
  let failed = false;
  try {
    const page = await browser.newPage();
    const logs = [];
    const contextCalls = [];
    page.on('request', (req) => {
      const u = req.url();
      if (!u.includes('/api/context')) return;
      const q = new URL(u).searchParams;
      contextCalls.push({ time_ms: q.get('time_ms'), time: q.get('time') });
    });
    page.on('console', (m) => {
      if (m.type() === 'error') {
        const t = m.text();
        // The forced-overlap probe deliberately triggers one 409 from PATCH /api/overlays.
        if (/status of 409/.test(t)) return;
        logs.push('console: ' + t);
      }
    });
    page.on('pageerror', (e) => logs.push('pageerror: ' + e.message));
    page.on('requestfailed', (r) => {
      const reason = r.failure() && r.failure().errorText;
      if (reason === 'net::ERR_ABORTED') return; // iframe reload after a managed-layer commit
      logs.push('requestfailed: ' + r.url() + ' ' + reason);
    });

    // 1. Load inspector and wait for snapshot + iframe runtime.
    await page.goto(BASE + '/', { waitUntil: 'networkidle2' });
    await page.waitForFunction(() => document.querySelector('#project-name').textContent !== 'loading…', { timeout: 8000 });
    await waitFor(async () => {
      const frame = page.frames().find((f) => f.url().includes('/piece/'));
      if (!frame) return false;
      try {
        return await frame.evaluate(() => !!(window.__timelines && window.__cutline));
      } catch (err) { return false; }
    }, 'piece iframe runtime');

    const head = await page.evaluate(() => ({
      name: document.querySelector('#project-name').textContent,
      engine: document.querySelector('#engine-badge').textContent,
      canvas: document.querySelector('#canvas-spec').textContent,
      iframeSrc: document.querySelector('#piece-frame').getAttribute('src'),
      tracks: {
        scenes: document.querySelectorAll('#track-scenes .tl-block').length,
        captions: document.querySelectorAll('#track-captions .tl-block').length,
        overlays: document.querySelectorAll('#track-overlays .tl-block').length,
      },
      idleStageHidden: document.querySelector('#stage-message').hidden,
      context: document.querySelector('#tab-context').innerText.replace(/\s+/g, ' ').slice(0, 200),
      activeTab: document.querySelector('#sidebar .tab.is-active').getAttribute('data-tab'),
    }));
    assert.strictEqual(head.engine, 'hyperframes');
    assert(head.canvas.includes('960×540 · 30 fps'), 'canvas spec: ' + head.canvas);
    assert(head.iframeSrc.includes('/piece/'), 'iframe src');
    assert.strictEqual(head.tracks.scenes, 2);
    assert.strictEqual(head.tracks.captions, 2);
    assert.strictEqual(head.tracks.overlays, 1);
    assert.strictEqual(head.idleStageHidden, true);
    assert.strictEqual(head.activeTab, 'context');
    assert(head.context.length > 20);
    pass('inspector loads header, timeline tracks, context, and iframe');

    const frameInfo = await page.evaluate(() => {
      const frame = document.querySelector('#piece-frame').contentWindow;
      return {
        timeline: !!(frame.__timelines && frame.__timelines.main),
        cutlineKeys: Object.keys(frame.__cutline || {}).sort(),
        version: frame.__cutline && frame.__cutline.version,
        duration: frame.__cutline && frame.__cutline.data.duration_ms,
        itemIds: frame.__cutline ? frame.__cutline.data.items.map((i) => i.id) : [],
      };
    });
    assert.strictEqual(frameInfo.timeline, true);
    assert.deepStrictEqual(frameInfo.cutlineKeys, ['data', 'render', 'version']);
    assert.strictEqual(frameInfo.version, 1);
    assert.strictEqual(frameInfo.duration, 8000);
    assert.deepStrictEqual(frameInfo.itemIds.slice().sort(), ['c1', 'c2', 'ov-1']);
    pass('iframe exposes timeline and window.__cutline {version,data,render}');

    // 2. Step 5 x 0.1s = 500 ms -> frame 15; dot tween follows time.
    for (let i = 0; i < 5; i++) await page.click('#btn-step-fwd');
    await sleep(250);
    const stepped = await timeDetail(page);
    assert.strictEqual(stepped.detail, '500 ms · frame 15');
    assert.strictEqual(stepped.display, '00:00.5');
    let frame = page.frames().find((f) => f.url().includes('/piece/'));
    const dot = await frame.evaluate(() => {
      const m = new DOMMatrixReadOnly(getComputedStyle(document.querySelector('#dot')).transform);
      return { x: m.m41, y: m.m42, time: document.querySelector('#dot') && window.__timelines.main.time() };
    });
    assert(Math.abs(dot.x - 520 * 0.5 / 8) < 0.6, 'dot x at 0.5s: ' + dot.x);
    assert(Math.abs(dot.time - 0.5) < 0.01, 'gsap timeline time: ' + dot.time);
    pass('5 steps = 500 ms / frame 15 and the GSAP tween matches');

    // 3. Home resets; timeline click seeks to 50% (4.0 s).
    await page.evaluate(() => { if (document.activeElement) document.activeElement.blur(); });
    await page.keyboard.press('Home');
    await sleep(200);
    assert.strictEqual((await timeDetail(page)).detail, '0 ms · frame 0');
    await clickTimelineFraction(page, 0.5);
    const mid = await timeDetail(page);
    const midMs = parseInt(mid.detail, 10);
    assert(Math.abs(midMs - 4000) <= 30, 'timeline click 50%: ' + mid.detail);
    assert.strictEqual(mid.display, '00:04.0');
    pass('Home resets and timeline click seeks to 4.0 s');

    // 4. Seek near 1.2 s, draw a rect in composition pixels, save note at 1.2 s.
    await clickTimelineFraction(page, 1.2 / 8);
    const beforeDraw = await timeDetail(page);
    const drawMs = parseInt(beforeDraw.detail, 10);
    const drawFrame = Math.floor((drawMs * 30) / 1000 + 0.5);
    assert(drawMs >= 1140 && drawMs <= 1260, 'seek near 1.2s: ' + beforeDraw.detail);
    await page.click('#stage-toolbar [data-tool="rect"]');
    let box = await svgBox(page);
    const p1 = compPoint(box, W, H, 120, 90);
    const p2 = compPoint(box, W, H, 360, 250);
    await drag(page, p1, p2, 12);
    await waitFor(() => page.$('#pending-note'), 'pending note card');
    const pending = await page.evaluate(() => ({
      tab: document.querySelector('#sidebar .tab.is-active').getAttribute('data-tab'),
      card: document.querySelector('.pending-card').innerText.replace(/\s+/g, ' '),
      stageNote: document.querySelector('#stage-note').textContent,
      time: document.querySelector('#time-detail').textContent,
    }));
    assert.strictEqual(pending.tab, 'notes');
    assert(pending.card.includes(drawMs + ' ms'), 'pending card shows exact ms: ' + pending.card);
    assert(pending.card.includes('exact milliseconds'), 'pending card says exact ms: ' + pending.card);
    assert(pending.stageNote.includes('(' + drawMs + ' ms)'), 'stage note shows exact ms: ' + pending.stageNote);
    assert.strictEqual(pending.time, drawMs + ' ms · frame ' + drawFrame);
    await page.type('#pending-note', 'Caption overlaps the timer label — move it up.');
    await page.click('[data-note-action="save-pending"]');
    await waitFor(async () => {
      const s = await getJson('/api/project');
      return s.annotations.annotations.length === 1 && s.annotations.annotations[0].note;
    }, 'saved annotation');
    const afterNote = await getJson('/api/project');
    const ann = afterNote.annotations.annotations[0];
    assert.strictEqual(ann.id, 'n-001');
    assert.strictEqual(ann.time_ms, drawMs, 'annotation keeps exact ms: ' + ann.time_ms + ' vs drawn ' + drawMs);
    assert.strictEqual(ann.requested_time_ms, drawMs);
    assert.strictEqual(ann.frame, drawFrame);
    assert.strictEqual(ann.note, 'Caption overlaps the timer label — move it up.');
    assert.deepStrictEqual(ann.shape, { kind: 'rect', x: 120, y: 90, w: 240, h: 160 });
    assert.strictEqual(ann.canvas.width, W);
    assert.strictEqual(ann.canvas.height, H);
    assert.strictEqual(ann.context.at_ms, drawMs);
    assert.strictEqual(ann.context.frame, drawFrame);
    assert(ann.context.scenes.some((s) => s.id === 'one'), 'context scene one');
    await waitFor(() => page.evaluate(() => document.querySelector('#notes-count').textContent === '1'), 'notes badge');
    const markCount = await page.evaluate(() => document.querySelectorAll('#overlay-svg .mark-annotation').length);
    assert(markCount >= 1, 'saved mark rendered on stage');
    assert.strictEqual((await timeDetail(page)).detail, drawMs + ' ms · frame ' + drawFrame);
    pass('rect drag maps to exact composition px 120,90 240×160; note saved at exact ' + drawMs + ' ms / frame ' + drawFrame);

    // 5. Draw an ellipse, then cancel it; nothing persists.
    await page.click('#stage-toolbar [data-tool="ellipse"]');
    box = await svgBox(page);
    await drag(page, compPoint(box, W, H, 500, 200), compPoint(box, W, H, 700, 360), 8);
    await waitFor(() => page.$('#pending-note'), 'pending ellipse');
    await page.click('[data-note-action="cancel-pending"]');
    await waitFor(async () => !(await page.$('#pending-note')), 'pending ellipse cancelled');
    const afterCancel = await getJson('/api/project');
    assert.strictEqual(afterCancel.annotations.annotations.length, 1);
    pass('ellipse draft cancels without persisting');

    // 6. Layers: edit caption text and confirm preview reloads with new managed markup.
    await page.click('#sidebar .tab[data-tab="layers"]');
    await waitFor(() => page.$('#tab-layers [data-cue-id="c1"]'), 'layer rows');
    const layerInfo = await page.evaluate(() => ({
      cues: document.querySelectorAll('#tab-layers [data-cue-id]').length,
      overlays: document.querySelectorAll('#tab-layers [data-overlay-id]').length,
    }));
    assert.strictEqual(layerInfo.cues, 2);
    assert.strictEqual(layerInfo.overlays, 1);
    await page.click('#tab-layers [data-cue-id="c1"]');
    await waitFor(() => page.$('#cue-text'), 'cue editor');
    assert.strictEqual(await page.$eval('#cue-text', (el) => el.value), initialCue.text);
    await page.click('#cue-text');
    await page.keyboard.down('Control');
    await page.keyboard.press('KeyA');
    await page.keyboard.up('Control');
    const newText = 'Hello from Cutline, opening scene.';
    await page.keyboard.type(newText);
    await page.click('[data-layer-action="save-cue"]');
    await waitFor(async () => {
      const s = await getJson('/api/project');
      return s.state.captions.cues.find((c) => c.id === 'c1').text === newText;
    }, 'caption c1 updated in state');
    await waitFor(() => page.evaluate(() => document.querySelector('#toasts').innerText.includes('Caption c1 saved')), 'caption toast');
    await waitFor(async () => {
      const f = page.frames().find((x) => x.url().includes('/piece/'));
      if (!f) return false;
      try {
        return await f.evaluate((txt) => {
          const layer = document.getElementById('cutline-layer');
          return !!(layer && layer.innerText.replace(/\s+/g, ' ').includes(txt));
        }, 'Hello from Cutline, opening scene.');
      } catch (err) { return false; }
    }, 'iframe reloaded with edited caption');
    const htmlAfterCue = await (await fetch(BASE + '/piece/index.html')).text();
    assert(htmlAfterCue.replace(/<br>/g, ' ').includes(newText));
    assert.strictEqual((htmlAfterCue.match(/<!-- cutline:begin layer -->/g) || []).length, 1);
    pass('caption edit persists, managed markers stay single, preview reloads');

    // 7. Drag overlay into caption band -> 409 collision card -> force save -> undo.
    await clickTimelineFraction(page, dragMs / DUR);
    const dragTime = await timeDetail(page);
    assert(dragTime.detail.startsWith('26'), 'drag time near 2.6 s: ' + dragTime.detail);
    await waitFor(() => page.$('#overlay-svg [data-ov-id="ov-1"] .mark-overlay-rect'), 'overlay mark');
    await page.click('#stage-toolbar [data-tool="select"]');
    box = await svgBox(page);
    const ovRect = await page.evaluate(() => {
      const r = document.querySelector('#overlay-svg [data-ov-id="ov-1"] .mark-overlay-rect').getBoundingClientRect();
      return { x: r.left, y: r.top, w: r.width, h: r.height };
    });
    const target = compPoint(box, W, H, 480, 404); // inside caption box 96..864 x 336..478
    await drag(page, { x: ovRect.x + ovRect.w / 2, y: ovRect.y + ovRect.h / 2 }, target, 12);
    await waitFor(() => page.$('#collision-card'), 'collision card');
    const collision = await page.evaluate(() => ({
      text: document.querySelector('#collision-card').innerText.replace(/\s+/g, ' '),
      tab: document.querySelector('#sidebar .tab.is-active').getAttribute('data-tab'),
      forceBtn: !!document.querySelector('[data-layer-action="force-save"]'),
    }));
    assert.strictEqual(collision.tab, 'layers');
    assert(collision.forceBtn);
    assert(collision.text.toLowerCase().includes('collision blocked'), 'collision text: ' + collision.text);
    assert(collision.text.toLowerCase().includes('caption') || collision.text.toLowerCase().includes('c1'), 'collision mentions caption: ' + collision.text);
    const blockedState = await getJson('/api/project');
    assert.deepStrictEqual(blockedState.state.overlays[0].box, initialOverlay.box, 'blocked drag did not persist');
    assert.strictEqual(blockedState.state.overlays[0].slot, 'top-right');
    await page.click('[data-layer-action="force-save"]');
    await waitFor(async () => {
      const s = await getJson('/api/project');
      const ov = s.state.overlays[0];
      return !ov.slot && JSON.stringify(ov.box) !== JSON.stringify(initialOverlay.box) && ov.box;
    }, 'forced overlay save persisted');
    const forced = (await getJson('/api/project')).state.overlays[0];
    assert(forced.box.x >= 0 && forced.box.y >= 0 && forced.box.x + forced.box.w <= W && forced.box.y + forced.box.h <= H, 'box inside canvas');
    assert(Math.abs((forced.box.x + forced.box.w / 2) - 480) <= 2, 'box center x near 480: ' + JSON.stringify(forced.box));
    assert(Math.abs((forced.box.y + forced.box.h / 2) - 404) <= 2, 'box center y near 404: ' + JSON.stringify(forced.box));
    await waitFor(() => page.evaluate(() => document.querySelector('#toasts').innerText.includes('Overlap kept for ov-1')), 'force save toast');
    // Undo restores box + slot and keeps earlier caption edit.
    await page.click('#btn-undo');
    await waitFor(async () => {
      const s = await getJson('/api/project');
      const ov = s.state.overlays[0];
      return ov.slot === 'top-right' && JSON.stringify(ov.box) === JSON.stringify(initialOverlay.box);
    }, 'undo restored overlay');
    await waitFor(() => page.evaluate(() => document.querySelector('#toasts').innerText.includes('Undid r')), 'undo toast');
    const afterUndo = await getJson('/api/project');
    assert.strictEqual(afterUndo.state.captions.cues.find((c) => c.id === 'c1').text, newText);
    assert.strictEqual(afterUndo.annotations.annotations.length, 1);
    assert.strictEqual(afterUndo.annotations.annotations[0].status, 'open');
    pass('overlay drag collision blocks, force-save persists at drag point, undo restores box and slot');

    // 8. Issues tab: run check -> 0 errors.
    await page.click('#sidebar .tab[data-tab="issues"]');
    await page.click('[data-issue-action="run-check"]');
    await waitFor(() => page.evaluate(() => !document.querySelector('#tab-issues').innerHTML.includes('data-running') && document.querySelector('#toasts').innerText.includes('Check finished')), 'check finished');
    const issues = await page.evaluate(() => ({
      text: document.querySelector('#tab-issues').innerText.replace(/\s+/g, ' '),
      badge: document.querySelector('#issues-badge').textContent,
      badgeTitle: document.querySelector('#issues-badge').title,
    }));
    assert(issues.text.toLowerCase().includes('0 errors'), 'check shows 0 errors: ' + issues.text.slice(0, 160));
    assert(!issues.badge.includes('E'), 'issues badge has no errors: ' + issues.badge);
    pass('Issues tab runs check and reports 0 errors');

    // 9. Context tab: stage click hit-tests a composition point.
    await page.click('#sidebar .tab[data-tab="context"]');
    await clickTimelineFraction(page, dragMs / DUR);
    box = await svgBox(page);
    const emptyPt = compPoint(box, W, H, 30, 30);
    await page.mouse.click(emptyPt.x, emptyPt.y);
    await waitFor(() => page.evaluate(() => /point/i.test(document.querySelector('#tab-context').innerText) && document.querySelector('#tab-context').innerText.includes('px')), 'context point shown');
    const ctxText = await page.evaluate(() => document.querySelector('#tab-context').innerText.replace(/\s+/g, ' '));
    assert(ctxText.includes('30, 30 px'), 'pointer coordinates: ' + ctxText.slice(0, 300));
    await page.mouse.click(target.x, target.y);
    await waitFor(() => page.evaluate(() => /caption c1/i.test(document.querySelector('#tab-context').innerText)), 'point hit-test on caption');
    const hitText = await page.evaluate(() => document.querySelector('#tab-context').innerText.replace(/\s+/g, ' '));
    assert(/caption c1/i.test(hitText), 'caption hit at 480,404: ' + hitText.slice(0, 400));
    // Clicking an overlay in Select mode selects it in Layers without moving it.
    const ovCenter = compPoint(box, W, H,
      initialOverlay.box.x + initialOverlay.box.w / 2,
      initialOverlay.box.y + initialOverlay.box.h / 2);
    await page.mouse.click(ovCenter.x, ovCenter.y);
    await waitFor(() => page.$('#overlay-text'), 'overlay selected in Layers');
    const sel = await page.evaluate(() => ({
      tab: document.querySelector('#sidebar .tab.is-active').getAttribute('data-tab'),
      text: document.querySelector('#overlay-text').value,
      collision: !!document.querySelector('#collision-card'),
    }));
    assert.strictEqual(sel.tab, 'layers');
    assert.strictEqual(sel.text, 'KEY POINT');
    assert.strictEqual(sel.collision, false);
    const clickState = await getJson('/api/project');
    assert.deepStrictEqual(clickState.state.overlays[0].box, initialOverlay.box);
    assert(contextCalls.length > 0, 'context API was queried');
    assert(contextCalls.every((c) => c.time_ms !== null && /^\d+$/.test(c.time_ms) && c.time === null),
      'context queries must use integer time_ms only: ' + JSON.stringify(contextCalls.slice(-4)));
    pass('Context tab reports pointer px and hit-tests caption; calls use integer time_ms; clicking overlay selects without moving');

    // 10. Zoomed stage still maps pointer events to exact composition pixels.
    await page.click('#sidebar .tab[data-tab="context"]');
    await page.click('#btn-zoom-in');
    await page.click('#btn-zoom-in');
    await sleep(200);
    box = await svgBox(page);
    const zoomed = await page.evaluate(() => ({
      transform: document.querySelector('#stage-scale').style.transform,
      label: document.querySelector('#zoom-label').textContent,
    }));
    assert(zoomed.transform.startsWith('scale('), 'stage transform: ' + JSON.stringify(zoomed));
    const zoomPt = compPoint(box, W, H, 480, 260);
    await page.mouse.click(zoomPt.x, zoomPt.y);
    await waitFor(async () => {
      const t = await page.evaluate(() => document.querySelector('#tab-context').innerText.replace(/\s+/g, ' '));
      const m = t.match(/point\s+([\d.]+),\s*([\d.]+)\s*px/);
      return !!m && Math.abs(parseFloat(m[1]) - 480) <= 1.5 && Math.abs(parseFloat(m[2]) - 260) <= 1.5;
    }, 'zoomed composition point mapping');
    const zoomCtx = await page.evaluate(() => document.querySelector('#tab-context').innerText.replace(/\s+/g, ' '));
    assert(/point\s+480(?:\.\d+)?,\s*260(?:\.\d+)?\s*px/.test(zoomCtx), 'zoomed point readout: ' + zoomCtx.slice(0, 260));
    await page.click('#btn-zoom-fit');
    pass('zoomed stage maps pointer to composition px 480,260 (' + zoomed.label + ')');

    // 11. Help dialog opens and closes.
    await page.click('#btn-help');
    await sleep(120);
    assert.strictEqual(await page.evaluate(() => document.querySelector('#help-dialog').open), true);
    await page.click('#help-close');
    await sleep(120);
    assert.strictEqual(await page.evaluate(() => document.querySelector('#help-dialog').open), false);
    pass('Help dialog opens and closes');

    // 12. Console stayed clean (expected 409 filtered).
    assert.deepStrictEqual(logs, [], 'browser console errors: ' + JSON.stringify(logs, null, 2));
    pass('no unexpected browser console errors or failed requests');
  } catch (err) {
    failed = true;
    console.error('E2E FAILED:', err && err.stack ? err.stack : err);
  } finally {
    await browser.close();
  }
  if (failed) process.exit(1);
  console.log('E2E PASSED (' + stepNo + ' checks)');
})().catch((err) => {
  console.error('E2E CRASHED:', err && err.stack ? err.stack : err);
  process.exit(1);
});
