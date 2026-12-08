# cfd/page — 差價交易分析網頁 2026/12/08 版的修補程式與測試

網頁本身在 main 的 docs/cfd/index.html（提交 7967875）；這裡只留當時用的工具，方便之後重跑或對照。

    python3 cfd/page/patch_v8.py <舊版 index.html> <新版 index.html>      # 舊版＝blob 948d15a（2026/11/21 版）
    node cfd/page/t_v8.js <新版> <舊版> fixture.json                       # 54 項：新統計的手算例子、舊函式逐字相同
    node cfd/page/t_v8_browser.js <新版> fixture.json <截圖資料夾>          # 30 項：手機寬度實際開網頁（需要 Playwright）
    node cfd/bt_selftest.js                                                # 130 項：回測重播的自我檢查（讀 docs/cfd/index.html）

說明記在使用者的 claude.ai 專案（經濟分析）《差價交易分析網頁-評級說法、績效卡、分數檢驗（2026-12-08，已上線）》。
