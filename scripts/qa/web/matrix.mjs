#!/usr/bin/env node
// Device x orientation sweep of an EXISTING thread. It costs zero Ara turns: it only loads and
// interacts with what's already there, so run it after every scenario that leaves an interesting
// thread state (long markdown, diffs, failed tools, pending approval, ...).
//
//   node matrix.mjs <run-dir> --label L (--from <web.mjs label> | --thread-hash '#/p/..' | --home)
//        [--devices all|mobile|iphone|iphone-pro|iphone-duo|ipad-mini|ipad|ipad-pro|desktop|<id>,...]
//        [--orientations portrait,landscape] [--viewport-mode safari|screen|both]
//        [--engine auto|webkit|chromium] [--no-interactions] [--axe] [--color dark|light]
//
// Per device and orientation (fresh load), it captures:
//   settled  - the thread as loaded, with the layout/touch audit (+ axe with --axe)
//   bottom   - scrolled to the end of the transcript
//   drawer   - mobile projects/threads drawer opened (when the layout has one), then Escape and
//              check the drawer closed and focus returned to its opener
//   palette  - command palette opened, then Escape
//   keyboard - composer focused with the viewport shrunk by an approximate on-screen keyboard height
// Per device, once:
//   rotate   - load portrait, open the drawer, rotate to landscape in place (crossing the 960px
//              breakpoint on iPads/Duo), then audit
//   fold     - (iPhone Duo) folded -> unfolded -> folded in place on the same page
// Output: evidence/<label>/matrix.json, a screenshot per step, and contact-sheet.png (one tile per
// device/orientation; red border = problems). LOOK AT THE CONTACT SHEET, then open tiles that
// look wrong. The summary splits appWideProblems (same issue across >= 3 device families: report once) from
// deviceSpecificProblems (the ones the device grid is for).
import fs from 'node:fs';
import path from 'node:path';
import url from 'node:url';
import { createRequire } from 'node:module';
import { execFileSync } from 'node:child_process';
import {
  DEVICES, selectDevices, openAra, setOrientation, checkpoint, finish, closeBrowsers, parseArgs,
} from './web.mjs';

const here = path.dirname(url.fileURLToPath(import.meta.url));

async function tryStep(s, name, fn) {
  try { await fn(); } catch (e) { s.log(`step-failed:${name}`, String(e.message).split('\n')[0]); }
}

async function drawerStep(s, axe) {
  const opener = s.page.getByRole('button', { name: 'Open projects and threads' });
  if (!(await opener.isVisible().catch(() => false))) return false;
  await opener.click();
  const drawer = s.page.locator('dialog[open][aria-label="Projects and threads drawer"]');
  await drawer.waitFor({ timeout: 5000 });
  await s.page.waitForTimeout(400);
  await checkpoint(s, 'drawer', { axe });
  await s.page.keyboard.press('Escape');
  await s.page.waitForTimeout(400);
  if (await drawer.isVisible().catch(() => false)) s.log('drawer-escape', `${s.device.id} ${s.orientation}: drawer still open after Escape`);
  const focused = await s.page.evaluate(() => document.activeElement?.getAttribute('aria-label') ?? document.activeElement?.tagName);
  if (focused !== 'Open projects and threads') s.log('focus-return', `${s.device.id} ${s.orientation}: focus went to "${focused}" after closing drawer, not its opener`);
  return true;
}

async function paletteStep(s) {
  const btn = s.page.getByRole('button', { name: 'Open command palette' });
  if (!(await btn.isVisible().catch(() => false))) { s.log('palette-unreachable', `${s.device.id} ${s.orientation}: no visible command palette button`, false); return; }
  await btn.click();
  await s.page.waitForTimeout(400);
  await checkpoint(s, 'palette');
  await s.page.keyboard.press('Escape');
  await s.page.waitForTimeout(300);
  if (await s.page.locator('dialog[open]').count()) s.log('palette-escape', `${s.device.id} ${s.orientation}: a dialog is still open after Escape`);
}

async function keyboardStep(s) {
  if (s.device.kind === 'desktop') return;
  const kb = DEVICES.keyboard[s.device.kind]?.[s.orientation];
  if (!kb) return;
  const vp = s.page.viewportSize();
  await s.page.locator('#ara-prompt-input').focus();
  await s.page.setViewportSize({ width: vp.width, height: Math.max(200, vp.height - kb) });
  await s.page.waitForTimeout(500);
  await checkpoint(s, 'keyboard');
  await s.page.setViewportSize(vp);
  await s.page.locator('#ara-prompt-input').blur();
}

async function cell(runDir, base, device, orientation, mode, opts) {
  const label = `${base}/${device.id}-${orientation}${mode === 'both-screen' ? '-screen' : ''}`;
  const s = await openAra(runDir, {
    label, device: device.id, orientation, viewportMode: mode === 'both-screen' ? 'screen' : opts.viewportMode,
    engine: opts.engine, color: opts.color, hash: opts.hash, trace: false,
  });
  await s.page.waitForTimeout(800);
  await checkpoint(s, 'settled', { axe: opts.axe });
  await tryStep(s, 'bottom', async () => {
    await s.page.evaluate(() => { for (const el of document.querySelectorAll('*')) if (el.scrollHeight > el.clientHeight + 50 && /(auto|scroll)/.test(getComputedStyle(el).overflowY)) el.scrollTop = el.scrollHeight; });
    await s.page.waitForTimeout(300);
    await checkpoint(s, 'bottom');
  });
  if (opts.interactions) {
    await tryStep(s, 'drawer', () => drawerStep(s, opts.axe));
    await tryStep(s, 'palette', () => paletteStep(s));
    await tryStep(s, 'keyboard', () => keyboardStep(s));
  }
  return finish(s, { quiet: true });
}

async function rotateCell(runDir, base, device, opts) {
  const s = await openAra(runDir, { label: `${base}/${device.id}-rotate`, device: device.id, orientation: 'portrait', viewportMode: opts.viewportMode, engine: opts.engine, color: opts.color, hash: opts.hash, trace: false });
  await s.page.waitForTimeout(600);
  const opener = s.page.getByRole('button', { name: 'Open projects and threads' });
  const hadDrawer = await opener.isVisible().catch(() => false);
  if (hadDrawer) { await opener.click(); await s.page.waitForTimeout(400); }
  await checkpoint(s, 'portrait-before');
  await setOrientation(s, 'landscape', { viewportMode: opts.viewportMode });
  const cp = await checkpoint(s, 'landscape-after');
  const drawerStillOpen = cp.openDialogs.some((d) => /drawer/i.test(d));
  s.log('rotate-drawer-state', `${device.id}: drawer ${hadDrawer ? 'opened' : 'n/a'} in portrait; after rotate to ${cp.innerWidth}px open=${drawerStillOpen}`, false);
  if (drawerStillOpen && cp.innerWidth >= 960) s.log('rotate-drawer', `${device.id}: mobile drawer still modal-open after rotating into the desktop layout (${cp.innerWidth}px)`);
  await setOrientation(s, 'portrait', { viewportMode: opts.viewportMode });
  await checkpoint(s, 'portrait-again');
  return finish(s, { quiet: true });
}

async function foldCell(runDir, base, device, opts) {
  const s = await openAra(runDir, { label: `${base}/${device.id}-fold`, device: device.id, orientation: 'portrait', viewportMode: 'screen', engine: opts.engine, color: opts.color, hash: opts.hash, trace: false });
  await s.page.waitForTimeout(600);
  await checkpoint(s, 'folded');
  await setOrientation(s, 'portrait', { toDevice: device.foldPair, viewportMode: 'screen' });
  await checkpoint(s, 'unfolded');
  await setOrientation(s, 'landscape', { viewportMode: 'screen' });
  await checkpoint(s, 'unfolded-landscape');
  await setOrientation(s, 'portrait', { toDevice: device.id, viewportMode: 'screen' });
  await checkpoint(s, 'refolded');
  return finish(s, { quiet: true });
}

async function contactSheet(outDir, cells) {
  const require = createRequire(path.join(execFileSync(path.join(here, 'setup-playwright.sh'), { encoding: 'utf8' }).trim(), 'package.json'));
  const { chromium } = require('playwright');
  const tiles = cells.map((c) => {
    const pick = (n) => c.checkpoints?.find((cp) => cp.name === n)?.screenshot;
    const settled = pick('settled') ?? pick('landscape-after') ?? pick('unfolded') ?? c.checkpoints?.[0]?.screenshot;
    const bad = c.problems?.length ?? 0;
    return `<figure class="${bad ? 'bad' : ''}"><img src="${url.pathToFileURL(settled ?? '').href}"><figcaption>${c.label.split('/').pop()}<br>${c.viewport?.width}x${c.viewport?.height} ${c.engine} · ${bad} problem(s)</figcaption></figure>`;
  }).join('\n');
  const html = `<!doctype html><meta charset="utf-8"><style>
    body{margin:12px;background:#111;color:#ddd;font:12px system-ui;display:flex;flex-wrap:wrap;gap:12px;align-items:flex-start}
    figure{margin:0;padding:6px;border:3px solid #2a2;background:#1b1b1b} figure.bad{border-color:#e33}
    img{display:block;max-height:340px;max-width:420px} figcaption{margin-top:4px;max-width:420px}</style>${tiles}`;
  const htmlPath = path.join(outDir, 'contact-sheet.html');
  fs.writeFileSync(htmlPath, html);
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1800, height: 1000 } });
  await p.goto(url.pathToFileURL(htmlPath).href);
  await p.waitForLoadState('load');
  const out = path.join(outDir, 'contact-sheet.png');
  await p.screenshot({ path: out, fullPage: true });
  await b.close();
  return out;
}

async function main() {
  const [runDirArg, ...rest] = process.argv.slice(2);
  const a = parseArgs(rest);
  if (!runDirArg || !a.label || !(a.from || a['thread-hash'] || a.home || a['sheet-only'])) {
    console.error('usage: matrix.mjs <run-dir> --label L (--from <label> | --thread-hash H | --home) [--devices ...]');
    process.exit(2);
  }
  const runDir = path.resolve(runDirArg);
  if (a['sheet-only']) {
    const outDir = path.join(runDir, 'evidence', a.label);
    const { cells } = JSON.parse(fs.readFileSync(path.join(outDir, 'matrix.json'), 'utf8'));
    console.log(await contactSheet(outDir, cells));
    return;
  }
  let hash = a['thread-hash'] ?? '';
  if (a.from) hash = JSON.parse(fs.readFileSync(path.join(runDir, 'evidence', `${a.from}.json`), 'utf8')).threadHash ?? '';
  const opts = {
    hash, engine: a.engine ?? 'auto', axe: !!a.axe, color: a.color ?? 'dark',
    interactions: !a['no-interactions'], viewportMode: a['viewport-mode'] === 'screen' ? 'screen' : 'safari',
  };
  const devices = selectDevices(a.devices ?? 'all');
  const orientations = String(a.orientations ?? 'portrait,landscape').split(',');
  const outDir = path.join(runDir, 'evidence', a.label);
  fs.mkdirSync(outDir, { recursive: true });
  const cells = [];
  const t0 = Date.now();
  try {
    for (const d of devices) {
      const ors = d.kind === 'desktop' ? ['landscape'] : orientations;
      for (const o of ors) {
        const modes = a['viewport-mode'] === 'both' && d.safari ? ['primary', 'both-screen'] : ['primary'];
        for (const m of modes) {
          try { cells.push(await cell(runDir, a.label, d, o, m, opts)); }
          catch (e) { cells.push({ label: `${a.label}/${d.id}-${o}`, problems: [{ kind: 'cell-crashed', detail: e.message }], checkpoints: [] }); }
        }
      }
      if (opts.interactions && d.kind !== 'desktop' && orientations.includes('landscape')) {
        try { cells.push(await rotateCell(runDir, a.label, d, opts)); }
        catch (e) { cells.push({ label: `${a.label}/${d.id}-rotate`, problems: [{ kind: 'cell-crashed', detail: e.message }], checkpoints: [] }); }
      }
      if (opts.interactions && d.foldPair) {
        try { cells.push(await foldCell(runDir, a.label, d, opts)); }
        catch (e) { cells.push({ label: `${a.label}/${d.id}-fold`, problems: [{ kind: 'cell-crashed', detail: e.message }], checkpoints: [] }); }
      }
    }
  } finally {
    await closeBrowsers();
  }
  const sheet = await contactSheet(outDir, cells);
  const summary = {
    label: a.label, threadHash: hash, seconds: Math.round((Date.now() - t0) / 1000), cells: cells.length,
    contactSheet: sheet,
    problems: cells.flatMap((c) => (c.problems ?? []).map((p) => `${c.label.split('/').pop()}: ${p.kind}: ${String(p.detail).split('\n')[0].slice(0, 300)}`)),
    smallTapTargetCells: cells.filter((c) => c.checkpoints?.some((cp) => cp.smallTargets)).map((c) => c.label.split('/').pop()),
  };
  // Separate app-wide problems from device-specific ones so the device grid shows what actually depends
  // on the device. A static issue (same kind + detail, details are "<device> <orient> <step>: ...") that
  // shows up across >= 3 device families is app-wide (report it once). Rotate/fold results are
  // interaction-specific and always count as device-specific.
  const sig = (p) => `${p.kind}: ${String(p.detail).split('\n')[0].replace(/^[^:]*:\s*/, '').slice(0, 160)}`;
  const isInteraction = (c) => /-(rotate|fold)$/.test(c.label);
  const groupOf = (c) => DEVICES.devices.find((d) => d.id === c.device)?.group ?? c.device;
  const families = new Map();
  for (const c of cells) {
    if (isInteraction(c)) continue;
    for (const p of c.problems ?? []) {
      const k = sig(p);
      if (!families.has(k)) families.set(k, new Set());
      families.get(k).add(groupOf(c));
    }
  }
  const appWide = (k) => (families.get(k)?.size ?? 0) >= 3;
  summary.appWideProblems = [...families].filter(([k]) => appWide(k)).map(([k, g]) => `${k} (families: ${[...g].join(', ')})`);
  summary.deviceSpecificProblems = cells.flatMap((c) => (c.problems ?? [])
    .filter((p) => isInteraction(c) || !appWide(sig(p)))
    .map((p) => `${c.label.split('/').pop()}: ${sig(p)}`));
  delete summary.problems;
  fs.writeFileSync(path.join(outDir, 'matrix.json'), JSON.stringify({ summary, cells }, null, 2));
  console.log(JSON.stringify(summary, null, 2));
}

main().catch((e) => { console.error(e); process.exit(1); });
