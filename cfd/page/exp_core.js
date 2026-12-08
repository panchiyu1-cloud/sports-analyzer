/* ================= 實驗帳戶：金屬突破 =================
   2026/12/08 和使用者講定的規則（海龜一號的 1 小時版），寫死在這裡：不讀設定、不看這一頁的評級／機率／門檻／新聞。
   目的：12/7 的回測裡「黃金、白銀的順勢突破」是唯一前後兩段都賺的線索，但只有一年、兩個連動的商品，
   所以用事先講死的規則，在之後（還沒看過）的行情上驗一次。規則中途不改；改了就不算數。
   只用「已經收完的 1 小時 K 線」一根一根往前推，所以不必一直開著網頁：打開時把中間的 K 線補算回來，結果完全一樣；
   清掉瀏覽器資料也可以從頭重算出同一份紀錄。這一段是純計算（不連網路、不碰畫面），K 線由介面那一段抓來交給 Exp.feed。 */
(function (root) {
'use strict';
const isNum = v => typeof v === 'number' && isFinite(v);
const DEFAULT = {
  id: 'metal-breakout-1',
  t0: Date.UTC(2026, 11, 8, 16),   // 2026/12/09 00:00（臺北）：這一刻以後進場的訊號才記錄
  warm: Date.UTC(2026, 10, 17, 16), // 往前 21 天的 K 線只用來暖機（波幅、通道、上一次突破是賺是賠），不記錄
  inst: ['XAUUSD', 'XAGUSD'], cls: 'metal', tfMs: 3600e3,
  entryN: 20,    // 突破前 20 根的最高（最低）點進場
  exitN: 10,     // 反向突破前 10 根的最低（最高）點出場
  atrN: 20,      // N＝20 根的平均真實波幅（Wilder 平滑）
  stopN: 2,      // 停損＝進場價往反方向 2N
  maxBars: 72,   // 最多抱 72 根（3 天）
  minBars: 23,   // 前 23 根只暖機、不進場（和回測程式相同）
  start: 1000, riskPct: 1,                      // 假想資金 1,000 美元；每筆最多賠當時餘額的 1%
  cost: 0.00012, fundLong: 0.00015, fundShort: 0, // 來回成本 0.012%；做多每過一晚（紐約 17:00）0.015%。和回測同一組數字
  target: 100,   // 滿 100 筆判定一次
  ddStop: 0.20,  // 餘額從高點回落超過 20%：提前停止，算沒過關
  topFrac: 0.05, topMin: 3, // 標準 ②：拿掉最賺的 5%（至少 3 筆）
  baseStep: 4,   // 標準 ④ 的對照組：每 4 根進場一次，一律做多、一律做空各算一次，出場規則相同
};

function build(CFG) {
  const X = { CFG };
  const closed = t => root.Mkt.closedAt(CFG.cls, t);
  /* 每過一次紐約 17:00 加 1：兩個時間相減就是過了幾晚（隔夜費用） */
  const fundIdx = t => Math.floor((t + root.Mkt.nyOffset(t) * 60e3 - 17 * 3600e3) / 86400e3);
  const hi = (w, n) => { let m = -Infinity; for (let i = w.length - n; i < w.length; i++) if (w[i].h > m) m = w[i].h; return m; };
  const lo = (w, n) => { let m = Infinity; for (let i = w.length - n; i < w.length; i++) if (w[i].l < m) m = w[i].l; return m; };
  const netR = (d, ep, xp, dist, tIn, tOut) => { const nights = Math.max(0, fundIdx(tOut) - fundIdx(tIn)); return { nights, r: d * (xp - ep) / dist, rNet: (d * (xp - ep) - CFG.cost * ep - nights * (d === 1 ? CFG.fundLong : CFG.fundShort) * ep) / dist }; };
  X.closed = closed; X.fundIdx = fundIdx;

  X.init = function (now) {
    const ins = {}; for (const id of CFG.inst) ins[id] = { n: 0, firstT: 0, lastT: 0, atr: null, trSum: 0, w: [], pos: null, lastWin: false };
    return { v: 1, id: CFG.id, created: now || 0, start: CFG.start, balance: CFG.start, peak: CFG.start, maxDd: 0, status: 'run', stopT: 0, ins, hist: [], seq: 0, judgeT: 0, verdict: null, gaps: 0, lastRun: 0 };
  };
  X.valid = s => !!s && s.v === 1 && s.id === CFG.id && isNum(s.balance) && isNum(s.peak) && Array.isArray(s.hist) && !!s.ins &&
    CFG.inst.every(id => s.ins[id] && Array.isArray(s.ins[id].w) && isNum(s.ins[id].n) && isNum(s.ins[id].lastT));

  /* 一筆結束。種類 kind：real＝記錄；pre＝開始記錄以前（暖機）；skip＝上一次突破是賺的，照規則這次不做；off＝帳戶已提前停止。
     不記錄的三種仍然要走完，因為「上一次突破是賺是賠」會決定下一次做不做。 */
  function finish(st, s, id, p, xp, why, tOut) {
    const q = netR(p.d, p.ep, xp, Math.abs(p.ep - p.sp0), p.t, tOut);
    s.lastWin = p.d * (xp - p.ep) > 0; s.pos = null;
    if (p.kind !== 'real') return { inst: id, kind: p.kind, d: p.d, t: p.t, tOut, r: q.r };
    const pnl = q.rNet * p.riskUsd; st.balance += pnl; if (st.balance > st.peak) st.peak = st.balance;
    const dd = st.peak > 0 ? (st.peak - st.balance) / st.peak : 0; if (dd > st.maxDd) st.maxDd = dd;
    const tr = { id: 'x' + (++st.seq), inst: id, kind: 'real', d: p.d, t: p.t, tOut, ep: p.ep, sp: p.sp0, xp, why, bars: p.bars, nights: q.nights, r: q.r, rNet: q.rNet, riskUsd: p.riskUsd, pnl, bal: st.balance };
    st.hist.push(tr);
    if (!st.judgeT && st.hist.length >= CFG.target) st.judgeT = tOut;
    if (st.status === 'run' && !st.judgeT && dd > CFG.ddStop) { st.status = 'stopped'; st.stopT = tOut; }
    return tr;
  }
  /* 這一根 K 線適用的出場價：原始停損，和「前 10 根的最低（最高）點」取比較近的那個 */
  function stopFor(p, w) {
    let stop = p.sp0, why = 'stop';
    if (w.length >= CFG.exitN) { const ch = p.d === 1 ? lo(w, CFG.exitN) : hi(w, CFG.exitN); if ((p.d === 1 && ch > stop) || (p.d === -1 && ch < stop)) { stop = ch; why = 'chan'; } }
    return { stop, why };
  }
  /* 推進一根已收完的 K 線。w＝這一根以前的最近 20 根（判斷只用以前的 K 線，沒有偷看） */
  function step(st, id, b) {
    const s = st.ins[id]; if (b.t <= s.lastT) return null;
    const w = s.w, k = s.n, pc = w.length ? w[w.length - 1].c : b.c, tr = Math.max(b.h, pc) - Math.min(b.l, pc), N = s.atr, tEnd = b.t + CFG.tfMs - 1000;
    let ev = null;
    if (s.pos) {
      const p = s.pos, x = stopFor(p, w); p.bars++;
      let xp = null, why = x.why, tOut = b.t;
      if (p.d === 1) { if (b.o <= x.stop) xp = b.o; else if (b.l <= x.stop) xp = x.stop; } // 開盤就越過：用開盤價；否則用停損價
      else { if (b.o >= x.stop) xp = b.o; else if (b.h >= x.stop) xp = x.stop; }
      if (xp == null && p.bars >= CFG.maxBars) { xp = b.c; why = 'time'; tOut = tEnd; }
      if (xp != null) ev = finish(st, s, id, p, xp, why, tOut); else p.stop = x.stop;
    } else if (k >= CFG.minBars && isNum(N) && N > 0 && w.length >= CFG.entryN) {
      const LL = hi(w, CFG.entryN), LS = lo(w, CFG.entryN), up = b.h > LL, dn = b.l < LS;
      if (up !== dn) { // 同一根兩邊都碰到：不做
        const d = up ? 1 : -1, ep = up ? Math.max(b.o, LL) : Math.min(b.o, LS), sp0 = ep - d * CFG.stopN * N;
        const kind = b.t < CFG.t0 ? 'pre' : st.status !== 'run' ? 'off' : s.lastWin ? 'skip' : 'real';
        const p = { d, t: b.t, ep, sp0, stop: sp0, n: N, bars: 1, kind, riskUsd: kind === 'real' ? st.balance * CFG.riskPct / 100 : 0 };
        s.pos = p;
        const x = stopFor(p, w); // 進場那一根：K 線裡面的先後看不到，只有收盤越過停損才算當根出場
        if ((d === 1 && b.c <= x.stop) || (d === -1 && b.c >= x.stop)) ev = finish(st, s, id, p, x.stop, x.why, tEnd); else p.stop = x.stop;
      }
    }
    if (k < CFG.atrN - 1) s.trSum += tr; else if (k === CFG.atrN - 1) s.atr = (s.trSum + tr) / CFG.atrN; else s.atr = (s.atr * (CFG.atrN - 1) + tr) / CFG.atrN;
    w.push({ t: b.t, o: b.o, h: b.h, l: b.l, c: b.c }); if (w.length > CFG.entryN) w.shift();
    s.n = k + 1; s.lastT = b.t; if (!s.firstT) s.firstT = b.t;
    return ev;
  }
  /* 交易所給的 K 線 → 規則用的 K 線：數字齊全、暖機起點以後、已經收完、IG 有交易的時段，依時間排好、不重複 */
  X.clean = function (raw, now) {
    const out = []; let last = -1;
    for (const b of (raw || []).filter(b => b && isNum(b.t) && isNum(b.o) && isNum(b.h) && isNum(b.l) && isNum(b.c) && b.h >= b.l).sort((a, b) => a.t - b.t)) {
      if (b.t === last || b.t < CFG.warm || b.t + CFG.tfMs > now || closed(b.t)) continue;
      out.push(b); last = b.t;
    }
    return out;
  };
  /* 把新的 K 線餵進帳戶。兩個商品照時間先後合在一起推（同一個小時先黃金、後白銀），所以「當時的餘額」每台裝置算出來都一樣。
     回傳這次處理了幾根、結束了哪些交易、中間有沒有缺 K 線。 */
  X.feed = function (st, rawById, now) {
    const q = [], out = { fed: 0, trades: [], gap: false };
    CFG.inst.forEach((id, ord) => {
      const s = st.ins[id], raw = (rawById && rawById[id]) || [], arr = X.clean(raw, now).filter(b => b.t > s.lastT);
      if (s.lastT && arr.length) { // 上次算到的那一根和這次最早的一根之間，如果有 IG 在交易的小時，就是缺了 K 線
        for (let t = s.lastT + CFG.tfMs, g = 0; t < arr[0].t && g < 400; t += CFG.tfMs, g++) if (!closed(t)) { out.gap = true; break; }
      }
      for (const b of arr) q.push([b.t, ord, id, b]);
    });
    q.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    for (const x of q) { const ev = step(st, x[2], x[3]); out.fed++; if (ev) out.trades.push(ev); }
    if (out.gap) st.gaps = (st.gaps || 0) + 1;
    st.lastRun = now; return out;
  };

  const meanOf = a => (a.length ? a.reduce((t, v) => t + v, 0) / a.length : NaN);
  /* 拿掉最賺的 5%（至少 3 筆）之後的平均；筆數不夠拿就沒有答案 */
  X.exTop = function (rs) { const r = rs.slice().sort((a, b) => b - a), k = Math.max(CFG.topMin, Math.ceil(r.length * CFG.topFrac)); return r.length > k ? meanOf(r.slice(k)) : NaN; };
  X.stats = function (st, upTo) {
    const h = upTo ? st.hist.slice(0, upTo) : st.hist, n = h.length, o = { n, target: CFG.target, byInst: {} };
    for (const id of CFG.inst) { const a = h.filter(x => x.inst === id).map(x => x.rNet); o.byInst[id] = { n: a.length, mean: meanOf(a) }; }
    if (!n) return o;
    const rs = h.map(x => x.rNet), w = h.filter(x => x.pnl > 0), l = h.filter(x => !(x.pnl > 0)), gw = w.reduce((t, x) => t + x.pnl, 0), gl = -l.reduce((t, x) => t + x.pnl, 0);
    let ls = 0, maxLoss = 0; for (const x of h) { ls = x.pnl > 0 ? 0 : ls + 1; if (ls > maxLoss) maxLoss = ls; }
    const ci = root.Sim && root.Sim.meanCI ? root.Sim.meanCI(h.map(x => ({ v: x.rNet, day: Math.floor((x.t + 8 * 3600e3) / 86400e3) }))) : { n, mean: meanOf(rs), lo: NaN, hi: NaN };
    return Object.assign(o, { wins: w.length, winRate: w.length / n, mean: meanOf(rs), ci, exTop: X.exTop(rs), sumR: rs.reduce((t, v) => t + v, 0), pf: gl > 0 ? gw / gl : NaN, maxLoss,
      holdH: meanOf(h.map(x => (x.tOut - x.t) / 3600e3)), pnl: h.reduce((t, x) => t + x.pnl, 0) });
  };
  /* 現在各商品的狀態（畫面用）：有部位就回傳部位；沒有就回傳目前的突破價位 */
  X.view = function (st, id) {
    const s = st.ins[id], w = s.w, ready = s.n >= CFG.minBars && isNum(s.atr) && w.length >= CFG.entryN;
    return { n: s.n, lastT: s.lastT, atr: s.atr, pos: s.pos, ready, up: ready ? hi(w, CFG.entryN) : NaN, dn: ready ? lo(w, CFG.entryN) : NaN, skipNext: !!s.lastWin, last: w.length ? w[w.length - 1].c : NaN };
  };

  /* 標準 ④ 的對照組：同一段期間、同樣的停損與出場，改成每 4 根就照開盤價進場一次，一律做多、一律做空各算一次。
     bars＝一個商品從暖機起點算起的全部 K 線（X.clean 整理過的）。只算在 fromT～toT 之間進場、而且已經出場的。 */
  X.baseline = function (bars, fromT, toT) {
    const n = bars.length, N = new Array(n).fill(NaN), res = { 1: [], '-1': [] }; let sum = 0, atr = NaN;
    for (let i = 0; i < n; i++) { const pc = i ? bars[i - 1].c : bars[i].c, tr = Math.max(bars[i].h, pc) - Math.min(bars[i].l, pc); if (i < CFG.atrN - 1) sum += tr; else if (i === CFG.atrN - 1) atr = (sum + tr) / CFG.atrN; else atr = (atr * (CFG.atrN - 1) + tr) / CFG.atrN; N[i] = atr; }
    let i0 = bars.findIndex(b => b.t >= fromT); if (i0 < 0) return { long: { n: 0, mean: NaN, sum: 0 }, short: { n: 0, mean: NaN, sum: 0 } };
    i0 = Math.max(i0, CFG.minBars);
    for (let i = i0; i < n - 1 && bars[i].t <= toT; i += CFG.baseStep) {
      const nv = N[i - 1]; if (!isNum(nv) || nv <= 0) continue;
      for (const d of [1, -1]) {
        const ep = bars[i].o, dist = CFG.stopN * nv, sp = ep - d * dist; let xp = null, tOut = 0;
        for (let j = i; j < n && xp == null; j++) {
          const b = bars[j]; let stop = sp;
          if (j >= CFG.exitN) { let ch = d === 1 ? Infinity : -Infinity; for (let q = j - CFG.exitN; q < j; q++) ch = d === 1 ? Math.min(ch, bars[q].l) : Math.max(ch, bars[q].h); if ((d === 1 && ch > stop) || (d === -1 && ch < stop)) stop = ch; }
          if (d === 1) { if (b.o <= stop) xp = b.o; else if (b.l <= stop) xp = stop; } else { if (b.o >= stop) xp = b.o; else if (b.h >= stop) xp = stop; }
          if (xp != null) tOut = b.t; else if (j - i + 1 >= CFG.maxBars) { xp = b.c; tOut = b.t + CFG.tfMs - 1000; }
        }
        if (xp != null) res[d].push(netR(d, ep, xp, dist, bars[i].t, tOut).rNet);
      }
    }
    const pack = a => ({ n: a.length, mean: meanOf(a), sum: a.reduce((t, v) => t + v, 0) });
    return { long: pack(res[1]), short: pack(res['-1']) };
  };
  /* 判定（只做一次，結果存進帳戶）：
     提前停止 → 沒過關；滿 100 筆 → 用前 100 筆看四項：① 每筆平均大於 0 ② 拿掉最賺的 5% 仍不為負 ③ 每個商品各自為正 ④ 贏過一律做多與一律做空。
     barsById＝各商品從暖機起點到現在的 K 線（算 ④ 用）；K 線還沒涵蓋到第 100 筆出場的時候，回傳 null，之後再算。 */
  X.judge = function (st, barsById) {
    if (st.verdict) return st.verdict;
    if (st.status === 'stopped' && !st.judgeT) return (st.verdict = { at: st.stopT, early: true, pass: false, n: st.hist.length, maxDd: st.maxDd });
    if (!st.judgeT) return null;
    const s = X.stats(st, CFG.target), base = { long: { n: 0, sum: 0 }, short: { n: 0, sum: 0 } };
    for (const id of CFG.inst) {
      const bars = barsById && barsById[id]; if (!bars || !bars.length || bars[0].t > Math.max(CFG.t0, st.ins[id].firstT || 0) || bars[bars.length - 1].t < st.judgeT) return null; // 要從帳戶開始算的那一根，一路涵蓋到第 100 筆出場
      const b = X.baseline(bars, CFG.t0, st.judgeT); base.long.n += b.long.n; base.long.sum += b.long.sum; base.short.n += b.short.n; base.short.sum += b.short.sum;
    }
    base.long.mean = base.long.n ? base.long.sum / base.long.n : NaN; base.short.mean = base.short.n ? base.short.sum / base.short.n : NaN;
    const best = Math.max(base.long.mean, base.short.mean);
    const c1 = s.mean > 0, c2 = s.exTop >= 0, c3 = CFG.inst.every(id => s.byInst[id].n > 0 && s.byInst[id].mean > 0), c4 = isNum(best) && s.mean > best;
    return (st.verdict = { at: st.judgeT, early: false, n: s.n, mean: s.mean, exTop: s.exTop, byInst: s.byInst, base, c1, c2, c3, c4, pass: c1 && c2 && c3 && c4 });
  };
  X.withCfg = c => build(Object.freeze(Object.assign({}, CFG, c))); // 只給測試用：換一組起點重算（規則本身不換）
  return X;
}
const Exp = build(Object.freeze(DEFAULT));
if (typeof module !== 'undefined') module.exports = Exp; else root.Exp = Exp;
})(typeof globalThis !== 'undefined' ? globalThis : this);
