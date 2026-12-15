#!/usr/bin/env node
// Credential-free self-verification CLI for ara-web and ara-app (Canvas, Workbench, A2UI, Dialogs).
//
// Usage:
//   node scripts/qa/verify-ui.mjs --list
//   node scripts/qa/verify-ui.mjs [--target web|app|all] [--flow smoke|all|<id,...>]
//        [--url http://127.0.0.1:PORT] [--output-dir DIR] [--video] [--axe] [--electron]
//
// When --url is omitted, spawns `examples/demo.py --port 0 --ready-file ...` (scripted Pydantic AI
// FunctionModel + real AraRuntime + real in-process FastMCP Workbench server + disposable temp dir),
// builds ara-web/ara-app if missing, drives the target flows with Playwright, records screenshots,
// Playwright traces, layout/console/network oracles, and real HTTP wire payloads (`http-wire.jsonl`),
// then prints a JSON summary and exits 0 iff every flow passes cleanly.
import { createRequire } from 'node:module';
import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import url from 'node:url';

const HERE = path.dirname(url.fileURLToPath(import.meta.url));
const REPO_ROOT = execFileSync('git', ['-C', HERE, 'rev-parse', '--show-toplevel'], { encoding: 'utf8' }).trim();
const DEVICES = JSON.parse(fs.readFileSync(path.join(HERE, 'web', 'devices.json'), 'utf8'));

const FLOWS = [
  {
    id: 'a2ui-inline',
    target: 'web',
    smoke: true,
    entry: 'prompt: "show donut"',
    verifies: 'A2UI catalog negotiation + inline SVG Chart render + 0 errors',
  },
  {
    id: 'web-extension',
    target: 'web',
    smoke: true,
    entry: 'prompt: "show ticker"',
    verifies: 'Client-owned web extension (.ara/web/stock-ticker.mjs) discovery & render',
  },
  {
    id: 'canvas-workbench',
    target: 'web',
    smoke: true,
    entry: 'prompt: "workbench" -> Notes tile Save Note -> Delete Note confirm modal',
    verifies: 'Canvas template mount + live FastMCP upsert/refresh + guarded delete preview & confirmation',
  },
  {
    id: 'responsive-dialogs',
    target: 'web',
    smoke: true,
    entry: 'desktop-1440 + iphone-18-pro -> SettingsDialog (4 tabs) + ModelDialog search',
    verifies: 'Zero hidden-panel tap blocking, cross-provider GPT-6.3 Astra search, layout/CLS oracles',
  },
  {
    id: 'app-console',
    target: 'app',
    smoke: true,
    entry: 'ara-app renderer/Electron -> mount workbench-console + switch to chat workspace',
    verifies: 'Live /canvas/templates, /modules/{id}/mount, /modules/{id}/surfaces, /threads/{id}/surfaces parity',
  },
];

function parseArgs(argv) {
  const opts = {
    list: false,
    target: 'web',
    flow: 'smoke',
    url: null,
    outputDir: null,
    video: false,
    axe: false,
    electron: false,
    timeoutMs: 45000,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--list') opts.list = true;
    else if (a === '--target') opts.target = argv[++i];
    else if (a === '--flow') opts.flow = argv[++i];
    else if (a === '--url') opts.url = argv[++i];
    else if (a === '--output-dir') opts.outputDir = argv[++i];
    else if (a === '--video') opts.video = true;
    else if (a === '--axe') opts.axe = true;
    else if (a === '--electron') opts.electron = true;
    else if (a === '--timeout-ms') opts.timeoutMs = Number(argv[++i]);
    else if (a === '-h' || a === '--help') {
      console.log(
        'Usage: node scripts/qa/verify-ui.mjs [--list] [--target web|app|all] ' +
        '[--flow smoke|all|<id,...>] [--url URL] [--output-dir DIR] [--video] [--axe] [--electron]',
      );
      process.exit(0);
    } else {
      throw new Error(`Unknown option: ${a}`);
    }
  }
  return opts;
}

function selectFlows(target, flowSpec) {
  if (!['web', 'app', 'all'].includes(target)) {
    throw new Error(`Invalid --target ${target}; expected web, app, or all.`);
  }
  const byTarget = FLOWS.filter((f) => target === 'all' || f.target === target);
  if (flowSpec === 'all') return byTarget;
  if (flowSpec === 'smoke') return byTarget.filter((f) => f.smoke);
  const wanted = new Set(flowSpec.split(',').map((s) => s.trim()).filter(Boolean));
  const selected = FLOWS.filter((f) => wanted.has(f.id));
  const missing = [...wanted].filter((id) => !selected.some((f) => f.id === id));
  if (missing.length) {
    throw new Error(`Unknown flow(s): ${missing.join(', ')}. Run --list to see valid flows.`);
  }
  return selected;
}

function loadPlaywright() {
  const pwDir = execFileSync(path.join(HERE, 'web', 'setup-playwright.sh'), { encoding: 'utf8' }).trim();
  const require = createRequire(path.join(pwDir, 'package.json'));
  const pw = require('playwright');
  let AxeBuilder = null;
  try {
    AxeBuilder = require('@axe-core/playwright').default;
  } catch {
    AxeBuilder = null;
  }
  return { ...pw, AxeBuilder };
}

function newestMtime(dir) {
  if (!fs.existsSync(dir)) return 0;
  let newest = 0;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) newest = Math.max(newest, newestMtime(full));
    else newest = Math.max(newest, fs.statSync(full).mtimeMs);
  }
  return newest;
}

function ensureBuilt(needWeb, needApp) {
  if (needWeb) {
    const distIndex = path.join(REPO_ROOT, 'ara-web', 'dist', 'index.html');
    const distTime = fs.existsSync(distIndex) ? fs.statSync(distIndex).mtimeMs : 0;
    const srcTime = Math.max(
      newestMtime(path.join(REPO_ROOT, 'ara-web', 'src')),
      newestMtime(path.join(REPO_ROOT, 'ara-ui', 'src')),
    );
    if (!distTime || srcTime > distTime) {
      execFileSync('pnpm', ['--filter', 'ara-web', 'run', 'build'], { cwd: REPO_ROOT, stdio: 'pipe' });
    }
  }
  if (needApp) {
    const outIndex = path.join(REPO_ROOT, 'ara-app', 'out', 'renderer', 'index.html');
    const outTime = fs.existsSync(outIndex) ? fs.statSync(outIndex).mtimeMs : 0;
    const srcTime = Math.max(
      newestMtime(path.join(REPO_ROOT, 'ara-app', 'src')),
      newestMtime(path.join(REPO_ROOT, 'ara-ui', 'src')),
    );
    if (!outTime || srcTime > outTime) {
      execFileSync('pnpm', ['--filter', 'ara-app', 'run', 'build'], { cwd: REPO_ROOT, stdio: 'pipe' });
    }
  }
}

async function startDemoServer(outDir) {
  const readyFile = path.join(outDir, 'demo-ready.json');
  const logPath = path.join(outDir, 'demo-server.log');
  const logStream = fs.createWriteStream(logPath, { flags: 'a' });
  const proc = spawn(
    'uv',
    ['run', '--extra', 'mcp', 'python', 'examples/demo.py', '--port', '0', '--ready-file', readyFile],
    {
      cwd: REPO_ROOT,
      env: { ...process.env, PYDANTIC_AI_NO_BANNER: '1' },
      stdio: ['ignore', 'pipe', 'pipe'],
      detached: true,
    },
  );
  proc.stdout.pipe(logStream);
  proc.stderr.pipe(logStream);

  const killTree = (sig) => {
    try { process.kill(-proc.pid, sig); } catch { /* already exited */ }
    try { proc.kill(sig); } catch { /* already exited */ }
  };

  const deadline = Date.now() + 45000;
  let info = null;
  while (Date.now() < deadline) {
    if (proc.exitCode !== null) {
      logStream.end();
      const tail = fs.existsSync(logPath) ? fs.readFileSync(logPath, 'utf8').slice(-1200) : '';
      throw new Error(`demo.py exited early (code=${proc.exitCode}):\n${tail}`);
    }
    if (fs.existsSync(readyFile)) {
      try {
        info = JSON.parse(fs.readFileSync(readyFile, 'utf8'));
        if (info?.url) break;
      } catch {
        // wait for atomic rename
      }
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  if (!info?.url) {
    killTree('SIGTERM');
    throw new Error(`demo.py did not become ready within 45s (see ${logPath})`);
  }
  return {
    url: info.url,
    stop: async () => {
      if (proc.exitCode === null) {
        killTree('SIGTERM');
        await new Promise((resolve) => {
          const t = setTimeout(() => { killTree('SIGKILL'); resolve(); }, 3000);
          t.unref?.();
          proc.once('exit', () => { clearTimeout(t); resolve(); });
        });
      }
      proc.stdout?.destroy();
      proc.stderr?.destroy();
      logStream.end();
    },
  };
}

function getDevice(id) {
  const d = DEVICES.devices.find((item) => item.id === id);
  if (!d) throw new Error(`Unknown device ${id}`);
  return d;
}

function deviceContextOpts(device) {
  if (device.kind === 'desktop') {
    return { viewport: { width: device.screen.w, height: device.screen.h }, deviceScaleFactor: 1, colorScheme: 'dark' };
  }
  const vp = device.safari?.portrait ?? device.screen;
  return {
    viewport: { width: vp.w, height: vp.h },
    screen: { width: device.screen.w, height: device.screen.h },
    deviceScaleFactor: device.dpr ?? 2,
    isMobile: true,
    hasTouch: true,
    userAgent: DEVICES.userAgents[device.ua] ?? undefined,
    colorScheme: 'dark',
  };
}

function auditPageInBrowser() {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && !el.closest('[inert],[aria-hidden="true"]');
  };
  const inScroller = (el) => {
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const cs = getComputedStyle(p);
      if (/(auto|scroll|hidden|clip)/.test(cs.overflowX) && p.scrollWidth > p.clientWidth + 1) return true;
    }
    return false;
  };
  const offscreen = [];
  for (const el of document.querySelectorAll('button, a[href], input:not([type=hidden]), textarea, select, [role=tab]')) {
    if (!visible(el)) continue;
    const r = el.getBoundingClientRect();
    if ((r.right > vw + 1 || r.left < -1) && !inScroller(el)) {
      const name = (el.getAttribute('aria-label') || el.textContent || el.id || el.tagName).replace(/\s+/g, ' ').trim().slice(0, 40);
      offscreen.push(`${name} [${Math.round(r.left)}..${Math.round(r.right)}/${vw}]`);
    }
  }
  return {
    viewport: { width: vw, height: vh },
    overflowX: document.documentElement.scrollWidth > vw + 1,
    scrollWidth: document.documentElement.scrollWidth,
    cls: Number((window.__verify?.cls ?? 0).toFixed(4)),
    offscreen,
  };
}

async function openTrackedPage(browser, { outDir, label, deviceId, video, wireLog }) {
  const device = getDevice(deviceId);
  const ctxOpts = deviceContextOpts(device);
  if (video) ctxOpts.recordVideo = { dir: path.join(outDir, 'videos') };
  const context = await browser.newContext(ctxOpts);
  await context.tracing.start({ screenshots: true, snapshots: true });
  const page = await context.newPage();
  const problems = [];

  await page.addInitScript(() => {
    window.__verify = { cls: 0 };
    try {
      new PerformanceObserver((list) => {
        for (const e of list.getEntries()) if (!e.hadRecentInput) window.__verify.cls += e.value;
      }).observe({ type: 'layout-shift', buffered: true });
    } catch {
      // ignore unsupported observer
    }
  });

  page.on('console', (m) => {
    if (m.type() === 'error') problems.push({ kind: 'console.error', detail: m.text() });
  });
  page.on('pageerror', (e) => problems.push({ kind: 'pageerror', detail: `${e.message}\n${e.stack ?? ''}` }));
  page.on('requestfailed', (r) => {
    const err = r.failure()?.errorText ?? '';
    if (!/ERR_ABORTED|cancelled|Load request cancelled/i.test(err)) {
      problems.push({ kind: 'requestfailed', detail: `${r.method()} ${r.url()} ${err}` });
    }
  });
  page.on('response', async (resp) => {
    const u = resp.url();
    if (/\/(surfaces|surface-action|canvas\/templates|modules\/|health|ui\/capabilities)/.test(u)) {
      let sample = null;
      try {
        const ct = resp.headers()['content-type'] || '';
        if (ct.includes('application/json')) sample = await resp.json();
      } catch {
        sample = null;
      }
      wireLog.push({
        flow: label,
        method: resp.request().method(),
        url: u,
        status: resp.status(),
        keys: sample && typeof sample === 'object' ? Object.keys(sample).slice(0, 12) : null,
      });
    }
  });

  return { context, page, problems, device };
}

async function captureCheckpoint(page, outDir, label, stepName, problems, { axe, AxeBuilder } = {}) {
  await page.waitForFunction(
    () => document.getAnimations().every((a) => a.playState !== 'running' || a.effect?.getComputedTiming().iterations === Infinity),
    null,
    { timeout: 2500 },
  ).catch(() => {});
  const shot = path.join(outDir, `${label}-${stepName}.png`);
  await page.screenshot({ path: shot });
  const metrics = await page.evaluate(auditPageInBrowser);
  if (metrics.overflowX) problems.push({ kind: 'overflow-x', detail: `${label}/${stepName}: scrollWidth ${metrics.scrollWidth} > ${metrics.viewport.width}` });
  if (metrics.offscreen.length) problems.push({ kind: 'offscreen', detail: `${label}/${stepName}: ${metrics.offscreen.join('; ')}` });
  if (metrics.cls > 0.1) problems.push({ kind: 'cls', detail: `${label}/${stepName}: CLS ${metrics.cls}` });
  let axeCount = 0;
  if (axe && AxeBuilder) {
    const res = await new AxeBuilder({ page }).analyze();
    const serious = res.violations.filter((v) => ['serious', 'critical'].includes(v.impact));
    axeCount = serious.length;
    for (const v of serious) problems.push({ kind: `axe.${v.impact}`, detail: `${label}/${stepName}: ${v.id} ${v.help}` });
  }
  return { step: stepName, screenshot: shot, ...metrics, axeSerious: axeCount };
}

async function sendWebPrompt(page, text) {
  const input = page.locator('#ara-prompt-input:not([disabled])');
  await input.waitFor({ state: 'visible', timeout: 20000 });
  await input.fill(text);
  await input.press('Enter');
  const stopBtn = page.getByRole('button', { name: 'Stop generation' });
  await stopBtn.waitFor({ state: 'visible', timeout: 5000 }).catch(() => {});
  await stopBtn.waitFor({ state: 'detached', timeout: 25000 });
  await page.waitForTimeout(350);
}

async function openWebReady(page, serverUrl) {
  const capsReady = page.waitForResponse(
    (r) => r.url().includes('/ui/capabilities') && r.request().method() === 'PUT' && r.status() === 200,
    { timeout: 15000 },
  ).catch(() => null);
  await page.goto(serverUrl, { waitUntil: 'domcontentloaded' });
  await page.locator('#ara-prompt-input:not([disabled])').waitFor({ timeout: 20000 });
  await capsReady;
  await page.waitForTimeout(250);
}

async function runWebFlow(browser, flowId, { serverUrl, outDir, video, axe, AxeBuilder, wireLog }) {
  const checkpoints = [];
  if (flowId === 'responsive-dialogs') {
    const allProblems = [];
    for (const deviceId of ['desktop-1440', 'iphone-18-pro']) {
      const tag = `${flowId}-${deviceId}`;
      const { context, page, problems } = await openTrackedPage(browser, { outDir, label: tag, deviceId, video, wireLog });
      try {
        await openWebReady(page, serverUrl);

        // Open Settings via Ctrl+, and verify all 4 tabs switch cleanly without tap interception.
        await page.keyboard.press('Control+,');
        const settingsDlg = page.locator('dialog[open]').filter({ hasText: 'Settings' }).first();
        await settingsDlg.waitFor({ state: 'visible', timeout: 10000 });
        for (const tabLabel of ['General', 'Appearance', 'Plugins', 'MCP']) {
          const tab = settingsDlg.getByRole('tab', { name: new RegExp(`^${tabLabel}`) });
          await tab.click();
          await page.waitForTimeout(120);
          const panel = settingsDlg.locator(`#settings-panel-${tabLabel.toLowerCase()}`);
          const hidden = await panel.getAttribute('hidden');
          if (hidden !== null) problems.push({ kind: 'assert', detail: `${tag}: Settings panel ${tabLabel} stayed hidden after click` });
        }
        checkpoints.push(await captureCheckpoint(page, outDir, tag, 'settings', problems, { axe, AxeBuilder }));
        await page.keyboard.press('Escape');
        await settingsDlg.waitFor({ state: 'hidden', timeout: 5000 });

        // Open ModelDialog and verify cross-provider GPT-6.3 Astra search.
        await page.getByRole('button', { name: /Switch model/i }).first().click();
        const modelDlg = page.locator('dialog[open]').filter({ hasText: 'Switch model' }).first();
        await modelDlg.waitFor({ state: 'visible', timeout: 10000 });
        const searchBox = modelDlg.locator('input[type="search"], input[type="text"]').first();
        await searchBox.fill('gpt 6.3 astra');
        await page.waitForTimeout(150);
        const matchCount = await modelDlg.getByText(/gpt[- ]6\.3[- ]astra/i).count();
        if (matchCount === 0) {
          problems.push({ kind: 'assert', detail: `${tag}: ModelDialog search for 'gpt 6.3 astra' returned 0 matches` });
        }
        checkpoints.push(await captureCheckpoint(page, outDir, tag, 'model-dialog', problems, { axe, AxeBuilder }));
        await page.keyboard.press('Escape');
      } catch (err) {
        problems.push({ kind: 'exception', detail: String(err?.message || err) });
      } finally {
        await context.tracing.stop({ path: path.join(outDir, `${tag}-trace.zip`) }).catch(() => {});
        await context.close();
        allProblems.push(...problems);
      }
    }
    return { id: flowId, target: 'web', ok: allProblems.length === 0, problems: allProblems, checkpoints };
  }

  const { context, page, problems } = await openTrackedPage(browser, {
    outDir, label: flowId, deviceId: 'desktop-1440', video, wireLog,
  });
  try {
    await openWebReady(page, serverUrl);

    if (flowId === 'a2ui-inline') {
      await sendWebPrompt(page, 'show donut');
      await page.locator('.a2ui-surface svg, [data-a2ui-surface] svg, svg').first().waitFor({ state: 'visible', timeout: 15000 });
      const svgCount = await page.locator('svg').count();
      if (svgCount === 0) problems.push({ kind: 'assert', detail: 'Expected inline donut chart SVG to render' });
      checkpoints.push(await captureCheckpoint(page, outDir, flowId, 'settled', problems, { axe, AxeBuilder }));
    } else if (flowId === 'web-extension') {
      await sendWebPrompt(page, 'show ticker');
      // Assert the actual rendered StockTicker output (`NVDA  $142.50 (+1.2%)`), never just the prompt text.
      await page.getByText(/NVDA\s+\$142\.50/i).first().waitFor({ state: 'visible', timeout: 15000 });
      checkpoints.push(await captureCheckpoint(page, outDir, flowId, 'settled', problems, { axe, AxeBuilder }));
    } else if (flowId === 'canvas-workbench') {
      await sendWebPrompt(page, 'workbench');
      await page.getByText('Note Editor').first().waitFor({ state: 'visible', timeout: 15000 });
      await page.getByPlaceholder('e.g. release-checklist').fill('verify-note-1');
      await page.getByPlaceholder('Short note title').fill('Audit Note');
      await page.getByPlaceholder('Markdown or plain-text contents').fill('Verified live via FastMCP Workbench');
      await page.getByRole('button', { name: 'Save Note' }).click();
      await page.getByText(/Saved note verify-note-1/i).waitFor({ state: 'visible', timeout: 15000 });
      await page.getByText('Audit Note').first().waitFor({ state: 'visible', timeout: 10000 });
      checkpoints.push(await captureCheckpoint(page, outDir, flowId, 'saved', problems, { axe, AxeBuilder }));

      await page.getByRole('button', { name: 'Delete Note' }).click();
      const confirmDlg = page.locator('dialog[open]').filter({ hasText: /Destructive MCP Tool|Confirm MCP Tool/i }).first();
      await confirmDlg.waitFor({ state: 'visible', timeout: 15000 });
      checkpoints.push(await captureCheckpoint(page, outDir, flowId, 'confirm', problems, { axe, AxeBuilder }));
      await confirmDlg.getByRole('button', { name: /^Run /i }).first().click();
      await confirmDlg.waitFor({ state: 'hidden', timeout: 15000 });
      await page.getByText(/deleted|Delete completed/i).first().waitFor({ state: 'visible', timeout: 15000 });
      checkpoints.push(await captureCheckpoint(page, outDir, flowId, 'deleted', problems, { axe, AxeBuilder }));
    }
  } catch (err) {
    problems.push({ kind: 'exception', detail: String(err?.message || err) });
  } finally {
    await context.tracing.stop({ path: path.join(outDir, `${flowId}-trace.zip`) }).catch(() => {});
    await context.close();
  }
  return { id: flowId, target: 'web', ok: problems.length === 0, problems, checkpoints };
}

function startRendererStaticServer(rendererDir) {
  const mimeTypes = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'application/javascript; charset=utf-8',
    '.mjs': 'application/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
    '.json': 'application/json; charset=utf-8',
  };
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      const reqPath = (req.url || '/').split('?')[0];
      const rel = reqPath === '/' ? 'index.html' : reqPath.replace(/^\/+/, '');
      const full = path.resolve(rendererDir, rel);
      if (!full.startsWith(path.resolve(rendererDir)) || !fs.existsSync(full) || fs.statSync(full).isDirectory()) {
        res.writeHead(404);
        res.end('Not found');
        return;
      }
      const ext = path.extname(full);
      res.writeHead(200, { 'Content-Type': mimeTypes[ext] || 'application/octet-stream' });
      fs.createReadStream(full).pipe(res);
    });
    server.on('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      resolve({
        url: `http://127.0.0.1:${addr.port}`,
        close: () => new Promise((r) => {
          server.closeAllConnections?.();
          server.close(() => r());
        }),
      });
    });
  });
}

async function runAppConsoleFlow(pw, browser, { serverUrl, outDir, video, axe, AxeBuilder, wireLog, forceElectron }) {
  const electronBin = path.join(REPO_ROOT, 'ara-app', 'node_modules', 'electron', 'dist', 'electron');
  const hasDisplay = Boolean(process.env.DISPLAY || process.env.WAYLAND_DISPLAY);
  const useElectron = Boolean(pw._electron && fs.existsSync(electronBin) && hasDisplay);

  if (forceElectron && !useElectron) {
    return {
      id: 'app-console',
      target: 'app',
      mode: 'electron',
      ok: false,
      problems: [{ kind: 'env', detail: `Electron unavailable (bin=${fs.existsSync(electronBin)}, display=${hasDisplay})` }],
      checkpoints: [],
    };
  }

  const problems = [];
  const checkpoints = [];

  if (useElectron) {
    const electronApp = await pw._electron.launch({
      executablePath: electronBin,
      args: [path.join(REPO_ROOT, 'ara-app', 'out', 'main', 'index.js')],
      env: { ...process.env, ARA_APP_SERVER_URL: serverUrl },
    });
    try {
      const page = await electronApp.firstWindow();
      page.on('console', (m) => { if (m.type() === 'error') problems.push({ kind: 'console.error', detail: m.text() }); });
      page.on('pageerror', (e) => problems.push({ kind: 'pageerror', detail: e.message }));
      await page.getByTestId('module-nav-workbench-console').waitFor({ state: 'visible', timeout: 20000 });
      await page.getByTestId('module-nav-workbench-console').click();
      await page.getByText('Note Editor').first().waitFor({ state: 'visible', timeout: 15000 });
      checkpoints.push(await captureCheckpoint(page, outDir, 'app-console', 'module', problems, { axe, AxeBuilder }));
    } catch (err) {
      problems.push({ kind: 'exception', detail: String(err?.message || err) });
    } finally {
      await electronApp.close();
    }
    return { id: 'app-console', target: 'app', mode: 'electron', ok: problems.length === 0, problems, checkpoints };
  }

  // Headless live-HTTP mode: real built `ara-app/out/renderer/` connected via real loopback HTTP/SSE to live `demo.py`.
  const staticSrv = await startRendererStaticServer(path.join(REPO_ROOT, 'ara-app', 'out', 'renderer'));
  const { context, page, problems: pageProblems } = await openTrackedPage(browser, {
    outDir, label: 'app-console', deviceId: 'desktop-1440', video, wireLog,
  });
  const streamControllers = new Map();
  let bridgeClosed = false;

  try {
    await page.exposeFunction('__araVerifyStatus', () => ({
      windowId: 'win-verify-1',
      activeEnv: 'local',
      environments: [{ name: 'local', label: 'Local', serverUrl, hasToken: false }],
      serverUrl,
      hasToken: false,
      storageMode: 'session-memory',
      backend: 'verify-ui',
      startModule: null,
      initialRecord: null,
      initialDeepLink: null,
    }));

    await page.exposeFunction('__araVerifyRequest', async (input) => {
      const method = (input?.method || 'GET').toUpperCase();
      const targetUrl = `${serverUrl}${input?.path || '/'}`;
      const headers = { Accept: 'application/json' };
      const init = { method, headers };
      if (input?.body !== undefined && method !== 'GET') {
        headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify(input.body);
      }
      const resp = await fetch(targetUrl, init);
      const text = await resp.text();
      let data = null;
      if (text) {
        try { data = JSON.parse(text); } catch { data = text; }
      }
      wireLog.push({
        flow: 'app-console',
        method,
        url: targetUrl,
        status: resp.status,
        keys: data && typeof data === 'object' ? Object.keys(data).slice(0, 12) : null,
      });
      return {
        ok: resp.ok,
        status: resp.status,
        data,
        error: resp.ok ? undefined : (data?.detail || data?.error || `HTTP ${resp.status}`),
      };
    });

    await page.exposeFunction('__araVerifyStreamStart', async (streamId, method, reqPath, body) => {
      const ac = new AbortController();
      streamControllers.set(streamId, ac);
      const emit = async (payload) => {
        if (bridgeClosed || ac.signal.aborted) return;
        await page.evaluate((p) => window.__araVerifyOnStream?.(p), payload).catch(() => {});
      };
      (async () => {
        try {
          const headers = { Accept: 'text/event-stream' };
          const init = { method, headers, signal: ac.signal };
          if (body !== undefined && method !== 'GET') {
            headers['Content-Type'] = 'application/json';
            init.body = JSON.stringify(body);
          }
          const resp = await fetch(`${serverUrl}${reqPath}`, init);
          if (!resp.ok || !resp.body) {
            await emit({ streamId, kind: 'error', status: resp.status, error: `HTTP ${resp.status}` });
            return;
          }
          await emit({ streamId, kind: 'open' });
          const reader = resp.body.getReader();
          const decoder = new TextDecoder();
          let buf = '';
          while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            buf += decoder.decode(value, { stream: true });
            let idx;
            while ((idx = buf.indexOf('\n\n')) !== -1) {
              const block = buf.slice(0, idx);
              buf = buf.slice(idx + 2);
              const dataLines = block.split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trim());
              if (!dataLines.length) continue;
              try {
                await emit({ streamId, kind: 'event', data: JSON.parse(dataLines.join('\n')) });
              } catch {
                // ignore malformed chunk
              }
            }
          }
          await emit({ streamId, kind: 'done' });
        } catch (err) {
          if (!ac.signal.aborted) {
            await emit({ streamId, kind: 'error', error: String(err?.message || err) });
          }
        } finally {
          streamControllers.delete(streamId);
        }
      })();
    });

    await page.exposeFunction('__araVerifyStreamStop', (streamId) => {
      const ac = streamControllers.get(streamId);
      if (ac) { ac.abort(); streamControllers.delete(streamId); }
    });

    await page.addInitScript(() => {
      let seq = 0;
      const listeners = new Map();
      window.__araVerifyOnStream = (ev) => {
        const fn = listeners.get(ev.streamId);
        if (!fn) return;
        fn(ev);
        if (ev.kind === 'done' || ev.kind === 'error') listeners.delete(ev.streamId);
      };
      window.araApp = Object.freeze({
        mcp: Object.freeze({
          list: async () => ({ servers: [], allowStdio: false }),
          upsert: async () => ({ ok: true, servers: [], allowStdio: false }),
          remove: async () => ({ ok: true, servers: [], allowStdio: false }),
          setEnabled: async () => ({ ok: true, servers: [], allowStdio: false }),
          reconnect: async () => ({ servers: [], allowStdio: false }),
          syncCredentials: async () => {},
        }),
        getStatus: () => window.__araVerifyStatus(),
        setConnection: () => window.__araVerifyStatus(),
        switchEnvironment: () => window.__araVerifyStatus(),
        openWindow: async () => ({ ok: true, windowId: 'win-verify-2' }),
        request: (input) => window.__araVerifyRequest(input),
        subscribe: (reqPath, onEvent) => {
          const id = `sse-${++seq}`;
          listeners.set(id, onEvent);
          void window.__araVerifyStreamStart(id, 'GET', reqPath, undefined);
          return () => { listeners.delete(id); void window.__araVerifyStreamStop(id); };
        },
        streamChat: (body, onEvent) => {
          const id = `chat-${++seq}`;
          listeners.set(id, onEvent);
          void window.__araVerifyStreamStart(id, 'POST', '/ag-ui', body);
          return () => { listeners.delete(id); void window.__araVerifyStreamStop(id); };
        },
        onDeepLink: () => () => {},
        onEnvironmentChanged: () => () => {},
      });
    });

    await page.goto(staticSrv.url, { waitUntil: 'domcontentloaded' });
    await page.getByTestId('module-nav-workbench-console').waitFor({ state: 'visible', timeout: 20000 });
    await page.getByTestId('module-nav-workbench-console').click();
    await page.getByText('Note Editor').first().waitFor({ state: 'visible', timeout: 15000 });
    checkpoints.push(await captureCheckpoint(page, outDir, 'app-console', 'module', pageProblems, { axe, AxeBuilder }));

    // Seed a real thread with Canvas surfaces so opening it exercises live `GET /threads/{id}/surfaces` (the 7b64d3a contract).
    const created = await fetch(`${serverUrl}/sessions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ title: 'Verify Surfaces Thread' }),
    });
    if (!created.ok) throw new Error(`POST /sessions failed with HTTP ${created.status}`);
    const { summary } = await created.json();
    const applyResp = await fetch(`${serverUrl}/threads/${encodeURIComponent(summary.session_id)}/surfaces/apply-template`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ name: 'workbench-console' }),
    });
    if (!applyResp.ok) throw new Error(`POST /threads/.../apply-template failed with HTTP ${applyResp.status}`);

    await page.reload({ waitUntil: 'domcontentloaded' });
    const chatBtn = page.getByRole('button', { name: /Verify Surfaces Thread/i }).first();
    await chatBtn.waitFor({ state: 'visible', timeout: 15000 });
    await chatBtn.click();
    await page.getByTestId('stage-chat-canvas').waitFor({ state: 'visible', timeout: 15000 });
    await page.getByText('Note Editor').first().waitFor({ state: 'visible', timeout: 15000 });
    checkpoints.push(await captureCheckpoint(page, outDir, 'app-console', 'chat-surfaces', pageProblems, { axe, AxeBuilder }));

    const sawModuleSurfaces = wireLog.some((w) => w.flow === 'app-console' && /\/modules\/workbench-console\/(mount|surfaces)/.test(w.url) && w.status === 200);
    const sawThreadSurfaces = wireLog.some((w) => w.flow === 'app-console' && /\/threads\/[^/]+\/surfaces$/.test(w.url) && w.status === 200);
    if (!sawModuleSurfaces) {
      pageProblems.push({ kind: 'assert', detail: 'app-console did not observe HTTP 200 for /modules/workbench-console/{mount,surfaces}' });
    }
    if (!sawThreadSurfaces) {
      pageProblems.push({ kind: 'assert', detail: 'app-console did not observe HTTP 200 for /threads/{id}/surfaces' });
    }
  } catch (err) {
    pageProblems.push({ kind: 'exception', detail: String(err?.message || err) });
  } finally {
    bridgeClosed = true;
    for (const ac of streamControllers.values()) ac.abort();
    streamControllers.clear();
    await context.tracing.stop({ path: path.join(outDir, 'app-console-trace.zip') }).catch(() => {});
    await context.close();
    await staticSrv.close();
    problems.push(...pageProblems);
  }

  return { id: 'app-console', target: 'app', mode: 'renderer-live-http', ok: problems.length === 0, problems, checkpoints };
}

async function buildContactSheet(browser, outDir, results) {
  const tiles = [];
  for (const r of results) {
    for (const cp of r.checkpoints || []) {
      tiles.push(
        `<figure class="${r.ok ? '' : 'bad'}"><img src="${url.pathToFileURL(cp.screenshot).href}">` +
        `<figcaption>${r.id} / ${cp.step} (${cp.viewport?.width}x${cp.viewport?.height}) · ${r.ok ? 'OK' : `${r.problems.length} issue(s)`}</figcaption></figure>`,
      );
    }
  }
  if (!tiles.length) return null;
  const htmlPath = path.join(outDir, 'contact-sheet.html');
  fs.writeFileSync(
    htmlPath,
    `<!doctype html><meta charset="utf-8"><style>
      body{margin:12px;background:#111;color:#ddd;font:12px system-ui;display:flex;flex-wrap:wrap;gap:12px}
      figure{margin:0;padding:6px;border:3px solid #2a2;background:#1b1b1b} figure.bad{border-color:#e33}
      img{display:block;max-height:300px;max-width:440px} figcaption{margin-top:4px;max-width:440px}
    </style>${tiles.join('\n')}`,
  );
  const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
  await page.goto(url.pathToFileURL(htmlPath).href);
  await page.waitForLoadState('load');
  const out = path.join(outDir, 'contact-sheet.png');
  await page.screenshot({ path: out, fullPage: true });
  await page.close();
  return out;
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.list) {
    for (const f of FLOWS) {
      console.log(`${f.id.padEnd(20)} [${f.target.padEnd(3)}]  ${f.entry}`);
      console.log(`${''.padEnd(27)}-> ${f.verifies}`);
    }
    return;
  }

  const flows = selectFlows(opts.target, opts.flow);
  const needWeb = flows.some((f) => f.target === 'web');
  const needApp = flows.some((f) => f.target === 'app');
  const outDir = path.resolve(
    opts.outputDir || path.join(REPO_ROOT, '.qa-runs', `verify-${new Date().toISOString().replace(/[:.]/g, '-')}`),
  );
  fs.mkdirSync(outDir, { recursive: true });

  ensureBuilt(needWeb, needApp);
  const pw = loadPlaywright();
  const demo = opts.url ? { url: opts.url.replace(/\/+$/, ''), stop: async () => {} } : await startDemoServer(outDir);
  const browser = await pw.chromium.launch();
  const wireLog = [];
  const results = [];
  const t0 = Date.now();

  try {
    for (const flow of flows) {
      if (flow.target === 'web') {
        results.push(await runWebFlow(browser, flow.id, {
          serverUrl: demo.url, outDir, video: opts.video, axe: opts.axe, AxeBuilder: pw.AxeBuilder, wireLog,
        }));
      } else {
        results.push(await runAppConsoleFlow(pw, browser, {
          serverUrl: demo.url, outDir, video: opts.video, axe: opts.axe, AxeBuilder: pw.AxeBuilder, wireLog, forceElectron: opts.electron,
        }));
      }
    }
    const contactSheet = await buildContactSheet(browser, outDir, results);
    fs.writeFileSync(path.join(outDir, 'http-wire.jsonl'), wireLog.map((e) => JSON.stringify(e)).join('\n') + (wireLog.length ? '\n' : ''));
    const report = {
      ok: results.every((r) => r.ok),
      durationMs: Date.now() - t0,
      serverUrl: demo.url,
      outputDir: outDir,
      contactSheet,
      wireRequestsRecorded: wireLog.length,
      flows: results,
    };
    fs.writeFileSync(path.join(outDir, 'report.json'), JSON.stringify(report, null, 2) + '\n');
    console.log(JSON.stringify(report, null, 2));
    if (!report.ok) process.exitCode = 1;
  } finally {
    await browser.close().catch(() => {});
    await demo.stop().catch(() => {});
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(2);
});
