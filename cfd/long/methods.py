"""Classic methods, mechanised. s = lookback scale (1 = published numbers), m = protective-stop multiple of N (ATR20)."""
import math, numpy as np, pandas as pd
from engine import *

def L(n, s): return max(2, int(round(n * s)))
def prev(a):
    out = np.zeros(len(a), bool); out[1:] = a[:-1]; return out
def fresh(a):
    """True at t when a[t] is True and a[t-1] is False."""
    a = np.asarray(a, bool); out = a.copy(); out[1:] = a[1:] & ~a[:-1]; out[0] = False; return out
def capx(X, cap):
    if cap: X['maxbars'] = cap
    return X
def Nof(B): return rma(true_range(B), 20)

def turtle(B, ne, nx, s=1.0, m=2.0, cap=None, skip=False):
    N = Nof(B); ne = L(ne, s); nx = L(nx, s)
    return dict(type='stop', warm=max(ne, 21) + 2, N=N, LL=prior_max(B['h'], ne), LS=prior_min(B['l'], ne),
                stopdist=m * shift(N, 1), skip_after_win=skip,
                exit=capx(dict(chanL=prior_min(B['l'], nx), chanS=prior_max(B['h'], nx)), cap))
def turtle1(B, s=1.0, m=2.0, cap=None): return turtle(B, 20, 10, s, m, cap, True)
def turtle2(B, s=1.0, m=2.0, cap=None): return turtle(B, 55, 20, s, m, cap, False)

def _cross_system(B, up, valid, s, m, cap, warm):
    N = Nof(B); up = np.asarray(up, bool) & valid; dn = (~np.asarray(up, bool)) & valid
    cu = fresh(up) & prev(valid); cd = fresh(dn) & prev(valid)
    return dict(type='open', warm=warm, N=N, GL=prev(cu), GS=prev(cd), stopdist=m * shift(N, 1),
                exit=capx(dict(xL=dn, xS=up), cap))
def ma_cross(B, s=1.0, m=2.0, cap=None):
    f = L(5, s); sl = L(20, s); a = sma(B['c'], f); b = sma(B['c'], sl)
    return _cross_system(B, a > b, ~np.isnan(b), s, m, cap, sl + 22)
def macd(B, s=1.0, m=2.0, cap=None):
    c = B['c']; mac = ema(c, L(12, s)) - ema(c, L(26, s)); sig = ema(mac, L(9, s))
    valid = np.arange(len(c)) > L(26, s) * 3
    return _cross_system(B, mac > sig, valid, s, m, cap, L(26, s) * 3 + 22)

def alligator(B, s=1.0, m=2.0, cap=None):
    h, l, c = B['h'], B['l'], B['c']; n = B['n']; N = Nof(B); med = (h + l) / 2
    jaw = shift(rma(med, L(13, s)), L(8, s)); teeth = shift(rma(med, L(8, s)), L(5, s)); lips = shift(rma(med, L(5, s)), L(3, s))
    AU = np.full(n, np.nan); AD = np.full(n, np.nan); au = ad = float('nan')
    for t in range(n):
        if not math.isnan(au) and h[t] > au: au = float('nan')
        if not math.isnan(ad) and l[t] < ad: ad = float('nan')
        k = t - 2
        if k >= 2:
            if h[k] > h[k - 1] and h[k] > h[k - 2] and h[k] > h[k + 1] and h[k] > h[k + 2]: au = h[k]
            if l[k] < l[k - 1] and l[k] < l[k - 2] and l[k] < l[k + 1] and l[k] < l[k + 2]: ad = l[k]
        AU[t] = au; AD[t] = ad
    with np.errstate(invalid='ignore'):
        okL = (lips > teeth) & (teeth > jaw) & (AU > teeth); okS = (lips < teeth) & (teeth < jaw) & (AD < teeth)
        xL = c < teeth; xS = c > teeth
    LL = np.where(prev(okL), shift(AU, 1), np.nan); LS = np.where(prev(okS), shift(AD, 1), np.nan)
    return dict(type='stop', warm=L(13, s) + L(8, s) + 25, N=N, LL=LL, LS=LS, stopdist=m * shift(N, 1),
                exit=capx(dict(xL=xL, xS=xS), cap))

def supertrend_sys(B, s=1.0, m=2.0, cap=None):
    N = Nof(B); d, line = supertrend(B, L(10, s), 3.0 * m / 2.0)
    up = d == 1; dn = d == -1
    GL = prev(fresh(up)); GS = prev(fresh(dn)); pl = shift(line, 1)
    trailL = np.where(prev(up), pl, np.nan); trailS = np.where(prev(dn), pl, np.nan)
    return dict(type='open', warm=L(10, s) + 25, N=N, GL=GL, GS=GS, stopL=trailL, stopS=trailS,
                exit=capx(dict(xL=dn, xS=up, trailL=trailL, trailS=trailS), cap))

def keltner(B, s=1.0, m=2.0, cap=None):
    c = B['c']; N = Nof(B); mid = ema(c, L(20, s)); band = 2 * rma(true_range(B), L(10, s))
    with np.errstate(invalid='ignore'):
        ab = c > mid + band; be = c < mid - band; xL = c < mid; xS = c > mid
    return dict(type='open', warm=L(20, s) * 3 + 22, N=N, GL=prev(fresh(ab)), GS=prev(fresh(be)), stopdist=m * shift(N, 1),
                exit=capx(dict(xL=xL, xS=xS), cap))

def bollinger_rev(B, s=1.0, m=2.0, cap=None):
    c = B['c']; N = Nof(B); n = L(20, s); mid = sma(c, n); sd = pd.Series(c).rolling(n).std(ddof=0).values
    with np.errstate(invalid='ignore'):
        be = c < mid - 2 * sd; ab = c > mid + 2 * sd; xL = c >= mid; xS = c <= mid
    return dict(type='open', warm=n + 22, N=N, GL=prev(fresh(be)), GS=prev(fresh(ab)), stopdist=m * shift(N, 1),
                exit=capx(dict(xL=xL, xS=xS), cap))

def rsi2(B, s=1.0, m=2.0, cap=None):
    c = B['c']; N = Nof(B); tr = sma(c, L(200, s)); fa = sma(c, max(3, L(5, s))); r = rsi(c, 2)
    with np.errstate(invalid='ignore'):
        gl = (c > tr) & (r < 10); gs = (c < tr) & (r > 90); xL = c > fa; xS = c < fa
    return dict(type='open', warm=L(200, s) + 5, N=N, GL=prev(gl), GS=prev(gs), stopdist=m * shift(N, 1),
                exit=capx(dict(xL=xL, xS=xS), cap))

def turtle_soup(B, s=1.0, m=2.0, cap=None):
    h, l, c = B['h'], B['l'], B['c']; n = B['n']; N = Nof(B); ne = L(20, s)
    pl = prior_min(l, ne); ph = prior_max(h, ne)
    sL = np.zeros(n, bool); sS = np.zeros(n, bool)
    for t in range(ne, n):
        if l[t] < pl[t] and c[t] > pl[t]:
            w = l[t - ne:t]; k = len(w) - 1 - int(np.argmin(w[::-1]))      # last occurrence of the previous low
            if (ne - 1 - k) >= 3: sL[t] = True
        if h[t] > ph[t] and c[t] < ph[t]:
            w = h[t - ne:t]; k = len(w) - 1 - int(np.argmax(w[::-1]))
            if (ne - 1 - k) >= 3: sS[t] = True
    buf = 0.05 * N
    stopL = shift(l - buf, 1); stopS = shift(h + buf, 1)
    mb = max(2, L(6, s)); mb = min(mb, cap) if cap else mb
    return dict(type='open', warm=ne + 25, N=N, GL=prev(sL), GS=prev(sS), stopL=stopL, stopS=stopS, base_stop=(stopL, stopS),
                exit=dict(maxbars=mb))

def holy_grail(B, s=1.0, m=2.0, cap=None):
    h, l, c = B['h'], B['l'], B['c']; N = Nof(B); A, pdi, mdi = adx(B, 14); e = ema(c, L(20, s))
    with np.errstate(invalid='ignore'):
        tl = (A > 30) & (pdi > mdi) & (l <= e); ts = (A > 30) & (mdi > pdi) & (h >= e)
    buf = 0.05 * N
    LL = np.where(prev(tl), shift(h, 1), np.nan); LS = np.where(prev(ts), shift(l, 1), np.nan)
    stopL = shift(l - buf, 1); stopS = shift(h + buf, 1)
    tpL = prior_max(h, 20); tpS = prior_min(l, 20)
    return dict(type='stop', warm=L(20, s) * 3 + 45, N=N, LL=LL, LS=LS, stopL=stopL, stopS=stopS, tpL=tpL, tpS=tpS,
                base_stop=(stopL, stopS), base_tp=(tpL, tpS), exit=capx(dict(), cap))

def lw_breakout(B, s=1.0, m=2.0, cap=None):
    """Larry Williams volatility breakout on 1h bars: day open +/- k * previous day's range. k = 0.5 * s."""
    o, h, l = B['o'], B['h'], B['l']; n = B['n']; N = Nof(B); day = B['day']; kf = 0.5 * s
    df = pd.DataFrame(dict(d=day, o=o, h=h, l=l)); g = df.groupby('d', sort=True)
    D = pd.DataFrame(dict(O=g['o'].first(), H=g['h'].max(), Lo=g['l'].min(), nb=g['o'].size()))
    D['R'] = (D['H'] - D['Lo']).shift(1); D.loc[D['nb'].shift(1) < 6, 'R'] = np.nan
    O = D['O'].reindex(day).values; R = D['R'].reindex(day).values
    up = O + kf * R; dn = O - kf * R
    last = np.append(day[1:] != day[:-1], True)
    return dict(type='stop', warm=30, N=N, LL=up, LS=dn, stopL=dn, stopS=up, group=day, exit=dict(eod=last))

METHODS = [
    ('T1', '海龜一號（20 突破／10 出場）', turtle1), ('T2', '海龜二號（55 突破／20 出場）', turtle2),
    ('AL', '鱷魚＋碎形突破', alligator), ('MA', '雙均線交叉（5／20）', ma_cross), ('MC', 'MACD（12,26,9）', macd),
    ('ST', '超級趨勢（10,3）', supertrend_sys), ('KC', '肯特納通道突破', keltner),
    ('BB', '布林通道回歸（20,2）', bollinger_rev), ('R2', 'RSI-2 回檔', rsi2),
    ('TS', '海龜湯（假突破反向）', turtle_soup), ('HG', '聖杯（ADX＋20EMA 回檔）', holy_grail),
    ('LW', '波動突破（開盤 ± 0.5×昨日區間）', lw_breakout)]
