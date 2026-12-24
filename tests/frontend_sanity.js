// Node + Headless Chrome (CDP) comprehensive V3 sanity & layout check (Desktop 1280x800 + Mobile 390x844)
const fs = require('fs'), path = require('path'), vm = require('vm'), { spawn } = require('child_process');
const root = path.resolve(__dirname, '..');
const site = path.join(root, 'site');
let fails = 0;
let passed = 0;
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (c) passed++; else fails++; };

// 1. Static checks
new vm.Script(fs.readFileSync(path.join(site, 'app.js'), 'utf8'), { filename: 'app.js' });
ok(true, 'app.js syntax valid');

const ctx = { window: {} };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(site, 'feeds-data.js'), 'utf8'), ctx);
const D = ctx.window.TONGSHI_DATA;
ok(D && Array.isArray(D.items) && D.items.length > 0, 'feeds-data.js exposes items (' + (D && D.items.length) + ')');
ok(D && D.weekly && D.weekly.week_id && D.weekly.total_selected > 0, 'weekly digest present (' + (D && D.weekly && D.weekly.week_id) + ', ' + (D && D.weekly && D.weekly.total_selected) + ' items)');
ok(D && D.papers && Array.isArray(D.papers.items) && D.papers.items.length > 0, 'paper radar present (' + (D && D.papers && D.papers.items.length) + ' papers)');
ok(D && D.macro_calendar && D.macro_calendar.sec_filings.length > 0 && D.macro_calendar.macro_releases.length > 0, 'macro_calendar present (SEC=' + (D && D.macro_calendar && D.macro_calendar.sec_filings.length) + ', macro=' + (D && D.macro_calendar && D.macro_calendar.macro_releases.length) + ')');

const html = fs.readFileSync(path.join(site, 'index.html'), 'utf8');
ok(!/<\\\//.test(html), 'index.html has no escaped closing tags');
ok(!/feed\.xml|application\/rss\+xml|rss-btn/.test(html), 'no feed.xml / RSS subscription links in index.html');

ok(!fs.existsSync(path.join(site, 'feed.xml')), 'site/feed.xml removed');

const cctx = { window: {} };
vm.createContext(cctx);
vm.runInContext(fs.readFileSync(path.join(site, 'china-hardtech-data.js'), 'utf8'), cctx);
const CH = cctx.window.TONGSHI_CHINA_HARDTECH;
ok(CH && Array.isArray(CH.r) && CH.r.length >= 1500, 'china-hardtech-data.js exposes directory (' + (CH && CH.r && CH.r.length) + ' companies)');
ok(CH && CH.r.filter(r => r[3] === 0).length >= 550, 'directory includes all live STAR Market companies (' + (CH && CH.r.filter(r => r[3] === 0).length) + ')');
ok(fs.statSync(path.join(site, 'china-hardtech-data.js')).size < 400 * 1024, 'china-hardtech-data.js compact (<400KB: ' + Math.round(fs.statSync(path.join(site, 'china-hardtech-data.js')).size / 1024) + 'KB)');
ok(D && D.macro_calendar && D.macro_calendar.cninfo_filings && D.macro_calendar.cninfo_filings.items.length > 0, 'cninfo_filings present (' + (D && D.macro_calendar && D.macro_calendar.cninfo_filings && D.macro_calendar.cninfo_filings.items.length) + ')');
ok(D && D.macro_calendar && D.macro_calendar.sec_total_count === 35, 'SEC tracks 35 companies (' + (D && D.macro_calendar && D.macro_calendar.sec_total_count) + ')');
ok(/china-hardtech-data.js/.test(html), 'index.html loads china-hardtech-data.js');

// 2. Headless Chrome CDP checks
const port = 9335;
const chrome = spawn('google-chrome', [
  '--headless=new', '--no-sandbox', '--disable-gpu',
  '--remote-debugging-port=' + port,
  '--user-data-dir=/tmp/tt-cdp-v3-' + Date.now(),
  'about:blank'
], { stdio: 'ignore' });
const sleep = ms => new Promise(r => setTimeout(r, ms));

(async () => {
  let targets;
  for (let i = 0; i < 40; i++) {
    try { targets = await (await fetch('http://127.0.0.1:' + port + '/json')).json(); if (targets.length) break; } catch (e) {}
    await sleep(250);
  }
  const page = targets.find(t => t.type === 'page');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise(r => ws.onopen = r);
  let id = 0; const pending = {}; const errors = [];
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pending[m.id]) { pending[m.id](m); delete pending[m.id]; }
    if (m.method === 'Runtime.exceptionThrown') errors.push(JSON.stringify(m.params.exceptionDetails).slice(0,500));
    if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') errors.push('console.error ' + JSON.stringify(m.params.args));
  };
  const send = (method, params) => new Promise(r => { const i = ++id; pending[i] = r; ws.send(JSON.stringify({ id: i, method, params })); });
  const ev = async expr => {
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r.result.exceptionDetails) errors.push(r.result.exceptionDetails.text + ' ' + ((r.result.exceptionDetails.exception||{}).description||'').slice(0,300) + ' EXPR:' + expr.slice(0,120));
    return r.result.result && r.result.result.value;
  };

  await send('Runtime.enable');
  await send('Page.enable');

  // --- Desktop 1280x800 ---
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: 'file://' + path.join(site, 'index.html') });
  await sleep(2200);

  ok((await ev("document.querySelectorAll('.news-item').length")) > 0, '[Desktop] 今日要闻 rendered');
  ok(!(await ev("!!document.getElementById('loadingState')")), '[Desktop] loading skeleton replaced');
  ok(await ev("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), '[Desktop 1280x800] zero horizontal overflow (news)');
  const navWrap = await ev("(function(){var b=Array.from(document.querySelectorAll('#viewNav .view-btn')); var ys=new Set(b.map(x=>Math.round(x.getBoundingClientRect().top))); return ys.size;})()");
  ok(navWrap === 1, '[Desktop 1280x800] nav bar stays cleanly single-row (rows=' + navWrap + ')');

  // Search on news
  await ev("(function(){var i=document.getElementById('newsSearch'); i.value='AI'; i.dispatchEvent(new Event('input'));})()");
  await sleep(200);
  ok((await ev("document.querySelectorAll('#newsList .news-item').length")) > 0, '[Desktop] news search filters cleanly');
  await ev("(function(){var i=document.getElementById('newsSearch'); i.value=''; i.dispatchEvent(new Event('input'));})()");

  // Tab: 本周精华
  await ev("document.querySelector('[data-view=\"weekly\"]').click()");
  await sleep(300);
  ok((await ev("document.querySelectorAll('#weeklyContent .weekly-cat').length")) >= 3, '[Desktop] 本周精华 renders category sections');
  ok((await ev("document.querySelectorAll('#weeklyArchives .archive-pill').length")) >= 1, '[Desktop] 本周精华 shows archive link');
  ok(await ev("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), '[Desktop 1280x800] zero horizontal overflow (weekly)');

  // Tab: 论文速递
  await ev("document.querySelector('[data-view=\"papers\"]').click()");
  await sleep(300);
  const pAll = await ev("document.querySelectorAll('#paperList .news-item').length");
  ok(pAll > 0, '[Desktop] 论文速递 renders matched papers (' + pAll + ')');
  ok((await ev("document.querySelectorAll('#paperList .pdf-link').length")) > 0, '[Desktop] 论文速递 renders direct arXiv PDF links');
  await ev("document.querySelector('#paperTopics [data-ptopic=\"compute_arch\"]').click()");
  await sleep(150);
  const pFiltered = await ev("document.querySelectorAll('#paperList .news-item').length");
  ok(pFiltered > 0 && pFiltered <= pAll, '[Desktop] paper topic filter works (compute_arch=' + pFiltered + ')');
  await ev("(function(){var i=document.getElementById('paperSearch'); i.value='agent'; i.dispatchEvent(new Event('input'));})()");
  await sleep(150);
  ok(await ev("document.getElementById('paperList').innerHTML.length > 0"), '[Desktop] paper search works');
  await ev("(function(){var i=document.getElementById('paperSearch'); i.value=''; i.dispatchEvent(new Event('input')); document.querySelector('#paperTopics [data-ptopic=\"all\"]').click();})()");

  // Tab: 宏观与公告（4 个子页签）
  await ev("document.querySelector('[data-view=\"macro\"]').click()");
  await sleep(300);
  ok((await ev("document.querySelectorAll('#macroSub button').length")) === 4, '[Desktop] 宏观与公告 has 4 sub-tabs');
  const cnRows = await ev("document.querySelectorAll('#macroContent .cninfo-row').length");
  ok(cnRows > 0, '[Desktop] A 股公告（巨潮）renders CNINFO filings (' + cnRows + ')');
  const cnPdf = await ev("Array.from(document.querySelectorAll('#macroContent .cninfo-row .sec-open')).every(a => a.href.indexOf('https://static.cninfo.com.cn/') === 0 && /\.pdf$/i.test(a.href))");
  ok(cnPdf, '[Desktop] CNINFO rows link directly to official 巨潮 PDF');
  await ev("document.querySelector('#cninfoEvents [data-cev=\"季报\"]').click()");
  await sleep(150);
  const qRows = await ev("document.querySelectorAll('#macroContent .cninfo-row').length");
  const qOk = await ev("Array.from(document.querySelectorAll('#macroContent .cninfo-row .sec-event')).every(e => e.textContent === '季报')");
  ok(qRows > 0 && qRows < cnRows && qOk, '[Desktop] CNINFO event filter 季报 works (' + qRows + ')');
  await ev("document.querySelector('#cninfoEvents [data-cev=\"all\"]').click()");
  await ev("(function(){var i=document.getElementById('cninfoSearch'); i.value='中微'; i.dispatchEvent(new Event('input'));})()");
  await sleep(250);
  const cnSearch = await ev("document.querySelectorAll('#macroContent .cninfo-row').length");
  ok(cnSearch > 0 && cnSearch < cnRows, '[Desktop] CNINFO company search works (' + cnSearch + ')');
  await ev("(function(){var i=document.getElementById('cninfoSearch'); i.value=''; i.dispatchEvent(new Event('input'));})()");
  await sleep(200);

  await ev("document.querySelector('#macroSub [data-sub=\"sec\"]').click()");
  await sleep(200);
  const secAll = await ev("document.querySelectorAll('#macroContent .sec-row:not(.cninfo-row)').length");
  const tickerBtns = await ev("document.querySelectorAll('#macroTickers [data-ticker]').length");
  ok(secAll > 0 && tickerBtns === 36, '[Desktop] 美股 SEC renders filings (' + secAll + ') with 35 ticker filters');
  const secGeneric = await ev("Array.from(document.querySelectorAll('#macroContent .sec-desc .tx')).filter(e => /外国发行人临时报告|Items?:/.test(e.textContent)).length");
  ok(secGeneric === 0, '[Desktop] SEC titles have no generic 外国发行人临时报告 / Items codes');
  await ev("document.querySelector('#macroTickers [data-ticker=\"MU\"]').click()");
  await sleep(150);
  const muCount = await ev("document.querySelectorAll('#macroContent .sec-row').length");
  ok(muCount > 0 && muCount < secAll, '[Desktop] ticker filter MU (newly added) works (' + muCount + ' filings)');
  await ev("document.querySelector('#macroTickers [data-ticker=\"all\"]').click()");
  ok(await ev("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), '[Desktop 1280x800] zero horizontal overflow (SEC)');

  await ev("document.querySelector('#macroSub [data-sub=\"china\"]').click()");
  await sleep(250);
  const dirFirst = await ev("document.querySelectorAll('#macroContent .dir-row').length");
  ok(dirFirst === 60, '[Desktop] 中国硬科技公司库 renders first page of 60 (' + dirFirst + ')');
  const dirTotal = await ev("(window.TONGSHI_CHINA_HARDTECH.r.length)");
  ok(/共收录\s*\d+\s*家/.test(await ev("document.getElementById('dirCount').textContent")) && dirTotal >= 1500, '[Desktop] directory shows total count (' + dirTotal + ')');
  ok((await ev("document.querySelectorAll('#dirLayers [data-dlayer]').length")) === 4, '[Desktop] 产业链环节 filter has 全部/上游/中游/下游');
  ok((await ev("document.querySelectorAll('#macroContent .dir-row .badge-sub').length")) > 0 && (await ev("document.querySelectorAll('#macroContent .dir-row .badge-layer').length")) === dirFirst, '[Desktop] rows show chainLayer + subSegment badges');
  await ev("document.getElementById('dirMore').click()");
  await sleep(150);
  ok((await ev("document.querySelectorAll('#macroContent .dir-row').length")) === 120, '[Desktop] 加载更多 loads next 60');
  await ev("document.querySelector('#dirBoards [data-dboard=\"0\"]').click()");
  await sleep(150);
  const starOk = await ev("Array.from(document.querySelectorAll('#macroContent .dir-row .badge-board')).every(e => e.textContent === '科创板')");
  ok(starOk && (await ev("document.querySelectorAll('#macroContent .dir-row').length")) > 0, '[Desktop] board filter 科创板 works');
  await ev("document.querySelector('#dirBoards [data-dboard=\"all\"]').click()");
  await ev("document.querySelector('#dirLayers [data-dlayer=\"0\"]').click()");
  await sleep(150);
  ok(await ev("Array.from(document.querySelectorAll('#macroContent .dir-row .badge-layer')).every(e => e.textContent === '上游')"), '[Desktop] chain layer filter 上游 works');
  await ev("document.querySelector('#dirLayers [data-dlayer=\"all\"]').click()");
  await ev("(function(){var c=document.getElementById('dirAtlasOnly'); c.checked=true; c.dispatchEvent(new Event('change'));})()");
  await sleep(150);
  const atlasRows = await ev("document.querySelectorAll('#macroContent .dir-row').length");
  ok(atlasRows > 0 && (await ev("Array.from(document.querySelectorAll('#macroContent .dir-row')).every(r => !!r.querySelector('.badge-atlas'))")), '[Desktop] 仅看产业链图谱核心标的 toggle works (' + atlasRows + ' shown)');
  await ev("(function(){var c=document.getElementById('dirAtlasOnly'); c.checked=false; c.dispatchEvent(new Event('change'));})()");
  await ev("(function(){var i=document.getElementById('dirSearch'); i.value='688981'; i.dispatchEvent(new Event('input'));})()");
  await sleep(250);
  ok((await ev("document.querySelectorAll('#macroContent .dir-row').length")) >= 1 && (await ev("document.querySelector('#macroContent .dir-row .dir-name').textContent")) === '中芯国际', '[Desktop] directory search by stock code finds 中芯国际');
  await ev("(function(){var i=document.getElementById('dirSearch'); i.value='减速器'; i.dispatchEvent(new Event('input'));})()");
  await sleep(250);
  const redRows = await ev("document.querySelectorAll('#macroContent .dir-row').length");
  ok(redRows > 0, '[Desktop] directory search by technology/node keyword 减速器 works (' + redRows + ')');
  const dirLinks = await ev("Array.from(document.querySelectorAll('#macroContent .dir-row .sec-open')).every(a => a.href.indexOf('http://www.cninfo.com.cn/new/disclosure/stock?stockCode=') === 0 && a.href.indexOf('&orgId=') > 0)");
  ok(dirLinks, '[Desktop] directory rows link to CNINFO official disclosure page');
  await ev("(function(){var i=document.getElementById('dirSearch'); i.value=''; i.dispatchEvent(new Event('input'));})()");
  await sleep(200);
  ok(await ev("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), '[Desktop 1280x800] zero horizontal overflow (directory)');

  await ev("document.querySelector('#macroSub [data-sub=\"macro\"]').click()");
  await sleep(150);
  ok((await ev("document.querySelectorAll('#macroContent .sec-row').length")) === 0 && (await ev("document.querySelectorAll('#macroContent .news-item').length")) > 0, '[Desktop] 官方宏观数据 sub-tab works');
  ok(await ev("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), '[Desktop 1280x800] zero horizontal overflow (macro)');

  // Tab: YouTube 影院 + TV mode + Light/Dark theme
  await ev("document.querySelector('[data-view=\"youtube\"]').click()");
  await sleep(400);
  ok((await ev("document.querySelectorAll('#ytGrid .video-card').length")) > 0, '[Desktop] YouTube 影院 renders video cards');
  await ev("document.getElementById('btnTV').click()");
  await sleep(400);
  ok(!(await ev("document.getElementById('tvModal').hidden")), '[Desktop] TV mode opens cleanly');
  const bg1 = await ev("getComputedStyle(document.querySelector('.tv-panel')).backgroundColor");
  await ev("document.getElementById('btnTheme').click()");
  await sleep(150);
  const bg2 = await ev("getComputedStyle(document.querySelector('.tv-panel')).backgroundColor");
  const pair = new Set([bg1, bg2]);
  ok(pair.has('rgb(247, 245, 240)') && pair.has('rgb(15, 17, 20)'), '[Desktop] TV panel adapts to both dark & light themes (' + bg1 + ' <-> ' + bg2 + ')');
  await ev("document.getElementById('btnTheme').click()");
  await ev("document.querySelector('#tvModal [data-close]').click()");

  // --- Mobile 390x844 ---
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
  for (const v of ['news', 'weekly', 'papers', 'macro', 'youtube']) {
    await ev("document.querySelector('[data-view=\"" + v + "\"]').click()");
    await sleep(250);
    const overflow = await ev("document.documentElement.scrollWidth - document.documentElement.clientWidth");
    ok(overflow <= 0, '[Mobile 390x844] zero horizontal overflow on ' + v + ' (diff=' + overflow + ')');
  }
  const mobNavRows = await ev("(function(){var b=Array.from(document.querySelectorAll('#viewNav .view-btn')); var ys=new Set(b.map(x=>Math.round(x.getBoundingClientRect().top))); return ys.size;})()");
  ok(mobNavRows === 1, '[Mobile 390x844] nav bar stays single-row horizontally scrollable (rows=' + mobNavRows + ')');

  ok(errors.length === 0, 'zero runtime/console errors' + (errors.length ? ': ' + errors.join(' | ') : ''));
  console.log('SUMMARY: ' + passed + ' passed, ' + fails + ' failed');
  chrome.kill();
  process.exit(fails ? 1 : 0);
})().catch(e => { console.error(e); chrome.kill(); process.exit(1); });
