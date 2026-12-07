"""Backtest engine for the classic-method screen (1h K-line export).
Conventions
- All indicator values used for a decision on bar t come from bars <= t-1 (stop-type entries / exits)
  or are evaluated at the close of bar t and acted on at the open of bar t+1 (close-type).
- Same bar touching stop and target counts as the stop (same rule as the page's tracker).
- R = net P&L / initial stop distance. Costs: round-trip cost per class (page setting) + overnight funding per night.
"""
import math, numpy as np, pandas as pd, datetime as dt
from kl import closed, NY, TP

# ---------- costs ----------
FUND = {  # per night, fraction of notional: (long, short). Assumptions from IG's published formulas.
    'crypto': (0.0007, 0.0), 'stock': (0.0002, 0.0001), 'etf': (0.0002, 0.0001), 'index': (0.0002, 0.0),
    'metal': (0.00015, 0.0), 'fx': (0.00005, 0.00005), 'cmdty': (0.0001, 0.0001)}

# ---------- bars ----------
def fund_idx(ts):
    """Integer that increases by 1 at every 17:00 New York (IG's 10pm UK cut-off)."""
    d = dt.datetime.fromtimestamp(int(ts), NY)
    return d.toordinal() + (1 if d.hour >= 17 else 0)

def make_bars(x, tf):
    """x: instrument dict (1h). tf in {'1h','4h','1d'}. Weekend-closed bars are dropped first."""
    keep = np.array([not closed(x['cls'], t) for t in x['t']])
    t = x['t'][keep]; o = x['o'][keep]; h = x['h'][keep]; l = x['l'][keep]; c = x['c'][keep]
    fi1 = np.array([fund_idx(v) for v in t])
    if tf == '1h':
        B = dict(t=t, o=o, h=h, l=l, c=c, tfsec=3600)
    else:
        key = (t // 14400) if tf == '4h' else fi1
        df = pd.DataFrame(dict(k=key, t=t, o=o, h=h, l=l, c=c))
        g = df.groupby('k', sort=True)
        B = dict(t=g['t'].first().values, o=g['o'].first().values, h=g['h'].max().values,
                 l=g['l'].min().values, c=g['c'].last().values, tfsec=14400 if tf == '4h' else 86400)
        if tf == '1d':
            B['tlast'] = g['t'].last().values
    n = len(B['t'])
    B['n'] = n; B['cls'] = x['cls']; B['id'] = x['id']; B['tf'] = tf
    B['fi'] = np.array([fund_idx(v) for v in B['t']])
    # bar-end timestamps (for funding count on close exits)
    B['tend'] = (B['tlast'] + 3599) if tf == '1d' else (B['t'] + B['tfsec'] - 1)
    nxt = np.append(B['t'][1:], B['t'][-1] + B['tfsec'])
    gap = nxt - B['t']
    if tf == '1d':
        B['prewk'] = gap >= 2.5 * 86400
    elif x['cls'] == 'crypto':
        B['prewk'] = gap > B['tfsec']          # crypto only pauses over the weekend closure
    else:
        B['prewk'] = (gap - B['tfsec']) >= 40 * 3600
    B['day'] = B['fi'].copy()
    return B

# ---------- indicators ----------
def sma(a, n): return pd.Series(a).rolling(n).mean().values
def ema(a, n): return pd.Series(a).ewm(span=n, adjust=False).mean().values
def rma(a, n):
    """Wilder smoothing seeded with the SMA of the first n values (SMMA)."""
    out = np.full(len(a), np.nan); a = np.asarray(a, float)
    idx = np.where(~np.isnan(a))[0]
    if len(idx) < n: return out
    s = idx[0]
    if s + n > len(a): return out
    out[s + n - 1] = a[s:s + n].mean()
    for i in range(s + n, len(a)):
        out[i] = (out[i - 1] * (n - 1) + a[i]) / n
    return out
def true_range(B):
    pc = np.append(B['c'][0], B['c'][:-1])
    return np.maximum(B['h'], pc) - np.minimum(B['l'], pc)
def prior_max(a, n): return pd.Series(a).rolling(n).max().shift(1).values
def prior_min(a, n): return pd.Series(a).rolling(n).min().shift(1).values
def shift(a, k):
    out = np.full(len(a), np.nan)
    if k <= 0: return np.asarray(a, float).copy()
    out[k:] = a[:-k]; return out
def rsi(c, n):
    d = np.diff(c, prepend=c[0]); up = np.where(d > 0, d, 0.0); dn = np.where(d < 0, -d, 0.0)
    au = rma(up, n); ad = rma(dn, n)
    with np.errstate(divide='ignore', invalid='ignore'):
        r = 100 - 100 / (1 + au / ad)
    r[(ad == 0) & ~np.isnan(au)] = 100.0
    return r
def adx(B, n=14):
    h, l = B['h'], B['l']
    up = np.diff(h, prepend=h[0]); dn = -np.diff(l, prepend=l[0])
    pdm = np.where((up > dn) & (up > 0), up, 0.0); mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = true_range(B); atr = rma(tr, n)
    with np.errstate(divide='ignore', invalid='ignore'):
        pdi = 100 * rma(pdm, n) / atr; mdi = 100 * rma(mdm, n) / atr
        dx = 100 * np.abs(pdi - mdi) / (pdi + mdi)
    dx = np.where(np.isnan(dx), 0.0, dx)
    first = np.where(~np.isnan(atr))[0]
    a = np.full(len(h), np.nan)
    if len(first):
        tmp = dx.copy(); tmp[:first[0]] = np.nan
        a = rma(tmp, n)
    return a, pdi, mdi
def supertrend(B, n=10, mult=3.0):
    h, l, c = B['h'], B['l'], B['c']; atr = rma(true_range(B), n); hl2 = (h + l) / 2
    ub = hl2 + mult * atr; lb = hl2 - mult * atr
    N = len(c); fub = np.full(N, np.nan); flb = np.full(N, np.nan); d = np.zeros(N, int); line = np.full(N, np.nan)
    for i in range(N):
        if np.isnan(atr[i]): continue
        if np.isnan(fub[i - 1]) if i > 0 else True:
            fub[i] = ub[i]; flb[i] = lb[i]; d[i] = 1 if c[i] >= hl2[i] else -1
        else:
            fub[i] = ub[i] if (ub[i] < fub[i - 1] or c[i - 1] > fub[i - 1]) else fub[i - 1]
            flb[i] = lb[i] if (lb[i] > flb[i - 1] or c[i - 1] < flb[i - 1]) else flb[i - 1]
            if d[i - 1] == 1: d[i] = -1 if c[i] < flb[i] else 1
            else: d[i] = 1 if c[i] > fub[i] else -1
        line[i] = flb[i] if d[i] == 1 else fub[i]
    return d, line

# ---------- trade simulation ----------
NAN = float('nan')
def simulate_trade(B, i, d, ep, sp, X, same_bar):
    """Walk forward from entry bar i. Returns (j, exit_price, reason, exit_ts).
    X keys (all optional): chanL/chanS (intrabar exit level arrays, known before the bar),
    trailL/trailS (trailing stop arrays, known before the bar), xL/xS (bool at close -> exit next open),
    tp (target price), maxbars, eod (bool array -> exit at that bar's close)."""
    o, h, l, c, t, tend = B['o'], B['h'], B['l'], B['c'], B['t'], B['tend']; n = B['n']
    chan = X.get('chanL') if d == 1 else X.get('chanS')
    trail = X.get('trailL') if d == 1 else X.get('trailS')
    xc = X.get('xL') if d == 1 else X.get('xS')
    tp = X.get('tp'); maxbars = X.get('maxbars'); eod = X.get('eod')
    j = i
    while j < n:
        stop = sp; why = 'stop'
        if trail is not None and not math.isnan(trail[j]):
            if (d == 1 and trail[j] > stop) or (d == -1 and trail[j] < stop): stop = trail[j]; why = 'trail'
        if chan is not None and not math.isnan(chan[j]):
            if (d == 1 and chan[j] > stop) or (d == -1 and chan[j] < stop): stop = chan[j]; why = 'chan'
        first = (j == i)
        if first and same_bar:
            # entered intrabar: path inside the bar is unknown -> stop only if the bar closes beyond it
            if (d == 1 and c[j] <= stop) or (d == -1 and c[j] >= stop): return j, stop, why, tend[j]
            if tp is not None and ((d == 1 and c[j] >= tp) or (d == -1 and c[j] <= tp)): return j, tp, 'tp', tend[j]
        else:
            if d == 1:
                if o[j] <= stop: return j, o[j], why, t[j]
                if l[j] <= stop: return j, stop, why, t[j]
                if tp is not None and h[j] >= tp: return j, max(tp, o[j]), 'tp', t[j]
            else:
                if o[j] >= stop: return j, o[j], why, t[j]
                if h[j] >= stop: return j, stop, why, t[j]
                if tp is not None and l[j] <= tp: return j, min(tp, o[j]), 'tp', t[j]
        # close-based exits
        if eod is not None and eod[j]: return j, c[j], 'eod', tend[j]
        if maxbars is not None and (j - i + 1) >= maxbars: return j, c[j], 'time', tend[j]
        if xc is not None and xc[j]:
            if j + 1 < n: return j + 1, o[j + 1], 'xclose', t[j + 1]
            return j, c[j], 'end', tend[j]
        j += 1
    return n - 1, c[n - 1], 'end', tend[n - 1]

def trade_R(B, d, ep, sp, xp, t_in, t_out, cost_rt):
    risk = abs(ep - sp)
    nights = max(0, fund_idx(t_out) - fund_idx(t_in))
    fr = FUND[B['cls']][0 if d == 1 else 1]
    gross = d * (xp - ep)
    net = gross - cost_rt * ep - nights * fr * ep
    return net / risk, gross / risk, nights

def run_strategy(B, S, cost_rt, weekend_flat=False):
    """S: strategy spec built by a method function. Returns list of trade dicts."""
    o, h, l, c, t = B['o'], B['h'], B['l'], B['c'], B['t']; n = B['n']
    X = dict(S['exit'])
    if weekend_flat:
        e = X.get('eod'); X['eod'] = B['prewk'] if e is None else (e | B['prewk'])
    typ = S['type']; warm = S['warm']; N = S['N']
    out = []; i = warm; last_win = False; group = S.get('group'); done_group = None
    skip_rule = S.get('skip_after_win', False)
    while i < n - 1:
        if weekend_flat and B['prewk'][i]: i += 1; continue
        if group is not None and done_group == group[i]: i += 1; continue
        d = 0
        if typ == 'stop':
            ll = S['LL'][i]; ls = S['LS'][i]
            hitL = (not math.isnan(ll)) and h[i] > ll; hitS = (not math.isnan(ls)) and l[i] < ls
            if hitL and hitS: i += 1; continue
            if hitL: d = 1; ep = max(o[i], ll)
            elif hitS: d = -1; ep = min(o[i], ls)
            same = True
        else:
            if S['GL'][i]: d = 1
            elif S['GS'][i]: d = -1
            ep = o[i]; same = False
        if d == 0: i += 1; continue
        nprev = N[i - 1]
        if math.isnan(nprev) or nprev <= 0: i += 1; continue
        if 'stopL' in S:
            sp = S['stopL'][i] if d == 1 else S['stopS'][i]
            if math.isnan(sp): i += 1; continue
            dist = max(abs(ep - sp), 0.5 * nprev)
        else:
            dist = max(S['stopdist'][i], 0.5 * nprev)
        sp = ep - d * dist
        Xi = X
        if 'tpL' in S:
            tp = S['tpL'][i] if d == 1 else S['tpS'][i]
            if math.isnan(tp) or (d == 1 and tp <= ep) or (d == -1 and tp >= ep): i += 1; continue
            Xi = dict(X); Xi['tp'] = tp
        j, xp, why, tout = simulate_trade(B, i, d, ep, sp, Xi, same)
        R, Rg, nights = trade_R(B, d, ep, sp, xp, t[i], tout, cost_rt)
        virtual = skip_rule and last_win
        if skip_rule: last_win = (d * (xp - ep)) > 0
        if group is not None: done_group = group[i]
        if not virtual:
            out.append(dict(id=B['id'], cls=B['cls'], tf=B['tf'], i=i, j=j, t_in=int(t[i]), t_out=int(tout), d=d, ep=ep, sp=sp, xp=xp,
                            R=R, Rg=Rg, nights=nights, bars=j - i + 1, why=why))
        i = j if why == 'xclose' else j + 1
    return out

def baseline(B, S, cost_rt, step, weekend_flat=False):
    """Same exit rules, entries at every `step`-th bar open, long and short separately. Returns DataFrame-ready rows."""
    o, t = B['o'], B['t']; n = B['n']; N = S['N']
    X = dict(S['exit'])
    if weekend_flat:
        e = X.get('eod'); X['eod'] = B['prewk'] if e is None else (e | B['prewk'])
    rows = []
    for i in range(S['warm'], n - 1, step):
        if weekend_flat and B['prewk'][i]: continue
        nprev = N[i - 1]
        if math.isnan(nprev) or nprev <= 0: continue
        for d in (1, -1):
            ep = o[i]
            if 'stopL' in S and S.get('base_stop') is not None:
                sp0 = S['base_stop'][0][i] if d == 1 else S['base_stop'][1][i]
                if math.isnan(sp0): continue
                dist = max(abs(ep - sp0), 0.5 * nprev)
            elif 'stopdist' in S:
                sd = S['stopdist'][i]
                if math.isnan(sd): continue
                dist = max(sd, 0.5 * nprev)
            else:
                dist = 2 * nprev
            sp = ep - d * dist
            Xi = X
            if S.get('base_tp') is not None:
                tp = S['base_tp'][0][i] if d == 1 else S['base_tp'][1][i]
                if math.isnan(tp) or (d == 1 and tp <= ep) or (d == -1 and tp >= ep): continue
                Xi = dict(X); Xi['tp'] = tp
            j, xp, why, tout = simulate_trade(B, i, d, ep, sp, Xi, False)
            R, Rg, nights = trade_R(B, d, ep, sp, xp, t[i], tout, cost_rt)
            rows.append((int(t[i]), d, R))
    return rows
