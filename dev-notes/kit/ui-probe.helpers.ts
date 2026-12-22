/* Copy next to ui-probe.js in the repo's e2e/helpers. See UI-STANDARD.md.
 *
 * Use at every key state, at 1180x880, 1480x1100, 2950x1100, 390x844 and dark where available:
 *   await expectCleanUI(page, { label: 'loaded-1280', panes: ['aside', 'main'] });
 *
 * DIRTY-PROFILE PASS (once per build, service worker ON, one persistent context):
 *   1. Load the PREVIOUS build first and let the service worker install.
 *   2. Serve the new build, reload (F5 only, no hard reload). The version badge must show the new hash (I10).
 *   3. Close the panel and reopen it. What was loaded must still be loaded (I9).
 *   4. Switch view A -> B fast (throttle the API ~1.5 s). No rows from A may show in B (I8).
 *   5. Plain login: no unlock, no stored state. Same data, or a stated reason (I13).
 *   6. Race (I15): fire request A then B with A's response held longer (page.route delay on A only).
 *      The view must show B's id AND B's content. Do it for loads, row/drawer opens and searches.
 *   7. One query (I16): make a run fail or hang, then sort/page/export. Map, table, count agree on one query.
 *   8. Mode and reset (I17, I18): slow the state call 1.5 s and screenshot first paint (no other mode's words);
 *      load item A, type in its fields, load B: the fields are empty or B's.
 *   Apps with no service worker: steps 1-2 are N/A (say so); steps 4 and 6-8 always run.
 *   Call expectCleanUI after each step.
 *
 * CRITIC FRAMES: capture storyboard frames in the app's shipped default state (re-fold anything a test
 * opened), and for real-estate or money apps assert no "$" amount is on screen before saving a frame
 * meant for an outside critic model (mask the cells or keep those shots in a separate folder).
 */
import { expect, type Page } from '@playwright/test';
import * as path from 'path';

export interface ProbeOpts {
  label?: string;
  maxFloat?: number;
  /** Pane selectors; each may hold at most 1 vertical scroller. Default: whole page. */
  panes?: string[];
  /** Enforce the design census (D1, D2, D6, D9, D11, D12). Default false: always returned, not failed. */
  design?: boolean;
  /** Allowed font sizes / spacing handled by the probe; max filled primary buttons per view (D6). */
  maxPrimary?: number;
  maxFontSizes?: number;
  maxToolbarControls?: number;
  /** Extra D9 toolbar selectors when the app's toolbars have no role or class hint (e.g. ['.tablebar', '.actions']). */
  toolbars?: string[];
  /** D6 filled-button selector for apps without an --accent variable (Material: '.mdc-button--unelevated'). */
  primarySelector?: string;
}

export async function expectCleanUI(page: Page, opts: ProbeOpts = {}) {
  await page.addScriptTag({ path: path.join(__dirname, 'ui-probe.js') });
  const r: any = await page.evaluate((o) => (window as any).uiProbe(o),
    { maxFloat: opts.maxFloat ?? 640, toolbars: opts.toolbars, primarySelector: opts.primarySelector });
  const tag = opts.label ? `[${opts.label}] ` : '';
  const fail = (m: string, d: unknown) => expect(false, `${tag}${m}: ${JSON.stringify(d)}`).toBe(true);

  if (opts.panes?.length) {
    for (const p of opts.panes) {
      const n: number = await page.locator(p).first().evaluate((el, scrollers: any[]) =>
        scrollers.filter((s) => {
          try { const t = document.querySelector(s.selector); return !!t && (el === t || el.contains(t)); } catch { return false; }
        }).length, r.scrollers).catch(() => 0);
      if (n > 1) fail(`I2 pane ${p} has ${n} vertical scrollers`, r.scrollers);
    }
  } else if (r.scrollers.length > 1) {
    fail('I2 more than 1 vertical scroller', r.scrollers);
  }
  if (r.horizontalOverflow.overflow) fail('I3 horizontal overflow', r.horizontalOverflow);
  if (r.offscreenAlerts.length) fail('I7 alert outside viewport', r.offscreenAlerts);
  if (r.wideFloating.length) fail('I4 floating card too wide', r.wideFloating);
  if (r.hiddenButVisible.length) fail('I1 hidden but visible', r.hiddenButVisible);
  if (r.rawI18nKeys.length) fail('I5 raw i18n keys', r.rawI18nKeys);
  if (r.pastViewport?.length) fail('D12 element runs past the viewport edge', r.pastViewport);
  if (opts.design) {
    if (r.rawTechTerms.length) fail('D11 raw technical terms on screen', r.rawTechTerms);
    if (r.truncated.length) fail('D12 truncated without title', r.truncated);
    const np = r.style.filledPrimaryButtons.count;
    if (np > (opts.maxPrimary ?? 1)) fail('D6 more than one filled primary button', r.style.filledPrimaryButtons);
    if (r.style.fontSizes.length > (opts.maxFontSizes ?? 5)) fail('D2 too many font sizes', r.style.fontSizes);
    if (r.style.fontWeights.length > 2) fail('D3 more than two font weights', r.style.fontWeights);
    if (Object.keys(r.style.offScaleSpacing).length > 0) fail('D1 off-scale spacing', r.style.offScaleSpacing);
    const big = r.toolbars.filter((t: any) => t.controls > (opts.maxToolbarControls ?? 5));
    if (big.length) fail('D9 toolbar over budget', big);
  }
  return r;
}

/** Network gate (I6). Fails on 5xx and on 4xx not in allow4xx (expected 401/404 flows pass).
 *  Call once per test: const gate = attachNetworkGate(page, { allow4xx: [401, 404] }); ... gate.assertClean(); */
export function attachNetworkGate(page: Page, o: { allow4xx?: number[] } = {}) {
  const allow = new Set(o.allow4xx ?? []);
  const bad: string[] = [];
  page.on('response', (res) => {
    const st = res.status();
    if (st >= 500 || (st >= 400 && !allow.has(st))) bad.push(`${st} ${res.request().method()} ${res.url()}`);
  });
  return { bad, assertClean: () => expect(bad, `HTTP failures: ${bad.join(' | ')}`).toEqual([]) };
}

/** Flow metrics (F4, F5). Call installFlowMetrics(page) BEFORE page.goto (addInitScript), then
 *  flowMetrics(page) after each action, or measureClick(page, locator) around a click. */
export async function installFlowMetrics(page: Page) {
  await page.addInitScript(() => {
    (window as any).__cls = 0;
    try {
      new PerformanceObserver((list) => {
        for (const e of list.getEntries() as any[]) if (!e.hadRecentInput) (window as any).__cls += e.value;
      }).observe({ type: 'layout-shift', buffered: true });
    } catch { /* unsupported: cls stays 0 */ }
  });
}

/** Click, then time until the first DOM mutation (ack). F5: <= 150 ms. */
export async function measureClick(page: Page, target: string) {
  await page.evaluate(() => {
    const w = window as any; w.__ack = null;
    w.__t0 = performance.now();
    new MutationObserver((_m, obs) => { w.__ack = performance.now() - w.__t0; obs.disconnect(); })
      .observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true });
  });
  await page.locator(target).first().click();
  await page.waitForFunction(() => (window as any).__ack !== null, null, { timeout: 5000 }).catch(() => {});
  return page.evaluate(() => (window as any).__ack as number | null);
}

/** Share of the viewport grid (12x8 cells) with no painted content inside it.
 *  Content = text runs (measured per text node), images, canvas, svg, video, form controls, skeleton/busy boxes.
 *  Rect-based, not hit-testing: a transparent overlay over a photo still counts as filled, and a container
 *  with children is never counted as content by itself (fixes 0.83-0.96 readings, 2026-11-22).
 *  Sample during a wait (F5): a ratio that stays high for over 300 ms is a blank region. */
export async function blankAreaRatio(page: Page): Promise<number> {
  return page.evaluate(() => {
    const W = innerWidth, H = innerHeight, cols = 12, rows = 8;
    const rects: DOMRect[] = [];
    const vis = (el: Element) => {
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0 || r.bottom <= 0 || r.right <= 0 || r.top >= H || r.left >= W) return false;
      const c = (el as any).checkVisibility;
      return c ? c.call(el, { opacityProperty: true, visibilityProperty: true }) : true;
    };
    const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = tw.nextNode(); n; n = tw.nextNode()) {
      if (!n.textContent || !n.textContent.trim() || !n.parentElement || !vis(n.parentElement)) continue;
      const rg = document.createRange(); rg.selectNodeContents(n);
      for (const r of Array.from(rg.getClientRects())) if (r.width > 0 && r.height > 0) rects.push(r);
    }
    document.querySelectorAll('img,canvas,svg,video,input:not([type=hidden]),select,textarea,button,[class*=skeleton],[aria-busy=true]')
      .forEach((el) => { if (vis(el)) rects.push(el.getBoundingClientRect()); });
    let blank = 0;
    for (let i = 0; i < cols; i++) for (let j = 0; j < rows; j++) {
      const x0 = i * W / cols, x1 = (i + 1) * W / cols, y0 = j * H / rows, y1 = (j + 1) * H / rows;
      if (!rects.some((r) => r.left < x1 && r.right > x0 && r.top < y1 && r.bottom > y0)) blank++;
    }
    return blank / (cols * rows);
  });
}

/** Bundle for flow-metrics.json: { cls, ackMs, blankRatio }. F4 cls < 0.05; F5 ackMs <= 150. */
export async function flowMetrics(page: Page, clickTarget?: string) {
  const ackMs = clickTarget ? await measureClick(page, clickTarget) : null;
  const blankRatio = await blankAreaRatio(page);
  const cls: number = await page.evaluate(() => (window as any).__cls ?? 0);
  return { cls, ackMs, blankRatio };
}
// The fixture that fails on console.error / pageerror / 5xx (I6) lives in fixtures.ts, see GUI-TESTING.md.
