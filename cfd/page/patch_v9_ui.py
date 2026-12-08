# 由 patch_v9.py 執行（沿用它的 rep、ui_path）：把實驗帳戶接上模擬戰頁面
ui = open(ui_path, encoding='utf-8').read()
rep("function simClick(t, d) { // 模擬戰頁面上的按鈕；有處理就回傳 true\n  if (d.simtab) {",
    ui + "function simClick(t, d) { // 模擬戰頁面上的按鈕；有處理就回傳 true\n  if (d.exp) { expAct(d.exp); return true; }\n  if (d.simtab) {", 'exp-ui')
rep("['hist', '模擬交易歷史', s.n]];", "['hist', '模擬交易歷史', s.n], ['exp', '實驗', EXP.st ? EXP.st.hist.length : 0]];", 'exp-tab')
rep("  else body = simHist(st);", "  else if (SIM.tab === 'exp') body = expView(now);\n  else body = simHist(st);", 'exp-body')
rep("  liveWant();\n  IG.bg = TR.list.some(Track.active);",
    "  liveWant();\n  if (!document.hidden && !Data.demo && EXP.st && !EXP.busy && now - EXP.last > (view === 'sim' && SIM.tab === 'exp' ? 120e3 : 600e3)) expRun(); // 實驗帳戶：每 10 分鐘補算一次（在它那一頁每 2 分鐘）；和「自動更新」無關\n  IG.bg = TR.list.some(Track.active);", 'exp-tick')
rep("badge(); simLoad(); simBadge();", "badge(); simLoad(); expLoad(); simBadge();", 'exp-load')
rep("window.__app = { S, det,", "window.__app = { EXP, expRun, S, det,", 'exp-app')
rep("<li>模擬戰的紀錄（2026/11/21）",
    "<li>實驗帳戶「金屬突破」（2026/12/08）：「模擬戰」多了<b>實驗</b>分頁。12/7 的回測裡，只有黃金、白銀的順勢突破前後兩段都賺，但證據只有一年、兩個連動的商品，"
    "所以用事先講定的規則（突破前 20 根 1 小時 K 的高低點進場、2 倍波幅停損、反向突破前 10 根或抱滿 3 天出場、每筆最多賠 1%），從 12/9 起在還沒看過的行情上驗一次："
    "滿 100 筆依四項標準判定，中途不改規則。它不看這一頁的評級，也不必開著網頁（打開時用 1 小時 K 線補算）。它是還在驗證的假設，不是可以照做的訊號。</li>\n"
    "      <li>模擬戰的紀錄（2026/11/21）", 'exp-help')
