/* 實驗帳戶「金屬突破」的核心測試。
   用法：node t_v9.js <新版 index.html> <舊版 index.html> <ref.json（ref_t1.py 用 12/7 的 Python 回測引擎產生）>
   重點：網頁裡的規則（Exp）和 Python 回測逐筆相同；中斷續算、暖機、餘額、判定、提前停止都對；其他模組一個字都沒動。 */
'use strict';
const load = require('./load.js'), NEW = load(process.argv[2]), OLD = load(process.argv[3]), ref = require(require('path').resolve(process.argv[4])), { Exp, Mkt } = NEW;
let pass = 0, fail = 0; const ok = (c, name) => { if (c) pass++; else { fail++; console.log('FAIL', name); } };
const near = (a, b, e) => Math.abs(a - b) <= (e || 1e-9), IDS = ['XAUUSD', 'XAGUSD'], H = 3600e3;
const RAW = {}, PY = {}; for (const id of IDS) { RAW[id] = ref[id].raw.map(r => ({ t: r[0] * 1000, o: r[1], h: r[2], l: r[3], c: r[4] })); PY[id] = ref[id].trades.filter(q => q.why !== 'end'); }
const END = Math.max(...IDS.map(id => RAW[id][RAW[id].length - 1].t)) + 2 * H;
const sameTrade = (a, b) => a.t === b.t * 1000 && a.tOut === b.tOut * 1000 && a.d === b.d && near(a.ep, b.ep) && near(a.sp, b.sp) && near(a.xp, b.xp) && near(a.rNet, b.R) && near(a.r, b.Rg) && a.bars === b.bars && a.nights === b.nights && a.why === b.why;

/* ---- 預設的規則（寫死的數字） ---- */
{
  const C = Exp.CFG;
  ok(Object.isFrozen(C) && C.t0 === Date.UTC(2026, 11, 8, 16) && C.warm === C.t0 - 21 * 86400e3, 'config: records from 2026-12-09 00:00 Taipei, 21 days of warm-up, frozen');
  ok(C.inst.join() === 'XAUUSD,XAGUSD' && C.entryN === 20 && C.exitN === 10 && C.atrN === 20 && C.stopN === 2 && C.maxBars === 72 && C.minBars === 23, 'config: 20/10 channels, 2N stop, 72 bars');
  ok(C.start === 1000 && C.riskPct === 1 && C.cost === 0.00012 && C.fundLong === 0.00015 && C.fundShort === 0 && C.target === 100 && C.ddStop === 0.2 && C.baseStep === 4, 'config: 1% risk, costs of the backtest, 100 trades, 20% stop');
  const st = Exp.init(5); ok(Exp.valid(st) && st.balance === 1000 && st.status === 'run' && !st.hist.length && Exp.valid(JSON.parse(JSON.stringify(st))), 'init: valid, survives JSON');
  ok(!Exp.valid(null) && !Exp.valid({}) && !Exp.valid(Object.assign({}, st, { id: 'other' })) && !Exp.valid(Object.assign({}, st, { ins: { XAUUSD: st.ins.XAUUSD } })), 'valid: rejects garbage and other experiments');
}

/* ---- 和 Python 回測逐筆相同（每個商品單獨、從第一根就記錄） ---- */
for (const id of IDS) {
  const X = Exp.withCfg({ t0: 0, warm: 0, inst: [id], ddStop: 9 }), st = X.init(0), out = X.feed(st, { [id]: RAW[id] }, END), py = PY[id];
  ok(st.ins[id].n === ref[id].n_kept && out.fed === ref[id].n_kept, id + ': bars kept after dropping IG-closed hours = Python (' + st.ins[id].n + ')');
  ok(st.hist.length === py.length && st.hist.every((a, i) => sameTrade(a, py[i])), id + ': ' + py.length + ' trades identical to the Python backtest (times, prices, R, nights, exit reason)');
  ok(near(st.ins[id].atr, ref[id].N_at[String(ref[id].n_kept - 1)], 1e-12), id + ': final ATR equals Python');
  const X2 = Exp.withCfg({ t0: 0, warm: 0, inst: [id] }), kept = X2.clean(RAW[id], END);
  for (const k of [19, 100, 1000]) { const s2 = X2.init(0); X2.feed(s2, { [id]: kept.slice(0, k + 1) }, END); ok(near(s2.ins[id].atr, ref[id].N_at[String(k)], 1e-12), id + ': ATR after ' + (k + 1) + ' bars equals Python'); }
  // 中斷續算：亂切成很多段、每段之間把帳戶存成文字再讀回來，結果一樣
  let seed = 7 + id.length; const rnd = () => { seed = (seed + 0x6D2B79F5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  let s3 = X.init(0), i = 0, chunks = 0; while (i < RAW[id].length) { const j = Math.min(RAW[id].length, i + 1 + Math.floor(rnd() * 400)); X.feed(s3, { [id]: RAW[id].slice(Math.max(0, i - 30), j) }, RAW[id][j - 1].t + H); s3 = JSON.parse(JSON.stringify(s3)); i = j; chunks++; }
  X.feed(s3, { [id]: RAW[id].slice(-50) }, END);
  ok(chunks > 20 && JSON.stringify(s3.hist) === JSON.stringify(st.hist) && JSON.stringify(s3.ins) === JSON.stringify(st.ins) && near(s3.balance, st.balance, 1e-9), id + ': fed in ' + chunks + ' pieces with save/load in between = one pass');
  ok(X.feed(s3, { [id]: RAW[id] }, END).fed === 0, id + ': bars already processed are ignored');
  // 對照組：和 Python 同一個視窗、同一個格點
  const b = X.baseline(kept, ref[id].base.fromT * 1000, ref[id].base.toT * 1000);
  ok(b.long.n === ref[id].base.long[0] && b.short.n === ref[id].base.short[0] && near(b.long.mean, ref[id].base.long[1], 1e-12) && near(b.short.mean, ref[id].base.short[1], 1e-12), id + ': always-long / always-short baseline equals Python (' + b.long.n + ' each)');
  // 畫面用的突破價位＝最近 20 根的最高與最低
  const v = X.view(s3, id), last20 = kept.slice(-20);
  if (!v.pos) ok(v.ready && v.up === Math.max(...last20.map(x => x.h)) && v.dn === Math.min(...last20.map(x => x.l)), id + ': breakout levels shown = the last 20 highs / lows'); else ok(v.pos.d === 1 || v.pos.d === -1, id + ': an open position is shown');
}

/* ---- 兩個商品同一個帳戶：暖機期間不記錄、餘額照時間先後 ---- */
const T0 = RAW.XAUUSD[2000].t, XC = Exp.withCfg({ warm: 0, t0: T0, ddStop: 9 }), acc = XC.init(0);
{
  XC.feed(acc, RAW, END);
  for (const id of IDS) { const mine = acc.hist.filter(x => x.inst === id), py = PY[id].filter(q => q.t * 1000 >= T0); ok(mine.length === py.length && mine.every((a, i) => sameTrade(a, py[i])), id + ' in the shared account: only trades entered after the start are recorded, and they equal Python (' + py.length + ')'); }
  ok(acc.hist.every((x, i) => i === 0 || x.tOut >= acc.hist[i - 1].tOut - H) && acc.hist.every(x => x.kind === 'real' && x.t >= T0), 'shared account: records in closing order, none from the warm-up');
  // 獨立重算每一筆進場當時的餘額：比它早結束（同一小時則黃金先）的交易都算進去
  const barOf = t => Math.floor(t / H) * H, ord = id => IDS.indexOf(id); let bad = 0;
  for (const x of acc.hist) { let bal = 1000; for (const y of acc.hist) if (y !== x && (barOf(y.tOut) < x.t || (barOf(y.tOut) === x.t && ord(y.inst) < ord(x.inst)))) bal += y.pnl; if (!near(x.riskUsd, bal * 0.01, 1e-9) || !near(x.pnl, x.rNet * x.riskUsd, 1e-12)) bad++; }
  ok(bad === 0, 'shared account: every trade risks 1% of the balance at its entry, pnl = R x risk');
  ok(near(acc.balance, 1000 + acc.hist.reduce((t, x) => t + x.pnl, 0), 1e-9) && near(acc.hist[acc.hist.length - 1].bal, acc.balance, 1e-9), 'shared account: balance = start + every pnl');
  let eq = 1000, pk = 1000, dd = 0; for (const x of acc.hist) { eq += x.pnl; pk = Math.max(pk, eq); dd = Math.max(dd, (pk - eq) / pk); } ok(near(acc.maxDd, dd, 1e-12) && near(acc.peak, pk, 1e-9), 'shared account: drawdown and peak equal an independent recomputation');
  // 統計
  const s = XC.stats(acc), rs = acc.hist.map(x => x.rNet), mean = rs.reduce((t, v) => t + v, 0) / rs.length, k = Math.max(3, Math.ceil(rs.length * 0.05)), cut = rs.slice().sort((a, b) => b - a).slice(k);
  ok(s.n === rs.length && near(s.mean, mean, 1e-12) && near(s.exTop, cut.reduce((t, v) => t + v, 0) / cut.length, 1e-12) && s.wins === acc.hist.filter(x => x.pnl > 0).length, 'stats: mean, mean without the top 5%, wins');
  ok(IDS.every(id => s.byInst[id].n === acc.hist.filter(x => x.inst === id).length) && near(s.byInst.XAUUSD.mean * s.byInst.XAUUSD.n + s.byInst.XAGUSD.mean * s.byInst.XAGUSD.n, s.sumR, 1e-9) && near(s.ci.mean, mean, 1e-12) && s.ci.lo < mean && s.ci.hi > mean, 'stats: per instrument, range');
  ok(Number.isNaN(XC.exTop([1, 2, 3])) && near(XC.exTop([5, 4, 3, 2]), 2) && XC.stats(XC.init(0)).n === 0, 'stats: too few trades -> no top-cut answer; empty account');
}

/* ---- 判定：滿 100 筆，用前 100 筆與同期間的對照組 ---- */
{
  ok(acc.hist.length > 100 && acc.judgeT === acc.hist[99].tOut, 'judge: the 100th trade sets the judging time');
  const bars = {}; for (const id of IDS) bars[id] = XC.clean(RAW[id], END);
  ok(XC.judge(JSON.parse(JSON.stringify(acc)), { XAUUSD: bars.XAUUSD }) === null && XC.judge(JSON.parse(JSON.stringify(acc)), { XAUUSD: bars.XAUUSD, XAGUSD: bars.XAGUSD.filter(b => b.t < acc.judgeT - 5 * H) }) === null, 'judge: waits when the bars do not reach the 100th trade');
  const V = XC.judge(acc, bars), s = XC.stats(acc, 100), bl = IDS.map(id => XC.baseline(bars[id], T0, acc.judgeT)), L = bl.reduce((t, b) => t + b.long.sum, 0) / bl.reduce((t, b) => t + b.long.n, 0), S = bl.reduce((t, b) => t + b.short.sum, 0) / bl.reduce((t, b) => t + b.short.n, 0);
  ok(V && V.n === 100 && !V.early && near(V.mean, s.mean) && near(V.exTop, s.exTop) && near(V.base.long.mean, L, 1e-12) && near(V.base.short.mean, S, 1e-12), 'judge: uses the first 100 trades and the pooled baseline');
  ok(V.c1 === (s.mean > 0) && V.c2 === (s.exTop >= 0) && V.c3 === IDS.every(id => s.byInst[id].mean > 0) && V.c4 === (s.mean > Math.max(L, S)) && V.pass === (V.c1 && V.c2 && V.c3 && V.c4), 'judge: four criteria, all needed (' + [V.c1, V.c2, V.c3, V.c4].map(x => (x ? 1 : 0)).join('') + ')');
  ok(XC.judge(acc, {}) === V && acc.verdict === V, 'judge: decided once, kept');
  // 每一項單獨不過就不算過關（用造出來的統計，不動真的紀錄）
  const fake = (rsA, rsB) => { const st = XC.init(0); let n = 0; const add = (id, r) => { st.hist.push({ id: 'f' + (++n), inst: id, kind: 'real', d: 1, t: T0 + n * H, tOut: T0 + n * H + 1, rNet: r, r, pnl: r * 10, riskUsd: 10, bal: 0 }); }; rsA.forEach(r => add('XAUUSD', r)); rsB.forEach(r => add('XAGUSD', r)); st.judgeT = acc.judgeT; return XC.judge(st, bars); };
  const up = n => Array.from({ length: n }, () => 0.5), v1 = fake(up(50), up(50)); ok(v1.c1 && v1.c2 && v1.c3 && v1.c4 === (0.5 > Math.max(L, S)), 'judge: steady +0.5R passes ①②③');
  const v2 = fake(up(50), Array.from({ length: 50 }, () => -0.1)); ok(v2.c1 && !v2.c3 && !v2.pass, 'judge: one instrument negative -> not passed');
  const v3 = fake(Array.from({ length: 50 }, (_, i) => (i < 2 ? 25 : -0.2)), Array.from({ length: 50 }, (_, i) => (i < 2 ? 25 : -0.2))); ok(v3.c1 && !v3.c2 && !v3.pass, 'judge: profit from four trades only -> fails the top-5% test'); // 拿掉最賺的 5 筆後剩下的都是 −0.2R
  const v4 = fake(up(50).map(() => -0.3), up(50).map(() => -0.3)); ok(!v4.c1 && !v4.pass, 'judge: negative mean -> not passed');
}

/* ---- 提前停止 ---- */
{
  const XS = Exp.withCfg({ warm: 0, t0: T0, ddStop: 0.02 }), st = XS.init(0); XS.feed(st, RAW, END);
  const at = st.hist.length;
  ok(st.status === 'stopped' && st.maxDd > 0.02 && st.stopT === st.hist[at - 1].tOut && at < acc.hist.length, 'early stop: a drawdown beyond the limit stops the account (' + at + ' trades)');
  ok(st.hist.every((x, i) => sameTrade(x, [].concat(PY.XAUUSD, PY.XAGUSD).find(q => q.t * 1000 === x.t && near(q.ep, x.ep)))) && st.ins.XAUUSD.n === acc.ins.XAUUSD.n, 'early stop: what was recorded is unchanged, bars keep being followed, nothing new is recorded');
  const V = XS.judge(st, {}); ok(V && V.early && !V.pass && V.n === at, 'early stop: judged as not passed');
  const XN = Exp.withCfg({ warm: 0, t0: T0, ddStop: 0.02, target: 3 }), s2 = XN.init(0); XN.feed(s2, RAW, END); ok(s2.judgeT > 0, 'a drawdown after the judging point does not turn into an early stop');
}

/* ---- K 線的整理與缺口 ---- */
{
  const X = Exp.withCfg({ warm: RAW.XAUUSD[100].t, t0: 0, inst: ['XAUUSD'] }), raw = RAW.XAUUSD, now = raw[500].t + 1800e3; // 第 500 根還沒收完
  const messy = raw.slice(0, 501).concat(raw.slice(200, 260), [null, { t: 'x' }, { t: raw[300].t + 1, o: 1, h: NaN, l: 1, c: 1 }, { t: raw[301].t + 7, o: 5, h: 4, l: 6, c: 5 }]).reverse(), c = X.clean(messy, now);
  ok(c.every((b, i) => i === 0 || b.t > c[i - 1].t) && c[0].t >= raw[100].t && c[c.length - 1].t === raw[499].t && c.every(b => !Mkt.closedAt('metal', b.t)), 'clean: sorted, no duplicates, nothing before the warm-up start, the unfinished bar and IG-closed hours dropped');
  ok(c.length === raw.slice(100, 500).filter(b => !Mkt.closedAt('metal', b.t)).length, 'clean: garbage rows dropped, nothing else');
  const sat = raw.find(b => new Date(b.t).getUTCDay() === 6); ok(sat && X.closed(sat.t) && !c.some(b => b.t === sat.t), 'clean: a Saturday bar of the 24/7 contract is not used');
  const kept = Exp.withCfg({ warm: 0, t0: 0, inst: ['XAUUSD'] }).clean(raw, END), XG = Exp.withCfg({ warm: 0, t0: 0, inst: ['XAUUSD'] });
  let st = XG.init(0); XG.feed(st, { XAUUSD: kept.slice(0, 800) }, END); const g = XG.feed(st, { XAUUSD: kept.slice(850) }, END); ok(g.gap && st.gaps === 1, 'gap: missing bars between two updates are noticed');
  const wk = kept.findIndex((b, i) => i > 300 && b.t - kept[i - 1].t > 40 * H); st = XG.init(0); XG.feed(st, { XAUUSD: kept.slice(0, wk) }, END); const g2 = XG.feed(st, { XAUUSD: kept.slice(wk) }, END); ok(wk > 0 && !g2.gap && !st.gaps, 'gap: a weekend is not a gap');
  ok(near(XG.fundIdx(Date.UTC(2026, 0, 6, 22, 0)) - XG.fundIdx(Date.UTC(2026, 0, 6, 21, 59)), 1) && XG.fundIdx(Date.UTC(2026, 6, 7, 21, 0)) - XG.fundIdx(Date.UTC(2026, 6, 7, 20, 59)) === 1, 'funding night changes at 17:00 New York, winter and summer');
}

/* ---- 其他模組沒有動 ---- */
{
  const same = (a, b, name) => { for (const k of Object.keys(b)) if (typeof b[k] === 'function' && String(a[k]) !== String(b[k])) return ok(false, name + '.' + k + ' changed'); ok(Object.keys(a).length === Object.keys(b).length, name + ': every function identical, nothing added'); };
  same(NEW.E, OLD.E, 'Engine'); same(NEW.Track, OLD.Track, 'Track'); same(NEW.Sim, OLD.Sim, 'Sim'); same(NEW.Mkt, OLD.Mkt, 'Mkt'); same(NEW.BT, OLD.BT, 'BT'); same(NEW.Data, OLD.Data, 'Data');
  ok(!OLD.Exp && !!NEW.Exp, 'Exp is the only new module');
}
console.log(`t_v9: ${pass} passed, ${fail} failed`); process.exit(fail ? 1 : 0);
