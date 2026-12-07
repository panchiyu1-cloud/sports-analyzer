# 用不同寫法（不用 pandas／scipy）重算關鍵數字；另外用「每日報酬重抽」估計運氣的範圍
import json, sys, math, random
d = json.load(open(sys.argv[1])); cols = d['meta']['tradeCols']; ix = {c: i for i, c in enumerate(cols)}
random.seed(11)
def rank(v):
    o = sorted(range(len(v)), key=lambda i: v[i]); r = [0.0] * len(v); i = 0
    while i < len(o):
        j = i
        while j + 1 < len(o) and v[o[j + 1]] == v[o[i]]: j += 1
        for k in range(i, j + 1): r[o[k]] = (i + j) / 2 + 1
        i = j + 1
    return r
def pear(a, b):
    n = len(a); ma = sum(a) / n; mb = sum(b) / n
    c = sum((x - ma) * (y - mb) for x, y in zip(a, b)); va = sum((x - ma) ** 2 for x in a); vb = sum((y - mb) ** 2 for y in b)
    return c / math.sqrt(va * vb)
for run in d['runs'][:3]:
    T = run['trades']; sc = [t[ix['score']] for t in T]; pr = [t[ix['prob']] for t in T]; r = [t[ix['r']] for t in T]; rn = [t[ix['rNet']] for t in T]; pnl = [t[ix['pnl']] for t in T]
    w = [x for x in pnl if x > 0]; l = [x for x in pnl if x <= 0]
    gp = [t[ix['rNet']] for t in T if t[ix['gate']] == 1]; gf = [t[ix['rNet']] for t in T if t[ix['gate']] == 0]
    mk = [t[ix['rNet']] for t in T if t[ix['type']] == 'm']; lm = [t[ix['rNet']] for t in T if t[ix['type']] == 'l']
    A = [t[ix['rNet']] for t in T if t[ix['grade']] == 'A']; B = [t[ix['rNet']] for t in T if t[ix['grade']] == 'B']
    daily = [x for x in run['daily']]; eq = [x[1] for x in daily]
    ret = [eq[i] / eq[i - 1] - 1 for i in range(1, len(eq))]
    peak = eq[0]; mdd = 0
    for x in eq: peak = max(peak, x); mdd = min(mdd, x / peak - 1)
    # 每日報酬重抽 5000 次
    ends = []; dd50 = 0
    for _ in range(5000):
        e = 1.0; pk = 1.0; wd = 0
        for _i in range(len(ret)):
            e *= 1 + random.choice(ret); pk = max(pk, e); wd = min(wd, e / pk - 1)
        ends.append(e - 1); dd50 += wd <= -0.5
    ends.sort()
    print(run['key'], 'n', len(T), 'IC score', round(pear(rank(sc), rank(r)), 4), 'IC prob', round(pear(rank(pr), rank(r)), 4),
          '| mean rNet', round(sum(rn) / len(rn), 4), '| PF', round(sum(w) / abs(sum(l)), 3), 'payoff', round((sum(w) / len(w)) / abs(sum(l) / len(l)), 3), 'win', round(len(w) / len(T), 4),
          '| gate pass/fail', round(sum(gp) / len(gp), 3), round(sum(gf) / len(gf), 3), '| mkt/limit', round(sum(mk) / len(mk), 3), round(sum(lm) / len(lm), 3),
          '| A/B', round(sum(A) / len(A), 3), round(sum(B) / len(B), 3), '| mdd', round(mdd, 4), 'days', len(ret), 'last rows', daily[-2:], 
          '| MC p_loss', round(sum(1 for x in ends if x < 0) / 5000, 3), 'p5', round(ends[250], 3), 'p50', round(ends[2500], 3), 'p95', round(ends[4750], 3), 'p_dd50', round(dd50 / 5000, 3))
r0 = d['runs'][0]; print('first/last daily', r0['daily'][:2], r0['daily'][-3:])
# 三條資產曲線（每 3 天取一點，供畫圖）
lab = [x[0] for x in r0['daily']]
print('LABELS', json.dumps(lab[::3] + ([lab[-1]] if (len(lab) - 1) % 3 else [])))
for k in (0, 1, 2):
    e = [x[1] for x in d['runs'][k]['daily']]
    print(d['runs'][k]['key'], json.dumps([round(v) for v in (e[::3] + ([e[-1]] if (len(e) - 1) % 3 else []))]))
