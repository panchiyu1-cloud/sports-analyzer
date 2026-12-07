#!/usr/bin/env python3
"""cfd/long_fetch.py 的離線自我檢查（不連網路）：解析、月份清單、存檔格式。"""
import datetime as dt
import gzip
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import long_fetch as lf

ok = 0


def check(cond, name):
    global ok
    if not cond:
        print("FAIL", name)
        sys.exit(1)
    ok += 1


# Yahoo：缺值的列要略過、重複的時間只留一筆、依時間排序
raw = json.dumps({"chart": {"result": [{"timestamp": [7200, 3600, 10800, 10800, 14400],
                                         "indicators": {"quote": [{"open": [2, 1, None, 3, 4], "high": [2.5, 1.5, 9, 3.5, 4.5],
                                                                   "low": [1.5, 0.5, 9, 2.5, 3.5], "close": [2.2, 1.2, 9, 3.2, 4.2],
                                                                   "volume": [20, 10, 0, None, 40]}]}}]}})
rows = lf.parse_yahoo(raw)
check([r[0] for r in rows] == [3600, 7200, 10800, 14400], "yahoo order/dedupe")
check(rows[0] == (3600, 1.0, 1.5, 0.5, 1.2, 10.0), "yahoo values")
check(rows[2] == (10800, 3.0, 3.5, 2.5, 3.2, 0.0), "yahoo null row skipped, null volume -> 0")
check(lf.parse_yahoo(json.dumps({"chart": {"result": None, "error": {"code": "x"}}})) == [], "yahoo error -> empty")

# Binance：有表頭、毫秒與微秒
txt = "open_time,open,high,low,close,volume,close_time\n1700000000000,1,2,0.5,1.5,10,x\n1700003600000000,2,3,1.5,2.5,20,x\n"
b = lf.parse_binance_csv(txt)
check(b == [(1700000000, 1.0, 2.0, 0.5, 1.5, 10.0), (1700003600, 2.0, 3.0, 1.5, 2.5, 20.0)], "binance ms/us + header")

# 月份：只列已結束的月份，跨年
m = lf.months_back(3, dt.date(2026, 2, 10))
check(m == [(2026, 1), (2025, 12), (2025, 11)], "months_back")

# 描述與存檔
d = lf.describe(rows)
check(d["n"] == 4 and d["first"] == "1970-01-01T01:00" and d["biggest_gaps_h"][0] == 1.0, "describe")
with tempfile.TemporaryDirectory() as tmp:
    lf.save(tmp, "X", rows)
    with gzip.open(os.path.join(tmp, "X.csv.gz"), "rt") as f:
        lines = f.read().strip().split("\n")
    check(lines[0] == "3600,1,1.5,0.5,1.2,10" and len(lines) == 4, "save format")
print(f"long_selftest: {ok} checks passed")
