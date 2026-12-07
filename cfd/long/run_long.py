# 第 2 項：12 種著名方法在「10 個貨幣對（約 2.8 年）＋ 黃金、白銀（Binance 永續，約 1 年）」上重測。
# 規則、參數、成本算法和 2026-11-18 第一輪完全相同（engine.py／methods.py 原樣）；只換資料。
import sys, time, pickle, numpy as np, pandas as pd
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
from methods import *
from prep import load
folder, out = sys.argv[1], sys.argv[2]
mult = float(sys.argv[3]) if len(sys.argv) > 3 else 1.0
COST = {'fx': 0.00006, 'metal': 0.00012}          # 設定頁的類別來回成本（0.006%、0.012%）
rep, I = load(folder)
FX = ['EURUSD', 'GBPUSD', 'USDJPY', 'AUDUSD', 'USDCAD', 'USDCHF', 'NZDUSD', 'EURJPY', 'EURGBP', 'GBPJPY']
MET = ['XAUUSD', 'XAGUSD']
CAP = {'1h': 72, '4h': 18}
def span(ids):
    a = min(I[k]['t'][0] for k in ids); b = max(I[k]['t'][-1] for k in ids); return a, b, int(a + 0.7 * (b - a))
cuts = {'fx': span(FX), 'metal': span(MET)}
trades = []; base = []; t0 = time.time()
for grp, ids in (('fx', FX), ('metal', MET)):
    for k in ids:
        x = I[k]; cost = COST[x['cls']] * mult
        for tf in ('1h', '4h'):
            B = make_bars(x, tf)
            for code, name, fn in METHODS:
                if code == 'LW' and tf != '1h': continue
                S = fn(B, cap=CAP[tf])
                for wk in (False, True):
                    for q in run_strategy(B, S, cost, weekend_flat=wk):
                        q.update(m=code, grp=grp, wk=int(wk)); trades.append(q)
                step = 4 if tf == '1h' else 1
                for (tt, d, R) in baseline(B, S, cost, step):
                    base.append((code, grp, k, tf, tt, d, R))
T = pd.DataFrame(trades); Bs = pd.DataFrame(base, columns=['m', 'grp', 'id', 'tf', 't', 'd', 'R'])
T['per'] = np.where(T.t_in < T.grp.map(lambda g: cuts[g][2]), 'train', 'valid')
Bs['per'] = np.where(Bs.t < Bs.grp.map(lambda g: cuts[g][2]), 'train', 'valid')
pickle.dump(dict(T=T, B=Bs, cuts=cuts, mult=mult), open(out, 'wb'))
print('trades', len(T), 'baseline rows', len(Bs), 'sec', round(time.time() - t0, 1), 'cuts', {g: [pd.Timestamp(v, unit='s').strftime('%Y-%m-%d') for v in c] for g, c in cuts.items()})
