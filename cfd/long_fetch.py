#!/usr/bin/env python3
"""差價交易：長期 1 小時 K 線下載（給「著名方法」在黃金與外匯上的重測用，2026-12-07）。

工作區連不到行情來源，所以在 GitHub 的機器上抓；抓到的 K 線壓縮後放到獨立分支 cfd-long-data，
分析在工作區做。這支程式不碰網頁、不碰 main。

來源
- Yahoo：60 分 K，最多往回約 730 天（外匯 =X、期貨 =F）。連線方式和 cfd/bt_yahoo.py 相同。
- Binance 合約的公開資料檔（data.binance.vision，月檔）：黃金、白銀的永續合約，上市多久就有多久。

用法：python3 cfd/long_fetch.py <輸出資料夾> <cfd/long_request.json>
輸出：<id>.csv.gz（t,o,h,l,c,v；t 是該根開始的 UTC 秒）與 report.json（每個商品抓到多長、來源、缺口）。
"""
import csv
import datetime as dt
import gzip
import http.cookiejar
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from urllib.parse import quote

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, text/html, application/xml, */*",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.6",
    "Accept-Encoding": "gzip, deflate",
}
GAP = 0.4
Y_HOSTS = ("https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com")
B_HOST = "https://data.binance.vision"


def body(resp):
    raw = resp.read()
    enc = (resp.headers.get("Content-Encoding") or "").lower()
    if enc == "gzip" or raw[:2] == b"\x1f\x8b":
        return gzip.decompress(raw)
    if enc == "deflate":
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw


def parse_yahoo(raw):
    """Yahoo chart JSON -> [(t, o, h, l, c, v)]，略過缺值的列，依時間排序、去重複。"""
    d = json.loads(raw)
    res = (d.get("chart") or {}).get("result") or []
    if not res:
        return []
    r = res[0]
    ts = r.get("timestamp") or []
    q = ((r.get("indicators") or {}).get("quote") or [{}])[0]
    o, h, l, c, v = (q.get(k) or [] for k in ("open", "high", "low", "close", "volume"))
    rows = {}
    for i, t in enumerate(ts):
        try:
            vals = (o[i], h[i], l[i], c[i])
        except IndexError:
            break
        if any(x is None for x in vals):
            continue
        vol = v[i] if i < len(v) and v[i] is not None else 0
        rows[int(t)] = (int(t), float(vals[0]), float(vals[1]), float(vals[2]), float(vals[3]), float(vol))
    return [rows[k] for k in sorted(rows)]


def parse_binance_csv(text):
    """Binance 月檔的 CSV（可能有表頭；時間是毫秒，2025 起有些檔是微秒）-> [(t, o, h, l, c, v)]。"""
    out = []
    for p in csv.reader(io.StringIO(text)):
        if not p or not p[0].strip().isdigit():
            continue
        t = int(p[0])
        if t > 10 ** 14:
            t //= 1000000
        elif t > 10 ** 11:
            t //= 1000
        out.append((t, float(p[1]), float(p[2]), float(p[3]), float(p[4]), float(p[5])))
    return out


def months_back(n, today=None):
    """最近 n 個「已經結束」的月份，新的在前：[(年, 月), ...]。"""
    today = today or dt.datetime.utcnow().date()
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        m -= 1
        if m == 0:
            y -= 1
            m = 12
        out.append((y, m))
    return out


def describe(rows):
    if not rows:
        return dict(n=0)
    ts = [r[0] for r in rows]
    flat = sum(1 for r in rows if r[2] == r[3]) / len(rows)
    gaps = sorted(((ts[i] - ts[i - 1]) for i in range(1, len(ts))), reverse=True)[:3]
    iso = lambda t: dt.datetime.utcfromtimestamp(t).strftime("%Y-%m-%dT%H:%M")
    return dict(n=len(rows), first=iso(ts[0]), last=iso(ts[-1]), days=round((ts[-1] - ts[0]) / 86400, 1),
                flat=round(flat, 4), biggest_gaps_h=[round(g / 3600, 1) for g in gaps])


def save(out, name, rows):
    with gzip.open(os.path.join(out, name + ".csv.gz"), "wt", encoding="utf-8", newline="") as f:
        for r in rows:
            f.write("%d,%.10g,%.10g,%.10g,%.10g,%.10g\n" % r)


class Net:
    def __init__(self):
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.last = 0.0

    def get(self, url, timeout=40):
        wait = self.last + GAP - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.last = time.monotonic()
        with self.opener.open(urllib.request.Request(url, headers=HEADERS), timeout=timeout) as resp:
            return body(resp)


def fetch_yahoo(net, sym, ranges):
    """依序試幾個範圍（先長後短），回傳 (rows, 用到的範圍, 錯誤)。"""
    err = None
    for rng in ranges:
        for attempt in range(3):
            host = Y_HOSTS[attempt % 2]
            url = f"{host}/v8/finance/chart/{quote(sym, safe='.')}?range={rng}&interval=60m&includePrePost=false"
            try:
                rows = parse_yahoo(net.get(url))
                if rows:
                    return rows, rng, None
                err = "empty"
                break
            except urllib.error.HTTPError as e:
                err = f"http{e.code}"
                if e.code in (429, 500, 502, 503, 504):
                    time.sleep(3.0 * (attempt + 1) + (8 if e.code == 429 else 0))
                    continue
                break
            except Exception as e:  # 只記錯誤的種類
                err = type(e).__name__
                time.sleep(1.5)
    return [], None, err


def fetch_binance(net, sym, max_months):
    rows, got, miss = {}, 0, 0
    for (y, m) in months_back(max_months):
        url = f"{B_HOST}/data/futures/um/monthly/klines/{sym}/1h/{sym}-1h-{y:04d}-{m:02d}.zip"
        try:
            raw = net.get(url)
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                text = z.read(z.namelist()[0]).decode("utf-8", "replace")
            for r in parse_binance_csv(text):
                rows[r[0]] = r
            got += 1
            miss = 0
        except urllib.error.HTTPError as e:
            if e.code == 404:
                miss += 1
                if got and miss >= 2:      # 已經抓到過、又連續兩個月沒有：比上市還早了
                    break
                if not got and miss >= 3:  # 最近三個月都沒有：這個代號沒有月檔
                    break
                continue
            return [rows[k] for k in sorted(rows)], f"http{e.code}"
        except Exception as e:
            return [rows[k] for k in sorted(rows)], type(e).__name__
    return [rows[k] for k in sorted(rows)], None


def main():
    out, req = sys.argv[1], json.load(open(sys.argv[2], encoding="utf-8"))
    os.makedirs(out, exist_ok=True)
    net = Net()
    report = dict(at=dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), inst={})
    for it in req.get("yahoo", []):
        rows, rng, err = fetch_yahoo(net, it["sym"], req.get("ranges", ["730d", "2y", "1y", "6mo"]))
        info = describe(rows)
        info.update(src="yahoo:" + it["sym"], cls=it["cls"], range=rng, err=err)
        report["inst"][it["id"]] = info
        if rows:
            save(out, it["id"], rows)
        print(f"  {it['id']:10s} yahoo:{it['sym']:10s} n={info.get('n')} {info.get('first')}..{info.get('last')} {err or ''}")
    for it in req.get("binance", []):
        rows, err = fetch_binance(net, it["sym"], int(req.get("binance_months", 36)))
        info = describe(rows)
        info.update(src="binancef:" + it["sym"], cls=it["cls"], err=err)
        report["inst"][it["id"]] = info
        if rows:
            save(out, it["id"], rows)
        print(f"  {it['id']:10s} binancef:{it['sym']:10s} n={info.get('n')} {info.get('first')}..{info.get('last')} {err or ''}")
    with open(os.path.join(out, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    ok = sum(1 for v in report["inst"].values() if v.get("n"))
    print(f"done: {ok}/{len(report['inst'])} instruments with data")
    if ok == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
