#!/usr/bin/env node
// Real-browser WebKit/Chromium performance, chrome-budget, and regression probe for ara-web,
// with optional side-by-side comparison against T3 Code Web.
//
// Usage:
//   node browser-perf.mjs [--url http://127.0.0.1:8000] [--devices iphone-18-pro,desktop-1440]
//        [--engine auto|webkit|chromium] [--compare-t3] [--t3-url http://100.65.51.20:3773]
//        [--t3-base-dir ~/.t3] [--screenshot-dir <dir>] [--output <path.json>] [--fail-on-errors]
//
// Zero LLM turns. Measures cold load / FCP / interactive readiness, JS/CSS transfer KB, DOM node
// count, header/composer heights & reading-viewport %, typing responsiveness, mobile drawer toggle
// latency, CLS, LoAF/long-task jank, and browser errors (console/pageerror/failed requests).
import { createRequire } from 'node:module';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import url from 'node:url';

const here = path.dirname(url.fileURLToPath(import.meta.url));
const pwDir = execFileSync(path.join(here, 'setup-playwright.sh'), { encoding: 'utf8' }).trim();
const require = createRequire(path.join(pwDir, 'package.json'));
const { chromium, webkit } = require('playwright');
const DEVICES = JSON.parse(fs.readFileSync(path.join(here, 'devices.json'), 'utf8'));

function parseArgs(argv) {
  const opts = {
    url: process.env.ARA_PERF_URL || 'http://127.0.0.1:8000',
    token: process.env.ARA_SERVER_TOKEN || '',
    devices: ['iphone-18-pro', 'desktop-1440'],
    engine: 'auto',
    compareT3: false,
    t3Url: 'http://100.65.51.20:3773',
    t3BaseDir: path.join(os.homedir(), '.t3'),
    screenshotDir: null,
    output: null,
    failOnErrors: false,
    color: 'dark',
  };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--url') opts.url = argv[++i];
    else if (a === '--token') opts.token = argv[++i];
    else if (a === '--devices') opts.devices = argv[++i].split(',').map((s) => s.trim()).filter(Boolean);
    else if (a === '--engine') opts.engine = argv[++i];
    else if (a === '--compare-t3') opts.compareT3 = true;
    else if (a === '--t3-url') { opts.t3Url = argv[++i]; opts.compareT3 = true; }
    else if (a === '--t3-base-dir') opts.t3BaseDir = argv[++i];
    else if (a === '--screenshot-dir') opts.screenshotDir = argv[++i];
    else if (a === '--output') opts.output = argv[++i];
    else if (a === '--color') opts.color = argv[++i];
    else if (a === '--fail-on-errors') opts.failOnErrors = true;
    else if (a === '-h' || a === '--help') {
      console.log(
        'Usage: node browser-perf.mjs [--url URL] [--devices iphone-18-pro,desktop-1440] ' +
        '[--engine auto|webkit|chromium] [--compare-t3] [--t3-url URL] [--screenshot-dir DIR] ' +
        '[--output FILE.json] [--fail-on-errors]',
      );
      process.exit(0);
    } else {
      throw new Error(`Unknown flag: ${a}`);
    }
  }
  return opts;
}

function getDevice(id) {
  const d = DEVICES.devices.find((x) => x.id === id);
  if (!d) throw new Error(`Unknown device '${id}' in devices.json`);
  return d;
}

function viewportFor(device) {
  if (device.kind === 'desktop') return { width: device.screen.w, height: device.screen.h, mode: 'screen' };
  if (device.safari?.portrait) return { width: device.safari.portrait.w, height: device.safari.portrait.h, mode: 'safari' };
  return { width: device.screen.w, height: device.screen.h, mode: 'screen' };
}

function contextOptsFor(device, color) {
  const vp = viewportFor(device);
  if (device.kind === 'desktop') {
    return { viewport: { width: vp.width, height: vp.height }, deviceScaleFactor: device.dpr ?? 1, colorScheme: color };
  }
  return {
    viewport: { width: vp.width, height: vp.height },
    screen: { width: device.screen.w, height: device.screen.h },
    deviceScaleFactor: device.dpr,
    isMobile: true,
    hasTouch: true,
    userAgent: DEVICES.userAgents[device.ua] ?? undefined,
    colorScheme: color,
  };
}

const browserPool = {};
async function acquireBrowser(engine) {
  if (browserPool[engine]) return { browser: browserPool[engine], actualEngine: engine };
  if (engine === 'webkit') {
    try {
      const ws = execFileSync(path.join(here, 'pw-webkit.sh'), ['start'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim();
      browserPool.webkit = await webkit.connect(ws);
      return { browser: browserPool.webkit, actualEngine: 'webkit' };
    } catch (e) {
      console.error(`[browser-perf] WebKit container unavailable (${e.message.split('\n')[0]}); falling back to chromium.`);
      if (!browserPool.chromium) browserPool.chromium = await chromium.launch();
      return { browser: browserPool.chromium, actualEngine: 'chromium' };
    }
  }
  browserPool.chromium = await chromium.launch();
  return { browser: browserPool.chromium, actualEngine: 'chromium' };
}

async function closeAllBrowsers() {
  for (const b of Object.values(browserPool)) await b.close().catch(() => {});
}

function mintT3PairingUrl(baseDir, label) {
  const out = execFileSync('t3', ['pair', '--base-dir', baseDir, '--label', label], { encoding: 'utf8' });
  const m = out.match(/Pairing URL:\s*(\S+)/);
  if (!m) throw new Error('Could not parse Pairing URL from `t3 pair`');
  return m[1];
}

async function attachObservers(page) {
  await page.addInitScript(() => {
    window.__bp = { cls: 0, loaf: [], longTasks: [], fcp: null };
    try {
      new PerformanceObserver((l) => {
        for (const e of l.getEntries()) {
          if (e.name === 'first-contentful-paint' && window.__bp.fcp === null) {
            window.__bp.fcp = Math.round(e.startTime);
          }
        }
      }).observe({ type: 'paint', buffered: true });
    } catch {}
    try {
      new PerformanceObserver((l) => {
        for (const e of l.getEntries()) {
          if (!e.hadRecentInput) window.__bp.cls += e.value;
        }
      }).observe({ type: 'layout-shift', buffered: true });
    } catch {}
    try {
      new PerformanceObserver((l) => {
        for (const e of l.getEntries()) {
          if (e.duration >= 50) window.__bp.loaf.push(Math.round(e.duration));
        }
      }).observe({ type: 'long-animation-frame', buffered: true });
    } catch {}
    try {
      new PerformanceObserver((l) => {
        for (const e of l.getEntries()) {
          if (e.duration >= 50) window.__bp.longTasks.push(Math.round(e.duration));
        }
      }).observe({ type: 'longtask', buffered: true });
    } catch {}
  });
}

async function probeApp({
  appKind,
  targetUrl,
  device,
  engine,
  color,
  extraHeaders = {},
  screenshotDir = null,
  t3BaseDir = null,
}) {
  const wantedEngine = engine === 'auto' ? (device.kind === 'desktop' ? 'chromium' : 'webkit') : engine;
  const { browser, actualEngine } = await acquireBrowser(wantedEngine);
  const ctxOpts = contextOptsFor(device, color);
  const context = await browser.newContext({ ...ctxOpts, extraHTTPHeaders: extraHeaders });
  const page = await context.newPage();
  await attachObservers(page);

  const errors = { consoleErrors: [], pageErrors: [], failedRequests: [] };
  page.on('console', (m) => { if (m.type() === 'error') errors.consoleErrors.push(m.text()); });
  page.on('pageerror', (e) => errors.pageErrors.push(e.message));
  page.on('requestfailed', (r) => {
    const err = r.failure()?.errorText ?? '';
    if (!/ERR_ABORTED|cancelled|Load request cancelled/i.test(err)) {
      errors.failedRequests.push(`${r.method()} ${r.url()} ${err}`);
    }
  });

  // For T3 Code Web, pair first in a warm-up navigation if needed, then measure a clean reload
  if (appKind === 't3-web' && t3BaseDir) {
    const pairUrl = mintT3PairingUrl(t3BaseDir, `BrowserPerf ${device.id}`);
    await page.goto(pairUrl, { waitUntil: 'domcontentloaded', timeout: 30000 });
    await page.waitForTimeout(1500);
    // Reload onto base URL cleanly with empty error log to measure steady-state authenticated load
    errors.consoleErrors.length = 0;
    errors.pageErrors.length = 0;
    errors.failedRequests.length = 0;
  }

  const navStart = Date.now();
  await page.goto(targetUrl, { waitUntil: 'domcontentloaded', timeout: 30000 });

  const composerSel = appKind === 'ara-web'
    ? '#ara-prompt-input:not([disabled])'
    : 'textarea, [contenteditable="true"], [role="textbox"]';
  await page.locator(composerSel).first().waitFor({ state: 'visible', timeout: 30000 });
  const readyMs = Date.now() - navStart;
  await page.waitForTimeout(500);

  if (screenshotDir) {
    fs.mkdirSync(screenshotDir, { recursive: true });
    await page.screenshot({ path: path.join(screenshotDir, `${device.id}-${appKind}-home.png`) });
  }

  // Collect navigation + transfer + geometry metrics
  const baseMetrics = await page.evaluate((kind) => {
    const nav = performance.getEntriesByType('navigation')[0];
    const resources = performance.getEntriesByType('resource');
    let totalBytes = (nav?.encodedBodySize || nav?.transferSize || 0);
    let jsBytes = 0;
    let cssBytes = 0;
    for (const r of resources) {
      const sz = r.encodedBodySize || r.transferSize || 0;
      totalBytes += sz;
      if (r.initiatorType === 'script' || /\.m?js(\?|$)/.test(r.name)) jsBytes += sz;
      if (r.initiatorType === 'link' || /\.css(\?|$)/.test(r.name)) cssBytes += sz;
    }

    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const overflowPx = Math.max(0, Math.round(document.documentElement.scrollWidth - vw));

    // Measure top header bar (strictly a shallow top-anchored strip, never a full-height sidebar/wrapper)
    const headerCandidates = kind === 'ara-web'
      ? Array.from(document.querySelectorAll('header, .topbar, .workspace-header'))
      : Array.from(document.querySelectorAll('header, [role="banner"], [data-slot="sidebar-inset"] header, [data-slot="sidebar-inset"] > div'));
    const headerRect = headerCandidates
      .map((el) => el.getBoundingClientRect())
      .find((r) => r.width >= vw * 0.4 && r.height >= 28 && r.height <= vh * 0.2 && r.top >= -2 && r.top <= 40) || null;

    const composerInput = kind === 'ara-web'
      ? document.querySelector('#ara-prompt-input')
      : document.querySelector('textarea, [contenteditable="true"], [role="textbox"]');
    const composerBox = composerInput
      ? (composerInput.closest('form, .composer, .composer-wrap, .composer-shell, [data-slot="composer"]') || composerInput.parentElement)
      : null;

    const composerRect = composerBox ? composerBox.getBoundingClientRect() : null;
    const headerH = headerRect ? Math.round(headerRect.height) : 0;
    const composerH = composerRect ? Math.round(composerRect.height) : 0;
    // Unobstructed reading height: viewport minus top header bar minus idle composer height
    const readingPx = Math.max(0, Math.round(vh - headerH - composerH));

    return {
      viewport: { width: vw, height: vh },
      domNodes: document.querySelectorAll('*').length,
      overflowPx,
      dclMs: nav ? Math.round(nav.domContentLoadedEventEnd) : null,
      loadMs: nav ? Math.round(nav.loadEventEnd) : null,
      fcpMs: window.__bp?.fcp ?? null,
      requests: resources.length + 1,
      transferKb: +(totalBytes / 1024).toFixed(1),
      jsKb: +(jsBytes / 1024).toFixed(1),
      cssKb: +(cssBytes / 1024).toFixed(1),
      headerHeightPx: headerH,
      composerHeightPx: composerH,
      readingAreaPx: readingPx,
      readingAreaPct: +((readingPx / Math.max(1, vh)) * 100).toFixed(1),
      cls: +(window.__bp?.cls ?? 0).toFixed(4),
    };
  }, appKind);

  // Measure composer typing latency (30 chars) + max rAF gap during typing
  const inputLoc = page.locator(composerSel).first();
  await inputLoc.click();
  await page.evaluate(() => {
    window.__raf = { last: performance.now(), maxGap: 0, active: true };
    const tick = (now) => {
      if (!window.__raf.active) return;
      const gap = now - window.__raf.last;
      if (gap > window.__raf.maxGap) window.__raf.maxGap = gap;
      window.__raf.last = now;
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  const typeStart = Date.now();
  await page.keyboard.type('Benchmark typing latency test.', { delay: 12 });
  const typeTotalMs = Date.now() - typeStart;
  const maxRafGapMs = await page.evaluate(() => {
    window.__raf.active = false;
    return Math.round(window.__raf.maxGap);
  });
  // Clear draft cleanly
  await page.keyboard.press('Control+A').catch(() => {});
  await page.keyboard.press('Backspace').catch(() => {});

  // Mobile sidebar/drawer toggle latency (only on narrow/mobile viewports)
  let drawerToggleMs = null;
  if (device.kind !== 'desktop') {
    const opener = appKind === 'ara-web'
      ? page.getByRole('button', { name: /Open projects and threads/i }).first()
      : page.locator('button[aria-label*="sidebar" i], [role="switch"][aria-label*="sidebar" i], button[data-sidebar="trigger"]').first();
    if (await opener.isVisible().catch(() => false)) {
      const t0 = Date.now();
      await opener.click();
      await page.waitForTimeout(150);
      drawerToggleMs = Date.now() - t0;
      if (screenshotDir) {
        await page.screenshot({ path: path.join(screenshotDir, `${device.id}-${appKind}-sidebar.png`) });
      }
      await page.keyboard.press('Escape').catch(() => {});
      await page.waitForTimeout(150);
    }
  }

  const jank = await page.evaluate(() => {
    const frames = (window.__bp?.loaf?.length ? window.__bp.loaf : window.__bp?.longTasks) || [];
    return {
      jankCount: frames.length,
      jankMaxMs: frames.length ? Math.max(...frames) : 0,
      cls: +(window.__bp?.cls ?? 0).toFixed(4),
    };
  });

  await context.close();

  return {
    app: appKind,
    device: device.id,
    engine: actualEngine,
    readyMs,
    ...baseMetrics,
    cls: jank.cls,
    jankCount: jank.jankCount,
    jankMaxMs: jank.jankMaxMs,
    typeTotalMs,
    maxRafGapMs,
    drawerToggleMs,
    errors,
    errorCount: errors.consoleErrors.length + errors.pageErrors.length + errors.failedRequests.length,
  };
}

function printSummary(results) {
  const hdr = [
    'App'.padEnd(9),
    'Device'.padEnd(15),
    'Eng'.padEnd(8),
    'FCP'.padStart(6),
    'Ready'.padStart(7),
    'XferKB'.padStart(8),
    'JS KB'.padStart(7),
    'DOM'.padStart(5),
    'Hdr'.padStart(5),
    'Cmp'.padStart(5),
    'Read%'.padStart(6),
    'MaxRAF'.padStart(7),
    'Jank'.padStart(5),
    'Err'.padStart(4),
  ].join(' ');
  console.log('\n' + hdr);
  console.log('-'.repeat(hdr.length));
  for (const r of results) {
    console.log([
      r.app.padEnd(9),
      r.device.padEnd(15),
      r.engine.padEnd(8),
      (r.fcpMs ?? '-').toString().padStart(6),
      `${r.readyMs}ms`.padStart(7),
      String(r.transferKb).padStart(8),
      String(r.jsKb).padStart(7),
      String(r.domNodes).padStart(5),
      `${r.headerHeightPx}p`.padStart(5),
      `${r.composerHeightPx}p`.padStart(5),
      `${r.readingAreaPct}%`.padStart(6),
      `${r.maxRafGapMs}ms`.padStart(7),
      `${r.jankCount}`.padStart(5),
      `${r.errorCount}`.padStart(4),
    ].join(' '));
  }
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  const results = [];
  try {
    for (const devId of opts.devices) {
      const device = getDevice(devId);
      const araHeaders = opts.token ? { Authorization: `Bearer ${opts.token}` } : {};
      results.push(await probeApp({
        appKind: 'ara-web',
        targetUrl: opts.url,
        device,
        engine: opts.engine,
        color: opts.color,
        extraHeaders: araHeaders,
        screenshotDir: opts.screenshotDir,
      }));
      if (opts.compareT3) {
        results.push(await probeApp({
          appKind: 't3-web',
          targetUrl: opts.t3Url,
          device,
          engine: opts.engine,
          color: opts.color,
          screenshotDir: opts.screenshotDir,
          t3BaseDir: opts.t3BaseDir,
        }));
      }
    }
  } finally {
    await closeAllBrowsers();
  }

  printSummary(results);

  if (opts.output) {
    fs.mkdirSync(path.dirname(path.resolve(opts.output)), { recursive: true });
    fs.writeFileSync(opts.output, JSON.stringify({ generatedAt: new Date().toISOString(), results }, null, 2) + '\n');
    console.log(`\nWrote ${opts.output}`);
  }

  const araErrors = results.filter((r) => r.app === 'ara-web').reduce((n, r) => n + r.errorCount, 0);
  if (opts.failOnErrors && araErrors > 0) {
    console.error(`\nFAILED: ${araErrors} browser error(s) detected on ara-web.`);
    process.exit(1);
  }
}

main().catch((e) => {
  console.error(e);
  process.exit(2);
});
