/* 實驗帳戶「金屬突破」的瀏覽器測試：真的開網頁（手機寬度），Binance 合約的 K 線由這裡假裝回應（用真實的黃金白銀 K 線平移到未來的日期），
   網頁的時鐘調到指定時間。看：網頁自己抓 K 線補算出來的紀錄，和 Node 直接算的逐筆相同；中斷後續算、換裝置重算、從頭重算都一樣；畫面正常。
   用法：node t_v9_browser.js <index.html> <ref.json> <截圖資料夾> */
'use strict';
const path = require('path'), fs = require('fs'), { chromium } = require('playwright'), load = require('./load.js');
const [page0, refFile, shots] = process.argv.slice(2), ref = JSON.parse(fs.readFileSync(refFile, 'utf8')), { Exp } = load(page0), C = Exp.CFG, H = 3600e3, DAY = 86400e3;
let pass = 0, fail = 0; const ok = (c, name) => { if (c) pass++; else { fail++; console.log('FAIL', name); } };
const SYM = { XAUUSDT: 'XAUUSD', XAGUSDT: 'XAGUSD' }, mock = { shift: 0, now: 0, calls: 0 };
const barsOf = id => ref[id].raw.map(r => ({ t: r[0] * 1000 + mock.shift, o: r[1], h: r[2], l: r[3], c: r[4] }));
async function serve(route) { // 假的 fapi.binance.com/fapi/v1/klines：limit、endTime 和真的一樣；最後一根是還沒收完的
  const u = new URL(route.request().url()), id = SYM[u.searchParams.get('symbol')], lim = +(u.searchParams.get('limit') || 500), end = u.searchParams.get('endTime'); mock.calls++;
  if (!id || u.searchParams.get('interval') !== '1h') return route.fulfill({ status: 400, headers: { 'access-control-allow-origin': '*' }, body: '{}' });
  const rows = barsOf(id).filter(b => b.t <= mock.now && (end == null || b.t <= +end)).slice(-Math.min(lim, 1500)).map(b => [b.t, String(b.o), String(b.h), String(b.l), String(b.c), '100', b.t + H - 1, '0', 10, '50', '0', '0']);
  return route.fulfill({ status: 200, contentType: 'application/json', headers: { 'access-control-allow-origin': '*' }, body: JSON.stringify(rows) });
}
function expected(now) { const st = Exp.init(0), raw = {}; for (const id of C.inst) raw[id] = barsOf(id).filter(b => b.t <= now); Exp.feed(st, raw, now - 10e3); if ((st.judgeT || st.status === 'stopped') && !st.verdict) { const all = {}; for (const id of C.inst) all[id] = Exp.clean(raw[id], now - 10e3); Exp.judge(st, all); } return st; }
const core = st => JSON.stringify({ hist: st.hist, ins: st.ins, balance: st.balance, peak: st.peak, maxDd: st.maxDd, status: st.status, judgeT: st.judgeT, verdict: st.verdict, gaps: st.gaps });

(async () => {
  const br = await chromium.launch(), errs = [];
  async function open(ctx, now, hash) {
    mock.now = now; const page = await ctx.newPage();
    page.on('pageerror', e => errs.push('pageerror: ' + e.message));
    await page.clock.install({ time: new Date(now) });
    await page.goto('file://' + path.resolve(page0) + (hash || '')); await page.waitForFunction(() => window.__app && window.__app.EXP && window.__app.EXP.st, null, { timeout: 30000 });
    return page;
  }
  async function newCtx() { const ctx = await br.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, locale: 'zh-TW', timezoneId: 'Asia/Taipei' }); await ctx.route(/^https?:/, r => (/fapi\.binance\.com\/fapi\/v1\/klines/.test(r.request().url()) ? serve(r) : r.abort())); return ctx; }
  const run = page => page.evaluate(async () => { const A = window.__app; A.EXP.last = 0; await A.expRun(); return JSON.parse(JSON.stringify(A.EXP)); });
  const showTab = page => page.evaluate(() => { const A = window.__app; A.SIM.tab = 'exp'; A.show('sim'); });

  /* ---- 0. 今晚的樣子：還沒到開始記錄的時間（K 線平移 7 天，時鐘 2026/12/08 04:30 臺北） ---- */
  mock.shift = 7 * DAY; const N0 = Date.UTC(2026, 11, 7, 20, 30), ctx0 = await newCtx(), p0 = await open(ctx0, N0);
  await p0.waitForFunction(() => window.__app.EXP.ok > 0, null, { timeout: 40000 }); // 不手動觸發：開網頁後自己會補算
  const e0 = expected(N0), s0 = await p0.evaluate(() => JSON.parse(JSON.stringify(window.__app.EXP.st)));
  ok(core(s0) === core(e0) && s0.hist.length === 0 && s0.ins.XAUUSD.n > 200 && s0.ins.XAUUSD.firstT >= C.warm, 'before the start: the page updates by itself, warm-up bars only, nothing recorded (' + s0.ins.XAUUSD.n + ' gold bars)');
  await showTab(p0); await p0.waitForSelector('[data-exp="run"]');
  const v0 = await p0.evaluate(() => ({ tab: document.querySelector('[data-simtab="exp"]').textContent.trim(), txt: document.querySelector('#v-sim').innerText, h3: Array.from(document.querySelectorAll('#v-sim h3.sb-h')).map(e => e.textContent) }));
  ok(v0.tab === '實驗' && /還沒開始記錄/.test(v0.txt) && /12\/9 00:00 以後進場的才算/.test(v0.txt) && /\$1,000\.00/.test(v0.txt), 'before the start: the tab says recording starts 12/9 00:00, balance 1,000');
  ok(v0.h3.some(t => /^黃金/.test(t)) && v0.h3.some(t => /^白銀/.test(t)) && (/突破做多/.test(v0.txt) || /暖機期間的單/.test(v0.txt)) && /滿 100 筆時判定一次（現在 0 筆）/.test(v0.txt) && /還沒有結束的交易/.test(v0.txt), 'before the start: both metals shown with levels or a warm-up position, criteria and empty list');
  await p0.screenshot({ path: path.join(shots, 'exp0.png'), fullPage: true });
  await ctx0.close();

  /* ---- 1. 兩個月後第一次打開（K 線平移 52 週） ---- */
  mock.shift = 364 * DAY; const N1 = Date.UTC(2027, 1, 10, 9, 30), N2 = Date.UTC(2027, 4, 13, 9, 30), ctx = await newCtx();
  let page = await open(ctx, N1); const r1 = await run(page), e1 = expected(N1);
  ok(!r1.err && core(r1.st) === core(e1) && e1.hist.length > 20 && e1.hist.length < 100, 'first open after two months: the page rebuilds the whole record from bars, identical to the direct computation (' + e1.hist.length + ' trades)');
  ok(await page.evaluate(() => { const s = JSON.parse(localStorage.getItem('cfd.exp')); return s && s.hist.length === window.__app.EXP.st.hist.length; }), 'the record is saved in the browser');
  await showTab(page); await page.waitForSelector('#v-sim table.sb');
  const v1 = await page.evaluate(() => ({ tab: document.querySelector('[data-simtab="exp"]').textContent.trim(), txt: document.querySelector('#v-sim').innerText, rows: document.querySelectorAll('#v-sim table.sb tr').length - 1, eq: document.querySelector('#v-sim .card:last-of-type .sim-eq b, #v-sim .sim-eq b').textContent }));
  ok(v1.tab === '實驗 ' + e1.hist.length && v1.rows === Math.min(30, e1.hist.length) && /記錄中/.test(v1.txt) && new RegExp('滿 100 筆時判定一次（現在 ' + e1.hist.length + ' 筆）').test(v1.txt), 'tab count, 30 newest rows, running state, criteria in progress');
  await page.close();

  /* ---- 2. 再過三個月打開：接著算（只抓新的 K 線），滿 100 筆 → 判定 ---- */
  mock.calls = 0; page = await open(ctx, N2); const before = await page.evaluate(() => window.__app.EXP.st.hist.length), r2 = await run(page), e2 = expected(N2);
  ok(before === e1.hist.length, 'second open: the earlier record is loaded from the browser');
  ok(!r2.err && core(r2.st) === core(e2) && e2.hist.length >= 100 && !!e2.verdict && e2.verdict.n === 100, 'second open: continued from where it stopped = computed in one go; ' + e2.hist.length + ' trades, judged on the first 100');
  await showTab(page); await page.waitForSelector('#v-sim table.sb');
  const v2 = await page.evaluate(() => { const el = document.querySelector('#v-sim'); return { txt: el.innerText, lis: Array.from(el.querySelectorAll('.chk-l li')).map(e => e.textContent), over: document.documentElement.scrollWidth > innerWidth, rule: !!el.querySelector('details[data-k="exp-rule"]'), btn: Array.from(el.querySelectorAll('[data-exp]')).map(b => b.textContent) }; });
  ok(new RegExp('判定：' + (e2.verdict.pass ? '過關' : '沒過關')).test(v2.txt) && v2.lis.length === 4 && /^① 每筆平均大於 0/.test(v2.lis[0]) && /一律做多/.test(v2.lis[3]) && v2.lis.every(t => /✓ 過|✗ 沒過/.test(t)), 'verdict shown with the four criteria and their marks (' + [e2.verdict.c1, e2.verdict.c2, e2.verdict.c3, e2.verdict.c4].map(x => (x ? 1 : 0)).join('') + ')');
  ok(/已判定/.test(v2.txt) && v2.rule && v2.btn.join() === '現在補算,從頭重算' && !v2.over, 'state line, rules, two buttons, nothing wider than the phone');
  await page.evaluate(() => document.querySelector('[data-simtab="exp"]').scrollIntoView()); await page.screenshot({ path: path.join(shots, 'exp2.png'), fullPage: true });
  // 再補算一次：沒有新的 K 線，什麼都不變
  const r2b = await run(page); ok(r2b.fed === 0 && core(r2b.st) === core(e2), 'updating again with no new bar changes nothing');
  // 從頭重算（按兩次）：同一份紀錄
  await page.click('[data-exp="reset"]'); ok(/再按一次/.test(await page.textContent('[data-exp="reset"]')) && (await page.evaluate(() => window.__app.EXP.st.hist.length)) === e2.hist.length, 'reset asks for a second press');
  await page.click('[data-exp="reset"]'); await page.waitForFunction(n => !window.__app.EXP.busy && window.__app.EXP.st.hist.length === n, e2.hist.length, { timeout: 40000 });
  ok(core(await page.evaluate(() => JSON.parse(JSON.stringify(window.__app.EXP.st)))) === core(e2), 'recomputed from scratch: the same record');
  // 原本的模擬戰分頁照舊
  const tabs = await page.evaluate(() => { const A = window.__app, out = []; for (const t of ['watch', 'ready', 'open', 'hist']) { A.SIM.tab = t; A.show('sim'); out.push(!!document.querySelector('#v-sim .card h2') && !document.querySelector('[data-exp]')); } return { out, names: Array.from(document.querySelectorAll('#sim-tabs .chip')).map(b => b.textContent.trim().replace(/ \d+$/, '')) }; });
  ok(tabs.out.every(Boolean) && tabs.names.join() === '觀察中,準備中,交易中,模擬交易歷史,實驗', 'the four old tabs render as before; the new one is last');
  await page.close();

  /* ---- 3. 換一台裝置（沒有任何紀錄）在同一時間打開：算出同一份 ---- */
  const ctxB = await newCtx(), pb = await open(ctxB, N2), rb = await run(pb);
  ok(!rb.err && core(rb.st) === core(e2), 'another device with no saved record computes the identical record');
  await ctxB.close();

  /* ---- 4. 示範資料：不補算 ---- */
  const ctxD = await newCtx(); mock.calls = 0; const pd = await open(ctxD, N2, '#demo'); await pd.evaluate(async () => { const A = window.__app; A.EXP.last = 0; await A.expRun(); }); await pd.waitForTimeout(1500);
  ok(mock.calls === 0 && (await pd.evaluate(() => window.__app.EXP.ok === 0 && window.__app.EXP.st.hist.length === 0)), 'demo data: the experiment does not fetch or record anything');
  await ctxD.close();

  /* ---- 5. 連不上 Binance：顯示原因、紀錄不變、下次照常 ---- */
  const ctxE = await br.newContext({ viewport: { width: 390, height: 844 }, locale: 'zh-TW', timezoneId: 'Asia/Taipei' }); let down = true;
  await ctxE.route(/^https?:/, r => (!down && /fapi\.binance\.com\/fapi\/v1\/klines/.test(r.request().url()) ? serve(r) : r.abort()));
  const pe = await open(ctxE, N1), re = await run(pe); await showTab(pe);
  ok(!!re.err && re.st.hist.length === 0 && /這次沒有補到/.test(await pe.evaluate(() => document.querySelector('#v-sim').innerText)), 'source unreachable: says so, records nothing');
  down = false; const re2 = await run(pe); ok(!re2.err && core(re2.st) === core(e1), 'source back: the next update gives the full record');
  await ctxE.close();

  ok(errs.length === 0, 'no page errors (' + errs.slice(0, 3).join(' | ') + ')');
  await br.close(); console.log(`t_v9_browser: ${pass} passed, ${fail} failed`); process.exit(fail ? 1 : 0);
})().catch(e => { console.log('CRASH', String(e && e.stack || e).split('\n').slice(0, 8).join('\n')); process.exit(2); });
