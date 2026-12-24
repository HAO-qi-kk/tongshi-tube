
// Node sanity + CDP interaction test for site/app.js (no deps; Node >= 22)
const fs = require('fs'), path = require('path'), vm = require('vm'), { spawn } = require('child_process');
const root = path.resolve(__dirname, '..');
const site = path.join(root, 'site');
let fails = 0;
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (!c) fails++; };

// 1. syntax
new vm.Script(fs.readFileSync(path.join(site, 'app.js'), 'utf8'), { filename: 'app.js' });
ok(true, 'app.js parses');
// 2. data file evaluates and exposes TONGSHI_DATA with health_summary
const ctx = { window: {} };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(site, 'feeds-data.js'), 'utf8'), ctx);
const D = ctx.window.TONGSHI_DATA;
ok(D && Array.isArray(D.items) && D.items.length > 0, 'feeds-data.js exposes items (' + (D && D.items.length) + ')');
ok(D && D.health_summary && typeof D.health_summary.total === 'number', 'health_summary present: ' + JSON.stringify(D.health_summary && { total: D.health_summary.total, healthy: D.health_summary.healthy, cached_fallback: D.health_summary.cached_fallback, error: D.health_summary.error }));
// 3. HTML script tags well-formed
const html = fs.readFileSync(path.join(site, 'index.html'), 'utf8');
ok(!/<\\\//.test(html), 'index.html has no escaped closing tags');
ok(/<noscript>/.test(html) && /loadingState/.test(html), 'loading skeleton + noscript present');

// 4. headless Chrome via CDP
const port = 9333;
const chrome = spawn('google-chrome', ['--headless=new', '--no-sandbox', '--disable-gpu', '--remote-debugging-port=' + port, '--user-data-dir=/tmp/tt-cdp-' + Date.now(), 'about:blank'], { stdio: 'ignore' });
const sleep = ms => new Promise(r => setTimeout(r, ms));
(async () => {
  let targets;
  for (let i = 0; i < 40; i++) { try { targets = await (await fetch('http://127.0.0.1:' + port + '/json')).json(); if (targets.length) break; } catch (e) {} await sleep(250); }
  const page = targets.find(t => t.type === 'page');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise(r => ws.onopen = r);
  let id = 0; const pending = {}; const errors = [];
  ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.id && pending[m.id]) { pending[m.id](m); delete pending[m.id]; } if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.exception && m.params.exceptionDetails.exception.description || m.params.exceptionDetails.text); if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') errors.push('console.error ' + JSON.stringify(m.params.args)); };
  const send = (method, params) => new Promise(r => { const i = ++id; pending[i] = r; ws.send(JSON.stringify({ id: i, method, params })); });
  const ev = async expr => { const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true }); if (r.result.exceptionDetails) errors.push(r.result.exceptionDetails.text); return r.result.result && r.result.result.value; };
  await send('Runtime.enable'); await send('Page.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: 'file://' + path.join(site, 'index.html') });
  await sleep(2500);
  ok((await ev("document.querySelectorAll('.news-item').length")) > 0, 'news list rendered');
  ok(/源正常/.test(await ev("document.getElementById('healthPillText').textContent")), 'health pill: ' + await ev("document.getElementById('healthPillText').textContent"));
  ok(!(await ev("!!document.getElementById('loadingState')")), 'loading skeleton replaced');
  const cats = await ev("Array.from(document.querySelectorAll('#newsCats .cat-tab')).map(b=>b.firstChild.textContent).join('|')");
  ok(/科技学术/.test(cats), 'short category names: ' + cats);
  ok(await ev("getComputedStyle(document.getElementById('newsCats')).flexWrap") === 'nowrap', 'category bar single row (nowrap)');
  // cluster expand
  const hasBadge = await ev("!!document.querySelector('.cluster-badge')");
  if (hasBadge) {
    await ev("document.querySelector('.cluster-badge').click()");
    ok(await ev("(function(){var b=document.querySelector('.cluster-badge');var u=document.querySelector('[data-cluster-list=\"'+b.dataset.cluster+'\"]');return b.getAttribute('aria-expanded')==='true' && !u.hidden && u.querySelectorAll('a').length>0;})()"), 'cluster badge expands related links');
    await ev("document.querySelector('.cluster-badge').click()");
    ok(await ev("document.querySelector('.cluster-badge').getAttribute('aria-expanded')==='false'"), 'cluster badge collapses');
  } else ok(false, 'cluster badge present');
  // health pill opens source drawer with badges
  await ev("document.getElementById('healthPill').click()");
  ok(await ev("!document.getElementById('sourceDrawer').hidden && document.querySelectorAll('#sourceList .st-badge').length > 0 && !document.getElementById('healthSummaryBox').hidden"), 'health pill opens source manager with status badges (' + await ev("document.querySelectorAll('#sourceList .st-badge').length") + ')');
  await ev("document.getElementById('sourceDrawer').hidden = true");
  // player undo watched
  await ev("document.querySelector('[data-view=youtube]').click()"); await sleep(800);
  const played = await ev("(function(){var el=document.querySelector('[data-play]'); if(!el) return false; el.click(); return true;})()");
  if (played) {
    const before = await ev("document.getElementById('playerActions').textContent");
    await ev("(function(){var b=document.querySelector('#playerActions [data-act=\"read\"]'); b.click();})()");
    const after = await ev("document.getElementById('playerActions').textContent");
    ok(/撤销已看/.test(before) && !/撤销已看/.test(after), 'player watched toggle: "' + before.trim().replace(/\s+/g,' ') + '" -> "' + after.trim().replace(/\s+/g,' ') + '"');
  } else console.log('SKIP player (no video card visible)');
  // TV
  const tv = await ev("(function(){var b=document.getElementById('btnTV')||document.querySelector('[id*=\"tv\" i][id^=\"btn\"]'); if(b){b.click(); return b.id;} return null;})()");
  if (tv) {
    await sleep(800);
    console.log('tv hidden:', await ev("document.getElementById('tvModal').hidden"), 'title:', await ev("document.getElementById('tvTitle').textContent"));
    const t0 = await ev("document.getElementById('tvToggleWatched').textContent");
    await ev("document.getElementById('tvToggleWatched').click()");
    const t1 = await ev("document.getElementById('tvToggleWatched').textContent");
    ok(t0 !== t1, 'TV watched toggle: "' + t0 + '" -> "' + t1 + '" (via ' + tv + ')');
    await ev("document.documentElement.setAttribute('data-theme','light')");
    console.log('TV panel bg light:', await ev("getComputedStyle(document.querySelector('.tv-panel')).backgroundColor"));
  } else console.log('SKIP tv button not found');
  ok(errors.length === 0, 'no runtime exceptions' + (errors.length ? ': ' + errors.join(' | ') : ''));
  chrome.kill();
  process.exit(fails ? 1 : 0);
})().catch(e => { console.error(e); chrome.kill(); process.exit(1); });
