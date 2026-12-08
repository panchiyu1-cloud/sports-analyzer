/* ---------- 實驗帳戶「金屬突破」的畫面與補算（規則本身在上面的 Exp，這裡只負責抓 K 線、存檔、顯示） ---------- */
const EXP = { st: null, busy: false, last: 0, ok: 0, err: '', saveErr: false, fed: 0, resetAt: 0 };
function expLoad() {
  let s = null; try { s = JSON.parse(localStorage.getItem('cfd.exp') || 'null'); } catch (e) { s = null; }
  EXP.st = Exp.valid(s) ? s : Exp.init(Date.now());
  EXP.last = Date.now() - 600e3 + 8e3; // 開網頁後約 8 秒做第一次補算（讓掃描先跑）
}
function expSave() { try { localStorage.setItem('cfd.exp', JSON.stringify(EXP.st)); EXP.saveErr = false; } catch (e) { EXP.saveErr = true; } } // 存不進去也沒關係：下次從 K 線重算出同一份紀錄
/* 向 Binance 合約要 1 小時 K（這個實驗只用這一個來源，每台裝置算出來才會一樣） */
async function expBars(id, bars) {
  const inst = Data.byId(id);
  if (!inst || !inst.src[0] || inst.src[0][0] !== 'binancef') throw new Error(id + ' 沒有 Binance 合約的來源');
  const r = await Data.histFrom(inst, 0, '1h', Math.max(60, Math.min(20000, bars)));
  return r.cd.map(b => ({ t: b.t, o: b.o, h: b.h, l: b.l, c: b.c }));
}
async function expRun() {
  if (EXP.busy || Data.demo || !EXP.st) return;
  const st = EXP.st, C = Exp.CFG, now = Date.now(); EXP.busy = true; EXP.last = now;
  try {
    const raw = {};
    for (const id of C.inst) raw[id] = await expBars(id, Math.ceil((now - Math.max(C.warm, st.ins[id].lastT || 0)) / C.tfMs) + 30);
    if (EXP.st !== st) return; // 補算途中按了「從頭重算」
    const out = Exp.feed(st, raw, now - 10e3); EXP.fed = out.fed;
    if ((st.judgeT || st.status === 'stopped') && !st.verdict) { // 判定只做一次；④ 要用從頭到尾的 K 線
      const all = {}; if (st.judgeT) for (const id of C.inst) all[id] = Exp.clean(await expBars(id, Math.ceil((now - C.warm) / C.tfMs) + 30), now - 10e3);
      if (EXP.st === st) Exp.judge(st, all);
    }
    EXP.err = ''; EXP.ok = now; expSave();
    const done = out.trades.filter(t => t.kind === 'real'); // 隔很久才打開會一次補很多筆：只在一筆的時候講細節
    if (done.length === 1) toast(`實驗帳戶：${(Data.byId(done[0].inst) || {}).name || done[0].inst}${done[0].d > 0 ? '做多' : '做空'}結束，${rTxt(done[0].rNet)}`);
    else if (done.length > 1) toast(`實驗帳戶：補算了 ${done.length} 筆結束的交易`);
  } catch (e) { EXP.err = String((e && e.message) || e).slice(0, 140); }
  finally { EXP.busy = false; if (view === 'sim' && SIM.tab === 'exp') renderSim(); }
}
function expAct(a) {
  if (a === 'run') { EXP.last = 0; expRun(); renderSim(); return; }
  if (a === 'reset') { // 從頭重算：規則固定、K 線固定，算出來是同一份紀錄（用在曾經缺 K 線、或懷疑紀錄不完整的時候）
    if (Date.now() - EXP.resetAt > 6e3) { EXP.resetAt = Date.now(); renderSim(); return; }
    EXP.resetAt = 0; EXP.st = Exp.init(Date.now()); EXP.err = ''; expSave(); EXP.last = 0; expRun(); renderSim();
  }
}
const expPx = (v, dp) => (isNum(v) ? v.toLocaleString('en-US', { minimumFractionDigits: dp, maximumFractionDigits: dp }) : '—');
const EXP_WHY = { stop: '停損', chan: '反向突破出場', time: '抱滿 3 天' };
function expInst(st, id, now) {
  const C = Exp.CFG, inst = Data.byId(id) || { name: id, dp: 2 }, v = Exp.view(st, id), dp = inst.dp, p = v.pos;
  let body;
  if (!v.n) body = '<p class="none">還沒有 K 線。</p>';
  else if (p) {
    const kind = { real: '持有中', pre: '暖機期間的單（不記錄）', skip: '這一次照規則跳過（上一次突破是賺的），只追蹤結果、不記錄', off: '帳戶已停止，不記錄' }[p.kind], fl = isNum(v.last) ? p.d * (v.last - p.ep) / Math.abs(p.ep - p.sp0) : NaN;
    body = `<p class="pmeta"><b>${kind}</b>　${p.d > 0 ? '做多' : '做空'}　${mdhm(p.t)} 進場</p>
      <dl class="pgrid"><div><dt>進場</dt><dd>${expPx(p.ep, dp)}</dd></div><div><dt>現在的出場價</dt><dd>${expPx(p.stop, dp)}<small>原始停損 ${expPx(p.sp0, dp)}</small></dd></div>
        <div><dt>目前</dt><dd>${isNum(fl) ? rTxt(fl) : '—'}<small>上一根收盤 ${expPx(v.last, dp)}</small></dd></div><div><dt>已經抱</dt><dd>${p.bars} 根<small>最多 ${C.maxBars} 根${p.kind === 'real' ? '；最多賠 ' + usd2(p.riskUsd) : ''}</small></dd></div></dl>`;
  } else if (!v.ready) body = `<p class="none">暖機中（已有 ${v.n} 根，要 ${C.minBars + 1} 根以上）。</p>`;
  else body = `<dl class="pgrid"><div><dt>突破做多</dt><dd>${expPx(v.up, dp)}</dd></div><div><dt>跌破做空</dt><dd>${expPx(v.dn, dp)}</dd></div>
      <div><dt>上一根收盤</dt><dd>${expPx(v.last, dp)}</dd></div><div><dt>停損距離</dt><dd>${expPx(C.stopN * v.atr, dp)}<small>2 倍平均波幅</small></dd></div></dl>
      <p class="pmeta">${now < C.t0 ? '開始記錄以前的突破只當暖機。' : v.skipNext ? '<b>下一次突破照規則跳過</b>（上一次突破是賺的）：只追蹤結果，不記錄。' : '下一次突破會記錄。'}</p>`;
  return `<h3 class="sb-h">${esc(inst.name)} <small>K 線算到 ${v.lastT ? mdhm(v.lastT + C.tfMs) : '—'}</small></h3>${body}`;
}
function expCrit(st, s) {
  const C = Exp.CFG, V = st.verdict, mark = ok => (ok ? '✓ 過' : '✗ 沒過'), nm = id => esc((Data.byId(id) || { name: id }).name);
  const by = o => C.inst.map(id => `${nm(id)} ${o[id] && o[id].n ? rTxt(o[id].mean) + '（' + o[id].n + ' 筆）' : '還沒有'}`).join('、');
  if (V && V.early) return `<p class="chk-v"><b>判定：沒過關（提前停止）</b>。餘額從高點回落 ${(V.maxDd * 100).toFixed(1)}%，超過事先講定的 ${C.ddStop * 100}%，${mdhm(V.at)} 停止，當時 ${V.n} 筆。這條線索到此為止。</p>`;
  if (V) return `<p class="chk-v"><b>判定：${V.pass ? '過關' : '沒過關'}</b>（${mdhm(V.at)}，用前 ${V.n} 筆）。${V.pass ? '四項全過。這只代表值得再跑一輪，或用很小的金額試；不是證明。' : '四項沒有全過：這條線索到此為止。'}</p>
    <ul class="chk-l"><li>① 每筆平均大於 0：${rTxt(V.mean)}　<b>${mark(V.c1)}</b></li><li>② 拿掉最賺的 5% 後不為負：${rTxt(V.exTop)}　<b>${mark(V.c2)}</b></li>
      <li>③ 各自為正：${by(V.byInst)}　<b>${mark(V.c3)}</b></li><li>④ 贏過同期間一律做多（${rTxt(V.base.long.mean)}）與一律做空（${rTxt(V.base.short.mean)}）　<b>${mark(V.c4)}</b></li></ul>`;
  const wait = st.judgeT ? '已滿 100 筆，等下一次補算時判定。' : `滿 ${C.target} 筆時判定一次（現在 ${s.n} 筆）。下面是目前的數字，<b>只供觀察</b>：中途不下結論、不改規則。`;
  return `<p class="chk-v">${wait}</p>
    <ul class="chk-l"><li>① 每筆平均大於 0：${s.n ? rTxt(s.mean) : '還沒有'}</li><li>② 拿掉最賺的 5%（至少 3 筆）後不為負：${isNum(s.exTop) ? rTxt(s.exTop) : '筆數還不夠'}</li>
      <li>③ 黃金、白銀各自為正：${by(s.byInst)}</li><li>④ 贏過同期間、同樣出場規則的「一律做多」與「一律做空」：滿 ${C.target} 筆時計算</li></ul>`;
}
function expView(now) {
  const st = EXP.st, C = Exp.CFG; if (!st) return '';
  const s = Exp.stats(st), ch = st.balance - st.start, rst = now - EXP.resetAt < 6e3, t0 = mdhm(C.t0);
  const state = EXP.busy ? '<b>補算中…</b>' : EXP.err ? `<b>這次沒有補到</b>：${esc(EXP.err)}。下次會再試；規則和 K 線都是固定的，晚一點補算結果也一樣。`
    : st.status === 'stopped' ? '<b>已提前停止</b>：餘額從高點回落超過 20%。' : st.verdict ? '<b>已判定</b>：之後的交易照常記錄，但不影響判定。'
    : now < C.t0 ? `<b>還沒開始記錄</b>：${t0} 以後進場的才算。現在只在暖機。` : `<b>記錄中</b>：不必開著網頁，每次打開會用 1 小時 K 線把中間補算回來${EXP.ok ? '（' + hms(EXP.ok) + ' 補算過）' : ''}。`;
  const rows = st.hist.slice(-30).reverse().map(t => `<tr><td>${esc((Data.byId(t.inst) || { name: t.inst }).name)} ${t.d > 0 ? '做多' : '做空'}</td><td>${mdhm(t.t)}</td><td>${EXP_WHY[t.why] || t.why}</td><td class="${sgn(t.pnl)}">${rTxt(t.rNet)}</td><td class="${sgn(t.pnl)}">${sUsd(t.pnl)}</td></tr>`).join('');
  return `<section class="card"><h2>實驗：金屬突破 <small>規則事先講定、中途不改　${t0} 起記錄</small></h2>
      <div class="sim-eq"><b class="num">${usd2(st.balance)}</b><span class="num ${sgn(ch)}">${sUsd(ch)}（${pct(ch / st.start * 100)}）</span></div>
      <dl class="pgrid"><div><dt>已結束</dt><dd>${s.n} 筆<small>滿 ${C.target} 筆判定</small></dd></div><div><dt>勝率</dt><dd>${s.n ? (s.winRate * 100).toFixed(0) + '%' : '—'}<small>回測約 39%</small></dd></div>
        <div><dt>每筆平均</dt><dd>${s.n ? rTxt(s.mean) : '—'}<small>${s.n >= 5 && isNum(s.ci.lo) ? '範圍 ' + rTxt(s.ci.lo) + '～' + rTxt(s.ci.hi) : '已扣成本'}</small></dd></div>
        <div><dt>最大回落</dt><dd>${(st.maxDd * 100).toFixed(1)}%<small>上限 ${C.ddStop * 100}%${s.n ? '；最長連賠 ' + s.maxLoss + ' 筆' : ''}</small></dd></div></dl>
      <p class="sim-state">${state}</p>
      ${st.gaps ? `<p class="t-note">曾經有 ${st.gaps} 次沒有接上 K 線（中間缺了幾根）。按「從頭重算」會用完整的 K 線重新算出整份紀錄。</p>` : ''}
      ${C.inst.map(id => expInst(st, id, now)).join('')}
      <h3 class="sb-h">判定 <small>事先講定的四項</small></h3>${expCrit(st, s)}
      <h3 class="sb-h">交易紀錄 <small>${s.n ? `最近 ${Math.min(30, s.n)} 筆，共 ${s.n} 筆` : ''}</small></h3>
      ${rows ? `<table class="sb"><tr><th></th><th>進場</th><th>出場</th><th>結果</th><th>損益</th></tr>${rows}</table>` : `<p class="none">還沒有結束的交易。回測裡大約每天一筆、平均抱一天。</p>`}
      <p class="pmeta"><button class="btn sm" data-exp="run"${EXP.busy ? ' disabled' : ''}>現在補算</button> <button class="btn sm" data-exp="reset">${rst ? '再按一次：從頭重算' : '從頭重算'}</button></p>
      <details data-k="exp-rule" ${op('exp-rule')}><summary>規則（2026/12/08 講定）</summary><ul class="plain">
        <li>只做<b>黃金、白銀</b>，各自獨立，同時最多各一筆。假想資金 ${usd2(C.start)}，和上面的模擬帳戶分開。</li>
        <li>只看已經收完的 <b>1 小時 K 線</b>（Binance 合約的報價；IG 休市的時段不算）。不看這一頁的評級、機率、門檻、新聞。</li>
        <li><b>進場</b>：突破前 ${C.entryN} 根的最高點做多、跌破前 ${C.entryN} 根的最低點做空，碰到就進；同一根兩邊都碰到不做。上一次突破如果是賺的，這一次跳過（只追蹤結果）。</li>
        <li><b>停損</b>：進場價往反方向 ${C.stopN} 倍平均波幅（${C.atrN} 根）。<b>出場</b>：做多跌破前 ${C.exitN} 根的最低點、做空突破前 ${C.exitN} 根的最高點；或碰到停損；或抱滿 ${C.maxBars} 根（3 天）。沒有固定停利。</li>
        <li><b>金額</b>：每筆最多賠當時餘額的 ${C.riskPct}%。成本用回測同一組數字：來回 ${(C.cost * 100).toFixed(3)}%，做多每過一晚 ${(C.fundLong * 100).toFixed(3)}%。</li>
        <li><b>判定</b>：滿 ${C.target} 筆判定一次，四項全過才算過關；餘額從高點回落超過 ${C.ddStop * 100}% 就提前停止，算沒過關。過關只代表值得再跑一輪或用很小的金額試，沒過關就結束這條線索。</li>
        <li><b>要有的心理準備</b>：回測裡勝率約四成、最長連賠 13 筆、平均抱一天左右；賺的是少數幾筆大的。這不是「現在可以照做」的訊號，是一個還在驗證的假設。</li>
        <li>價位是 Binance 合約的，和 IG 會差一點；這裡要驗的是規則，不是報價。清掉瀏覽器資料也沒關係：規則和 K 線都固定，重算會得到同一份紀錄。</li></ul></details>
    </section>`;
}
