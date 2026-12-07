# cfd/long — 2026-12-07 的三項分析（評級檢驗、績效報告、長期資料重測）

這些程式只做分析，不碰網頁（docs/cfd/）也不碰 main。結果與解讀記在使用者的 claude.ai 專案（經濟分析）
《差價交易-評級檢驗、績效報告與長期資料重測（2026-12-07）》。需要 numpy、pandas、scipy。

## 1. 評級準不準、3. 績效報告（資料：分支 cfd-backtest 的 sim_backtest.json）
    python3 cfd/long/ic_study.py    sim_backtest.json out_ic.json     # 分數／機率和結果的等級相關、五等分、前後段
    python3 cfd/long/perf_report.py sim_backtest.json out_perf.json   # 回落、獲利因子、連賠、九種改法對照
    python3 cfd/long/sim_verify.py  sim_backtest.json                 # 不用 pandas 的獨立重算

## 2. 著名方法在外匯與黃金、白銀上的重測（資料：分支 cfd-long-data，由 cfd/long_fetch.py 在 Actions 上抓）
    python3 cfd/long/qa.py          <cfd-long-data 資料夾>            # 時間格、尖刺、期貨換月
    python3 cfd/long/run_long.py    <資料夾> res.pkl [成本倍數]
    python3 cfd/long/report_long.py res.pkl [out.json] [--all]
    python3 cfd/long/verify_long.py <資料夾> res.pkl                  # 海龜一號獨立重算、截斷測試

engine.py、methods.py 和專案文件《差價交易-著名方法回測程式》（2026-11-18 第一輪）相同，規則與參數沒有改；
kl.py 只換了讀檔的函式。Yahoo 的黃金期貨（GC=F）在換月前後會在兩個合約之間來回跳，沒有用在結果裡；
黃金、白銀用 Binance 永續合約（約一年）。
