/* 2026/12/08 版的瀏覽器測試：真的把網頁開起來（示範資料、手機寬度），看新的說明、績效卡、分數檢驗有沒有照預期顯示。
   用法：node t_v8_browser.js <index.html> <fixture.json（t_v8.js 產生）> <截圖資料夾>
   不連網路：所有對外連線都擋掉，行情用網頁自己的示範資料（#demo）。 */
'use strict';
const path = require('path'), fs = require('fs'), { chromium } = require('playwright');
const [page0, fxFile, shots] = process.argv.slice(2), fx = JSON.parse(fs.readFileSync(fxFile, 'utf8'));
let pass = 0, fail = 0; const ok = (c, name) => { if (c) pass++; else { fail++; console.log('FAIL', name); } };

(async () => {
  const br = await chromium.launch(), ctx = await br.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, locale: 'zh-TW', timezoneId: 'Asia/Taipei' });
  await ctx.route(/^https?:/, r => r.abort());
  await ctx.addInitScript(d => { try { if (!localStorage.getItem('cfd.sim')) { localStorage.setItem('cfd.sim', JSON.stringify(d.sim)); localStorage.setItem('cfd.paper', JSON.stringify(d.paper)); } } catch (e) { /* 測試環境才會走到這裡 */ } }, { sim: fx.sim, paper: fx.paper });
  let page = await ctx.newPage(); const errs = [];
  page.on('pageerror', e => errs.push('pageerror: ' + e.message));
  page.on('console', m => { if (m.type() === 'error' && !/net::ERR|Failed to load resource/.test(m.text())) errs.push('console: ' + m.text()); });
  await page.goto('file://' + path.resolve(page0) + '#demo');
  await page.waitForSelector('#scan-list .tcard', { timeout: 60000 });
  await page.waitForFunction(() => !window.__app.scan.running, null, { timeout: 60000 });
  await page.waitForTimeout(500);

  /* ---- C：精選 ---- */
  const scan = await page.evaluate(() => {
    const A = window.__app, top = A.topList(), q = s => Array.from(document.querySelectorAll(s));
    return { nTop: top.length, fxTop: top.filter(r => r.inst.cls === 'fx').length, notes: q('#scan-list > .t-note').map(e => e.textContent), cardNotes: q('#scan-list .tcard .t-note').map(e => e.textContent),
      labels: q('#scan-list .tcard .t-rate').map(e => ({ g: e.querySelector('.grade').textContent, l: e.querySelector('b').textContent })), hint: (q('#scan-list > .hint').pop() || {}).textContent || '', ranks: q('#scan-list .t-rank').map(e => e.textContent).join() };
  });
  ok(scan.nTop > 0 && scan.labels.length === scan.nTop, 'scan: featured cards rendered (' + scan.nTop + ')');
  ok(scan.notes.length === 1 && /排在前面不代表比較會賺/.test(scan.notes[0]) && /816 筆/.test(scan.notes[0]), 'scan: one note above the list says rank is not evidence');
  ok(scan.labels.every(x => (x.g === 'A' || x.g === 'B' ? x.l === '可進場' : x.l !== '可進場')), 'scan: A and B both read 可進場, C and D do not');
  ok(!scan.labels.some(x => /適合進場|可小量進場/.test(x.l)), 'scan: the old labels are gone');
  ok(scan.cardNotes.length === scan.fxTop && scan.cardNotes.every(t => /^外匯：10 個貨幣對/.test(t)), 'scan: every FX card (and only those) carries the FX note (' + scan.fxTop + ')');
  ok(/A 和 B 都寫「可進場」/.test(scan.hint), 'scan: the hint under the list explains the labels');
  ok(scan.ranks === Array.from({ length: scan.nTop }, (_, k) => k + 1).join(), 'scan: rank numbers still shown');
  await page.screenshot({ path: path.join(shots, 'scan.png') });

  /* 外匯的分析頁 */
  await page.evaluate(() => { const A = window.__app; A.S.cls = 'fx'; A.renderScan(); });
  await page.click('#scan-list .row');
  await page.waitForSelector('.v-rate', { timeout: 30000 });
  const det = await page.evaluate(() => ({ cls: window.__app.det.inst.cls, note: Array.from(document.querySelectorAll('.t-note')).filter(e => e.offsetParent).map(e => e.textContent) }));
  ok(det.cls === 'fx' && det.note.some(t => /^外匯：10 個貨幣對/.test(t)), 'detail: FX analysis page carries the FX note');
  await page.evaluate(() => { const A = window.__app; A.S.cls = 'crypto'; A.show('scan'); A.renderScan(); });
  await page.click('#scan-list .row'); await page.waitForTimeout(800);
  const det2 = await page.evaluate(() => ({ cls: window.__app.det.inst.cls, n: Array.from(document.querySelectorAll('.t-note')).filter(e => e.offsetParent && /^外匯/.test(e.textContent)).length }));
  ok(det2.cls === 'crypto' && det2.n === 0, 'detail: a crypto analysis page has no FX note');

  /* ---- 說明（還在示範資料的分頁） ---- */
  await page.evaluate(() => window.__app.show('settings')); await page.waitForTimeout(500);
  const help = await page.evaluate(() => Array.from(document.querySelectorAll('ul.plain li')).map(e => e.textContent).filter(t => /2026\/12\/08/.test(t)));
  { const h8 = help.filter(t => /績效卡/.test(t)); ok(h8.length === 1 && /沒有改任何分析、評分、門檻與進出場規則/.test(h8[0]), 'settings: the 2026/12/08 entry explains the change'); } // 同一天後來又多了「實驗帳戶」那一條
  const demoSim = await page.evaluate(() => { const A = window.__app; A.SIM.tab = 'hist'; A.show('sim'); return document.body.innerText.includes('模擬戰不運作') && !document.querySelector('.perf-svg'); });
  ok(demoSim, 'demo data: the paper account stays off, as before');

  /* ---- A、B：模擬交易歷史（示範資料下模擬戰不運作，所以另開一個不是示範資料的分頁；連線全部擋掉，只看紀錄的顯示） ---- */
  const demoPage = page; page = await ctx.newPage();
  page.on('pageerror', e => errs.push('pageerror: ' + e.message));
  page.on('console', m => { if (m.type() === 'error' && !/net::ERR|Failed to load resource|Failed to fetch|ERR_FAILED/.test(m.text())) errs.push('console: ' + m.text()); });
  await page.goto('file://' + path.resolve(page0)); await page.waitForFunction(() => window.__app && window.__app.SIM.st, null, { timeout: 30000 });
  await page.evaluate(() => { const A = window.__app; A.SIM.tab = 'hist'; A.show('sim'); });
  await page.waitForSelector('.perf-svg', { timeout: 30000 });
  const sim = await page.evaluate(() => {
    const root = document.querySelector('#sim-a') || document.body, cells = {}; Array.from(root.querySelectorAll('.pgrid > div')).forEach(d => { cells[d.querySelector('dt').textContent.trim()] = d.querySelector('dd').textContent; });
    const h3 = Array.from(root.querySelectorAll('h3.sb-h')).map(e => e.textContent), chk = Array.from(root.querySelectorAll('.chk-v')).map(e => e.textContent), svg = root.querySelector('.perf-svg polyline');
    return { cells, h3, chk, pts: svg ? svg.getAttribute('points').split(' ').length : 0, rows: Array.from(root.querySelectorAll('table.sb tr')).map(r => r.textContent), lis: Array.from(root.querySelectorAll('.chk-l li')).map(e => e.textContent), n: window.__app.SIM.st.hist.length,
      order: Array.from(root.querySelectorAll('h3.sb-h, details[data-k="sim-grp"], details.sim-h')).slice(0, 4).map(e => e.tagName + ':' + (e.querySelector('summary') ? 'd' : e.textContent.slice(0, 3))) };
  });
  const e = fx.expect;
  ok(sim.n === 160 && sim.h3.some(t => /^績效卡/.test(t) && /160 筆/.test(t)) && sim.h3.some(t => /^分數有沒有用/.test(t) && /模擬戰的紀錄/.test(t)), 'sim: both new blocks are on the history tab');
  ok(sim.cells['獲利因子'].startsWith(e.pf.toFixed(2)), 'sim: profit factor ' + e.pf.toFixed(2) + ' shown (' + sim.cells['獲利因子'].slice(0, 6) + ')');
  ok(sim.cells['最大回落'].startsWith((e.maxDD * 100).toFixed(1) + '%') && sim.cells['最大回落'].includes('最長連賠 ' + e.maxLoss + ' 筆'), 'sim: drawdown and losing streak shown');
  ok(sim.cells['打平要的勝率'].startsWith((e.beWin * 100).toFixed(0) + '%') && /現在 \d+%，(夠|不夠)/.test(sim.cells['打平要的勝率']), 'sim: breakeven win rate next to the actual one');
  ok(/平均賺 \$[\d.]+／賠 \$[\d.]+/.test(sim.cells['賺賠比']), 'sim: payoff with the two averages');
  ok(sim.pts === 161, 'sim: equity curve has one point per trade plus the start (' + sim.pts + ')');
  ok(sim.chk.length === 2 && /每筆平均 [+−]\d\.\d\dR（範圍/.test(sim.chk[0]) && /明確大於 0/.test(sim.chk[0]), 'sim: mean R with its range and the verdict');
  ok(sim.chk[1].includes('分數和結果的相關：' + (e.ic >= 0 ? '+' : '−') + Math.abs(e.ic).toFixed(2)) && /分不出關係/.test(sim.chk[1]), 'sim: score check shows the correlation and says it cannot tell');
  ok(sim.rows.filter(t => /^分數(較低|中間|較高)（\d+–\d+ 分）/.test(t)).length === 3, 'sim: three score groups');
  ok(sim.lis.length === 3 && /^A 級和 B 級/.test(sim.lis[0]) && /^門檻/.test(sim.lis[1]) && /^進場方式/.test(sim.lis[2]) && sim.lis.every(t => /範圍/.test(t)), 'sim: A/B, gate and entry comparisons with ranges');
  ok(sim.order[0] === 'H3:績效卡' && sim.order[1] === 'H3:分數有' && sim.order[2] === 'DETAILS:d', 'sim: new blocks sit above the per-class table and the trade list');
  const box = await page.evaluate(() => { const r = document.querySelector('.perf-svg').getBoundingClientRect(), w = document.documentElement.scrollWidth; return { w: r.width, h: r.height, pageW: w, vw: innerWidth }; });
  ok(box.w > 250 && box.h > 40 && box.pageW <= box.vw, 'sim: curve has a size and nothing overflows the phone width');
  await page.evaluate(() => document.querySelector('h3.sb-h').scrollIntoView()); await page.waitForTimeout(200);
  await page.screenshot({ path: path.join(shots, 'sim.png') });
  await page.evaluate(() => document.querySelectorAll('h3.sb-h')[1].scrollIntoView()); await page.waitForTimeout(200);
  await page.screenshot({ path: path.join(shots, 'sim2.png') });
  // 模擬戰每 5 秒重畫一次：新區塊重畫後還在，沒有錯誤
  await page.waitForTimeout(6000);
  ok(await page.evaluate(() => !!document.querySelector('.perf-svg') && document.querySelectorAll('.chk-v').length === 2), 'sim: still there after the periodic redraw');

  /* ---- B：成績單 ---- */
  await page.evaluate(() => window.__app.show('track'));
  await page.waitForSelector('#s-score', { timeout: 30000 });
  const tr = await page.evaluate(() => { const s = document.querySelector('#s-score'); return { h3: Array.from(s.querySelectorAll('h3.sb-h')).map(e => e.textContent), chk: Array.from(s.querySelectorAll('.chk-v')).map(e => e.textContent), rows: Array.from(s.querySelectorAll('table.sb tr')).map(r => r.textContent) }; });
  ok(tr.h3.some(t => /^分數有沒有用/.test(t) && /紙上紀錄/.test(t)), 'track: the score check is in the scorecard, on the paper record');
  ok(tr.chk.length === 1 && /目前 40 筆，累積到 100 筆再下結論/.test(tr.chk[0]), 'track: 40 paper trades -> no verdict yet');
  ok(tr.rows.some(t => /^全部40/.test(t)) && tr.rows.filter(t => /^分數(較低|中間|較高)/.test(t)).length === 3, 'track: old table intact, three score groups added');
  await page.evaluate(() => Array.from(document.querySelectorAll('#s-score h3.sb-h')).pop().scrollIntoView()); await page.waitForTimeout(200);
  await page.screenshot({ path: path.join(shots, 'track.png') });

  /* ---- 空的帳戶：不顯示新區塊，也不出錯 ---- */
  const ctx2 = await br.newContext({ viewport: { width: 390, height: 844 }, locale: 'zh-TW', timezoneId: 'Asia/Taipei' }); await ctx2.route(/^https?:/, r => r.abort());
  const p2 = await ctx2.newPage(), errs2 = []; p2.on('pageerror', x => errs2.push(x.message));
  await p2.goto('file://' + path.resolve(page0)); await p2.waitForFunction(() => window.__app && window.__app.SIM.st, null, { timeout: 30000 });
  await p2.evaluate(() => { const A = window.__app; A.SIM.tab = 'hist'; A.show('sim'); }); await p2.waitForTimeout(800);
  const empty = await p2.evaluate(() => ({ perf: document.querySelectorAll('.perf-svg').length, h3: Array.from(document.querySelectorAll('h3.sb-h')).map(x => x.textContent).filter(t => /績效卡|分數有沒有用/.test(t)).length, txt: document.body.innerText.includes('模擬交易歷史') }));
  ok(empty.txt && empty.perf === 0 && empty.h3 === 0 && !errs2.length, 'empty account: history tab renders without the new blocks and without errors');
  await p2.evaluate(() => window.__app.show('track')); await p2.waitForTimeout(500);
  ok(await p2.evaluate(() => !!document.querySelector('#s-score') && !/分數有沒有用/.test(document.querySelector('#s-score').textContent)) && !errs2.length, 'empty paper record: scorecard unchanged');

  ok(errs.length === 0, 'no page errors (' + errs.slice(0, 3).join(' | ') + ')');
  await br.close();
  console.log(`t_v8_browser: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.log('CRASH', e.message.split('\n').slice(0, 6).join('\n')); process.exit(2); });
