# 第 3 項：quantstats 式的績效報告 + 第 1 項補充（門檻、進場方式的差距與區間）
# 用法: python3 -I perf_report.py <sim_backtest.json> <out.json>
import json, sys, math
import numpy as np, pandas as pd
src, out = sys.argv[1], sys.argv[2]
d = json.load(open(src)); cols = d['meta']['tradeCols']; TZ = 8 * 3600
rng = np.random.default_rng(7)

def streaks(w):
    bw = bl = cw = cl = 0
    for x in w:
        if x: cw += 1; cl = 0
        else: cl += 1; cw = 0
        bw = max(bw, cw); bl = max(bl, cl)
    return bw, bl

def dd_stats(eq):
    eq = np.asarray(eq, float); peak = np.maximum.accumulate(eq); dd = eq / peak - 1
    i = int(dd.argmin()); j = int(np.argmax(eq[:i + 1])) if i > 0 else 0
    # 最長水下天數
    under = 0; longest = 0
    for k in range(len(eq)):
        under = under + 1 if eq[k] < peak[k] - 1e-9 else 0
        longest = max(longest, under)
    return float(dd.min()), j, i, longest

def diff_ci(df, mask, y='rNet', B=3000):
    codes, _ = pd.factorize(df['day'].values); idx = [np.flatnonzero(codes == k) for k in range(codes.max() + 1)]
    v = df[y].values.astype(float); m = mask.values; n = len(idx); vals = []
    pt = v[m].mean() - v[~m].mean()
    for _ in range(B):
        ii = np.concatenate([idx[k] for k in rng.integers(0, n, n)])
        a, b = v[ii][m[ii]], v[ii][~m[ii]]
        if len(a) and len(b): vals.append(a.mean() - b.mean())
    return round(float(pt), 3), [round(float(np.percentile(vals, 2.5)), 3), round(float(np.percentile(vals, 97.5)), 3)]

res = {}
for run in d['runs']:
    df = pd.DataFrame(run['trades'], columns=cols).sort_values('close').reset_index(drop=True)
    df['day'] = pd.to_datetime(df['open'] + TZ, unit='s').dt.strftime('%Y-%m-%d')
    daily = pd.DataFrame(run['daily'], columns=['d', 'eq']); eq = daily['eq'].values
    ret = eq[1:] / eq[:-1] - 1
    mdd, pk_i, tr_i, underwater = dd_stats(eq)
    # 逐筆的資產曲線（比每日收盤更細）
    eq_t = np.concatenate([[run['start']], df['balAfter'].values]); mdd_t, _, _, _ = dd_stats(eq_t)
    wins = df[df['pnl'] > 0]['pnl']; losses = df[df['pnl'] <= 0]['pnl']
    pf = wins.sum() / abs(losses.sum()) if losses.sum() != 0 else float('nan')
    payoff = wins.mean() / abs(losses.mean())
    wr = len(wins) / len(df); be = 1 / (1 + payoff)
    sw, sl = streaks((df['pnl'] > 0).values)
    r = df['rNet'].values
    # 以日為單位重抽的平均 R 區間
    S = df.groupby('day')['rNet'].agg(['sum', 'count']); n = len(S); bs = []
    for _ in range(4000):
        i = rng.integers(0, n, n); bs.append(S['sum'].values[i].sum() / S['count'].values[i].sum())
    ci = [float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))]
    p_pos = float((np.array(bs) > 0).mean())
    top5 = float(np.sort(df['pnl'].values)[-5:].sum()); top10 = float(np.sort(df['pnl'].values)[-10:].sum())
    sd = ret.std(ddof=1); down = ret[ret < 0]
    sharpe = ret.mean() / sd * math.sqrt(365) if sd > 0 else float('nan')
    sortino = ret.mean() / math.sqrt((np.minimum(ret, 0) ** 2).mean()) * math.sqrt(365)
    days = len(eq) - 1; tot = eq[-1] / eq[0] - 1
    daily['m'] = daily['d'].str[:7]; mon = daily.groupby('m')['eq'].agg(['first', 'last'])
    # 月報酬用上月底到本月底
    mret = {}; prev = eq[0]
    for m_, g in daily.groupby('m'):
        mret[m_] = round(float(g['eq'].iloc[-1] / prev - 1), 4); prev = g['eq'].iloc[-1]
    kelly = wr - (1 - wr) / payoff
    # 重抽「日」模擬 60 個交易日：用每日 R 總和、每筆風險 2%（複利）看結果分布
    dayR = df.groupby('day')['rNet'].sum().values; sims = []; ruin = 0; dd50 = 0
    for _ in range(5000):
        seq = dayR[rng.integers(0, len(dayR), len(dayR))]
        e = 1.0; pk = 1.0; worst = 0
        for x in seq:
            e *= max(0.0, 1 + 0.02 * x); pk = max(pk, e); worst = min(worst, e / pk - 1)
        sims.append(e); dd50 += worst <= -0.5
    sims = np.array(sims)
    R = dict(name=run['name'], n=int(len(df)), total_ret=round(float(tot), 4), end=float(eq[-1]),
             max_dd_daily=round(mdd, 4), dd_from=daily['d'][pk_i], dd_to=daily['d'][tr_i], max_dd_trade=round(float(mdd_t), 4),
             underwater_days=int(underwater), days=int(days),
             sharpe=round(float(sharpe), 2), sortino=round(float(sortino), 2), vol_ann=round(float(sd * math.sqrt(365)), 3),
             calmar=round(float(((1 + tot) ** (365 / days) - 1) / abs(mdd)), 2),
             win_rate=round(wr, 4), payoff=round(float(payoff), 3), breakeven_wr=round(float(be), 4), profit_factor=round(float(pf), 3),
             avg_rNet=round(float(r.mean()), 4), avg_rNet_ci=[round(ci[0], 3), round(ci[1], 3)], p_mean_gt0=round(p_pos, 3),
             median_r=round(float(np.median(r)), 3), r_sd=round(float(r.std(ddof=1)), 3), r_skew=round(float(pd.Series(r).skew()), 2),
             best_r=round(float(r.max()), 2), worst_r=round(float(r.min()), 2),
             max_win_streak=int(sw), max_loss_streak=int(sl),
             best_day=round(float(ret.max()), 4), worst_day=round(float(ret.min()), 4), up_days=int((ret > 0).sum()), down_days=int((ret < 0).sum()),
             top5_pnl=round(top5, 2), top10_pnl=round(top10, 2), net_pnl=round(float(df['pnl'].sum()), 2), gross_win=round(float(wins.sum()), 2), gross_loss=round(float(losses.sum()), 2),
             cost_total=round(float(df['cost'].sum()), 2), kelly=round(float(kelly), 4), monthly=mret,
             mc=dict(p_loss=round(float((sims < 1).mean()), 3), p5=round(float(np.percentile(sims, 5) - 1), 3), p50=round(float(np.percentile(sims, 50) - 1), 3),
                     p95=round(float(np.percentile(sims, 95) - 1), 3), p_dd50=round(dd50 / 5000, 3)))
    g = diff_ci(df, df['gate'] == 1); t = diff_ci(df, df['type'] == 'm'); s = diff_ci(df, df['dir'] == -1)
    R['gate_pass_minus_fail'] = dict(diff=g[0], ci=g[1]); R['market_minus_limit'] = dict(diff=t[0], ci=t[1]); R['short_minus_long'] = dict(diff=s[0], ci=s[1])
    sc = pd.Series(df['score']).rank().corr(pd.Series(df['r']).rank()); pr = pd.Series(df['prob']).rank().corr(pd.Series(df['r']).rank())
    R['ic_score'] = round(float(sc), 3); R['ic_prob'] = round(float(pr), 3)
    both = df[(df['gate'] == 1) & (df['type'] == 'm')]
    R['gate_and_market'] = dict(n=int(len(both)), rNet=round(float(both['rNet'].mean()), 3))
    res[run['key']] = R
json.dump(res, open(out, 'w'), ensure_ascii=False, indent=1)
keys = ['n', 'total_ret', 'max_dd_daily', 'max_dd_trade', 'underwater_days', 'sharpe', 'sortino', 'calmar', 'win_rate', 'payoff', 'breakeven_wr', 'profit_factor', 'avg_rNet', 'avg_rNet_ci', 'p_mean_gt0', 'median_r', 'r_skew', 'max_loss_streak', 'max_win_streak', 'best_day', 'worst_day', 'up_days', 'down_days', 'top5_pnl', 'top10_pnl', 'net_pnl', 'gross_win', 'cost_total', 'kelly', 'ic_score', 'ic_prob']
for k, R in res.items():
    print('=====', k, R['name']); print('  ', {x: R[x] for x in keys}); print('   dd', R['dd_from'], '→', R['dd_to'], 'monthly', R['monthly'], 'mc', R['mc'])
    print('   gate', R['gate_pass_minus_fail'], 'mkt-lim', R['market_minus_limit'], 'short-long', R['short_minus_long'], 'gate&mkt', R['gate_and_market'])
