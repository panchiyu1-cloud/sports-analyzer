import sys, pickle, json, numpy as np, pandas as pd
pd.set_option('display.width', 250); pd.set_option('display.max_columns', 60); pd.set_option('display.max_rows', 400)
rng = np.random.default_rng(5)
def extop(r, frac=0.05, mn=3):
    r = np.sort(np.asarray(r))[::-1]; k = max(mn, int(np.ceil(len(r) * frac)))
    return r[k:].mean() if len(r) > k else np.nan
def consec(df):
    r = df.sort_values('t_out')['R'].values; mx = cur = 0
    for v in r:
        cur = cur + 1 if v <= 0 else 0; mx = max(mx, cur)
    return mx
def maxdd(df):
    r = df.sort_values('t_out')['R'].values; cs = np.cumsum(r); pk = np.maximum.accumulate(np.maximum(cs, 0)); return float((pk - cs).max()) if len(r) else 0.0
def wkboot(df, B=2000):
    if len(df) < 20: return (np.nan, np.nan)
    wk = (df['t_in'] // (7 * 86400)).values; g = df.groupby(wk)['R'].agg(['sum', 'count']).values; n = len(g)
    if n < 4: return (np.nan, np.nan)
    out = []
    for _ in range(B):
        s = g[rng.integers(0, n, n)].sum(axis=0)
        if s[1] > 0: out.append(s[0] / s[1])
    return tuple(np.percentile(out, [2.5, 97.5]))
def stat(df):
    if len(df) == 0: return dict(n=0)
    R = df['R'].values
    return dict(n=len(R), win=(R > 0).mean() * 100, avg=R.mean(), gross=df['Rg'].mean(), ext=extop(R), ext1=extop(R, 0.01, 1), hold=(df['t_out'] - df['t_in']).mean() / 3600, consec=consec(df), dd=maxdd(df))
def table(T, Bs, grp, wk=0, minn=100):
    rows = []
    for (m, tf), d in T[(T.grp == grp) & (T.wk == wk)].groupby(['m', 'tf'], sort=False):
        tr = stat(d[d.per == 'train']); va = stat(d[d.per == 'valid'])
        b = Bs[(Bs.grp == grp) & (Bs.m == m) & (Bs.tf == tf)]; bl = b.groupby(['per', 'd'])['R'].mean()
        bv = max(bl.get(('valid', 1), np.nan), bl.get(('valid', -1), np.nan))
        lo, hi = wkboot(d[d.per == 'valid']); lo2, hi2 = wkboot(d[d.per == 'train'])
        c0 = va['n'] >= minn; c1 = va.get('avg', -1) > 0; c2 = tr.get('avg', -1) > 0; c3 = va.get('ext', -1) >= 0; c4 = va.get('avg', -9) > bv
        rows.append(dict(m=m, tf=tf, n_tr=tr['n'], avg_tr=tr.get('avg'), lo_tr=lo2, hi_tr=hi2, win_tr=tr.get('win'), n_va=va['n'], avg_va=va.get('avg'), lo=lo, hi=hi, win_va=va.get('win'),
                         gross_va=va.get('gross'), ext1_va=va.get('ext1'), ext5_va=va.get('ext'), bL_va=bl.get(('valid', 1), np.nan), bS_va=bl.get(('valid', -1), np.nan),
                         hold_h=va.get('hold'), consec=va.get('consec'), dd=va.get('dd'), C1=int(c1), C2=int(c2), C3=int(c3), C4=int(c4), PASS=int(c0 and c1 and c2 and c3 and c4)))
    return pd.DataFrame(rows)
if __name__ == '__main__':
    D = pickle.load(open(sys.argv[1], 'rb')); T = D['T']; Bs = D['B']; res = {}
    for grp in ('fx', 'metal'):
        for wk in (0, 1):
            tb = table(T, Bs, grp, wk, minn=100 if grp == 'fx' else 50)
            res[f'{grp}_wk{wk}'] = json.loads(tb.round(4).to_json(orient='records'))
            if wk == 0 or '--all' in sys.argv:
                print(f'\n===== {grp} weekend_flat={wk} (cost x{D["mult"]})')
                print(tb.drop(columns=['lo_tr', 'hi_tr', 'gross_va', 'win_tr']).round(3).to_string(index=False))
    if len(sys.argv) > 2 and not sys.argv[2].startswith('--'): json.dump(res, open(sys.argv[2], 'w'), ensure_ascii=False, indent=1)
