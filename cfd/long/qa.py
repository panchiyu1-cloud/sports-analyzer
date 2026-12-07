# 資料品質檢查：時間格、重複、尖刺、期貨換月跳空
import sys, numpy as np, datetime as dt
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
from kl import read_long, closed
rep, inst = read_long(sys.argv[1])
by = {x['id']: x for x in inst}
for x in inst:
    t = x['t']; d = np.diff(t)
    off = int((t % 3600 != 0).sum()); last_off = t[-1] % 3600
    tr = x['h'] - x['l']; med = np.median(tr[tr > 0])
    body_hi = np.maximum(x['o'], x['c']); body_lo = np.minimum(x['o'], x['c'])
    wick = np.maximum(x['h'] - body_hi, body_lo - x['l'])
    spikes = int((wick > 8 * med).sum()); big = int((tr > 15 * med).sum())
    bad = int(((x['h'] < body_hi) | (x['l'] > body_lo)).sum())
    opn_gap = np.abs(x['o'][1:] - x['c'][:-1]) / med
    cont = d == 3600
    g_cont = int((opn_gap[cont] > 3).sum())
    keep = np.array([not closed(x['cls'], v) for v in t])
    print(f"{x['id']:9s} n={len(t)} 整點外={off}(最後一根 {last_off}s) 間隔: 1h={int((d==3600).sum())} <1h={int((d<3600).sum())} 2-3h={int(((d>3600)&(d<=10800)).sum())} >3h={int((d>10800).sum())}"
          f" | 尖刺(影線>8x)={spikes} 超大K(>15x)={big} 高低不含開收={bad} | 連續K之間跳空>3x={g_cont} | IG時段內={int(keep.sum())}")
# 黃金期貨 vs Binance 永續：基差的跳動（換月）
a, b = by.get('GOLD_F'), by.get('XAUUSD')
if a is not None and b is not None:
    ta = {int(t): c for t, c in zip(a['t'], a['c'])}
    common = [(int(t), ta[int(t)], c) for t, c in zip(b['t'], b['c']) if int(t) in ta]
    T = np.array([v[0] for v in common]); basis = np.array([v[1] - v[2] for v in common]); px = np.array([v[2] for v in common])
    print('gold overlap bars', len(common), 'basis median', round(float(np.median(basis)), 2), 'p5/p95', np.round(np.percentile(basis, [5, 95]), 2), 'px median', round(float(np.median(px)), 1))
    jb = np.diff(basis); idx = np.argsort(-np.abs(jb))[:12]
    for i in sorted(idx):
        print('   basis jump', dt.datetime.utcfromtimestamp(int(T[i + 1])).strftime('%Y-%m-%d %H:%M'), round(float(jb[i]), 2), 'basis', round(float(basis[i]), 2), '->', round(float(basis[i + 1]), 2), 'gap h', (T[i + 1] - T[i]) / 3600)
