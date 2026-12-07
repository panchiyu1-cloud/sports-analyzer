import sys, pickle, math, numpy as np, pandas as pd
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
from methods import *
from prep import load
from report_long import table, wkboot, extop
folder = sys.argv[1]; rep, I = load(folder)
D = pickle.load(open(sys.argv[2], 'rb')); T = D['T']; Bs = D['B']
# (a) 另一種寫法重算海龜一號（逐根迴圈、不共用 engine 的進出場程式）
def t1_indep(x, tf, cost, cap):
    B = make_bars(x, tf); o, h, l, c, t = B['o'], B['h'], B['l'], B['c'], B['t']; n = len(t)
    tr = [0.0] * n
    for i in range(n):
        pc = c[i - 1] if i else c[0]; tr[i] = max(h[i], pc) - min(l[i], pc)
    N = [float('nan')] * n; N[19] = sum(tr[:20]) / 20
    for i in range(20, n): N[i] = (N[i - 1] * 19 + tr[i]) / 20
    res = []; i = 23; last_win = False
    while i < n - 1:
        hh = max(h[i - 20:i]); ll = min(l[i - 20:i]); up = h[i] > hh; dn = l[i] < ll
        if up == dn: i += 1; continue
        d = 1 if up else -1; ep = max(o[i], hh) if up else min(o[i], ll)
        if math.isnan(N[i - 1]) or math.isnan(N[i - 2]): i += 1; continue
        dist = max(2 * N[i - 1], 0.5 * N[i - 1]); sp = ep - d * dist; j = i; xp = None; tout = None
        while j < n:
            ch = min(l[j - 10:j]) if d == 1 else max(h[j - 10:j]); stop = sp
            if (d == 1 and ch > stop) or (d == -1 and ch < stop): stop = ch
            if j == i:
                if (d == 1 and c[j] <= stop) or (d == -1 and c[j] >= stop): xp = stop; tout = B['tend'][j]; break
            else:
                if d == 1 and o[j] <= stop: xp = o[j]; tout = t[j]; break
                if d == 1 and l[j] <= stop: xp = stop; tout = t[j]; break
                if d == -1 and o[j] >= stop: xp = o[j]; tout = t[j]; break
                if d == -1 and h[j] >= stop: xp = stop; tout = t[j]; break
            if j - i + 1 >= cap: xp = c[j]; tout = B['tend'][j]; break
            j += 1
        if xp is None: j = n - 1; xp = c[j]; tout = B['tend'][j]
        nights = max(0, fund_idx(tout) - fund_idx(t[i])); fr = FUND[B['cls']][0 if d == 1 else 1]
        R = (d * (xp - ep) - cost * ep - nights * fr * ep) / abs(ep - sp)
        if not last_win: res.append((int(t[i]), d, R))
        last_win = d * (xp - ep) > 0; i = j + 1
    return res
for k, tf, cost, cap in (('EURUSD', '1h', 0.00006, 72), ('GBPJPY', '4h', 0.00006, 18), ('XAUUSD', '4h', 0.00012, 18), ('XAGUSD', '1h', 0.00012, 72)):
    a = t1_indep(I[k], tf, cost, cap); b = T[(T.id == k) & (T.tf == tf) & (T.m == 'T1') & (T.wk == 0)].sort_values('t_in')
    same = len(a) == len(b) and all(x[0] == y and abs(x[2] - z) < 1e-9 for x, y, z in zip(a, b.t_in.values, b.R.values))
    print('獨立重算 T1', k, tf, 'n', len(a), len(b), 'sumR', round(sum(x[2] for x in a), 4), round(float(b.R.sum()), 4), '逐筆相同' if same else '不同!!')
# (b) 不偷看未來：把資料截到六成重跑，截斷點 5 天前就結束的交易要完全一樣
bad = 0; chk = 0
for k in ('EURUSD', 'USDJPY', 'XAUUSD'):
    x = I[k]; m = int(len(x['t']) * 0.6); y = dict(x)
    for f in ('t', 'o', 'h', 'l', 'c', 'v', 'b'): y[f] = x[f][:m]
    tcut = y['t'][-1] - 5 * 86400
    for tf in ('1h', '4h'):
        Bf = make_bars(x, tf); Bt = make_bars(y, tf)
        for code, name, fn in METHODS:
            if code == 'LW' and tf != '1h': continue
            cap = 72 if tf == '1h' else 18
            for wk in (False, True):
                full = [(q['t_in'], q['t_out'], q['d'], round(q['R'], 9)) for q in run_strategy(Bf, fn(Bf, cap=cap), 0.0001, weekend_flat=wk) if q['t_out'] < tcut]
                tr = [(q['t_in'], q['t_out'], q['d'], round(q['R'], 9)) for q in run_strategy(Bt, fn(Bt, cap=cap), 0.0001, weekend_flat=wk) if q['t_out'] < tcut]
                chk += 1; bad += full != tr
print('截斷測試', chk, '組，不一致', bad)
# (c) 細節
fx = T[(T.grp == 'fx') & (T.wk == 0)]
g = fx.groupby(['m', 'tf'], sort=False).agg(n=('R', 'size'), net=('R', 'mean'), gross=('Rg', 'mean'), win=('R', lambda s: (s > 0).mean())).round(3)
g['cost'] = (g['gross'] - g['net']).round(3); print('\nFX 全期（2.8 年）毛／淨：'); print(g.T.to_string())
for wk in (0, 1):
    for grp in ('fx', 'metal'):
        tb = table(T, Bs, grp, wk, minn=100 if grp == 'fx' else 50); print(f'通過數 {grp} 週末前平倉={wk}:', int(tb.PASS.sum()), '／', len(tb), ' C1&C2（兩段都正）:', list((tb[(tb.C1 == 1) & (tb.C2 == 1)].m + tb[(tb.C1 == 1) & (tb.C2 == 1)].tf).values))
mt = T[(T.grp == 'metal') & (T.wk == 0)]
for code, tf in (('T1', '1h'), ('T1', '4h'), ('T2', '1h'), ('KC', '1h'), ('ST', '4h')):
    d = mt[(mt.m == code) & (mt.tf == tf)]
    by = d.groupby(['id', 'per'])['R'].agg(['size', 'mean']).round(3).unstack().to_dict()
    side = d.groupby(['per', 'd'])['R'].agg(['size', 'mean']).round(3)
    top3 = d.R.nlargest(3).sum()
    print(f'\n金屬 {code} {tf}: n={len(d)} 全期平均 {d.R.mean():.3f} 總和 {d.R.sum():.1f}R 其中最賺 3 筆 {top3:.1f}R；拿掉最賺 5% 後 {extop(d.R.values):.3f}')
    print('   依商品', {k: v for k, v in by.items()}); print('   依多空', side.to_dict())
    d2 = d.assign(mon=pd.to_datetime(d.t_in, unit='s').dt.strftime('%Y-%m')); print('   依月份', d2.groupby('mon')['R'].sum().round(1).to_dict())
