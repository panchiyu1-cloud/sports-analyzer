#!/usr/bin/env python3
"""差價交易分析網頁 2026/12/08 的修改（C：評級的說法；A：模擬戰績效卡；B：分數有沒有用）。

用法：python3 patch_v8.py base.html out.html
每一處都用「原文剛好出現一次」來定位；網頁的版本不對就會停下來，不會改到別的地方。
這次只改顯示與統計：分析引擎的計算、評分、門檻、進出場規則、模擬戰的規則都沒有動
（E.GRADE 只換了 A、B 兩個等級顯示的文字）。
"""
import sys

src, dst = sys.argv[1], sys.argv[2]
s = open(src, encoding="utf-8").read()
done = []


def rep(old, new, name):
    global s
    n = s.count(old)
    if n != 1:
        sys.exit(f"patch '{name}': expected exactly 1 match, found {n}")
    s = s.replace(old, new)
    done.append(name)


# ---------- 樣式 ----------
rep(
    ".t-wk { margin: 6px 0 0; font-size: 13px; color: var(--text2); border-left: 3px dashed var(--muted); padding-left: 8px; }",
    ".t-note { margin: 6px 2px; font-size: 13px; color: var(--text2); border-left: 3px solid var(--muted); padding-left: 8px; line-height: 1.5; } .tcard .t-note { margin: 6px 0 0; }\n"
    ".perf-svg { display: block; width: 100%; height: 64px; margin: 8px 0 2px; } .perf-svg .ln { fill: none; stroke: var(--text); stroke-width: 1.5; vector-effect: non-scaling-stroke; } .perf-svg .b0 { stroke: var(--muted); stroke-width: 1; stroke-dasharray: 3 3; vector-effect: non-scaling-stroke; }\n"
    ".chk-v { margin: 6px 0; padding: 6px 10px; border: 1.5px dashed var(--line); border-radius: 8px; font-size: 14px; line-height: 1.5; } .chk-l { margin: 4px 0 6px; padding-left: 18px; font-size: 13.5px; line-height: 1.55; } .chk-l:empty { display: none; }\n"
    ".t-wk { margin: 6px 0 0; font-size: 13px; color: var(--text2); border-left: 3px dashed var(--muted); padding-left: 8px; }",
    "css",
)

# ---------- C：A、B 兩級顯示同一個說法 ----------
rep(
    "E.GRADE = { A: '適合進場', B: '可小量進場', C: '先觀察', D: '不建議' };",
    "E.GRADE = { A: '可進場', B: '可進場', C: '先觀察', D: '不建議' }; // 2026/12/08：A、B 都只寫「可進場」。60 個交易日的回測裡 A 沒有比 B 好（A −0.15R、B −0.05R），不再用文字暗示 A 比較值得下",
    "grade-labels",
)

# ---------- A、B：統計（純函式，放在模擬戰核心裡，方便測試） ----------
SIM_JS = r"""/* ---- 績效卡與評級檢驗（2026/12/08）：只讀紀錄算統計，不影響任何進出場 ---- */
function rankOf(xs) { // 名次；數值相同的取平均名次
  const o = xs.map((v, i) => [v, i]).sort((a, b) => a[0] - b[0]), r = new Array(xs.length);
  for (let i = 0; i < o.length;) { let j = i; while (j + 1 < o.length && o[j + 1][0] === o[i][0]) j++; for (let k = i; k <= j; k++) r[o[k][1]] = (i + j) / 2 + 1; i = j + 1; }
  return r;
}
function corrOf2(a, b) {
  const n = a.length; if (n < 3 || b.length !== n) return NaN; let sa = 0, sb = 0; for (let i = 0; i < n; i++) { sa += a[i]; sb += b[i]; }
  const ma = sa / n, mb = sb / n; let c = 0, va = 0, vb = 0; for (let i = 0; i < n; i++) { c += (a[i] - ma) * (b[i] - mb); va += (a[i] - ma) * (a[i] - ma); vb += (b[i] - mb) * (b[i] - mb); }
  return va > 0 && vb > 0 ? c / Math.sqrt(va * vb) : NaN;
}
/* 等級相關（−1 到 +1）：x 排得越前面，y 是不是也排得越前面。只看先後順序，不怕一兩筆特別大的數字 */
Sim.rankCorr = (x, y) => corrOf2(rankOf(x), rankOf(y));
/* 平均值和它的 95% 範圍。同一天的單常常一起賺、一起賠，所以把同一天的算成一組來估誤差
   （天數不到 5 天時退回逐筆的算法）。rows：[{ v, day }] */
Sim.meanCI = function (rows) {
  const n = rows.length; if (!n) return { n: 0, days: 0, mean: NaN, se: NaN, lo: NaN, hi: NaN };
  const mean = rows.reduce((s, r) => s + r.v, 0) / n, days = {}; let se = NaN;
  for (const r of rows) (days[r.day] = days[r.day] || []).push(r.v);
  const D = Object.keys(days).length;
  if (D >= 5) { let q = 0; for (const k in days) { const e = days[k].reduce((t, v) => t + (v - mean), 0); q += e * e; } se = Math.sqrt(q * D / (D - 1)) / n; }
  else if (n >= 2) se = Math.sqrt(rows.reduce((t, r) => t + (r.v - mean) * (r.v - mean), 0) / (n - 1) / n);
  return { n, days: D, mean, se, lo: mean - 1.96 * se, hi: mean + 1.96 * se };
};
/* 績效卡：用逐筆留著的成交紀錄算（依出場時間排）。已經併成合計的最舊那一段只當作曲線的起點。
   獲利因子＝賺的總和÷賠的總和；賺賠比＝平均賺÷平均賠；打平要的勝率＝1÷(1＋賺賠比)；
   最大回落＝帳戶餘額從最高點往下掉最多的比例（只算已經結束的交易）。 */
Sim.perf = function (st) {
  const tr = st.hist.filter(p => !p.cancel && isNum(p.pnl) && isNum(p.closedAt)).sort((a, b) => a.closedAt - b.closedAt), n = tr.length, o = st.old || null;
  if (!n) return { n: 0 };
  const sum = (a, f) => a.reduce((t, p) => t + f(p), 0), w = tr.filter(p => p.pnl > 0), l = tr.filter(p => !(p.pnl > 0));
  const gw = sum(w, p => p.pnl), gl = -sum(l, p => p.pnl), avgWin = w.length ? gw / w.length : NaN, avgLoss = l.length ? gl / l.length : NaN;
  const payoff = avgWin > 0 && avgLoss > 0 ? avgWin / avgLoss : NaN, base = st.cfg.start + (o ? o.pnl : 0);
  let eq = base, peak = base, low = base, dd = 0, ls = 0, ws = 0, maxLoss = 0, maxWin = 0; const curve = [[tr[0].openedAt || tr[0].closedAt, base]];
  for (const p of tr) {
    eq += p.pnl; curve.push([p.closedAt, eq]); if (eq > peak) peak = eq; if (eq < low) low = eq;
    if (peak > 0 && (peak - eq) / peak > dd) dd = (peak - eq) / peak;
    if (p.pnl > 0) { ws++; ls = 0; } else { ls++; ws = 0; }
    if (ls > maxLoss) maxLoss = ls; if (ws > maxWin) maxWin = ws;
  }
  const rs = tr.filter(p => isNum(p.rNet) && !p.manual), ci = Sim.meanCI(rs.map(p => ({ v: p.rNet, day: dayIdx(p.openedAt || p.closedAt) })));
  const top5 = w.map(p => p.pnl).sort((a, b) => b - a).slice(0, 5).reduce((t, v) => t + v, 0);
  return { n, wins: w.length, winRate: w.length / n, grossWin: gw, grossLoss: gl, pf: gl > 0 ? gw / gl : NaN, avgWin, avgLoss, payoff, beWin: isNum(payoff) ? 1 / (1 + payoff) : NaN,
    base, pnl: eq - base, low, maxDD: dd, maxLoss, maxWin, curve, ci, top5, top5Share: gw > 0 ? top5 / gw : NaN, folded: o ? o.n : 0,
    verdict: n < 30 || !(ci.n >= 2) ? 'few' : ci.lo > 0 ? 'pos' : ci.hi < 0 ? 'neg' : 'zero' };
};
/* 「分數有沒有用」：分數（與機率）高的單，結果有沒有比較好。rows：[{ score, prob, grade, gate, mkt, r, day }]
   ic＝分數和結果的等級相關；icBand＝這個筆數下，純運氣大約會落在 ±多少以內（1.96÷√(n−3)，沒有算同一天連動，所以實際還要再寬一點）。
   不到 100 筆不下結論。 */
Sim.rateCheck = function (rows) {
  const ok = (rows || []).filter(x => x && isNum(x.r)), sc = ok.filter(x => isNum(x.score)), n = sc.length, out = { n: ok.length, nScore: n };
  const grp = a => Object.assign(Sim.meanCI(a.map(x => ({ v: x.r, day: x.day }))), { win: a.length ? a.filter(x => x.r > 0).length / a.length : NaN });
  const diff = (fa, fb) => { const a = grp(ok.filter(fa)), b = grp(ok.filter(fb)); if (a.n < 2 || b.n < 2) return { a, b, d: NaN, lo: NaN, hi: NaN }; const se = Math.sqrt(a.se * a.se + b.se * b.se), d = a.mean - b.mean; return { a, b, d, lo: d - 1.96 * se, hi: d + 1.96 * se }; };
  if (n >= 4) { out.ic = Sim.rankCorr(sc.map(x => x.score), sc.map(x => x.r)); out.icBand = 1.96 / Math.sqrt(n - 3); }
  const pr = ok.filter(x => isNum(x.prob)); if (pr.length >= 4) { out.icProb = Sim.rankCorr(pr.map(x => x.prob), pr.map(x => x.r)); out.nProb = pr.length; }
  if (n >= 9) { const q = sc.slice().sort((a, b) => a.score - b.score), k = Math.floor(n / 3); out.thirds = [q.slice(0, k), q.slice(k, n - k), q.slice(n - k)].map(a => Object.assign(grp(a), { from: a[0].score, to: a[a.length - 1].score })); }
  out.grade = diff(x => x.grade === 'A', x => x.grade === 'B');
  out.gate = diff(x => x.gate === 1, x => x.gate === 0);
  out.entry = diff(x => x.mkt === true, x => x.mkt === false);
  out.verdict = n < 100 || !isNum(out.ic) ? 'few' : Math.abs(out.ic) <= out.icBand ? 'none' : out.ic > 0 ? 'pos' : 'neg';
  return out;
};
"""
rep(
    "/* ---- 備份、合併、補登：讓紀錄可以離開這個瀏覽器，也可以從別的瀏覽器搬進來 ---- */",
    SIM_JS + "/* ---- 備份、合併、補登：讓紀錄可以離開這個瀏覽器，也可以從別的瀏覽器搬進來 ---- */",
    "sim-stats",
)

# ---------- C：精選上方與卡片上的說明 ----------
rep(
    "function gateLine(g) { // 門檻（見 E.gate）：只標示，不影響排名，也不擋單",
    r"""/* 2026/12/08：名次與外匯的說明。依據是 60 個交易日的模擬戰回測（816 筆）和 10 個貨幣對約 2.8 年的著名方法回測 */
const RANK_NOTE = '<p class="t-note">名次是照分數排的。但 60 個交易日的回測（816 筆）裡，分數高低和之後的賺賠沒有關係，A 級也沒有比 B 級好：<b>排在前面不代表比較會賺</b>。「可進場」只表示符合這一頁的條件，回測還沒有證明它有優勢。</p>';
const fxNote = i => (i && i.cls === 'fx' ? '<p class="t-note">外匯：10 個貨幣對、約 2.8 年的回測裡，12 種著名的技術方法扣掉點差後都沒有優勢（2026/12）。外匯的訊號請當參考，不是進場的理由。</p>' : '');
function gateLine(g) { // 門檻（見 E.gate）：只標示，不影響排名，也不擋單""",
    "notes-def",
)
rep("${gateLine(r.gate)}", "${gateLine(r.gate)}${fxNote(i)}", "card-fx-note")
rep(
    "'排在後面的是分數相對高、但還不到進場標準的。' : ''}</p>`) + top.map(topCard).join('') +",
    "'排在後面的是分數相對高、但還不到進場標準的。' : ''}</p>${RANK_NOTE}`) + top.map(topCard).join('') +",
    "rank-note",
)
rep(
    "A 是 72 分以上且機率優勢至少 8 個百分點；B 55 分以上；C 38 分以上；其餘為 D。",
    "A 是 72 分以上且機率優勢至少 8 個百分點；B 55 分以上；C 38 分以上；其餘為 D。A 和 B 都寫「可進場」：回測裡 A 沒有比 B 好。",
    "hint-grades",
)
rep("${gateBox(det.gate, rt.dir)}", "${gateBox(det.gate, rt.dir)}${fxNote(det.inst)}", "detail-fx-note")

# ---------- 說明 ----------
rep(
    "<li>「精選 10」是當下分數最高的 10 項，不保證每一項都值得進場——請看評級，C 和 D 就是還不到標準。</li>",
    "<li>「精選 10」是當下分數最高的 10 項，不保證每一項都值得進場——請看評級，C 和 D 就是還不到標準。名次只是照分數排：回測裡分數高低和之後的賺賠沒有關係，排在前面不代表比較會賺。</li>\n"
    "      <li>評級的說法與自我檢驗（2026/12/08）：用 60 個交易日的模擬戰回測（816 筆）檢查過，分數和結果的相關是 −0.07（等於沒有），A 級平均 −0.15R、B 級 −0.05R，所以 A、B 現在都只寫「可進場」，精選上方也寫明名次不代表比較會賺。"
    "外匯另外用 10 個貨幣對、約 2.8 年的 1 小時 K 測了 12 種著名方法，扣掉點差後沒有一種有優勢，外匯的卡片會註明。"
    "「模擬交易歷史」多了<b>績效卡</b>（獲利因子、賺賠比、打平要的勝率、最大回落、最長連賠、每筆平均的範圍、資產曲線），「模擬交易歷史」和「追蹤」頁的成績單多了<b>分數有沒有用</b>：用你瀏覽器裡累積的真實紀錄，持續檢查分數高的單有沒有比較好，滿 100 筆才下結論。"
    "這次沒有改任何分析、評分、門檻與進出場規則。</li>",
    "help",
)

# ---------- B：成績單（紙上紀錄） ----------
rep(
    "${CLS.map(c => grp(Data.CLS_NAME[c], p => p.cls === c)).join('')}</table>`;",
    "${CLS.map(c => grp(Data.CLS_NAME[c], p => p.cls === c)).join('')}</table>`;\n"
    "    h += rateCheckHtml(Sim.rateCheck(paper.map(chkRow)), 'paper');",
    "scoreboard-check",
)

# ---------- A、B：模擬交易歷史 ----------
UI_JS = r"""/* ---------- 績效卡與「分數有沒有用」（2026/12/08）：只讀紀錄，不影響任何進出場 ---------- */
const chkRow = p => ({ score: p.score, prob: p.prob0, grade: p.grade, gate: p.gate, mkt: p.type === 'market' ? true : p.type ? false : null, r: isNum(p.rNet) ? p.rNet : p.r, day: Math.floor(((p.openedAt || p.closedAt || 0) + 8 * 3600e3) / 86400e3) });
const corrTxt = v => (v >= 0 ? '+' : '−') + Math.abs(v).toFixed(2);
function rateCheckHtml(c, kind) {
  const what = kind === 'paper' ? '紙上紀錄' : '模擬戰的紀錄', ttl = `<h3 class="sb-h">分數有沒有用 <small>用${what}檢驗評級</small></h3>`;
  if (!c || c.nScore < 10) return ttl + `<p class="none">累積到 10 筆以上才開始比較${c && c.nScore ? `（目前 ${c.nScore} 筆）` : ''}。</p>`;
  const row = (name, g) => `<tr><td>${name}</td><td>${g.n}</td><td>${g.n ? (g.win * 100).toFixed(0) + '%' : '—'}</td><td>${g.n ? rTxt(g.mean) : '—'}</td></tr>`;
  const th = c.thirds ? ['分數較低', '分數中間', '分數較高'].map((nm, k) => row(`${nm}（${c.thirds[k].from}–${c.thirds[k].to} 分）`, c.thirds[k])).join('') : '';
  const li = (name, x, a, b) => (x.a.n >= 5 && x.b.n >= 5 ? `<li>${name}：${a} ${rTxt(x.a.mean)}（${x.a.n} 筆）、${b} ${rTxt(x.b.mean)}（${x.b.n} 筆），相差 <b class="num">${rTxt(x.d)}</b>${isNum(x.lo) ? `，範圍 ${rTxt(x.lo)}～${rTxt(x.hi)}：${x.lo > 0 || x.hi < 0 ? '超過運氣的範圍' : '還分不出來'}` : ''}</li>` : '');
  const v = { few: `目前 ${c.nScore} 筆，累積到 100 筆再下結論。在那之前，分數高的不一定比較好，不要因為分數高就下比較大。`,
    none: '到目前為止，分數高低和賺賠分不出關係（和回測一樣）：名次不代表比較會賺。',
    pos: '分數越高的結果越好，而且超過了運氣的範圍。這和回測不同，是好現象；再看它會不會持續。',
    neg: '分數越高的結果反而越差，而且超過了運氣的範圍。' }[c.verdict];
  return ttl + `${th ? `<table class="sb"><tr><th></th><th>筆數</th><th>勝率</th><th>平均</th></tr>${th}</table>` : ''}
    <p class="chk-v">${isNum(c.ic) ? `分數和結果的相關：<b class="num">${corrTxt(c.ic)}</b>（−1 到 +1；${c.nScore} 筆的話，要超過 ±${c.icBand.toFixed(2)} 才不算運氣）。` : ''}${v}</p>
    <ul class="chk-l">${li('A 級和 B 級', c.grade, 'A 級', 'B 級')}${li('門檻', c.gate, '通過', '未通過')}${li('進場方式', c.entry, '市價', '等回踩')}</ul>
    <p class="hint">參考：60 個交易日的回測（816 筆）裡，分數的相關是 −0.07，A 級 −0.15R、B 級 −0.05R，分數排不出好壞。這裡用這個瀏覽器裡的真實紀錄繼續驗；平均以 R 計。</p>`;
}
function perfSvg(curve, base) { // 每筆交易結束後的帳戶餘額；虛線是起點
  if (!curve || curve.length < 3) return '';
  const ys = curve.map(p => p[1]), lo = Math.min(base, ...ys), hi = Math.max(base, ...ys), W = 300, H = 60, n = curve.length, y = v => (hi > lo ? H - 3 - (v - lo) / (hi - lo) * (H - 6) : H / 2);
  return `<svg class="perf-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="模擬戰的資產曲線"><line class="b0" x1="0" x2="${W}" y1="${y(base).toFixed(1)}" y2="${y(base).toFixed(1)}"/><polyline class="ln" points="${curve.map((p, k) => (k / (n - 1) * W).toFixed(1) + ',' + y(p[1]).toFixed(1)).join(' ')}"/></svg>`;
}
function simPerf(st) {
  const f = Sim.perf(st); if (!f.n) return '';
  if (f.n < 5) return '<h3 class="sb-h">績效卡</h3><p class="none">滿 5 筆之後開始計算。</p>';
  const num = (v, d) => (isNum(v) ? v.toFixed(d) : '—'), ci = f.ci;
  const v = { few: `只有 ${f.n} 筆，還看不出是實力還是運氣（至少要 30 筆，最好 100 筆以上）。`, pos: '每筆平均明確大於 0，超過了運氣的範圍。', neg: '每筆平均明確小於 0：照這樣做下去是賠的。', zero: '每筆平均和 0 分不出來：目前的賺或賠主要是運氣。' }[f.verdict];
  return `<h3 class="sb-h">績效卡 <small>${f.folded ? `最近 ${f.n} 筆` : `${f.n} 筆`}，已扣點差與隔夜費</small></h3>
      <dl class="pgrid"><div><dt>獲利因子</dt><dd>${num(f.pf, 2)}<small>低於 1 就是賠</small></dd></div>
        <div><dt>賺賠比</dt><dd>${num(f.payoff, 2)}<small>平均賺 ${isNum(f.avgWin) ? usd2(f.avgWin) : '—'}／賠 ${isNum(f.avgLoss) ? usd2(f.avgLoss) : '—'}</small></dd></div>
        <div><dt>打平要的勝率</dt><dd>${isNum(f.beWin) ? (f.beWin * 100).toFixed(0) + '%' : '—'}<small>現在 ${(f.winRate * 100).toFixed(0)}%${isNum(f.beWin) ? (f.winRate > f.beWin ? '，夠' : '，不夠') : ''}</small></dd></div>
        <div><dt>最大回落</dt><dd>${(f.maxDD * 100).toFixed(1)}%<small>最長連賠 ${f.maxLoss} 筆</small></dd></div></dl>
      ${perfSvg(f.curve, f.base)}
      <p class="chk-v">每筆平均 <b class="num">${isNum(ci.mean) ? rTxt(ci.mean) : '—'}</b>${isNum(ci.lo) ? `（範圍 ${rTxt(ci.lo)}～${rTxt(ci.hi)}）` : ''}。${v}${isNum(f.top5Share) && f.wins >= 10 ? `最賺的 5 筆占全部獲利的 ${(f.top5Share * 100).toFixed(0)}%。` : ''}</p>
      <p class="hint">曲線是每筆交易結束後的帳戶餘額（虛線＝${f.folded ? '這段紀錄開始時的餘額' : '起始資金'}），橫軸是交易的先後。獲利因子＝賺的總和÷賠的總和。勝率高不等於賺錢：要看勝率有沒有超過「打平要的勝率」。範圍是 95% 的範圍，同一天的單算在一起。</p>`;
}
const simCheck = st => rateCheckHtml(Sim.rateCheck(st.hist.filter(p => !p.cancel && !p.manual).map(chkRow)), 'sim');
function simHist(st) {"""
rep("function simHist(st) {", UI_JS, "ui-funcs")
rep(
    "      <details data-k=\"sim-grp\" ${op('sim-grp')}><summary>依類別、出場原因分開看</summary>",
    "      ${simPerf(st)}${simCheck(st)}\n"
    "      <details data-k=\"sim-grp\" ${op('sim-grp')}><summary>依類別、出場原因分開看</summary>",
    "simhist-insert",
)

open(dst, "w", encoding="utf-8").write(s)
print("applied:", ", ".join(done))
