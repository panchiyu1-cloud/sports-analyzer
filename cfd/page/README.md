# cfd/page — 差價交易分析網頁 2026/12/08 版的修補程式與測試

網頁本身在 main 的 docs/cfd/index.html（提交 7967875）；這裡只留當時用的工具，方便之後重跑或對照。

    python3 cfd/page/patch_v8.py <舊版 index.html> <新版 index.html>      # 舊版＝blob 948d15a（2026/11/21 版）
    node cfd/page/t_v8.js <新版> <舊版> fixture.json                       # 54 項：新統計的手算例子、舊函式逐字相同
    node cfd/page/t_v8_browser.js <新版> fixture.json <截圖資料夾>          # 30 項：手機寬度實際開網頁（需要 Playwright）
    node cfd/bt_selftest.js                                                # 130 項：回測重播的自我檢查（讀 docs/cfd/index.html）

說明記在使用者的 claude.ai 專案（經濟分析）《差價交易分析網頁-評級說法、績效卡、分數檢驗（2026-12-08，已上線）》。

## 2026/12/08 晚上：實驗帳戶「金屬突破」（main 提交 33202c1，前一版 blob 2391554）

    python3 cfd/page/patch_v9.py <舊版 index.html> <新版 index.html>      # 讀同資料夾的 exp_core.js（規則）、exp_ui.js（畫面）、patch_v9_ui.py
    python3 cfd/page/ref_t1.py <cfd-long-data 資料夾> ref.json             # 用 cfd/long/ 的 Python 回測引擎產生對照答案（黃金、白銀一年）
    node cfd/page/t_v9.js <新版> <舊版> ref.json                           # 60 項：網頁的規則和 Python 回測逐筆相同、續算、暖機、餘額、判定、提前停止
    node cfd/page/t_v9_browser.js <新版> ref.json <截圖資料夾>              # 19 項：假的 Binance 來源與時鐘，網頁自己補算＝直接計算（需要 Playwright）

實驗進行中：不要改 exp_core.js 裡的規則、判定標準與開始時間（見 main 的 CLAUDE.md）。
