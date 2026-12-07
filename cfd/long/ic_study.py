# 第 1 項：alphalens 做法 —— 檢驗「分數／機率／評級／門檻」和交易結果的關係
# 用法: python3 -I ic_study.py <sim_backtest.json> <out.json>
import json, sys, math
import numpy as np, pandas as pd
from scipy import stats

src, out = sys.argv[1], sys.argv[2]
d = json.load(open(src))
cols = d['meta']['tradeCols']
TZ = 8 * 3600
rng = np.random.default_rng(20261207)

def frame(run):
    df = pd.DataFrame(run['trades'], columns=cols)
    df['day'] = pd.to_datetime(df['open'] + TZ, unit='s').dt.strftime('%Y-%m-%d')
    df['week'] = pd.to_datetime(df['open'] + TZ, unit='s').dt.to_period('W-SUN').astype(str)
    df['hour'] = ((df['open'] + TZ) // 3600) % 24
    df['win'] = (df['pnl'] > 0).astype(int)
    df['edge'] = (df['prob'] - 0.5).abs()
    return df

def spearman(x, y):
    if len(x) < 8 or np.std(x) == 0 or np.std(y) == 0: return float('nan')
    return float(stats.spearmanr(x, y).statistic)

def _day_idx(df):
    codes, _ = pd.factorize(df['day'].values)
    return [np.flatnonzero(codes == k) for k in range(codes.max() + 1)]

def boot_ic(df, f, y, B=1500):
    idx = _day_idx(df); x = df[f].values.astype(float); yy = df[y].values.astype(float); n = len(idx); vals = []
    for _ in range(B):
        ii = np.concatenate([idx[k] for k in rng.integers(0, n, n)])
        v = spearman(x[ii], yy[ii])
        if v == v: vals.append(v)
    return [float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))]

def boot_mean(df, y, B=4000):
    days = df['day'].unique(); sums = df.groupby('day')[y].agg(['sum', 'count'])
    S = sums['sum'].values; C = sums['count'].values; n = len(days); vals = []
    for _ in range(B):
        i = rng.integers(0, n, n); vals.append(S[i].sum() / max(1, C[i].sum()))
    return [float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))]

def ic_block(df, f, y):
    ic = spearman(df[f].values, df[y].values)
    wk = df.groupby('week').apply(lambda g: spearman(g[f].values, g[y].values) if len(g) >= 15 else float('nan'), include_groups=False).dropna()
    return dict(n=int(len(df)), ic=round(ic, 4), ci=[round(v, 4) for v in boot_ic(df, f, y)],
                weeks=int(len(wk)), wk_mean=round(float(wk.mean()), 4), wk_std=round(float(wk.std(ddof=1)), 4),
                wk_ir=round(float(wk.mean() / wk.std(ddof=1)), 3) if len(wk) > 2 else None,
                wk_pos=int((wk > 0).sum()),
                wk_t=round(float(wk.mean() / (wk.std(ddof=1) / math.sqrt(len(wk)))), 2) if len(wk) > 2 else None)

def qtable(df, f, q=5):
    try: b = pd.qcut(df[f].rank(method='first'), q, labels=False)
    except Exception: return []
    rows = []
    for k, g in df.groupby(b):
        rows.append(dict(q=int(k) + 1, lo=round(float(g[f].min()), 4), hi=round(float(g[f].max()), 4), n=int(len(g)),
                         r=round(float(g['r'].mean()), 3), rNet=round(float(g['rNet'].mean()), 3),
                         win=round(float(g['win'].mean()), 3), mfe=round(float(g['mfe'].mean()), 3),
                         reach1=round(float((g['mfe'] >= 1).mean()), 3)))
    return rows

def spread(df, f, y='rNet', B=1500):
    b = pd.qcut(df[f].rank(method='first'), 5, labels=False).values; yy = df[y].values.astype(float)
    pt = float(yy[b == 4].mean() - yy[b == 0].mean())
    idx = _day_idx(df); n = len(idx); vals = []
    for _ in range(B):
        ii = np.concatenate([idx[k] for k in rng.integers(0, n, n)])
        bb = b[ii]; v = yy[ii]
        if (bb == 4).any() and (bb == 0).any(): vals.append(v[bb == 4].mean() - v[bb == 0].mean())
    return dict(top_minus_bottom=round(pt, 3), ci=[round(float(np.percentile(vals, 2.5)), 3), round(float(np.percentile(vals, 97.5)), 3)])

def grp(df, key):
    o = {}
    for k, g in df.groupby(key):
        o[str(k)] = dict(n=int(len(g)), r=round(float(g['r'].mean()), 3), rNet=round(float(g['rNet'].mean()), 3),
                         ci=[round(v, 3) for v in boot_mean(g, 'rNet', 2000)] if len(g) >= 30 else None,
                         win=round(float(g['win'].mean()), 3))
    return o

res = {}
for run in d['runs']:
    if run['key'] not in ('rule', 'slow', 'nocost'): continue
    df = frame(run); mid = df['open'].sort_values().iloc[len(df) // 2]
    h1, h2 = df[df['open'] < mid], df[df['open'] >= mid]
    R = dict(n=int(len(df)), mean_r=round(float(df['r'].mean()), 4), mean_rNet=round(float(df['rNet'].mean()), 4),
             mean_rNet_ci=[round(v, 3) for v in boot_mean(df, 'rNet')])
    for f in ('score', 'prob', 'edge'):
        R[f] = dict(all_r=ic_block(df, f, 'r'), all_mfe=ic_block(df, f, 'mfe'),
                    half1=round(spearman(h1[f].values, h1['r'].values), 4), half2=round(spearman(h2[f].values, h2['r'].values), 4),
                    by_cls={k: dict(n=int(len(g)), ic=round(spearman(g[f].values, g['r'].values), 3)) for k, g in df.groupby('cls')},
                    quint=qtable(df, f), spread=spread(df, f))
    R['grade'] = grp(df, 'grade'); R['gate'] = grp(df, 'gate'); R['dir'] = grp(df, 'dir'); R['type'] = grp(df, 'type')
    R['grade_half'] = {'h1': grp(h1, 'grade'), 'h2': grp(h2, 'grade')}
    R['gate_half'] = {'h1': grp(h1, 'gate'), 'h2': grp(h2, 'gate')}
    R['dir_half'] = {'h1': grp(h1, 'dir'), 'h2': grp(h2, 'dir')}
    # 評分 70 以上 vs 55-69
    df['band'] = pd.cut(df['score'], [0, 59, 64, 69, 74, 200], labels=['55-59', '60-64', '65-69', '70-74', '75+'])
    R['band'] = grp(df, 'band')
    res[run['key']] = R
json.dump(res, open(out, 'w'), ensure_ascii=False, indent=1)

def p(*a): print(*a)
for k, R in res.items():
    p('=====', k, 'n', R['n'], 'mean r', R['mean_r'], 'rNet', R['mean_rNet'], R['mean_rNet_ci'])
    for f in ('score', 'prob', 'edge'):
        a = R[f]['all_r']; m = R[f]['all_mfe']
        p(f"[{f}] IC(r)={a['ic']} CI{a['ci']} | 週IC 平均{a['wk_mean']} 標準差{a['wk_std']} IR{a['wk_ir']} t{a['wk_t']} 正{a['wk_pos']}/{a['weeks']} | IC(mfe)={m['ic']} CI{m['ci']} | 前半{R[f]['half1']} 後半{R[f]['half2']}")
        p('   分類別', R[f]['by_cls'])
        for q in R[f]['quint']: p('   ', q)
        p('   最高組-最低組(rNet)', R[f]['spread'])
    for g in ('grade', 'band', 'gate', 'dir', 'type', 'grade_half', 'gate_half', 'dir_half'): p(g, json.dumps(R[g], ensure_ascii=False))
