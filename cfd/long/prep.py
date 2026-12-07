# 整理資料：去掉最後一根沒收完的 K；黃金期貨把換月跳空接起來（往回平移）
import sys, numpy as np, datetime as dt
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
from kl import read_long
ROLL_MONTHS = {1, 3, 5, 7, 11}      # 黃金期貨主力月：2、4、6、8、12 月；換月在前一個月底
def utc(t): return dt.datetime.fromtimestamp(int(t), dt.timezone.utc)
def drop_partial(x):
    if x['src'].startswith('yahoo') and len(x['t']) > 1:
        for k in ('t', 'o', 'h', 'l', 'c', 'v', 'b'): x[k] = x[k][:-1]
    return x
def gold_rolls(x, k=2.5, verbose=False):
    """連續兩根（相隔 1 小時）之間的開盤跳空，超過 k 倍「前 200 根高低差的中位數」，而且落在換月視窗（主力月前一個月的 20 日以後）。"""
    t, o, c = x['t'], x['o'], x['c']; tr = x['h'] - x['l']; out = []
    for i in range(201, len(t)):
        if t[i] - t[i - 1] > 2 * 3600: continue
        g = o[i] - c[i - 1]; med = np.median(tr[i - 200:i])
        d = utc(t[i])
        if abs(g) > k * med and d.month in ROLL_MONTHS and d.day >= 20:
            out.append((i, float(g), float(g / med)))
            if verbose: print('   roll?', d.strftime('%Y-%m-%d %H:%M'), 'gap', round(float(g), 2), 'x', round(float(g / med), 1), 'price', round(float(c[i - 1]), 1))
    return out
def back_adjust(x, rolls):
    adj = np.zeros(len(x['t']))
    for i, g, _ in rolls: adj[:i] += g
    y = dict(x)
    for k in ('o', 'h', 'l', 'c'): y[k] = x[k] + adj
    return y
def load(folder, verbose=False):
    rep, inst = read_long(folder); out = {}
    for x in inst:
        x = drop_partial(x)
        if x['id'] == 'GOLD_F':
            r = gold_rolls(x, verbose=verbose); x = back_adjust(x, r); x['rolls'] = len(r)
        out[x['id']] = x
    return rep, out
if __name__ == '__main__':
    rep, I = load(sys.argv[1], verbose=True)
    g = I['GOLD_F']; print('gold rolls adjusted', g['rolls'], 'first px', round(float(g['c'][0]), 1), 'last', round(float(g['c'][-1]), 1))
    # 接好之後再和 Binance 永續比一次：基差的跳動應該只剩週末那種一來一回的
    b = I['XAUUSD']; ta = {int(t): c for t, c in zip(g['t'], g['c'])}
    com = [(int(t), ta[int(t)] - c) for t, c in zip(b['t'], b['c']) if int(t) in ta]
    T = np.array([v[0] for v in com]); bs = np.array([v[1] for v in com]); jb = np.diff(bs)
    # 只看平日連續時段（兩邊都在交易）的跳動
    wk = np.array([utc(v).weekday() < 5 and (T[k + 1] - v) == 3600 for k, v in enumerate(T[:-1])])
    big = np.where((np.abs(jb) > 20) & wk)[0]
    print('overlap', len(com), '平日連續時段基差跳動 >20 美元：', len(big), [(utc(T[i + 1]).strftime('%m-%d %H:%M'), round(float(jb[i]), 1)) for i in big][:12])
    print('basis drift first/last', round(float(bs[0]), 1), round(float(bs[-1]), 1), 'range', round(float(bs.min()), 1), round(float(bs.max()), 1))
