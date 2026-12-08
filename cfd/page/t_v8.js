/* 2026/12/08 版（績效卡、分數有沒有用、評級說法）的核心測試。
   用法：node t_v8.js <新版 index.html> <舊版 index.html> [要寫出的瀏覽器測試資料.json]
   載入方式和回測工具相同（cfd/bt_lib.js 的 loadPage：把網頁裡的模組原封不動載進 Node）。 */
'use strict';
const path = require('path'), fs = require('fs');
const L = require(path.join(__dirname, '..', 'bt_lib.js'));
const NEW = L.loadPage(process.argv[2]), OLD = L.loadPage(process.argv[3]), { Sim, E } = NEW;
let pass = 0, fail = 0;
const ok = (c, name) => { if (c) pass++; else { fail++; console.log('FAIL', name); } };
const near = (a, b, e) => Math.abs(a - b) <= (e || 1e-9);
const DAY = 86400e3, T0 = Date.UTC(2026, 10, 2, 1, 0, 0); // 2026/11/02 09:00 臺北

/* ---- 等級相關 ---- */
ok(near(Sim.rankCorr([1, 2, 3, 4, 5], [10, 20, 30, 40, 50]), 1), 'rankCorr monotone = 1');
ok(near(Sim.rankCorr([1, 2, 3, 4, 5], [5, 4, 3, 2, 1]), -1), 'rankCorr reversed = -1');
ok(near(Sim.rankCorr([1, 2, 3, 4, 5], [2, 1, 4, 3, 5]), 0.8), 'rankCorr hand-checked 0.8 (1 - 6*4/120)');
ok(near(Sim.rankCorr([1, 2, 3, 4, 5], [1, 2, 3, 4, 1000]), 1), 'rankCorr ignores the size of an outlier');
// 有同分：x=[1,1,2,2] 名次 [1.5,1.5,3.5,3.5]；y=[1,2,3,4] → 相關 = 2/sqrt(1*5)... 手算：dx=[-1,-1,1,1], dy=[-1.5,-.5,.5,1.5] → 4/sqrt(4*5)=0.894427
ok(near(Sim.rankCorr([1, 1, 2, 2], [1, 2, 3, 4]), 0.894427191, 1e-8), 'rankCorr with ties (average ranks)');
ok(Number.isNaN(Sim.rankCorr([1, 1, 1], [1, 2, 3])), 'rankCorr constant input -> NaN');
ok(Number.isNaN(Sim.rankCorr([1, 2], [1, 2])), 'rankCorr n<3 -> NaN');

/* ---- 平均與範圍 ---- */
{ // 五天：手算 mean=1/3、se=sqrt(5.5556*5/4)/6=0.43921
  const rows = [[1, 1], [-1, 1], [2, 2], [0, 3], [-1, 4], [1, 5]].map(([v, day]) => ({ v, day })), c = Sim.meanCI(rows);
  ok(c.n === 6 && c.days === 5 && near(c.mean, 1 / 3, 1e-12), 'meanCI mean');
  ok(near(c.se, Math.sqrt((50 / 9) * 5 / 4) / 6, 1e-12) && near(c.se, 0.43921, 1e-5), 'meanCI day-clustered se (hand-checked 0.43921)');
  ok(near(c.lo, c.mean - 1.96 * c.se) && near(c.hi, c.mean + 1.96 * c.se), 'meanCI 95% range');
  // 同一天的單一起賺賠 → 範圍要比逐筆算的寬
  const same = [1, 1, 1, 1, -1, -1, -1, -1, 1, 1, 1, 1, -1, -1, -1, -1, 1, 1, 1, 1].map((v, k) => ({ v, day: Math.floor(k / 4) }));
  const cl = Sim.meanCI(same), plain = Math.sqrt(same.reduce((t, r) => t + (r.v - cl.mean) ** 2, 0) / 19 / 20);
  ok(cl.se > plain * 1.8, 'meanCI clustered se is wider than the per-trade se when a day moves together');
  const few = Sim.meanCI([{ v: 1, day: 1 }, { v: 3, day: 1 }, { v: 2, day: 2 }]);
  ok(few.days === 2 && near(few.se, Math.sqrt(1 / 3), 1e-12), 'meanCI fewer than 5 days -> per-trade se');
  const one = Sim.meanCI([{ v: 2, day: 1 }]); ok(one.n === 1 && one.mean === 2 && Number.isNaN(one.se), 'meanCI one row: no range');
  const none = Sim.meanCI([]); ok(none.n === 0 && Number.isNaN(none.mean), 'meanCI empty');
}

/* ---- 績效卡 ---- */
const mk = (k, pnl, extra) => Object.assign({ oid: 't' + k, name: '黃金', instId: 'XAUUSD', cls: 'metal', side: 'long', type: 'market', planName: '順勢', tf: '15m', reason: pnl > 0 ? 'tp2' : 'sl', dp: 2,
  entry: 100, exit: 100 + pnl, sl: 99, tp1: 101, tp2: 102, riskUsd: 10, riskPct: 1, notional: 500, margin: 25, openedAt: T0 + k * 3600e3, closedAt: T0 + k * 3600e3 + 1800e3,
  pnl, r: pnl / 10, rNet: pnl / 10, costUsd: 0.4, score: 60, grade: 'B', prob0: 0.57, gate: 1, heldMs: 1800e3 }, extra || {});
{
  const st = { cfg: { start: 1000 }, old: null, hist: [mk(5, -10), mk(1, 10), mk(3, -5), mk(2, -5), mk(4, 20), Object.assign(mk(9, 0), { cancel: true })] }; // 故意不照時間排
  const f = Sim.perf(st);
  ok(f.n === 5 && f.wins === 2 && near(f.winRate, 0.4), 'perf counts (cancelled order left out)');
  ok(near(f.grossWin, 30) && near(f.grossLoss, 20) && near(f.pf, 1.5), 'perf profit factor 30/20');
  ok(near(f.avgWin, 15) && near(f.avgLoss, 20 / 3) && near(f.payoff, 2.25) && near(f.beWin, 1 / 3.25), 'perf payoff 2.25 -> breakeven win rate 30.8%');
  ok(near(f.maxDD, 10 / 1010) && f.maxLoss === 2 && f.maxWin === 1 && near(f.low, 1000) && near(f.pnl, 10), 'perf drawdown 10/1010, streaks, low');
  ok(f.curve.length === 6 && f.curve[0][1] === 1000 && f.curve[5][1] === 1010 && f.curve.map(p => p[1]).join() === '1000,1010,1005,1000,1020,1010', 'perf curve in closing order');
  ok(near(f.top5, 30) && near(f.top5Share, 1) && f.verdict === 'few' && f.ci.n === 5 && near(f.ci.mean, 0.2), 'perf top-5 share, verdict few, mean R');
  ok(f.base === 1000 && f.folded === 0, 'perf base');
  const st2 = { cfg: { start: 1000 }, old: { n: 3, wins: 1, pnl: -50 }, hist: st.hist.concat([Object.assign(mk(7, 40), { manual: 1, rNet: undefined, r: undefined })]) }, g = Sim.perf(st2);
  ok(g.base === 950 && g.folded === 3 && g.n === 6 && near(g.pnl, 50) && g.ci.n === 5, 'perf folded history moves the start; a manual entry counts in money, not in R');
  ok(Sim.perf({ cfg: { start: 1000 }, hist: [] }).n === 0, 'perf empty');
  const allWin = Sim.perf({ cfg: { start: 1000 }, hist: [mk(1, 5), mk(2, 5)] });
  ok(Number.isNaN(allWin.pf) && Number.isNaN(allWin.payoff) && Number.isNaN(allWin.beWin) && allWin.maxDD === 0, 'perf with no losing trade: no ratio invented');
  // 判定：每筆都 +0.5R 左右（明確為正）／−0.5R（明確為負）／一半一半（分不出來）
  const many = fn => ({ cfg: { start: 1000 }, hist: Array.from({ length: 60 }, (_, k) => mk(k * 7, fn(k))) });
  ok(Sim.perf(many(k => (k % 5 ? 6 : 2))).verdict === 'pos', 'perf verdict pos');
  ok(Sim.perf(many(k => (k % 5 ? -6 : -2))).verdict === 'neg', 'perf verdict neg');
  ok(Sim.perf(many(k => (k % 2 ? 10 : -10))).verdict === 'zero', 'perf verdict zero');
}

/* ---- 分數有沒有用 ---- */
{
  let seed = 42; const rnd = () => { seed = (seed + 0x6D2B79F5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; // mulberry32：先前用的線性同餘亂數，連續幾個數之間有關聯，不適合拿來當「沒有關係」的對照
  const rowsUp = Array.from({ length: 150 }, (_, k) => ({ score: 55 + (k % 30), prob: 0.55 + (k % 30) / 300, grade: (k % 30) >= 17 ? 'A' : 'B', gate: k % 2, mkt: k % 3 === 0, r: ((k % 30) - 15) / 10 + (rnd() - 0.5) * 0.2, day: Math.floor(k / 3) }));
  const up = Sim.rateCheck(rowsUp);
  ok(up.n === 150 && up.nScore === 150 && up.ic > 0.9 && up.verdict === 'pos' && near(up.icBand, 1.96 / Math.sqrt(147)), 'rateCheck: score that works -> pos');
  ok(up.thirds.length === 3 && up.thirds[0].n === 50 && up.thirds[2].n === 50 && up.thirds[0].mean < up.thirds[1].mean && up.thirds[1].mean < up.thirds[2].mean, 'rateCheck thirds ordered');
  ok(up.thirds[0].from === 55 && up.thirds[2].to === 84, 'rateCheck thirds score range');
  ok(up.grade.d > 1 && up.grade.lo > 0 && up.grade.a.n + up.grade.b.n === 150, 'rateCheck A minus B with range');
  ok(up.icProb > 0.9 && up.nProb === 150, 'rateCheck probability correlation');
  const rowsNo = Array.from({ length: 150 }, (_, k) => ({ score: 55 + Math.floor(rnd() * 30), grade: rnd() < 0.3 ? 'A' : 'B', gate: rnd() < 0.5 ? 1 : 0, mkt: rnd() < 0.5, r: rnd() < 0.4 ? 1.5 : -1, day: Math.floor(k / 3) }));
  const no = Sim.rateCheck(rowsNo);
  ok(Math.abs(no.ic) < no.icBand && no.verdict === 'none', 'rateCheck: random score -> none (ic ' + no.ic.toFixed(3) + ')');
  ok(no.gate.lo < 0 && no.gate.hi > 0, 'rateCheck: random gate difference straddles 0');
  const dn = Sim.rateCheck(rowsUp.map(x => Object.assign({}, x, { r: -x.r }))); ok(dn.verdict === 'neg' && dn.ic < -0.9, 'rateCheck neg');
  const few = Sim.rateCheck(rowsUp.slice(0, 99)); ok(few.verdict === 'few' && few.ic > 0.9, 'rateCheck under 100 rows: no verdict');
  const tiny = Sim.rateCheck(rowsUp.slice(0, 5)); ok(tiny.verdict === 'few' && !tiny.thirds && tiny.nScore === 5, 'rateCheck tiny');
  const e = Sim.rateCheck([]); ok(e.n === 0 && e.verdict === 'few' && Number.isNaN(e.gate.d), 'rateCheck empty');
  const mix = Sim.rateCheck([{ r: 1 }, { score: 60, r: NaN }, null, { score: 60, r: 1, day: 1 }]); ok(mix.n === 2 && mix.nScore === 1, 'rateCheck ignores rows without a result or a score');
  // 用獨立的寫法重算一次等級相關
  const rk = xs => xs.map(v => xs.filter(u => u < v).length + (xs.filter(u => u === v).length + 1) / 2), A = rk(rowsNo.map(x => x.score)), B = rk(rowsNo.map(x => x.r)), mA = A.reduce((s, v) => s + v, 0) / 150, mB = B.reduce((s, v) => s + v, 0) / 150;
  const indep = A.reduce((s, v, i) => s + (v - mA) * (B[i] - mB), 0) / Math.sqrt(A.reduce((s, v) => s + (v - mA) ** 2, 0) * B.reduce((s, v) => s + (v - mB) ** 2, 0));
  ok(near(no.ic, indep, 1e-12), 'rateCheck ic equals an independent recomputation');
}

/* ---- 沒有動到的部分：新舊版逐項相同 ---- */
{
  ok(E.GRADE.A === '可進場' && E.GRADE.B === '可進場' && E.GRADE.C === OLD.E.GRADE.C && E.GRADE.D === OLD.E.GRADE.D, 'grade labels: A and B read the same, C and D unchanged');
  const src = k => String(k), same = (a, b, name) => { for (const k of Object.keys(b)) if (typeof b[k] === 'function' && src(a[k]) !== src(b[k])) return ok(false, name + '.' + k + ' changed'); ok(true, name); };
  same(NEW.E, OLD.E, 'Engine functions identical'); same(NEW.Track, OLD.Track, 'Track functions identical'); same(NEW.Mkt, OLD.Mkt, 'Mkt functions identical'); same(NEW.BT, OLD.BT, 'BT functions identical');
  same(NEW.Sim, OLD.Sim, 'Sim: every old function identical');
  ok(Object.keys(NEW.Sim).filter(k => !(k in OLD.Sim)).sort().join() === 'meanCI,perf,rankCorr,rateCheck', 'Sim: only the four new functions were added');
  ok(JSON.stringify(NEW.DEF) === JSON.stringify(OLD.DEF), 'default settings unchanged');
  // 同一個帳戶，新舊版的 Sim.stats 一樣；用頁面自己的合併功能把 160 筆假交易放進帳戶（也是瀏覽器測試要用的資料）
  let seed = 777; const rnd = () => { seed = (seed + 0x6D2B79F5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  const CL = ['metal', 'fx', 'crypto', 'stock', 'index'], trades = [];
  for (let k = 0; k < 160; k++) {
    const win = rnd() < 0.38, risk = 8 + rnd() * 4, r = win ? 0.6 + rnd() * 2.2 : -(0.3 + rnd() * 0.8), pnl = Math.round(r * risk * 100) / 100, score = 55 + Math.floor(rnd() * 32), side = rnd() < 0.55 ? 'short' : 'long';
    trades.push(mk(k * 5 + Math.floor(rnd() * 3), pnl, { oid: 'x' + k, name: ['黃金', '歐元／美元', '比特幣', '輝達', '標普 500'][k % 5], instId: 'I' + (k % 5), cls: CL[k % 5], side, type: rnd() < 0.6 ? 'market' : 'limit', riskUsd: risk, r: r + 0.08, rNet: r,
      score, grade: score >= 72 ? 'A' : 'B', prob0: 0.55 + rnd() * 0.1, gate: rnd() < 0.4 ? 1 : 0, reason: win ? (rnd() < 0.5 ? 'tp2' : 'time') : 'sl', mfe: Math.max(0, r) + rnd(), mae: -rnd(), eqAtOpen: 1000, balAfter: 1000 }));
  }
  const now = T0 + 40 * DAY, a = NEW.Sim.init({}, now), b = OLD.Sim.init({}, now);
  const ra = NEW.Sim.merge(a, trades.map(x => Object.assign({}, x)), now), rb = OLD.Sim.merge(b, trades.map(x => Object.assign({}, x)), now);
  ok(ra.added === 160 && rb.added === 160 && ra.bad === 0, 'merge accepted the 160 synthetic trades');
  const sa = NEW.Sim.stats(a), sb = OLD.Sim.stats(b); ok(JSON.stringify(sa) === JSON.stringify(sb), 'Sim.stats identical in both versions');
  const f = NEW.Sim.perf(a);
  ok(f.n === sa.n && f.wins === sa.wins && near(f.pnl, sa.pnl, 1e-6) && near(a.balance, a.cfg.start + f.pnl, 1e-6), 'perf agrees with Sim.stats and with the balance');
  ok(near(f.ci.mean, sa.avgR, 1e-9), 'perf mean R equals Sim.stats avgR');
  // 獨立重算回落與連賠
  const seq = a.hist.filter(p => !p.cancel).slice().sort((x, y) => x.closedAt - y.closedAt); let eq = 1000, pk = 1000, dd = 0, ls = 0, ml = 0;
  for (const p of seq) { eq += p.pnl; pk = Math.max(pk, eq); dd = Math.max(dd, (pk - eq) / pk); ls = p.pnl > 0 ? 0 : ls + 1; ml = Math.max(ml, ls); }
  ok(near(f.maxDD, dd, 1e-12) && f.maxLoss === ml, 'perf drawdown and losing streak equal an independent recomputation');
  const c = NEW.Sim.rateCheck(a.hist.filter(p => !p.cancel && !p.manual).map(p => ({ score: p.score, prob: p.prob0, grade: p.grade, gate: p.gate, mkt: p.type === 'market', r: p.rNet, day: Math.floor((p.openedAt + 8 * 3600e3) / DAY) })));
  ok(c.nScore === 160 && c.verdict === 'none' && c.thirds.reduce((s, g) => s + g.n, 0) === 160, 'rateCheck on the account: random score -> none');
  if (process.argv[4]) {
    const paper = trades.slice(0, 40).map((x, k) => ({ id: 'pp' + k, instId: x.instId, name: x.name, dp: 2, cls: x.cls, side: x.side, type: x.type, planName: '順勢', tf: '15m', entry: 100, sl: 99, slNow: 99, tp1: 101, tp2: 102, risk: 1, created: x.openedAt, lastCheck: x.closedAt,
      status: 'closed', openedAt: x.openedAt, closedAt: x.closedAt, reason: x.reason, r: x.r, flags: {}, basis: 'src', wk: 0, grade: x.grade, score: x.score, prob0: x.prob0, rank: k % 3 + 1, from: 'paper', gate: x.gate }));
    fs.writeFileSync(process.argv[4], JSON.stringify({ sim: a, paper, expect: { n: f.n, pf: f.pf, maxDD: f.maxDD, maxLoss: f.maxLoss, beWin: f.beWin, ic: c.ic, verdict: c.verdict, perfVerdict: f.verdict } }));
  }
}
console.log(`t_v8: ${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
