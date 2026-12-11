#!/usr/bin/env node
// Ready-made ara-web probe with the QA oracles built in.
//
// CLI (one scenario per call; writes evidence/<label>.{json,-*.png,-trace.zip}):
//   node web.mjs <run-dir> --label L [--device iphone-18-pro] [--orientation portrait|landscape]
//        [--viewport-mode safari|screen] [--engine auto|webkit|chromium] [--viewport WxH]
//        [--prompt "..."] [--cancel-after MS] [--reload-after MS] [--offline-after MS]
//        [--rotate-after MS] [--thread-hash '#/p/...'] [--color dark|light] [--reduced-motion]
//        [--timeout MS] [--axe]
//   node web.mjs --list-devices
//
// Library (custom multi-step scenarios):
//   import { openAra, sendPrompt, waitRunning, waitIdle, checkpoint, setOrientation, finish } from '<skill>/scripts/web.mjs';
//
// Engines: Apple devices default to real WebKit (Safari's engine), run in a container by
// pw-webkit.sh because Fedora can't run Playwright's WebKit natively. Desktop rows use Chromium.
// Oracles on every page: console errors/warnings, page errors, failed requests, JS dialogs
// (alert() => XSS), horizontal overflow, controls pushed off-screen, tap targets < 24px on touch
// devices, composer outside the viewport, layout shift, long animation frames, optional axe.
import { createRequire } from 'node:module';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import url from 'node:url';

const here = path.dirname(url.fileURLToPath(import.meta.url));
const pwDir = execFileSync(path.join(here, 'setup-playwright.sh'), { encoding: 'utf8' }).trim();
const require = createRequire(path.join(pwDir, 'package.json'));
const { chromium, webkit } = require('playwright');
const AxeBuilder = require('@axe-core/playwright').default;
export const DEVICES = JSON.parse(fs.readFileSync(path.join(here, 'devices.json'), 'utf8'));

export function readEnv(runDir) {
  const env = {};
  for (const line of fs.readFileSync(path.join(runDir, 'env'), 'utf8').split('\n')) {
    const i = line.indexOf('=');
    if (i > 0) env[line.slice(0, i)] = line.slice(i + 1);
  }
  return env;
}

/** Find devices by id, group, kind, name substring, or 'all'/'mobile'. Comma-separated. */
export function selectDevices(filter = 'all') {
  const terms = String(filter).toLowerCase().split(',').map((t) => t.trim()).filter(Boolean);
  return DEVICES.devices.filter((d) => terms.some((t) =>
    t === 'all' || (t === 'mobile' && d.kind !== 'desktop') || t === d.id || t === d.group || t === d.kind ||
    d.name.toLowerCase().includes(t)));
}

export function deviceViewport(device, orientation = 'portrait', mode = 'safari') {
  if (device.kind === 'desktop') return { width: device.screen.w, height: device.screen.h, mode: 'screen' };
  const s = mode === 'safari' && device.safari?.[orientation];
  if (s) return { width: s.w, height: s.h, mode: 'safari' };
  const { w, h } = device.screen;
  return orientation === 'landscape' ? { width: h, height: w, mode: 'screen' } : { width: w, height: h, mode: 'screen' };
}

function contextOptions(device, orientation, mode) {
  const vp = deviceViewport(device, orientation, mode);
  if (!device || device.kind === 'desktop') {
    return { viewport: { width: vp.width, height: vp.height }, deviceScaleFactor: device?.dpr ?? 1 };
  }
  const screen = orientation === 'landscape' ? { width: device.screen.h, height: device.screen.w } : { width: device.screen.w, height: device.screen.h };
  return {
    viewport: { width: vp.width, height: vp.height },
    screen,
    deviceScaleFactor: device.dpr,
    isMobile: true,
    hasTouch: true,
    userAgent: DEVICES.userAgents[device.ua] ?? undefined,
  };
}

const browsers = {};
async function getBrowser(engine) {
  if (browsers[engine]) return browsers[engine];
  if (engine === 'webkit') {
    let ws;
    try { ws = execFileSync(path.join(here, 'pw-webkit.sh'), ['start'], { encoding: 'utf8' }).trim(); }
    catch (e) { throw new Error(`WebKit container unavailable (${e.message}). Re-run with --engine chromium and say so in the report.`); }
    browsers[engine] = await webkit.connect(ws);
  } else {
    browsers[engine] = await chromium.launch();
  }
  return browsers[engine];
}
export async function closeBrowsers() {
  for (const b of Object.values(browsers)) await b.close().catch(() => {});
  for (const k of Object.keys(browsers)) delete browsers[k];
}

export async function openAra(runDir, {
  label, device: deviceId, orientation = 'portrait', viewportMode = 'safari', engine = 'auto',
  viewport, color = 'dark', reducedMotion = false, hash = '', trace = true,
} = {}) {
  const env = readEnv(runDir);
  const evidence = path.join(runDir, 'evidence');
  fs.mkdirSync(evidence, { recursive: true });
  const device = deviceId ? selectDevices(deviceId)[0] : selectDevices('desktop-1280')[0];
  if (!device) throw new Error(`Unknown device ${deviceId}; see --list-devices`);
  const eng = engine === 'auto' ? (device.kind === 'desktop' ? 'chromium' : 'webkit') : engine;
  const opts = contextOptions(device, orientation, viewportMode);
  if (viewport) { const [w, h] = viewport.split('x').map(Number); opts.viewport = { width: w, height: h }; }
  const browser = await getBrowser(eng);
  const context = await browser.newContext({
    ...opts,
    colorScheme: color,
    reducedMotion: reducedMotion ? 'reduce' : 'no-preference',
    extraHTTPHeaders: env.ARA_QA_TOKEN ? { Authorization: `Bearer ${env.ARA_QA_TOKEN}` } : {},
  });
  if (trace) await context.tracing.start({ screenshots: true, snapshots: true });
  const page = await context.newPage();
  const record = {
    label, device: device.id, deviceName: device.name, orientation, engine: eng,
    viewport: opts.viewport, viewportMode: viewport ? 'custom' : deviceViewport(device, orientation, viewportMode).mode,
    color, url: env.ARA_QA_URL, events: [], problems: [], checkpoints: [],
  };
  const t0 = Date.now();
  const log = (kind, detail, problem = true) => {
    const e = { t: Date.now() - t0, kind, detail };
    record.events.push(e);
    if (problem) record.problems.push(e);
  };
  page.on('console', (m) => ['error', 'warning'].includes(m.type()) && log(`console.${m.type()}`, m.text()));
  page.on('pageerror', (e) => log('pageerror', `${e.message}\n${e.stack ?? ''}`));
  page.on('requestfailed', (r) => {
    const err = r.failure()?.errorText ?? '';
    // Aborted SSE/fetches on navigation or cancel are expected; keep them as info only.
    log('requestfailed', `${r.method()} ${r.url()} ${err}`, !/ERR_ABORTED|cancelled|Load request cancelled/i.test(err));
  });
  page.on('dialog', (d) => { log('dialog (possible XSS)', d.message()); d.dismiss().catch(() => {}); });
  await page.addInitScript(() => {
    window.__qa = { cls: 0, loaf: [] };
    try {
      new PerformanceObserver((l) => { for (const e of l.getEntries()) if (!e.hadRecentInput) window.__qa.cls += e.value; })
        .observe({ type: 'layout-shift', buffered: true });
    } catch {}
    try {
      new PerformanceObserver((l) => { for (const e of l.getEntries()) if (e.duration > 200) window.__qa.loaf.push(Math.round(e.duration)); })
        .observe({ type: 'long-animation-frame', buffered: true });
    } catch {}
  });
  await page.goto(env.ARA_QA_URL + '/' + hash);
  await page.locator('#ara-prompt-input:not([disabled])').waitFor({ timeout: 30000 });
  return { browser, context, page, record, log, evidence, env, device, orientation, touch: device.kind !== 'desktop' };
}

/** Rotate (or fold/unfold with `toDevice`) in place, like a real device: same page, new viewport. */
export async function setOrientation(s, orientation, { toDevice, viewportMode = 'safari' } = {}) {
  const device = toDevice ? selectDevices(toDevice)[0] : s.device;
  const vp = deviceViewport(device, orientation, viewportMode);
  await s.page.setViewportSize({ width: vp.width, height: vp.height });
  s.device = device; s.orientation = orientation;
  s.log('viewport-change', `${device.id} ${orientation} ${vp.width}x${vp.height}`, false);
  await s.page.waitForTimeout(600);
}

export async function sendPrompt(s, text) {
  const box = s.page.locator('#ara-prompt-input');
  await box.fill(text);
  await box.press('Enter');
  s.log('prompt', text, false);
}

export async function waitRunning(s, timeout = 30000) {
  await s.page.getByRole('button', { name: 'Stop generation' }).waitFor({ timeout });
}

export async function waitIdle(s, timeout = 300000) {
  try {
    await s.page.getByRole('button', { name: 'Stop generation' }).waitFor({ state: 'detached', timeout });
  } catch {
    s.log('stuck-run', `still running after ${timeout}ms`);
  }
}

// Runs in the page: layout and touch audit.
function auditInPage(touch) {
  const vw = window.innerWidth, vh = window.innerHeight;
  const out = {
    innerWidth: vw, innerHeight: vh, dpr: window.devicePixelRatio,
    overflowX: document.documentElement.scrollWidth > vw + 1,
    scrollWidth: document.documentElement.scrollWidth,
    cls: Number((window.__qa?.cls ?? 0).toFixed(3)),
    longFrames: window.__qa?.loaf ?? [],
    focused: document.activeElement ? (document.activeElement.getAttribute('aria-label') || document.activeElement.id || document.activeElement.tagName) : null,
    openDialogs: [...document.querySelectorAll('dialog[open]')].map((d) => d.getAttribute('aria-label') || d.id || 'dialog'),
    smallTargets: [], offscreen: [],
  };
  const visible = (el) => {
    const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && !el.closest('[inert],[aria-hidden="true"]');
  };
  const inScroller = (el) => {
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const cs = getComputedStyle(p);
      if (/(auto|scroll|hidden|clip)/.test(cs.overflowX) && p.scrollWidth > p.clientWidth + 1) return true;
    }
    return false;
  };
  const sel = 'button, a[href], input:not([type=hidden]), textarea, select, summary, [role=button], [role=tab], [role=menuitem], [role=option]';
  for (const el of document.querySelectorAll(sel)) {
    if (!visible(el)) continue;
    const r = el.getBoundingClientRect();
    const name = (el.getAttribute('aria-label') || el.textContent || el.id || el.tagName).replace(/\s+/g, ' ').trim().slice(0, 40);
    const inlineLink = el.tagName === 'A' && getComputedStyle(el).display === 'inline';
    if (touch && !inlineLink && (r.width < 24 || r.height < 24)) out.smallTargets.push(`${name} ${Math.round(r.width)}x${Math.round(r.height)}`);
    if ((r.right > vw + 1 || r.left < -1) && !inScroller(el)) out.offscreen.push(`${name} [x ${Math.round(r.left)}..${Math.round(r.right)} of ${vw}]`);
  }
  const comp = document.querySelector('#ara-prompt-input');
  if (comp && visible(comp)) {
    const r = comp.getBoundingClientRect();
    out.composerInView = r.top >= -1 && r.bottom <= vh + 1 && r.left >= -1 && r.right <= vw + 1;
  }
  return out;
}

export async function checkpoint(s, name, { axe = false, fullPage = false } = {}) {
  const { page, record, evidence } = s;
  const shot = path.join(evidence, `${record.label}-${name}.png`);
  // Let finite CSS transitions/animations (drawer slide-ins, dialog fades) finish so we never
  // audit a mid-animation frame; infinite ones (spinners) are ignored.
  await page.waitForFunction(() => document.getAnimations().every((a) =>
    a.playState !== 'running' || a.effect?.getComputedTiming().iterations === Infinity), null, { timeout: 3000 }).catch(() => {});
  await page.screenshot({ path: shot, fullPage });
  const m = await page.evaluate(auditInPage, s.touch);
  const where = `${s.device.id} ${s.orientation} ${name}`;
  if (m.overflowX) s.log('overflow-x', `${where}: scrollWidth ${m.scrollWidth} > ${m.innerWidth}`);
  if (m.offscreen.length) s.log('offscreen-controls', `${where}: ${m.offscreen.join('; ')}`);
  if (m.composerInView === false) s.log('composer-out-of-view', `${where}: composer not fully inside ${m.innerWidth}x${m.innerHeight}`);
  if (m.cls > 0.1) s.log('layout-shift', `${where}: CLS ${m.cls}`);
  if (m.smallTargets.length) s.log('small-tap-targets', `${where}: ${m.smallTargets.join('; ')} (verify; WCAG 2.5.8 spacing exception may apply)`, false);
  const cp = { name, screenshot: shot, device: s.device.id, orientation: s.orientation, ...m };
  if (axe) {
    const res = await new AxeBuilder({ page }).analyze();
    cp.axe = res.violations
      .filter((v) => ['serious', 'critical'].includes(v.impact))
      .map((v) => ({ id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.slice(0, 5).map((n) => n.target.join(' ')) }));
    for (const v of cp.axe) s.log(`axe.${v.impact}`, `${where}: ${v.id} ${v.help} @ ${v.nodes.join(', ')}`);
  }
  record.checkpoints.push(cp);
  return cp;
}

export async function finish(s, { quiet = false } = {}) {
  const { context, record, evidence } = s;
  record.finalUrl = s.page.url();
  record.threadHash = new URL(record.finalUrl).hash;
  try { await context.tracing.stop({ path: path.join(evidence, `${record.label}-trace.zip`) }); } catch {}
  await context.close();
  const out = path.join(evidence, `${record.label}.json`);
  fs.writeFileSync(out, JSON.stringify(record, null, 2));
  const summary = {
    label: record.label, device: record.device, orientation: record.orientation, engine: record.engine,
    viewport: record.viewport, threadHash: record.threadHash, problems: record.problems,
    checkpoints: record.checkpoints.map(({ name, screenshot, overflowX, composerInView, cls, offscreen, smallTargets, axe }) =>
      ({ name, screenshot, overflowX, composerInView, cls, offscreen: offscreen.length, smallTargets: smallTargets.length, axe: axe?.length })),
    json: out,
  };
  if (!quiet) console.log(JSON.stringify(summary, null, 2));
  return summary;
}

function parseArgs(argv) {
  const a = {};
  for (let i = 0; i < argv.length; i++) {
    const k = argv[i].replace(/^--/, '');
    const next = argv[i + 1];
    if (next === undefined || next.startsWith('--')) a[k] = true; else { a[k] = next; i++; }
  }
  return a;
}
export { parseArgs };

async function main() {
  const argv = process.argv.slice(2);
  if (argv[0] === '--list-devices') {
    for (const d of DEVICES.devices) {
      const sim = d.simulator ? `  [sim: ${d.simulator}${d.simulatorPose ? ` (${d.simulatorPose})` : ''}]` : '';
      console.log(`${d.id.padEnd(22)} ${d.group.padEnd(11)} ${String(d.screen.w + 'x' + d.screen.h).padEnd(10)} @${d.dpr}x  ${d.confidence.padEnd(18)}  ${d.name}${sim}`);
    }
    return;
  }
  const [runDir, ...rest] = argv;
  if (!runDir) { console.error('usage: web.mjs <run-dir> --label L [--device ID] [--prompt ...] | web.mjs --list-devices'); process.exit(2); }
  const a = parseArgs(rest);
  const s = await openAra(path.resolve(runDir), {
    label: a.label ?? `probe-${Date.now()}`, device: a.device, orientation: a.orientation ?? 'portrait',
    viewportMode: a['viewport-mode'] ?? 'safari', engine: a.engine ?? 'auto', viewport: a.viewport,
    color: a.color, reducedMotion: !!a['reduced-motion'], hash: a['thread-hash'] ?? '',
  });
  try {
    await checkpoint(s, 'loaded', { axe: !!a.axe });
    if (a.prompt) {
      await sendPrompt(s, a.prompt);
      try { await waitRunning(s); } catch { s.log('never-started', 'Stop button never appeared after sending'); }
      const timed = [
        ['cancel-after', async () => s.page.getByRole('button', { name: 'Stop generation' }).click()],
        ['reload-after', async () => { await s.page.reload(); await s.page.locator('#ara-prompt-input').waitFor(); }],
        ['offline-after', async () => { await s.context.setOffline(true); await s.page.waitForTimeout(5000); await s.context.setOffline(false); }],
        ['rotate-after', async () => setOrientation(s, s.orientation === 'portrait' ? 'landscape' : 'portrait')],
      ];
      for (const [flag, act] of timed) {
        if (a[flag]) {
          await s.page.waitForTimeout(Number(a[flag]));
          await checkpoint(s, `before-${flag}`);
          await act();
          s.log(flag, `fired at ${a[flag]}ms`, false);
        }
      }
      await checkpoint(s, 'mid-run');
      await waitIdle(s, Number(a.timeout ?? 300000));
      await checkpoint(s, 'settled', { axe: !!a.axe });
    }
    await finish(s);
  } finally {
    await closeBrowsers();
  }
}

if (import.meta.url === url.pathToFileURL(process.argv[1]).href) {
  main().catch((e) => { console.error(e); process.exit(1); });
}
