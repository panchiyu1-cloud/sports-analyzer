# 用 12/7 回測的 Python 引擎（原樣）產生對照答案：海龜一號 1 小時、最多 72 根、金屬成本 0.012%
import sys, json, math, numpy as np
import os; sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'long'))  # 12/7 的回測引擎在 cfd/long/
from methods import *
from prep import load
rep, I = load(sys.argv[1]); out = {}
for k in ('XAUUSD', 'XAGUSD'):
    x = I[k]; B = make_bars(x, '1h'); S = turtle1(B, cap=72); tr = run_strategy(B, S, 0.00012)
    n = B['n']; fromT = int(B['t'][400]); toT = int(B['t'][3000]); i0 = max(next(i for i in range(n) if B['t'][i] >= fromT), 23)
    X = dict(S['exit']); N = S['N']; rows = {1: [], -1: []}
    for i in range(i0, n - 1, 4):
        if B['t'][i] > toT: break
        nprev = N[i - 1]
        if math.isnan(nprev) or nprev <= 0: continue
        for d in (1, -1):
            ep = B['o'][i]; dist = max(S['stopdist'][i], 0.5 * nprev); sp = ep - d * dist
            j, xp, why, tout = simulate_trade(B, i, d, ep, sp, X, False)
            if why == 'end': continue
            R, Rg, nights = trade_R(B, d, ep, sp, xp, B['t'][i], tout, 0.00012); rows[d].append(R)
    out[k] = dict(n_raw=len(x['t']), n_kept=int(n), first=int(B['t'][0]), last=int(B['t'][-1]), N_at={str(i): float(N[i]) for i in (19, 100, 1000, n - 1)},
                  trades=[dict(t=q['t_in'], tOut=q['t_out'], d=q['d'], ep=q['ep'], sp=q['sp'], xp=q['xp'], R=q['R'], Rg=q['Rg'], nights=q['nights'], bars=q['bars'], why=q['why']) for q in tr],
                  base=dict(fromT=fromT, toT=toT, long=[len(rows[1]), float(np.mean(rows[1]))], short=[len(rows[-1]), float(np.mean(rows[-1]))]),
                  raw=[[int(t), float(o), float(h), float(l), float(c)] for t, o, h, l, c in zip(x['t'], x['o'], x['h'], x['l'], x['c'])])
    print(k, 'raw', len(x['t']), 'kept', n, 'trades', len(tr), 'end', sum(1 for q in tr if q['why'] == 'end'), 'avg R', round(float(np.mean([q['R'] for q in tr])), 4), 'base', out[k]['base']['long'], out[k]['base']['short'])
json.dump(out, open(sys.argv[2], 'w'))
